# wxbot: Polymarket daily-temperature trading bot

wxbot trades Polymarket's daily **"Highest/Lowest temperature in <city> on <date>?"** markets: about 45 cities, 11 temperature buckets each, every day. It prices every bucket with an ensemble of weather models and compares that with the live order book. A local dashboard shows equity, wins and losses, positions, trades and live opportunities.

> **Current evidence (Dec 16, 2026): the market forecasts better than the model.** A backtest on real prices found the market more accurate at every hour of the day, and trading the model's disagreements lost money (see [Backtest](#backtest)). So by default the bot **only trades outcomes that the official airport reports have already decided**, for example "NO" on a bucket the day's high has already passed, when the order book still prices them below $1. It keeps pricing and scoring its own forecasts, so the dashboard shows if that ever changes. Model-based trading is opt-in (`trade_model_edges = true`), for paper experiments.

It starts in **paper mode**: it uses the real markets, prices and order books, but fills are simulated. Live trading is opt-in and guarded (see below).

> **No bot can guarantee profit.** This one is built to *measure* whether it has an edge before you risk money:
> 1. `python -m wxbot backtest` replays the last days of resolved markets using only data that existed at the time, and scores the model against the market's own prices.
> 2. In paper mode, the dashboard keeps the same scoreboard live.
>
> Go live only if the model beats the market there and paper P&L is positive after fees. Even then, start with small size.

## Why this niche

* **Settlement is mechanical.** Each market resolves from one airport's official METAR weather reports, and the rounding is spelled out to 0.1 °C. No dispute risk, no insider information.
* **There is a measurable information source.** Numerical weather models (ECMWF, GFS, ICON, GEM, JMA, Météo-France, UKMO, plus ensembles) give calibrated probability distributions. The backtest shows other traders already use them well: on its own, this is not an edge.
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
4. **Strategy** (`wxbot/strategy.py`). By default the bot buys only **locked** outcomes: ones the observations have already decided, such as a bucket the day's high has already passed, or the only bucket still possible. It accepts a 1¢ edge after fees, up to 99.5¢.

   With `trade_model_edges = true` it also trades the model's view, on a *blend* of model and market mid. The blend starts at 30% model and **re-learns the weight from resolved markets**, using predictions made on the market's own day. It buys YES or NO only when the edge after fees is at least 5¢ per share and at least 10% of the price, skips prices below 3¢ or above 95¢, and trades only the station's local day (`trade_days_ahead = 0`). Size is quarter-Kelly.
5. **Risk** (all configurable):
   * at most $20 or 2% of equity per order;
   * at most 5% of equity per city-day;
   * at most 50% of equity at risk in total;
   * an 8% daily loss limit on realized losses (settled or sold positions), which stops new trades for the rest of the UTC day;
   * never paying more than the best ask + 3¢ by sweeping a thin book;
   * no trading on stale forecasts;
   * no trading on days with corrupted or conflicting reports.
6. **Speed on new reports.** Between full cycles, the bot checks for new airport reports every 20 seconds. When one arrives, it re-prices and trades that city at once, without waiting for the next 2-minute cycle. A new report can rule buckets out, and the books take a while to catch up.
7. **Execution.** Orders are fill-and-kill with a worst-price cap, so nothing rests on the book and nothing fills at a price the strategy didn't accept.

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
python -m wxbot backtest           # replay recently resolved markets without hindsight (~10 min first time)
python -m wxbot scan               # price everything once, print opportunities, no orders
python -m wxbot run --dashboard    # paper trading + dashboard at http://localhost:8050
```

Copy `config.example.toml` to `config.toml` to change anything. Unknown keys are rejected, so typos can't silently do nothing.

The first cycle loads 12 days of airport history for every station, so it takes a few minutes. Later cycles take seconds; each station's history is reloaded every 6 hours, a few stations at a time.

### Backtest

`python -m wxbot backtest --days 5` replays every market that resolved in the last 5 days. Each market is replayed at four decision times: 18:00 the day before, and 08:00, 12:00 and 15:00 on the day. At each one, the bot gets only what it could have known then:
* airport reports published by then;
* forecast runs at least 1–2 days old, from Open-Meteo's previous-runs archive, so no run published after the decision is used;
* Polymarket's price at that hour.

It prints the model's and the market's Brier scores side by side, plus the trades the strategy would have made and their P&L. Each entry pays the market price plus an assumed half-spread (`--half-spread`, default 2.5¢) and the fee, and is held to resolution. It also shows a bootstrap 90% interval for the return and the best-fitting model/market weight.

Read it as follows. If the model's Brier score isn't below the market's, there is no edge, whatever the P&L line says. The P&L is optimistic in one way: real books are thin. It is pessimistic in another: the live bot uses fresher forecasts and reacts to reports within seconds.

#### Result (run Dec 16, 2026: markets that resolved Dec 11–15, 48 cities)

The first run seemed to show the model beating the market on the same day. **That was an artifact.** Polymarket's price history is the order-book midpoint. About a third of decisions had buckets with no real quotes (bid near 0¢, ask far above), and their midpoints are meaningless: 50¢ on a bucket already ruled out, for example. That made the market look wrong and let the simulation "buy" at prices nobody was offering. The backtest now scores and trades only decisions where the bucket prices add up to about $1, as healthy books do. On those decisions:

| decision time | n | Brier model | market | best model weight | simulated ROI (1¢ / 2.5¢ half-spread) |
|---|---|---|---|---|---|
| day before 18:00 | 223 | 0.771 | **0.600** | 0.00 | −11% / −28% |
| day of 08:00 | 192 | 0.651 | **0.515** | 0.00 | −14% / −13% |
| day of 12:00 | 165 | 0.504 | **0.405** | 0.00 | −6% / −17% |
| day of 15:00 | 162 | 0.192 | **0.122** | 0.05 | −48% / −59% |
| day of 18:00 | 197 | 0.034 | **0.028** | 0.30 | −12% / −19% |
| day of 21:00 | 194 | 0.026 | **0.020** | 0.25 | −37% / −32% |

* **The market beats the model at every decision time.** The market's favourite bucket won 51–68% of the time before 15:00, against the model's 36–59%.
* **Trading the model's disagreements lost money:** −15% overall at a 1¢ half-spread, with a 90% interval of −28% to −1%.
* The test is harder on the model than live trading. It uses forecast runs 1–2 days old and no ensembles. The gap is too large for that to explain.
* The live paper run agreed: its first 5 settled positions all lost.

Hence the default: trade only outcomes the reports have already decided. Whether those still appear on real books, and how often, is what the paper run now measures. The fast path is built for the minutes after a new report.

### What the order books look like (measured Dec 15, 2026)

* **Thin.** For buckets priced 5–95¢, the median bid–ask spread is 5¢, and one in four is 20¢ or wider. The median depth at the best ask is about $3. Expect this strategy to work at tens of dollars per trade, not thousands.
* **No free baskets.** Buying every bucket of an event costs $1.00–1.02 for a guaranteed $1. Other bots already arbitrage that away, so wxbot doesn't try.
* **The model and the market often disagree.** A one-off scan priced 128 events and found 40+ "edges" of 12–42 points. The backtest settled which side is usually right: the market.

### Dashboard

Open `http://localhost:8050`. It shows:
* equity, total and today's P&L, wins/losses and win rate, realized and unrealized P&L, exposure and cash;
* model vs. market Brier scores, and how much the bot currently trusts the model;
* an equity curve and daily realized P&L, each with a table view;
* open positions, including provisional W/L once the day's result is known but not yet paid;
* live opportunities, closed positions, recent trades, errors, and markets the bot refused.

The **Pause trading** button stops new orders; settlement and tracking continue. By default the dashboard listens on this computer only, and its control action needs a per-session token.

### On your phone (e.g. Samsung Galaxy S24 Ultra)

The dashboard has a phone layout:
* positions, opportunities and trades as cards, first 6 shown with "Show all";
* a bottom tab bar to jump between sections;
* tap or drag on the equity chart to read values;
* light and dark themes follow the phone.

To open it on a phone on the same Wi-Fi as the computer running the bot:

```bash
python -m wxbot run --lan          # bot + dashboard, reachable from your Wi-Fi
```

It prints a link like `http://192.168.1.20:8050/?key=…`. Send it to your phone and open it in Chrome. The phone remembers the key for 90 days, and the key is removed from the address bar. In Chrome's menu, **Add to Home screen** gives you an app-style icon.

Network mode is locked behind that key, because the dashboard can pause trading. Without the key, every page and data request is refused. Keep the link private. Delete `dashboard.key` next to the database to revoke it (a new key is made on the next start), or set your own with `WXBOT_DASHBOARD_KEY`. Plain HTTP on your home Wi-Fi is fine. Don't expose the port to the internet. To check in from outside the house, use a private VPN such as [Tailscale](https://tailscale.com) on the computer and the phone, and open the same link with the computer's Tailscale address.

## Run it 24/7 on a Raspberry Pi

A Pi 4 or Pi 5 runs it easily (the bot uses about 150 MB of memory). A Pi 3 works too. The bot needs Python 3.11 or newer, so use **Raspberry Pi OS Bookworm (64-bit)** or newer. Then, as your normal user (not root):

```bash
git clone -b claude/relaxed-brahmagupta-szqmiw https://github.com/jtx1221/SYSC-4203.git
cd SYSC-4203/polymarket-weather-bot
bash deploy/install_pi.sh
```

The script:
1. checks Python and creates a virtual environment in `.venv`;
2. installs the packages and runs the full test suite, stopping if any test fails;
3. turns on network time if it is off;
4. installs `deploy/wxbot.service` as a systemd service. The service starts at boot, restarts after a crash, and runs `python -m wxbot run --lan` in paper mode;
5. waits until the dashboard answers, then prints the link with its access key.

Open that link on your phone, then use **Add to Home screen**. In your router, reserve a fixed IP address for the Pi so the link keeps working.

```bash
systemctl status wxbot                  # is it running?
journalctl -u wxbot -f                  # live log
sudo systemctl restart wxbot            # after editing config.toml
git pull && bash deploy/install_pi.sh   # update: re-runs the tests, then restarts
sudo systemctl disable --now wxbot      # stop it, and don't start at boot
```

* **Clock.** A Pi has no clock battery. After a power cut it starts with the wrong time until it reaches a time server. The bot compares its clock with the API servers' clocks on every request. It does not trade while they differ by more than 2 minutes, and the dashboard says why.
* **Storage.** The database and log live in `data/`. The log rotates (3 files of 5 MB). A good SD card is fine; an SSD is better.
* **Secrets.** Never put keys in the repo or in `config.toml`. If you add any (an Open-Meteo key, or later live-trading keys), put them in `/etc/wxbot.env` as `NAME=value` lines, owned by root with `chmod 600`, then restart. Live mode also needs `.venv/bin/pip install -r requirements-live.txt` and the checks below.
* **Outside the house.** Don't port-forward the dashboard. Install Tailscale on the Pi and the phone instead.
* **Weather-API quota.** The free Open-Meteo quota is per IP address, so a backtest run at home shares it with the bot. If the dashboard shows the rate-limit warning, it resets at 00:00 UTC.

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

The suite has 100 tests. They cover:
* every worked rounding example in the market rules, plus an exhaustive check against exact fractions;
* METAR parsing edge cases: SPECI, unlabeled reports, DST days, corrections, the real corrupted Chicago report;
* model behaviour: bias, observed lock-in, end-of-day certainty;
* fee math against the SDK's formula;
* Kelly sizing and risk caps;
* paper and live broker behaviour;
* P&L accounting;
* the dashboard API and its control-token check;
* a full offline bot cycle: discover → price → trade → settle;
* the 20-second fast path acting on a new report, and ignoring SPECI reports;
* live accounting of won-but-unredeemed positions;
* the backtest's no-hindsight rules (forecast-run age, price timing) and a synthetic replay;
* the learned model/market weight, fitted only on same-day predictions;
* tomorrow's markets, and by default all model-only edges, priced but not traded;
* the backtest refusing to score or trade thin books whose midpoints are meaningless;
* the HTTP layer never sleeping for a server's hours-long `Retry-After`;
* the clock guard: no trading on a wrong system clock, and trading resumes as soon as NTP fixes it;
* log rotation.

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
wxbot/backtest.py    walk-forward backtest: model vs market, simulated P&L, no hindsight
wxbot/dashboard/     local web dashboard
deploy/              Raspberry Pi installer and systemd service
```
