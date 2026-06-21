# arbfinder — sports arbitrage / matched-betting scout (Canada)

Monitors sportsbook odds, finds **guaranteed-profit arbitrage** and **+EV**
spots across books, computes the exact stake split, and alerts you. It does the
math and the watching; **you place the bets.**

```
 odds feed ──► arb / +EV engine ──► stake sizing ──► dashboard + Discord/Telegram alert
 (The Odds API)   (pure, tested)      (dutching)        (you place the bets)
```

## Why this shape (and the Canada constraint)

- **No betting exchanges in Canada.** Betfair/Smarkets aren't available here, so
  classic "back at bookie / lay at exchange" matched betting doesn't work. The
  Canada-viable play is **back/back dutching & arbitrage**: back every outcome of
  a 2-way market at the best price across *different* books so that whoever wins,
  your total return exceeds your total stake. That's what the engine sizes.
- **Bet placement is manual on purpose.** Automated betting violates every
  sportsbook's ToS and risks account/fund seizure; funding and KYC are yours
  anyway. The tool stops at "here's the exact bet, go place it."
- **The edge is speed + math.** Arbs are real but small (~0.5–3%) and disappear
  fast. Value comes from watching many books continuously and getting the stake
  split exactly right — which is automatable and is what this does.

## Honest expectations & risks

- **Returns:** with a $2k+ bankroll cycled across arbs, low-thousands of dollars
  of turnover yields tens of dollars of locked profit per cycle; realistic is a
  few hundred $/month, *front-loaded* before books limit you.
- **Gubbing is the real ceiling.** Books detect arbers and limit/close accounts
  ("gubbing"). Spread stakes, round to natural numbers, mix in normal-looking
  bets, and don't max every limit. The tool caps per-leg stakes (`max_stake_per_bet`)
  and tracks which books have limited you.
- **Execution risk is your downside.** An arb is only risk-free if *both* legs
  land at the quoted odds. Odds move, legs get rejected, you fat-finger a stake —
  any of which can turn a locked profit into a real loss. Use a dedicated bankroll.
- **Legality:** sports betting is legal in Ontario's regulated market and via
  offshore books elsewhere in Canada — your responsibility to use eligible books.
  Arbitrage isn't illegal, but it breaches bookmaker T&Cs (→ limits, not crime).
- **Tax:** casual gambling winnings are generally not taxed in Canada, but
  *systematic, business-like* betting can be taxable income (CRA). If you run this
  seriously, talk to an accountant.

## Quick start

```bash
cd arbfinder
cp .env.example .env          # add ODDS_API_KEY (or leave blank for demo data)
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pytest -q                     # verify the money math
uvicorn backend.main:app --host 0.0.0.0 --port 8090
# open http://<host>:8090  ·  click "Scan now"
```

Runs on built-in **sample data** with no API key so you can see it work
immediately (it ships one guaranteed arb + one +EV spot). Add a key from
[the-odds-api.com](https://the-odds-api.com) and set `provider: theoddsapi` in
`config.yaml` for live odds. Deploy 24/7 with `docker compose up -d`.

## Configure

- `config.yaml` — provider, sports, regions, thresholds, `default_total_stake`,
  `max_stake_per_bet`, your sharp book for +EV, and `my_books` (the books you've
  actually funded — opportunities fully covered by them are flagged "yours" and
  are the only ones that trigger alerts).
- Add your funded books + balances in the dashboard to track bankroll, exposure,
  and realized P&L. Use "Log bets" on an opportunity to record its legs, then
  settle them W/L/V to build your P&L history.

## How the math works (all unit-tested in `tests/`)

- **Arb:** for a market, take the best odds per outcome; if `Σ(1/odds) < 1`
  there's a guaranteed margin of `1/Σ − 1`.
- **Dutch staking:** `stake_i = total · (1/odds_i) / Σ(1/odds)` makes every
  outcome return the same `total / Σ(1/odds)`.
- **+EV:** strip the vig from a sharp book's prices to get fair odds, then flag
  any soft book whose `fair_prob · offered_odds − 1 > 0`.
