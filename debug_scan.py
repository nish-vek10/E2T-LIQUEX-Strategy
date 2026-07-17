# debug_scan.py
"""
Diagnostic: fetch real data from OANDA and print actual
volume ratios, ATR values, gap sizes — shows why zones are/aren't detected.

Usage:
    python debug_scan.py
    python debug_scan.py --symbol XAUUSD --tf D1
    python debug_scan.py --symbol DE40 --tf H4
"""

import sys
import os
import argparse
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.data.oanda_connector import get_connector
from config.settings import (
    VOLUME_SPIKE_MULTIPLIER,
    ATR_MULTIPLIER,
    MIN_GAP_PCT,
    MIN_INSTITUTIONAL_SCORE,
    VOLUME_AVG_WINDOW,
    ATR_PERIOD,
    CANDLE_LOOKBACK,
)

# ─── ARGS ────────────────────────────────────────────────────────────────────

parser = argparse.ArgumentParser(description="LIQUEX diagnostic scanner")
parser.add_argument("--symbol", default="DE40",  help="MT5 symbol (default: DE40)")
parser.add_argument("--tf",     default="H4",    help="Timeframe (default: H4)")
parser.add_argument("--top",    type=int, default=20, help="Show top N spike candles")
args = parser.parse_args()

SYMBOL = args.symbol
TF     = args.tf
TOP_N  = args.top

# ─── CONNECT ─────────────────────────────────────────────────────────────────

print(f"\n{'='*60}")
print(f"  LIQUEX Debug Scan — {SYMBOL} {TF}")
print(f"{'='*60}\n")

connector = get_connector()
connected = connector.connect()
if not connected:
    print("❌  OANDA not connected. Check OANDA_TOKEN.\n")
    sys.exit(1)
print("✅  OANDA connected\n")

n_candles = CANDLE_LOOKBACK.get(TF, 500)
df = connector.get_ohlcv(SYMBOL, TF, n_candles=n_candles)

if df is None or df.empty:
    print(f"❌  No data returned for {SYMBOL} {TF}. Check MT5 connection.")
    sys.exit(1)

print(f"✅  Fetched {len(df)} candles | {df['time'].iloc[0]} → {df['time'].iloc[-1]}\n")

# ─── COMPUTE METRICS ─────────────────────────────────────────────────────────

# Rolling average volume (same window as detector)
df["avg_vol"]   = df["volume"].rolling(VOLUME_AVG_WINDOW, min_periods=5).mean().shift(1)
df["vol_ratio"] = df["volume"] / df["avg_vol"].replace(0, np.nan)

# ATR
df["tr"] = np.maximum(
    df["high"] - df["low"],
    np.maximum(
        abs(df["high"] - df["close"].shift(1)),
        abs(df["low"]  - df["close"].shift(1)),
    )
)
df["atr"] = df["tr"].rolling(ATR_PERIOD, min_periods=5).mean().shift(1)

# Body size and body-to-ATR ratio
df["body"]     = abs(df["close"] - df["open"])
df["body_atr"] = df["body"] / df["atr"].replace(0, np.nan)

# Gap check: previous high < next low (bullish FVG) or prev low > next high (bearish FVG)
df["prev_high"] = df["high"].shift(1)
df["prev_low"]  = df["low"].shift(1)
df["next_high"] = df["high"].shift(-1)
df["next_low"]  = df["low"].shift(-1)

df["gap_size_bull"] = (df["next_low"]  - df["prev_high"]).clip(lower=0)
df["gap_size_bear"] = (df["prev_low"]  - df["next_high"]).clip(lower=0)
df["gap_pct"]       = np.where(
    df["gap_size_bull"] > 0,
    df["gap_size_bull"] / df["close"] * 100,
    df["gap_size_bear"] / df["close"] * 100,
)

# Vol-imbalance gap: single candle body leaves a gap
df["vi_bull_gap"] = (df["low"]  - df["prev_high"]).clip(lower=0)
df["vi_bear_gap"] = (df["prev_low"] - df["high"]).clip(lower=0)
df["vi_gap_pct"]  = np.where(
    df["vi_bull_gap"] > 0,
    df["vi_bull_gap"] / df["close"] * 100,
    df["vi_bear_gap"] / df["close"] * 100,
)

# Combined gap % (whichever is larger)
df["combined_gap_pct"] = df[["gap_pct", "vi_gap_pct"]].max(axis=1)

# ─── THRESHOLDS IN USE ───────────────────────────────────────────────────────

vol_thresh  = VOLUME_SPIKE_MULTIPLIER.get(TF, 3.0)
atr_thresh  = ATR_MULTIPLIER.get(TF, 2.0)
gap_thresh  = MIN_GAP_PCT.get(TF, 0.15)

print(f"─── Active Thresholds for {TF} ───────────────────────────────")
print(f"  Volume spike  ≥ {vol_thresh:.1f}× avg ({VOLUME_AVG_WINDOW}-bar rolling)")
print(f"  ATR body      ≥ {atr_thresh:.1f}× ATR-{ATR_PERIOD}")
print(f"  Gap size      ≥ {gap_thresh:.2f}% of price")
print(f"  Min inst score≥ {MIN_INSTITUTIONAL_SCORE}/100")
print()

# ─── DISTRIBUTION OVERVIEW ───────────────────────────────────────────────────

print(f"─── Volume Ratio Distribution (last {len(df)} candles) ────────")
vol_series = df["vol_ratio"].dropna()
print(f"  min   : {vol_series.min():.2f}×")
print(f"  p25   : {vol_series.quantile(0.25):.2f}×")
print(f"  median: {vol_series.median():.2f}×")
print(f"  p75   : {vol_series.quantile(0.75):.2f}×")
print(f"  p90   : {vol_series.quantile(0.90):.2f}×")
print(f"  p95   : {vol_series.quantile(0.95):.2f}×")
print(f"  max   : {vol_series.max():.2f}×")
print(f"  Candles ≥ {vol_thresh:.1f}×: {(vol_series >= vol_thresh).sum()} / {len(vol_series)}")
print()

print(f"─── Body/ATR Distribution ─────────────────────────────────────")
atr_series = df["body_atr"].dropna()
print(f"  median: {atr_series.median():.2f}×")
print(f"  p90   : {atr_series.quantile(0.90):.2f}×")
print(f"  max   : {atr_series.max():.2f}×")
print(f"  Candles ≥ {atr_thresh:.1f}×: {(atr_series >= atr_thresh).sum()} / {len(atr_series)}")
print()

print(f"─── Gap Size Distribution ─────────────────────────────────────")
gap_series = df["combined_gap_pct"].dropna()
nonzero    = gap_series[gap_series > 0]
print(f"  Candles with any gap : {len(nonzero)} / {len(df)}")
if len(nonzero):
    print(f"  median gap size      : {nonzero.median():.4f}%")
    print(f"  p90 gap size         : {nonzero.quantile(0.90):.4f}%")
    print(f"  max gap size         : {nonzero.max():.4f}%")
    print(f"  Candles ≥ {gap_thresh:.3f}%     : {(nonzero >= gap_thresh).sum()}")
print()

# ─── TOP SPIKE CANDLES ───────────────────────────────────────────────────────

print(f"─── Top {TOP_N} Spike Candles (by vol ratio) ─────────────────────")
top = (
    df.dropna(subset=["vol_ratio"])
    .nlargest(TOP_N, "vol_ratio")
    [["time", "open", "high", "low", "close", "volume", "avg_vol",
      "vol_ratio", "body_atr", "combined_gap_pct"]]
)

header = (
    f"{'#':>3} | {'Time':<18} | {'Close':>10} | "
    f"{'VolRatio':>9} | {'Body/ATR':>9} | {'GapPct':>8} | "
    f"{'VolOK':>6} | {'ATROk':>6} | {'GapOK':>6}"
)
print(header)
print("─" * len(header))

for rank, (_, row) in enumerate(top.iterrows(), 1):
    vol_ok = "✅" if row["vol_ratio"] >= vol_thresh else "❌"
    atr_ok = "✅" if row["body_atr"] >= atr_thresh  else "❌"
    gap_ok = "✅" if row["combined_gap_pct"] >= gap_thresh else "❌"
    print(
        f"{rank:>3} | {str(row['time'])[:18]:<18} | "
        f"{row['close']:>10.2f} | "
        f"{row['vol_ratio']:>9.2f} | "
        f"{row['body_atr']:>9.2f} | "
        f"{row['combined_gap_pct']:>8.4f} | "
        f"{vol_ok:>6} | {atr_ok:>6} | {gap_ok:>6}"
    )

print()

# ─── CANDLES PASSING ALL FILTERS ─────────────────────────────────────────────

passing = df[
    (df["vol_ratio"]        >= vol_thresh) &
    (df["body_atr"]         >= atr_thresh) &
    (df["combined_gap_pct"] >= gap_thresh)
].dropna(subset=["vol_ratio"])

print(f"─── Candles passing ALL filters ───────────────────────────────")
print(f"  {len(passing)} candle(s) out of {len(df)} qualify as institutional gaps\n")

if passing.empty:
    print("  ⚠  0 institutional zones found.")
    print()
    print("  Suggested actions:")
    loosened_vol = vol_thresh * 0.7
    loosened_atr = atr_thresh * 0.7
    n_vol = (df["vol_ratio"].dropna() >= loosened_vol).sum()
    n_atr = (df["body_atr"].dropna()  >= loosened_atr).sum()
    print(f"  → Lower VOLUME_SPIKE_MULTIPLIER['{TF}'] from {vol_thresh} to {loosened_vol:.2f}")
    print(f"    Would add {n_vol} candidate candles")
    print(f"  → Lower ATR_MULTIPLIER['{TF}'] from {atr_thresh} to {loosened_atr:.2f}")
    print(f"    Would add {n_atr} candidate candles")
    print(f"  → Check MIN_GAP_PCT['{TF}'] = {gap_thresh:.3f} — reduce if gaps tiny")
    print()
    print(f"  Actual 95th pct vol ratio : {vol_series.quantile(0.95):.2f}×")
    print(f"  Actual 95th pct body/ATR  : {atr_series.quantile(0.95):.2f}×")
    print()
    rec_vol = round(vol_series.quantile(0.90), 1)
    rec_atr = round(atr_series.quantile(0.90), 1)
    print(f"  Recommended settings for {SYMBOL} {TF} (p90 thresholds):")
    print(f"    VOLUME_SPIKE_MULTIPLIER['{TF}'] = {rec_vol}")
    print(f"    ATR_MULTIPLIER['{TF}']          = {rec_atr}")
else:
    for _, row in passing.iterrows():
        direction = "bearish_fvg" if row["close"] < row["open"] else "bullish_fvg"
        print(
            f"  ✅ {str(row['time'])[:18]} | close={row['close']:.2f} | "
            f"vol={row['vol_ratio']:.2f}× | body_atr={row['body_atr']:.2f}× | "
            f"gap={row['combined_gap_pct']:.4f}% | {direction}"
        )

print(f"\n{'='*60}\n")
