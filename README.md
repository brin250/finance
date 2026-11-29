# Finance Tracker

Track wealth across multiple accounts and asset types, with live market prices, a
plain-English assistant for edits, cash transfers between accounts, and a monthly
auto-DCA that deploys a fixed (editable) amount into each account and asset.

```bash
./run.sh            # this computer only — http://127.0.0.1:8000
./run.sh --lan      # also reachable from your phone on the same Wi-Fi
```

First run creates a virtualenv, installs dependencies, and seeds a starter
portfolio you can edit or delete.

---

## What it does

### Main menu — everything visible at once
The dashboard opens on **total net assets** with today's change, all-time gain, and
the cash/invested split, plus a net-worth trend line and an asset-class allocation bar.

Below it, every account is a card showing **its own total**, its cash sleeve, the
amount invested, its share of net worth, and today's move. Expanding a card lists
each holding with live price, quantity, market value, day change, and gain — editable
inline.

### The assistant
One input box. Type what changed and it shows a preview before anything is written:

```
buy $500 of VOO in Brokerage
transfer $2,000 from Chequing to TFSA
add 0.25 BTC to Crypto Wallet
sell all my AAPL in Brokerage
deposit $3,000 into Chequing and buy 3 shares of NVDA in Brokerage
set my AAPL in Brokerage to 75 shares
what is NVDA worth
what is my net worth
set DCA for TFSA VTI to $400
run my DCA now
```

It fetches live prices to size the trade, resolves account names fuzzily ("chequ" →
"Chequing"), and handles several commands in one sentence. Every request is parsed
into an explicit action list that you confirm — nothing executes silently. Questions
("what is NVDA worth") answer directly, including what you hold and where.

Parsing is deterministic and rule-based, so it works with no API key. If
`ANTHROPIC_API_KEY` is set, anything the rules cannot parse falls back to Claude,
which returns the same action shape.

### Live prices
Quotes come from Yahoo Finance, with CoinGecko as a crypto fallback. Stocks, ETFs
and crypto (`BTC`, `ETH`, … are mapped to their `-USD` pairs automatically). Results
are cached for 60s; **Refresh prices** forces a re-fetch and **Auto-refresh** polls
every 60s. If an API is unreachable, the last known price is used and flagged
`stale` rather than zeroing out your net worth.

Assets with no market price (a house, a private holding) can be tracked as
`manual` with a price you set yourself.

### Deposits and transfers
Cash is modelled as a holding (`USD`) inside each account, so money movement is
uniform and always auditable:

- **Deposit** — external money into any account.
- **Transfer** — move cash from a cash account into a brokerage/crypto/retirement account.
- **Buy** — spends that account's cash sleeve; refused when the cash isn't there.
- **Sell** — proceeds land back in the same account's cash.
- **Add asset** — records something you already own without spending cash.

Every movement writes a row to the transaction log shown under *Recent activity*.

### Monthly auto-DCA
A plan routes a fixed amount into each account each month, optionally straight into
a named asset. Each line (account, symbol, amount) is editable in the table; the
monthly total updates live.

- **Funded from** — pull from one cash account, or treat each run as new external money.
- **Runs on day N** — a background scheduler checks hourly and fires when the day arrives.
- **Preview this month** — dry run showing exact share counts at current prices, changing nothing.
- **Run now** — execute immediately.

Runs are keyed by calendar month, so a plan can never double-execute whether fired by
the scheduler, the API, or the button. If the funding account can't cover the month,
the run is refused **before** any money moves. If one buy fails (an unpriceable
symbol), that money stays as cash in the target account and the step says why.

---

## Using it on your phone (no server, no cost)

The app can run entirely **on your phone**, with your data stored in the browser
and nothing hosted anywhere. GitHub Pages serves the files for free; there is no
backend, no account beyond GitHub, and nothing to keep awake.

**Setup, all in a phone browser:**

1. **Settings → Pages → Source: GitHub Actions**
2. **Actions → Deploy app to Pages → Run workflow**
3. Open `https://<your-user>.github.io/<repo>/`, then Share → *Add to Home Screen*

It gets its own icon and opens without browser chrome.

**How it works.** Every calculation — accounts, buys, DCA, the assistant — runs in
the page itself. Prices come from `prices.json`, which a scheduled job refreshes
hourly; phone browsers are blocked from calling Yahoo Finance directly, so CI does
it instead. Without a server there is no background scheduler, so a due DCA
contributes when you next open the app — still exactly once per month, because runs
are keyed by `(plan, YYYY-MM)`.

**Tracking a new ticker.** Add it to `symbols.txt` (editable on github.com from your
phone) and it gets priced on the next hourly run. Until then the app shows an
amber badge naming the symbols it has no price for.

**Your data lives in that browser only.** It is not on any server, which is good for
privacy and bad for accidents — clearing site data erases it. Use **Back up** to
download a JSON file, and **Restore** to load one. Backing up occasionally is worth
the ten seconds.

---

## Running it as a server instead

The same page also runs against the Python backend, which adds multi-device sync,
a real background scheduler and server-side price fetching. The page detects which
mode it is in at load time, so one build serves both.

**Set a passcode first.** Anything beyond `127.0.0.1` exposes your complete financial
position to whoever can reach the port.

```bash
FINANCE_PASSCODE='choose-something' ./run.sh --lan
```

The script prints the address to open on your phone, e.g. `http://192.168.1.42:8000`.
Enter the passcode once and the session lasts 30 days.

**Install to the home screen:** iOS Safari → Share → *Add to Home Screen*.
Android Chrome → ⋮ → *Install app*.

Same Wi-Fi only, and your computer must be awake. To reach it from anywhere, see
**Deploying** below.

### Passcode behaviour

| | |
|---|---|
| Unset | No authentication — only safe on `127.0.0.1` |
| Set | Everything except the page shell needs a session cookie |
| Wrong guesses | 5 failures locks that client out for 5 minutes |
| Session | HttpOnly, HMAC-signed cookie, 30 days (`FINANCE_SESSION_DAYS`) |

Changing `FINANCE_PASSCODE` invalidates existing sessions.

---

## Deploying

Deploy once and the app is reachable from your phone anywhere, with your computer
off. The container refuses to start without `FINANCE_PASSCODE`, so a public instance
can never come up unauthenticated.

### From your phone, with no computer

GitHub Actions does the deploy, so every step below works in a phone browser.

**1. Get a Fly token.** Sign up at [fly.io](https://fly.io), then
Account → Access Tokens → create one and copy it.

**2. Add two secrets.** In this repo: Settings → Secrets and variables → Actions →
*New repository secret*:

| Name | Value |
|---|---|
| `FLY_API_TOKEN` | the token from step 1 |
| `FINANCE_PASSCODE` | the passcode you want for the app |

Optionally add a *variable* `FLY_APP` if you want a different app name — it has to be
unique across all of Fly.

**3. Run it.** Actions tab → **Deploy to Fly** → *Run workflow*.

It runs the test suite, creates the app and volume if they don't exist, sets your
passcode, and deploys. When it finishes, the run summary shows your URL. Open it,
enter the passcode, then Share → *Add to Home Screen*.

After this, every push to `main` redeploys automatically.

### From a computer, with flyctl

```bash
brew install flyctl && fly auth signup        # or: fly auth login

fly launch --no-deploy --copy-config          # reads fly.toml, pick your own app name
fly volumes create finance_data --size 1      # persistent disk for the SQLite file
fly secrets set FINANCE_PASSCODE='choose-something-long'
fly deploy
fly open
```

Then add it to your home screen from the `https://<your-app>.fly.dev` URL.

If you change the app name, update `app =` in `fly.toml` and pass `--app <name>` to
the backup scripts (or set `FLY_APP`).

### What the config does

| Setting | Why |
|---|---|
| `auto_stop_machines = "off"` | The DCA scheduler runs in-process. A stopped machine means a month's contribution never fires. |
| `min_machines_running = 1` | SQLite on one volume is single-writer. **Never scale past one instance.** |
| `FINANCE_REQUIRE_PASSCODE=1` | Hard-fails startup if no passcode is set. |
| `--proxy-headers` | Lets the app see `https` behind Fly's TLS terminator, so the session cookie gets its `Secure` flag. |
| `/data` volume | Your database lives here, never in the image, and survives deploys. |

### Backups

Your holdings live in one SQLite file on the volume. Fly snapshots volumes daily, but
keep your own copies:

```bash
./scripts/backup.sh                    # -> backups/finance-YYYY-MM-DD.db
./scripts/restore.sh backups/finance-2026-11-29.db
```

`backup.sh` runs an integrity check when `sqlite3` is installed. `restore.sh`
overwrites the live database and asks you to type the app name first.

### Anywhere else

The `Dockerfile` is plain — any host that runs a container with a persistent volume
works (Railway, Render, a VPS). Mount a volume, point `FINANCE_DB` at it, set
`FINANCE_PASSCODE`, run one instance, and terminate TLS in front of it.

### Cost

Fly asks for a card on signup. This runs one small always-on machine plus a 1GB
volume, which is a few dollars a month — check [fly.io/pricing](https://fly.io/docs/about/pricing/)
for current rates. It cannot be scaled to zero, because the DCA scheduler has to be
running when your contribution day arrives.

### A note on trust

Deploying puts your complete financial position on someone else's hardware, protected
by one passcode. Choose a long one. If you would rather it never leave your house,
[Tailscale](https://tailscale.com) gives you phone access over a private network with
nothing exposed publicly — your computer just has to stay awake.

---

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `FINANCE_DB` | `data/finance.db` | SQLite location |
| `FINANCE_PRICES` | `live` | `mock` for deterministic offline prices |
| `FINANCE_PRICE_TTL` | `60` | Quote cache seconds |
| `FINANCE_SCHEDULER` | `1` | `0` disables the background DCA scheduler |
| `ANTHROPIC_API_KEY` | — | Enables the Claude fallback parser |
| `FINANCE_PASSCODE` | — | Require this passcode; unset means no auth |
| `FINANCE_SESSION_DAYS` | `30` | How long a login lasts |
| `FINANCE_SECRET` | derived | Cookie signing key |
| `FINANCE_REQUIRE_PASSCODE` | — | `1` refuses to start unless a passcode is set |
| `PORT` / `HOST` | `8000` / `127.0.0.1` | Server binding |

Data lives in a single SQLite file — back it up by copying `data/finance.db`.

> Without `FINANCE_PASSCODE` the server has no authentication. Set one before
> binding to anything other than localhost.

---

## Layout

```
app/
  db.py         schema, connections, transaction helper
  ledger.py     accounts, holdings, deposits, transfers, buys, sells
  portfolio.py  valuation, net worth, allocation, history
  prices.py     Yahoo/CoinGecko providers, caching, mock mode
  dca.py        DCA plans, idempotent runner, background scheduler
  agent.py      natural-language parsing, preview, execution
  auth.py       optional passcode, signed session cookie, lockout
  main.py       FastAPI routes
  seed.py       starter portfolio
web/            dashboard (vanilla JS, no build step) + PWA icons and manifest
scripts/        backup.sh, restore.sh
Dockerfile      container image for deployment
fly.toml        Fly.io config: one machine, persistent volume
tests/          91 tests
```

## API

`GET /api/dashboard?refresh=` · `GET|POST /api/accounts` · `POST|PATCH|DELETE /api/holdings`
`POST /api/cash/{deposit,withdraw,transfer}` · `POST /api/trade/{buy,sell}`
`GET /api/quote/{symbol}` · `POST /api/prices/refresh`
`GET|POST /api/dca/plans` · `POST /api/dca/plans/{id}/allocations` · `POST /api/dca/plans/{id}/run?dry_run=`
`POST /api/agent` (preview) · `POST /api/agent/execute` (confirm) · `GET /api/transactions`
`GET /api/auth/status` · `POST /api/login` · `POST /api/logout` · `GET /api/health`

Interactive docs at `/docs`.

## Tests

```bash
./.venv/bin/python -m pytest tests/ -q
```

Tests run against `FINANCE_PRICES=mock`, so they never touch the network.
