"""Turn bucket probabilities + live order books into concrete, fee-aware trade decisions."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .config import RiskConfig, StrategyConfig
from .model import Prediction
from .polymarket import Book
from .rules import EventSpec, MarketSpec, taker_fee_per_share


@dataclass
class Opportunity:
    market: MarketSpec
    outcome: str  # "YES" | "NO"
    token_id: str
    p_model: float  # model probability of this outcome
    p_fair: float  # conservative probability used for decisions
    locked: bool  # outcome already decided by observations
    best_price: float
    limit_price: float  # worst price we accept
    edge: float  # per share at best price, after fee
    levels: list[tuple[float, float]]  # asks we may take (price, size)
    note: str = ""


def market_mid(yes_book: Book | None, cfg: StrategyConfig) -> float | None:
    if yes_book is None or yes_book.best_bid is None or yes_book.best_ask is None:
        return None
    if yes_book.best_ask - yes_book.best_bid > cfg.max_spread_for_blend:
        return None
    return yes_book.mid()


def fair_yes(p_model_yes: float, mid: float | None, cfg: StrategyConfig) -> float | None:
    """Blend with the market when it has a tight two-sided quote; None = no reliable reference."""
    if mid is None:
        return None
    return cfg.model_weight * p_model_yes + (1.0 - cfg.model_weight) * mid


def _acceptable(q: float, price: float, fee: float, locked: bool, cfg: StrategyConfig) -> bool:
    e = q - price - fee
    if locked:
        return price <= cfg.locked_max_price and e >= cfg.locked_min_edge
    if price < cfg.min_price or price > cfg.max_price:
        return False
    return e >= cfg.min_edge and e / price >= cfg.min_roi


def evaluate_buy(mkt: MarketSpec, outcome: str, p_model: float, mid_yes: float | None, locked: bool,
                 book: Book | None, cfg: StrategyConfig) -> tuple[Opportunity | None, str]:
    if book is None or not book.asks:
        return None, "no asks"
    token = mkt.yes_token if outcome == "YES" else mkt.no_token
    fy = fair_yes(p_model if outcome == "YES" else 1.0 - p_model, mid_yes, cfg)
    usable: list[tuple[float, float]] = []
    limit = None
    best_edge = None
    q_best = None
    first_ask = book.asks[0][0]
    for price, size in book.asks:
        if price > first_ask + cfg.max_walk + 1e-9:
            break  # sweeping a thin book: the deeper asks are where we are most likely the one who is wrong
        fee = taker_fee_per_share(price, mkt.fee_rate, mkt.fee_exponent)
        if locked:
            q = p_model
        elif fy is not None:
            q = fy if outcome == "YES" else 1.0 - fy
        else:
            # No trustworthy market reference: shrink toward the price we would pay.
            q = cfg.model_weight * p_model + (1.0 - cfg.model_weight) * price
        if not _acceptable(q, price, fee, locked, cfg):
            break
        usable.append((price, size))
        limit = price
        if best_edge is None:
            best_edge = q - price - fee
            q_best = q
    if not usable:
        a = book.asks[0][0]
        return None, f"ask {a:.3f} vs p {p_model:.3f}"
    return Opportunity(
        market=mkt, outcome=outcome, token_id=token, p_model=p_model, p_fair=float(q_best), locked=locked,
        best_price=usable[0][0], limit_price=float(limit), edge=float(best_edge), levels=usable,
    ), "edge"


def find_opportunities(ev: EventSpec, pred: Prediction, books: dict[str, Book], cfg: StrategyConfig) -> tuple[list[Opportunity], list[dict]]:
    """All buy opportunities in one event, plus a diagnostic row per bucket for the dashboard."""
    opps: list[Opportunity] = []
    rows: list[dict] = []
    if not pred.reliable:
        return opps, rows
    for i, m in enumerate(ev.markets):
        if not m.accepting_orders or m.closed:
            continue
        p_yes = float(pred.probs[i])
        yes_book = books.get(m.yes_token)
        no_book = books.get(m.no_token)
        mid = market_mid(yes_book, cfg)
        li = pred.locked_index
        locked_yes = li == i
        locked_no = pred.dead[i] or (li is not None and li != i)
        for outcome, book, p_out, locked in (
            ("YES", yes_book, p_yes, locked_yes),
            ("NO", no_book, 1.0 - p_yes, locked_no),
        ):
            opp, why = evaluate_buy(m, outcome, p_out, mid, locked, book, cfg)
            price = book.best_ask if book else None
            if opp:
                opps.append(opp)
            rows.append({
                "market_id": m.market_id, "label": m.bucket.label, "outcome": outcome,
                "p_model": p_out, "p_fair": opp.p_fair if opp else None,
                "price": price, "edge": opp.edge if opp else (p_out - price if price is not None else None),
                "action": "candidate" if opp else "pass", "note": ("LOCKED " if locked else "") + why,
            })
    opps.sort(key=lambda o: o.edge, reverse=True)
    return opps, rows


def fit_blend_weight(samples: list[tuple[str, list[float], list[float], int]], prior: float,
                     prior_events: float = 60.0, lo: float = 0.1, hi: float = 0.9) -> tuple[float, int, float | None]:
    """Learn how much to trust the model vs the market from resolved events.

    Grid-searches w in w*model + (1-w)*market for the lowest Brier score (each event weighted
    equally however often it was predicted), then shrinks toward ``prior`` with ``prior_events``
    pseudo-events and clamps to [lo, hi]. Returns (weight, events used, raw best weight).
    """
    by_event: dict[str, list[tuple[list[float], list[float], int]]] = {}
    for eid, model, market, winner in samples:
        by_event.setdefault(eid, []).append((model, market, winner))
    n = len(by_event)
    if n == 0:
        return prior, 0, None
    best_w, best_b = prior, math.inf
    for k in range(21):
        w = k / 20
        tot = 0.0
        for preds in by_event.values():
            e = 0.0
            for model, market, winner in preds:
                e += sum((w * a + (1 - w) * b - (1.0 if i == winner else 0.0)) ** 2
                         for i, (a, b) in enumerate(zip(model, market)))
            tot += e / len(preds)
        if tot < best_b - 1e-12:
            best_w, best_b = w, tot
    shrunk = (n * best_w + prior_events * prior) / (n + prior_events)
    return min(max(shrunk, lo), hi), n, best_w


def kelly_stake(opp: Opportunity, equity: float, cfg: StrategyConfig) -> float:
    a = opp.best_price
    fee = taker_fee_per_share(a, opp.market.fee_rate, opp.market.fee_exponent)
    cost = a + fee
    if cost >= 1.0:
        return 0.0
    f = (opp.p_fair - cost) / (1.0 - cost)
    return max(0.0, f * cfg.kelly_fraction * equity)


@dataclass
class RiskState:
    equity: float
    cash: float
    exposure_total: float
    exposure_event: float
    exposure_market: float
    open_positions: int
    halted: bool


def risk_budget(state: RiskState, cfg: RiskConfig, live_cap: float | None = None) -> tuple[float, str]:
    if state.halted:
        return 0.0, "halted (daily loss limit or paused)"
    if state.equity <= 0:
        return 0.0, "no equity"
    if state.open_positions >= cfg.max_open_positions:
        return 0.0, "max open positions"
    caps = {
        "trade": min(cfg.max_trade_usd, cfg.max_trade_frac * state.equity),
        "market": cfg.max_market_usd - state.exposure_market,
        "event": cfg.max_event_frac * state.equity - state.exposure_event,
        "total": cfg.max_total_exposure_frac * state.equity - state.exposure_total,
        "cash": state.cash * 0.98,
    }
    if live_cap is not None:
        caps["live"] = live_cap
    name, value = min(caps.items(), key=lambda kv: kv[1])
    return max(0.0, value), name


def floor_shares(x: float) -> float:
    """Round down to 0.01 shares, immune to float noise (0.29*100 = 28.999...)."""
    return math.floor(x * 100 + 1e-7) / 100.0


def plan_fill(levels: list[tuple[float, float]], budget: float, fee_rate: float, fee_exp: float) -> tuple[float, float, float]:
    """Shares, notional (excl. fee) and fee when spending up to ``budget`` (incl. fee) across ``levels``."""
    shares = notional = fee = 0.0
    remaining = budget
    for price, size in levels:
        fps = taker_fee_per_share(price, fee_rate, fee_exp)
        unit = price + fps
        take = min(size, remaining / unit)
        take = floor_shares(take)  # share precision 0.01
        if take <= 0:
            break
        shares += take
        notional += take * price
        fee += take * fps
        remaining -= take * unit
        if take < size:
            break
    return shares, notional, fee


@dataclass
class ExitDecision:
    sell: bool
    min_price: float
    reason: str


def evaluate_exit(outcome: str, p_model_outcome: float, p_fair_outcome: float | None, locked_win: bool, locked_lose: bool,
                  book: Book | None, fee_rate: float, fee_exp: float, cfg: StrategyConfig) -> ExitDecision:
    if not cfg.exit_enabled or book is None or book.best_bid is None:
        return ExitDecision(False, 0.0, "")
    bid = book.best_bid
    fee = taker_fee_per_share(bid, fee_rate, fee_exp)
    if locked_win:
        return ExitDecision(False, 0.0, "")  # hold to $1
    if locked_lose:
        if bid - fee > 0.0:
            return ExitDecision(True, max(bid - 0.002, 0.001), "outcome ruled out by observations")
        return ExitDecision(False, 0.0, "")
    q = p_fair_outcome if p_fair_outcome is not None else p_model_outcome
    if bid - fee >= q + cfg.exit_edge:
        return ExitDecision(True, round(q + cfg.exit_edge, 3), f"bid {bid:.3f} > fair {q:.3f}")
    return ExitDecision(False, 0.0, "")
