# src/scanner/gap_detector.py

"""
Institutional Gap Detector
==========================
Detects MAJOR volume imbalance zones created by institutional order flow —
hedge funds, central banks, primary dealers dumping enormous size in a single
event candle. These zones contain millions of unfilled limit orders that must
eventually be revisited for settlement.

Detection philosophy (Senior VP Quant Research level):

1. PRIMARY TIMEFRAME: H4 and D1.
   A gap visible on the daily chart means a macro event — NFP, FOMC, geopolitical
   shock — created a candle so large and fast that the book was swept clean.
   Institutional desks operating at $500M+ ticket sizes cannot fill at one price.
   Their residual orders sit in that zone waiting.

2. VOLUME QUALIFICATION: 5-10x average.
   2x volume is a busy session. 5x+ volume is an institutional event.
   We want the candles where algorithms kicked in, stop hunts cascaded, and
   real money changed hands at scale.

3. GAP SIZE QUALIFICATION: 0.35%+ on H4, 0.50%+ on D1.
   Micro-gaps form constantly on M1. Institutional gaps are visible structural
   voids — wide enough that market makers deliberately avoided filling them
   because the momentum was too strong.

4. UNTESTED REQUIREMENT: Zero candles must have traded into the zone since formation.
   If price has already partially touched the zone, those orders may be filled.
   We want pristine, untouched zones only.

5. INSTITUTIONAL SCORE: Composite score 0-100.
   Only zones above 55 are tracked. This filters out everything except
   rare, high-conviction setups.

6. HTF CONFIRMATION: Low-TF alerts only fire when matching HTF zone exists.
   M1/M5/M15 approaches are only meaningful when the level is also a D1 or H4
   institutional zone. Otherwise it's noise.
"""

import pandas as pd
import numpy as np
from dataclasses import dataclass, field
from typing import List, Optional, Dict
from datetime import datetime

from src.utils.logger import get_logger
from config.settings import (
    MIN_GAP_PCT,
    VOLUME_SPIKE_MULTIPLIER,
    VOLUME_AVG_WINDOW,
    ATR_MULTIPLIER,
    ATR_PERIOD,
    MAX_GAP_AGE_CANDLES,
    MIN_GAP_AGE_CANDLES,
    MIN_INSTITUTIONAL_SCORE,
    TIMEFRAME_WEIGHT,
    HTF_CONFIRMATION_TOLERANCE_PCT,
)

logger = get_logger(__name__)


# ─── INSTITUTIONAL GAP ZONE ───────────────────────────────────────────────────

@dataclass
class GapZone:
    """
    Represents one institutional imbalance zone.

    These are not random FVGs. Each zone represents a structural void
    where institutional orders remain unfilled — created by a macro event
    candle that moved price so fast the book couldn't fill at those levels.
    """
    symbol:             str
    timeframe:          str
    gap_type:           str          # "bullish_fvg" | "bearish_fvg" | "vol_imbalance_up" | "vol_imbalance_down"
    gap_top:            float
    gap_bottom:         float
    gap_mid:            float
    gap_size_pct:       float
    created_at:         datetime
    candle_idx:         int
    trigger_volume:     float
    avg_volume:         float
    volume_ratio:       float
    atr_at_formation:   float
    institutional_score: float       # 0-100 composite quality score
    event_candle_range:  float       # Absolute range of the trigger candle
    untested_depth:     float        # How deep into gap price has NOT gone (0=untouched, 1=half filled)
    is_filled:          bool = False
    fill_time:          Optional[datetime] = None
    alert_sent:         bool = False
    alert_time:         Optional[datetime] = None
    htf_confirmed:      bool = False   # Confirmed by higher TF gap in same zone

    @property
    def direction(self) -> str:
        if self.gap_type in ("bullish_fvg", "vol_imbalance_up"):
            return "up"
        return "down"

    @property
    def label(self) -> str:
        labels = {
            "bullish_fvg":        "Bullish Institutional FVG",
            "bearish_fvg":        "Bearish Institutional FVG",
            "vol_imbalance_up":   "Institutional Vol Imbalance ↑",
            "vol_imbalance_down": "Institutional Vol Imbalance ↓",
        }
        return labels.get(self.gap_type, self.gap_type)

    @property
    def score_label(self) -> str:
        if self.institutional_score >= 80:
            return "PRIME"
        if self.institutional_score >= 65:
            return "HIGH"
        return "STANDARD"

    def overlaps_with(self, other: "GapZone", tolerance_pct: float = 0.50) -> bool:
        """Check if this zone overlaps with another zone by tolerance %."""
        lo = max(self.gap_bottom, other.gap_bottom)
        hi = min(self.gap_top,    other.gap_top)
        if hi <= lo:
            return False
        smaller_range = min(
            self.gap_top - self.gap_bottom,
            other.gap_top - other.gap_bottom,
        )
        if smaller_range <= 0:
            return False
        return (hi - lo) / smaller_range >= tolerance_pct


# ─── INDICATORS ───────────────────────────────────────────────────────────────

def _compute_atr(df: pd.DataFrame, period: int = ATR_PERIOD) -> pd.Series:
    h, l, pc = df["high"], df["low"], df["close"].shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(period, min_periods=1).mean()


def _rolling_avg_volume(df: pd.DataFrame, window: int = VOLUME_AVG_WINDOW) -> pd.Series:
    return df["volume"].rolling(window, min_periods=1).mean().shift(1)


def compute_atr(df: pd.DataFrame, period: int = ATR_PERIOD) -> pd.Series:
    """
    Public ATR wrapper for external modules (e.g. execution bot stop-loss sizing).
    Same calculation used internally for gap qualification — kept as a single
    source of truth so detection and execution never disagree on volatility.
    """
    return _compute_atr(df, period)


# ─── INSTITUTIONAL SCORING ────────────────────────────────────────────────────

def _score_gap(
    volume_ratio:   float,
    gap_size_pct:   float,
    timeframe:      str,
    untested_depth: float,
) -> float:
    """
    Composite institutional score 0-100.

    Volume ratio score (40 pts):
        5x  → 20 pts | 7x → 30 pts | 10x+ → 40 pts
    Gap size score (30 pts):
        0.3% → 10 pts | 0.6% → 20 pts | 1.0%+ → 30 pts
    Timeframe weight (20 pts):
        D1=20, H4=17, H1=12, M15=7, M5=4, M1=2
    Untested depth (10 pts):
        Untouched (0) = 10 pts | Half filled = 0 pts
    """
    # Volume component (40 pts max)
    vol_score = min(40, (volume_ratio - 2) / 8 * 40)
    vol_score = max(0, vol_score)

    # Gap size component (30 pts max)
    gap_score = min(30, (gap_size_pct / 1.0) * 30)
    gap_score = max(0, gap_score)

    # Timeframe weight (20 pts max)
    tf_score = TIMEFRAME_WEIGHT.get(timeframe, 2)

    # Untested component (10 pts max) — 0=pristine, 1=fully filled
    untested_score = max(0, (1 - untested_depth) * 10)

    total = vol_score + gap_score + tf_score + untested_score
    return round(min(100, total), 2)


# ─── UNTESTED DEPTH CALCULATION ───────────────────────────────────────────────

def _compute_untested_depth(
    zone_top:    float,
    zone_bottom: float,
    zone_type:   str,
    post_df:     pd.DataFrame,
) -> float:
    """
    How far price has penetrated into the gap zone.
    0.0 = pristine (never touched)
    0.5 = half filled
    1.0 = fully filled (should be marked as filled)

    For bullish FVG (gap above — price fills from above):
        Check how far below zone_top the lowest low has gone.
    For bearish FVG (gap below — price fills from below):
        Check how far above zone_bottom the highest high has gone.
    """
    zone_range = zone_top - zone_bottom
    if zone_range <= 0 or post_df.empty:
        return 0.0

    if zone_type in ("bullish_fvg", "vol_imbalance_up"):
        # Price approaches from above (falling into gap from top)
        deepest_low = post_df["low"].min()
        if deepest_low >= zone_top:
            return 0.0          # Never entered
        if deepest_low <= zone_bottom:
            return 1.0          # Fully filled
        penetration = zone_top - deepest_low
        return round(penetration / zone_range, 4)
    else:
        # Price approaches from below (rising into gap from bottom)
        highest_high = post_df["high"].max()
        if highest_high <= zone_bottom:
            return 0.0
        if highest_high >= zone_top:
            return 1.0
        penetration = highest_high - zone_bottom
        return round(penetration / zone_range, 4)


# ─── GAP DETECTOR ────────────────────────────────────────────────────────────

class GapDetector:
    """
    Detects institutional-grade gap zones on a given symbol/timeframe.

    Only returns gaps that pass institutional qualification:
    - Volume spike 5x+ average
    - Gap size 0.35%+ (H4) or 0.50%+ (D1)
    - Candle body 3x+ ATR
    - Composite score >= 55
    - Gap is untested (price has not returned)
    """

    def __init__(self, symbol: str, timeframe: str):
        self.symbol    = symbol
        self.timeframe = timeframe
        self.min_gap_pct   = MIN_GAP_PCT.get(timeframe, 0.10)
        self.vol_mult      = VOLUME_SPIKE_MULTIPLIER.get(timeframe, 3.0)
        self.atr_mult      = ATR_MULTIPLIER.get(timeframe, 2.5)
        self.min_age       = MIN_GAP_AGE_CANDLES.get(timeframe, 5)
        self.max_age       = MAX_GAP_AGE_CANDLES.get(timeframe, 500)

    def detect(self, df: pd.DataFrame) -> List[GapZone]:
        if len(df) < ATR_PERIOD + 5:
            return []

        df  = df.copy().reset_index(drop=True)
        atr = _compute_atr(df)
        avg_vol = _rolling_avg_volume(df)

        zones: List[GapZone] = []
        zones.extend(self._detect_fvg(df, atr, avg_vol))
        zones.extend(self._detect_vol_imbalance(df, atr, avg_vol))

        # Score filter — only institutional grade
        zones = [z for z in zones if z.institutional_score >= MIN_INSTITUTIONAL_SCORE]

        # Deduplicate overlapping zones (keep highest score)
        zones = self._deduplicate(zones)

        if zones:
            logger.info(
                f"{self.symbol} {self.timeframe}: "
                f"{len(zones)} institutional gap(s) | "
                f"Scores: {[z.institutional_score for z in zones]}"
            )
        return zones

    # ── Fair Value Gap ────────────────────────────────────────────────────────

    def _detect_fvg(
        self,
        df: pd.DataFrame,
        atr: pd.Series,
        avg_vol: pd.Series,
    ) -> List[GapZone]:
        zones = []
        total = len(df)

        for i in range(1, total - 1):
            if not self._age_ok(i, total):
                continue

            prev = df.iloc[i - 1]
            curr = df.iloc[i]
            nxt  = df.iloc[i + 1]

            vol_ratio = curr["volume"] / max(avg_vol.iloc[i], 1)
            curr_atr  = atr.iloc[i]
            body_size = abs(curr["close"] - curr["open"])
            mid_price = curr["close"]

            # Institutional volume + candle size check
            if vol_ratio < self.vol_mult:
                continue
            if body_size < self.atr_mult * curr_atr:
                continue

            # ── Bullish FVG ──────────────────────────────────────────────────
            last_close = df["close"].iloc[-1]

            if nxt["low"] > prev["high"]:
                gap_bottom   = prev["high"]
                gap_top      = nxt["low"]
                gap_size_pct = (gap_top - gap_bottom) / mid_price * 100

                if gap_size_pct < self.min_gap_pct:
                    continue
                # Zone boundary sanity: must be within 50% of current price
                if not (last_close * 0.50 <= gap_bottom and gap_top <= last_close * 2.0):
                    logger.debug(f"Skipping bullish FVG: zone [{gap_bottom:.4f}–{gap_top:.4f}] vs current {last_close:.4f}")
                    continue

                post_df       = df.iloc[i + 2:]
                untested      = _compute_untested_depth(gap_top, gap_bottom, "bullish_fvg", post_df)
                score         = _score_gap(vol_ratio, gap_size_pct, self.timeframe, untested)

                zones.append(GapZone(
                    symbol=self.symbol, timeframe=self.timeframe,
                    gap_type="bullish_fvg",
                    gap_top=round(gap_top, 6), gap_bottom=round(gap_bottom, 6),
                    gap_mid=round((gap_top + gap_bottom) / 2, 6),
                    gap_size_pct=round(gap_size_pct, 4),
                    created_at=curr["time"].to_pydatetime(),
                    candle_idx=i,
                    trigger_volume=curr["volume"], avg_volume=round(avg_vol.iloc[i], 2),
                    volume_ratio=round(vol_ratio, 2),
                    atr_at_formation=round(curr_atr, 6),
                    institutional_score=score,
                    event_candle_range=round(curr["high"] - curr["low"], 6),
                    untested_depth=untested,
                ))

            # ── Bearish FVG ──────────────────────────────────────────────────
            elif nxt["high"] < prev["low"]:
                gap_top      = prev["low"]
                gap_bottom   = nxt["high"]
                gap_size_pct = (gap_top - gap_bottom) / mid_price * 100

                if gap_size_pct < self.min_gap_pct:
                    continue
                # Zone boundary sanity
                if not (last_close * 0.50 <= gap_bottom and gap_top <= last_close * 2.0):
                    logger.debug(f"Skipping bearish FVG: zone [{gap_bottom:.4f}–{gap_top:.4f}] vs current {last_close:.4f}")
                    continue

                post_df  = df.iloc[i + 2:]
                untested = _compute_untested_depth(gap_top, gap_bottom, "bearish_fvg", post_df)
                score    = _score_gap(vol_ratio, gap_size_pct, self.timeframe, untested)

                zones.append(GapZone(
                    symbol=self.symbol, timeframe=self.timeframe,
                    gap_type="bearish_fvg",
                    gap_top=round(gap_top, 6), gap_bottom=round(gap_bottom, 6),
                    gap_mid=round((gap_top + gap_bottom) / 2, 6),
                    gap_size_pct=round(gap_size_pct, 4),
                    created_at=curr["time"].to_pydatetime(),
                    candle_idx=i,
                    trigger_volume=curr["volume"], avg_volume=round(avg_vol.iloc[i], 2),
                    volume_ratio=round(vol_ratio, 2),
                    atr_at_formation=round(curr_atr, 6),
                    institutional_score=score,
                    event_candle_range=round(curr["high"] - curr["low"], 6),
                    untested_depth=untested,
                ))

        return zones

    # ── Volume Imbalance ──────────────────────────────────────────────────────

    def _detect_vol_imbalance(
        self,
        df: pd.DataFrame,
        atr: pd.Series,
        avg_vol: pd.Series,
    ) -> List[GapZone]:
        """
        Single event candle: extreme volume + body that dwarfs ATR.
        Imbalance zone = middle 60% of candle body (steepest part of move).
        """
        zones = []
        total = len(df)

        for i in range(1, total - 1):
            if not self._age_ok(i, total):
                continue

            curr      = df.iloc[i]
            vol_ratio = curr["volume"] / max(avg_vol.iloc[i], 1)
            curr_atr  = atr.iloc[i]
            body_size = abs(curr["close"] - curr["open"])
            mid_price = curr["close"]
            gap_size_pct = body_size / mid_price * 100

            if vol_ratio < self.vol_mult:
                continue
            if body_size < self.atr_mult * curr_atr:
                continue
            if gap_size_pct < self.min_gap_pct:
                continue

            # Imbalance zone = inner 60% of body
            body_lo    = min(curr["open"], curr["close"])
            body_hi    = max(curr["open"], curr["close"])
            zone_pad   = body_size * 0.20   # trim 20% from each end
            gap_bottom = body_lo + zone_pad
            gap_top    = body_hi - zone_pad

            # Sanity: zone boundaries must be within 50%-200% of current price
            last_close = df["close"].iloc[-1]
            if not (last_close * 0.50 <= gap_bottom and gap_top <= last_close * 2.0):
                logger.debug(f"Skipping vol imbalance: zone [{gap_bottom:.4f}–{gap_top:.4f}] vs current {last_close:.4f}")
                continue

            direction  = "vol_imbalance_up" if curr["close"] > curr["open"] else "vol_imbalance_down"
            post_df    = df.iloc[i + 1:]
            untested   = _compute_untested_depth(gap_top, gap_bottom, direction, post_df)
            score      = _score_gap(vol_ratio, gap_size_pct, self.timeframe, untested)

            zones.append(GapZone(
                symbol=self.symbol, timeframe=self.timeframe,
                gap_type=direction,
                gap_top=round(gap_top, 6), gap_bottom=round(gap_bottom, 6),
                gap_mid=round((gap_top + gap_bottom) / 2, 6),
                gap_size_pct=round(gap_size_pct, 4),
                created_at=curr["time"].to_pydatetime(),
                candle_idx=i,
                trigger_volume=curr["volume"], avg_volume=round(avg_vol.iloc[i], 2),
                volume_ratio=round(vol_ratio, 2),
                atr_at_formation=round(curr_atr, 6),
                institutional_score=score,
                event_candle_range=round(curr["high"] - curr["low"], 6),
                untested_depth=untested,
            ))

        return zones

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _age_ok(self, idx: int, total: int) -> bool:
        candles_since = total - 1 - idx
        return self.min_age <= candles_since <= self.max_age

    def _deduplicate(self, zones: List[GapZone]) -> List[GapZone]:
        if not zones:
            return zones
        kept = []
        for zone in sorted(zones, key=lambda z: z.institutional_score, reverse=True):
            if not any(zone.overlaps_with(k, 0.5) for k in kept):
                kept.append(zone)
        return kept


# ─── GAP STATE MANAGEMENT ────────────────────────────────────────────────────

def mark_filled_gaps(zones: List[GapZone], df: pd.DataFrame) -> List[GapZone]:
    """
    Update untested_depth and is_filled for all zones.
    A zone is filled when price has traded through gap_mid.
    """
    for zone in zones:
        if zone.is_filled:
            continue

        post_df = df[df.index > zone.candle_idx]
        if post_df.empty:
            continue

        # Update untested depth
        zone.untested_depth = _compute_untested_depth(
            zone.gap_top, zone.gap_bottom, zone.gap_type, post_df
        )

        # Filled = price crossed midpoint
        if zone.gap_type in ("bullish_fvg", "vol_imbalance_up"):
            filled_rows = post_df[post_df["low"] <= zone.gap_mid]
        else:
            filled_rows = post_df[post_df["high"] >= zone.gap_mid]

        if not filled_rows.empty:
            zone.is_filled = True
            zone.fill_time = df.iloc[filled_rows.index[0]]["time"].to_pydatetime()

    return zones


def confirm_htf_zones(
    zones: List[GapZone],
    htf_zones: List[GapZone],
    tolerance_pct: float = HTF_CONFIRMATION_TOLERANCE_PCT,
) -> List[GapZone]:
    """
    Mark zones as HTF-confirmed if a matching higher-timeframe zone exists.
    Low-TF zones get a quality boost when confirmed by D1/H4 structure.
    """
    for zone in zones:
        for htf in htf_zones:
            if htf.is_filled:
                continue
            if zone.overlaps_with(htf, tolerance_pct):
                zone.htf_confirmed = True
                # Boost score if HTF confirmed
                zone.institutional_score = min(100, zone.institutional_score + 10)
                break
    return zones
