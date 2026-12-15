"""Order execution. PaperBroker simulates taker fills against the live book; LiveBroker uses Polymarket's SDK."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from .http import Http
from .polymarket import Book
from .rules import taker_fee_per_share
from .strategy import Opportunity, floor_shares, plan_fill

log = logging.getLogger(__name__)

GEOBLOCK_URL = "https://polymarket.com/api/geoblock"


@dataclass
class Fill:
    shares: float
    avg_price: float
    fee: float
    order_id: str = ""
    status: str = "filled"


def walk_bids(bids: list[tuple[float, float]], shares: float, min_price: float, fee_rate: float, fee_exp: float) -> tuple[float, float, float]:
    sold = gross = fee = 0.0
    remaining = shares
    for price, size in bids:
        if price < min_price or remaining <= 0:
            break
        take = floor_shares(min(size, remaining))
        if take <= 0:
            break
        sold += take
        gross += take * price
        fee += take * taker_fee_per_share(price, fee_rate, fee_exp)
        remaining -= take
    return sold, gross, fee


class PaperBroker:
    mode = "paper"

    def buy(self, opp: Opportunity, budget_usd: float) -> Fill | None:
        shares, notional, fee = plan_fill(opp.levels, budget_usd, opp.market.fee_rate, opp.market.fee_exponent)
        if shares <= 0:
            return None
        return Fill(shares, notional / shares, fee, order_id="paper", status="filled")

    def sell(self, token_id: str, shares: float, min_price: float, book: Book, fee_rate: float, fee_exp: float) -> Fill | None:
        sold, gross, fee = walk_bids(book.bids, shares, min_price, fee_rate, fee_exp)
        if sold <= 0:
            return None
        return Fill(sold, gross / sold, fee, order_id="paper", status="filled")


def check_geoblock(http: Http) -> tuple[bool, str]:
    """(allowed, detail). Fails closed: any error means not allowed."""
    try:
        data = http.get_json(GEOBLOCK_URL)
    except Exception as exc:  # noqa: BLE001 - any failure must block live trading
        return False, f"geoblock check failed: {exc}"
    if not isinstance(data, dict) or "blocked" not in data:
        return False, f"unexpected geoblock response: {str(data)[:200]}"
    where = f"{data.get('country', '?')}/{data.get('region', '?')}"
    if data["blocked"] is not False:
        return False, f"Polymarket reports trading is blocked from your location ({where})"
    return True, f"allowed ({where})"


def _dec(x: float, places: str) -> Decimal:
    return Decimal(str(x)).quantize(Decimal(places), rounding=ROUND_DOWN)


class LiveBroker:
    """Real orders via the official SDK (``pip install polymarket-client``).

    Orders are FAK (fill-and-kill) taker orders bounded by a worst price, so an
    order can never fill at a price the strategy did not accept, and nothing
    rests on the book after the call returns.
    """

    mode = "live"

    def __init__(self, private_key: str, wallet: str | None = None, client=None):
        if client is not None:
            self.client = client
            return
        try:
            from polymarket import SecureClient  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("Live mode needs the official SDK: pip install -r requirements-live.txt") from exc
        self.client = SecureClient.create(private_key=private_key, wallet=wallet)

    @property
    def wallet(self) -> str:
        return str(self.client.wallet)

    def cash(self) -> float:
        bal = self.client.get_balance_allowance(asset_type="COLLATERAL")
        return int(bal.balance) / 1e6

    def token_balance(self, token_id: str) -> float:
        bal = self.client.get_balance_allowance(asset_type="CONDITIONAL", token_id=token_id)
        return int(bal.balance) / 1e6

    @staticmethod
    def _amounts(resp, side: str, limit: float) -> tuple[float, float] | None:
        """(shares, usd) from an accepted order response, validated against the price bound."""
        making, taking = float(resp.making_amount), float(resp.taking_amount)
        if side == "BUY":
            shares, usd = taking, making
        else:
            shares, usd = making, taking
        if shares <= 0 or usd <= 0:
            return None
        avg = usd / shares
        ok = avg <= limit + 0.011 if side == "BUY" else avg >= limit - 0.011
        if not ok or not 0 < avg < 1:
            log.error("order %s amounts look inconsistent (making=%s taking=%s); recorded via balance reconciliation",
                      resp.order_id, making, taking)
            return None
        return shares, usd

    def _balance_delta(self, token_id: str, before: float | None) -> float:
        """Shares gained since ``before`` (polls briefly: settlement is asynchronous)."""
        if before is None:
            return 0.0
        for _ in range(4):
            time.sleep(2.0)
            try:
                delta = self.token_balance(token_id) - before
            except Exception:  # noqa: BLE001
                continue
            if abs(delta) > 1e-6:
                return delta
        return 0.0

    def buy(self, opp: Opportunity, budget_usd: float) -> Fill | None:
        amount = _dec(budget_usd, "0.01")
        if amount < Decimal("1.00"):
            return None
        try:
            before: float | None = self.token_balance(opp.token_id)
        except Exception:  # noqa: BLE001
            before = None
        try:
            resp = self.client.place_market_order(
                token_id=opp.token_id, side="BUY", amount=amount,
                max_price=Decimal(str(opp.limit_price)), order_type="FAK",
            )
        except Exception as exc:  # noqa: BLE001 - SDK raises several error types; never crash the loop
            log.error("live BUY failed for %s: %s", opp.token_id, exc)
            return None
        if not getattr(resp, "ok", False):
            log.warning("live BUY rejected: %s %s", getattr(resp, "code", "?"), getattr(resp, "message", ""))
            return None
        amounts = self._amounts(resp, "BUY", opp.limit_price)
        if amounts is None:
            # Accepted but amounts unclear: measure what we actually received on-chain.
            delta = self._balance_delta(opp.token_id, before)
            if delta <= 0:
                log.error("BUY %s accepted (status %s) but no fill measured yet; reconcile on polymarket.com",
                          resp.order_id, getattr(resp, "status", "?"))
                return None
            # Price unknown: book it at the worst price we allowed (conservative P&L).
            return Fill(delta, opp.limit_price, delta * taker_fee_per_share(opp.limit_price, opp.market.fee_rate,
                        opp.market.fee_exponent), order_id=str(resp.order_id), status="reconciled")
        shares, usd = amounts
        avg = usd / shares
        fee = shares * taker_fee_per_share(avg, opp.market.fee_rate, opp.market.fee_exponent)
        return Fill(shares, avg, fee, order_id=str(resp.order_id), status=str(resp.status))

    def sell(self, token_id: str, shares: float, min_price: float, book: Book, fee_rate: float, fee_exp: float) -> Fill | None:
        qty = _dec(shares, "0.01")
        if qty <= 0:
            return None
        try:
            resp = self.client.place_market_order(
                token_id=token_id, side="SELL", shares=qty, min_price=Decimal(str(round(min_price, 3))), order_type="FAK",
            )
        except Exception as exc:  # noqa: BLE001
            log.error("live SELL failed for %s: %s", token_id, exc)
            return None
        if not getattr(resp, "ok", False):
            log.warning("live SELL rejected: %s %s", getattr(resp, "code", "?"), getattr(resp, "message", ""))
            return None
        amounts = self._amounts(resp, "SELL", min_price)
        if amounts is None:
            return None
        sold, usd = amounts
        avg = usd / sold
        fee = sold * taker_fee_per_share(avg, fee_rate, fee_exp)
        return Fill(sold, avg, fee, order_id=str(resp.order_id), status=str(resp.status))

    def redeem(self, condition_id: str) -> bool:
        try:
            handle = self.client.redeem_positions(condition_id=condition_id)
            handle.wait()
            return True
        except Exception as exc:  # noqa: BLE001
            log.error("redeem failed for %s: %s (redeem manually on polymarket.com)", condition_id, exc)
            return False
