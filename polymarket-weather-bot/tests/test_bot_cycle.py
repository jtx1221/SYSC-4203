"""Full bot cycle with fake network clients: discover -> price -> trade -> mark -> settle."""
import copy
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from wxbot.bot import Bot
from wxbot.config import Config
from wxbot.forecast import ForecastSet, RateLimited, Series
from wxbot.metar import local_day_bounds, parse_metar_text
from wxbot.polymarket import Book
from wxbot.rules import Bucket, EventSpec, MarketSpec

TZ = ZoneInfo("America/New_York")


def diurnal(lh):
    return 5.0 + 10.0 * 0.5 * (1 - np.cos((lh - 3) / 12 * np.pi))  # 5C..15C, peak 15:00 local


def make_event(day):
    labels = [(None, 49)] + [(lo, lo + 1) for lo in range(50, 68, 2)] + [(68, None)]
    markets = []
    for i, (lo, hi) in enumerate(labels):
        label = f"{hi}°F or below" if lo is None else f"{lo}°F or higher" if hi is None else f"{lo}-{hi}°F"
        markets.append(MarketSpec(f"m{i}", f"c{i}", Bucket(lo, hi, label), f"y{i}", f"n{i}", 0.001, 5, 0.01, 1, True, False, None))
    return EventSpec("ev1", "slug", f"Highest temperature in NYC on {day:%B} {day.day}?", "NYC", "high", "F", "KLGA", day, markets)


class FakePM:
    def __init__(self, ev):
        self.ev = ev
        self.resolved = None

    def open_temperature_events(self):
        return [self.ev], {}

    def books(self, tokens):
        # The market badly underprices the 58-59F bucket (8c); everything else sits at 5c.
        out = {}
        for t in tokens:
            i = int(t[1:])
            yes_ask = 0.08 if i == 5 else 0.05
            if t.startswith("y"):
                out[t] = Book(t, [(round(yes_ask - 0.02, 3), 200)], [(yes_ask, 200)], 0)
            else:
                out[t] = Book(t, [(round(1 - yes_ask - 0.01, 3), 200)], [(round(1 - yes_ask + 0.02, 3), 200)], 0)
        return out

    def get_event(self, eid):
        if self.resolved is None:
            return copy.deepcopy(self.ev)
        return self.resolved


class FakeMetar:
    def __init__(self, now):
        lines = []
        t = now - timedelta(days=13)
        t = t.replace(minute=51, second=0, microsecond=0)
        while t < now:
            v = diurnal(((t + timedelta(minutes=9)).astimezone(TZ)).hour)
            tenths = int(round(v * 10))
            whole = (tenths + 5) // 10
            lines.append(f"METAR KLGA {t:%d%H%M}Z 17005KT 10SM {whole:02d}/M05 A2953 RMK AO2 T0{tenths:03d}1050")
            t += timedelta(hours=1)
        self.obs = parse_metar_text("\n".join(lines), now)

    def station_info(self, ids):
        return {"KLGA": {"lat": 40.78, "lon": -73.88, "elev": 9.0, "name": "LaGuardia"}}

    def fetch(self, ids, hours, now):
        cutoff = now - timedelta(hours=hours)
        return {"KLGA": [o for o in self.obs if o.time >= cutoff]}


class FakeOM:
    def __init__(self, now):
        self.now = now
        self.blocked_until = {}

    def deterministic(self, lat, lon, models, past_days, forecast_days=4):
        start = (self.now - timedelta(days=past_days)).replace(minute=0, second=0, microsecond=0)
        times = np.array([int((start + timedelta(hours=h)).timestamp()) for h in range(24 * (past_days + forecast_days))])
        series = []
        for k, m in enumerate(models):
            temps = np.array([diurnal(datetime.fromtimestamp(int(t), UTC).astimezone(TZ).hour) for t in times]) + (k - 3) * 0.1
            series.append(Series(f"det:{m}", m, "det", times, temps))
        return ForecastSet(datetime.now(UTC), "America/New_York", series)

    def ensemble(self, *a, **k):
        raise RateLimited(datetime.now(UTC) + timedelta(hours=1), "limited")


@pytest.fixture
def bot(tmp_path):
    cfg = Config()
    cfg.bot.db_path = str(tmp_path / "bot.db")
    cfg.bot.max_days_ahead = 1
    cfg.strategy.trade_days_ahead = 1  # these tests exercise forecast-only trading on tomorrow's market
    cfg.strategy.trade_model_edges = True  # ...which is off by default
    cfg.strategy.model_weight = 0.70
    b = Bot(cfg)
    now = datetime.now(UTC)
    # trade tomorrow's NYC high (pure forecast, no observations yet)
    day = (now.astimezone(TZ) + timedelta(days=1)).date()
    ev = make_event(day)
    b.pm = FakePM(ev)
    b.metar = FakeMetar(now)
    b.om = FakeOM(now)
    return b


def test_full_cycle_trades_the_mispriced_bucket_and_settles(bot):
    stats = bot.cycle()
    assert stats["events_predicted"] == 1
    pos = bot.store.open_positions("paper")
    assert pos, "expected a position in the mispriced bucket"
    assert "58-59°F" in {p["label"] for p in pos if p["outcome"] == "YES"}
    # every trade cleared the edge threshold, and never both sides of one bucket
    for t in bot.store.con.execute("SELECT * FROM trades WHERE side='BUY'").fetchall():
        assert t["edge"] >= bot.cfg.strategy.min_edge - 1e-9
    held = {(p["market_id"], p["outcome"]) for p in pos}
    assert not any((m, "YES") in held and (m, "NO") in held for m, _ in held)
    # risk limits respected
    total_cost = sum(p["cost"] for p in pos)
    assert total_cost <= bot.cfg.risk.max_event_frac * bot.cfg.bot.paper_starting_cash + 1e-6
    for p in pos:
        assert p["cost"] <= bot.cfg.risk.max_trade_usd + 1e-6
    # signals, heartbeat, equity snapshot written
    assert bot.store.con.execute("SELECT COUNT(*) AS n FROM signals").fetchone()["n"] > 0
    assert bot.store.get("heartbeat")["events_predicted"] == 1
    eq = bot.store.con.execute("SELECT * FROM equity ORDER BY ts").fetchall()
    assert len(eq) == 2
    assert eq[0]["equity"] == pytest.approx(1000.0)  # baseline taken before the first trade
    assert eq[1]["equity"] == pytest.approx(1000.0, abs=total_cost)  # marked at mid
    # second cycle: cooldown prevents immediate re-buying
    n_trades = bot.store.con.execute("SELECT COUNT(*) AS n FROM trades").fetchone()["n"]
    bot.cycle()
    assert bot.store.con.execute("SELECT COUNT(*) AS n FROM trades").fetchone()["n"] == n_trades

    # resolve: 58-59 wins
    ev = bot.pm.ev
    resolved = copy.deepcopy(ev)
    resolved.closed = True
    for i, m in enumerate(resolved.markets):
        m.closed = True
        m.accepting_orders = False
        m.yes_price_final = 1.0 if i == 5 else 0.0
    bot.pm.resolved = resolved
    _, end = local_day_bounds(ev.day, TZ)
    bot.settle(end + timedelta(hours=2), {})
    assert bot.store.open_positions("paper") == []
    rows = bot.store.con.execute("SELECT * FROM positions").fetchall()
    for r in rows:
        assert r["status"] in ("won", "lost")
        if r["outcome"] == "YES" and r["label"] == "58-59°F":
            assert r["status"] == "won" and r["realized"] > 0
    cash = bot.store.paper_cash(1000.0)
    assert cash == pytest.approx(1000.0 + sum(r["realized"] for r in rows))
    assert bot.store.con.execute("SELECT status, winner_index FROM events WHERE event_id='ev1'").fetchone()["winner_index"] == 5


def test_pause_blocks_new_trades(bot):
    bot.store.set("paused", True)
    bot.cycle()
    assert bot.store.open_positions("paper") == []


def test_tomorrows_market_is_priced_but_not_traded_by_default(bot):
    bot.cfg.strategy.trade_days_ahead = 0  # the shipped default
    stats = bot.cycle()
    assert stats["events_predicted"] == 1
    assert bot.store.open_positions("paper") == []
    acts = {r["action"] for r in bot.store.con.execute("SELECT action FROM signals").fetchall()}
    assert "watch" in acts and "candidate" not in acts
    # the same market becomes tradable once it is the station's local day
    bot.cfg.strategy.trade_days_ahead = 1
    bot.cycle()
    assert bot.store.open_positions("paper")


def test_model_edges_are_watched_not_traded_by_default(bot):
    bot.cfg.strategy.trade_model_edges = False  # the shipped default
    bot.cycle()
    assert bot.store.open_positions("paper") == []
    rows = bot.store.con.execute("SELECT action, note FROM signals").fetchall()
    assert not any(r["action"] == "candidate" for r in rows)
    assert any(r["action"] == "watch" and r["note"].startswith("model edge, not traded") for r in rows)


def test_blend_is_learned_from_same_day_predictions_only(bot):
    bot.cycle()  # loads the station (time zone) and stores a prediction made the day before
    ev = bot.pm.ev
    bot.store.upsert_event(ev, status="resolved")
    bot.store.con.execute("UPDATE events SET winner_index=5 WHERE event_id=?", (ev.event_id,))
    bot.store.con.execute("UPDATE predictions SET market=? WHERE event_id=?", ("[" + ",".join(["0.09"] * 11) + "]", ev.event_id))
    bot.store.con.commit()
    assert bot.store.blend_samples(0), "the stored prediction is a valid sample"
    bot.cfg.strategy.trade_days_ahead = 0
    assert bot.store.blend_samples(0, keep=bot._within_trade_horizon) == []  # made the day before: excluded
    bot.cfg.strategy.trade_days_ahead = 1
    assert len(bot.store.blend_samples(0, keep=bot._within_trade_horizon)) == len(bot.store.blend_samples(0))


def test_wrong_system_clock_blocks_trading_until_it_is_fixed(bot):
    """A Raspberry Pi boots with a stale clock until NTP syncs: no trading on a wrong clock."""
    now = datetime.now(UTC)
    stale = format_datetime(now - timedelta(minutes=10), usegmt=True)  # servers say: 10 min earlier
    bot.http.clock.observe(stale, local_ts=now.timestamp())
    stats = bot.cycle()
    assert bot.store.open_positions("paper") == []
    assert stats["clock_skew_s"] == pytest.approx(600, abs=2)
    assert "clock" in bot.notes
    assert bot.store.con.execute("SELECT COUNT(*) AS n FROM errors WHERE source='clock'").fetchone()["n"] == 1
    # once a correct reading arrives the smallest (best) estimate wins and trading resumes
    bot.http.clock.observe(format_datetime(datetime.now(UTC), usegmt=True))
    bot.cycle()
    assert bot.store.open_positions("paper")
    assert "clock" not in bot.notes


def test_live_mode_refuses_without_confirmation(tmp_path):
    cfg = Config()
    cfg.bot.db_path = str(tmp_path / "x.db")
    cfg.bot.mode = "live"
    with pytest.raises(SystemExit, match="confirm"):
        Bot(cfg)


class FakeLiveBroker:
    """Simulates the wallet: USDC cash and conditional-token balances."""

    mode = "live"

    def __init__(self, cash):
        from wxbot.broker import PaperBroker
        self._paper = PaperBroker()
        self.usdc = cash
        self.tokens: dict[str, float] = {}
        self.redeemed: list[str] = []

    def cash(self):
        return self.usdc

    def token_balance(self, token_id):
        return self.tokens.get(token_id, 0.0)

    def buy(self, opp, budget_usd):
        fill = self._paper.buy(opp, budget_usd)
        if fill:
            self.usdc -= fill.shares * fill.avg_price + fill.fee
            self.tokens[opp.token_id] = self.tokens.get(opp.token_id, 0.0) + fill.shares
        return fill

    def sell(self, token_id, shares, min_price, book, fee_rate, fee_exp):
        fill = self._paper.sell(token_id, shares, min_price, book, fee_rate, fee_exp)
        if fill:
            self.usdc += fill.shares * fill.avg_price - fill.fee
            self.tokens[token_id] -= fill.shares
        return fill

    def redeem(self, condition_id):
        self.redeemed.append(condition_id)
        return False  # simulate a failed redemption: winnings stay as tokens


def test_live_unredeemed_winnings_stay_in_equity(bot):
    bot.mode = "live"
    bot.broker = FakeLiveBroker(1000.0)
    bot.cycle()
    pos = bot.store.open_positions("live")
    assert pos, "expected live positions"
    for p in pos:
        assert p["cost"] <= bot.cfg.live.max_live_trade_usd + 1e-6
        assert bot.broker.tokens[p["token_id"]] == pytest.approx(p["shares"])
    assert bot.store.open_positions("paper") == []

    ev = bot.pm.ev
    resolved = copy.deepcopy(ev)
    resolved.closed = True
    for i, m in enumerate(resolved.markets):
        m.closed = True
        m.accepting_orders = False
        m.yes_price_final = 1.0 if i == 5 else 0.0
    bot.pm.resolved = resolved
    _, end = local_day_bounds(ev.day, TZ)
    bot.unredeemed_usd = 0.0
    bot.settle(end + timedelta(hours=2), {})
    assert bot.store.open_positions("live") == []
    rows = bot.store.con.execute("SELECT * FROM positions WHERE mode='live'").fetchall()
    realized = sum(r["realized"] for r in rows)
    winners = {r["token_id"]: r for r in rows if r["status"] == "won"}
    assert winners and set(bot.store.get("unredeemed")) == set(winners)
    # winnings not yet redeemed still count: equity = 1000 + realized P&L, not 1000 - cost
    bot.mark_and_snapshot({}, {})
    last = bot.store.con.execute("SELECT * FROM equity ORDER BY ts DESC LIMIT 1").fetchone()
    assert last["equity"] == pytest.approx(1000.0 + realized)
    # once redeemed on polymarket.com the tokens become USDC and the entry is dropped
    for t, r in winners.items():
        bot.broker.usdc += bot.broker.tokens.pop(t)
    assert bot._unredeemed_value() == 0.0
    assert bot.store.get("unredeemed") == {}
    assert bot.broker.cash() == pytest.approx(1000.0 + realized)


def _report(t, tenths, kind="METAR"):
    whole = (tenths + 5) // 10
    return f"{kind} KLGA {t:%d%H%M}Z 17005KT 10SM {whole:02d}/M05 A2953 RMK AO2 T0{tenths:03d}1050"


def test_fast_step_acts_on_a_new_report_within_the_cycle(tmp_path):
    cfg = Config()
    cfg.bot.db_path = str(tmp_path / "fast.db")
    b = Bot(cfg)
    now = datetime.now(UTC)
    today = now.astimezone(TZ).date()
    ev = make_event(today)
    b.pm = FakePM(ev)
    b.metar = FakeMetar(now)
    b.om = FakeOM(now)
    # today so far: a steady warm-up, 10.0C rising 0.1C per report, so the latest report is the day's high
    start, _ = local_day_bounds(today, TZ)
    keep = [o for o in b.metar.obs if o.time < start]
    t = start.replace(minute=51) if start.minute <= 51 else start
    lines, k = [], 0
    while t <= now - timedelta(minutes=2):
        lines.append(_report(t, 100 + k))
        t += timedelta(hours=1)
        k += 1
    b.metar.obs = keep + parse_metar_text("\n".join(lines), now)
    b.cycle()
    assert b.fast_step() == []  # nothing new yet
    before = {(p["label"], p["outcome"]) for p in b.store.open_positions("paper")}
    high = 100 + k - 1 if k else None

    # a new routine report 2.5C above the day's high so far (14.5C+ -> 58F+): buckets below it die
    t_new = now.replace(second=0, microsecond=0)
    if t_new.minute == 51:
        t_new -= timedelta(minutes=1)
    new_tenths = (high if high is not None else 100) + 25
    new_f = (9 * new_tenths + 1625) // 50
    b.metar.obs += parse_metar_text(_report(t_new, new_tenths), now + timedelta(minutes=1))
    assert b.fast_step() == ["KLGA"]
    pos = {(p["label"], p["outcome"]): p for p in b.store.open_positions("paper")}
    new = set(pos) - before
    assert new, "expected trades on the buckets the new report ruled out"
    for label, outcome in new:
        m = next(m for m in ev.markets if m.bucket.label == label)
        dead = m.bucket.hi is not None and m.bucket.hi < new_f
        reason = b.store.con.execute("SELECT reason FROM trades WHERE position_id=?", (pos[(label, outcome)]["id"],)).fetchone()["reason"]
        if dead:
            assert outcome == "NO" and reason.startswith("LOCKED")
    old_f = (9 * high + 1625) // 50 if high is not None else -999
    newly_dead = {m.bucket.label for m in ev.markets if m.bucket.hi is not None and old_f <= m.bucket.hi < new_f}
    assert newly_dead
    # no YES left open on any bucket the report killed (sold as locked losers in the same step) ...
    assert not any(o == "YES" and lab in newly_dead for lab, o in pos)
    # ... and the near-certain NO side was bought on at least one of them
    assert any(o == "NO" and lab in newly_dead for lab, o in new)
    # SPECI reports never trigger anything (they don't count for resolution)
    b.metar.obs += parse_metar_text(_report(t_new, new_tenths + 10, "SPECI"), now + timedelta(minutes=1))
    assert b.fast_step() == []


def test_sole_surviving_bucket_is_locked():
    from wxbot.model import Prediction

    p = Prediction(np.array([0.0, 0.0, 1.0]), 70.0, 0.0, 70, [True, True, False], None, False, True, 7, 1.0, 1.0, "det")
    assert p.locked_index == 2
    p2 = Prediction(np.array([0.0, 0.5, 0.5]), 70.0, 0.0, 70, [True, False, False], None, False, True, 7, 1.0, 1.0, "det")
    assert p2.locked_index is None
    p3 = Prediction(np.array([1.0, 0.0, 0.0]), 70.0, 0.0, 70, [False, False, False], 0, True, True, 0, 0.0, 0.0, "observed")
    assert p3.locked_index == 0


def test_daily_halt_uses_realized_losses_not_entry_spread(bot):
    import time as _t

    bot.cycle()
    assert bot.store.open_positions("paper")
    # mark-to-mid shows the entry spread as a loss, but nothing is realized: no halt
    equity, _ = bot._equity_cash({})
    assert bot.halted(equity * 0.5) == (False, "")
    # a settled loss today above 8% of equity halts new trades for the day
    pos = bot.store.open_positions("paper")[0]
    bot.store.con.execute("UPDATE positions SET status='lost', realized=-100.0, closed_ts=? WHERE id=?", (_t.time(), pos["id"]))
    bot.store.con.commit()
    stop, why = bot.halted(equity)
    assert stop and "daily loss" in why
    assert bot.store.get("halt_day")
