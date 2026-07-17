# src/scanner/proximity_check.py

from typing import List, Optional, Dict
from datetime import datetime, timezone, timedelta

from src.scanner.gap_detector import GapZone
from src.utils.helpers import pct_diff, utc_now
from src.utils.logger import get_logger
from config.settings import (
    PROXIMITY_PCT,
    MIN_GAP_AGE_CANDLES,
    ALERT_COOLDOWN_MINUTES,
)

logger = get_logger(__name__)

# ─── ALERT CANDIDATE ─────────────────────────────────────────────────────────

class AlertCandidate:
    """Wraps a GapZone with proximity metadata for the alert."""
    def __init__(
        self,
        zone: GapZone,
        current_price: float,
        distance_pct: float,
        approach_from: str,       # "above" | "below"
        candles_since: int,
        session_label: str,
    ):
        self.zone          = zone
        self.current_price = current_price
        self.distance_pct  = distance_pct
        self.approach_from = approach_from
        self.candles_since = candles_since
        self.session_label = session_label
        self.detected_at   = utc_now()

    @property
    def trade_direction(self) -> str:
        """
        Determine trade direction based on gap fill mechanics.

        Gap fill strategy = ride the price INTO the gap zone.
        The trade direction is the DIRECTION OF APPROACH, not the gap type.

        Bullish FVG (gap above): price drops from above INTO gap → SELL (ride the drop)
        Bearish FVG (gap below): price rises from below INTO gap → BUY (ride the rise)

        If price is INSIDE the gap already — direction depends on which side it entered from.
        """
        if self.approach_from == "above":
            return "SELL"    # Price falling into gap — ride the drop
        if self.approach_from == "below":
            return "BUY"     # Price rising into gap — ride the rise
        return "WATCH"       # Inside gap — wait for confirmation

    @property
    def is_aligned(self) -> bool:
        """True when approach direction matches gap fill expectation."""
        if self.zone.gap_type in ("bullish_fvg", "vol_imbalance_up"):
            return self.approach_from == "above"    # price dropping into bullish gap
        return self.approach_from == "below"         # price rising into bearish gap

    def to_dict(self) -> Dict:
        return {
            "symbol":        self.zone.symbol,
            "timeframe":     self.zone.timeframe,
            "gap_type":      self.zone.label,
            "gap_top":       self.zone.gap_top,
            "gap_bottom":    self.zone.gap_bottom,
            "gap_mid":       self.zone.gap_mid,
            "gap_size_pct":  self.zone.gap_size_pct,
            "current_price": self.current_price,
            "distance_pct":  round(self.distance_pct, 4),
            "approach_from": self.approach_from,
            "candles_since": self.candles_since,
            "session":       self.session_label,
            "aligned":       self.is_aligned,
            "volume_ratio":  self.zone.volume_ratio,
            "gap_created":   self.zone.created_at.strftime("%Y-%m-%d %H:%M UTC"),
            "detected_at":   self.detected_at.strftime("%Y-%m-%d %H:%M UTC"),
        }


# ─── PROXIMITY CHECKER ───────────────────────────────────────────────────────

class ProximityChecker:
    """
    Evaluates whether current price is approaching an unfilled gap zone.
    Manages alert cooldown state per symbol+timeframe+gap.
    """

    def __init__(self):
        # Key: (symbol, timeframe, gap_created_at_str) → last alert datetime
        self._alert_history: Dict[str, datetime] = {}

    def check(
        self,
        zones: List[GapZone],
        current_price: float,
        current_candle_idx: int,
        session_label: str,
        symbol: str,
        timeframe: str,
    ) -> List[AlertCandidate]:
        """
        Returns list of AlertCandidates for zones where price is approaching.
        Only returns zones not yet filled, not on cooldown, and past min age.
        """
        candidates = []

        # Timeframe → minutes per candle (for candles_since calculation)
        TF_MINUTES = {
            "M1": 1, "M5": 5, "M15": 15, "M30": 30,
            "H1": 60, "H4": 240, "D1": 1440,
        }

        for zone in zones:
            if zone.is_filled:
                continue

            # candles_since: based on zone's OWN timeframe, not execution TF
            minutes_elapsed = (utc_now() - zone.created_at).total_seconds() / 60
            tf_mins = TF_MINUTES.get(zone.timeframe, 60)
            candles_since = max(0, int(minutes_elapsed / tf_mins))

            if candles_since < MIN_GAP_AGE_CANDLES.get(zone.timeframe, 5):
                continue

            if self._on_cooldown(zone):
                continue

            # Distance from current price to gap zone edges
            dist_to_top    = pct_diff(current_price, zone.gap_top)
            dist_to_bottom = pct_diff(current_price, zone.gap_bottom)
            dist_to_mid    = pct_diff(current_price, zone.gap_mid)

            # Price above gap — potentially dropping into it
            if current_price > zone.gap_top and dist_to_top <= PROXIMITY_PCT:
                candidates.append(AlertCandidate(
                    zone=zone,
                    current_price=current_price,
                    distance_pct=dist_to_top,
                    approach_from="above",
                    candles_since=candles_since,
                    session_label=session_label,
                ))

            # Price below gap — potentially rising into it
            elif current_price < zone.gap_bottom and dist_to_bottom <= PROXIMITY_PCT:
                candidates.append(AlertCandidate(
                    zone=zone,
                    current_price=current_price,
                    distance_pct=dist_to_bottom,
                    approach_from="below",
                    candles_since=candles_since,
                    session_label=session_label,
                ))

            # Price inside the gap — already touching / mid zone
            elif zone.gap_bottom <= current_price <= zone.gap_top:
                candidates.append(AlertCandidate(
                    zone=zone,
                    current_price=current_price,
                    distance_pct=dist_to_mid,
                    approach_from="inside",
                    candles_since=candles_since,
                    session_label=session_label,
                ))

        return candidates

    def mark_alerted(self, zone: GapZone):
        """Record that an alert was sent for this zone."""
        key = self._zone_key(zone)
        self._alert_history[key] = utc_now()
        zone.alert_sent = True
        zone.alert_time = utc_now()

    def _on_cooldown(self, zone: GapZone) -> bool:
        key = self._zone_key(zone)
        last = self._alert_history.get(key)
        if last is None:
            return False
        cooldown = timedelta(minutes=ALERT_COOLDOWN_MINUTES)
        return (utc_now() - last) < cooldown

    @staticmethod
    def _zone_key(zone: GapZone) -> str:
        return f"{zone.symbol}_{zone.timeframe}_{zone.created_at.isoformat()}"
