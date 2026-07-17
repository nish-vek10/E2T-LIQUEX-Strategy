# src/execution/mt5_broker.py

"""
MT5 Broker Execution Layer
===========================
Everything that touches the broker's TRADING API — orders, positions, account
state, symbol resolution. Separate from src/data/mt5_connector.py, which only
pulls OHLCV market data. Splitting the two means a data-feed problem can never
accidentally touch order flow, and vice versa.

Symbol resolution:
    MT5 broker symbol names vary (e.g. "DE40.cash" vs "GER40" vs "DAX40").
    On connect, resolve_all_symbols() tries each candidate name in
    MT5_SYMBOL_CANDIDATES (config/settings.py), falls back to prefix and fuzzy
    matching against mt5.symbols_get(), then caches the result to
    MT5_SYMBOL_MAP_FILE. Delete that file (or edit it directly) to force
    re-resolution or a manual override.
"""

import os
import json
from typing import Optional, Dict, List
from difflib import get_close_matches

from src.utils.logger import get_logger
from config.settings import (
    MT5_LOGIN, MT5_PASSWORD, MT5_SERVER, MT5_PATH,
    MT5_SYMBOL_CANDIDATES, MT5_SYMBOL_MAP_FILE,
    MT5_MAGIC_NUMBER, MT5_DEVIATION_POINTS, MT5_ORDER_COMMENT,
)

logger = get_logger(__name__)

try:
    import MetaTrader5 as mt5
    MT5_AVAILABLE = True
except ImportError:
    logger.warning("MetaTrader5 package not installed. Execution disabled.")
    MT5_AVAILABLE = False


class MT5Broker:
    """Trading operations against a connected MT5 terminal."""

    def __init__(self):
        self._connected  = False
        self._symbol_map: Dict[str, str] = {}

    # ─── CONNECTION ──────────────────────────────────────────────────────────

    def connect(self) -> bool:
        if not MT5_AVAILABLE:
            logger.error("MT5 package unavailable — cannot execute trades.")
            return False

        kwargs = {"path": MT5_PATH} if MT5_PATH else {}
        if not mt5.initialize(**kwargs):
            logger.error(f"MT5 initialize failed: {mt5.last_error()}")
            return False

        if MT5_LOGIN and MT5_PASSWORD and MT5_SERVER:
            if not mt5.login(int(MT5_LOGIN), password=MT5_PASSWORD, server=MT5_SERVER):
                logger.error(f"MT5 login failed: {mt5.last_error()}")
                return False

        acc = mt5.account_info()
        if acc is None:
            logger.error("MT5 account_info() returned None — terminal not logged in.")
            return False

        mode = "DEMO" if acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO else "LIVE"
        logger.info(
            f"MT5 broker connected | Account {acc.login} | {acc.server} | "
            f"Balance {acc.balance:.2f} {acc.currency} | Mode {mode}"
        )
        self._connected = True
        self._load_symbol_map()
        return True

    def disconnect(self):
        if MT5_AVAILABLE and self._connected:
            mt5.shutdown()
            self._connected = False
            logger.info("MT5 broker disconnected.")

    def is_connected(self) -> bool:
        if not MT5_AVAILABLE:
            return False
        try:
            return mt5.terminal_info() is not None
        except Exception:
            return False

    # ─── ACCOUNT ─────────────────────────────────────────────────────────────

    def get_balance(self) -> float:
        acc = mt5.account_info()
        return float(acc.balance) if acc else 0.0

    def get_equity(self) -> float:
        acc = mt5.account_info()
        return float(acc.equity) if acc else 0.0

    def is_demo(self) -> bool:
        acc = mt5.account_info()
        return bool(acc and acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO)

    # ─── SYMBOL RESOLUTION ───────────────────────────────────────────────────

    def _load_symbol_map(self):
        """Load cached symbol map from disk; re-resolve anything missing/stale."""
        if os.path.exists(MT5_SYMBOL_MAP_FILE):
            try:
                with open(MT5_SYMBOL_MAP_FILE, "r") as f:
                    self._symbol_map = json.load(f)
                all_names = {s.name for s in (mt5.symbols_get() or [])}
                stale = [k for k, v in self._symbol_map.items() if v not in all_names]
                if stale:
                    logger.warning(f"Cached symbols no longer valid on this broker: {stale} — re-resolving.")
                    for k in stale:
                        self._symbol_map.pop(k, None)
                else:
                    logger.info(f"MT5 symbol map loaded from cache: {self._symbol_map}")
            except Exception as e:
                logger.warning(f"Failed reading symbol map cache: {e}")

        self._resolve_all_symbols()
        self._save_symbol_map()

    def _resolve_all_symbols(self):
        all_symbols_raw = mt5.symbols_get()
        if not all_symbols_raw:
            logger.error("mt5.symbols_get() returned nothing — is the terminal connected?")
            return
        all_names = [s.name for s in all_symbols_raw]

        for internal_name, candidates in MT5_SYMBOL_CANDIDATES.items():
            if internal_name in self._symbol_map:
                continue
            resolved = self._resolve_one(internal_name, candidates, all_names)
            if resolved:
                self._symbol_map[internal_name] = resolved
                mt5.symbol_select(resolved, True)   # ensure visible in Market Watch
                logger.info(f"Resolved {internal_name} -> {resolved}")
            else:
                logger.error(
                    f"Could NOT resolve broker symbol for {internal_name}. "
                    f"Add the correct name manually to {MT5_SYMBOL_MAP_FILE}."
                )

    @staticmethod
    def _resolve_one(internal_name: str, candidates: List[str], all_names: List[str]) -> Optional[str]:
        name_lookup = {n.upper(): n for n in all_names}

        # 1. Exact candidate match (case-insensitive)
        for c in candidates:
            if c.upper() in name_lookup:
                return name_lookup[c.upper()]

        # 2. Candidate is a prefix of a broker symbol name
        for c in candidates:
            for n in all_names:
                if n.upper().startswith(c.upper()):
                    return n

        # 3. Fuzzy fallback
        close = get_close_matches(internal_name, all_names, n=1, cutoff=0.6)
        return close[0] if close else None

    def _save_symbol_map(self):
        try:
            os.makedirs(os.path.dirname(MT5_SYMBOL_MAP_FILE) or ".", exist_ok=True)
            with open(MT5_SYMBOL_MAP_FILE, "w") as f:
                json.dump(self._symbol_map, f, indent=2)
            logger.info(f"Symbol map saved: {MT5_SYMBOL_MAP_FILE}")
        except Exception as e:
            logger.warning(f"Failed saving symbol map: {e}")

    def resolve(self, internal_name: str) -> Optional[str]:
        return self._symbol_map.get(internal_name)

    # ─── SYMBOL / TICK INFO ──────────────────────────────────────────────────

    def get_symbol_trade_info(self, broker_symbol: str) -> Optional[Dict]:
        info = mt5.symbol_info(broker_symbol)
        if info is None:
            return None
        return {
            "point":              info.point,
            "digits":             info.digits,
            "trade_tick_value":   info.trade_tick_value,
            "trade_tick_size":    info.trade_tick_size,
            "volume_step":        info.volume_step,
            "volume_min":         info.volume_min,
            "volume_max":         info.volume_max,
            "trade_stops_level":  info.trade_stops_level,
        }

    # ─── POSITIONS ───────────────────────────────────────────────────────────

    def get_open_positions(self, broker_symbol: Optional[str] = None) -> List[Dict]:
        positions = mt5.positions_get(symbol=broker_symbol) if broker_symbol else mt5.positions_get()
        if not positions:
            return []
        return [
            {
                "ticket":     p.ticket,
                "symbol":     p.symbol,
                "volume":     p.volume,
                "type":       "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL",
                "price_open": p.price_open,
                "sl":         p.sl,
                "tp":         p.tp,
                "profit":     p.profit,
                "magic":      p.magic,
            }
            for p in positions
        ]

    def has_open_position(self, broker_symbol: str) -> bool:
        return len(self.get_open_positions(broker_symbol)) > 0

    # ─── ORDER EXECUTION ─────────────────────────────────────────────────────

    def place_market_order(
        self,
        broker_symbol: str,
        direction:     str,     # "BUY" | "SELL"
        lots:          float,
        stop_loss:     float,
        take_profit:   float,
    ) -> Optional[Dict]:
        """Send a market order with native broker-side SL/TP. None on failure."""
        tick = mt5.symbol_info_tick(broker_symbol)
        if tick is None:
            logger.error(f"No tick data for {broker_symbol} — cannot execute.")
            return None

        order_type = mt5.ORDER_TYPE_BUY if direction == "BUY" else mt5.ORDER_TYPE_SELL
        price      = tick.ask if direction == "BUY" else tick.bid

        request = {
            "action":       mt5.TRADE_ACTION_DEAL,
            "symbol":       broker_symbol,
            "volume":       lots,
            "type":         order_type,
            "price":        price,
            "sl":           stop_loss,
            "tp":           take_profit,
            "deviation":    MT5_DEVIATION_POINTS,
            "magic":        MT5_MAGIC_NUMBER,
            "comment":      MT5_ORDER_COMMENT,
            "type_time":    mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }

        result = mt5.order_send(request)
        if result is None:
            logger.error(f"order_send returned None: {mt5.last_error()}")
            return None

        if result.retcode != mt5.TRADE_RETCODE_DONE:
            logger.error(
                f"Order REJECTED | {broker_symbol} {direction} {lots} lots | "
                f"Retcode {result.retcode} | {result.comment}"
            )
            return None

        logger.info(
            f"ORDER FILLED | {broker_symbol} {direction} {lots} lots | "
            f"Price {result.price} | SL {stop_loss} | TP {take_profit} | Ticket {result.order}"
        )
        return {"ticket": result.order, "price": result.price, "volume": result.volume, "retcode": result.retcode}


# Singleton
_broker: Optional[MT5Broker] = None


def get_broker() -> MT5Broker:
    global _broker
    if _broker is None:
        _broker = MT5Broker()
    return _broker
