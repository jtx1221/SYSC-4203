"""Database models: bankroll per book, detected opportunities, placed-bet log."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum

from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Book(SQLModel, table=True):
    """A sportsbook account you hold, with balance + limiting state."""

    id: int | None = Field(default=None, primary_key=True)
    key: str = Field(index=True)          # matches provider book name
    name: str = ""
    balance: float = 0.0                  # CAD currently on deposit
    commission: float = 0.0               # exchange commission if applicable
    limited: bool = False                 # account gubbed / stake-restricted
    notes: str = ""
    created_at: datetime = Field(default_factory=_utcnow)


class OppKind(str, Enum):
    arb = "arb"
    ev = "ev"


class OppStatus(str, Enum):
    open = "open"
    taken = "taken"
    expired = "expired"


class Opportunity(SQLModel, table=True):
    """A detected arb or +EV spot. `legs` holds the per-outcome plan as JSON."""

    id: int | None = Field(default=None, primary_key=True)
    kind: OppKind = OppKind.arb
    sport: str = ""
    event: str = ""
    market: str = "h2h"
    commence_time: str | None = None
    margin_pct: float = 0.0               # arb margin or EV percent
    legs_json: str = "[]"                 # serialized leg/stake plan
    signature: str = Field(default="", index=True)
    actionable: bool = False              # fully coverable by your funded books
    status: OppStatus = OppStatus.open
    created_at: datetime = Field(default_factory=_utcnow, index=True)
    last_seen: datetime = Field(default_factory=_utcnow)


class BetStatus(str, Enum):
    pending = "pending"
    won = "won"
    lost = "lost"
    void = "void"


class PlacedBet(SQLModel, table=True):
    """A bet you actually placed, for P&L and account-health tracking."""

    id: int | None = Field(default=None, primary_key=True)
    opportunity_id: int | None = Field(default=None, foreign_key="opportunity.id")
    book_key: str = ""
    sport: str = ""
    event: str = ""
    market: str = "h2h"
    outcome: str = ""
    odds: float = 0.0
    stake: float = 0.0
    status: BetStatus = BetStatus.pending
    profit: float = 0.0                   # set on settlement
    placed_at: datetime = Field(default_factory=_utcnow, index=True)
    settled_at: datetime | None = None
