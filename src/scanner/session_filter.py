# src/scanner/session_filter.py

from datetime import datetime, timezone, time
from typing import Optional

from src.utils.helpers import utc_now, session_label, is_high_probability_session
from src.utils.logger import get_logger
from config.settings import EXECUTION_SESSIONS

logger = get_logger(__name__)


class SessionFilter:
    """
    Determines whether current time is within a high-probability
    gap-fill window and provides session context for alerts.
    """

    # Session definitions: (label, start_hour, start_min, end_hour, end_min, weekdays)
    # weekdays: None = all days, 6 = Sunday only
    SESSIONS = [
        ("Weekend Open", 21,  0, 23,  0, {6}),          # Sunday only
        ("Asia Open",     0,  0,  2,  0, None),
        ("Pre-UK",        6, 30,  8,  0, None),
        ("UK Open",       8,  0,  9, 30, None),
        ("Pre-US",       12, 30, 13, 30, None),
        ("US Open",      13, 30, 15,  0, None),
    ]

    def get_session(self, dt: Optional[datetime] = None) -> str:
        if dt is None:
            dt = utc_now()
        return session_label(dt)

    def is_high_prob(self, dt: Optional[datetime] = None) -> bool:
        if dt is None:
            dt = utc_now()
        return is_high_probability_session(dt)

    def is_execution_window(self, dt: Optional[datetime] = None) -> bool:
        """
        True only during the sessions the execution bot is allowed to trade
        (config.settings.EXECUTION_SESSIONS — default UK Open / US Open).
        Narrower than is_high_prob(): used to gate live order placement,
        not just alert/monitoring relevance.
        """
        return self.get_session(dt) in EXECUTION_SESSIONS

    def is_market_closed(self, dt: Optional[datetime] = None) -> bool:
        """
        Returns True when major markets are closed.
        Approximate: Saturday 22:00 → Sunday 21:00 UTC.
        """
        if dt is None:
            dt = utc_now()
        wd  = dt.weekday()   # Monday=0, Saturday=5, Sunday=6
        hr  = dt.hour
        mn  = dt.minute
        t   = hr * 60 + mn

        if wd == 5:                         # Saturday — fully closed
            return True
        if wd == 6 and t < 21 * 60:        # Sunday before 21:00 UTC
            return True
        return False

    def minutes_to_next_session(self, dt: Optional[datetime] = None) -> Optional[int]:
        """Returns minutes until next high-prob session starts. None if already in one."""
        if dt is None:
            dt = utc_now()

        if self.is_high_prob(dt):
            return 0

        t_now = dt.hour * 60 + dt.minute
        wd    = dt.weekday()

        min_wait = None
        for (label, sh, sm, eh, em, days) in self.SESSIONS:
            if days is not None and wd not in days:
                continue
            start_t = sh * 60 + sm
            wait    = (start_t - t_now) % (24 * 60)
            if min_wait is None or wait < min_wait:
                min_wait = wait

        return min_wait

    def session_emoji(self, session: str) -> str:
        emojis = {
            "Weekend Open": "🌏",
            "Asia Open":    "🌏",
            "Pre-UK":       "🇬🇧",
            "UK Open":      "🇬🇧",
            "Pre-US":       "🇺🇸",
            "US Open":      "🇺🇸",
        }
        return emojis.get(session, "📊")
