import json
import threading
import urllib.request
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from wxbot.config import Config, load_config
from wxbot.dashboard.server import Api, make_handler
from wxbot.db import Store
from wxbot.rules import Bucket, EventSpec, MarketSpec

ROOT = Path(__file__).parent.parent


def test_example_config_loads():
    cfg = load_config(ROOT / "config.example.toml")
    assert cfg.bot.mode == "paper" and cfg.strategy.min_edge == 0.05


def test_unknown_config_key_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text("[risk]\nmax_trade_usdd = 5\n")
    with pytest.raises(ValueError, match="Unknown config key"):
        load_config(p)


def _seed(tmp_path):
    cfg = Config()
    cfg.bot.db_path = str(tmp_path / "d.db")
    store = Store(cfg.bot.db_path)
    m0 = MarketSpec("m0", "c0", Bucket(None, 9, "9°C or below"), "y0", "n0", 0.001, 5, 0.01, 1, True, False, None)
    m1 = MarketSpec("m1", "c1", Bucket(10, None, "10°C or higher"), "y1", "n1", 0.001, 5, 0.01, 1, True, False, None)
    ev = EventSpec("e1", "s", "Highest temperature in Paris on January 1?", "Paris", "high", "C", "LFPB", date(2026, 1, 1), [m0, m1])
    store.upsert_event(ev)
    a = store.record_buy(mode="paper", ev=ev, mkt=m0, outcome="YES", token_id="y0", shares=10, price=0.4, fee=0.0,
                         p_model=0.6, p_fair=0.55, edge=0.1, reason="t")
    b = store.record_buy(mode="paper", ev=ev, mkt=m1, outcome="YES", token_id="y1", shares=10, price=0.3, fee=0.0,
                         p_model=0.4, p_fair=0.35, edge=0.05, reason="t")
    store.record_settlement(mode="paper", position_id=a, payout_per_share=1.0)  # +6
    store.record_settlement(mode="paper", position_id=b, payout_per_share=0.0)  # -3
    store.set_event_result("e1", 0, "9°C or below")
    store.snapshot_equity("paper", store.paper_cash(1000), 0.0, 0.0)
    return cfg, store


def test_summary_win_loss_and_pnl(tmp_path):
    cfg, _ = _seed(tmp_path)
    s = Api(cfg).summary()
    assert s["wins"] == 1 and s["losses"] == 1 and s["win_rate"] == 0.5
    assert s["realized"] == pytest.approx(3.0)
    assert s["equity"] == pytest.approx(1003.0) and s["total_pnl"] == pytest.approx(3.0)
    closed = Api(cfg).positions("closed")
    assert {r["status"] for r in closed} == {"won", "lost"}
    assert Api(cfg).daily()[0]["pnl"] == pytest.approx(3.0)


def test_http_server_and_control_token(tmp_path):
    cfg, store = _seed(tmp_path)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(cfg), "secret-token", set()))
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{port}"
        html = urllib.request.urlopen(base + "/").read().decode()
        assert "secret-token" in html and "__CONTROL_TOKEN__" not in html
        s = json.loads(urllib.request.urlopen(base + "/api/summary").read())
        assert s["wins"] == 1
        assert urllib.request.urlopen(base + "/static/app.js").status == 200
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(base + "/static/../../db.py")
        bad = urllib.request.Request(base + "/api/control", data=b'{"action":"pause"}', method="POST",
                                     headers={"X-Control-Token": "wrong"})
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(bad)
        good = urllib.request.Request(base + "/api/control", data=b'{"action":"pause"}', method="POST",
                                      headers={"X-Control-Token": "secret-token"})
        assert json.loads(urllib.request.urlopen(good).read())["paused"] is True
        assert store.get("paused") is True
    finally:
        httpd.shutdown()
