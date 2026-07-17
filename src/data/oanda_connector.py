# src/data/oanda_connector.py

"""
OANDA v3 REST Connector
=======================
Fetches OHLCV candle data from OANDA fxPractice API.
Replaces MT5 connector — no Windows dependency, platform-independent.

OANDA granularity map  (OANDA code → our TF label):
    M1 M5 M15 M30 H1 H4 D  W  M
    ↕   ↕   ↕   ↕  ↕  ↕  ↕
    M1 M5 M15 H1 H4 D1 (internal)

Max candles per request: 5000.
Prices: mid (average of bid/ask) — suitable for gap detection.
"""

import time
import requests
import pandas as pd
import numpy as np
from datetime import datetime, timezone
from typing import Optional, Dict, List

from src.utils.logger import get_logger
from config.settings import (
    OANDA_API_URL,
    OANDA_TOKEN,
    OANDA_ACCOUNT_ID,
    OANDA_INSTRUMENTS,
)

logger = get_logger(__name__)

# ─── GRANULARITY MAP ─────────────────────────────────────────────────────────
# Our internal TF label → OANDA granularity string
TF_TO_OANDA = {
    "M1":  "M1",
    "M5":  "M5",
    "M15": "M15",
    "M30": "M30",
    "H1":  "H1",
    "H4":  "H4",
    "D1":  "D",     # OANDA uses "D" not "D1"
    "W":   "W",
}

MAX_CANDLES_PER_REQUEST = 5000


class OandaConnector:
    """
    OANDA REST API connector.
    Thread-safe for single-threaded scanner use.
    """

    def __init__(self):
        self._session  = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {OANDA_TOKEN}",
            "Content-Type":  "application/json",
            "Accept-Datetime-Format": "RFC3339",
        })
        self._account_id: Optional[str] = OANDA_ACCOUNT_ID or None
        self._price_cache: Dict[str, float] = {}

    # ─── CONNECTION ──────────────────────────────────────────────────────────

    def connect(self) -> bool:
        """Verify credentials and fetch account ID if not set."""
        try:
            r = self._session.get(f"{OANDA_API_URL}/accounts", timeout=10)
            if r.status_code != 200:
                logger.error(f"OANDA auth failed: {r.status_code} {r.text[:200]}")
                return False

            data = r.json()
            accounts = data.get("accounts", [])
            if not accounts:
                logger.error("No OANDA accounts found.")
                return False

            if not self._account_id:
                self._account_id = accounts[0]["id"]

            logger.info(f"OANDA connected | Account: {self._account_id}")
            return True

        except Exception as e:
            logger.error(f"OANDA connect error: {e}")
            return False

    def disconnect(self):
        self._session.close()
        logger.info("OANDA session closed.")

    def is_connected(self) -> bool:
        try:
            r = self._session.get(f"{OANDA_API_URL}/accounts", timeout=5)
            return r.status_code == 200
        except Exception:
            return False

    def reconnect(self) -> bool:
        logger.info("OANDA reconnect...")
        return self.connect()

    # ─── OANDA INSTRUMENT LOOKUP ─────────────────────────────────────────────

    def _oanda_instrument(self, symbol: str) -> str:
        """Map internal symbol (DE40) → OANDA instrument name (DE30_EUR)."""
        return OANDA_INSTRUMENTS.get(symbol, symbol)

    # ─── OHLCV FETCH ─────────────────────────────────────────────────────────

    def get_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        n_candles: int = 500,
    ) -> Optional[pd.DataFrame]:
        """
        Fetch OHLCV candles from OANDA.

        Returns DataFrame with columns:
            time (UTC-aware), open, high, low, close, volume

        OANDA returns 'complete' flag per candle — the current (live) candle
        is excluded unless it is the only one. This ensures gap detection
        uses only closed candles.
        """
        gran = TF_TO_OANDA.get(timeframe)
        if gran is None:
            logger.error(f"Unknown timeframe: {timeframe}")
            return None

        instrument = self._oanda_instrument(symbol)
        n_candles  = min(n_candles, MAX_CANDLES_PER_REQUEST)

        params = {
            "count":       n_candles,
            "granularity": gran,
            "price":       "M",       # mid prices
        }

        try:
            url = f"{OANDA_API_URL}/instruments/{instrument}/candles"
            r   = self._session.get(url, params=params, timeout=15)

            if r.status_code == 404:
                logger.warning(f"Instrument not found: {instrument} ({symbol})")
                return None
            if r.status_code != 200:
                logger.warning(f"OANDA candles error: {r.status_code} | {instrument} {timeframe}")
                logger.debug(r.text[:300])
                return None

            candles = r.json().get("candles", [])
            if not candles:
                logger.warning(f"No candles: {instrument} {timeframe}")
                return None

            rows = []
            for c in candles:
                # Skip incomplete (live) candle — avoid partial data in detection
                if not c.get("complete", True):
                    continue
                mid = c.get("mid", {})
                rows.append({
                    "time":   pd.Timestamp(c["time"]),
                    "open":   float(mid.get("o", 0)),
                    "high":   float(mid.get("h", 0)),
                    "low":    float(mid.get("l", 0)),
                    "close":  float(mid.get("c", 0)),
                    "volume": int(c.get("volume", 0)),
                    "spread": 0,
                })

            if not rows:
                logger.warning(f"All candles incomplete: {instrument} {timeframe}")
                return None

            df = pd.DataFrame(rows)
            df["time"] = pd.to_datetime(df["time"], utc=True)
            df = df.sort_values("time").reset_index(drop=True)

            logger.debug(f"Fetched {len(df)} candles | {instrument} {timeframe}")
            return df

        except Exception as e:
            logger.error(f"OANDA get_ohlcv error: {instrument} {timeframe} | {e}")
            return None

    # ─── CURRENT PRICE ───────────────────────────────────────────────────────

    def get_current_price(self, symbol: str) -> Optional[Dict[str, float]]:
        """
        Fetch live bid/ask for symbol.
        Uses pricing endpoint if account ID available, else latest candle.
        """
        instrument = self._oanda_instrument(symbol)

        # Primary: pricing endpoint (requires account)
        if self._account_id:
            try:
                url    = f"{OANDA_API_URL}/accounts/{self._account_id}/pricing"
                params = {"instruments": instrument}
                r      = self._session.get(url, params=params, timeout=8)
                if r.status_code == 200:
                    prices = r.json().get("prices", [])
                    if prices:
                        p   = prices[0]
                        bid = float(p.get("bids", [{"price": 0}])[0]["price"])
                        ask = float(p.get("asks", [{"price": 0}])[0]["price"])
                        mid = (bid + ask) / 2
                        return {"bid": bid, "ask": ask, "last": mid}
            except Exception as e:
                logger.debug(f"Pricing endpoint error: {e}")

        # Fallback: latest M5 candle close
        df = self.get_ohlcv(symbol, "M5", n_candles=2)
        if df is not None and not df.empty:
            price = df["close"].iloc[-1]
            return {"bid": price, "ask": price, "last": price}

        return None

    def get_symbol_info(self, symbol: str) -> Optional[Dict]:
        """Returns basic symbol metadata (pip size etc.)."""
        return {"digits": 5, "point": self._pip_size_fallback(symbol)}

    def get_pip_size(self, symbol: str) -> float:
        """Estimate pip size from symbol type."""
        if symbol in self._price_cache:
            return self._price_cache[symbol]
        val = self._pip_size_fallback(symbol)
        self._price_cache[symbol] = val
        return val

    def _pip_size_fallback(self, symbol: str) -> float:
        """Heuristic pip size — OANDA doesn't expose this simply."""
        upper = symbol.upper()
        if "JPY" in upper or "JP225" in upper:
            return 0.01
        if any(upper.startswith(p) for p in ("XAU",)):
            return 0.01
        if any(upper.startswith(p) for p in ("XAG",)):
            return 0.001
        if any(p in upper for p in ("US30", "SPX", "NAS", "DE30", "UK100",
                                     "AU200", "BCO", "WTICO")):
            return 0.01
        return 0.00001  # FX default

    def warmup_pip_cache(self, symbols: list) -> Dict[str, float]:
        """Pre-compute pip sizes for all symbols."""
        result = {}
        for sym in symbols:
            result[sym] = self.get_pip_size(sym)
        for sym, pip in result.items():
            logger.info(f"  {sym:<12} pip = {pip}")
        return result


# ─── SINGLETON ───────────────────────────────────────────────────────────────

_connector: Optional[OandaConnector] = None


def get_connector() -> OandaConnector:
    global _connector
    if _connector is None:
        _connector = OandaConnector()
    return _connector
