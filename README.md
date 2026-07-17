# LIQUEX — Institutional Volume Imbalance Scanner
### E2T-bradStrategy | Nish | 2026

---

## Overview

LIQUEX is a real-time institutional gap fill scanner. It detects major structural voids created by macro event candles — FOMC decisions, NFP releases, geopolitical shocks, central bank interventions — where large institutional desks left unfilled limit orders behind.

When price revisits these zones, there is a liquidity sweep. LIQUEX finds those zones across M15, H1, H4, and D1 timeframes, tracks them continuously, and fires a multi-timeframe chart alert package the moment price approaches.

**Data source:** OANDA fxPractice REST API — cross-platform, no MT5 dependency.

**Output:** Telegram alerts with annotated chart packs + 30-minute zone digests.

**You see the charts. You decide the trade.**

---

## Two Ways to Run This Strategy

| | `main.py` | `bot.py` |
|---|---|---|
| Role | Signal scanner (manual) | Auto-execution bot |
| Data feed | OANDA REST API | MT5 broker feed |
| Universe | 8 assets (indices + metals) | 5 indices only |
| Output | Telegram alerts + charts | Live MT5 orders + Telegram confirmations |
| Trade decision | You | Bot (risk-sized, session-gated) |
| Risk | N/A | 1% balance/trade, fixed ATR stop, 1:3 R:R, no position cap |

Both share the identical Phase 1/2 detection and confirmation logic (`src/scanner/gap_detector.py`, `confirm_zones_h1`). `bot.py` adds Phase 3 execution instead of Phase 3 alerting. See [Execution Bot](#execution-bot--mt5-auto-trader) below.

---

## Institutional Logic

### Why These Zones Work

When a macro event hits, a candle prints with 5–15× normal volume. Price moves so fast that institutional desks operating at $500M+ ticket sizes cannot fill all their orders at a single price. The order book is swept. Residual limit orders sit in that price zone, waiting.

These zones must eventually be revisited. Market makers and institutional desks use future sessions — UK Open, US Open, news releases — as vehicles to bring price back and complete their position fills. That is the liquidity sweep LIQUEX is designed to catch.

### What Qualifies as Institutional Grade

| Criteria | Noise FVG | Institutional Zone |
|---|---|---|
| Volume | 1.5–2× average | 5–12× average |
| Gap size | 0.02–0.05% | 0.35–2.0%+ |
| Timeframe | M1 / M5 | M15 / H1 / H4 / D1 |
| Age | Minutes | Hours to weeks |
| Trigger event | Routine session | Macro: NFP, FOMC, geopolitical |

### Institutional Score (0–100)

Every detected zone is scored. Only zones above 55 are tracked.

| Component | Max Pts | Logic |
|---|---|---|
| Volume ratio | 40 | 5× = ~20 pts · 10×+ = 40 pts |
| Gap size | 30 | 0.3% = 10 pts · 1.0%+ = 30 pts |
| Timeframe weight | 20 | D1=20 · H4=17 · H1=12 · M15=7 |
| Untested depth | 10 | Pristine (never touched) = 10 pts |

| Score | Label | Meaning |
|---|---|---|
| 80–100 | PRIME | Major macro event. Highest conviction. |
| 65–79 | HIGH | Strong institutional flow. High probability. |
| 55–64 | STANDARD | Qualifies. Use with additional confirmation. |

---

## System Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                     LIQUEX — Full Flow                       │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  PHASE 1 — DETECT  (M15, H1, H4, D1)                       │
│  ─────────────────────────────────────────────────────────  │
│  · Fetch OANDA candles for all 19 assets on each TF         │
│  · Detect Bullish/Bearish FVG + Volume Imbalance zones      │
│  · Score each zone 0–100 (vol + gap + TF weight + pristine) │
│  · Zones ≥ 55 added to gap registry                         │
│  · Filled zones excluded (price traded through midpoint)     │
│                                                             │
│  PHASE 2 — CONFIRM  (H1)                                    │
│  ─────────────────────────────────────────────────────────  │
│  · Pull H1 data for each symbol                             │
│  · Count H1 candle touches into each zone                   │
│  · >3 touches → score −15 (zone losing its pristine edge)   │
│  · Zones dropping below 55 after adjustment → removed       │
│                                                             │
│  PHASE 3 — EXECUTE  (M5 trigger)                            │
│  ─────────────────────────────────────────────────────────  │
│  · Fetch live price via OANDA pricing endpoint              │
│  · Check proximity: price within 1.0% of zone boundary?     │
│  · If yes → fire 3-chart alert package to Telegram          │
│  · Zone enters 45-min cooldown (no repeat alerts)           │
│                                                             │
│  DIGEST — every 30 minutes                                  │
│  ─────────────────────────────────────────────────────────  │
│  · Text summary of ALL open zones, ranked by score          │
│  · [NEAR] flag if within 2% · [WATCH] if within 8%         │
│  · Chart snapshot for every zone within 8% of price         │
│                                                             │
│  HEARTBEAT — every 60 scans (~1 hour)                       │
│  ─────────────────────────────────────────────────────────  │
│  · Status ping: active zones + total alerts sent            │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

### Timeframe Roles

| Timeframe | Role | Purpose |
|---|---|---|
| M5 | Detection + Execution trigger | Intraday precision zones + proximity check (fires alert when within 1%) |
| M15 | Detection | Short-term institutional imbalances |
| H1 | Detection + Confirmation | Intraday zones + pristine check |
| H4 | Detection | Primary institutional gap timeframe |
| D1 | Detection | Major macro event zones (days/weeks old) |
| H1 + M15 | Entry context charts | Zoom-in views sent with every alert |

### Trade Direction Logic

Alerts are based on the **direction of approach**, not the gap type:

| Price Position | Approach | Signal | Logic |
|---|---|---|---|
| Above gap, falling | From above | SELL | Riding price down into gap fill |
| Below gap, rising | From below | BUY | Riding price up into gap fill |
| Inside gap | Inside | WATCH | Await confirmation candle |

A bearish FVG with price rising from below = BUY (price filling the void upward).

### Session Windows (UTC)

| Session | UTC | Why |
|---|---|---|
| Weekend Open | Sun 21:00–23:00 | Weekend gap fills — fast and violent |
| Asia Open | 00:00–02:00 | Overnight imbalances swept |
| Pre-UK | 06:30–08:00 | Positioning before liquidity event |
| UK Open | 08:00–09:30 | Major volume. Banks active. |
| Pre-US | 12:30–13:30 | Positioning before US session |
| US Open | 13:30–15:00 | Highest liquidity. Sweeps decisive. |

---

## What You Receive in Telegram

### 1. Startup Message
Fires once when scanner starts. Confirms: assets, timeframes, strategy, alert trigger threshold, start time.

### 2. Proximity Alert Package (3 charts per alert)
Fires when price enters within 1.0% of a confirmed zone.

**Chart 1 — Structural View (detection TF: H4 or D1)**
Shows the full institutional zone in its native timeframe. You see where the gap formed, the candle that created it, and current price relative to the zone.

**Chart 2 — Intermediate View (H1)**
Zooms into the H1 chart showing the approach developing. Entry timing context.

**Chart 3 — Precision Entry View (M15)**
Tightest view. Shows the exact candles approaching the zone boundary. Used for entry timing and confirmation candle identification.

Each chart includes:
- Dark theme OHLCV candlesticks
- Shaded gap zone (teal = bullish, red = bearish)
- Zone top / mid / bottom lines with exact price labels
- Current price line (yellow) with live price
- Gap formation vertical marker
- Title: asset, TF, setup type, score, vol ratio, distance, session

**Alert text includes:**
- Asset + detection TF
- Setup direction: BUY SETUP or SELL SETUP
- Institutional score + grade
- Exact zone levels: top / mid / bottom
- Gap size %
- Volume ratio at formation
- Current price + distance to zone
- Candles since formation
- Formation date/time
- Session context
- Manual confirmation reminder

### 3. 30-Minute Zone Digest
Fires every 30 minutes automatically. Always arrives whether or not a proximity alert has fired.

**Text summary includes:**
- All open zones ranked by score
- Each zone: symbol, TF, label, level range, score, vol ratio, current distance, approach direction
- [NEAR] flag if within 2% of price
- [WATCH] flag if within 8% of price
- Scanner status + next digest time

**Charts included in digest:**
- One chart per open zone within 8% of current price
- Labelled NEAR ZONE or MONITORING
- Same professional dark-theme format as proximity alerts

### 4. Hourly Status Heartbeat
Clean status ping every ~60 scans:
- Active zones tracked
- Total alerts sent
- Timestamp

---

## How to Read an Alert — Manager Reference

Every alert message follows a fixed structure. This section explains each field using a real example so anyone receiving the alerts can interpret them immediately.

### Example Alert

```
MONITORING | AUS200 D1
LIQUEX ALERT
────────────────────────────────
Asset:      AUS200 · D1
Setup:      BUY SETUP
Zone:       Institutional Vol Imbalance ↓
Score:      58/100 — STANDARD
────────────────────────────────
Gap Zone
  Top    : 9130.70
  Mid    : 9068.75  ← fill target
  Bottom : 9006.80
  Size   : 2.303%
────────────────────────────────
Price Action
  Current  : 8798.70
  Distance : 2.365% from zone
  Move     : Price rising FROM BELOW → riding fill UP
────────────────────────────────
Formation Data
  Vol Ratio  : 2.5× avg volume
  HTF Conf   : Yes
  Untested   : 59% pristine
  Candles ago: 79 (D1)
  Formed     : 02 Mar 22:00 UTC
────────────────────────────────
Session:    Regular Session
Time:       25 Jun 2026 15:25 UTC
────────────────────────────────
Manual confirmation required. Await candle close + momentum shift.
```

---

### Field-by-Field Breakdown

| Field | Value (Example) | What It Means | What to Do |
|---|---|---|---|
| **Header label** | `MONITORING \| AUS200 D1` | Alert type + asset + timeframe. `NEAR ZONE` = within 2% (imminent). `MONITORING` = 2–8% away (developing). | NEAR = act today. MONITORING = watch. |
| **Asset** | `AUS200 · D1` | ASX 200 index on the Daily chart. D1 = each candle is one full trading day. | Confirms what instrument and timeframe the setup lives on. |
| **Setup** | `BUY SETUP` | Price is approaching the zone from below and is expected to fill upward. SELL SETUP = approaching from above. | Trade direction to consider once confirmed. |
| **Zone type** | `Institutional Vol Imbalance ↓` | A large single candle dropped sharply (↓) on heavy volume, leaving a price void above. Institutional desks never completed their orders in that range. | Tells you how the zone was created — the ↓/↑ arrow shows which direction the macro candle moved. |
| **Score** | `58/100 — STANDARD` | Institutional conviction score. STANDARD = 55–64. HIGH = 65–79. PRIME = 80+. | Only zones ≥55 are sent. Prefer HIGH and PRIME for higher conviction trades. |
| **Gap Zone** | `9006.80 – 9130.70` | The exact price range of the unfilled institutional void. Top = upper boundary. Bottom = lower boundary. Mid = fill target. | Place entry orders near zone boundary. Target is the mid. Stop beyond the opposite boundary. |
| **Size** | `2.303%` | Width of the gap as a percentage of price. Larger = bigger institutional imbalance. | Anything ≥0.35% on H4/D1 is significant. This 2.3% is a major gap. |
| **Current price** | `8798.70` | Live mid-price from OANDA at alert time. | Reference for where the market is right now. |
| **Distance** | `2.365% from zone` | How far current price is from the nearest zone boundary (9006.80 bottom). | Distance ≤1% = zone entry is live. 1–2% = approaching fast. 2–5% = monitor. |
| **Move** | `Price rising FROM BELOW → riding fill UP` | Price came from below the zone and is moving upward toward it. The expectation is a continued rise into and through the gap midpoint. | Confirms trade direction. "From above" = sell pressure driving into zone from above. "From below" = buy pressure driving into zone from below. |
| **Vol Ratio** | `2.5×` | The formation candle's volume was 2.5× the 20-period average at the time. Higher = stronger institutional participation. | Minimum qualifying threshold is 1.5–2.5× depending on timeframe. 5×+ is a major event. |
| **HTF Conf** | `Yes` | The zone has been verified on a higher timeframe — it is not a noise candle. Confirms the setup is structurally sound. | Always Yes for sent alerts. This is a pre-filter. |
| **Untested** | `59% pristine` | 59% of the zone's price range has never been traded through since formation. Higher = more liquidity still sitting there. 100% = completely untouched. | 100% pristine = maximum conviction. Below 50% = zone is being consumed, reduce size or skip. |
| **Candles ago** | `79 (D1)` | The gap formed 79 daily candles ago (approximately 3.5 months). | Older D1 zones are still valid — institutional orders have no expiry. Zones from major macro events (tariff shock, FOMC) can take months to fill. |
| **Formed** | `02 Mar 22:00 UTC` | The exact date and time the gap was created. | Cross-reference with economic calendar to identify the triggering event (NFP, CPI, tariffs, etc.). |
| **Session** | `Regular Session` | Which market session is active at alert time. Key sessions: UK Open (08:00–09:30 UTC), US Open (13:30–15:00 UTC), Weekend Open (Sun 21:00–23:00 UTC). | Gap fills are most decisive during UK Open and US Open when institutional volume is highest. |

---

### Reading the Chart (Annotated)

When a chart arrives with the alert, it shows:

```
┌─────────────────────────────────────────────────────┐
│  Title bar: Asset · TF | Zone type | Direction       │
│  Gap: level range (size%) | Vol: X× | Score | Dist  │
├─────────────────────────────────────────────────────┤
│                                                     │
│  ┌─────────────────── RED/TEAL SHADED BOX ────────┐ │
│  │  This is the institutional gap zone.           │ │
│  │  Dashed lines = Top / Mid / Bottom.            │ │
│  │  RED = bearish (Sell setup)                    │ │
│  │  TEAL = bullish (Buy setup)                    │ │
│  └─────────────────────────────────────────────────┘ │
│                                                     │
│  Yellow dashed vertical line = when the gap formed  │
│  Yellow horizontal line = current live price        │
│  Candlesticks = OHLC price action                   │
│                                                     │
└─────────────────────────────────────────────────────┘
```

**3 charts per proximity alert (price within 1%):**

| Chart | Timeframe | Purpose |
|---|---|---|
| Chart 1 | Detection TF (H4 or D1) | Full structural view — see the macro gap in context |
| Chart 2 | H1 | Intermediate zoom — see the approach developing hourly |
| Chart 3 | M15 | Entry precision — see the exact candles approaching the zone |

---

### Decision Pipeline — What Manager Does On Receiving an Alert

| Step | Action | Signal to Act | Signal to Skip |
|---|---|---|---|
| 1. Check header | Is it `NEAR ZONE` or `MONITORING`? | `NEAR ZONE` = within 2%, act now | `MONITORING` = watch, not yet |
| 2. Check score | Is score HIGH (65+) or PRIME (80+)? | 65+ = high conviction | Below 65 = reduce size or skip |
| 3. Check vol ratio | Is volume 5×+ at formation? | 5×+ = major institutional event | Below 3× = less institutional, more cautious |
| 4. Check pristine | Is untested >70%? | 70%+ = lots of liquidity still there | Below 50% = zone being consumed, skip |
| 5. Check session | Is it UK or US Open? | 08:00–09:30 or 13:30–15:00 UTC = best fills | Asian session fills are slower |
| 6. Check Chart 3 (M15) | Is price approaching cleanly? | Clean approach with momentum | Choppy / grinding = wait |
| 7. Confirm candle | Wait for M15 candle close into zone | Candle body entering zone + next candle up = enter | Wick tap only = wait |
| 8. Set levels | Entry near zone boundary, target at mid, stop beyond opposite boundary | Zone top/bottom/mid are in the alert text | — |

---

## Project Structure

```
E2T-bradStrategy/
│
├── main.py                      # Telegram scanner — alert-only, OANDA feed
├── bot.py                       # MT5 execution bot — live/demo auto-trader
├── test_telegram.py             # Single-asset pipeline test (DE40 default)
├── test_all_assets.py           # Full 19-asset scan with ranked output
├── debug_scan.py                # Diagnostic: vol/ATR distributions per asset
├── requirements.txt
├── .env.example                 # Credentials template
├── .env                         # Your credentials (never commit to git)
│
├── config/
│   ├── settings.py              # All thresholds, assets, timeframes, OANDA + MT5 creds
│   └── mt5_symbol_map.json      # Auto-resolved broker symbol names (bot.py, created on first run)
│
├── src/
│   ├── data/
│   │   ├── oanda_connector.py   # OANDA REST API connector (main.py data feed)
│   │   └── mt5_connector.py     # MT5 market data connector (bot.py data feed)
│   ├── scanner/
│   │   ├── gap_detector.py      # FVG + Vol Imbalance detection + scoring (shared)
│   │   ├── proximity_check.py   # Price proximity + alert cooldown manager (shared)
│   │   └── session_filter.py    # Session window detection + execution gate (shared)
│   ├── execution/
│   │   ├── mt5_broker.py        # MT5 trading ops: symbol resolve, orders, positions
│   │   ├── risk_manager.py      # 1% risk sizing, ATR stop, 1:3 R:R trade plan
│   │   └── trade_logger.py      # Executed trade log -> outputs/reports/trades_log.xlsx
│   ├── alerts/
│   │   ├── telegram_bot.py      # Telegram Bot API — alerts, digest, heartbeat, trade confirmations
│   │   └── chart_snapshot.py    # Dark-theme annotated chart PNG generator
│   └── utils/
│       ├── logger.py            # Console + daily rotating file logger
│       └── helpers.py           # UTC time, pct diff helpers
│
├── outputs/
│   ├── charts/                  # Chart PNGs saved here (auto-created)
│   └── reports/
│       └── trades_log.xlsx      # Executed trade log (bot.py, auto-created)
└── logs/                        # Daily log files (auto-created)
```

---

## Assets Covered — Active Universe (8)

Focused on major global indices and precious metals. All other assets are commented out in `config/settings.py` and can be re-enabled in one line each.

### Active

| Category | Symbol | OANDA Instrument | Description |
|---|---|---|---|
| Index | DE40 | DE30_EUR | DAX 40 |
| Index | US500 | SPX500_USD | S&P 500 |
| Index | US30 | US30_USD | Dow Jones |
| Index | USTEC | NAS100_USD | NASDAQ 100 |
| Index | UK100 | UK100_GBP | FTSE 100 |
| Index | EU50 | EU50_EUR | EuroStoxx 50 |
| Commodity | XAUUSD | XAU_USD | Gold |
| Commodity | XAGUSD | XAG_USD | Silver |

### Inactive (commented out — uncomment in `config/settings.py` to re-enable)

| Category | Symbol | OANDA Instrument | Description |
|---|---|---|---|
| Index | JP225 | JP225_USD | Nikkei 225 |
| Index | AUS200 | AU200_AUD | ASX 200 |
| Commodity | XTIUSD | WTICO_USD | WTI Crude Oil |
| Commodity | XBRUSD | BCO_USD | Brent Crude Oil |
| FX | EURUSD | EUR_USD | Euro / US Dollar |
| FX | GBPUSD | GBP_USD | British Pound / US Dollar |
| FX | USDJPY | USD_JPY | US Dollar / Japanese Yen |
| FX | AUDUSD | AUD_USD | Australian Dollar / US Dollar |
| FX | USDCAD | USD_CAD | US Dollar / Canadian Dollar |
| FX | NZDUSD | NZD_USD | New Zealand Dollar / US Dollar |
| FX | USDCHF | USD_CHF | US Dollar / Swiss Franc |
| FX | GBPJPY | GBP_JPY | British Pound / Japanese Yen |

---

## Setup Guide

### Step 1 — Install Dependencies

```powershell
cd C:\Users\ravil\PycharmProjects\E2T-bradStrategy
pip install -r requirements.txt
```

---

### Step 2 — Create Telegram Bot

1. Telegram → search `@BotFather` → `/newbot` → follow prompts → copy token
2. Create a Telegram group (e.g. `E2T-Liquex`)
3. Add your bot to the group as **Admin**
4. Send any message in the group
5. Open in browser to get the chat ID:
   ```
   https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates
   ```
6. Find `"chat":{"id":` — copy that number (groups are negative, e.g. `-1001234567890`)

---

### Step 3 — Configure Credentials

```powershell
Copy-Item .env.example .env
notepad .env
```

```env
TELEGRAM_BOT_TOKEN=7123456789:AAFxxxxxxxxxxxxxxxxxxxxx
TELEGRAM_CHAT_ID=-1001234567890

# OANDA — pre-configured in settings.py, override here if needed
OANDA_API_URL=https://api-fxpractice.oanda.com/v3
OANDA_TOKEN=your_oanda_token_here
OANDA_ACCOUNT_ID=
```

OANDA credentials are already set in `config/settings.py`. Only add to `.env` if you need to override them.

---

### Step 4 — Validate Connections

```powershell
python main.py --validate
```

Expected:
```
OANDA connected: True
Telegram OK    : True
```

---

## Running — All PowerShell Commands

### Live Scanner (production)

```powershell
# Full continuous scan — all 19 assets, every 60 seconds, digest every 30 min
python main.py

# Validate connections only — does not start scanner
python main.py --validate

# One full scan cycle then exit (also fires one digest)
python main.py --test

# Single asset only
python main.py --symbol DE40
python main.py --symbol XAUUSD

# Detection only — no execution alerts (zone mapping without Telegram alerts)
python main.py --htf-only

# Suppress digest and heartbeat messages
python main.py --quiet

# Verbose output — shows filled zones and debug info
python main.py --debug
```

---

### Pipeline Test — Single Asset

Tests the full pipeline end-to-end with real OANDA data. Fetches live DE40 data, runs detection, generates chart, sends to Telegram.

```powershell
# Test DE40 H4 (default)
python test_telegram.py

# Test specific TF
python test_telegram.py --tf D1

# Test specific asset
python test_telegram.py --symbol XAUUSD
python test_telegram.py --symbol GBPJPY --tf D1
```

---

### Full Asset Scan Test — All 19 Assets

Scans every asset on H4 + D1. Prints ranked table of all open zones. Optionally sends top N to Telegram.

```powershell
# Scan all, print results, send top 3 to Telegram
python test_all_assets.py

# Scan only — console output, no Telegram
python test_all_assets.py --send 0

# Send top 1 only
python test_all_assets.py --send 1

# High conviction zones only (score ≥ 65)
python test_all_assets.py --min-score 65

# H4 only (faster)
python test_all_assets.py --tf H4

# D1 only
python test_all_assets.py --tf D1
```

---

### Diagnostic — Threshold Calibration

Shows actual OANDA volume/ATR distributions for any asset/TF. Use when no zones are being detected to understand why and what to adjust.

```powershell
# Default: DE40 H4
python debug_scan.py

# Different asset / TF
python debug_scan.py --symbol XAUUSD --tf D1
python debug_scan.py --symbol EURUSD --tf H4

# Show top 30 spike candles
python debug_scan.py --symbol DE40 --top 30
```

---

## Configuration Reference

All settings in `config/settings.py`.

### Key Thresholds

```python
MIN_INSTITUTIONAL_SCORE  = 70      # HIGH/PRIME only — reduces noise significantly
PROXIMITY_PCT            = 1.0     # % distance from zone to trigger alert
ALERT_COOLDOWN_MINUTES   = 45      # Min time between alerts on same zone
DIGEST_INTERVAL_MINUTES  = 30      # How often 30-min digest fires
DIGEST_MAX_DISTANCE_PCT  = 8.0     # Text summary includes zones within this %
                                   # Charts only sent for zones within 2% (NEAR)
```

### Timeframes

```python
DETECTION_TIMEFRAMES    = ["M5", "M15", "H1", "H4", "D1"]  # Gap detection: M5 → D1
CONFIRMATION_TIMEFRAMES = ["H1"]                            # Pristine zone check
EXECUTION_TIMEFRAMES    = ["M5"]                            # Proximity trigger
ALERT_ENTRY_TIMEFRAMES  = ["H1", "M15"]                     # Extra charts per alert
```

### Volume Thresholds (per TF)

```python
VOLUME_SPIKE_MULTIPLIER = {
    "D1": 1.5,    # Daily — tick vol compressed, genuine spikes ~2×
    "H4": 2.4,    # 4H — catches tariff-shock candles
    "H1": 2.2,
    "M15": 2.5,
    "M5": 2.8,
}
```

### Tuning — Fewer Alerts

```python
MIN_INSTITUTIONAL_SCORE = 80       # PRIME only
VOLUME_SPIKE_MULTIPLIER = {"H4": 3.5, "D1": 2.0, ...}
MIN_GAP_PCT = {"H4": 0.50, "D1": 0.70, ...}
```

### Tuning — More Alerts

```python
MIN_INSTITUTIONAL_SCORE = 55       # STANDARD + HIGH + PRIME
PROXIMITY_PCT           = 1.5      # Alert from further away
DIGEST_MAX_DISTANCE_PCT = 12.0     # Wider net for digest text summary
```

---

## Telegram Output Reference

| Message Type | When | Content |
|---|---|---|
| Startup | On `python main.py` | Scanner config summary |
| Alert — Chart 1 | Price within 1% of zone | Detection TF chart (H4/D1) + full alert text |
| Alert — Chart 2 | Immediately after Chart 1 | H1 entry context chart |
| Alert — Chart 3 | Immediately after Chart 2 | M15 precision entry chart |
| 30-min Digest | Every 30 minutes | Zone summary text + charts for zones within 8% |
| Heartbeat | Every ~60 scans (~1 hr) | Active zone count + alerts sent |

---

## Log Files

Logs written to `logs/` daily. Format: `YYYY-MM-DD.log`.

Key log patterns to monitor:

```
[INSTITUTIONAL] SYMBOL TF | Zone label | Score | Level | Vol | Size | Formed
APPROACH ALERT  | SYMBOL TF | Zone label | Score | Price | Gap | Dist | Session
Scan #N         | Open zones: X/Y | Alerts this cycle: Z | Total alerts: N
```

---

## Architecture Notes

**Why OANDA instead of MT5**
MT5 tick volume is heavily compressed on CFD instruments — D1 Gold max ratio ~2.18× vs real institutional events at 5–10×. OANDA REST API is cross-platform (no Windows dependency), returns reliable tick volume, and supports up to 5,000 candles per request. Practice account data is identical to live market data.

**Why M5 execution trigger**
M1 generates excessive noise. M15 is too slow — price can enter and exit a zone before alert fires. M5 gives a clean approach signal with enough reaction time.

**Why 3 charts per alert**
Multi-timeframe confirmation is standard institutional practice. D1/H4 shows the structural zone. H1 shows the approach developing. M15 shows the precise entry window. A manager or reviewer sees the full picture in one alert package without switching charts manually.

**Zone fill detection**
A zone is marked filled when price trades through its midpoint (`gap_mid`). Filled zones are excluded from all alerts and digest output automatically.

**Alert cooldown**
Once an alert fires for a zone, that zone enters a 45-minute cooldown. Prevents spam on choppy approaches. After cooldown expires, zone re-enters monitoring.

**HTF confirmation requirement**
M5 execution alerts only fire when the zone originated from a detection timeframe scan. This prevents low-quality setups that appear only on noise candles from generating alerts.

---

## Important Notes

- Signal only — no auto-trading. All trade decisions are manual.
- Always confirm with: session timing, economic calendar, higher TF bias.
- OANDA practice account data matches live market hours (no simulated data).
- Scanner runs 24/7 including weekends — weekend open gaps are valid setups.
- Never commit `.env` to git.
- Logs auto-rotate daily. Check `logs/` if troubleshooting.

---

## Troubleshooting

| Issue | Cause | Fix |
|---|---|---|
| `OANDA not connected` | Wrong token or no network | Check `OANDA_TOKEN` in `settings.py` or `.env` |
| `No candles: SYMBOL TF` | Instrument not available | Check `OANDA_INSTRUMENTS` map in `settings.py` |
| `Telegram OK: False` | Wrong bot token or chat ID | Redo Telegram setup — Step 2 |
| No alerts firing | No zones within 1% proximity | Normal. Check digest for active zone distances. |
| Score 56, zone filled | Correct — excluded automatically | Filled zones never alert. Waiting for fresh zones. |
| Too many alerts | Score threshold too low | Raise `MIN_INSTITUTIONAL_SCORE` to 65 |
| No digest arriving | `--quiet` flag active | Remove `--quiet` from run command |
| Charts not in Telegram | Bot not Admin in group | Add bot as Admin, re-run `--validate` |
| `no data (OANDA)` in scan | Instrument unavailable on practice | Normal for some indices at D1 — H4 works fine |

---

## Execution Bot — MT5 Auto-Trader

`bot.py` runs the same institutional gap-fill detection as `main.py`, but instead of sending a Telegram alert for manual review, it risk-sizes and fires a live (or demo) market order on MT5. Detection and confirmation logic (Phase 1/2) are unchanged and untouched — `bot.py` only replaces Phase 3.

### Universe

Indices only. Subset of the 8-asset scanner universe:

| Symbol | Description |
|---|---|
| DE40 | DAX 40 |
| US500 | S&P 500 |
| US30 | Dow Jones |
| USTEC | NASDAQ 100 |
| EU50 | EuroStoxx 50 |

No metals, no FX, no UK100 — set in `EXECUTION_ASSETS` (`config/settings.py`).

### Execution Gate

A trade fires only when **both** are true:

1. **Proximity trigger** — price within `PROXIMITY_PCT` (1.0%) of a confirmed institutional zone on M5, direction aligned with gap-fill expectation (not `WATCH`).
2. **Session window** — current UTC time is UK Open (08:00–09:30) or US Open (13:30–15:00). `SessionFilter.is_execution_window()` enforces this.

Outside those two sessions, detection and zone tracking still run continuously — the bot just never places an order. **No economic news filter.** CPI/FOMC/GDP/NFP timing is not checked; session windows are the only execution gate, by design.

### Risk Model

```
risk_amount    = account_balance x 1%          (RISK_PER_TRADE_PCT)
stop_distance  = ATR(14, zone TF) x ATR_MULTIPLIER[zone TF]   (same table as detection)
take_profit    = entry ± stop_distance x 3      (RR_RATIO, fixed 1:3)
lots           = risk_amount / (stop_distance x tick_value / tick_size)
                 snapped to broker volume_step, clamped to [volume_min, volume_max]
```

- **No position cap.** Every valid signal is sized independently against current balance, regardless of other open positions. Since the 5 indices are correlated, concurrent signals can compound directional exposure — a known, accepted tradeoff, not an oversight.
- **SL/TP are set natively on the MT5 order.** They execute broker-side even if this process crashes or loses its network connection — no synthetic monitoring loop.
- ATR is recomputed fresh from live data at trigger time (not the zone's `atr_at_formation`, which can be weeks stale for D1/H4 zones).

### Broker Symbol Resolution

MT5 symbol names vary by broker (`DE40.cash` vs `GER40` vs `DAX40`). On first connect, `MT5Broker` tries each candidate name in `MT5_SYMBOL_CANDIDATES` (exact match → prefix match → fuzzy match against `mt5.symbols_get()`), then caches the result to `config/mt5_symbol_map.json`. Delete that file or edit it directly to force re-resolution or a manual override. Every resolution is logged on startup — check the log to confirm the bot picked the right instrument for your broker.

### Safety Gates

- **Refuses to run on a LIVE account** unless started with `--live`. Demo accounts run without confirmation.
- `--test` runs one full scan cycle in dry-run mode — complete pipeline, zero orders sent — to sanity check detection + sizing before going live.
- `--validate` checks MT5 data connection, MT5 trade connection, and Telegram, then exits.

### Trade Log

Every executed trade is appended to `outputs/reports/trades_log.xlsx` — dark-header formatted, frozen top row, one row per fill: timestamp, symbol, direction, timeframe, zone type, score, entry, SL, TP, stop distance, lots, risk $, risk %, R:R, session, MT5 ticket, balance at entry, demo/live mode. Manager/investor-ready by default.

### Running

```powershell
# One-time: install MT5 Python package (Windows only, requires MT5 terminal installed + logged in)
pip install -r requirements.txt

# Validate MT5 + Telegram connections only
python bot.py --validate

# One scan cycle, dry run — no orders sent, safe to run anytime
python bot.py --test

# Continuous execution — DEMO account (no --live flag needed)
python bot.py

# Continuous execution — LIVE account (explicit confirmation required)
python bot.py --live

# Single symbol only
python bot.py --symbol DE40 --test

# Verbose logging
python bot.py --debug
```

### Configuration Reference (`config/settings.py`)

```python
EXECUTION_ASSETS      = ["DE40", "US500", "US30", "USTEC", "EU50"]
EXECUTION_SESSIONS    = ["UK Open", "US Open"]      # sole execution gate — no news filter
RISK_PER_TRADE_PCT    = 1.0                          # % of balance risked per trade
RR_RATIO               = 3.0                          # fixed reward:risk
MT5_MAGIC_NUMBER       = 774411                        # tags this bot's orders in MT5
MT5_DEVIATION_POINTS   = 20                            # max slippage tolerance
MT5_SYMBOL_MAP_FILE    = "config/mt5_symbol_map.json"  # auto-resolved broker symbol cache
```

### Troubleshooting — Execution Bot

| Issue | Cause | Fix |
|---|---|---|
| `MT5 account_info() returned None` | Terminal not open or not logged in | Open MT5 terminal, log into the account, retry |
| `Could NOT resolve broker symbol for X` | Broker uses unusual naming | Add the exact symbol name to `config/mt5_symbol_map.json` manually |
| Refuses to start, no `--live` | Account detected as LIVE | Confirm intentionally with `--live`, or switch to a demo account |
| No trades firing | Outside UK Open / US Open | Expected — check logs for zone tracking, wait for session window |
| `Order REJECTED` in log | Broker rejected (margin, stops level, market closed) | Check the retcode + comment in the log line, verify account has margin |
| Lot size computed as 0 | `stop_distance` or `tick_value` invalid | Check `mt5.symbol_info()` for that symbol resolved correctly |

---

## Author

**Nish** — Quant Researcher & Developer
Project: E2T-bradStrategy (LIQUEX) | 2026
Data: OANDA fxPractice REST API (scanner) · MT5 (execution bot)
Alerts: Telegram Bot API
