"""Command line: python -m wxbot <command>"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
import threading
from pathlib import Path

from .config import load_config


def _logging(path: str | None, verbose: bool) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        # Rotated so a months-long run (e.g. on a Raspberry Pi SD card) cannot fill the disk.
        handlers.append(logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def cmd_run(args, cfg) -> None:
    from .bot import Bot

    if args.lan:
        cfg.dashboard.host = "0.0.0.0"
        args.dashboard = True
    if args.dashboard:
        from .dashboard.server import serve

        t = threading.Thread(target=serve, args=(cfg,), daemon=True)
        t.start()
    bot = Bot(cfg)
    if args.once:
        print(bot.cycle())
        return
    bot.run_forever()


def cmd_scan(args, cfg) -> None:
    from .bot import Bot

    bot = Bot(cfg, dry_run=True)
    stats = bot.cycle()
    rows = bot.store.con.execute(
        "SELECT * FROM signals WHERE action='candidate' ORDER BY edge DESC LIMIT ?", (args.top,)
    ).fetchall()
    print(f"\n{stats['events_predicted']} events priced, {stats['events_rejected']} refused. Top opportunities (no orders sent):\n")
    print(f"{'city':16} {'kind':4} {'day':10} {'bucket':16} {'side':4} {'model':>6} {'fair':>6} {'ask':>6} {'edge':>6}  note")
    for r in rows:
        print(f"{r['city'][:16]:16} {r['kind']:4} {r['day']:10} {r['label'][:16]:16} {r['outcome']:4} "
              f"{r['p_model']:6.3f} {r['p_fair'] or 0:6.3f} {r['price'] or 0:6.3f} {r['edge'] or 0:6.3f}  {r['note']}")
    if not rows:
        print("  (none right now - that is normal; the bot only trades clear edges)")


def cmd_dashboard(args, cfg) -> None:
    from .dashboard.server import serve

    if args.lan:
        cfg.dashboard.host = "0.0.0.0"
    serve(cfg)


def cmd_verify(args, cfg) -> None:
    from .verify import verify

    print(f"Replaying resolved markets from the last {args.days} days against METAR data...")
    res = verify(days=args.days)
    print(f"\nChecked {res.checked} resolved events: {res.matched} match Polymarket's official result, "
          f"{len(res.mismatches)} do not.")
    for k, v in res.skipped.items():
        print(f"  skipped {v}: {k}")
    print(f"  {len(res.flagged)} more had suspect reports (the bot refuses to trade those):")
    for f in res.flagged:
        print("    FLAGGED:", f)
    for m in res.mismatches:
        print("  MISMATCH:", m)
    sys.exit(0 if not res.mismatches and res.checked > 0 else 1)


def cmd_backtest(args, cfg) -> None:
    from .backtest import report, run_backtest

    try:
        res = run_backtest(days=args.days, half_spread=args.half_spread, cfg=cfg, max_events=args.max_events,
                           cache_dir=str(Path(cfg.bot.db_path).parent / "backtest_cache"))
    except RuntimeError as exc:
        print(f"\nBacktest stopped: {exc}")
        sys.exit(2)
    print()
    print(report(res, cfg, args.half_spread))


def cmd_live_check(args, cfg) -> None:
    from .broker import LiveBroker, check_geoblock
    from .config import LIVE_CONFIRM_PHRASE
    from .http import Http

    ok, detail = check_geoblock(Http())
    print("Geoblock:", detail)
    print("Private key set:", bool(cfg.private_key))
    print("Live confirm phrase set:", cfg.live.confirm == LIVE_CONFIRM_PHRASE)
    if not ok or not cfg.private_key:
        sys.exit(1)
    broker = LiveBroker(cfg.private_key, cfg.wallet)
    print("Wallet:", broker.wallet)
    print(f"Collateral balance: ${broker.cash():,.2f}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="wxbot", description="Polymarket daily-temperature trading bot")
    ap.add_argument("--config", default=None, help="path to config.toml (default: ./config.toml if present)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="run the trading loop")
    p.add_argument("--dashboard", action="store_true", help="also serve the dashboard")
    p.add_argument("--once", action="store_true", help="run a single cycle and exit")
    p.add_argument("--lan", action="store_true", help="serve the dashboard to your phone on the same Wi-Fi (key-protected)")
    p = sub.add_parser("scan", help="price all markets once and print opportunities (no trading)")
    p.add_argument("--top", type=int, default=25)
    p = sub.add_parser("dashboard", help="serve the dashboard only")
    p.add_argument("--lan", action="store_true", help="serve to your phone on the same Wi-Fi (key-protected)")
    p = sub.add_parser("verify", help="check the rule engine against recently resolved markets")
    p.add_argument("--days", type=int, default=10)
    sub.add_parser("live-check", help="check live-trading prerequisites (no orders)")
    p = sub.add_parser("backtest", help="replay recently resolved markets without hindsight: model vs market, simulated P&L")
    p.add_argument("--days", type=int, default=5, help="resolved days to replay (airport archive allows ~5 with full bias history)")
    p.add_argument("--half-spread", type=float, default=0.025, help="assumed cost above the market price per share (median spread is ~5c)")
    p.add_argument("--max-events", type=int, default=0, help="sample at most this many events (0 = all)")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    _logging(cfg.bot.log_path if args.cmd == "run" else None, args.verbose)
    {"run": cmd_run, "scan": cmd_scan, "dashboard": cmd_dashboard, "verify": cmd_verify, "live-check": cmd_live_check,
     "backtest": cmd_backtest}[args.cmd](args, cfg)


if __name__ == "__main__":
    main()
