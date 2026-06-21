import math

from backend.arb import (
    Market,
    Quote,
    ev_percent,
    find_arb,
    find_ev,
    implied_prob,
    no_vig_fair_odds,
)


def _two_way(o_a, books_a, o_b, books_b):
    """Build a 2-outcome h2h market. books_* is list of (book, price)."""
    return Market(
        sport="soccer",
        event="A vs B",
        market="h2h",
        outcomes={
            "A": [Quote(b, p) for b, p in books_a],
            "B": [Quote(b, p) for b, p in books_b],
        },
    )


def test_implied_prob():
    assert implied_prob(2.0) == 0.5
    assert math.isclose(implied_prob(4.0), 0.25)


def test_clear_arb_detected():
    # 2.10 / 2.10 at different books: Σ(1/odds)=0.952 -> ~5.04% margin
    m = _two_way(2.10, [("BookX", 2.10)], 2.10, [("BookY", 2.10)])
    arb = find_arb(m)
    assert arb is not None
    assert math.isclose(arb.margin_pct, 1 / 0.9523809 - 1, rel_tol=1e-4)
    assert math.isclose(arb.margin_pct, 0.0504, abs_tol=1e-3)
    assert {leg.book for leg in arb.legs} == {"BookX", "BookY"}


def test_picks_best_price_across_books():
    m = _two_way(
        2.05, [("Soft", 2.05), ("Best", 2.20)],
        1.95, [("Other", 1.95), ("BestB", 2.05)],
    )
    arb = find_arb(m)
    assert arb is not None
    chosen = {leg.outcome: (leg.book, leg.odds) for leg in arb.legs}
    assert chosen["A"] == ("Best", 2.20)
    assert chosen["B"] == ("BestB", 2.05)


def test_no_arb_when_margin_positive_for_book():
    # 1.90 / 1.90 -> Σ=1.0526 > 1, no arb
    m = _two_way(1.90, [("X", 1.90)], 1.90, [("Y", 1.90)])
    assert find_arb(m) is None


def test_min_margin_threshold_filters():
    m = _two_way(2.02, [("X", 2.02)], 2.02, [("Y", 2.02)])  # ~0.99% margin
    assert find_arb(m, min_margin=0.02) is None
    assert find_arb(m, min_margin=0.005) is not None


def test_single_book_both_sides_rejected():
    m = _two_way(2.10, [("Same", 2.10)], 2.10, [("Same", 2.10)])
    assert find_arb(m) is None


def test_no_vig_fair_odds_symmetric():
    fair = no_vig_fair_odds({"A": 1.90, "B": 1.90})
    assert math.isclose(fair["A"], 2.0, rel_tol=1e-9)
    assert math.isclose(fair["B"], 2.0, rel_tol=1e-9)


def test_ev_percent():
    # fair prob 0.5, offered 2.10 -> +5% EV
    assert math.isclose(ev_percent(0.5, 2.10), 0.05, abs_tol=1e-9)
    assert ev_percent(0.5, 1.90) < 0


def test_find_ev_flags_soft_overpriced_book():
    m = _two_way(
        1.90, [("Pinnacle", 1.90), ("Soft", 2.10)],
        1.90, [("Pinnacle", 1.90), ("Soft", 1.80)],
    )
    evs = find_ev(m, sharp_book="Pinnacle", min_ev=0.01)
    assert len(evs) == 1
    e = evs[0]
    assert e.book == "Soft" and e.outcome == "A"
    assert math.isclose(e.ev_pct, 0.05, abs_tol=1e-6)
