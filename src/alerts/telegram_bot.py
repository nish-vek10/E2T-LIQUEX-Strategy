# src/alerts/telegram_bot.py

import os
import requests
from typing import Optional, Dict
from datetime import datetime

from src.scanner.proximity_check import AlertCandidate
from src.utils.logger import get_logger
from config.settings import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

logger = get_logger(__name__)

BASE_URL = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"


# ─── CORE API CALLS ──────────────────────────────────────────────────────────

def _post(endpoint: str, **kwargs) -> Optional[Dict]:
    url = f"{BASE_URL}/{endpoint}"
    try:
        resp = requests.post(url, timeout=15, **kwargs)
        data = resp.json()
        if not data.get("ok"):
            logger.error(f"Telegram API error [{endpoint}]: {data}")
            return None
        return data
    except Exception as e:
        logger.error(f"Telegram request failed [{endpoint}]: {e}")
        return None


def send_message(text: str, parse_mode: str = "HTML") -> bool:
    result = _post(
        "sendMessage",
        json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": parse_mode},
    )
    return result is not None


def send_photo(image_path: str, caption: str = "", parse_mode: str = "HTML") -> bool:
    if not os.path.exists(image_path):
        logger.error(f"Image not found: {image_path}")
        return False
    with open(image_path, "rb") as f:
        result = _post(
            "sendPhoto",
            data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption, "parse_mode": parse_mode},
            files={"photo": f},
        )
    return result is not None


def send_photo_bytes(image_bytes: bytes, caption: str = "", parse_mode: str = "HTML") -> bool:
    result = _post(
        "sendPhoto",
        data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption, "parse_mode": parse_mode},
        files={"photo": ("chart.png", image_bytes, "image/png")},
    )
    return result is not None


# ─── FORMATTED ALERT ─────────────────────────────────────────────────────────

def _price_fmt(price: float) -> str:
    """Dynamic precision: FX 5dp, indices/metals 2dp, oil/silver 3dp."""
    if price < 10:
        return f"{price:.5f}"     # FX pairs (0.78xxx, 1.08xxx)
    if price < 100:
        return f"{price:.3f}"    # Oil (67.xxx), Silver if small
    if price < 1000:
        return f"{price:.2f}"    # Gold pre-1000, indices under 1000
    return f"{price:.2f}"        # Indices (24000, 5000)


def format_alert_message(candidate: AlertCandidate) -> str:
    """Build rich HTML alert message for Telegram."""
    zone = candidate.zone

    # Direction = approach direction (fill direction), not gap type
    direction_emoji = "📈 BUY SETUP" if candidate.trade_direction == "BUY" else \
                      "📉 SELL SETUP" if candidate.trade_direction == "SELL" else \
                      "👁 WATCH ZONE"

    approach_map = {
        "above":  "Price dropping FROM ABOVE → riding fill DOWN",
        "below":  "Price rising FROM BELOW → riding fill UP",
        "inside": "Price INSIDE gap zone — await confirmation",
    }
    approach_str = approach_map.get(candidate.approach_from, candidate.approach_from)

    p = _price_fmt  # shorthand

    msg = (
        f"🔔 <b>LIQUEX ALERT</b>\n"
        f"{'─' * 32}\n"
        f"<b>Asset:</b>      {zone.symbol} · {zone.timeframe}\n"
        f"<b>Setup:</b>      {direction_emoji}\n"
        f"<b>Zone:</b>       {zone.label}\n"
        f"<b>Score:</b>      {zone.institutional_score:.0f}/100 — {zone.score_label}\n"
        f"{'─' * 32}\n"
        f"<b>Gap Zone</b>\n"
        f"  Top    : <code>{p(zone.gap_top)}</code>\n"
        f"  Mid    : <code>{p(zone.gap_mid)}</code>  ← fill target\n"
        f"  Bottom : <code>{p(zone.gap_bottom)}</code>\n"
        f"  Size   : {zone.gap_size_pct:.3f}%\n"
        f"{'─' * 32}\n"
        f"<b>Price Action</b>\n"
        f"  Current  : <code>{p(candidate.current_price)}</code>\n"
        f"  Distance : {candidate.distance_pct:.3f}% from zone\n"
        f"  Move     : {approach_str}\n"
        f"{'─' * 32}\n"
        f"<b>Formation Data</b>\n"
        f"  Vol Ratio  : {zone.volume_ratio:.1f}× avg volume\n"
        f"  HTF Conf   : {'✅ Yes' if zone.htf_confirmed else '⚠️ No'}\n"
        f"  Untested   : {(1 - zone.untested_depth) * 100:.0f}% pristine\n"
        f"  Candles ago: {candidate.candles_since} ({zone.timeframe})\n"
        f"  Formed     : {zone.created_at.strftime('%d %b %H:%M UTC')}\n"
        f"{'─' * 32}\n"
        f"<b>Session:</b>    {candidate.session_label}\n"
        f"<b>Time:</b>       {candidate.detected_at.strftime('%d %b %Y %H:%M UTC')}\n"
        f"{'─' * 32}\n"
        f"⚠️ <i>Manual confirmation required. Await candle close + momentum shift.</i>"
    )
    return msg


def send_alert(candidate: AlertCandidate, image_path: Optional[str] = None) -> bool:
    """
    Send full alert: chart image + formatted text to Telegram.
    Returns True if message sent successfully.
    """
    caption = format_alert_message(candidate)

    if image_path and os.path.exists(image_path):
        # Send chart with caption
        ok = send_photo(image_path, caption=caption)
        if not ok:
            # Fallback: text only
            logger.warning("Photo send failed. Falling back to text.")
            ok = send_message(caption)
    else:
        ok = send_message(caption)

    if ok:
        logger.info(
            f"Alert sent: {candidate.zone.symbol} {candidate.zone.timeframe} "
            f"{candidate.zone.label} @ {candidate.current_price}"
        )
    return ok


def send_startup_message(n_assets: int, n_timeframes: int) -> bool:
    msg = (
        f"<b>LIQUEX SCANNER — ONLINE</b>\n"
        f"{'─' * 32}\n"
        f"Assets       : {n_assets}\n"
        f"Timeframes   : {n_timeframes} (M5 → D1)\n"
        f"Strategy     : Institutional Volume Imbalance Gap Fill\n"
        f"Min score    : 70/100 (HIGH + PRIME zones only)\n"
        f"Alert trigger: Price within 1.0% of confirmed zone\n"
        f"Entry charts : Detection TF + H1 + M15 per alert\n"
        f"{'─' * 32}\n"
        f"Started      : {datetime.utcnow().strftime('%d %b %Y %H:%M UTC')}"
    )
    return send_message(msg)


def send_heartbeat(n_gaps_tracked: int, n_alerts_sent: int) -> bool:
    msg = (
        f"<b>LIQUEX | SCANNER STATUS</b>\n"
        f"{'─' * 32}\n"
        f"Active zones : {n_gaps_tracked}\n"
        f"Alerts sent  : {n_alerts_sent}\n"
        f"Status       : RUNNING\n"
        f"Time         : {datetime.utcnow().strftime('%d %b %Y %H:%M UTC')}"
    )
    return send_message(msg)


def _send_chunked(text: str, max_len: int = 3900) -> bool:
    """
    Split text at double-newline boundaries and send as multiple messages
    if total length exceeds Telegram's 4096-char limit.
    Returns True if all chunks sent successfully.
    """
    if len(text) <= max_len:
        return send_message(text)

    blocks  = text.split("\n\n")
    chunk   = ""
    ok_all  = True

    for block in blocks:
        candidate = (chunk + "\n\n" + block) if chunk else block
        if len(candidate) > max_len:
            if chunk:
                ok_all = send_message(chunk) and ok_all
            chunk = block
        else:
            chunk = candidate

    if chunk:
        ok_all = send_message(chunk) and ok_all

    return ok_all


def send_zone_digest(summary_text: str, charts: list) -> bool:
    """
    Send 30-min digest: summary message(s) + chart photos for monitored zones.
    Splits summary automatically if it exceeds Telegram's 4096-char limit.
    charts: list of (image_path, caption) tuples.
    Returns True if summary sent successfully.
    """
    ok = _send_chunked(summary_text)
    for path, caption in charts:
        if path and os.path.exists(path):
            send_photo(path, caption=caption)
    return ok


def validate_bot() -> bool:
    """Test Telegram connection. Returns True if bot responds."""
    try:
        resp = requests.get(f"{BASE_URL}/getMe", timeout=10)
        data = resp.json()
        if data.get("ok"):
            name = data["result"].get("username")
            logger.info(f"Telegram bot verified: @{name}")
            return True
        logger.error(f"Telegram bot validation failed: {data}")
        return False
    except Exception as e:
        logger.error(f"Telegram connection error: {e}")
        return False
