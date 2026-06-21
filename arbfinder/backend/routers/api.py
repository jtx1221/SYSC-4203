"""JSON API: opportunities, books/bankroll, placed-bet log, manual scan."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlmodel import Session, select

from ..database import get_session
from ..models import (
    BetStatus,
    Book,
    Opportunity,
    OppStatus,
    PlacedBet,
)
from ..scanner import scan_once
from ..settings import get_config

router = APIRouter(prefix="/api", tags=["api"])


# ---------- config (for the UI) ----------
@router.get("/config")
def config() -> dict:
    c = get_config()
    return {
        "provider": c.provider,
        "default_total_stake": c.default_total_stake,
        "max_stake_per_bet": c.max_stake_per_bet,
        "alert_arb_pct": c.alert_arb_pct,
        "my_books": c.my_books,
        "sharp_book": c.sharp_book,
    }


# ---------- opportunities ----------
def _opp_view(o: Opportunity) -> dict:
    legs = json.loads(o.legs_json) if o.legs_json else []
    total_stake = sum(l.get("stake", 0) for l in legs)
    return {
        "id": o.id,
        "kind": o.kind,
        "sport": o.sport,
        "event": o.event,
        "market": o.market,
        "commence_time": o.commence_time,
        "margin_pct": round(o.margin_pct * 100, 3),  # as percentage
        "legs": legs,
        "total_stake": round(total_stake, 2),
        "est_profit": round(o.margin_pct * total_stake, 2) if o.kind == "arb" else None,
        "actionable": o.actionable,
        "status": o.status,
        "created_at": o.created_at.isoformat(),
        "last_seen": o.last_seen.isoformat(),
    }


@router.get("/opportunities")
def list_opportunities(
    status: str = "open",
    actionable_only: bool = False,
    kind: str | None = None,
    session: Session = Depends(get_session),
) -> list[dict]:
    stmt = select(Opportunity).order_by(Opportunity.margin_pct.desc())
    if status != "all":
        stmt = stmt.where(Opportunity.status == status)
    if actionable_only:
        stmt = stmt.where(Opportunity.actionable == True)  # noqa: E712
    if kind:
        stmt = stmt.where(Opportunity.kind == kind)
    return [_opp_view(o) for o in session.exec(stmt).all()]


@router.post("/opportunities/{opp_id}/take")
def take_opportunity(opp_id: int, session: Session = Depends(get_session)) -> dict:
    """Log all legs of an arb as placed bets and mark it taken. Convenience for
    when you've actually placed the bets at the books."""
    opp = session.get(Opportunity, opp_id)
    if not opp:
        raise HTTPException(404, "opportunity not found")
    legs = json.loads(opp.legs_json) if opp.legs_json else []
    for leg in legs:
        session.add(
            PlacedBet(
                opportunity_id=opp.id,
                book_key=leg["book"],
                sport=opp.sport,
                event=opp.event,
                market=opp.market,
                outcome=leg["outcome"],
                odds=leg["odds"],
                stake=leg.get("stake", 0.0),
            )
        )
    opp.status = OppStatus.taken
    session.add(opp)
    session.commit()
    return {"ok": True, "bets_logged": len(legs)}


# ---------- books / bankroll ----------
class BookIn(BaseModel):
    key: str
    name: str = ""
    balance: float = 0.0
    commission: float = 0.0
    limited: bool = False
    notes: str = ""


class BookPatch(BaseModel):
    name: str | None = None
    balance: float | None = None
    commission: float | None = None
    limited: bool | None = None
    notes: str | None = None


@router.get("/books")
def list_books(session: Session = Depends(get_session)) -> list[dict]:
    return [b.model_dump() for b in session.exec(select(Book)).all()]


@router.post("/books", status_code=201)
def create_book(payload: BookIn, session: Session = Depends(get_session)) -> dict:
    book = Book(**payload.model_dump())
    if not book.name:
        book.name = book.key
    session.add(book)
    session.commit()
    session.refresh(book)
    return book.model_dump()


@router.patch("/books/{book_id}")
def update_book(
    book_id: int, patch: BookPatch, session: Session = Depends(get_session)
) -> dict:
    book = session.get(Book, book_id)
    if not book:
        raise HTTPException(404, "book not found")
    for field, value in patch.model_dump(exclude_unset=True).items():
        setattr(book, field, value)
    session.add(book)
    session.commit()
    session.refresh(book)
    return book.model_dump()


@router.delete("/books/{book_id}")
def delete_book(book_id: int, session: Session = Depends(get_session)) -> Response:
    book = session.get(Book, book_id)
    if not book:
        raise HTTPException(404, "book not found")
    session.delete(book)
    session.commit()
    return Response(status_code=204)


@router.get("/bankroll/summary")
def bankroll_summary(session: Session = Depends(get_session)) -> dict:
    books = session.exec(select(Book)).all()
    total_balance = sum(b.balance for b in books)

    pending = session.exec(
        select(PlacedBet).where(PlacedBet.status == BetStatus.pending)
    ).all()
    exposure = sum(b.stake for b in pending)

    settled = session.exec(
        select(PlacedBet).where(PlacedBet.status != BetStatus.pending)
    ).all()
    realized = sum(b.profit for b in settled)

    return {
        "total_balance": round(total_balance, 2),
        "book_count": len(books),
        "open_exposure": round(exposure, 2),
        "pending_bets": len(pending),
        "realized_pnl": round(realized, 2),
        "settled_bets": len(settled),
        "limited_books": [b.key for b in books if b.limited],
    }


# ---------- placed bets ----------
class BetIn(BaseModel):
    opportunity_id: int | None = None
    book_key: str
    sport: str = ""
    event: str = ""
    market: str = "h2h"
    outcome: str = ""
    odds: float
    stake: float


@router.get("/bets")
def list_bets(
    status: str | None = None, session: Session = Depends(get_session)
) -> list[dict]:
    stmt = select(PlacedBet).order_by(PlacedBet.placed_at.desc())
    if status:
        stmt = stmt.where(PlacedBet.status == status)
    return [b.model_dump() for b in session.exec(stmt).all()]


@router.post("/bets", status_code=201)
def create_bet(payload: BetIn, session: Session = Depends(get_session)) -> dict:
    bet = PlacedBet(**payload.model_dump())
    session.add(bet)
    session.commit()
    session.refresh(bet)
    return bet.model_dump()


@router.post("/bets/{bet_id}/settle")
def settle_bet(
    bet_id: int, result: str, session: Session = Depends(get_session)
) -> dict:
    """result = won | lost | void. Computes profit for this leg."""
    if result not in ("won", "lost", "void"):
        raise HTTPException(400, "result must be won|lost|void")
    bet = session.get(PlacedBet, bet_id)
    if not bet:
        raise HTTPException(404, "bet not found")
    bet.status = BetStatus(result)
    if result == "won":
        bet.profit = round(bet.stake * (bet.odds - 1.0), 2)
    elif result == "lost":
        bet.profit = -bet.stake
    else:  # void / push -> stake returned
        bet.profit = 0.0
    bet.settled_at = datetime.now(timezone.utc)
    session.add(bet)
    session.commit()
    return {"ok": True, "id": bet_id, "profit": bet.profit}


# ---------- manual scan ----------
@router.post("/scan")
async def trigger_scan() -> dict:
    return await scan_once()
