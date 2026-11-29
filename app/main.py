"""FastAPI application: JSON API + the static dashboard."""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import agent, auth, db, dca, ledger, portfolio, prices

logging.basicConfig(level=os.environ.get("FINANCE_LOG", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("finance")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
_scheduler: dca.Scheduler | None = None


def get_conn():
    return db.connect()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _scheduler
    conn = db.connect()
    portfolio.record_history(conn)
    if auth.enabled():
        log.info("Passcode protection is ON")
    elif os.environ.get("FINANCE_REQUIRE_PASSCODE") == "1":
        # Deployed images set this, so a public instance can never boot open.
        raise RuntimeError(
            "FINANCE_REQUIRE_PASSCODE=1 but FINANCE_PASSCODE is not set. "
            "Refusing to start without authentication. "
            "Set it, e.g. `fly secrets set FINANCE_PASSCODE=...`.")
    else:
        log.warning("Passcode protection is OFF - set FINANCE_PASSCODE before "
                    "exposing this app beyond localhost")
    if os.environ.get("FINANCE_SCHEDULER", "1") != "0":
        _scheduler = dca.Scheduler(db.DEFAULT_DB_PATH)
        _scheduler.start()
        log.info("DCA scheduler started (checks hourly for due plans)")
    yield
    if _scheduler:
        _scheduler.stop()


app = FastAPI(title="Finance Tracker", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def require_passcode(request: Request, call_next):
    if auth.enabled() and not auth.is_public(request.url.path):
        if not auth.valid_token(request.cookies.get(auth.COOKIE_NAME)):
            return JSONResponse(status_code=401, content={"detail": "Passcode required."})
    return await call_next(request)


@app.exception_handler(ledger.LedgerError)
async def ledger_error_handler(request, exc: ledger.LedgerError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


# --------------------------------------------------------------------------
# Request models
# --------------------------------------------------------------------------

class AccountIn(BaseModel):
    name: str
    kind: str = "brokerage"
    currency: str = "USD"
    institution: str = ""


class AccountPatch(BaseModel):
    name: str | None = None


class HoldingIn(BaseModel):
    account_id: int
    symbol: str
    quantity: float
    cost_basis: float | None = None
    asset_class: str | None = None
    name: str | None = None
    manual_price: float | None = None


class HoldingPatch(BaseModel):
    quantity: float | None = None
    cost_basis: float | None = None
    manual_price: float | None = None
    name: str | None = None
    asset_class: str | None = None


class CashIn(BaseModel):
    account_id: int
    amount: float = Field(gt=0)
    note: str = ""


class TransferIn(BaseModel):
    from_id: int
    to_id: int
    amount: float = Field(gt=0)
    note: str = ""


class TradeIn(BaseModel):
    account_id: int
    symbol: str
    quantity: float | None = None
    amount: float | None = None
    price: float | None = None
    note: str = ""


class PlanIn(BaseModel):
    name: str = "Monthly DCA"
    day_of_month: int = 1
    funding_account_id: int | None = None
    enabled: bool = True


class PlanPatch(BaseModel):
    name: str | None = None
    day_of_month: int | None = None
    enabled: bool | None = None
    funding_account_id: int | None = None
    clear_funding: bool = False


class AllocationIn(BaseModel):
    account_id: int
    symbol: str = "USD"
    amount: float = Field(ge=0)
    asset_class: str | None = None
    enabled: bool = True
    allocation_id: int | None = None


class AgentIn(BaseModel):
    text: str


class AgentExecIn(BaseModel):
    actions: list[dict]


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------

class LoginIn(BaseModel):
    passcode: str


@app.get("/api/health")
def health(conn=Depends(get_conn)):
    """Liveness probe: confirms the process is up and the database answers."""
    db.one(conn, "SELECT 1")
    return {"ok": True, "auth_required": auth.enabled()}


@app.get("/api/auth/status")
def auth_status(request: Request):
    return {
        "required": auth.enabled(),
        "authenticated": (not auth.enabled())
        or auth.valid_token(request.cookies.get(auth.COOKIE_NAME)),
    }


@app.post("/api/login")
def login(body: LoginIn, request: Request, response: Response):
    if not auth.enabled():
        return {"ok": True, "required": False}
    client = request.client.host if request.client else "unknown"
    wait = auth.throttle.locked_for(client)
    if wait:
        raise HTTPException(429, f"Too many attempts. Try again in {wait} seconds.")
    if not auth.check_passcode(body.passcode):
        auth.throttle.record_failure(client)
        raise HTTPException(401, "Incorrect passcode.")
    auth.throttle.reset(client)
    response.set_cookie(
        auth.COOKIE_NAME, auth.issue_token(),
        max_age=auth.SESSION_DAYS * 86400, httponly=True, samesite="lax",
        secure=request.url.scheme == "https",
    )
    return {"ok": True}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(auth.COOKIE_NAME)
    return {"ok": True}


# --------------------------------------------------------------------------
# Dashboard + accounts
# --------------------------------------------------------------------------

@app.get("/api/dashboard")
def dashboard(refresh: bool = False, conn=Depends(get_conn)):
    snap = portfolio.snapshot(conn, refresh=refresh)
    portfolio.record_history(conn, snap["net_worth"])
    snap["dca_plans"] = dca.list_plans(conn)
    snap["recent_transactions"] = portfolio.transactions(conn, limit=25)
    snap["agent_llm"] = agent.llm_available()
    snap["price_mode"] = prices.MODE
    return snap


@app.get("/api/accounts")
def list_accounts(conn=Depends(get_conn)):
    return [dict(r) for r in db.query(conn, "SELECT * FROM accounts ORDER BY name")]


@app.post("/api/accounts", status_code=201)
def create_account(body: AccountIn, conn=Depends(get_conn)):
    return dict(ledger.create_account(conn, body.name, body.kind, body.currency, body.institution))


@app.patch("/api/accounts/{account_id}")
def patch_account(account_id: int, body: AccountPatch, conn=Depends(get_conn)):
    if body.name:
        return dict(ledger.rename_account(conn, account_id, body.name))
    return dict(ledger.get_account(conn, account_id))


@app.delete("/api/accounts/{account_id}")
def delete_account(account_id: int, conn=Depends(get_conn)):
    return {"deleted": ledger.delete_account(conn, account_id)}


# --------------------------------------------------------------------------
# Holdings
# --------------------------------------------------------------------------

@app.post("/api/holdings", status_code=201)
def add_holding(body: HoldingIn, conn=Depends(get_conn)):
    return ledger.add_holding(conn, body.account_id, body.symbol, body.quantity,
                              body.cost_basis, body.asset_class, body.name, body.manual_price)


@app.patch("/api/holdings/{holding_id}")
def patch_holding(holding_id: int, body: HoldingPatch, conn=Depends(get_conn)):
    row = db.one(conn, "SELECT * FROM holdings WHERE id = ?", (holding_id,))
    if row is None:
        raise HTTPException(404, "No such holding.")
    return ledger.set_holding(conn, row["account_id"], row["symbol"], body.quantity,
                              body.cost_basis, body.manual_price, body.name, body.asset_class)


@app.delete("/api/holdings/{holding_id}")
def delete_holding(holding_id: int, conn=Depends(get_conn)):
    row = db.one(conn, "SELECT * FROM holdings WHERE id = ?", (holding_id,))
    if row is None:
        raise HTTPException(404, "No such holding.")
    return ledger.remove_holding(conn, row["account_id"], row["symbol"])


# --------------------------------------------------------------------------
# Cash + trades
# --------------------------------------------------------------------------

@app.post("/api/cash/deposit")
def deposit(body: CashIn, conn=Depends(get_conn)):
    return ledger.deposit(conn, body.account_id, body.amount, body.note)


@app.post("/api/cash/withdraw")
def withdraw(body: CashIn, conn=Depends(get_conn)):
    return ledger.withdraw(conn, body.account_id, body.amount, body.note)


@app.post("/api/cash/transfer")
def transfer(body: TransferIn, conn=Depends(get_conn)):
    return ledger.transfer(conn, body.from_id, body.to_id, body.amount, body.note)


@app.post("/api/trade/buy")
def buy(body: TradeIn, conn=Depends(get_conn)):
    return ledger.buy(conn, body.account_id, body.symbol, body.quantity,
                      body.amount, body.price, body.note)


@app.post("/api/trade/sell")
def sell(body: TradeIn, conn=Depends(get_conn)):
    return ledger.sell(conn, body.account_id, body.symbol, body.quantity,
                       body.amount, body.price, body.note)


# --------------------------------------------------------------------------
# Prices
# --------------------------------------------------------------------------

@app.get("/api/quote/{symbol}")
def quote(symbol: str, force: bool = True, conn=Depends(get_conn)):
    q = prices.get_quote(conn, symbol, force=force)
    if q is None:
        raise HTTPException(404, f"No price found for {symbol}.")
    return q.to_dict()


@app.post("/api/prices/refresh")
def refresh_prices(conn=Depends(get_conn)):
    snap = portfolio.snapshot(conn, refresh=True)
    portfolio.record_history(conn, snap["net_worth"])
    return {"net_worth": snap["net_worth"], "priced_at": snap["priced_at"],
            "stale_symbols": snap["stale_symbols"]}


# --------------------------------------------------------------------------
# DCA
# --------------------------------------------------------------------------

@app.get("/api/dca/plans")
def list_plans(conn=Depends(get_conn)):
    return dca.list_plans(conn)


@app.post("/api/dca/plans", status_code=201)
def create_plan(body: PlanIn, conn=Depends(get_conn)):
    return dca.create_plan(conn, body.name, body.day_of_month,
                           body.funding_account_id, body.enabled)


@app.patch("/api/dca/plans/{plan_id}")
def patch_plan(plan_id: int, body: PlanPatch, conn=Depends(get_conn)):
    return dca.update_plan(conn, plan_id, body.name, body.day_of_month, body.enabled,
                           body.funding_account_id, body.clear_funding)


@app.delete("/api/dca/plans/{plan_id}")
def remove_plan(plan_id: int, conn=Depends(get_conn)):
    dca.delete_plan(conn, plan_id)
    return {"deleted": plan_id}


@app.post("/api/dca/plans/{plan_id}/allocations")
def set_allocation(plan_id: int, body: AllocationIn, conn=Depends(get_conn)):
    return dca.set_allocation(conn, plan_id, body.account_id, body.symbol, body.amount,
                              body.asset_class, body.enabled, body.allocation_id)


@app.delete("/api/dca/plans/{plan_id}/allocations/{allocation_id}")
def remove_allocation(plan_id: int, allocation_id: int, conn=Depends(get_conn)):
    return dca.delete_allocation(conn, plan_id, allocation_id)


@app.post("/api/dca/plans/{plan_id}/run")
def run_plan(plan_id: int, force: bool = False, dry_run: bool = Query(False, alias="dry_run"),
             conn=Depends(get_conn)):
    return dca.run_plan(conn, plan_id, force=force, dry_run=dry_run)


@app.post("/api/dca/run-due")
def run_due(conn=Depends(get_conn)):
    return dca.run_due(conn)


# --------------------------------------------------------------------------
# Agent + history
# --------------------------------------------------------------------------

@app.post("/api/agent")
def agent_parse(body: AgentIn, conn=Depends(get_conn)):
    return agent.parse(conn, body.text).to_dict()


@app.post("/api/agent/execute")
def agent_execute(body: AgentExecIn, conn=Depends(get_conn)):
    return agent.execute(conn, body.actions)


@app.get("/api/transactions")
def transactions(limit: int = 100, account_id: int | None = None, conn=Depends(get_conn)):
    return portfolio.transactions(conn, limit=limit, account_id=account_id)


@app.post("/api/seed")
def seed(conn=Depends(get_conn)):
    """Populate a realistic starter portfolio (only when the DB is empty)."""
    from .seed import seed_demo
    return seed_demo(conn)


# --------------------------------------------------------------------------
# Static dashboard
# --------------------------------------------------------------------------

@app.get("/")
def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(WEB_DIR / "manifest.webmanifest",
                        media_type="application/manifest+json")


@app.get("/favicon.ico")
def favicon():
    return FileResponse(WEB_DIR / "icon.svg", media_type="image/svg+xml")


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
