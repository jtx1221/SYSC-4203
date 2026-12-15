"""Local monitoring dashboard (stdlib HTTP server + read-only SQLite)."""
from __future__ import annotations

import json
import logging
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..config import Config
from ..db import connect

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}


def _rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


class Api:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.mode = cfg.bot.mode

    def con(self) -> sqlite3.Connection | None:
        if not Path(self.cfg.bot.db_path).exists():
            return None
        return connect(self.cfg.bot.db_path, readonly=True)

    def _kv(self, con, k, default=None):
        row = con.execute("SELECT v, updated FROM kv WHERE k=?", (k,)).fetchone()
        return (json.loads(row["v"]), row["updated"]) if row else (default, None)

    def summary(self) -> dict:
        con = self.con()
        base = {"mode": self.mode, "has_data": False, "now": time.time()}
        if con is None:
            return base
        with closing(con):
            hb, hb_ts = self._kv(con, "heartbeat", {})
            paused, _ = self._kv(con, "paused", False)
            halt_day, _ = self._kv(con, "halt_day")
            last = con.execute("SELECT * FROM equity WHERE mode=? ORDER BY ts DESC LIMIT 1", (self.mode,)).fetchone()
            first = con.execute("SELECT * FROM equity WHERE mode=? ORDER BY ts LIMIT 1", (self.mode,)).fetchone()
            day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            day_first = (con.execute("SELECT equity FROM equity WHERE mode=? AND ts<? ORDER BY ts DESC LIMIT 1", (self.mode, day_start)).fetchone()
                         or con.execute("SELECT equity FROM equity WHERE mode=? AND ts>=? ORDER BY ts LIMIT 1", (self.mode, day_start)).fetchone())
            closed = con.execute(
                "SELECT status, realized FROM positions WHERE mode=? AND status IN ('won','lost','sold')", (self.mode,)
            ).fetchall()
            open_pos = con.execute("SELECT * FROM positions WHERE mode=? AND status='open'", (self.mode,)).fetchall()
            n_trades = con.execute("SELECT COUNT(*) AS n FROM trades WHERE mode=? AND side IN ('BUY','SELL')", (self.mode,)).fetchone()["n"]
            brier = self._brier(con)
        wins = sum(1 for r in closed if float(r["realized"]) > 1e-9)
        losses = len(closed) - wins
        realized = sum(float(r["realized"]) for r in closed) + sum(float(p["realized"]) for p in open_pos)
        unrealized = sum(float(p["shares"]) * float(p["last_mark"]) - float(p["cost"]) for p in open_pos if p["last_mark"] is not None)
        start_equity = self.cfg.bot.paper_starting_cash if self.mode == "paper" else (float(first["equity"]) if first else None)
        equity = float(last["equity"]) if last else (start_equity or 0.0)
        out = {
            **base,
            "has_data": True,
            "heartbeat": hb,
            "heartbeat_ts": hb_ts,
            "paused": bool(paused),
            "halted_today": halt_day == datetime.now(UTC).date().isoformat(),
            "equity": equity,
            "cash": float(last["cash"]) if last else None,
            "positions_value": float(last["positions_value"]) if last else 0.0,
            "exposure": float(last["exposure"]) if last else 0.0,
            "start_equity": start_equity,
            "total_pnl": (equity - start_equity) if start_equity is not None else None,
            "today_pnl": (equity - float(day_first["equity"])) if day_first else 0.0,
            "realized": realized,
            "unrealized": unrealized,
            "wins": wins,
            "losses": losses,
            "win_rate": (wins / (wins + losses)) if (wins + losses) else None,
            "open_positions": len(open_pos),
            "trades": n_trades,
            "brier": brier,
        }
        return out

    def _brier(self, con) -> dict:
        rows = con.execute(
            """SELECT p.event_id, p.probs, p.market, e.winner_index FROM predictions p JOIN events e ON e.event_id=p.event_id
               WHERE e.status='resolved' AND e.winner_index IS NOT NULL AND p.reliable=1"""
        ).fetchall()
        per_event: dict[str, list[tuple[float, float | None]]] = {}
        for r in rows:
            probs = json.loads(r["probs"])
            w = int(r["winner_index"])
            if w >= len(probs):
                continue
            bm = sum((p - (1.0 if i == w else 0.0)) ** 2 for i, p in enumerate(probs))
            mk = json.loads(r["market"] or "null")
            bk = None
            if mk and len(mk) == len(probs) and all(x is not None for x in mk) and sum(mk) > 0:
                s = sum(mk)
                bk = sum((x / s - (1.0 if i == w else 0.0)) ** 2 for i, x in enumerate(mk))
            per_event.setdefault(r["event_id"], []).append((bm, bk))
        model = [sum(bm for bm, _ in v) / len(v) for v in per_event.values()]
        paired = []
        for v in per_event.values():
            both = [(bm, bk) for bm, bk in v if bk is not None]
            if both:
                paired.append((sum(a for a, _ in both) / len(both), sum(b for _, b in both) / len(both)))
        return {
            "events": len(model),
            "model": (sum(model) / len(model)) if model else None,
            "paired_events": len(paired),
            "model_paired": (sum(a for a, _ in paired) / len(paired)) if paired else None,
            "market_paired": (sum(b for _, b in paired) / len(paired)) if paired else None,
        }

    def equity(self, hours: float) -> list[list[float]]:
        con = self.con()
        if con is None:
            return []
        since = time.time() - hours * 3600 if hours > 0 else 0
        with closing(con):
            rows = con.execute("SELECT ts, equity FROM equity WHERE mode=? AND ts>=? ORDER BY ts", (self.mode, since)).fetchall()
        pts = [[r["ts"], r["equity"]] for r in rows]
        if len(pts) > 600:
            step = len(pts) / 600
            pts = [pts[int(i * step)] for i in range(600)] + [pts[-1]]
        return pts

    def daily(self) -> list[dict]:
        con = self.con()
        if con is None:
            return []
        with closing(con):
            rows = con.execute(
                """SELECT date(closed_ts, 'unixepoch') AS d, SUM(realized) AS pnl,
                          SUM(CASE WHEN realized > 0 THEN 1 ELSE 0 END) AS w, SUM(CASE WHEN realized <= 0 THEN 1 ELSE 0 END) AS l
                   FROM positions WHERE mode=? AND status IN ('won','lost','sold') GROUP BY d ORDER BY d DESC LIMIT 30""",
                (self.mode,),
            ).fetchall()
        return list(reversed(_rows_list(rows)))

    def positions(self, status: str) -> list[dict]:
        con = self.con()
        if con is None:
            return []
        with closing(con):
            if status == "open":
                cur = con.execute("SELECT * FROM positions WHERE mode=? AND status='open' ORDER BY day, city", (self.mode,))
            else:
                cur = con.execute(
                    "SELECT * FROM positions WHERE mode=? AND status IN ('won','lost','sold') ORDER BY closed_ts DESC LIMIT 200",
                    (self.mode,),
                )
            return _rows(cur)

    def trades(self) -> list[dict]:
        con = self.con()
        if con is None:
            return []
        with closing(con):
            return _rows(con.execute(
                """SELECT t.*, p.city, p.label, p.day, p.kind FROM trades t LEFT JOIN positions p ON p.id=t.position_id
                   WHERE t.mode=? ORDER BY t.ts DESC LIMIT 200""",
                (self.mode,),
            ))

    def signals(self) -> list[dict]:
        con = self.con()
        if con is None:
            return []
        with closing(con):
            return _rows(con.execute("SELECT * FROM signals ORDER BY (edge IS NULL), edge DESC LIMIT 60"))

    def errors(self) -> dict:
        con = self.con()
        if con is None:
            return {"errors": [], "rejected": []}
        with closing(con):
            errs = _rows(con.execute("SELECT * FROM errors ORDER BY ts DESC LIMIT 50"))
            rejected, _ = self._kv(con, "rejected_events", [])
        return {"errors": errs, "rejected": rejected}

    def control(self, action: str) -> dict:
        con = connect(self.cfg.bot.db_path)
        try:
            if action == "pause":
                con.execute("INSERT INTO kv(k,v,updated) VALUES('paused','true',?) ON CONFLICT(k) DO UPDATE SET v='true', updated=excluded.updated", (time.time(),))
            elif action == "resume":
                con.execute("INSERT INTO kv(k,v,updated) VALUES('paused','false',?) ON CONFLICT(k) DO UPDATE SET v='false', updated=excluded.updated", (time.time(),))
            else:
                raise ValueError("unknown action")
            con.commit()
        finally:
            con.close()
        return {"ok": True, "paused": action == "pause"}


def _rows_list(rows) -> list[dict]:
    return [dict(r) for r in rows]


def make_handler(api: Api, token: str, allowed_hosts: set[str]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "wxbot"

        def log_message(self, fmt, *args):  # keep the console quiet
            log.debug("dashboard: " + fmt, *args)

        def _host_ok(self) -> bool:
            return not allowed_hosts or (self.headers.get("Host") or "") in allowed_hosts

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj, default=str).encode(), "application/json")

        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            url = urlparse(self.path)
            q = parse_qs(url.query)
            try:
                if url.path in ("/", "/index.html"):
                    html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__CONTROL_TOKEN__", token)
                    return self._send(200, html.encode(), CONTENT_TYPES[".html"])
                if url.path.startswith("/static/"):
                    name = url.path[len("/static/"):]
                    f = (STATIC / name).resolve()
                    if f.parent != STATIC.resolve() or not f.is_file() or f.suffix not in CONTENT_TYPES:
                        return self._send(404, b"not found", "text/plain")
                    return self._send(200, f.read_bytes(), CONTENT_TYPES[f.suffix])
                if url.path == "/api/summary":
                    return self._json(api.summary())
                if url.path == "/api/equity":
                    return self._json(api.equity(float(q.get("hours", ["0"])[0])))
                if url.path == "/api/daily":
                    return self._json(api.daily())
                if url.path == "/api/positions":
                    return self._json(api.positions(q.get("status", ["open"])[0]))
                if url.path == "/api/trades":
                    return self._json(api.trades())
                if url.path == "/api/signals":
                    return self._json(api.signals())
                if url.path == "/api/errors":
                    return self._json(api.errors())
            except sqlite3.Error as exc:
                return self._json({"error": f"database: {exc}"}, 503)
            return self._send(404, b"not found", "text/plain")

        def do_POST(self):  # noqa: N802
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            if urlparse(self.path).path != "/api/control":
                return self._send(404, b"not found", "text/plain")
            if not secrets.compare_digest(self.headers.get("X-Control-Token") or "", token):
                return self._json({"error": "bad token"}, 403)
            length = min(int(self.headers.get("Content-Length") or 0), 10_000)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                return self._json(api.control(str(body.get("action"))))
            except (ValueError, sqlite3.Error) as exc:
                return self._json({"error": str(exc)}, 400)

    return Handler


def serve(cfg: Config) -> None:
    api = Api(cfg)
    token = secrets.token_urlsafe(24)
    host, port = cfg.dashboard.host, cfg.dashboard.port
    allowed = set()
    if host in ("127.0.0.1", "localhost"):
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
    httpd = ThreadingHTTPServer((host, port), make_handler(api, token, allowed))
    print(f"Dashboard: http://{'localhost' if host == '127.0.0.1' else host}:{port}  (mode: {cfg.bot.mode})")
    httpd.serve_forever()
