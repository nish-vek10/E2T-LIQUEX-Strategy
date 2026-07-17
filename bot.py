# bot.py

"""
LIQUEX EXECUTION BOT — MT5 Live/Demo Auto-Trader
==================================================
Same institutional gap-fill detection logic as main.py (Telegram scanner),
wired to MT5 for live order execution instead of alert-only output.

Architecture (Phase 1/2 identical to main.py, Phase 3 replaced with EXECUTE):
    Phase 1 DETECT      : M5/M15/H1/H4/D1 gap zones (GapDetector, unchanged)
    Phase 2 CONFIRM      : H1 touch-check, stale zones scored down (unchanged)
    Phase 3 GATE + FIRE  : M5 proximity trigger AND session in {UK Open, US Open}
                           -> risk-sized market order, native SL/TP on MT5

Universe   : DE40, US500, US30, USTEC, EU50 (indices only)
Risk       : 1% of account BALANCE per trade, no open-position cap
Stop       : Fixed ATR stop — ATR(14, zone TF) x ATR_MULTIPLIER[zone TF]
R:R        : Fixed 1:3 (take profit = 3x stop distance)
Execution  : Market order, ONLY during UK Open / US Open sessions.
             No news-event filter — session gate is the sole execution window.
Data feed  : MT5 (same broker connection used for execution — no OANDA dependency)

Safety:
    - Refuses to run on a LIVE account unless started with --live.
    - --test runs one scan cycle in dry-run mode: full pipeline, zero orders sent.
    - SL/TP are set natively on the broker order — they execute even if this
      process crashes or loses connection.

Usage:
    python bot.py                  # Continuous execution bot (demo or --live)
    python bot.py --test           # One scan cycle, dry run, then exit
    python bot.py --validate       # Connection test only
    python bot.py --symbol DE40    # Single symbol
    python bot.py --live           # Explicit confirmation to trade a LIVE account
    python bot.py --debug          # Verbose logging
"""

import sys
import time
import argparse
import traceback
from collections import defaultdict
from typing import Dict, List

from config.settings import (
    EXECUTION_ASSETS,
    DETECTION_TIMEFRAMES,
    EXECUTION_TIMEFRAMES,
    SCAN_INTERVAL_SECONDS,
    REQUIRE_HTF_CONFIRMATION,
    MIN_INSTITUTIONAL_SCORE,
    CANDLE_LOOKBACK,
    EXECUTION_SESSIONS,
    RISK_PER_TRADE_PCT,
    RR_RATIO,
)
from src.data.mt5_connector import get_connector
from src.execution.mt5_broker import get_broker
from src.execution.risk_manager import build_trade_plan
from src.execution.trade_logger import log_trade
from src.scanner.gap_detector import GapDetector, GapZone, mark_filled_gaps, compute_atr
from src.scanner.proximity_check import ProximityChecker
from src.scanner.session_filter import SessionFilter
from src.alerts.telegram_bot import send_message, validate_bot
from src.utils.logger import get_logger

logger = get_logger("bot")

# ─── GLOBAL STATE ─────────────────────────────────────────────────────────────

_gap_registry: Dict[tuple, List[GapZone]] = defaultdict(list)
_trades_executed = 0
_scan_count       = 0


# ─── PHASE 1: DETECT INSTITUTIONAL ZONES (M5 → D1) ───────────────────────────

def detect_htf_zones(symbol: str, connector) -> List[GapZone]:
    """Identical logic to main.py's detect_htf_zones — own registry, MT5 data feed."""
    all_htf_zones = []

    for tf in DETECTION_TIMEFRAMES:
        n  = CANDLE_LOOKBACK.get(tf, 500)
        df = connector.get_ohlcv(symbol, tf, n)
        if df is None or len(df) < 30:
            continue

        detector  = GapDetector(symbol, tf)
        new_zones = detector.detect(df)
        new_zones = mark_filled_gaps(new_zones, df)
        open_zones = [z for z in new_zones if not z.is_filled]

        key = (symbol, tf)
        existing_times = {z.created_at for z in _gap_registry[key]}
        for z in open_zones:
            if z.created_at not in existing_times:
                _gap_registry[key].append(z)
                logger.info(
                    f"[ZONE] {symbol} {tf} | {z.label} | Score {z.institutional_score} "
                    f"({z.score_label}) | [{z.gap_bottom:.2f}-{z.gap_top:.2f}]"
                )

        _gap_registry[key] = mark_filled_gaps(_gap_registry[key], df)
        active = [z for z in _gap_registry[key] if not z.is_filled]
        all_htf_zones.extend(active)

    return all_htf_zones


# ─── PHASE 2: CONFIRM ON H1 ───────────────────────────────────────────────────

def confirm_zones_h1(symbol: str, htf_zones: List[GapZone], connector) -> List[GapZone]:
    """Identical logic to main.py's confirm_zones_h1."""
    if not htf_zones:
        return []

    n  = CANDLE_LOOKBACK.get("H1", 720)
    df = connector.get_ohlcv(symbol, "H1", n)
    if df is None or len(df) < 10:
        return htf_zones

    for zone in htf_zones:
        post_df = df[df["time"] > zone.created_at]
        if post_df.empty:
            continue
        if zone.gap_type in ("bullish_fvg", "vol_imbalance_up"):
            touches = (post_df["low"] <= zone.gap_top).sum()
        else:
            touches = (post_df["high"] >= zone.gap_bottom).sum()
        if touches > 3:
            zone.institutional_score = max(0, zone.institutional_score - 15)
            logger.debug(f"{symbol} H1 — zone touched {touches}x. Score reduced to {zone.institutional_score}")

    return [z for z in htf_zones if z.institutional_score >= MIN_INSTITUTIONAL_SCORE]


# ─── PHASE 3: SESSION GATE + EXECUTE ──────────────────────────────────────────

def check_and_execute(
    symbol:              str,
    htf_zones:           List[GapZone],
    connector,
    broker,
    proximity_checker:   ProximityChecker,
    session_filter:      SessionFilter,
    dry_run:             bool,
) -> int:
    """
    M5 proximity trigger AND session in EXECUTION_SESSIONS -> risk-sized order.
    Returns number of trades executed (or would-execute, in dry_run mode).
    """
    global _trades_executed

    if not htf_zones:
        return 0

    broker_symbol = broker.resolve(symbol)
    if not broker_symbol:
        logger.error(f"{symbol}: no resolved broker symbol — skipping execution.")
        return 0

    session = session_filter.get_session()
    if not session_filter.is_execution_window():
        return 0   # Outside UK Open / US Open — detection still runs, no orders fire

    price_info = connector.get_current_price(symbol)
    if price_info is None:
        return 0
    current_price = price_info.get("bid", 0)
    if current_price <= 0:
        return 0

    executed  = 0
    _df_cache: Dict[str, object] = {}

    def _get_df(tf: str):
        if tf not in _df_cache:
            _df_cache[tf] = connector.get_ohlcv(symbol, tf, CANDLE_LOOKBACK.get(tf, 500))
        return _df_cache[tf]

    for tf in EXECUTION_TIMEFRAMES:
        exec_df = _get_df(tf)
        if exec_df is None or len(exec_df) < 10:
            continue

        candidates = proximity_checker.check(
            zones=htf_zones,
            current_price=current_price,
            current_candle_idx=len(exec_df) - 1,
            session_label=session,
            symbol=symbol,
            timeframe=tf,
        )

        for candidate in candidates:
            zone = candidate.zone

            if REQUIRE_HTF_CONFIRMATION and not zone.htf_confirmed:
                if zone.timeframe not in DETECTION_TIMEFRAMES:
                    continue

            if candidate.trade_direction not in ("BUY", "SELL"):
                continue    # WATCH — price inside zone, no clean directional trigger yet
            if not candidate.is_aligned:
                continue    # Approach direction doesn't match gap-fill expectation

            if broker.has_open_position(broker_symbol):
                logger.debug(f"{symbol}: position already open on {broker_symbol} — skip.")
                continue

            # Fresh ATR on the zone's own timeframe for stop sizing (not stale
            # atr_at_formation — could be weeks old for D1/H4 zones)
            zone_df    = _get_df(zone.timeframe) or exec_df
            atr_series = compute_atr(zone_df)
            atr_value  = float(atr_series.iloc[-1]) if len(atr_series) else zone.atr_at_formation

            sym_info = broker.get_symbol_trade_info(broker_symbol)
            if sym_info is None:
                logger.error(f"{symbol}: no symbol trade info from MT5 ({broker_symbol}) — skipping.")
                continue

            balance = broker.get_balance()
            plan = build_trade_plan(
                symbol=symbol,
                direction=candidate.trade_direction,
                entry_price=current_price,
                atr_value=atr_value,
                timeframe=zone.timeframe,
                balance=balance,
                tick_value=sym_info["trade_tick_value"],
                tick_size=sym_info["trade_tick_size"],
                volume_step=sym_info["volume_step"],
                volume_min=sym_info["volume_min"],
                volume_max=sym_info["volume_max"],
                point=sym_info["point"],
            )
            if plan is None:
                continue

            logger.info(
                f"EXECUTE {'(DRY RUN) ' if dry_run else ''}| {symbol} {candidate.trade_direction} | "
                f"Zone {zone.label} {zone.timeframe} | Score {zone.institutional_score} | "
                f"Entry {plan.entry} SL {plan.stop_loss} TP {plan.take_profit} | "
                f"Lots {plan.lot_size} | Session {session}"
            )

            if dry_run:
                proximity_checker.mark_alerted(zone)
                executed += 1
                continue

            result = broker.place_market_order(
                broker_symbol=broker_symbol,
                direction=candidate.trade_direction,
                lots=plan.lot_size,
                stop_loss=plan.stop_loss,
                take_profit=plan.take_profit,
            )
            if result is None:
                logger.warning(f"Order failed: {symbol} {candidate.trade_direction}")
                continue

            proximity_checker.mark_alerted(zone)
            _trades_executed += 1
            executed += 1

            log_trade(
                symbol=symbol, broker_symbol=broker_symbol, direction=candidate.trade_direction,
                timeframe=zone.timeframe, zone_type=zone.label, score=zone.institutional_score,
                entry=result["price"], stop_loss=plan.stop_loss, take_profit=plan.take_profit,
                stop_distance=plan.stop_distance, lots=result["volume"], risk_amount=plan.risk_amount,
                risk_pct=RISK_PER_TRADE_PCT, rr_ratio=RR_RATIO, session=session,
                ticket=result["ticket"], balance=balance, demo=broker.is_demo(),
            )

            send_message(
                f"✅ <b>TRADE EXECUTED</b>\n{'-' * 28}\n"
                f"{symbol} {candidate.trade_direction} | {zone.timeframe} | Score {zone.institutional_score:.0f}\n"
                f"Entry {plan.entry} | SL {plan.stop_loss} | TP {plan.take_profit}\n"
                f"Lots {plan.lot_size} | Risk ${plan.risk_amount} ({RISK_PER_TRADE_PCT}%) | R:R 1:{RR_RATIO:.0f}\n"
                f"Session: {session} | {'DEMO' if broker.is_demo() else 'LIVE'}\n"
                f"Ticket #{result['ticket']}"
            )

    return executed


# ─── SCAN CYCLE ────────────────────────────────────────────────────────────────

def scan_symbol(symbol, connector, broker, proximity_checker, session_filter, dry_run) -> int:
    try:
        htf_zones = detect_htf_zones(symbol, connector)
        if not htf_zones:
            return 0

        htf_zones = confirm_zones_h1(symbol, htf_zones, connector)
        if not htf_zones:
            return 0

        for z in htf_zones:
            z.htf_confirmed = True

        return check_and_execute(symbol, htf_zones, connector, broker, proximity_checker, session_filter, dry_run)
    except Exception as e:
        logger.error(f"scan_symbol error: {symbol} | {e}")
        logger.debug(traceback.format_exc())
        return 0


def run_scan_cycle(symbols, connector, broker, proximity_checker, session_filter, dry_run) -> int:
    global _scan_count
    _scan_count += 1
    total = 0
    for symbol in symbols:
        total += scan_symbol(symbol, connector, broker, proximity_checker, session_filter, dry_run)

    open_zones = sum(sum(1 for z in v if not z.is_filled) for v in _gap_registry.values())
    logger.info(
        f"Scan #{_scan_count} | Open zones: {open_zones} | "
        f"Executed this cycle: {total} | Total executed: {_trades_executed}"
    )
    return total


# ─── CLI ─────────────────────────────────────────────────────────────────────

def parse_args():
    p = argparse.ArgumentParser(description="LIQUEX — MT5 Execution Bot")
    p.add_argument("--test",     action="store_true", help="One scan cycle, dry run, then exit")
    p.add_argument("--validate", action="store_true", help="Test connections only")
    p.add_argument("--symbol",   type=str, default=None, help="Single symbol only")
    p.add_argument("--live",     action="store_true", help="Confirm running on a LIVE account (safety gate)")
    p.add_argument("--debug",    action="store_true", help="DEBUG log level")
    return p.parse_args()


# ─── ENTRY POINT ─────────────────────────────────────────────────────────────

def main():
    args = parse_args()
    if args.debug:
        import logging
        logging.getLogger().setLevel(logging.DEBUG)

    logger.info("=" * 65)
    logger.info("LIQUEX — MT5 EXECUTION BOT")
    logger.info(f"Universe      : {EXECUTION_ASSETS}")
    logger.info(f"Risk/trade    : {RISK_PER_TRADE_PCT}% | R:R 1:{RR_RATIO:.0f} | No position cap")
    logger.info(f"Exec sessions : {EXECUTION_SESSIONS} (news filter: OFF)")
    logger.info("=" * 65)

    connector = get_connector()
    broker    = get_broker()

    data_ok  = connector.connect()
    trade_ok = broker.connect()
    tg_ok    = validate_bot()

    if args.validate:
        logger.info(f"MT5 data OK: {data_ok} | MT5 trade OK: {trade_ok} | Telegram OK: {tg_ok}")
        sys.exit(0 if (data_ok and trade_ok and tg_ok) else 1)

    if not trade_ok:
        logger.error("MT5 broker not connected. Check terminal is open and logged in.")
        sys.exit(1)

    if not tg_ok:
        logger.warning("Telegram not responding — execution will continue, trade confirmations won't send.")

    if broker.is_demo():
        logger.info("Account mode: DEMO. Safe to run.")
    else:
        if not args.live:
            logger.error(
                "LIVE account detected. Re-run with --live to confirm you want to "
                "trade real money. Refusing to start without explicit confirmation."
            )
            sys.exit(1)
        logger.warning("Account mode: LIVE. Trading real capital.")

    symbols = [args.symbol.upper()] if args.symbol else list(EXECUTION_ASSETS)

    proximity_checker = ProximityChecker()
    session_filter     = SessionFilter()

    if args.test:
        logger.info("Test mode: one cycle, dry run (no orders sent).")
        run_scan_cycle(symbols, connector, broker, proximity_checker, session_filter, dry_run=True)
        connector.disconnect()
        broker.disconnect()
        logger.info("Test complete.")
        sys.exit(0)

    send_message(
        f"<b>LIQUEX EXECUTION BOT — ONLINE</b>\n{'-' * 28}\n"
        f"Assets  : {', '.join(symbols)}\n"
        f"Mode    : {'DEMO' if broker.is_demo() else 'LIVE'}\n"
        f"Risk    : {RISK_PER_TRADE_PCT}% / trade | R:R 1:{RR_RATIO:.0f} | No position cap\n"
        f"Sessions: {', '.join(EXECUTION_SESSIONS)} only | No news filter"
    )

    logger.info(f"Scanning every {SCAN_INTERVAL_SECONDS}s | Ctrl+C to stop.")
    try:
        while True:
            run_scan_cycle(symbols, connector, broker, proximity_checker, session_filter, dry_run=False)

            if not connector.is_connected():
                logger.warning("MT5 data connection dropped. Reconnecting...")
                connector.reconnect()
            if not broker.is_connected():
                logger.warning("MT5 broker connection dropped. Reconnecting...")
                broker.connect()

            time.sleep(SCAN_INTERVAL_SECONDS)

    except KeyboardInterrupt:
        logger.info("Stopped by user.")
    except Exception as e:
        logger.critical(f"Fatal: {e}")
        logger.debug(traceback.format_exc())
    finally:
        connector.disconnect()
        broker.disconnect()
        logger.info("Shutdown complete.")


if __name__ == "__main__":
    main()
