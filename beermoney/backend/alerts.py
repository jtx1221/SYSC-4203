"""Alert creation + outbound notifications (Discord / Telegram).

Only `requires_action` alerts are pushed to your phone. Everything else stays in
the dashboard so the tool follows the "bother me only when necessary" rule.
"""

from __future__ import annotations

import logging

import httpx
from sqlmodel import Session, select

from .models import Alert, AlertLevel
from .settings import get_settings

log = logging.getLogger("beermoney.alerts")


def record_alert(
    session: Session,
    *,
    level: AlertLevel,
    title: str,
    message: str,
    app_key: str | None = None,
    requires_action: bool = False,
    dedupe_key: str = "",
) -> Alert | None:
    """Create an alert unless an unresolved one with the same dedupe_key exists."""
    if dedupe_key:
        existing = session.exec(
            select(Alert).where(
                Alert.dedupe_key == dedupe_key, Alert.resolved == False  # noqa: E712
            )
        ).first()
        if existing:
            return None

    alert = Alert(
        level=level,
        title=title,
        message=message,
        app_key=app_key,
        requires_action=requires_action,
        dedupe_key=dedupe_key,
    )
    session.add(alert)
    session.commit()
    session.refresh(alert)

    if requires_action:
        notify(f"⚠️ {title}", message)
    return alert


def notify(title: str, body: str) -> None:
    """Best-effort push to any configured channel. Never raises."""
    settings = get_settings()
    text = f"{title}\n{body}"
    try:
        if settings.discord_webhook:
            httpx.post(settings.discord_webhook, json={"content": text}, timeout=10)
        if settings.telegram_bot_token and settings.telegram_chat_id:
            httpx.post(
                f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
                json={"chat_id": settings.telegram_chat_id, "text": text},
                timeout=10,
            )
    except Exception as exc:  # noqa: BLE001 - notifications are best-effort
        log.warning("notification failed: %s", exc)
