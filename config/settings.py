# config/settings.py

import os
from dotenv import load_dotenv

load_dotenv()

# ─── TELEGRAM ────────────────────────────────────────────────────────────────
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
TELEGRAM_CHAT_ID   = os.getenv("TELEGRAM_CHAT_ID",   "YOUR_CHAT_ID_HERE")

# ─── OANDA REST API ───────────────────────────────────────────────────────────
OANDA_API_URL    = os.getenv("OANDA_API_URL",  "https://api-fxpractice.oanda.com/v3")
OANDA_TOKEN      = os.getenv("OANDA_TOKEN",    "37ee33b35f88e073a08d533849f7a24b-524c89ef15f36cfe532f0918a6aee4c2")
OANDA_ACCOUNT_ID = os.getenv("OANDA_ACCOUNT_ID", "")  # Auto-fetched on connect if blank

# Internal symbol → OANDA instrument name
# OANDA naming: BASE_QUOTE  e.g. EUR_USD, XAU_USD, DE30_EUR
OANDA_INSTRUMENTS = {
    # ── ACTIVE ───────────────────────────────────────────────────────────────
    # Major Indices
    "DE40":   "DE30_EUR",     # DAX 40
    "US500":  "SPX500_USD",   # S&P 500
    "US30":   "US30_USD",     # Dow Jones
    "USTEC":  "NAS100_USD",   # NASDAQ 100
    "UK100":  "UK100_GBP",    # FTSE 100
    "EU50":   "EU50_EUR",     # EuroStoxx 50
    # Precious Metals
    "XAUUSD": "XAU_USD",      # Gold
    "XAGUSD": "XAG_USD",      # Silver

    # ── INACTIVE (commented out — uncomment to re-enable) ────────────────────
    # "JP225":  "JP225_USD",  # Nikkei 225
    # "AUS200": "AU200_AUD",  # ASX 200
    # "XTIUSD": "WTICO_USD",  # WTI Crude Oil
    # "XBRUSD": "BCO_USD",    # Brent Crude Oil
    # "EURUSD": "EUR_USD",    # Euro / USD
    # "GBPUSD": "GBP_USD",    # GBP / USD
    # "USDJPY": "USD_JPY",    # USD / JPY
    # "AUDUSD": "AUD_USD",    # AUD / USD
    # "USDCAD": "USD_CAD",    # USD / CAD
    # "NZDUSD": "NZD_USD",    # NZD / USD
    # "USDCHF": "USD_CHF",    # USD / CHF
    # "GBPJPY": "GBP_JPY",    # GBP / JPY
}

# ─── MT5 CONNECTION (legacy — not used, kept for reference) ───────────────────
MT5_LOGIN    = int(os.getenv("MT5_LOGIN", "0"))
MT5_PASSWORD = os.getenv("MT5_PASSWORD", "")
MT5_SERVER   = os.getenv("MT5_SERVER", "")
MT5_PATH     = os.getenv("MT5_PATH", "")

# ─── ASSETS ───────────────────────────────────────────────────────────────────
# Active universe — focused on major indices + precious metals.
# To re-enable any asset: uncomment both its ASSETS entry and OANDA_INSTRUMENTS entry above.
ASSETS = {
    # ── ACTIVE ───────────────────────────────────────────────────────────────
    # Major Indices
    "DE40":   {"description": "DAX 40",        "type": "index"},
    "US500":  {"description": "S&P 500",        "type": "index"},
    "US30":   {"description": "Dow Jones",      "type": "index"},
    "USTEC":  {"description": "NASDAQ 100",     "type": "index"},
    "UK100":  {"description": "FTSE 100",       "type": "index"},
    "EU50":   {"description": "EuroStoxx 50",   "type": "index"},
    # Precious Metals
    "XAUUSD": {"description": "Gold",           "type": "commodity"},
    "XAGUSD": {"description": "Silver",         "type": "commodity"},

    # ── INACTIVE (uncomment to re-enable) ────────────────────────────────────
    # "JP225":  {"description": "Nikkei 225",   "type": "index"},
    # "AUS200": {"description": "ASX 200",      "type": "index"},
    # "XTIUSD": {"description": "WTI Crude",    "type": "commodity"},
    # "XBRUSD": {"description": "Brent Crude",  "type": "commodity"},
    # "EURUSD": {"description": "EUR/USD",      "type": "fx"},
    # "GBPUSD": {"description": "GBP/USD",      "type": "fx"},
    # "USDJPY": {"description": "USD/JPY",      "type": "fx"},
    # "AUDUSD": {"description": "AUD/USD",      "type": "fx"},
    # "USDCAD": {"description": "USD/CAD",      "type": "fx"},
    # "NZDUSD": {"description": "NZD/USD",      "type": "fx"},
    # "USDCHF": {"description": "USD/CHF",      "type": "fx"},
    # "GBPJPY": {"description": "GBP/JPY",      "type": "fx"},
}

# ─── TIMEFRAME HIERARCHY ──────────────────────────────────────────────────────
# Detection : M5 → D1  — institutional gap detection across all TFs
# Confirmation: H1      — verify zone still untested / reduce stale scores
# Execution : M5        — proximity trigger (price within PROXIMITY_PCT of zone)
# Entry charts: H1 + M15 — zoom-in context charts sent with every proximity alert

DETECTION_TIMEFRAMES    = ["M5", "M15", "H1", "H4", "D1"]  # Gap detection: M5 → D1
CONFIRMATION_TIMEFRAMES = ["H1"]                            # Verify zone still untested
EXECUTION_TIMEFRAMES    = ["M5"]                            # Proximity trigger TF

# Multi-TF chart views sent WITH each proximity alert
# Gives structural + entry context in one alert package
ALERT_ENTRY_TIMEFRAMES  = ["H1", "M15"]                    # Entry-context charts per alert

ALL_TIMEFRAMES = DETECTION_TIMEFRAMES + CONFIRMATION_TIMEFRAMES + EXECUTION_TIMEFRAMES

# Candle lookback per timeframe — must cover weeks of history
CANDLE_LOOKBACK = {
    "M1":  1000,   # ~17 hours
    "M5":  1000,   # ~3.5 days
    "M15": 1000,   # ~10 days
    "H1":  720,    # 30 days
    "H4":  500,    # ~83 days (~3 months)
    "D1":  250,    # ~1 year
}

# ─── INSTITUTIONAL GAP QUALIFICATION ─────────────────────────────────────────
# These thresholds filter for MAJOR institutional gaps only.
# Not every FVG qualifies. Most won't. That's intentional.

# Minimum gap size as % of price — must be significant
# Regular M1 noise: ~0.02-0.05%. Institutional events: 0.30-2.0%+
MIN_GAP_PCT = {
    "D1":  0.50,   # Daily gap: minimum 0.5% — major event only
    "H4":  0.35,   # 4H gap: minimum 0.35%
    "H1":  0.20,   # 1H gap: 0.20% minimum
    "M15": 0.15,
    "M5":  0.10,
    "M1":  0.08,
}

# Volume spike multiplier vs rolling average
# ICMarkets CFD indices use TICK VOLUME — spikes are compressed vs real exchange vol.
# ICMarkets CFD tick volume notes (empirically calibrated from real data):
# D1: daily tick vol barely spikes — Gold max 2.18×, DAX max 4.47×. Use asset-aware threshold.
# H4: intraday spikes more visible. 2.5× catches top ~4% of candles on DAX.
# Lower timeframes: volume more reactive, can hold higher thresholds.
VOLUME_SPIKE_MULTIPLIER = {
    "D1":  1.5,    # D1 tick vol compressed — real spikes top out at ~2x on commodities/FX
    "H4":  2.4,    # Lowered from 2.5 — catches tariff-shock candles at 2.50× (Mar 23)
    "H1":  2.2,
    "M15": 2.5,
    "M5":  2.8,
    "M1":  3.0,
}

# Rolling window for average volume calculation
VOLUME_AVG_WINDOW = 20

# ATR multiplier: spike candle body must be > N * ATR
# D1: reduced to 1.5 — daily ATR is large, genuine macro candles rarely hit 2×
# H4: 2.0 is calibrated — tariff-shock candles (Mar 20, 2.35×) pass cleanly
ATR_MULTIPLIER = {
    "D1":  1.5,    # Was 2.0 — D1 ATR elevated during macro regime, need 1.5× to catch genuine gaps
    "H4":  2.0,    # Calibrated — 3 real zones detected on DE40 H4
    "H1":  1.8,
    "M15": 2.0,
    "M5":  2.2,
    "M1":  2.5,
}
ATR_PERIOD = 14

# Minimum age of gap before alerting (candles on detection timeframe)
# Must be old enough to confirm zone untested for meaningful time
MIN_GAP_AGE_CANDLES = {
    "D1":  2,    # At least 2 daily candles old (2+ days)
    "H4":  6,    # At least 6 × 4H candles (24+ hours)
    "H1":  12,   # At least 12 hours
    "M15": 16,   # At least 4 hours
    "M5":  48,   # At least 4 hours
    "M1":  60,   # At least 1 hour
}

# Maximum gap age (candles) — stop tracking very stale zones
MAX_GAP_AGE_CANDLES = {
    "D1":  120,  # ~6 months
    "H4":  500,  # ~83 days
    "H1":  720,  # 30 days
    "M15": 960,  # 10 days
    "M5":  1000, # ~3.5 days
    "M1":  1000, # ~17 hours (only keeps very recent M1 gaps)
}

# ─── INSTITUTIONAL SCORING ────────────────────────────────────────────────────
# Each gap is scored 0-100. Only gaps above MIN_INSTITUTION_SCORE are tracked.
# Score components:
#   - Volume ratio score      (40 points max)
#   - Gap size score          (30 points max)
#   - Timeframe weight        (20 points max)
#   - Untested depth score    (10 points max)

MIN_INSTITUTIONAL_SCORE = 70    # Below this = ignored. HIGH conviction only (70+ = HIGH/PRIME grade).

TIMEFRAME_WEIGHT = {
    "D1":  20,   # Daily gaps = highest weight — major macro events
    "H4":  17,   # 4H gaps — strong institutional flow
    "H1":  12,   # 1H gaps — intraday institutional
    "M15": 7,    # 15M gaps — short-term imbalances
    "M5":  5,    # 5M gaps — intraday precision zones (new)
    "M1":  2,    # 1M gaps — noise (not in detection TFs)
}

# ─── PROXIMITY ALERT ──────────────────────────────────────────────────────────
# Alert fires when current price approaches a tracked institutional zone.
# Tighter threshold = higher conviction trade, fewer false alerts.
PROXIMITY_PCT = 1.0             # Within 1.0% of zone boundary — alerts fire early enough to act

# ─── MULTI-TIMEFRAME REQUIREMENT ─────────────────────────────────────────────
# M1/M5/M15 alerts ONLY fire if the zone is also confirmed on a higher TF.
# This prevents noise alerts from low-TF gaps.
REQUIRE_HTF_CONFIRMATION = True   # Must have H4 or D1 gap in same price zone

# Price tolerance for HTF confirmation match (% overlap)
HTF_CONFIRMATION_TOLERANCE_PCT = 0.50  # 50% overlap = confirmed

# ─── SESSION WINDOWS (UTC) ────────────────────────────────────────────────────
SESSION_WINDOWS = {
    "asia_open":    {"start": "00:00", "end": "02:00"},
    "pre_uk":       {"start": "06:30", "end": "08:00"},
    "uk_open":      {"start": "08:00", "end": "09:30"},
    "pre_us":       {"start": "12:30", "end": "13:30"},
    "us_open":      {"start": "13:30", "end": "15:00"},
    "weekend_open": {"start": "21:00", "end": "23:00"},  # Sunday only
}

# ─── EXECUTION BOT (MT5 LIVE/DEMO AUTO-TRADER) ────────────────────────────────
# Same detection/confirmation logic as the Telegram scanner (main.py).
# bot.py adds Phase 4: risk-sized market execution on MT5, gated to session
# opens only. No news-event filter — session gate is the sole execution window.

# Trading universe — indices only. Subset of ASSETS above.
EXECUTION_ASSETS = ["DE40", "US500", "US30", "USTEC", "EU50"]

# Sessions (labels from src.utils.helpers.session_label) during which the bot
# is allowed to fire orders. Detection/tracking still runs 24/7 — this only
# gates execution.
EXECUTION_SESSIONS = ["UK Open", "US Open"]

# Broker symbol name candidates per asset — MT5 broker naming varies
# (e.g. "DE40.cash" vs "GER40"). Resolver tries these in order at startup,
# then falls back to fuzzy match against mt5.symbols_get(). Resolved map is
# cached to MT5_SYMBOL_MAP_FILE — edit that file directly to force an override.
MT5_SYMBOL_CANDIDATES = {
    "DE40":   ["DE40", "DE40.cash", "DE40Cash", "GER40", "GER40.cash", "DAX40", "DAX", "GERMANY40"],
    "US500":  ["US500", "US500.cash", "US500Cash", "SP500", "SPX500", "S&P500"],
    "US30":   ["US30", "US30.cash", "US30Cash", "DJ30", "DOW30", "WS30"],
    "USTEC":  ["USTEC", "USTEC.cash", "USTECCash", "NAS100", "NASDAQ100", "US100"],
    "EU50":   ["EU50", "EU50.cash", "EU50Cash", "STOXX50", "STOXX50E", "ESTX50", "EUSTX50"],
}
MT5_SYMBOL_MAP_FILE = "config/mt5_symbol_map.json"

# ─── RISK MANAGEMENT ──────────────────────────────────────────────────────────
RISK_PER_TRADE_PCT = 1.0     # % of account BALANCE risked per trade — no open position cap
RR_RATIO            = 3.0    # Fixed reward:risk. TP = RR_RATIO x stop distance.
# Stop distance = ATR(14) x ATR_MULTIPLIER[zone_timeframe] — reuses detection config above.

MT5_MAGIC_NUMBER     = 774411          # Unique EA id tagging this bot's orders
MT5_DEVIATION_POINTS = 20              # Max slippage tolerance on market orders
MT5_ORDER_COMMENT    = "LIQUEX-GapFill"

# ─── SCANNER ──────────────────────────────────────────────────────────────────
SCAN_INTERVAL_SECONDS  = 60
ALERT_COOLDOWN_MINUTES = 45      # Cooldown between alerts per zone

# 30-minute periodic digest — sends zone summary + charts to Telegram
DIGEST_INTERVAL_MINUTES  = 30
DIGEST_MAX_DISTANCE_PCT  = 8.0   # Include zones within 8% of current price

# ─── CHART SNAPSHOT ───────────────────────────────────────────────────────────
CHART_CANDLES_DISPLAY = 150
CHART_OUTPUT_DIR      = "outputs/charts"
CHART_DPI             = 150

# ─── LOGGING ──────────────────────────────────────────────────────────────────
LOG_LEVEL = "INFO"
LOG_DIR   = "logs"
