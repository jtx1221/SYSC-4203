"""The scan loop: fetch odds -> find arbs/+EV -> upsert opportunities -> alert.

Stake sizing is attached to each opportunity so the dashboard can show exactly
what to place. You place the bets; the scanner never touches a sportsbook.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from sqlmodel import Session, select

from .alerts import notify
from .arb import ArbOpportunity, EVOpportunity, Market, find_arb, find_ev
from .database import engine
from .models import Opportunity, OppKind, OppStatus
from .odds import get_provider
from .settings import get_config, get_settings
from .stakes import dutch

log = logging.getLogger("arbfinder.scanner")


def _arb_legs_plan(arb: ArbOpportunity, total_stake: float, max_per_bet: float) -> list[dict]:
    """Attach a concrete stake to each leg, scaled down if a leg would exceed
    the per-bet cap (keeps you under book limits / radar)."""
    odds = [leg.odds for leg in arb.legs]
    plan = dutch(odds, total_stake)
    biggest = max(plan.stakes) if plan.stakes else 0.0
    if biggest > max_per_bet and biggest > 0:
        plan = dutch(odds, total_stake * (max_per_bet / biggest))
    return [
        {
            "outcome": leg.outcome,
            "book": leg.book,
            "odds": leg.odds,
            "stake": round(stake, 2),
        }
        for leg, stake in zip(arb.legs, plan.stakes)
    ]


def _covered_by_my_books(books_in_legs: set[str], my_books: list[str]) -> bool:
    if not my_books:
        return False
    return books_in_legs.issubset(set(my_books))


def _upsert(session: Session, *, kind: OppKind, sport, event, market, commence_time,
            margin_pct, legs_json, signature, actionable) -> tuple[Opportunity, bool]:
    existing = session.exec(
        select(Opportunity).where(Opportunity.signature == signature)
    ).first()
    now = datetime.now(timezone.utc)
    if existing:
        existing.margin_pct = margin_pct
        existing.legs_json = legs_json
        existing.actionable = actionable
        existing.last_seen = now
        if existing.status == OppStatus.expired:
            existing.status = OppStatus.open
        session.add(existing)
        return existing, False
    opp = Opportunity(
        kind=kind, sport=sport, event=event, market=market,
        commence_time=commence_time, margin_pct=margin_pct,
        legs_json=legs_json, signature=signature, actionable=actionable,
    )
    session.add(opp)
    return opp, True


async def scan_once() -> dict:
    cfg = get_config()
    settings = get_settings()
    provider = get_provider(cfg.provider, settings.odds_api_key)

    markets: list[Market] = await provider.fetch_markets(
        cfg.sports, cfg.regions, cfg.markets
    )

    found_arbs = found_ev = new_alerts = 0
    seen_signatures: set[str] = set()

    with Session(engine) as session:
        for m in markets:
            # --- arbitrage ---
            arb = find_arb(m, min_margin=cfg.min_arb_pct)
            if arb:
                legs = _arb_legs_plan(arb, cfg.default_total_stake, cfg.max_stake_per_bet)
                books = {leg["book"] for leg in legs}
                actionable = _covered_by_my_books(books, cfg.my_books)
                opp, is_new = _upsert(
                    session, kind=OppKind.arb, sport=arb.sport, event=arb.event,
                    market=arb.market, commence_time=arb.commence_time,
                    margin_pct=arb.margin_pct, legs_json=json.dumps(legs),
                    signature=arb.signature, actionable=actionable,
                )
                seen_signatures.add(arb.signature)
                found_arbs += 1
                if is_new and actionable and arb.margin_pct >= cfg.alert_arb_pct:
                    profit = round(arb.margin_pct * sum(l["stake"] for l in legs), 2)
                    notify(
                        f"💰 Arb {arb.margin_pct*100:.2f}% — {arb.event}",
                        "\n".join(
                            [f"  {l['outcome']}: {l['book']} @ {l['odds']} → stake ${l['stake']}"
                             for l in legs]
                            + [f"  ≈ ${profit} guaranteed on ${sum(l['stake'] for l in legs):.0f}"]
                        ),
                    )
                    new_alerts += 1

            # --- +EV ---
            evs: list[EVOpportunity] = find_ev(m, cfg.sharp_book, min_ev=cfg.min_ev_pct)
            for ev in evs:
                actionable = _covered_by_my_books({ev.book}, cfg.my_books)
                legs = [{
                    "outcome": ev.outcome, "book": ev.book, "odds": ev.odds,
                    "fair_odds": round(ev.fair_odds, 3),
                    "stake": round(min(cfg.default_total_stake, cfg.max_stake_per_bet), 2),
                }]
                opp, is_new = _upsert(
                    session, kind=OppKind.ev, sport=ev.sport, event=ev.event,
                    market=ev.market, commence_time=ev.commence_time,
                    margin_pct=ev.ev_pct, legs_json=json.dumps(legs),
                    signature=ev.signature, actionable=actionable,
                )
                seen_signatures.add(ev.signature)
                found_ev += 1
                if is_new and actionable and ev.ev_pct >= cfg.alert_ev_pct:
                    notify(
                        f"📈 +EV {ev.ev_pct*100:.2f}% — {ev.event}",
                        f"  {ev.outcome}: {ev.book} @ {ev.odds} (fair {ev.fair_odds:.2f})",
                    )
                    new_alerts += 1

        # Mark previously-open opportunities we no longer see as expired.
        open_opps = session.exec(
            select(Opportunity).where(Opportunity.status == OppStatus.open)
        ).all()
        expired = 0
        for opp in open_opps:
            if opp.signature not in seen_signatures:
                opp.status = OppStatus.expired
                session.add(opp)
                expired += 1

        session.commit()

    summary = {
        "markets": len(markets),
        "arbs": found_arbs,
        "ev": found_ev,
        "alerts": new_alerts,
        "expired": expired,
        "provider": provider.name,
    }
    log.info("scan: %s", summary)
    return summary
