"""Stake-sizing calculators. Pure functions, unit-tested (tests/test_stakes.py).

Primary path for Canada is DUTCHING (back every outcome across books for an
equal return). Lay-based helpers are included as utilities for anyone with
exchange access outside Canada.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class DutchPlan:
    stakes: list[float]      # per-outcome stake (same order as odds)
    total_stake: float
    guaranteed_return: float # payout regardless of which outcome wins
    profit: float
    margin_pct: float        # profit / total_stake

    def rounded(self, places: int = 2) -> "DutchPlan":
        return DutchPlan(
            stakes=[round(s, places) for s in self.stakes],
            total_stake=round(self.total_stake, places),
            guaranteed_return=round(self.guaranteed_return, places),
            profit=round(self.profit, places),
            margin_pct=self.margin_pct,
        )


def dutch(odds: list[float], total_stake: float) -> DutchPlan:
    """Split `total_stake` across outcomes so every outcome returns the same.

    stake_i = total * (1/odds_i) / Σ(1/odds);  return = total / Σ(1/odds).
    If Σ(1/odds) < 1 the return exceeds the stake => guaranteed (arbitrage) profit.
    """
    if total_stake <= 0:
        raise ValueError("total_stake must be positive")
    inv = [1.0 / o for o in odds]
    s = sum(inv)
    stakes = [total_stake * i / s for i in inv]
    guaranteed_return = total_stake / s
    profit = guaranteed_return - total_stake
    return DutchPlan(
        stakes=stakes,
        total_stake=total_stake,
        guaranteed_return=guaranteed_return,
        profit=profit,
        margin_pct=profit / total_stake,
    )


def dutch_for_target_profit(odds: list[float], target_profit: float) -> DutchPlan:
    """Scale a dutch plan so the guaranteed profit equals `target_profit`."""
    base = dutch(odds, 1.0)
    if base.margin_pct <= 0:
        raise ValueError("not an arb; no guaranteed profit at these odds")
    total = target_profit / base.margin_pct
    return dutch(odds, total)


# ---------- exchange / lay utilities (non-Canada) ----------
def lay_stake(
    back_stake: float, back_odds: float, lay_odds: float, commission: float = 0.0
) -> float:
    """Exchange lay stake that fully hedges a back bet.

    lay = back_stake * back_odds / (lay_odds - commission)
    """
    return back_stake * back_odds / (lay_odds - commission)


def lay_liability(lay_st: float, lay_odds: float) -> float:
    return lay_st * (lay_odds - 1.0)


@dataclass
class MatchedBet:
    lay_stake: float
    liability: float
    profit_if_back_wins: float
    profit_if_lay_wins: float
    worst_case: float


def qualifying_bet(
    back_stake: float, back_odds: float, lay_odds: float, commission: float = 0.0
) -> MatchedBet:
    """A normal (non-free) qualifying bet hedged on an exchange. The two profit
    lines should be nearly equal; the small negative is the 'qualifying loss'.
    """
    lay = lay_stake(back_stake, back_odds, lay_odds, commission)
    liability = lay_liability(lay, lay_odds)
    back_wins = back_stake * (back_odds - 1.0) - liability
    lay_wins = lay * (1.0 - commission) - back_stake
    return MatchedBet(lay, liability, back_wins, lay_wins, min(back_wins, lay_wins))


def free_bet(
    free_stake: float, back_odds: float, lay_odds: float, commission: float = 0.0
) -> MatchedBet:
    """Stake-not-returned free bet hedged on an exchange (profit extraction).

    lay = free_stake * (back_odds - 1) / (lay_odds - commission)
    """
    lay = free_stake * (back_odds - 1.0) / (lay_odds - commission)
    liability = lay_liability(lay, lay_odds)
    back_wins = free_stake * (back_odds - 1.0) - liability
    lay_wins = lay * (1.0 - commission)
    return MatchedBet(lay, liability, back_wins, lay_wins, min(back_wins, lay_wins))
