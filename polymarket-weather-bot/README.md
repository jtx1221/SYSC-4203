# wxbot: Polymarket daily-temperature trading bot

wxbot trades Polymarket's daily **"Highest/Lowest temperature in <city> on <date>?"** markets: about 45 cities, 11 temperature buckets each, every day. It prices every bucket with an ensemble of weather models, compares that with the live order book, and buys only when the edge clears fees and a conservative margin. A local dashboard shows equity, wins and losses, positions, trades and live opportunities.

It starts in **paper mode**: it uses the real markets, prices and order books, but fills are simulated. Live trading is opt-in and guarded (see below).

> **No bot can guarantee profit.** This one is built to *measure* whether it has an edge before you risk money: the dashboard compares the model's Brier score with the market's own prices on every resolved market. Run paper mode for at least 1–2 weeks. Go live only if the model beats the market and paper P&L is positive, and then with small size.

## Why this niche

* **Settlement is mechanical.** Each market resolves from one airport's official METAR weather reports, and the rounding is spelled out to 0.1 °C. No dispute risk, no insider information.
* **There is a measurable information source.** Numerical weather models (ECMWF, GFS, ICON, GEM, JMA, Météo-France, UKMO, plus ensembles) give calibrated probability distributions that casual traders don't use.
* **Observations lock outcomes during the day.** Once a 17.2 °C reading is in, every bucket below 63 °F is impossible. Prices often lag the latest report.
* **High frequency, independent bets.** About 90 markets a day, resolving within roughly 1 hour of local midnight, so skill shows up statistically within days.
* **Low fees.** The taker fee is `0.01 × p × (1−p)` per share, at most about 1% of notional. The formula comes from Polymarket's own SDK source.

## How it decides

1. **Rules engine** (`wxbot/rules.py`) parses each event and **refuses any event whose rule text it does not recognise**. It reproduces the official rules: routine METARs only (no `SPECI`), the T-group in tenths of °C (body temperature otherwise), the station's local calendar day including DST, half-up rounding, and °F = °C × 9/5 + 32. All rounding uses exact integer arithmetic.
2. **Station climate** (`wxbot/model.py`) compares the last 10 days of the station's reports with the same models. It derives:
   * each model's bias at that airport;
   * the station's noise;
   * the hours the station actually reports;
   * its reporting precision.
3. **Probability engine.** Every forecast series is bias-corrected and nudged toward the latest observation for the next few hours. The bot then takes the extreme over the not-yet-observed hours. A 40,000-sample Monte Carlo adds lead-time-dependent error, merges it with the observed extreme so far, quantises like the station reports, applies the official rounding, and counts bucket hits. Buckets ruled out by observations get exactly 0. The forecast spread self-calibrates from the bot's own resolved forecasts.
4. **Strategy** (`wxbot/strategy.py`). The bot decides on a *blend* of 70% model and 30% market mid, so it never fully trusts itself. It buys YES or NO only when the edge after fees is at least 5¢ per share and at least 10% of the price. It also skips prices below 3¢ or above 95¢. Outcomes already decided by observations are the exception: there the bot accepts a 1¢ edge up to 99.5¢. Size is quarter-Kelly.
5. **Risk** (all configurable):
   * at most $20 or 2% of equity per order;
   * at most 5% of equity per city-day;
   * at most 50% of equity at risk in total;
   * an 8% daily loss limit, which stops new trades for the rest of the UTC day;
   * no trading on stale forecasts;
   * no trading on days with corrupted or conflicting reports.
6. **Execution.** Orders are fill-and-kill with a worst-price cap, so nothing rests on the book and nothing fills at a price the strategy didn't accept.

### Verified against real resolutions

`python -m wxbot verify` replays recently resolved markets through the rules engine using the real METAR data, and checks that it picks the same winning bucket Polymarket did.

The last run checked 795 events from Dec 5–14, 2026: **794 matched exactly**. The one difference was Chicago on Dec 6, caused by a corrupted report: the body said 10 °C, the remark said 20.0 °C, and the altimeter reading `A5959` is impossible. Polymarket ignored that report. wxbot flags such days and does not trade them.

## Quick start

Requires Python 3.11+.

```bash
cd polymarket-weather-bot
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python -m wxbot verify             # optional: re-check the rules engine (takes ~10 min)
python -m wxbot scan               # price everything once, print opportunities, no orders
python -m wxbot run --dashboard    # paper trading + dashboard at http://localhost:8050
```

Copy `config.example.toml` to `config.toml` to change anything. Unknown keys are rejected, so typos can't silently do nothing.

The first cycle loads 12 days of airport history for every station, so it takes a few minutes. Later cycles take seconds; each station's history is reloaded every 6 hours, a few stations at a time.

### Dashboard

Open `http://localhost:8050`. It shows:
* equity, total and today's P&L, wins/losses and win rate, realized and unrealized P&L, exposure and cash;
* model vs. market Brier scores;
* an equity curve and daily realized P&L, each with a table view;
* open positions, including provisional W/L once the day's result is known but not yet paid;
* live opportunities, closed positions, recent trades, errors, and markets the bot refused.

The **Pause trading** button stops new orders; settlement and tracking continue. The dashboard binds to localhost only, and its control action needs a per-session token.

## Live trading (real money)

Check that Polymarket is legal and available where you live. The bot asks Polymarket's geoblock endpoint before trading and **refuses if you are blocked or the check fails**. Do not try to get around it.

1. `pip install -r requirements-live.txt` (the official SDK, `polymarket-client`).
2. Fund a Polymarket account. Export your signer key: `export POLYMARKET_PRIVATE_KEY=0x...`. If you trade through a proxy or deposit wallet that isn't the default, also set `POLYMARKET_WALLET=0x...`. Keep the key out of files and git.
3. In `config.toml` set `[bot] mode = "live"` and `[live] confirm = "I UNDERSTAND THIS TRADES REAL MONEY"`.
4. Run `python -m wxbot live-check`. It shows the geoblock status, wallet and balance, and places no orders.
5. Run `python -m wxbot run --dashboard`. Live mode has an extra per-order cap (`max_live_trade_usd`, $10 by default). Each cycle, live positions are reconciled against on-chain balances.

Winning positions must be redeemed to turn back into cash. Set `[live] auto_redeem = true` to let the bot try it, or redeem on polymarket.com. Until a win is redeemed, the bot still counts it in equity (number of tokens held × payout). That way a win doesn't look like a loss or trigger the daily loss limit.

## Optional: Open-Meteo API key

Forecasts come from Open-Meteo's free API, which is limited to about 10,000 calls a day per IP. If the ensemble endpoint is rate-limited, the bot keeps going on the 7 deterministic models and shows a warning. A paid key (`export OPEN_METEO_API_KEY=...`) switches to the customer endpoints automatically.

## Tests

```bash
pip install pytest && python -m pytest -q
```

The suite has 76 tests. They cover:
* every worked rounding example in the market rules, plus an exhaustive check against exact fractions;
* METAR parsing edge cases: SPECI, unlabeled reports, DST days, corrections, the real corrupted Chicago report;
* model behaviour: bias, observed lock-in, end-of-day certainty;
* fee math against the SDK's formula;
* Kelly sizing and risk caps;
* paper and live broker behaviour;
* P&L accounting;
* the dashboard API and its control-token check;
* a full offline bot cycle: discover → price → trade → settle.

## Layout

```
wxbot/rules.py       official rules, bucket parsing, exact rounding, fee formula
wxbot/metar.py       aviationweather.gov reports (paged past the API's 400-line cap)
wxbot/forecast.py    Open-Meteo deterministic + ensemble models
wxbot/model.py       station bias/noise + Monte Carlo bucket probabilities
wxbot/strategy.py    edge, blending, Kelly, risk budget, exits
wxbot/broker.py      paper fills on live books; live FAK orders via the official SDK
wxbot/bot.py         main loop: discover, price, trade, settle, snapshot
wxbot/db.py          SQLite ledger (trades, positions, equity, predictions)
wxbot/verify.py      replay resolved markets vs. official results
wxbot/dashboard/     local web dashboard
```
