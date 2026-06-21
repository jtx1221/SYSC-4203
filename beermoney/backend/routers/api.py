"""JSON API: accounts, earnings, alerts, container control, manual poll."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlmodel import Session, select

from ..database import get_session
from ..models import Alert, AppAccount, EarningSnapshot
from ..orchestrator import orchestrator
from ..poller import poll_all
from ..settings import get_registry, spec_for

router = APIRouter(prefix="/api", tags=["api"])


# ---------- catalog ----------
@router.get("/catalog")
def catalog() -> list[dict]:
    return [spec.model_dump() for spec in get_registry().values()]


# ---------- accounts ----------
class AccountIn(BaseModel):
    app_key: str
    label: str = ""
    container_name: str | None = None
    enabled: bool = True
    credentials: dict[str, str] = {}


class AccountPatch(BaseModel):
    label: str | None = None
    container_name: str | None = None
    enabled: bool | None = None
    credentials: dict[str, str] | None = None


def _account_view(acc: AppAccount) -> dict:
    spec = spec_for(acc.app_key)
    container_status = (
        orchestrator.status_of(acc.container_name) if acc.container_name else None
    )
    return {
        "id": acc.id,
        "app_key": acc.app_key,
        "name": spec.name if spec else acc.app_key,
        "label": acc.label,
        "enabled": acc.enabled,
        "container_name": acc.container_name,
        "container_status": container_status,
        "last_status": acc.last_status,
        "has_credentials": bool(acc.credentials_enc),
        "credential_fields": spec.credentials if spec else [],
        "payout_threshold": spec.payout_threshold if spec else None,
        "canada_supported": spec.canada_supported if spec else None,
        "notes": spec.notes if spec else "",
    }


@router.get("/accounts")
def list_accounts(session: Session = Depends(get_session)) -> list[dict]:
    return [_account_view(a) for a in session.exec(select(AppAccount)).all()]


@router.post("/accounts", status_code=201)
def create_account(payload: AccountIn, session: Session = Depends(get_session)) -> dict:
    if payload.app_key not in get_registry():
        raise HTTPException(400, f"unknown app_key '{payload.app_key}'")
    acc = AppAccount(
        app_key=payload.app_key,
        label=payload.label,
        container_name=payload.container_name,
        enabled=payload.enabled,
    )
    if payload.credentials:
        acc.set_credentials(payload.credentials)
    session.add(acc)
    session.commit()
    session.refresh(acc)
    return _account_view(acc)


@router.patch("/accounts/{account_id}")
def update_account(
    account_id: int, patch: AccountPatch, session: Session = Depends(get_session)
) -> dict:
    acc = session.get(AppAccount, account_id)
    if not acc:
        raise HTTPException(404, "account not found")
    if patch.label is not None:
        acc.label = patch.label
    if patch.container_name is not None:
        acc.container_name = patch.container_name
    if patch.enabled is not None:
        acc.enabled = patch.enabled
    if patch.credentials:
        acc.set_credentials(patch.credentials)
    session.add(acc)
    session.commit()
    session.refresh(acc)
    return _account_view(acc)


@router.delete("/accounts/{account_id}")
def delete_account(account_id: int, session: Session = Depends(get_session)) -> Response:
    acc = session.get(AppAccount, account_id)
    if not acc:
        raise HTTPException(404, "account not found")
    session.delete(acc)
    session.commit()
    return Response(status_code=204)


# ---------- container control ----------
@router.get("/containers")
def list_containers() -> dict:
    if not orchestrator.available():
        return {"available": False, "containers": []}
    return {
        "available": True,
        "containers": [c.__dict__ for c in orchestrator.list_containers()],
    }


@router.post("/containers/{name}/{action}")
def container_action(name: str, action: str) -> dict:
    if action not in ("start", "stop", "restart"):
        raise HTTPException(400, "action must be start|stop|restart")
    ok = getattr(orchestrator, action)(name)
    return {"ok": ok, "name": name, "action": action, "status": orchestrator.status_of(name)}


@router.get("/containers/{name}/logs")
def container_logs(name: str, tail: int = 100) -> dict:
    return {"name": name, "logs": orchestrator.logs(name, tail=tail)}


# ---------- earnings ----------
@router.get("/earnings/summary")
def earnings_summary(session: Session = Depends(get_session)) -> dict:
    """Latest balance per account + grand total."""
    accounts = session.exec(select(AppAccount)).all()
    rows, total = [], 0.0
    for acc in accounts:
        latest = session.exec(
            select(EarningSnapshot)
            .where(EarningSnapshot.account_id == acc.id)
            .order_by(EarningSnapshot.collected_at.desc())
        ).first()
        balance = latest.balance_usd if latest else 0.0
        total += balance
        spec = spec_for(acc.app_key)
        rows.append(
            {
                "account_id": acc.id,
                "app_key": acc.app_key,
                "name": spec.name if spec else acc.app_key,
                "label": acc.label,
                "balance_usd": round(balance, 2),
                "last_status": acc.last_status,
                "collected_at": latest.collected_at.isoformat() if latest else None,
            }
        )
    return {"total_usd": round(total, 2), "accounts": rows}


@router.get("/earnings/history")
def earnings_history(days: int = 30, session: Session = Depends(get_session)) -> dict:
    """Daily total balance over the last `days` days, for the trend chart."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    snaps = session.exec(
        select(EarningSnapshot)
        .where(EarningSnapshot.collected_at >= since)
        .order_by(EarningSnapshot.collected_at.asc())
    ).all()

    # For each (day, account) keep the last reading, then sum per day.
    per_day_account: dict[str, dict[int, float]] = defaultdict(dict)
    for s in snaps:
        day = s.collected_at.date().isoformat()
        per_day_account[day][s.account_id] = s.balance_usd

    series = [
        {"date": day, "total_usd": round(sum(by_acc.values()), 2)}
        for day, by_acc in sorted(per_day_account.items())
    ]
    return {"days": days, "series": series}


# ---------- alerts ----------
@router.get("/alerts")
def list_alerts(
    unresolved_only: bool = True, session: Session = Depends(get_session)
) -> list[dict]:
    stmt = select(Alert).order_by(Alert.created_at.desc())
    if unresolved_only:
        stmt = stmt.where(Alert.resolved == False)  # noqa: E712
    return [
        {
            "id": a.id,
            "level": a.level,
            "app_key": a.app_key,
            "title": a.title,
            "message": a.message,
            "requires_action": a.requires_action,
            "resolved": a.resolved,
            "created_at": a.created_at.isoformat(),
        }
        for a in session.exec(stmt).all()
    ]


@router.post("/alerts/{alert_id}/resolve")
def resolve_alert(alert_id: int, session: Session = Depends(get_session)) -> dict:
    alert = session.get(Alert, alert_id)
    if not alert:
        raise HTTPException(404, "alert not found")
    alert.resolved = True
    session.add(alert)
    session.commit()
    return {"ok": True, "id": alert_id}


# ---------- manual poll ----------
@router.post("/poll")
async def trigger_poll() -> dict:
    return await poll_all()
