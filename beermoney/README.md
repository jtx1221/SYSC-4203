# beermoney — passive-income orchestrator (Canada)

A self-hosted control plane for **passive-income / resource-sharing apps**
(Honeygain, EarnApp, Pawns/IPRoyal, Repocket, Peer2Profit, Traffmonetizer…).

It does the boring, automatable parts on its own and only bothers you when a
human is genuinely required:

- **Orchestrates** the apps as Docker containers (start / stop / restart / health).
- **Polls** each platform's API for live balances and stores a history.
- **Unifies** everything in one local web dashboard (total $, per-app, trend).
- **Alerts** you (Discord / Telegram) only when input is *actually* needed:
  re-login / expired token, KYC, or "balance ≥ payout threshold → go cash out".

It is built to run 24/7 on the VPS you already have.

---

## Honest reality check (read this)

You chose the "grey-area, I accept the risk" setting, so here's the unvarnished
version of what is and isn't real money:

- **These apps are the legit-automatable corner of r/beermoney.** Their whole
  business model *is* you running them headless on a server. That's why they
  ship official Docker images. This is the one category that survives automation.
- **Earnings are small.** Realistically a single residential IP earns roughly
  **US$1–5 / month per app**, dominated by your IP's reputation and location.
  Canada is a decent (high-value) geo, which helps.
- **Multiple apps on one IP is a double-edged sword.** Stacking 4–6 apps on the
  same IP increases total a bit, but several platforms (Honeygain, EarnApp)
  detect shared IPs and *throttle or ban* when too many sharers sit behind one
  address. The tool lets you bind each container to its own proxy (see
  `docker-compose.apps.yml`) — that's the real lever, but datacenter IPs get
  banned fast, so use residential proxies or accept the single-IP ceiling.
- **Payouts need a human.** PayPal/JumpToken/crypto withdrawals and any KYC are
  intentionally *not* automated — that's where the tool stops and pings you.
- **Nothing here does surveys, GPT tasks, or referral schemes.** Those forbid
  automation and ban + void payouts. Out of scope on purpose.

This will not replace a salary. It's "found money" from idle bandwidth on
hardware that's already on.

---

## Architecture

```
            ┌─────────────────────────────────────────────┐
            │  backend (FastAPI)                           │
            │                                              │
  browser ──┤  /            web dashboard (Jinja + JS)     │
            │  /api/*       JSON API                       │
            │                                              │
            │  scheduler ── every POLL_INTERVAL_MIN:       │
            │     for each enabled account:                │
            │        collector.fetch(creds) ──► snapshot   │
            │        evaluate alerts ──► notify()          │
            │                                              │
            │  orchestrator ── docker SDK ──► containers   │
            └───────────────┬──────────────────────────────┘
                            │ controls / reads labels
            ┌───────────────▼──────────────────────────────┐
            │  docker-compose.apps.yml                      │
            │   honeygain · earnapp · pawns · repocket ...  │
            │   (label: beermoney=true)                     │
            └───────────────────────────────────────────────┘
```

- `apps_registry.yaml` — catalog of supported apps (Canada availability, payout
  thresholds, whether an earnings API exists, ToS notes).
- `backend/collectors/` — one collector per platform. Honeygain & EarnApp have
  working API collectors; others are structured stubs that report container
  health until you wire credentials.
- Credentials are encrypted at rest with Fernet (`SECRET_KEY` in `.env`).

---

## Quick start

```bash
cd beermoney
cp .env.example .env
# 1) generate a key and paste it into SECRET_KEY:
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# 2) (optional) set DISCORD_WEBHOOK or TELEGRAM_* for alerts

# --- run the control plane ---
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.main:app --host 0.0.0.0 --port 8080
# open http://<vps-ip>:8080

# --- run the earner containers (after you add tokens to docker-compose.apps.yml) ---
docker compose -f docker-compose.apps.yml up -d
```

Then in the dashboard: **Add account** for each app, paste its credentials/token,
toggle it on. The scheduler starts polling immediately.

## Running it all 24/7

`Dockerfile` + `docker-compose.yml` run the backend itself as a container with
access to the host Docker socket so it can orchestrate the earner containers:

```bash
docker compose up -d        # backend control plane
```

See `docs/` notes inline in each collector for where to get each app's token.
