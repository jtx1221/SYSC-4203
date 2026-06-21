"""The polling loop: fetch balances, store snapshots, raise the few alerts
that genuinely need a human.
"""

from __future__ import annotations

import json
import logging

from sqlmodel import Session, select

from .alerts import record_alert
from .collectors import get_collector
from .database import engine
from .models import AlertLevel, AppAccount, EarningSnapshot
from .orchestrator import orchestrator
from .settings import get_settings, spec_for

log = logging.getLogger("beermoney.poller")


async def poll_account(session: Session, account: AppAccount) -> None:
    collector = get_collector(account.app_key)
    result = await collector.fetch(account.get_credentials())
    account.last_status = result.status

    # Persist a snapshot only when we actually have a balance reading.
    if result.supported and not result.needs_auth and result.error is None:
        session.add(
            EarningSnapshot(
                account_id=account.id,
                app_key=account.app_key,
                balance_usd=result.balance_usd,
                currency=result.currency,
                raw=json.dumps(result.raw)[:8000],
            )
        )

    spec = spec_for(account.app_key)
    label = account.label or (spec.name if spec else account.app_key)

    # --- action alert: credentials expired/invalid ---
    if result.needs_auth:
        record_alert(
            session,
            level=AlertLevel.action,
            app_key=account.app_key,
            title=f"{label}: re-auth needed",
            message=(
                f"{label} rejected the stored credentials "
                f"({result.error}). Update them in the dashboard."
            ),
            requires_action=True,
            dedupe_key=f"auth:{account.id}",
        )

    # --- action alert: payout threshold reached ---
    threshold = (spec.payout_threshold if spec else None) or get_settings().default_payout_threshold_usd
    if result.supported and result.balance_usd >= threshold:
        record_alert(
            session,
            level=AlertLevel.action,
            app_key=account.app_key,
            title=f"{label}: payout ready (${result.balance_usd:.2f})",
            message=(
                f"{label} balance ${result.balance_usd:.2f} >= "
                f"${threshold:.2f}. Log in and withdraw (KYC/payout is manual)."
            ),
            requires_action=True,
            # Bucket the dedupe key so re-crossing the line re-alerts, but a
            # steadily-growing balance doesn't spam every 30 minutes.
            dedupe_key=f"payout:{account.id}:{int(result.balance_usd // max(threshold, 1))}",
        )

    # --- warning: container should be running but isn't ---
    if account.container_name:
        status = orchestrator.status_of(account.container_name)
        if status not in ("running", "absent"):
            record_alert(
                session,
                level=AlertLevel.warning,
                app_key=account.app_key,
                title=f"{label}: container {status}",
                message=f"Container '{account.container_name}' is {status}; earnings paused.",
                dedupe_key=f"container:{account.id}:{status}",
            )

    session.add(account)
    session.commit()


async def poll_all() -> dict:
    """Poll every enabled account once. Returns a small run summary."""
    polled, errors = 0, 0
    with Session(engine) as session:
        accounts = session.exec(
            select(AppAccount).where(AppAccount.enabled == True)  # noqa: E712
        ).all()
        for account in accounts:
            try:
                await poll_account(session, account)
                polled += 1
            except Exception as exc:  # noqa: BLE001
                errors += 1
                log.exception("poll failed for account %s: %s", account.id, exc)
    log.info("poll complete: %d accounts, %d errors", polled, errors)
    return {"polled": polled, "errors": errors}
