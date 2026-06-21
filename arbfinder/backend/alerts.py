"""Outbound notifications. Time-sensitive: arbs fill fast, so we ping on new
actionable opportunities above the configured threshold.
"""

from __future__ import annotations

import logging

import httpx

from .settings import get_settings

log = logging.getLogger("arbfinder.alerts")


def notify(title: str, body: str) -> None:
    """Best-effort push to Discord/Telegram. Never raises."""
    s = get_settings()
    text = f"{title}\n{body}"
    try:
        if s.discord_webhook:
            httpx.post(s.discord_webhook, json={"content": text}, timeout=10)
        if s.telegram_bot_token and s.telegram_chat_id:
            httpx.post(
                f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage",
                json={"chat_id": s.telegram_chat_id, "text": text},
                timeout=10,
            )
    except Exception as exc:  # noqa: BLE001 - notifications are best-effort
        log.warning("notify failed: %s", exc)
