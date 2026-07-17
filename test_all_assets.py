# test_all_assets.py
"""
LIQUEX — Full Asset Scan Test (OANDA)
======================================
Scans ALL configured assets on H4 + D1 via OANDA.
Reports open institutional zones ranked by score.
Sends the top N alerts to Telegram.

Usage:
    python test_all_assets.py                # Scan all, send top 3
    python test_all_assets.py --send 1       # Send top 1 only
    python test_all_assets.py --send 0       # Scan only, no Telegram
    python test_all_assets.py --tf H4        # H4 only
    python test_all_assets.py --min-score 65 # High quality only
"""

import sys
import os
import argparse
import time
from datetime import datetime, timezone
from typing import List, Tuple, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.data.oanda_connector import get_connector
from src.alerts.telegram_bot import validate_bot, send_photo, send_message, format_alert_message
from src.alerts.chart_snapshot import generate_snapshot
from src.scanner.gap_detector import GapDetector, GapZone, mark_filled_gaps
from src.scanner.proximity_check import AlertCandidate
from src.scanner.session_filter import SessionFilter
from src.utils.logger import get_logger
from config.settings import (
    ASSETS, CANDLE_LOOKBACK, MIN_INSTITUTIONAL_SCORE, OANDA_INSTRUMENTS
)

logger = get_logger("test_all_assets")
DIV  = "=" * 70
DIV2 = "─" * 70


def parse_args():
    p = argparse.ArgumentParser(description="LIQUEX — full asset scan test")
    p.add_argument("--send",      type=int, default=3,
                   help="Number of top alerts to send to Telegram (0 = scan only)")
    p.add_argument("--tf",        default=None,
                   help="Restrict to one TF: H4 or D1 (default: both)")
    p.add_argument("--min-score", type=float, default=None,
                   help="Override minimum institutional score (default: from settings)")
    return p.parse_args()


# ─── RESULT DATACLASS ────────────────────────────────────────────────────────

class ScanResult:
    def __init__(self, symbol: str, tf: str, zone: GapZone,
                 current_price: float, df):
        self.symbol        = symbol
        self.tf            = tf
        self.zone          = zone
        self.current_price = current_price
        self.df            = df

    @property
    def distance_pct(self) -> float:
        d_top    = abs(self.current_price - self.zone.gap_top)    / self.current_price * 100
        d_bottom = abs(self.current_price - self.zone.gap_bottom) / self.current_price * 100
        return min(d_top, d_bottom)

    @property
    def approach_from(self) -> str:
        if self.current_price > self.zone.gap_top:
            return "above"
        if self.current_price < self.zone.gap_bottom:
            return "below"
        return "inside"

    def to_candidate(self, session_label: str) -> AlertCandidate:
        return AlertCandidate(
            zone          = self.zone,
            current_price = self.current_price,
            distance_pct  = round(self.distance_pct, 4),
            approach_from = self.approach_from,
            candles_since = max(0, len(self.df) - 1 - self.zone.candle_idx),
            session_label = session_label,
        )


# ─── SCAN ONE ASSET / TF ─────────────────────────────────────────────────────

def scan_asset_tf(
    connector,
    symbol: str,
    tf: str,
    min_score: float,
) -> Tuple[List[ScanResult], int, int, bool]:
    """
    Returns (open_results, total_detected, total_open, got_data).
    got_data=False means OANDA returned no candles (instrument unavailable/no history).
    """
    n  = CANDLE_LOOKBACK.get(tf, 500)
    df = connector.get_ohlcv(symbol, tf, n_candles=n)
    if df is None or len(df) < 30:
        return [], 0, 0, False

    detector   = GapDetector(symbol, tf)
    zones      = detector.detect(df)
    zones      = mark_filled_gaps(zones, df)
    total_det  = len(zones)
    open_zones = [z for z in zones if not z.is_filled
                  and z.institutional_score >= min_score]

    price_info    = connector.get_current_price(symbol)
    current_price = (price_info.get("last", df["close"].iloc[-1])
                     if price_info else df["close"].iloc[-1])

    results = [
        ScanResult(symbol, tf, z, current_price, df)
        for z in open_zones
    ]
    return results, total_det, len(open_zones), True


# ─── MAIN ────────────────────────────────────────────────────────────────────

def run_scan():
    args      = parse_args()
    tfs       = [args.tf.upper()] if args.tf else ["H4", "D1"]
    min_score = args.min_score if args.min_score is not None else MIN_INSTITUTIONAL_SCORE
    n_send    = args.send

    print(f"\n{DIV}")
    print(f"  LIQUEX — Full Asset Scan | OANDA")
    print(f"  TFs: {tfs}  |  Min score: {min_score}  |  Send top: {n_send}")
    print(f"  Assets: {len(ASSETS)}")
    print(f"{DIV}\n")

    # ── Validate Telegram ────────────────────────────────────────────────────
    if n_send > 0:
        print("Validating Telegram...")
        if not validate_bot():
            print("❌  Telegram FAILED. Set --send 0 to skip.")
            sys.exit(1)
        print("✅  Telegram OK\n")

    # ── Connect OANDA ────────────────────────────────────────────────────────
    print("Connecting OANDA...")
    connector = get_connector()
    if not connector.connect():
        print("❌  OANDA FAILED.")
        sys.exit(1)
    print("✅  OANDA connected\n")

    session = SessionFilter().get_session()

    # ── Scan all assets ──────────────────────────────────────────────────────
    print(f"{DIV2}")
    print(f"  {'Symbol':<10} {'TF':<5} {'Det':>4} {'Open':>5} {'Status'}")
    print(f"{DIV2}")

    all_results: List[ScanResult] = []
    total_det   = 0
    total_open  = 0
    skipped     = 0

    for symbol in ASSETS:
        oanda_name = OANDA_INSTRUMENTS.get(symbol, symbol)
        for tf in tfs:
            try:
                results, n_det, n_open, got_data = scan_asset_tf(
                    connector, symbol, tf, min_score
                )
                total_det  += n_det
                total_open += n_open

                if not got_data:
                    status = "no data (OANDA)"
                    skipped += 1
                elif n_det == 0:
                    status = "data OK — no qualifying zones"
                elif n_open == 0:
                    status = f"all {n_det} filled"
                else:
                    scores = [f"{r.zone.institutional_score:.0f}" for r in results]
                    status = f"✅ OPEN | scores: [{', '.join(scores)}]"
                    all_results.extend(results)

                print(f"  {symbol:<10} {tf:<5} {n_det:>4} {n_open:>5}  {status}")

                # Throttle requests slightly — OANDA rate limit
                time.sleep(0.15)

            except Exception as e:
                print(f"  {symbol:<10} {tf:<5}    —     —  ❌ {e}")

    print(f"{DIV2}")
    print(f"\n  Scanned : {len(ASSETS)} assets × {len(tfs)} TF(s) = {len(ASSETS)*len(tfs)} combinations")
    print(f"  Detected: {total_det} institutional zones total")
    print(f"  Open    : {total_open} unfilled zones above score {min_score}")
    print(f"  Skipped : {skipped} (no data returned)\n")

    if not all_results:
        print(f"  ⚠  No open zones found across all assets.")
        print(f"     Market is in a zone-fill phase — all institutional gaps filled.")
        print(f"     Scanner will alert as soon as a new macro event creates fresh zones.\n")
        sys.exit(0)

    # ── Rank results ──────────────────────────────────────────────────────────
    # Primary: score descending. Secondary: distance ascending (closer = more urgent)
    all_results.sort(key=lambda r: (-r.zone.institutional_score, r.distance_pct))

    print(f"{DIV}")
    print(f"  RANKED OPEN ZONES")
    print(f"{DIV}")
    print(f"  {'#':>3}  {'Symbol':<10} {'TF':<5} {'Type':<35} {'Score':>6} {'Dist%':>7} {'Dir':<6} {'Formed'}")
    print(f"  {'-'*3}  {'-'*10} {'-'*5} {'-'*35} {'-'*6} {'-'*7} {'-'*6} {'-'*16}")

    for rank, r in enumerate(all_results, 1):
        z      = r.zone
        formed = z.created_at.strftime("%d %b %H:%M")
        dir_   = "▲ BUY" if r.approach_from == "below" else ("▼ SELL" if r.approach_from == "above" else "● WATCH")
        print(f"  {rank:>3}  {r.symbol:<10} {r.tf:<5} {z.label:<35} "
              f"{z.institutional_score:>6.1f} {r.distance_pct:>7.3f} {dir_:<6}  {formed}")

    print(f"\n  {'*'*70}")
    print(f"  Top pick: {all_results[0].symbol} {all_results[0].tf} | "
          f"{all_results[0].zone.label} | "
          f"Score: {all_results[0].zone.institutional_score:.0f}")
    print(f"  {'*'*70}\n")

    # ── Send top N to Telegram ────────────────────────────────────────────────
    if n_send == 0:
        print("  --send 0 → scan only, no Telegram output.\n")
        return

    to_send = all_results[:n_send]
    print(f"Sending top {len(to_send)} alert(s) to Telegram...\n")

    for i, r in enumerate(to_send, 1):
        r.zone.htf_confirmed = True
        candidate = r.to_candidate(session)

        # Fetch chart data (zone's own TF) — explicit None check, no DataFrame bool
        chart_n  = CANDLE_LOOKBACK.get(r.tf, 500)
        _fetched = connector.get_ohlcv(r.symbol, r.tf, n_candles=chart_n)
        chart_df = _fetched if (_fetched is not None and not _fetched.empty) else r.df

        snapshot = generate_snapshot(candidate, chart_df)
        if snapshot and os.path.exists(snapshot):
            caption = format_alert_message(candidate)
            ok      = send_photo(snapshot, caption=caption)
            status  = "✅ sent" if ok else "❌ failed"
        else:
            ok     = False
            status = "❌ chart generation failed"

        print(f"  [{i}/{len(to_send)}] {r.symbol} {r.tf} | {r.zone.label} | {status}")

    print(f"\n{DIV}")
    print(f"  Scan complete. {len(to_send)} alert(s) dispatched to Telegram.")
    print(f"{DIV}\n")


if __name__ == "__main__":
    run_scan()
