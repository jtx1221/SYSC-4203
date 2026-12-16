"""SQLite storage. The bot is the only writer; the dashboard opens read-only connections."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY, slug TEXT, title TEXT, city TEXT, kind TEXT, unit TEXT,
    station TEXT, day TEXT, status TEXT, winner_index INTEGER, winner_label TEXT,
    our_value INTEGER, our_index INTEGER, labels TEXT, updated REAL
);
CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, event_id TEXT, lead_h REAL, mean REAL, sd REAL,
    probs TEXT, market TEXT, obs_value INTEGER, source TEXT, n_series INTEGER, sigma REAL, reliable INTEGER
);
CREATE INDEX IF NOT EXISTS ix_pred_event ON predictions(event_id, ts);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, mode TEXT, event_id TEXT, market_id TEXT,
    token_id TEXT, outcome TEXT, side TEXT, shares REAL, price REAL, fee REAL, cash_delta REAL,
    p_model REAL, p_fair REAL, edge REAL, reason TEXT, order_id TEXT, status TEXT, position_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_trades_mode ON trades(mode, ts);
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT, event_id TEXT, market_id TEXT, token_id TEXT,
    condition_id TEXT, outcome TEXT, label TEXT, city TEXT, kind TEXT, day TEXT, unit TEXT,
    shares REAL, cost REAL, realized REAL, status TEXT, opened_ts REAL, closed_ts REAL,
    payout REAL, last_mark REAL, last_fair REAL, provisional TEXT, last_buy_ts REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_open_pos ON positions(mode, token_id) WHERE status = 'open';
CREATE TABLE IF NOT EXISTS equity (ts REAL, mode TEXT, cash REAL, positions_value REAL, equity REAL, exposure REAL);
CREATE INDEX IF NOT EXISTS ix_equity ON equity(mode, ts);
CREATE TABLE IF NOT EXISTS signals (
    ts REAL, event_id TEXT, market_id TEXT, city TEXT, kind TEXT, day TEXT, label TEXT, outcome TEXT,
    p_model REAL, p_fair REAL, price REAL, edge REAL, action TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS errors (ts REAL, source TEXT, message TEXT);
"""

EPS = 1e-9


def connect(path: str, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        uri = f"file:{Path(path).resolve()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=10, check_same_thread=False)
    else:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path, timeout=30)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.executescript(SCHEMA)
    con.row_factory = sqlite3.Row
    return con


class Store:
    def __init__(self, path: str):
        self.path = path
        self.con = connect(path)

    # ---------------- kv / errors ----------------
    def set(self, k: str, v: Any) -> None:
        self.con.execute(
            "INSERT INTO kv(k, v, updated) VALUES(?,?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated=excluded.updated",
            (k, json.dumps(v), time.time()),
        )
        self.con.commit()

    def get(self, k: str, default: Any = None) -> Any:
        row = self.con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(row["v"]) if row else default

    def error(self, source: str, message: str) -> None:
        self.con.execute("INSERT INTO errors VALUES(?,?,?)", (time.time(), source, message[:2000]))
        self.con.execute("DELETE FROM errors WHERE ts < ?", (time.time() - 7 * 86400,))
        self.con.commit()

    # ---------------- events / predictions ----------------
    def upsert_event(self, ev, status: str = "open") -> None:
        labels = json.dumps([m.bucket.label for m in ev.markets])
        self.con.execute(
            """INSERT INTO events(event_id, slug, title, city, kind, unit, station, day, status, labels, updated)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(event_id) DO UPDATE SET title=excluded.title, labels=excluded.labels,
                 updated=excluded.updated,
                 status=CASE WHEN events.status='resolved' THEN events.status ELSE excluded.status END""",
            (ev.event_id, ev.slug, ev.title, ev.city, ev.kind, ev.unit, ev.station, ev.day.isoformat(), status, labels, time.time()),
        )
        self.con.commit()

    def set_event_result(self, event_id: str, winner_index: int | None, winner_label: str | None) -> None:
        self.con.execute(
            "UPDATE events SET status='resolved', winner_index=?, winner_label=?, updated=? WHERE event_id=?",
            (winner_index, winner_label, time.time(), event_id),
        )
        self.con.commit()

    def set_event_observed(self, event_id: str, value: int, index: int) -> None:
        self.con.execute("UPDATE events SET our_value=?, our_index=? WHERE event_id=?", (value, index, event_id))
        self.con.commit()

    def last_prediction_ts(self, event_id: str) -> float:
        row = self.con.execute("SELECT MAX(ts) AS t FROM predictions WHERE event_id=?", (event_id,)).fetchone()
        return float(row["t"] or 0.0)

    def add_prediction(self, event_id: str, pred, market_mids: list[float | None]) -> int:
        cur = self.con.execute(
            """INSERT INTO predictions(ts, event_id, lead_h, mean, sd, probs, market, obs_value, source, n_series, sigma, reliable)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                time.time(), event_id, pred.lead_hours, pred.mean, pred.sd,
                json.dumps([round(float(p), 5) for p in pred.probs]), json.dumps(market_mids),
                pred.obs_value, pred.source, pred.n_series, pred.sigma, int(pred.reliable),
            ),
        )
        self.con.commit()
        return int(cur.lastrowid)

    def set_prediction_market(self, row_id: int, mids: list[float | None]) -> None:
        self.con.execute("UPDATE predictions SET market=? WHERE id=?", (json.dumps(mids), row_id))
        self.con.commit()

    def calibration_samples(self, min_lead: float, max_lead: float, limit: int = 400) -> list[tuple[float, float, int]]:
        """(mean, sd, observed official value) for resolved events, latest prediction per event in the lead window."""
        rows = self.con.execute(
            """SELECT p.mean, p.sd, e.our_value FROM predictions p JOIN events e ON e.event_id = p.event_id
               WHERE e.our_value IS NOT NULL AND p.reliable = 1 AND p.sd > 0 AND p.lead_h >= ? AND p.lead_h < ?
                 AND p.id = (SELECT MAX(p2.id) FROM predictions p2 WHERE p2.event_id = p.event_id
                             AND p2.lead_h >= ? AND p2.lead_h < ? AND p2.reliable = 1)
               ORDER BY p.ts DESC LIMIT ?""",
            (min_lead, max_lead, min_lead, max_lead, limit),
        ).fetchall()
        return [(r["mean"], r["sd"], r["our_value"]) for r in rows]

    def blend_samples(self, since_ts: float, keep=None) -> list[tuple[str, list[float], list[float], int]]:
        """(event_id, model probs, normalised market mids, winner) for resolved events, every reliable
        prediction that had a two-sided market reference on every bucket. ``keep(ts, day, station)``
        can narrow it, e.g. to predictions made on the market's own local day."""
        rows = self.con.execute(
            """SELECT p.event_id, p.ts, p.probs, p.market, e.winner_index, e.day, e.station
               FROM predictions p JOIN events e ON e.event_id=p.event_id
               WHERE e.status='resolved' AND e.winner_index IS NOT NULL AND p.reliable=1 AND p.market IS NOT NULL
                 AND p.ts >= ?""",
            (since_ts,),
        ).fetchall()
        out = []
        for r in rows:
            if keep is not None and not keep(float(r["ts"]), r["day"], r["station"]):
                continue
            probs = json.loads(r["probs"])
            mk = json.loads(r["market"] or "null")
            w = int(r["winner_index"])
            if not mk or len(mk) != len(probs) or any(x is None for x in mk) or sum(mk) <= 0 or w >= len(probs):
                continue
            s = sum(mk)
            out.append((r["event_id"], probs, [x / s for x in mk], w))
        return out

    # ---------------- signals ----------------
    def replace_signals_for(self, event_ids: list[str], rows: list[dict]) -> None:
        with self.con:
            self.con.executemany("DELETE FROM signals WHERE event_id=?", [(e,) for e in event_ids])
            self.con.executemany(
                """INSERT INTO signals VALUES(:ts,:event_id,:market_id,:city,:kind,:day,:label,:outcome,
                   :p_model,:p_fair,:price,:edge,:action,:note)""",
                rows,
            )

    def replace_signals(self, rows: list[dict]) -> None:
        with self.con:
            self.con.execute("DELETE FROM signals")
            self.con.executemany(
                """INSERT INTO signals VALUES(:ts,:event_id,:market_id,:city,:kind,:day,:label,:outcome,
                   :p_model,:p_fair,:price,:edge,:action,:note)""",
                rows,
            )

    # ---------------- positions / trades ----------------
    def open_positions(self, mode: str) -> list[sqlite3.Row]:
        return self.con.execute("SELECT * FROM positions WHERE mode=? AND status='open' ORDER BY opened_ts", (mode,)).fetchall()

    def open_position(self, mode: str, token_id: str) -> sqlite3.Row | None:
        return self.con.execute("SELECT * FROM positions WHERE mode=? AND token_id=? AND status='open'", (mode, token_id)).fetchone()

    def record_buy(self, *, mode: str, ev, mkt, outcome: str, token_id: str, shares: float, price: float, fee: float,
                   p_model: float, p_fair: float, edge: float, reason: str, order_id: str = "", status: str = "filled") -> int:
        if shares <= 0:
            raise ValueError("shares must be positive")
        cost = shares * price + fee
        now = time.time()
        with self.con:
            pos = self.open_position(mode, token_id)
            if pos is None:
                cur = self.con.execute(
                    """INSERT INTO positions(mode, event_id, market_id, token_id, condition_id, outcome, label, city, kind, day,
                         unit, shares, cost, realized, status, opened_ts, last_buy_ts)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0,'open',?,?)""",
                    (mode, ev.event_id, mkt.market_id, token_id, mkt.condition_id, outcome, mkt.bucket.label, ev.city,
                     ev.kind, ev.day.isoformat(), ev.unit, shares, cost, now, now),
                )
                pid = int(cur.lastrowid)
            else:
                pid = int(pos["id"])
                self.con.execute(
                    "UPDATE positions SET shares=shares+?, cost=cost+?, last_buy_ts=? WHERE id=?",
                    (shares, cost, now, pid),
                )
            self.con.execute(
                """INSERT INTO trades(ts, mode, event_id, market_id, token_id, outcome, side, shares, price, fee, cash_delta,
                     p_model, p_fair, edge, reason, order_id, status, position_id)
                   VALUES(?,?,?,?,?,?,'BUY',?,?,?,?,?,?,?,?,?,?,?)""",
                (now, mode, ev.event_id, mkt.market_id, token_id, outcome, shares, price, fee, -cost,
                 p_model, p_fair, edge, reason, order_id, status, pid),
            )
        return pid

    def record_sell(self, *, mode: str, position_id: int, shares: float, price: float, fee: float, reason: str,
                    p_model: float | None = None, p_fair: float | None = None, order_id: str = "") -> float:
        now = time.time()
        with self.con:
            pos = self.con.execute("SELECT * FROM positions WHERE id=?", (position_id,)).fetchone()
            if pos is None or pos["status"] != "open":
                raise ValueError("position not open")
            held = float(pos["shares"])
            if shares > held + EPS:
                raise ValueError(f"selling {shares} > held {held}")
            shares = min(shares, held)
            proceeds = shares * price - fee
            left = held - shares
            if left <= 0.005:
                # Full close (any dust remainder is written off): P&L against the whole basis.
                pnl = proceeds - float(pos["cost"])
                self.con.execute(
                    "UPDATE positions SET shares=0, cost=0, realized=realized+?, status='sold', closed_ts=?, payout=? WHERE id=?",
                    (pnl, now, proceeds, position_id),
                )
            else:
                basis = float(pos["cost"]) * (shares / held)
                pnl = proceeds - basis
                self.con.execute(
                    "UPDATE positions SET shares=?, cost=cost-?, realized=realized+? WHERE id=?",
                    (left, basis, pnl, position_id),
                )
            self.con.execute(
                """INSERT INTO trades(ts, mode, event_id, market_id, token_id, outcome, side, shares, price, fee, cash_delta,
                     p_model, p_fair, edge, reason, order_id, status, position_id)
                   VALUES(?,?,?,?,?,?,'SELL',?,?,?,?,?,?,NULL,?,?,'filled',?)""",
                (now, mode, pos["event_id"], pos["market_id"], pos["token_id"], pos["outcome"], shares, price, fee,
                 proceeds, p_model, p_fair, reason, order_id, position_id),
            )
        return pnl

    def record_settlement(self, *, mode: str, position_id: int, payout_per_share: float) -> float:
        now = time.time()
        with self.con:
            pos = self.con.execute("SELECT * FROM positions WHERE id=?", (position_id,)).fetchone()
            if pos is None or pos["status"] != "open":
                raise ValueError("position not open")
            shares = float(pos["shares"])
            payout = shares * payout_per_share
            pnl = payout - float(pos["cost"])
            realized = float(pos["realized"]) + pnl
            status = "won" if realized > EPS else "lost"
            self.con.execute(
                "UPDATE positions SET shares=0, cost=0, realized=?, status=?, closed_ts=?, payout=? WHERE id=?",
                (realized, status, now, payout, position_id),
            )
            self.con.execute(
                """INSERT INTO trades(ts, mode, event_id, market_id, token_id, outcome, side, shares, price, fee, cash_delta,
                     reason, status, position_id)
                   VALUES(?,?,?,?,?,?,'SETTLE',?,?,0,?,?,'settled',?)""",
                (now, mode, pos["event_id"], pos["market_id"], pos["token_id"], pos["outcome"], shares,
                 payout_per_share, payout, "market resolved", position_id),
            )
        return pnl

    def update_marks(self, marks: dict[int, tuple[float | None, float | None, str | None]]) -> None:
        with self.con:
            for pid, (mark, fair, prov) in marks.items():
                self.con.execute(
                    "UPDATE positions SET last_mark=?, last_fair=?, provisional=? WHERE id=?",
                    (mark, fair, prov, pid),
                )

    def paper_cash(self, starting_cash: float) -> float:
        row = self.con.execute("SELECT COALESCE(SUM(cash_delta), 0) AS s FROM trades WHERE mode='paper'").fetchone()
        return starting_cash + float(row["s"])

    def exposure(self, mode: str) -> tuple[float, dict[str, float], dict[str, float], int]:
        """Total cost basis at risk, per event, per market, and number of open positions."""
        total, per_event, per_market, n = 0.0, {}, {}, 0
        for p in self.open_positions(mode):
            c = float(p["cost"])
            total += c
            per_event[p["event_id"]] = per_event.get(p["event_id"], 0.0) + c
            per_market[p["market_id"]] = per_market.get(p["market_id"], 0.0) + c
            n += 1
        return total, per_event, per_market, n

    def snapshot_equity(self, mode: str, cash: float, positions_value: float, exposure: float) -> None:
        self.con.execute(
            "INSERT INTO equity VALUES(?,?,?,?,?,?)",
            (time.time(), mode, cash, positions_value, cash + positions_value, exposure),
        )
        self.con.commit()

    def equity_baseline(self, mode: str, ts: float) -> float | None:
        """Equity at time ``ts``: the last snapshot before it, else the first one after it."""
        row = self.con.execute("SELECT equity FROM equity WHERE mode=? AND ts<? ORDER BY ts DESC LIMIT 1", (mode, ts)).fetchone()
        if row is None:
            row = self.con.execute("SELECT equity FROM equity WHERE mode=? AND ts>=? ORDER BY ts LIMIT 1", (mode, ts)).fetchone()
        return float(row["equity"]) if row else None

    def realized_since(self, mode: str, ts: float) -> float:
        row = self.con.execute(
            "SELECT COALESCE(SUM(realized), 0) AS s FROM positions WHERE mode=? AND status IN ('won','lost','sold') AND closed_ts>=?",
            (mode, ts),
        ).fetchone()
        return float(row["s"])

    def equity_at_or_after(self, mode: str, ts: float) -> float | None:
        row = self.con.execute(
            "SELECT equity FROM equity WHERE mode=? AND ts>=? ORDER BY ts LIMIT 1", (mode, ts)
        ).fetchone()
        return float(row["equity"]) if row else None
