"""Core arbitrage / +EV math. Pure functions, no I/O — this is the money path,
so it lives behind a unit-test suite (tests/test_arb.py).

All odds are DECIMAL (e.g. 2.50 means stake*2.50 returned on a win).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Quote:
    """One bookmaker's price for one outcome."""

    book: str
    price: float


@dataclass
class Market:
    """All available prices for one event/market, grouped by outcome."""

    sport: str
    event: str                       # "Team A vs Team B"
    market: str                      # "h2h", "totals", ...
    outcomes: dict[str, list[Quote]] # outcome name -> [Quote, ...]
    commence_time: str | None = None


@dataclass
class Leg:
    outcome: str
    book: str
    odds: float
    implied_prob: float


@dataclass
class ArbOpportunity:
    sport: str
    event: str
    market: str
    commence_time: str | None
    legs: list[Leg]
    margin_pct: float                # guaranteed profit margin, 0.05 == 5%
    signature: str = field(default="")


def implied_prob(odds: float) -> float:
    return 1.0 / odds


def _best_quote(quotes: list[Quote]) -> Quote:
    """Highest decimal odds = best price for the bettor."""
    return max(quotes, key=lambda q: q.price)


def find_arb(market: Market, min_margin: float = 0.0) -> ArbOpportunity | None:
    """Return an arb if backing the best price of every outcome guarantees profit.

    The book's margin sum is Σ(1/best_odds). If it is < 1 there's a gap we can
    capture; the profit margin is (1/Σ) - 1.
    """
    if not market.outcomes:
        return None

    legs: list[Leg] = []
    inv_sum = 0.0
    for outcome, quotes in market.outcomes.items():
        if not quotes:
            return None
        best = _best_quote(quotes)
        ip = implied_prob(best.price)
        inv_sum += ip
        legs.append(Leg(outcome, best.book, best.price, ip))

    if inv_sum <= 0:
        return None
    margin = (1.0 / inv_sum) - 1.0
    if margin < min_margin:
        return None

    # Distinct books on at least two legs — you can't arb a single book against
    # itself in practice (it won't book both sides at a loss).
    books = {leg.book for leg in legs}
    if len(books) < min(2, len(legs)):
        return None

    return ArbOpportunity(
        sport=market.sport,
        event=market.event,
        market=market.market,
        commence_time=market.commence_time,
        legs=legs,
        margin_pct=margin,
        signature=_signature(market, legs),
    )


def no_vig_fair_odds(sharp: dict[str, float]) -> dict[str, float]:
    """Strip the bookmaker margin from a sharp book's two+ outcome prices to get
    fair odds. fair_prob_i = (1/odds_i) / Σ(1/odds); fair_odds_i = 1/fair_prob_i.
    """
    inv = {o: 1.0 / od for o, od in sharp.items()}
    total = sum(inv.values())
    return {o: total / inv[o] for o in inv}  # = 1 / (inv_i/total)


def ev_percent(true_prob: float, offered_odds: float) -> float:
    """Expected value per $1 staked. >0 means +EV."""
    return true_prob * offered_odds - 1.0


@dataclass
class EVOpportunity:
    sport: str
    event: str
    market: str
    commence_time: str | None
    outcome: str
    book: str
    odds: float
    fair_odds: float
    ev_pct: float
    signature: str = ""


def find_ev(
    market: Market, sharp_book: str, min_ev: float = 0.0
) -> list[EVOpportunity]:
    """Use `sharp_book`'s no-vig fair prices as truth, then flag any other book
    offering odds with positive expected value above `min_ev`.
    """
    sharp_prices: dict[str, float] = {}
    for outcome, quotes in market.outcomes.items():
        q = next((q for q in quotes if q.book == sharp_book), None)
        if q is None:
            return []  # can't anchor EV without the sharp book on every outcome
        sharp_prices[outcome] = q.price
    if len(sharp_prices) < 2:
        return []

    fair = no_vig_fair_odds(sharp_prices)
    out: list[EVOpportunity] = []
    for outcome, quotes in market.outcomes.items():
        true_p = 1.0 / fair[outcome]
        for q in quotes:
            if q.book == sharp_book:
                continue
            ev = ev_percent(true_p, q.price)
            if ev >= min_ev:
                out.append(
                    EVOpportunity(
                        sport=market.sport,
                        event=market.event,
                        market=market.market,
                        commence_time=market.commence_time,
                        outcome=outcome,
                        book=q.book,
                        odds=q.price,
                        fair_odds=fair[outcome],
                        ev_pct=ev,
                        signature=_ev_signature(market, outcome, q.book),
                    )
                )
    return out


def _signature(market: Market, legs: list[Leg]) -> str:
    parts = [market.sport, market.event, market.market]
    parts += sorted(f"{leg.outcome}@{leg.book}" for leg in legs)
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def _ev_signature(market: Market, outcome: str, book: str) -> str:
    raw = f"{market.sport}|{market.event}|{market.market}|{outcome}@{book}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]
