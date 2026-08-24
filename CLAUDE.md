# Finance Tracker — project context

Personal wealth tracker across multiple accounts and asset types. FastAPI + SQLite
backend, dependency-free vanilla-JS frontend. See README.md for the user-facing docs.

## Commands

```bash
./run.sh                                  # start the app (http://127.0.0.1:8000)
./.venv/bin/python -m pytest tests/ -q    # run the test suite (72 tests)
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
| `app/main.py` | FastAPI routes |
| `app/seed.py` | Starter portfolio for a fresh database |
| `web/` | Dashboard: `index.html`, `app.js`, `styles.css` (no build step) |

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

**The agent never executes silently.** `POST /api/agent` returns a plan; the user
confirms; `POST /api/agent/execute` runs it. Parsing is rule-based so it works with
no API key, with a Claude fallback when `ANTHROPIC_API_KEY` is set.

## Current state

Feature-complete against the original request and pushed to
`claude/finance-tracker-multi-account-rhq17c` (PR #1). All 72 tests pass. The UI was
verified in a real browser with no console errors.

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
