"""Monthly dollar-cost-averaging plans.

A plan routes a fixed, editable amount of money into each target account every
month, and optionally straight into a specific asset inside that account.
Runs are keyed by calendar month (YYYY-MM) so a plan can never double-execute,
whether it was fired by the scheduler, the API, or a manual click.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date

from . import db, ledger, portfolio, prices

log = logging.getLogger("finance.dca")


def period_of(day: date | None = None) -> str:
    d = day or date.today()
    return f"{d.year:04d}-{d.month:02d}"


# --------------------------------------------------------------------------
# Plan CRUD
# --------------------------------------------------------------------------

def create_plan(conn, name: str = "Monthly DCA", day_of_month: int = 1,
                funding_account_ref=None, enabled: bool = True) -> dict:
    day_of_month = max(1, min(28, int(day_of_month)))
    funding_id = None
    if funding_account_ref not in (None, "", 0):
        funding_id = ledger.get_account(conn, funding_account_ref)["id"]
    with db.tx(conn):
        cur = db.execute(conn, """
            INSERT INTO dca_plans (name, day_of_month, enabled, funding_account_id)
            VALUES (?,?,?,?)
        """, (name.strip() or "Monthly DCA", day_of_month, 1 if enabled else 0, funding_id))
    return get_plan(conn, cur.lastrowid)


def update_plan(conn, plan_id: int, name: str | None = None, day_of_month: int | None = None,
                enabled: bool | None = None, funding_account_ref=None,
                clear_funding: bool = False) -> dict:
    get_plan(conn, plan_id)  # existence check
    funding_id = None
    if funding_account_ref not in (None, "", 0):
        funding_id = ledger.get_account(conn, funding_account_ref)["id"]
    with db.tx(conn):
        db.execute(conn, """
            UPDATE dca_plans
               SET name = COALESCE(?, name),
                   day_of_month = COALESCE(?, day_of_month),
                   enabled = COALESCE(?, enabled),
                   funding_account_id = CASE WHEN ? THEN NULL
                                             ELSE COALESCE(?, funding_account_id) END
             WHERE id = ?
        """, (name, max(1, min(28, int(day_of_month))) if day_of_month is not None else None,
              None if enabled is None else (1 if enabled else 0),
              1 if clear_funding else 0, funding_id, plan_id))
    return get_plan(conn, plan_id)


def delete_plan(conn, plan_id: int) -> None:
    get_plan(conn, plan_id)
    with db.tx(conn):
        db.execute(conn, "DELETE FROM dca_plans WHERE id = ?", (plan_id,))


def set_allocation(conn, plan_id: int, account_ref, symbol: str, amount: float,
                   asset_class: str | None = None, enabled: bool = True,
                   allocation_id: int | None = None) -> dict:
    """Create or edit one line of a plan: how much money goes where each month."""
    get_plan(conn, plan_id)
    acct = ledger.get_account(conn, account_ref)
    symbol = prices.normalize(symbol) or ledger.CASH_SYMBOL
    amount = ledger.money(amount)
    if amount < 0:
        raise ledger.LedgerError("DCA amount cannot be negative.")
    asset_class = asset_class or ("cash" if symbol == ledger.CASH_SYMBOL else None)
    if asset_class is None:
        asset_class = "crypto" if prices.is_crypto(symbol) else "stock"
    with db.tx(conn):
        if allocation_id:
            db.execute(conn, """
                UPDATE dca_allocations
                   SET account_id = ?, symbol = ?, asset_class = ?, amount = ?, enabled = ?
                 WHERE id = ? AND plan_id = ?
            """, (acct["id"], symbol, asset_class, amount, 1 if enabled else 0,
                  allocation_id, plan_id))
        else:
            existing = db.one(conn, """
                SELECT id FROM dca_allocations
                 WHERE plan_id = ? AND account_id = ? AND symbol = ?
            """, (plan_id, acct["id"], symbol))
            if existing:
                db.execute(conn,
                    "UPDATE dca_allocations SET amount = ?, asset_class = ?, enabled = ? WHERE id = ?",
                    (amount, asset_class, 1 if enabled else 0, existing["id"]))
            else:
                db.execute(conn, """
                    INSERT INTO dca_allocations (plan_id, account_id, symbol, asset_class, amount, enabled)
                    VALUES (?,?,?,?,?,?)
                """, (plan_id, acct["id"], symbol, asset_class, amount, 1 if enabled else 0))
    return get_plan(conn, plan_id)


def delete_allocation(conn, plan_id: int, allocation_id: int) -> dict:
    with db.tx(conn):
        db.execute(conn, "DELETE FROM dca_allocations WHERE id = ? AND plan_id = ?",
                   (allocation_id, plan_id))
    return get_plan(conn, plan_id)


def get_plan(conn, plan_id: int) -> dict:
    row = db.one(conn, "SELECT * FROM dca_plans WHERE id = ?", (plan_id,))
    if row is None:
        raise ledger.LedgerError(f"No DCA plan with id {plan_id}.")
    return _plan_view(conn, row)


def list_plans(conn) -> list[dict]:
    return [_plan_view(conn, r)
            for r in db.query(conn, "SELECT * FROM dca_plans ORDER BY id")]


def _plan_view(conn, row) -> dict:
    allocs = db.query(conn, """
        SELECT d.*, a.name AS account_name, a.kind AS account_kind
          FROM dca_allocations d
          JOIN accounts a ON a.id = d.account_id
         WHERE d.plan_id = ?
         ORDER BY a.name, d.symbol
    """, (row["id"],))
    runs = db.query(conn,
        "SELECT * FROM dca_runs WHERE plan_id = ? ORDER BY period DESC LIMIT 12", (row["id"],))
    funding = None
    if row["funding_account_id"]:
        f = db.one(conn, "SELECT name FROM accounts WHERE id = ?", (row["funding_account_id"],))
        funding = f["name"] if f else None
    allocations = [dict(a) for a in allocs]
    monthly_total = ledger.money(sum(a["amount"] for a in allocations if a["enabled"]))
    this_period = period_of()
    already_run = any(r["period"] == this_period for r in runs)
    return {
        "id": row["id"], "name": row["name"], "day_of_month": row["day_of_month"],
        "enabled": bool(row["enabled"]),
        "funding_account_id": row["funding_account_id"], "funding_account": funding,
        "monthly_total": monthly_total,
        "allocations": allocations,
        "runs": [dict(r) for r in runs],
        "current_period": this_period,
        "ran_this_period": already_run,
        "due": is_due(row, already_run),
    }


def is_due(plan_row, already_run: bool, today: date | None = None) -> bool:
    today = today or date.today()
    return bool(plan_row["enabled"]) and not already_run and today.day >= plan_row["day_of_month"]


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

def run_plan(conn, plan_id: int, period: str | None = None, force: bool = False,
             dry_run: bool = False) -> dict:
    """Execute one month of a plan. Idempotent per (plan, period)."""
    row = db.one(conn, "SELECT * FROM dca_plans WHERE id = ?", (plan_id,))
    if row is None:
        raise ledger.LedgerError(f"No DCA plan with id {plan_id}.")
    period = period or period_of()

    existing = db.one(conn, "SELECT * FROM dca_runs WHERE plan_id = ? AND period = ?",
                      (plan_id, period))
    if existing and not force:
        return {"plan_id": plan_id, "period": period, "skipped": True,
                "reason": f"Already executed for {period}.",
                "total": existing["total_amount"],
                "steps": json.loads(existing["detail"] or "[]")}

    allocs = db.query(conn, """
        SELECT d.*, a.name AS account_name
          FROM dca_allocations d JOIN accounts a ON a.id = d.account_id
         WHERE d.plan_id = ? AND d.enabled = 1 AND d.amount > 0
         ORDER BY a.name, d.symbol
    """, (plan_id,))
    if not allocs:
        return {"plan_id": plan_id, "period": period, "skipped": True,
                "reason": "Plan has no enabled allocations.", "total": 0.0, "steps": []}

    total = ledger.money(sum(a["amount"] for a in allocs))
    funding_id = row["funding_account_id"]

    # Fail before moving anything if the funding account cannot cover the month.
    if funding_id:
        funding_acct = ledger.get_account(conn, funding_id)
        needed = ledger.money(sum(a["amount"] for a in allocs if a["account_id"] != funding_id))
        available = ledger.cash_balance(conn, funding_id)
        if needed > available + 1e-9:
            raise ledger.LedgerError(
                f"DCA needs ${needed:,.2f} from {funding_acct['name']} but only "
                f"${available:,.2f} is available. Deposit more cash or lower the amounts.")

    steps: list[dict] = []
    if dry_run:
        for a in allocs:
            price = None
            if a["symbol"] != ledger.CASH_SYMBOL:
                q = prices.get_quote(conn, a["symbol"])
                price = q.price if q else None
            steps.append({
                "account": a["account_name"], "symbol": a["symbol"],
                "amount": ledger.money(a["amount"]),
                "price": price,
                "quantity": ledger.qty(a["amount"] / price) if price else None,
                "action": "hold as cash" if a["symbol"] == ledger.CASH_SYMBOL else "buy",
            })
        return {"plan_id": plan_id, "period": period, "dry_run": True,
                "total": total, "steps": steps,
                "funding_account": row["funding_account_id"]}

    for a in allocs:
        amount = ledger.money(a["amount"])
        step = {"account": a["account_name"], "symbol": a["symbol"], "amount": amount}
        # 1. Get the money into the target account.
        if funding_id and a["account_id"] != funding_id:
            ledger.transfer(conn, funding_id, a["account_id"], amount,
                            note=f"DCA {period}: fund {a['account_name']}")
            step["funded_by"] = "transfer"
        elif not funding_id:
            ledger.deposit(conn, a["account_id"], amount,
                           note=f"DCA {period}: contribution to {a['account_name']}")
            step["funded_by"] = "deposit"
        else:
            step["funded_by"] = "already in funding account"

        # 2. Put it to work, unless the line is 'hold as cash'.
        if a["symbol"] == ledger.CASH_SYMBOL:
            step["action"] = "hold as cash"
        else:
            try:
                res = ledger.buy(conn, a["account_id"], a["symbol"], amount=amount,
                                 note=f"DCA {period}: buy {a['symbol']}")
                step.update({"action": "buy", "quantity": res["quantity"],
                             "price": res["price"], "cost": res["cost"]})
            except ledger.LedgerError as exc:
                # Money is already in the account; leave it as cash and report why.
                step.update({"action": "left as cash", "error": str(exc)})
        db.execute(conn, """
            INSERT INTO transactions (kind, account_id, symbol, amount, note)
            VALUES ('dca', ?, ?, ?, ?)
        """, (a["account_id"], a["symbol"], amount, f"DCA {period} -> {a['account_name']}"))
        conn.commit()
        steps.append(step)

    with db.tx(conn):
        db.execute(conn, """
            INSERT INTO dca_runs (plan_id, period, total_amount, detail) VALUES (?,?,?,?)
            ON CONFLICT(plan_id, period) DO UPDATE SET
                executed_at = datetime('now'),
                total_amount = excluded.total_amount,
                detail = excluded.detail
        """, (plan_id, period, total, json.dumps(steps)))
    portfolio.record_history(conn)
    log.info("DCA plan %s executed for %s (total %.2f)", plan_id, period, total)
    return {"plan_id": plan_id, "period": period, "total": total, "steps": steps,
            "skipped": False}


def run_due(conn, today: date | None = None) -> list[dict]:
    """Execute every plan whose scheduled day has arrived this month."""
    today = today or date.today()
    results = []
    for row in db.query(conn, "SELECT * FROM dca_plans WHERE enabled = 1"):
        already = db.one(conn, "SELECT 1 FROM dca_runs WHERE plan_id = ? AND period = ?",
                         (row["id"], period_of(today))) is not None
        if not is_due(row, already, today):
            continue
        try:
            results.append(run_plan(conn, row["id"], period_of(today)))
        except Exception as exc:
            log.warning("DCA plan %s failed: %s", row["id"], exc)
            results.append({"plan_id": row["id"], "period": period_of(today),
                            "error": str(exc), "skipped": True})
    return results


# --------------------------------------------------------------------------
# Background scheduler
# --------------------------------------------------------------------------

class Scheduler(threading.Thread):
    """Checks hourly for due plans and records a daily net-worth snapshot."""

    def __init__(self, db_path: str | None = None, interval: int = 3600):
        super().__init__(daemon=True, name="dca-scheduler")
        self.db_path = db_path
        self.interval = interval
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                conn = db.connect(self.db_path)
                for r in run_due(conn):
                    log.info("scheduler: %s", r)
                portfolio.record_history(conn)
            except Exception as exc:
                log.warning("scheduler tick failed: %s", exc)
            self._stop.wait(self.interval)

    def stop(self) -> None:
        self._stop.set()
