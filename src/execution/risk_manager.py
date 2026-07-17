# src/execution/risk_manager.py

"""
Risk Manager
============
Position sizing + stop/take-profit calculation for the LIQUEX execution bot.

Sizing model:
    risk_amount   = account_balance * RISK_PER_TRADE_PCT
    stop_distance = ATR(14, zone_timeframe) * ATR_MULTIPLIER[zone_timeframe]
    value_per_pt  = trade_tick_value / trade_tick_size   (currency per 1.0 price unit, per 1 lot)
    loss_per_lot  = stop_distance * value_per_pt
    lots          = risk_amount / loss_per_lot            (snapped to broker volume step)

R:R is fixed at RR_RATIO (default 1:3) — take profit is always a multiple of
the stop distance, never adjusted independently. No position cap: each trade
is sized against current BALANCE independently of other open positions.
"""

from dataclasses import dataclass
from typing import Optional

from src.utils.logger import get_logger
from config.settings import RISK_PER_TRADE_PCT, RR_RATIO, ATR_MULTIPLIER

logger = get_logger(__name__)


@dataclass
class TradePlan:
    symbol:         str
    direction:      str       # "BUY" | "SELL"
    entry:          float
    stop_loss:      float
    take_profit:    float
    stop_distance:  float
    lot_size:       float
    risk_amount:    float
    tick_value:     float
    point:          float


def calculate_stop_distance(atr_value: float, timeframe: str) -> float:
    """Stop distance in price units = ATR(14) x per-timeframe multiplier."""
    mult = ATR_MULTIPLIER.get(timeframe, 2.0)
    return max(0.0, atr_value * mult)


def calculate_lot_size(
    balance:              float,
    stop_distance_price:  float,
    tick_value:            float,
    tick_size:             float,
    volume_step:           float = 0.01,
    volume_min:            float = 0.01,
    volume_max:            float = 100.0,
) -> float:
    """
    Lot size such that a full stop-out loses exactly RISK_PER_TRADE_PCT of balance.
    Snapped to the broker's volume step and clamped to [volume_min, volume_max].
    """
    if stop_distance_price <= 0 or tick_size <= 0 or tick_value <= 0:
        logger.warning(
            f"Invalid sizing inputs — stop_dist={stop_distance_price}, "
            f"tick_size={tick_size}, tick_value={tick_value}. Sizing 0."
        )
        return 0.0

    risk_amount              = balance * (RISK_PER_TRADE_PCT / 100)
    value_per_point_per_lot  = tick_value / tick_size
    loss_per_lot             = stop_distance_price * value_per_point_per_lot

    if loss_per_lot <= 0:
        return 0.0

    lots = risk_amount / loss_per_lot
    lots = round(lots / volume_step) * volume_step
    lots = max(volume_min, min(volume_max, lots))
    return round(lots, 2)


def build_trade_plan(
    symbol:        str,
    direction:     str,
    entry_price:   float,
    atr_value:     float,
    timeframe:     str,
    balance:       float,
    tick_value:    float,
    tick_size:     float,
    volume_step:   float,
    volume_min:    float,
    volume_max:    float,
    point:         float,
) -> Optional[TradePlan]:
    """Build a complete, risk-sized trade plan. Returns None if not tradeable."""
    stop_distance = calculate_stop_distance(atr_value, timeframe)
    if stop_distance <= 0:
        logger.warning(f"{symbol}: zero/invalid stop distance — skipping.")
        return None

    if direction == "BUY":
        stop_loss   = entry_price - stop_distance
        take_profit = entry_price + stop_distance * RR_RATIO
    elif direction == "SELL":
        stop_loss   = entry_price + stop_distance
        take_profit = entry_price - stop_distance * RR_RATIO
    else:
        logger.warning(f"{symbol}: invalid direction '{direction}' for trade plan.")
        return None

    lots = calculate_lot_size(
        balance=balance,
        stop_distance_price=stop_distance,
        tick_value=tick_value,
        tick_size=tick_size,
        volume_step=volume_step,
        volume_min=volume_min,
        volume_max=volume_max,
    )
    if lots <= 0:
        logger.warning(f"{symbol}: computed lot size is 0 — skipping trade.")
        return None

    risk_amount = balance * (RISK_PER_TRADE_PCT / 100)

    plan = TradePlan(
        symbol=symbol,
        direction=direction,
        entry=round(entry_price, 5),
        stop_loss=round(stop_loss, 5),
        take_profit=round(take_profit, 5),
        stop_distance=round(stop_distance, 5),
        lot_size=lots,
        risk_amount=round(risk_amount, 2),
        tick_value=tick_value,
        point=point,
    )
    logger.info(
        f"Trade plan | {symbol} {direction} | Entry {plan.entry} | "
        f"SL {plan.stop_loss} | TP {plan.take_profit} | "
        f"Lots {plan.lot_size} | Risk ${plan.risk_amount} ({RISK_PER_TRADE_PCT}%)"
    )
    return plan
