import math

from backend.stakes import (
    dutch,
    dutch_for_target_profit,
    free_bet,
    lay_stake,
    qualifying_bet,
)


def test_dutch_equal_return():
    plan = dutch([2.10, 2.10], 1000.0)
    # equal stakes, return identical regardless of outcome
    assert math.isclose(plan.stakes[0], plan.stakes[1], rel_tol=1e-9)
    for stake, odd in zip(plan.stakes, [2.10, 2.10]):
        assert math.isclose(stake * odd, plan.guaranteed_return, rel_tol=1e-9)
    assert math.isclose(plan.total_stake, sum(plan.stakes), rel_tol=1e-9)
    assert math.isclose(plan.profit, plan.guaranteed_return - 1000.0, rel_tol=1e-9)
    assert plan.profit > 0


def test_dutch_uneven_odds_returns_equalise():
    plan = dutch([2.20, 2.05], 1000.0)
    r0 = plan.stakes[0] * 2.20
    r1 = plan.stakes[1] * 2.05
    assert math.isclose(r0, r1, rel_tol=1e-9)


def test_dutch_no_arb_negative_profit():
    plan = dutch([1.90, 1.90], 1000.0)
    assert plan.profit < 0  # paying the book's vig


def test_dutch_for_target_profit():
    plan = dutch_for_target_profit([2.10, 2.10], target_profit=50.0)
    assert math.isclose(plan.profit, 50.0, rel_tol=1e-6)


def test_dutch_for_target_profit_rejects_non_arb():
    try:
        dutch_for_target_profit([1.90, 1.90], 50.0)
    except ValueError:
        return
    raise AssertionError("expected ValueError on non-arb odds")


def test_lay_stake_no_commission():
    # back 100 @3.0, lay @3.0, 0% -> lay 100
    assert math.isclose(lay_stake(100, 3.0, 3.0, 0.0), 100.0, rel_tol=1e-9)


def test_lay_stake_with_commission():
    assert math.isclose(lay_stake(100, 3.0, 3.0, 0.05), 100 * 3.0 / 2.95, rel_tol=1e-9)


def test_qualifying_bet_lines_close():
    mb = qualifying_bet(100, 3.0, 3.0, 0.0)
    assert math.isclose(mb.profit_if_back_wins, mb.profit_if_lay_wins, abs_tol=1e-6)


def test_free_bet_extracts_value():
    # SNR free bet should net a healthy fraction of stake regardless of result
    mb = free_bet(100, 5.0, 5.2, 0.02)
    assert mb.worst_case > 0
    assert math.isclose(mb.profit_if_back_wins, mb.profit_if_lay_wins, abs_tol=0.5)
