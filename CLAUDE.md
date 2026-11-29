# Finance Tracker — project context

Personal wealth tracker across multiple accounts and asset types. FastAPI + SQLite
backend, dependency-free vanilla-JS frontend. See README.md for the user-facing docs.

## Commands

```bash
./run.sh                                  # start the app (http://127.0.0.1:8000)
./run.sh --lan                            # bind 0.0.0.0 so a phone can reach it
./.venv/bin/python -m pytest tests/ -q    # Python suite (91 tests)
node --test tests/local.test.js           # serverless engine suite (59 tests)
./scripts/build-site.sh site              # build the static GitHub Pages app
FINANCE_PRICES=mock ./run.sh              # run with deterministic offline prices
```

`run.sh` creates the venv and installs `requirements.txt` on first use.

## Module map

| File | Responsibility |
|---|---|
| `app/db.py` | SQLite schema, thread-local connections, `tx()` transaction helper |
| `app/ledger.py` | Accounts and holdings: deposit, withdraw, transfer, buy, sell, edit |
| `app/portfolio.py` | Valuation — net worth, per-account totals, allocation, history |
| `app/prices.py` | Yahoo Finance + CoinGecko providers, caching, mock mode |
| `app/dca.py` | Monthly DCA plans, idempotent runner, background scheduler |
| `app/agent.py` | Natural-language parsing → previewable action list → execution |
| `app/auth.py` | Optional passcode: signed session cookie, lockout, public-path list |
| `app/main.py` | FastAPI routes |
| `app/seed.py` | Starter portfolio for a fresh database |
| `web/` | Dashboard: `index.html`, `app.js`, `styles.css` (no build step) |
| `web/local*.js` | Serverless engine: the whole backend reimplemented in the page |
| `scripts/fetch_prices.py` | CI job that writes `prices.json` for the serverless app |
| `scripts/build-site.sh` | Assembles `site/` for GitHub Pages |
| `Dockerfile` / `fly.toml` | Deployment: one machine, volume at `/data`, passcode enforced |
| `scripts/` | `backup.sh` and `restore.sh` for the deployed SQLite file |
| `.github/workflows/deploy.yml` | Tests, then deploys to Fly — lets the user deploy with no local machine |

## Design decisions worth preserving

**Cash is a holding.** Every account has a `USD` holding with `asset_class='cash'`.
Deposits, transfers, buys and sells are therefore all the same kind of movement,
which keeps valuation uniform and makes every change auditable in `transactions`.

**`add_holding` and `buy` are deliberately different.** `add_holding` records an
asset the user already owns without touching cash. `buy` spends the account's cash
sleeve and is refused when the funds aren't there. The agent maps "add" and "I have"
to the former, "buy" to the latter.

**A buy leaves net worth unchanged** — it moves value between the cash and asset
sleeves of the same account. Only deposits and withdrawals change net worth.

**DCA runs are keyed by `(plan_id, period)`** where period is `YYYY-MM`, so a plan
cannot double-execute whether fired by the scheduler, the API or the UI button.
Funding is checked up front: if the source account can't cover the month, the run is
refused before any money moves. If one buy fails, that money stays as cash in the
target account and the step records why.

**Price failures degrade, they don't zero out.** An unreachable provider serves the
last cached quote flagged `stale` rather than returning 0 and wiping out net worth.

**Auth is opt-in but mandatory off localhost.** `FINANCE_PASSCODE` unset means no
auth, which is fine on `127.0.0.1`. When set, everything except the page shell and
static assets needs a signed cookie, so the frontend can load and show its own lock
screen on a 401. There are no user accounts because there is exactly one user.

**Phone layout is a real breakpoint, not a shrink.** Below 620px the holdings and DCA
tables restyle into stacked cards. Holdings rows carry an extra `td.detail` holding a
one-line summary, shown only on mobile while the four separate columns are hidden —
four separate grid items in one cell overlap, which is the bug that pattern avoids.

**Deployment must stay single-instance.** SQLite on one volume is a single-writer
store and the DCA scheduler runs in-process, so `fly.toml` pins one always-on machine
(`auto_stop_machines = "off"`, `min_machines_running = 1`). Scaling out would corrupt
data; letting the machine auto-stop would silently skip a month's DCA. The image sets
`FINANCE_REQUIRE_PASSCODE=1`, so a deployed instance hard-fails rather than booting
unauthenticated, and uvicorn runs with `--proxy-headers` so the session cookie gets
its `Secure` flag behind the platform's TLS terminator.

**There are two implementations, and they must agree.** `app/*.py` is the server;
`web/local*.js` is the same logic running in the page so the app works with no
backend at all. `web/local-api.js` exposes the identical REST shape, so `web/app.js`
is unchanged between modes and picks one at load time by probing `api/health`.
Any change to ledger, valuation, DCA or agent semantics has to land in both, and
`tests/local.test.js` deliberately mirrors the Python tests to catch drift.

**The serverless app has no scheduler.** Due DCA plans run on app open via
`runDue()`, which is safe to call repeatedly because runs are keyed by
`(plan, YYYY-MM)`. A month skipped entirely while the app is unopened stays skipped
rather than being executed retroactively at the wrong prices.

**Phone browsers cannot fetch quotes.** Yahoo Finance sends no CORS headers, so
`scripts/fetch_prices.py` runs in CI and publishes `prices.json` to the same origin.
Symbols come from `symbols.txt`; a holding outside that list shows as `unpriced`
and the UI surfaces an amber badge naming it.

**The agent never executes silently.** `POST /api/agent` returns a plan; the user
confirms; `POST /api/agent/execute` runs it. Parsing is rule-based so it works with
no API key, with a Claude fallback when `ANTHROPIC_API_KEY` is set.

## Current state

Feature-complete against the original request, plus a mobile layout, an installable
PWA, optional passcode auth, a container for server deployment, and a fully
serverless mode published to GitHub Pages. Pushed to
`claude/finance-tracker-multi-account-rhq17c` (PR #1). 150 tests pass
(91 Python, 59 JavaScript). Both the
desktop and iPhone-width layouts were verified in a real browser with no console
errors and no horizontal overflow.

**Not yet verified against real market data.** The tracker was built in a cloud
sandbox whose network policy blocked Yahoo Finance and CoinGecko (403 at the proxy),
so live pricing was only exercised via `FINANCE_PRICES=mock`. Running `./run.sh`
locally is the first real test of `app/prices.py`. If quotes come back empty or
`stale`, that provider layer is the place to look.

## Conventions

- Money is rounded via `ledger.money()` (2dp), quantities via `ledger.qty()` (8dp).
- User-correctable problems raise `ledger.LedgerError`, which `main.py` maps to HTTP 400.
- Tests run with `FINANCE_PRICES=mock` and `FINANCE_SCHEDULER=0`; they never hit the network.
- Real holdings data lives in `data/finance.db`, which is gitignored. Never commit it.
