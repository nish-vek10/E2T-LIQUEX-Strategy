# src/alerts/chart_snapshot.py

import os
import io
from typing import Optional
import pandas as pd
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from matplotlib.patches import FancyArrowPatch
import matplotlib.dates as mdates
from datetime import datetime

from src.scanner.gap_detector import GapZone
from src.scanner.proximity_check import AlertCandidate
from src.utils.logger import get_logger
from config.settings import CHART_CANDLES_DISPLAY, CHART_OUTPUT_DIR, CHART_DPI

logger = get_logger(__name__)

# Colour palette
BULL_COLOUR   = "#26a69a"
BEAR_COLOUR   = "#ef5350"
GAP_BG_BULL   = "#26a69a22"
GAP_BG_BEAR   = "#ef535022"
GAP_LINE_BULL = "#26a69a"
GAP_LINE_BEAR = "#ef5350"
APPROACH_CLR  = "#ffcc00"
BG_COLOUR     = "#0d1117"
GRID_COLOUR   = "#1e2a38"
TEXT_COLOUR   = "#e0e0e0"


def _draw_candlestick(ax, df: pd.DataFrame):
    """
    Draw OHLC candlestick chart on axes.
    Uses Rectangle (not FancyBboxPatch) — no padding inflation on candle bodies.
    """
    n = len(df)
    # Dynamic candle width: wider when fewer candles, tighter when crowded
    body_w  = max(0.3, min(0.7, 80 / max(n, 1)))
    half_w  = body_w / 2

    for i, row in df.iterrows():
        color    = BULL_COLOUR if row["close"] >= row["open"] else BEAR_COLOUR
        body_lo  = min(row["open"], row["close"])
        body_hi  = max(row["open"], row["close"])
        body_ht  = max(body_hi - body_lo, 1e-8)   # guard against doji collapse

        # Candle body — clean rectangle, no border padding
        ax.add_patch(
            mpatches.Rectangle(
                (i - half_w, body_lo),
                body_w,
                body_ht,
                linewidth=0,
                facecolor=color,
                zorder=3,
            )
        )
        # Upper and lower wicks
        ax.plot([i, i], [row["low"],  body_lo], color=color, linewidth=0.7, zorder=2)
        ax.plot([i, i], [body_hi, row["high"]], color=color, linewidth=0.7, zorder=2)


def _price_precision(price: float) -> int:
    """Return decimal places appropriate for the price magnitude."""
    if price < 10:   return 5   # FX pairs
    if price < 100:  return 3   # Oil, small values
    return 2                     # Indices, Gold, large values


def _fmt(price: float) -> str:
    return f"{price:.{_price_precision(price)}f}"


def generate_snapshot(
    candidate: AlertCandidate,
    df: pd.DataFrame,
) -> Optional[str]:
    """
    Generate annotated chart PNG for the gap setup.
    Chart always uses the ZONE's own timeframe data (passed in as df).
    Returns file path or None on failure.
    """
    zone = candidate.zone
    os.makedirs(CHART_OUTPUT_DIR, exist_ok=True)

    if df is None or len(df) < 10:
        logger.warning("Insufficient data for chart snapshot.")
        return None

    # ── Window: centre around gap formation, show CHART_CANDLES_DISPLAY candles ──
    gap_idx = zone.candle_idx
    total   = len(df)
    half    = CHART_CANDLES_DISPLAY // 2

    # If gap is recent (last 30% of data), shift window to show it clearly
    if gap_idx > total * 0.70:
        end   = total
        start = max(0, end - CHART_CANDLES_DISPLAY)
    else:
        start = max(0, gap_idx - half)
        end   = min(total, start + CHART_CANDLES_DISPLAY)
        start = max(0, end - CHART_CANDLES_DISPLAY)

    plot_df = df.iloc[start:end].copy().reset_index(drop=True)
    relative_gap_idx = gap_idx - start

    # ── Figure ────────────────────────────────────────────────────────────────
    fig, ax = plt.subplots(figsize=(16, 8), dpi=CHART_DPI)
    fig.patch.set_facecolor(BG_COLOUR)
    ax.set_facecolor(BG_COLOUR)

    # ── Candlesticks ──────────────────────────────────────────────────────────
    _draw_candlestick(ax, plot_df)

    # ── Gap zone ──────────────────────────────────────────────────────────────
    gap_color = GAP_LINE_BULL if zone.direction == "up" else GAP_LINE_BEAR

    ax.axhspan(zone.gap_bottom, zone.gap_top,
               alpha=0.22, color=gap_color, zorder=1)
    ax.axhline(zone.gap_top,    color=gap_color,
               linewidth=1.4, linestyle="--", alpha=0.9, zorder=4)
    ax.axhline(zone.gap_bottom, color=gap_color,
               linewidth=1.4, linestyle="--", alpha=0.9, zorder=4)
    ax.axhline(zone.gap_mid,    color=gap_color,
               linewidth=0.8, linestyle=":",  alpha=0.6, zorder=4)

    # Gap zone label — anchored inside left edge, just above top boundary
    gap_label_x = len(plot_df) * 0.02
    label_offset = (zone.gap_top - zone.gap_bottom) * 0.12
    ax.text(
        gap_label_x,
        zone.gap_top + label_offset,
        f"{zone.label}  [{_fmt(zone.gap_bottom)} – {_fmt(zone.gap_top)}]",
        color=gap_color, fontsize=8, va="bottom", zorder=6,
        fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.2", facecolor=BG_COLOUR, alpha=0.7, edgecolor="none"),
    )

    # Mid line label
    ax.text(
        gap_label_x,
        zone.gap_mid,
        f"  Mid: {_fmt(zone.gap_mid)}",
        color=gap_color, fontsize=7, va="center", alpha=0.8, zorder=6,
    )

    # ── Gap formation vertical marker ─────────────────────────────────────────
    if 0 <= relative_gap_idx < len(plot_df):
        ax.axvline(relative_gap_idx, color=APPROACH_CLR,
                   linewidth=1.0, linestyle="-.", alpha=0.6, zorder=3)
        # Label below top of candles
        candle_top = plot_df["high"].max()
        ax.text(
            relative_gap_idx + 0.5,
            candle_top,
            "Gap Formed",
            color=APPROACH_CLR, fontsize=7, va="top", zorder=6,
            bbox=dict(boxstyle="round,pad=0.15", facecolor=BG_COLOUR, alpha=0.6, edgecolor="none"),
        )

    # ── Current price line ────────────────────────────────────────────────────
    ax.axhline(
        candidate.current_price,
        color=APPROACH_CLR, linewidth=1.8, linestyle="-", alpha=0.95, zorder=5,
    )
    # Label on right side
    ax.text(
        len(plot_df) - 1,
        candidate.current_price,
        f"  {_fmt(candidate.current_price)}  ▶",
        color=APPROACH_CLR, fontsize=9, va="center", zorder=6, fontweight="bold",
    )

    # ── X-axis time labels ────────────────────────────────────────────────────
    n_ticks  = min(10, len(plot_df))
    tick_idx = np.linspace(0, len(plot_df) - 1, n_ticks, dtype=int)
    tf = zone.timeframe
    if tf == "D1":
        fmt = "%d %b\n%Y"
    elif tf in ("H4", "H1"):
        fmt = "%d %b\n%H:%M"
    else:
        fmt = "%d %b\n%H:%M"

    ax.set_xticks(tick_idx)
    ax.set_xticklabels(
        [plot_df.iloc[i]["time"].strftime(fmt) for i in tick_idx],
        color=TEXT_COLOUR, fontsize=7.5,
    )

    # ── Y-axis ────────────────────────────────────────────────────────────────
    ax.tick_params(axis="y", colors=TEXT_COLOUR, labelsize=8)
    ax.yaxis.set_major_formatter(
        plt.FuncFormatter(lambda x, _: _fmt(x))
    )

    # Range must include: candles + gap zone + current price
    chart_low  = min(plot_df["low"].min(),  zone.gap_bottom, candidate.current_price)
    chart_high = max(plot_df["high"].max(), zone.gap_top,    candidate.current_price)
    price_range = chart_high - chart_low
    pad_lo = price_range * 0.06
    pad_hi = price_range * 0.12
    ax.set_ylim(chart_low - pad_lo, chart_high + pad_hi)

    # ── Grid + spines ─────────────────────────────────────────────────────────
    ax.grid(True, color=GRID_COLOUR, linewidth=0.4, linestyle="--", zorder=0, alpha=0.6)
    ax.set_xlim(-1, len(plot_df) + 1)
    for spine in ax.spines.values():
        spine.set_color(GRID_COLOUR)

    # ── Title ─────────────────────────────────────────────────────────────────
    direction_str = candidate.trade_direction
    score_str     = f"{zone.institutional_score:.0f}/100 {zone.score_label}"
    title = (
        f"  {zone.symbol} · {zone.timeframe}  │  {zone.label}  │  {direction_str}\n"
        f"  Gap: {_fmt(zone.gap_bottom)} – {_fmt(zone.gap_top)}  "
        f"({zone.gap_size_pct:.3f}%)  │  "
        f"Vol: {zone.volume_ratio:.1f}×  │  "
        f"Score: {score_str}  │  "
        f"Dist: {candidate.distance_pct:.3f}%  │  "
        f"Session: {candidate.session_label}"
    )
    ax.set_title(title, color=TEXT_COLOUR, fontsize=9.5, loc="left",
                 pad=10, fontweight="bold")

    fig.subplots_adjust(left=0.07, right=0.93, top=0.88, bottom=0.10)

    ts   = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    fn   = f"{zone.symbol}_{zone.timeframe}_{zone.gap_type}_{ts}.png"
    path = os.path.join(CHART_OUTPUT_DIR, fn)
    fig.savefig(path, dpi=CHART_DPI, bbox_inches="tight", facecolor=BG_COLOUR)
    plt.close(fig)

    logger.info(f"Snapshot saved: {path}")
    return path


def generate_snapshot_bytes(
    candidate: AlertCandidate,
    df: pd.DataFrame,
) -> Optional[bytes]:
    """Same as generate_snapshot but returns PNG bytes for direct Telegram upload."""
    path = generate_snapshot(candidate, df)
    if path is None:
        return None
    with open(path, "rb") as f:
        return f.read()


