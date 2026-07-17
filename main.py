# main.py

"""
LIQUEX — Institutional Volume Imbalance Scanner
================================================
Detects institutional gap zones (M15 → D1) created by macro events.
Alerts via Telegram with multi-timeframe chart package when price approaches.

Architecture:
    M15 / H1 / H4 / D1  → Gap detection (institutional zones)
    H1                   → Confirmation (zone still untested)
    M5                   → Execution trigger (price within 1%)
    H4 + H1 + M15        → Multi-TF chart pack per alert

30-minute digest:
    Every 30 mins → Telegram summary of all open zones + charts
    for zones within 8% of current price.

Usage:
    python main.py                  # Continuous scanner
    python main.py --test           # One scan cycle + exit
    python main.py --validate       # Connection test only
    python main.py --symbol DE40    # Single symbol
    python main.py --htf-only       # Detection only, no alerts
    python main.py --debug          # Verbose output
"""

import os
import sys
import time
import argparse
import traceback
from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, List, Optional

from config.settings import (
    ASSETS,
    DETECTION_TIMEFRAMES,
    CONFIRMATION_TIMEFRAMES,
    EXECUTION_TIMEFRAMES,
    ALERT_ENTRY_TIMEFRAMES,
    SCAN_INTERVAL_SECONDS,
    REQUIRE_HTF_CONFIRMATION,
    MIN_INSTITUTIONAL_SCORE,
    CANDLE_LOOKBACK,
    DIGEST_INTERVAL_MINUTES,
    DIGEST_MAX_DISTANCE_PCT,
)
from src.data.oanda_connector import get_connector
from src.scanner.gap_detector import GapDetector, GapZone, mark_filled_gaps, confirm_htf_zones
from src.scanner.proximity_check import ProximityChecker, AlertCandidate
from src.scanner.session_filter import SessionFilter
from src.alerts.chart_snapshot import generate_snapshot
from src.alerts.telegram_bot import (
    send_alert, send_startup_message, send_heartbeat, send_zone_digest,
    validate_bot, send_photo, format_alert_message,
)
from src.utils.logger import get_logger
from src.utils.helpers import utc_now

logger = get_logger("main")

# ─── GLOBAL STATE ─────────────────────────────────────────────────────────────

# Key: (symbol, timeframe) → List[GapZone]
_gap_registry: Dict[tuple, List[GapZone]] = defaultdict(list)

_alerts_sent      = 0
_scan_count       = 0
_HEARTBEAT_EVERY  = 60
_last_digest_time: Optional[datetime] = None   # Tracks 30-min digest cadence


# ─── PHASE 1: DETECT INSTITUTIONAL ZONES (M15 → D1) ─────────────────────────

def detect_htf_zones(symbol: str, connector) -> List[GapZone]:
    """
    Detect institutional gaps on M15, H1, H4, D1.
    Returns all qualifying zones sorted by score descending.
    """
    all_htf_zones = []

    for tf in DETECTION_TIMEFRAMES:
        n = CANDLE_LOOKBACK.get(tf, 500)
        df = connector.get_ohlcv(symbol, tf, n)
        if df is None or len(df) < 30:
            continue

        detector  = GapDetector(symbol, tf)
        new_zones = detector.detect(df)
        new_zones = mark_filled_gaps(new_zones, df)

        # Log filled zones separately for visibility
        for z in new_zones:
            if z.is_filled:
                logger.debug(
                    f"[FILLED] {symbol} {tf} | {z.label} | "
                    f"[{z.gap_bottom:.2f}–{z.gap_top:.2f}] | "
                    f"Filled: {z.fill_time.strftime('%d %b %H:%M') if z.fill_time else 'unknown'}"
                )

        open_zones = [z for z in new_zones if not z.is_filled]

        key = (symbol, tf)
        existing_times = {z.created_at for z in _gap_registry[key]}

        for z in open_zones:
            if z.created_at not in existing_times:
                _gap_registry[key].append(z)
                logger.info(
                    f"[INSTITUTIONAL] {symbol} {tf} | "
                    f"{z.label} | Score: {z.institutional_score} ({z.score_label}) | "
                    f"[{z.gap_bottom:.2f} – {z.gap_top:.2f}] | "
                    f"Vol: {z.volume_ratio:.1f}× | "
                    f"Size: {z.gap_size_pct:.3f}% | "
                    f"Formed: {z.created_at.strftime('%d %b %H:%M')}"
                )

        # Update fill status on registry
        _gap_registry[key] = mark_filled_gaps(_gap_registry[key], df)
        active = [z for z in _gap_registry[key] if not z.is_filled]
        if active:
            logger.info(f"{symbol} {tf}: {len(active)} active unfilled zone(s)")
        else:
            logger.debug(f"{symbol} {tf}: 0 active zones (all filled or none detected)")
        all_htf_zones.extend(active)

    return all_htf_zones


# ─── PHASE 2: CONFIRM ON H1 ───────────────────────────────────────────────────

def confirm_zones_h1(symbol: str, htf_zones: List[GapZone], connector) -> List[GapZone]:
    """
    Pull H1 data and verify HTF zones are still untested on H1.
    Zones that have been partially filled on H1 get their score reduced.
    Returns filtered, score-updated zone list.
    """
    if not htf_zones:
        return []

    n  = CANDLE_LOOKBACK.get("H1", 720)
    df = connector.get_ohlcv(symbol, "H1", n)
    if df is None or len(df) < 10:
        return htf_zones

    for zone in htf_zones:
        # Find H1 candles after zone formation
        post_df = df[df["time"] > zone.created_at]
        if post_df.empty:
            continue

        # How many H1 candles have touched the zone?
        if zone.gap_type in ("bullish_fvg", "vol_imbalance_up"):
            touches = (post_df["low"] <= zone.gap_top).sum()
        else:
            touches = (post_df["high"] >= zone.gap_bottom).sum()

        if touches > 3:
            # Zone has been tested multiple times on H1 — less pristine
            zone.institutional_score = max(0, zone.institutional_score - 15)
            logger.debug(
                f"{symbol} H1 — Zone touched {touches}x. "
                f"Score reduced to {zone.institutional_score}"
            )

    return [z for z in htf_zones if z.institutional_score >= MIN_INSTITUTIONAL_SCORE]


# ─── PHASE 3: EXECUTION ALERT (M15/M5/M1) ────────────────────────────────────

def check_execution_approach(
    symbol: str,
    htf_zones: List[GapZone],
    connector,
    proximity_checker: ProximityChecker,
    session_filter: SessionFilter,
) -> int:
    """
    Check execution TF (M5) — fires alert + multi-TF chart pack when
    price is within PROXIMITY_PCT of a confirmed institutional zone.
    Returns number of alerts fired.
    """
    global _alerts_sent

    if not htf_zones:
        return 0

    price_info = connector.get_current_price(symbol)
    if price_info is None:
        return 0
    current_price = price_info.get("bid", 0)

    session   = session_filter.get_session()
    triggered = 0

    # Cache chart DataFrames by TF — fetch once, reuse across zones
    _df_cache: Dict[str, object] = {}

    def _get_df(tf: str):
        if tf not in _df_cache:
            fetched = connector.get_ohlcv(symbol, tf, CANDLE_LOOKBACK.get(tf, 500))
            _df_cache[tf] = fetched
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
                    logger.debug(f"Skip: {symbol} {tf} — no HTF confirmation")
                    continue

            logger.info(
                f"APPROACH ALERT | {symbol} {tf} | "
                f"{zone.label} | Score: {zone.institutional_score} | "
                f"Price: {current_price:.5f} | "
                f"Gap: [{zone.gap_bottom:.5f}–{zone.gap_top:.5f}] | "
                f"Dist: {candidate.distance_pct:.3f}% | "
                f"Session: {session} | "
                f"Formed: {zone.created_at.strftime('%d %b %H:%M')}"
            )

            # ── Primary chart: zone's own detection TF (structural view) ─────
            zone_tf  = zone.timeframe
            zone_df  = _get_df(zone_tf)
            if zone_df is None:
                zone_df = exec_df
            primary_path = generate_snapshot(candidate, zone_df)
            ok = send_alert(candidate, primary_path)

            if ok:
                proximity_checker.mark_alerted(zone)
                _alerts_sent += 1
                triggered += 1

                # ── Entry-context charts: H1 + M15 (zoom-in view) ────────────
                for entry_tf in ALERT_ENTRY_TIMEFRAMES:
                    if entry_tf == zone_tf:
                        continue   # Skip if same as detection TF (already sent)
                    entry_df = _get_df(entry_tf)
                    if entry_df is None or len(entry_df) < 10:
                        continue
                    entry_path = generate_snapshot(candidate, entry_df)
                    if entry_path:
                        caption = (
                            f"<b>ENTRY VIEW | {zone.symbol} {entry_tf}</b>\n"
                            f"Zone: {zone.gap_bottom:.4f} – {zone.gap_top:.4f}\n"
                            f"Score: {zone.institutional_score:.0f}/100 {zone.score_label} | "
                            f"Dist: {candidate.distance_pct:.3f}%"
                        )
                        send_photo(entry_path, caption=caption)
                        logger.info(f"Entry chart sent: {symbol} {entry_tf}")
            else:
                logger.warning(f"Alert send failed: {symbol} {tf}")

    return triggered


# ─── FULL SCAN CYCLE ──────────────────────────────────────────────────────────

def scan_symbol(
    symbol: str,
    connector,
    proximity_checker: ProximityChecker,
    session_filter: SessionFilter,
) -> int:
    """
    Full 3-phase scan for one symbol.
    Phase 1: Detect H4/D1 institutional zones
    Phase 2: Confirm on H1
    Phase 3: Execution alert on M15/M5/M1 if approaching
    """
    try:
        # Phase 1 — institutional detection
        htf_zones = detect_htf_zones(symbol, connector)

        if not htf_zones:
            logger.debug(f"{symbol}: No institutional zones active.")
            return 0

        # Phase 2 — H1 confirmation (reduce score on stale zones)
        htf_zones = confirm_zones_h1(symbol, htf_zones, connector)

        if not htf_zones:
            logger.debug(f"{symbol}: No zones passed H1 confirmation.")
            return 0

        # Mark all confirmed zones as HTF-confirmed for low-TF reference
        for z in htf_zones:
            z.htf_confirmed = True

        # Phase 3 — execution approach on M15/M5/M1
        return check_execution_approach(
            symbol, htf_zones, connector, proximity_checker, session_filter
        )

    except Exception as e:
        logger.error(f"scan_symbol error: {symbol} | {e}")
        logger.debug(traceback.format_exc())
        return 0


def run_scan_cycle(
    symbols: List[str],
    connector,
    proximity_checker: ProximityChecker,
    session_filter: SessionFilter,
) -> int:
    global _scan_count
    _scan_count += 1
    total_alerts = 0

    for symbol in symbols:
        n = scan_symbol(symbol, connector, proximity_checker, session_filter)
        total_alerts += n

    open_zones  = sum(sum(1 for z in v if not z.is_filled) for v in _gap_registry.values())
    total_zones = sum(len(v) for v in _gap_registry.values())

    logger.info(
        f"Scan #{_scan_count} | "
        f"Open zones: {open_zones}/{total_zones} | "
        f"Alerts this cycle: {total_alerts} | "
        f"Total alerts: {_alerts_sent}"
    )
    return total_alerts


# ─── 30-MINUTE ZONE DIGEST ────────────────────────────────────────────────────

def send_periodic_digest(connector, session_filter: SessionFilter):
    """
    Every 30 minutes: send zone summary + chart snapshots for all open zones
    within DIGEST_MAX_DISTANCE_PCT of current price.
    Manager-facing — professional format.
    """
    global _last_digest_time

    # Collect all open zones above score threshold across all symbols/TFs
    # Zones whose scores were reduced below MIN_INSTITUTIONAL_SCORE by H1 confirmation
    # are excluded — they remain in the registry but are no longer institutional grade.
    open_entries = [
        (sym_tf, z)
        for sym_tf, zones in _gap_registry.items()
        for z in zones
        if not z.is_filled and z.institutional_score >= MIN_INSTITUTIONAL_SCORE
    ]

    if not open_entries:
        logger.info("Digest: no open zones to report.")
        _last_digest_time = datetime.now(timezone.utc)
        return

    session = session_filter.get_session()

    # ── Build summary text ────────────────────────────────────────────────────
    lines = [
        "<b>LIQUEX | 30-MIN ZONE DIGEST</b>",
        f"{'─' * 34}",
        f"Time     : {datetime.now(timezone.utc).strftime('%d %b %Y %H:%M UTC')}",
        f"Session  : {session}",
        f"Open zones: {len(open_entries)}",
        f"{'─' * 34}",
    ]

    chart_jobs = []   # (symbol, zone, current_price, df) for zones within distance

    for (symbol, tf), zone in sorted(open_entries, key=lambda x: -x[1].institutional_score):
        price_info    = connector.get_current_price(symbol)
        current_price = price_info.get("last", 0) if price_info else 0

        if current_price <= 0:
            continue

        d_top    = abs(current_price - zone.gap_top)    / current_price * 100
        d_bottom = abs(current_price - zone.gap_bottom) / current_price * 100
        dist     = min(d_top, d_bottom)

        if current_price > zone.gap_top:
            approach = "above"
        elif current_price < zone.gap_bottom:
            approach = "below"
        else:
            approach = "inside"

        proximity_flag = " [NEAR]" if dist <= 2.0 else (" [WATCH]" if dist <= DIGEST_MAX_DISTANCE_PCT else "")

        lines.append(
            f"\n<b>{symbol} {tf}</b>{proximity_flag}\n"
            f"  {zone.label}\n"
            f"  Zone   : {zone.gap_bottom:.4f} – {zone.gap_top:.4f}\n"
            f"  Score  : {zone.institutional_score:.0f}/100 {zone.score_label}  |  Vol: {zone.volume_ratio:.1f}x\n"
            f"  Price  : {current_price:.4f}  |  Dist: {dist:.2f}%  |  From: {approach}\n"
            f"  Formed : {zone.created_at.strftime('%d %b %Y %H:%M UTC')}"
        )

        # Only generate charts for NEAR zones (≤2.0%) — actionable only
        # MONITORING zones appear in the text summary but don't generate chart noise
        if dist <= 2.0:
            n  = CANDLE_LOOKBACK.get(tf, 500)
            df = connector.get_ohlcv(symbol, tf, n_candles=n)
            if df is not None and len(df) >= 10:
                chart_jobs.append((symbol, tf, zone, current_price, approach, dist, df, session))

    lines.append(f"\n{'─' * 34}")
    lines.append(f"Scanner running every {SCAN_INTERVAL_SECONDS}s | Next digest in {DIGEST_INTERVAL_MINUTES} min")

    summary_text = "\n".join(lines)

    # ── Build chart list for zones within range ───────────────────────────────
    charts = []
    for symbol, tf, zone, current_price, approach, dist, df, sess in chart_jobs:
        zone.htf_confirmed = True
        candidate = AlertCandidate(
            zone          = zone,
            current_price = current_price,
            distance_pct  = round(dist, 4),
            approach_from = approach,
            candles_since = max(0, len(df) - 1 - zone.candle_idx),
            session_label = sess,
        )
        path = generate_snapshot(candidate, df)
        if path:
            proximity_label = "NEAR ZONE" if dist <= 2.0 else "MONITORING"
            p = lambda v: f"{v:.5f}" if v < 10 else (f"{v:.3f}" if v < 100 else f"{v:.2f}")
            caption = (
                f"<b>{proximity_label} | {symbol} {tf}</b>\n"
                f"{zone.label}\n"
                f"Zone : {p(zone.gap_bottom)} – {p(zone.gap_top)}\n"
                f"Score: {zone.institutional_score:.0f}/100 {zone.score_label}  |  Vol: {zone.volume_ratio:.1f}x\n"
                f"Price: {p(current_price)}  |  Dist: {dist:.2f}%  |  From: {approach}\n"
                f"Formed: {zone.created_at.strftime('%d %b %H:%M UTC')}"
            )
            charts.append((path, caption))

    logger.info(f"Digest: {len(open_entries)} open zones | {len(charts)} chart(s) within {DIGEST_MAX_DISTANCE_PCT}%")
    send_zone_digest(summary_text, charts)
    _last_digest_time = datetime.now(timezone.utc)


def _digest_due() -> bool:
    """True when 30-minute digest interval has elapsed."""
    if _last_digest_time is None:
        return True
    elapsed = (datetime.now(timezone.utc) - _last_digest_time).total_seconds()
    return elapsed >= DIGEST_INTERVAL_MINUTES * 60


# ─── CLI ─────────────────────────────────────────────────────────────────────

def parse_args():
    p = argparse.ArgumentParser(description="LIQUEX — Institutional Gap Scanner")
    p.add_argument("--test",     action="store_true", help="One scan cycle, then exit")
    p.add_argument("--validate", action="store_true", help="Test connections only")
    p.add_argument("--symbol",   type=str, default=None, help="Single symbol only")
    p.add_argument("--htf-only", action="store_true", help="Detection only, no execution alerts")
    p.add_argument("--quiet",    action="store_true", help="Suppress digest + heartbeat")
    p.add_argument("--debug",    action="store_true", help="DEBUG log level")
    return p.parse_args()


# ─── ENTRY POINT ─────────────────────────────────────────────────────────────

def main():
    args = parse_args()

    if args.debug:
        import logging
        logging.getLogger().setLevel(logging.DEBUG)

    logger.info("=" * 65)
    logger.info("LIQUEX — Institutional Volume Imbalance Scanner")
    logger.info(f"Detection TFs : {DETECTION_TIMEFRAMES}")
    logger.info(f"Execution TFs : {EXECUTION_TIMEFRAMES}")
    logger.info(f"Entry charts  : {ALERT_ENTRY_TIMEFRAMES}")
    logger.info(f"Digest every  : {DIGEST_INTERVAL_MINUTES} min")
    logger.info(f"Min score     : {MIN_INSTITUTIONAL_SCORE}/100")
    logger.info(f"Assets        : {len(ASSETS)}")
    logger.info("=" * 65)

    connector  = get_connector()
    oanda_ok   = connector.connect()
    tg_ok      = validate_bot()

    if args.validate:
        logger.info(f"OANDA connected: {oanda_ok}")
        logger.info(f"Telegram OK    : {tg_ok}")
        sys.exit(0 if (oanda_ok and tg_ok) else 1)

    if not oanda_ok:
        logger.error("OANDA not connected. Check OANDA_TOKEN in .env or settings.py.")
        sys.exit(1)

    if not tg_ok:
        logger.error("Telegram not responding. Check .env credentials.")
        sys.exit(1)

    symbols = [args.symbol.upper()] if args.symbol else list(ASSETS.keys())

    connector.warmup_pip_cache(symbols)
    send_startup_message(len(symbols), len(DETECTION_TIMEFRAMES + EXECUTION_TIMEFRAMES))

    proximity_checker = ProximityChecker()
    session_filter    = SessionFilter()

    if args.test:
        logger.info("Test mode: one cycle.")
        run_scan_cycle(symbols, connector, proximity_checker, session_filter)
        if not args.quiet:
            send_periodic_digest(connector, session_filter)
        connector.disconnect()
        logger.info("Test complete.")
        sys.exit(0)

    logger.info(f"Scanning every {SCAN_INTERVAL_SECONDS}s | Digest every {DIGEST_INTERVAL_MINUTES} min | Ctrl+C to stop.")

    try:
        while True:
            run_scan_cycle(symbols, connector, proximity_checker, session_filter)

            # 30-min digest — zone summary + charts
            if not args.quiet and _digest_due():
                send_periodic_digest(connector, session_filter)

            # Hourly heartbeat (status ping)
            if not args.quiet and _scan_count % _HEARTBEAT_EVERY == 0:
                open_zones = sum(sum(1 for z in v if not z.is_filled) for v in _gap_registry.values())
                send_heartbeat(open_zones, _alerts_sent)

            if not connector.is_connected():
                logger.warning("OANDA disconnected. Reconnecting...")
                connector.reconnect()

            time.sleep(SCAN_INTERVAL_SECONDS)

    except KeyboardInterrupt:
        logger.info("Stopped by user.")
    except Exception as e:
        logger.critical(f"Fatal: {e}")
        logger.debug(traceback.format_exc())
    finally:
        connector.disconnect()
        logger.info("Shutdown complete.")


if __name__ == "__main__":
    main()
