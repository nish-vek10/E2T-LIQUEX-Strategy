# test_telegram.py
"""
LIQUEX — Telegram + Chart Pipeline Test (OANDA)
================================================
Fetches REAL data from OANDA. Runs institutional gap detector.
Sends Telegram alert for best open zone.

Cascade logic:
  1. Try --symbol / --tf as specified (default: DE40 H4)
  2. If no open zones → try D1 on same symbol
  3. If still none → use most recent zone regardless of fill status
     (clearly labelled REFERENCE — useful to verify chart + pipeline)

Usage:
    python test_telegram.py
    python test_telegram.py --tf D1
    python test_telegram.py --symbol XAUUSD
"""

import sys
import os
import argparse
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.data.oanda_connector import get_connector
from src.alerts.telegram_bot import validate_bot, send_photo, format_alert_message
from src.alerts.chart_snapshot import generate_snapshot
from src.scanner.gap_detector import GapDetector, mark_filled_gaps
from src.scanner.proximity_check import AlertCandidate
from src.scanner.session_filter import SessionFilter
from src.utils.logger import get_logger
from config.settings import CANDLE_LOOKBACK, MIN_INSTITUTIONAL_SCORE

logger = get_logger("test_telegram")
DIV = "=" * 60


def parse_args():
    p = argparse.ArgumentParser(description="LIQUEX pipeline test")
    p.add_argument("--symbol", default="DE40",  help="Asset (default: DE40)")
    p.add_argument("--tf",     default="H4",    help="Detection TF (default: H4)")
    return p.parse_args()


def format_test_alert(candidate: AlertCandidate, is_reference: bool = False) -> str:
    base = format_alert_message(candidate)
    if is_reference:
        note = "\n\n📊 <i>REFERENCE CHART — Zone filled. Pipeline + chart rendering verified.</i>"
    else:
        note = "\n\n🧪 <i>TEST ALERT — OANDA live pipeline verified.</i>"
    return base + note


def fetch_zones(connector, symbol: str, tf: str):
    """Fetch data + detect zones. Returns (df, all_zones, open_zones)."""
    n  = CANDLE_LOOKBACK.get(tf, 500)
    df = connector.get_ohlcv(symbol, tf, n_candles=n)
    if df is None or len(df) < 30:
        return None, [], []

    detector   = GapDetector(symbol, tf)
    zones      = detector.detect(df)
    zones      = mark_filled_gaps(zones, df)
    open_zones = [z for z in zones if not z.is_filled
                  and z.institutional_score >= MIN_INSTITUTIONAL_SCORE]
    return df, zones, open_zones


def run_test():
    args   = parse_args()
    symbol = args.symbol.upper()
    tf     = args.tf.upper()

    print(f"\n{DIV}")
    print(f"  LIQUEX — Pipeline Test | {symbol} | OANDA")
    print(f"{DIV}\n")

    # ── 1. Validate Telegram ──────────────────────────────────────────────────
    print("[1/5] Validating Telegram bot...")
    if not validate_bot():
        print("❌  Telegram FAILED. Check TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID in .env")
        sys.exit(1)
    print("✅  Telegram OK\n")

    # ── 2. Connect OANDA ──────────────────────────────────────────────────────
    print("[2/5] Connecting OANDA...")
    connector = get_connector()
    if not connector.connect():
        print("❌  OANDA connection FAILED. Check OANDA_TOKEN.")
        sys.exit(1)
    print("✅  OANDA connected\n")

    # ── 3. Fetch + detect — cascade TF if needed ──────────────────────────────
    print(f"[3/5] Fetching + detecting zones (cascade: {tf} → D1 → reference)...\n")

    df = zone = open_zones = all_zones = None
    is_reference = False
    used_tf = tf

    # Pass 1: requested TF
    df, all_zones, open_zones = fetch_zones(connector, symbol, tf)
    if df is not None:
        print(f"  {symbol} {tf}: {len(all_zones)} detected | {len(open_zones)} open")

    # Pass 2: D1 fallback if no open zones
    if not open_zones and tf != "D1":
        print(f"  → No open zones on {tf}. Trying D1...")
        df2, all2, open2 = fetch_zones(connector, symbol, "D1")
        if df2 is not None:
            print(f"  {symbol} D1: {len(all2)} detected | {len(open2)} open")
            if open2:
                df, all_zones, open_zones = df2, all2, open2
                used_tf = "D1"

    # Pass 3: reference chart — most recent zone regardless of fill
    if not open_zones:
        print(f"  → No open zones on any TF for {symbol}.")
        print(f"  → Sending REFERENCE chart (most recent institutional zone, filled).\n")
        is_reference = True

        # Collect all zones across both TFs for reference
        ref_candidates = list(all_zones)
        if tf != "D1":
            df2, all2, _ = fetch_zones(connector, symbol, "D1")
            if all2:
                ref_candidates.extend(all2)
                if df2 is not None and len(ref_candidates) > 0:
                    # Use the D1 df if it has zones
                    df = df2 if any(z.timeframe == "D1" for z in ref_candidates) else df

        if not ref_candidates:
            print("❌  No zones detected at all. Lower thresholds or try different asset.")
            sys.exit(0)

        # Most recent formed zone
        ref_candidates.sort(key=lambda z: z.created_at, reverse=True)
        selected_zone = ref_candidates[0]

        # Refetch chart data for correct TF
        chart_n  = CANDLE_LOOKBACK.get(selected_zone.timeframe, 500)
        chart_df = connector.get_ohlcv(symbol, selected_zone.timeframe, n_candles=chart_n)
        df = chart_df if chart_df is not None else df
        used_tf = selected_zone.timeframe

        print(f"  Reference zone: {selected_zone.label} | "
              f"{selected_zone.gap_bottom:.2f}–{selected_zone.gap_top:.2f} | "
              f"Score: {selected_zone.institutional_score:.0f} | "
              f"Formed: {selected_zone.created_at.strftime('%d %b %H:%M')}")
        open_zones = [selected_zone]
    else:
        # Sort: most recent first, then highest score
        open_zones.sort(key=lambda z: (z.created_at, z.institutional_score), reverse=True)

    zone = open_zones[0]
    zone.htf_confirmed = True

    print(f"\n  ✅ Zone selected: {zone.label}")
    print(f"     TF      : {zone.timeframe}")
    print(f"     Range   : {zone.gap_bottom:.2f} – {zone.gap_top:.2f}")
    print(f"     Score   : {zone.institutional_score:.0f}/100 ({zone.score_label})")
    print(f"     Vol     : {zone.volume_ratio:.1f}×")
    print(f"     Filled  : {'YES (reference)' if zone.is_filled else 'NO (live)'}")
    print(f"     Formed  : {zone.created_at.strftime('%d %b %Y %H:%M UTC')}\n")

    # ── 4. Build AlertCandidate ────────────────────────────────────────────────
    print("[4/5] Building alert candidate + current price...")
    price_info = connector.get_current_price(symbol)
    current_price = price_info.get("last", df["close"].iloc[-1]) if price_info else df["close"].iloc[-1]

    dist_top    = abs(current_price - zone.gap_top)    / current_price * 100
    dist_bottom = abs(current_price - zone.gap_bottom) / current_price * 100
    distance_pct = min(dist_top, dist_bottom)

    if current_price > zone.gap_top:
        approach_from = "above"
    elif current_price < zone.gap_bottom:
        approach_from = "below"
    else:
        approach_from = "inside"

    candidate = AlertCandidate(
        zone          = zone,
        current_price = current_price,
        distance_pct  = round(distance_pct, 4),
        approach_from = approach_from,
        candles_since = max(0, len(df) - 1 - zone.candle_idx),
        session_label = SessionFilter().get_session(),
    )
    print(f"  Current price : {current_price:.2f}")
    print(f"  Approach      : {approach_from} ({distance_pct:.3f}% from zone)\n")

    # ── 5. Generate chart + send ───────────────────────────────────────────────
    print("[5/5] Generating chart + sending to Telegram...")
    snapshot_path = generate_snapshot(candidate, df)

    if not snapshot_path or not os.path.exists(snapshot_path):
        print("❌  Chart generation FAILED.")
        sys.exit(1)

    size_kb = os.path.getsize(snapshot_path) / 1024
    print(f"  Chart : {snapshot_path} ({size_kb:.1f} KB)")

    caption = format_test_alert(candidate, is_reference=is_reference)
    ok      = send_photo(snapshot_path, caption=caption)

    if ok:
        label = "REFERENCE CHART" if is_reference else "LIVE ALERT"
        print(f"\n{DIV}")
        print(f"  ✅  {label} SENT — Check Telegram now.")
        print(f"{DIV}\n")
    else:
        print("❌  Telegram send FAILED.")
        sys.exit(1)


if __name__ == "__main__":
    run_test()
