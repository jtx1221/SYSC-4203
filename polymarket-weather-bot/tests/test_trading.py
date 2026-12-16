from datetime import date
from types import SimpleNamespace

import numpy as np
import pytest

from wxbot.broker import LiveBroker, PaperBroker, walk_bids
from wxbot.config import RiskConfig, StrategyConfig
from wxbot.db import Store
from wxbot.model import Prediction
from wxbot.polymarket import Book, parse_book
from wxbot.rules import Bucket, EventSpec, MarketSpec, taker_fee_per_share
from wxbot.strategy import (
    RiskState,
    evaluate_buy,
    evaluate_exit,
    find_opportunities,
    kelly_stake,
    plan_fill,
    risk_budget,
)


def mkt(i=0, lo=10, hi=10, fee=0.01):
    return MarketSpec(market_id=f"m{i}", condition_id=f"c{i}", bucket=Bucket(lo, hi, f"{lo}°C"), yes_token=f"y{i}",
                      no_token=f"n{i}", tick=0.001, min_size=5, fee_rate=fee, fee_exponent=1, accepting_orders=True,
                      closed=False, yes_price_final=None)


def book(token, bids, asks):
    return Book(token, sorted(bids, key=lambda x: -x[0]), sorted(asks, key=lambda x: x[0]), 0)


def test_parse_book_sorts_best_first():
    b = parse_book({"asset_id": "t", "bids": [{"price": "0.01", "size": "5"}, {"price": "0.40", "size": "10"}],
                    "asks": [{"price": "0.99", "size": "5"}, {"price": "0.45", "size": "3"}]})
    assert b.best_bid == 0.40 and b.best_ask == 0.45 and b.mid() == pytest.approx(0.425)


def test_buy_requires_edge_after_fee_and_blend():
    cfg = StrategyConfig(model_weight=0.70)  # expected values below are worked out for a 0.7 blend
    m = mkt()
    # model 60%, market mid 40% (tight) -> fair = .7*.6+.3*.4 = .54 ; ask .45 -> edge .54-.45-fee ≈ .0875
    yes = book("y0", [(0.35, 100)], [(0.45, 50), (0.47, 50), (0.52, 50)])
    opp, _ = evaluate_buy(m, "YES", 0.60, 0.40, False, yes, cfg)
    assert opp is not None
    assert opp.p_fair == pytest.approx(0.54)
    assert opp.edge == pytest.approx(0.54 - 0.45 - taker_fee_per_share(0.45, 0.01, 1))
    # .47 still passes (edge .0675, roi .14); .52 fails (edge .0175)
    assert opp.limit_price == 0.47 and len(opp.levels) == 2
    # no edge when the model agrees with the market
    opp2, _ = evaluate_buy(m, "YES", 0.42, 0.40, False, yes, cfg)
    assert opp2 is None


def test_no_mid_shrinks_toward_price():
    cfg = StrategyConfig(model_weight=0.70)  # expected values below are worked out for a 0.7 blend
    m = mkt()
    yes = book("y0", [], [(0.30, 50)])
    opp, _ = evaluate_buy(m, "YES", 0.40, None, False, yes, cfg)
    # q = .7*.4 + .3*.3 = .37 -> edge .07 - fee
    assert opp is not None and opp.p_fair == pytest.approx(0.37)
    opp, _ = evaluate_buy(m, "YES", 0.35, None, False, yes, cfg)
    assert opp is None


def test_price_limits_and_locked_override():
    cfg = StrategyConfig(model_weight=0.70)  # expected values below are worked out for a 0.7 blend
    m = mkt()
    cheap = book("y0", [], [(0.01, 100)])
    assert evaluate_buy(m, "YES", 0.20, None, False, cheap, cfg)[0] is None  # below min_price
    dear = book("n0", [], [(0.97, 100)])
    assert evaluate_buy(m, "NO", 0.999, None, False, dear, cfg)[0] is None  # above max_price
    opp, _ = evaluate_buy(m, "NO", 1.0, None, True, dear, cfg)  # outcome decided by observations
    assert opp is not None and opp.locked and opp.edge == pytest.approx(0.03 - taker_fee_per_share(0.97, 0.01, 1))


def test_find_opportunities_respects_reliability_and_dead_buckets():
    cfg = StrategyConfig(model_weight=0.70)  # expected values below are worked out for a 0.7 blend
    ms = [mkt(0, None, 9), mkt(1, 10, 10), mkt(2, 11, None)]
    ev = EventSpec("e", "s", "t", "X", "high", "C", "ABCD", date(2026, 1, 1), ms)
    probs = np.array([0.0, 0.2, 0.8])
    pred = Prediction(probs, 10.5, 1.0, 10, [True, False, False], None, False, True, 10, 3.0, 1.0, "det")
    books = {
        "y0": book("y0", [(0.01, 10)], [(0.02, 10)]),
        "n0": book("n0", [(0.97, 10)], [(0.98, 100)]),  # dead bucket: NO pays $1 for sure
        "y1": book("y1", [(0.19, 10)], [(0.21, 10)]),
        "n1": book("n1", [(0.78, 10)], [(0.80, 10)]),
        "y2": book("y2", [(0.78, 10)], [(0.80, 10)]),
        "n2": book("n2", [(0.19, 10)], [(0.21, 10)]),
    }
    opps, rows = find_opportunities(ev, pred, books, cfg)
    assert [(o.market.market_id, o.outcome, o.locked) for o in opps] == [("m0", "NO", True)]
    assert len(rows) == 6
    pred.reliable = False
    assert find_opportunities(ev, pred, books, cfg) == ([], [])


def test_plan_fill_walks_book_with_fees():
    shares, notional, fee = plan_fill([(0.40, 10), (0.50, 100)], 10.0, 0.01, 1)
    unit1 = 0.40 + taker_fee_per_share(0.40, 0.01, 1)
    unit2 = 0.50 + taker_fee_per_share(0.50, 0.01, 1)
    exp2 = int(((10.0 - 10 * unit1) / unit2) * 100) / 100
    assert shares == pytest.approx(10 + exp2)
    assert notional + fee <= 10.0 + 1e-9


def test_risk_budget_caps():
    cfg = RiskConfig()
    st = RiskState(equity=1000, cash=1000, exposure_total=0, exposure_event=0, exposure_market=0, open_positions=0, halted=False)
    assert risk_budget(st, cfg) == (20.0, "trade")
    st.exposure_event = 45
    assert risk_budget(st, cfg)[0] == pytest.approx(5.0)
    st.exposure_event = 0
    st.exposure_total = 499
    assert risk_budget(st, cfg)[0] == pytest.approx(1.0)
    st.halted = True
    assert risk_budget(st, cfg)[0] == 0.0
    st.halted = False
    st.exposure_total = 0
    assert risk_budget(st, cfg, live_cap=7.5)[0] == 7.5


def test_kelly_stake():
    cfg = StrategyConfig(model_weight=0.70)  # expected values below are worked out for a 0.7 blend
    m = mkt(fee=0.0)
    opp, _ = evaluate_buy(m, "YES", 0.60, 0.40, False, book("y0", [(0.39, 10)], [(0.41, 100)]), cfg)
    # fair .54, cost .41 -> f = .13/.59 ; quarter Kelly of $1000
    assert kelly_stake(opp, 1000, cfg) == pytest.approx(0.25 * 1000 * (0.54 - 0.41) / 0.59)


def test_exit_rules():
    cfg = StrategyConfig(model_weight=0.70)  # expected values below are worked out for a 0.7 blend
    b = book("y0", [(0.70, 10)], [(0.72, 10)])
    assert evaluate_exit("YES", 0.55, 0.60, False, False, b, 0.01, 1, cfg).sell  # bid .70 > fair .60 + .06
    assert not evaluate_exit("YES", 0.70, 0.68, False, False, b, 0.01, 1, cfg).sell
    assert not evaluate_exit("YES", 0.1, 0.1, True, False, b, 0.01, 1, cfg).sell  # never sell a locked winner
    assert evaluate_exit("YES", 0.0, 0.0, False, True, book("y0", [(0.01, 10)], []), 0.01, 1, cfg).sell


def test_paper_broker_and_accounting(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    cfg = StrategyConfig(model_weight=0.70)  # expected values below are worked out for a 0.7 blend
    m = mkt()
    ev = EventSpec("e1", "s", "Highest temperature in X on January 1?", "X", "high", "C", "ABCD", date(2026, 1, 1), [m])
    opp, _ = evaluate_buy(m, "YES", 0.60, 0.40, False, book("y0", [(0.35, 100)], [(0.45, 50)]), cfg)
    fill = PaperBroker().buy(opp, 10.0)
    assert fill.shares == pytest.approx(int(10.0 / (0.45 + taker_fee_per_share(0.45, 0.01, 1)) * 100) / 100)
    pid = store.record_buy(mode="paper", ev=ev, mkt=m, outcome="YES", token_id="y0", shares=fill.shares, price=fill.avg_price,
                           fee=fill.fee, p_model=0.6, p_fair=0.54, edge=0.08, reason="test")
    cost = fill.shares * fill.avg_price + fill.fee
    assert store.paper_cash(1000) == pytest.approx(1000 - cost)
    # sell half
    half = round(fill.shares / 2, 2)
    sold, gross, fee = walk_bids([(0.60, 100)], half, 0.5, 0.01, 1)
    pnl = store.record_sell(mode="paper", position_id=pid, shares=sold, price=gross / sold, fee=fee, reason="t")
    assert pnl == pytest.approx(gross - fee - cost * sold / fill.shares)
    # settle the rest as a win
    left = fill.shares - sold
    pnl2 = store.record_settlement(mode="paper", position_id=pid, payout_per_share=1.0)
    assert pnl2 == pytest.approx(left - cost * left / fill.shares)
    pos = store.con.execute("SELECT * FROM positions WHERE id=?", (pid,)).fetchone()
    assert pos["status"] == "won" and pos["realized"] == pytest.approx(pnl + pnl2)
    assert store.paper_cash(1000) == pytest.approx(1000 + pnl + pnl2)
    assert store.open_positions("paper") == []


def test_losing_settlement(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    m = mkt()
    ev = EventSpec("e1", "s", "t", "X", "high", "C", "ABCD", date(2026, 1, 1), [m])
    pid = store.record_buy(mode="paper", ev=ev, mkt=m, outcome="NO", token_id="n0", shares=10, price=0.3, fee=0.01,
                           p_model=0.5, p_fair=0.5, edge=0.1, reason="t")
    pnl = store.record_settlement(mode="paper", position_id=pid, payout_per_share=0.0)
    assert pnl == pytest.approx(-3.01)
    assert store.con.execute("SELECT status FROM positions WHERE id=?", (pid,)).fetchone()["status"] == "lost"


class FakeClient:
    def __init__(self, resp):
        self.resp = resp
        self.calls = []
        self.wallet = "0xabc"

    def place_market_order(self, **kw):
        self.calls.append(kw)
        return self.resp

    def get_balance_allowance(self, **kw):
        return SimpleNamespace(balance=12_340_000, allowances={})


def test_live_broker_buy_uses_fak_with_price_cap():
    cfg = StrategyConfig(model_weight=0.70)  # expected values below are worked out for a 0.7 blend
    m = mkt()
    opp, _ = evaluate_buy(m, "YES", 0.60, 0.40, False, book("y0", [(0.35, 100)], [(0.45, 50), (0.47, 50)]), cfg)
    resp = SimpleNamespace(ok=True, order_id="o1", status="matched", making_amount=9.0, taking_amount=20.0)
    client = FakeClient(resp)
    br = LiveBroker("k", client=client)
    fill = br.buy(opp, 9.999)
    call = client.calls[0]
    assert call["order_type"] == "FAK" and call["side"] == "BUY" and str(call["amount"]) == "9.99"
    assert str(call["max_price"]) == "0.47" and call["token_id"] == "y0"
    assert fill.shares == 20.0 and fill.avg_price == pytest.approx(0.45)
    assert br.cash() == pytest.approx(12.34)


def test_live_broker_rejected_order_records_nothing():
    cfg = StrategyConfig(model_weight=0.70)  # expected values below are worked out for a 0.7 blend
    m = mkt()
    opp, _ = evaluate_buy(m, "YES", 0.60, 0.40, False, book("y0", [(0.35, 100)], [(0.45, 50)]), cfg)
    client = FakeClient(SimpleNamespace(ok=False, code="fak_not_filled", message="no match"))
    assert LiveBroker("k", client=client).buy(opp, 5.0) is None


def test_books_batch_failure_falls_back_to_single_requests():
    from wxbot.http import HttpError
    from wxbot.polymarket import Polymarket

    class Http:
        def __init__(self):
            self.gets = []

        def post_json(self, url, body):
            raise HttpError(url, 400, "bad token in batch")

        def get_json(self, url, params=None):
            t = params["token_id"]
            self.gets.append(t)
            if t == "bad":
                raise HttpError(url, 404, "no book")
            return {"asset_id": t, "bids": [{"price": "0.40", "size": "10"}, {"price": "0.45", "size": "5"}],
                    "asks": [{"price": "0.50", "size": "7"}], "timestamp": "1"}

    http = Http()
    pm = Polymarket(http)
    pm.clob_gate.min_interval_s = 0
    out = pm.books(["a", "bad", "b", "a"])
    assert set(out) == {"a", "b"}
    assert http.gets == ["a", "bad", "b"]
    assert out["a"].best_bid == 0.45 and out["a"].best_ask == 0.50


def test_http_never_sleeps_on_retry_after():
    from wxbot.http import make_session

    retry = make_session().get_adapter("https://example.com").max_retries
    assert retry.respect_retry_after_header is False
    assert 429 not in (retry.status_forcelist or ())


def test_open_meteo_429_uses_retry_after_and_blocks_further_calls():
    from datetime import UTC, datetime, timedelta

    import pytest

    from wxbot.forecast import OpenMeteo, RateLimited
    from wxbot.http import HttpError

    class Http:
        calls = 0

        def get_json(self, url, params=None):
            Http.calls += 1
            raise HttpError(url, 429, '{"reason":"Daily API request limit exceeded"}', retry_after=13609)

    om = OpenMeteo(Http(), None)
    om.gate.min_interval_s = 0
    with pytest.raises(RateLimited):
        om.ensemble(40.0, -73.0, ["gfs_seamless"])
    until = om.blocked_until["ensemble"]
    assert timedelta(seconds=13609) <= until - datetime.now(UTC) <= timedelta(seconds=13609 + 120)
    with pytest.raises(RateLimited):
        om.ensemble(40.0, -73.0, ["gfs_seamless"])
    assert Http.calls == 1  # second call refused locally, no request sent


def test_fit_blend_weight_learns_who_is_better_and_shrinks():
    from wxbot.strategy import fit_blend_weight

    # market always right, model always wrong -> weight falls toward the floor, held back by the prior
    samples = [(f"e{i}", [0.0, 1.0], [1.0, 0.0], 0) for i in range(200)]
    w, n, raw = fit_blend_weight(samples, prior=0.7, prior_events=60)
    assert n == 200 and raw == 0.0
    assert w == pytest.approx(max(0.1, (200 * 0.0 + 60 * 0.7) / 260))
    # model always right -> weight rises but is capped
    samples = [(f"e{i}", [1.0, 0.0], [0.5, 0.5], 0) for i in range(500)]
    w, n, raw = fit_blend_weight(samples, prior=0.7, prior_events=60)
    assert raw == 1.0 and w == 0.9
    # no data -> prior; repeated predictions of one event count once
    assert fit_blend_weight([], 0.7) == (0.7, 0, None)
    many = [("e1", [0.0, 1.0], [1.0, 0.0], 0)] * 50
    assert fit_blend_weight(many, 0.7, 60)[1] == 1


def test_buy_never_walks_more_than_max_walk_above_best_ask():
    from wxbot.strategy import evaluate_buy

    cfg = StrategyConfig(model_weight=0.70)  # expected values below are worked out for a 0.7 blend
    m = MarketSpec("m", "c", Bucket(50, 51, "50-51°F"), "y", "n", 0.001, 5, 0.0, 1, True, False, None)
    book = Book("y", [(0.10, 100)], [(0.20, 5), (0.22, 5), (0.23, 5), (0.30, 500)], 0)
    opp, why = evaluate_buy(m, "YES", 0.90, None, False, book, cfg)
    assert opp is not None
    assert [p for p, _ in opp.levels] == [0.20, 0.22, 0.23]  # 0.30 is more than 3c above the best ask
    assert opp.limit_price == 0.23


def test_clock_check_takes_the_smallest_reading_and_handles_bad_headers():
    from email.utils import format_datetime
    from datetime import UTC, datetime

    from wxbot.http import ClockCheck

    c = ClockCheck()
    assert c.skew() is None
    c.observe(None)
    c.observe("not a date")
    c.observe("")
    assert c.skew() is None
    t = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    hdr = format_datetime(t, usegmt=True)
    c.observe(hdr, local_ts=t.timestamp() + 4.0)  # slow response: 4 s of latency
    c.observe(hdr, "30", local_ts=t.timestamp() + 31.0)  # cached 30 s ago, 1 s latency
    c.observe(hdr, "bad", local_ts=t.timestamp() + 2.0)  # unparsable Age counts as 0
    assert c.skew() == 1.0
    c.observe(hdr, local_ts=t.timestamp() - 300)  # this machine is 5 min slow
    assert c.skew() == -300.0


def test_log_file_rotates(tmp_path):
    import logging

    from wxbot.__main__ import _logging

    root = logging.getLogger()
    saved = root.handlers[:]
    root.handlers.clear()
    try:
        _logging(str(tmp_path / "logs" / "wxbot.log"), verbose=False)
        files = [h for h in root.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
        assert len(files) == 1 and files[0].maxBytes == 5_000_000 and files[0].backupCount == 3
    finally:
        for h in root.handlers:
            h.close()
        root.handlers[:] = saved


def test_clock_check_forgets_readings_after_the_clock_is_stepped(monkeypatch):
    """Pi boots 5 min slow, NTP steps it right: the stale 'slow' readings must not linger."""
    from email.utils import format_datetime
    from datetime import UTC, datetime
    from types import SimpleNamespace

    import wxbot.http as http_mod

    true_now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC).timestamp()
    clock = {"wall": true_now - 300, "mono": 1000.0}
    monkeypatch.setattr(http_mod, "time", SimpleNamespace(time=lambda: clock["wall"], monotonic=lambda: clock["mono"]))
    c = http_mod.ClockCheck()
    for i in range(5):
        hdr = format_datetime(datetime.fromtimestamp(true_now + i, UTC), usegmt=True)
        c.observe(hdr)
        clock["wall"] += 1
        clock["mono"] += 1
    assert c.skew() == -300.0
    clock["wall"] += 300  # NTP steps the wall clock; monotonic time does not jump
    c.observe(format_datetime(datetime.fromtimestamp(clock["wall"], UTC), usegmt=True))
    assert c.skew() == 0.0
