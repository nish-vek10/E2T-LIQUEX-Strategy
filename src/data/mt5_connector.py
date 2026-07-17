# src/data/mt5_connector.py

import pandas as pd
import numpy as np
from datetime import datetime, timezone
from typing import Optional, List, Dict

from src.utils.logger import get_logger
from config.settings import (
    MT5_LOGIN, MT5_PASSWORD, MT5_SERVER, MT5_PATH,
)

logger = get_logger(__name__)

# MT5 timeframe map
TF_MAP: Dict[str, int] = {}

try:
    import MetaTrader5 as mt5
    TF_MAP = {
        "M1":  mt5.TIMEFRAME_M1,
        "M5":  mt5.TIMEFRAME_M5,
        "M15": mt5.TIMEFRAME_M15,
        "M30": mt5.TIMEFRAME_M30,
        "H1":  mt5.TIMEFRAME_H1,
        "H4":  mt5.TIMEFRAME_H4,
        "D1":  mt5.TIMEFRAME_D1,
    }
    MT5_AVAILABLE = True
except ImportError:
    logger.warning("MetaTrader5 package not installed. Running in simulation mode.")
    MT5_AVAILABLE = False


class MT5Connector:
    """Handles all MT5 data fetching with connection management."""

    def __init__(self):
        self._connected = False
        self._pip_cache: Dict[str, float] = {}   # symbol → point size (cached)

    # ─── CONNECTION ──────────────────────────────────────────────────────────

    def connect(self) -> bool:
        if not MT5_AVAILABLE:
            logger.warning("MT5 not available. Using simulation mode.")
            return False

        kwargs = {}
        if MT5_PATH:
            kwargs["path"] = MT5_PATH

        if not mt5.initialize(**kwargs):
            logger.error(f"MT5 initialize failed: {mt5.last_error()}")
            return False

        if MT5_LOGIN and MT5_PASSWORD and MT5_SERVER:
            auth = mt5.login(MT5_LOGIN, password=MT5_PASSWORD, server=MT5_SERVER)
            if not auth:
                logger.error(f"MT5 login failed: {mt5.last_error()}")
                return False

        info = mt5.terminal_info()
        logger.info(f"MT5 connected: {info.name} | Build {info.build}")
        self._connected = True
        return True

    def disconnect(self):
        if MT5_AVAILABLE and self._connected:
            mt5.shutdown()
            self._connected = False
            logger.info("MT5 disconnected.")

    def is_connected(self) -> bool:
        if not MT5_AVAILABLE:
            return False
        try:
            return mt5.terminal_info() is not None
        except Exception:
            return False

    def reconnect(self) -> bool:
        logger.info("Attempting MT5 reconnect...")
        self.disconnect()
        return self.connect()

    # ─── DATA FETCH ──────────────────────────────────────────────────────────

    def get_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        n_candles: int = 500,
    ) -> Optional[pd.DataFrame]:
        """
        Fetch OHLCV data from MT5.
        Returns DataFrame with columns: time, open, high, low, close, tick_volume, spread.
        Returns None on failure.
        """
        if not MT5_AVAILABLE or not self.is_connected():
            return self._simulate_ohlcv(symbol, timeframe, n_candles)

        tf = TF_MAP.get(timeframe)
        if tf is None:
            logger.error(f"Unknown timeframe: {timeframe}")
            return None

        rates = mt5.copy_rates_from_pos(symbol, tf, 0, n_candles)
        if rates is None or len(rates) == 0:
            logger.warning(f"No data: {symbol} {timeframe} | {mt5.last_error()}")
            return None

        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
        df = df.rename(columns={"tick_volume": "volume"})
        df = df[["time", "open", "high", "low", "close", "volume", "spread"]]
        df = df.sort_values("time").reset_index(drop=True)
        return df

    def get_current_price(self, symbol: str) -> Optional[Dict[str, float]]:
        """Returns bid/ask/last for symbol."""
        if not MT5_AVAILABLE or not self.is_connected():
            return None
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            return None
        return {"bid": tick.bid, "ask": tick.ask, "last": tick.last}

    def get_symbol_info(self, symbol: str) -> Optional[Dict]:
        """Returns symbol metadata."""
        if not MT5_AVAILABLE or not self.is_connected():
            return {"digits": 5, "point": 0.00001}
        info = mt5.symbol_info(symbol)
        if info is None:
            return None
        return {
            "digits":            info.digits,
            "point":             info.point,
            "trade_tick_size":   info.trade_tick_size,
            "currency_base":     info.currency_base,
            "currency_profit":   info.currency_profit,
        }

    def get_pip_size(self, symbol: str) -> float:
        """
        Return pip/point size for symbol — fetched live from broker and cached.
        Falls back to sensible defaults if MT5 unavailable.
        No hardcoding. Broker is always authoritative.
        """
        if symbol in self._pip_cache:
            return self._pip_cache[symbol]

        if MT5_AVAILABLE and self.is_connected():
            info = mt5.symbol_info(symbol)
            if info is not None:
                point = info.point
                self._pip_cache[symbol] = point
                logger.debug(f"Pip size fetched: {symbol} → {point}")
                return point

        # Fallback defaults (only if MT5 unreachable)
        fallbacks = {
            "fx":        0.0001,
            "jpy_pair":  0.01,
            "index":     1.0,
            "commodity": 0.01,
        }
        sym_upper = symbol.upper()
        if "JPY" in sym_upper:
            default = fallbacks["jpy_pair"]
        elif any(sym_upper.startswith(p) for p in ("EURUSD","GBPUSD","AUDUSD","NZDUSD","USDCAD","USDCHF")):
            default = fallbacks["fx"]
        elif any(sym_upper.startswith(p) for p in ("XAU","XAG","XTI","XBR")):
            default = fallbacks["commodity"]
        else:
            default = fallbacks["index"]

        logger.warning(f"MT5 unavailable for pip size: {symbol} → using fallback {default}")
        self._pip_cache[symbol] = default
        return default

    def warmup_pip_cache(self, symbols: list) -> Dict[str, float]:
        """
        Pre-fetch pip sizes for all symbols on startup.
        Logs a clean table so you can verify broker values.
        """
        logger.info("Fetching pip sizes from broker...")
        result = {}
        for sym in symbols:
            result[sym] = self.get_pip_size(sym)
        for sym, pip in result.items():
            logger.info(f"  {sym:<12} point = {pip}")
        return result

    # ─── SIMULATION (no MT5) ─────────────────────────────────────────────────

    def _simulate_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        n_candles: int,
    ) -> pd.DataFrame:
        """Generate synthetic OHLCV for dev/testing without MT5."""
        np.random.seed(hash(symbol + timeframe) % (2**31))
        base_price = {"GER40": 23500, "SP500": 6600, "XAUUSD": 2350,
                      "EURUSD": 1.08, "USOUSD": 83.0}.get(symbol, 1000.0)

        tf_minutes = {"M1": 1, "M5": 5, "M15": 15, "H1": 60}.get(timeframe, 1)
        now = datetime.now(tz=timezone.utc)

        rows = []
        price = base_price
        for i in range(n_candles - 1, -1, -1):
            t = pd.Timestamp(now) - pd.Timedelta(minutes=tf_minutes * i)

            # Occasional large spike (simulates news candle)
            spike = np.random.random() < 0.03
            vol_mult = np.random.uniform(3.0, 6.0) if spike else 1.0

            ret = np.random.normal(0, base_price * 0.001) * (3 if spike else 1)
            open_ = price
            close = price + ret
            high  = max(open_, close) + abs(np.random.normal(0, base_price * 0.0003))
            low   = min(open_, close) - abs(np.random.normal(0, base_price * 0.0003))
            vol   = int(np.random.uniform(800, 1200) * vol_mult)

            rows.append({
                "time":   t,
                "open":   round(open_, 5),
                "high":   round(high, 5),
                "low":    round(low, 5),
                "close":  round(close, 5),
                "volume": vol,
                "spread": 2,
            })
            price = close

        df = pd.DataFrame(rows)
        df["time"] = pd.to_datetime(df["time"], utc=True)
        return df


# Singleton
_connector: Optional[MT5Connector] = None


def get_connector() -> MT5Connector:
    global _connector
    if _connector is None:
        _connector = MT5Connector()
    return _connector
