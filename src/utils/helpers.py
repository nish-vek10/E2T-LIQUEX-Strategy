# src/utils/helpers.py

from datetime import datetime, timezone
from typing import Optional


def utc_now() -> datetime:
    """Return current UTC datetime (timezone-aware)."""
    return datetime.now(tz=timezone.utc)


def format_price(price: float, decimals: int = 5) -> str:
    return f"{price:.{decimals}f}"


def pct_diff(a: float, b: float) -> float:
    """Percentage difference between a and b relative to b."""
    if b == 0:
        return 0.0
    return abs(a - b) / b * 100


def session_label(dt: Optional[datetime] = None) -> str:
    """Return human-readable session name for a given UTC datetime."""
    if dt is None:
        dt = utc_now()

    hour  = dt.hour
    minute = dt.minute
    t = hour * 60 + minute  # minutes since midnight

    if dt.weekday() == 6 and 21 * 60 <= t <= 23 * 60:
        return "Weekend Open"
    if 0 <= t < 2 * 60:
        return "Asia Open"
    if 6 * 60 + 30 <= t < 8 * 60:
        return "Pre-UK"
    if 8 * 60 <= t < 9 * 60 + 30:
        return "UK Open"
    if 12 * 60 + 30 <= t < 13 * 60 + 30:
        return "Pre-US"
    if 13 * 60 + 30 <= t < 15 * 60:
        return "US Open"
    return "Regular Session"


def is_high_probability_session(dt: Optional[datetime] = None) -> bool:
    """True if current UTC time falls within a high-probability gap-fill window."""
    label = session_label(dt)
    return label in {
        "Weekend Open", "Asia Open",
        "Pre-UK", "UK Open",
        "Pre-US", "US Open",
    }


def candle_direction(open_: float, close: float) -> str:
    if close > open_:
        return "bullish"
    if close < open_:
        return "bearish"
    return "doji"


def round_to_pips(value: float, pip_size: float = 0.0001) -> float:
    return round(value / pip_size) * pip_size
