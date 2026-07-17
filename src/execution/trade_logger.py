# src/execution/trade_logger.py

"""
Trade Execution Logger
=======================
Appends every executed trade to a structured, presentation-ready Excel log —
outputs/reports/trades_log.xlsx. One row per fill. Manager/investor readable:
clean headers, dark header fill, frozen top row, auto-sized columns.
"""

import os
from datetime import datetime, timezone

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

from src.utils.logger import get_logger

logger = get_logger(__name__)

TRADE_LOG_PATH = "outputs/reports/trades_log.xlsx"

HEADERS = [
    "Timestamp (UTC)", "Symbol", "Broker Symbol", "Direction", "Timeframe",
    "Zone Type", "Score", "Entry", "Stop Loss", "Take Profit",
    "Stop Distance", "Lots", "Risk $", "Risk %", "R:R", "Session",
    "MT5 Ticket", "Balance @ Entry", "Mode",
]


def _init_workbook() -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "Trades"
    ws.append(HEADERS)

    header_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col_idx, header in enumerate(HEADERS, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")
        ws.column_dimensions[get_column_letter(col_idx)].width = max(14, len(header) + 2)

    ws.freeze_panes = "A2"
    return wb


def log_trade(
    symbol:         str,
    broker_symbol:  str,
    direction:      str,
    timeframe:      str,
    zone_type:      str,
    score:          float,
    entry:          float,
    stop_loss:      float,
    take_profit:    float,
    stop_distance:  float,
    lots:           float,
    risk_amount:    float,
    risk_pct:       float,
    rr_ratio:       float,
    session:        str,
    ticket:         int,
    balance:        float,
    demo:           bool,
):
    """Append one executed trade row to the Excel trade log."""
    os.makedirs(os.path.dirname(TRADE_LOG_PATH), exist_ok=True)

    if os.path.exists(TRADE_LOG_PATH):
        wb = load_workbook(TRADE_LOG_PATH)
        ws = wb["Trades"]
    else:
        wb = _init_workbook()
        ws = wb["Trades"]

    ws.append([
        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        symbol, broker_symbol, direction, timeframe,
        zone_type, score, entry, stop_loss, take_profit,
        stop_distance, lots, risk_amount, risk_pct, f"1:{rr_ratio:.0f}",
        session, ticket, balance, "DEMO" if demo else "LIVE",
    ])

    wb.save(TRADE_LOG_PATH)
    logger.info(f"Trade logged: {symbol} {direction} -> {TRADE_LOG_PATH}")
