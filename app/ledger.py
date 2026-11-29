"""Account and holding mutations: deposits, transfers, buys, sells and edits.

Cash is stored as a holding with symbol 'USD' and asset_class 'cash', so every
operation in this module is ultimately a movement between holdings.  Each one
also writes a row to `transactions` so the history is auditable.
"""
from __future__ import annotations

import sqlite3

from . import db, prices

ACCOUNT_KINDS = ("cash", "brokerage", "retirement", "crypto")
ASSET_CLASSES = ("cash", "stock", "etf", "crypto", "manual")
CASH_SYMBOL = "USD"


class LedgerError(ValueError):
    """Raised for user-correctable problems (unknown account, no funds, ...)."""


def money(x: float) -> float:
    return round(float(x) + 0.0, 2)


def qty(x: float) -> float:
    return round(float(x) + 0.0, 8)


# --------------------------------------------------------------------------
# Accounts
# --------------------------------------------------------------------------

def create_account(conn, name: str, kind: str = "brokerage", currency: str = "USD",
                   institution: str = "") -> sqlite3.Row:
    name = (name or "").strip()
    if not name:
        raise LedgerError("Account name is required.")
    kind = (kind or "brokerage").strip().lower()
    if kind not in ACCOUNT_KINDS:
        raise LedgerError(f"Unknown account type '{kind}'. Use one of: {', '.join(ACCOUNT_KINDS)}.")
    if db.one(conn, "SELECT id FROM accounts WHERE name = ? COLLATE NOCASE", (name,)):
        raise LedgerError(f"An account named '{name}' already exists.")
    with db.tx(conn):
        cur = db.execute(conn,
            "INSERT INTO accounts (name, kind, currency, institution) VALUES (?,?,?,?)",
            (name, kind, currency.upper(), institution))
        account_id = cur.lastrowid
        # Every account carries a cash sleeve, even if it stays at zero.
        db.execute(conn, """
            INSERT INTO holdings (account_id, symbol, name, asset_class, quantity)
            VALUES (?,?,?,?,0)
        """, (account_id, CASH_SYMBOL, "Cash", "cash"))
    return get_account(conn, account_id)


def get_account(conn, ref) -> sqlite3.Row:
    """Look up an account by id, exact name, or unique case-insensitive prefix."""
    if ref is None or ref == "":
        raise LedgerError("No account specified.")
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        row = db.one(conn, "SELECT * FROM accounts WHERE id = ?", (int(ref),))
        if row:
            return row
        raise LedgerError(f"No account with id {ref}.")
    name = str(ref).strip()
    row = db.one(conn, "SELECT * FROM accounts WHERE name = ? COLLATE NOCASE", (name,))
    if row:
        return row
    matches = db.query(conn,
        "SELECT * FROM accounts WHERE name LIKE ? COLLATE NOCASE ORDER BY name", (f"%{name}%",))
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        names = ", ".join(m["name"] for m in matches)
        raise LedgerError(f"'{name}' matches several accounts: {names}. Be more specific.")
    raise LedgerError(f"No account matching '{name}'.")


def rename_account(conn, ref, new_name: str) -> sqlite3.Row:
    acct = get_account(conn, ref)
    new_name = (new_name or "").strip()
    if not new_name:
        raise LedgerError("New account name is required.")
    with db.tx(conn):
        db.execute(conn, "UPDATE accounts SET name = ? WHERE id = ?", (new_name, acct["id"]))
    return get_account(conn, acct["id"])


def delete_account(conn, ref) -> str:
    acct = get_account(conn, ref)
    with db.tx(conn):
        db.execute(conn, "DELETE FROM accounts WHERE id = ?", (acct["id"],))
    return acct["name"]


# --------------------------------------------------------------------------
# Holdings
# --------------------------------------------------------------------------

def get_holding(conn, account_id: int, symbol: str) -> sqlite3.Row | None:
    return db.one(conn,
        "SELECT * FROM holdings WHERE account_id = ? AND symbol = ? COLLATE NOCASE",
        (account_id, prices.normalize(symbol)))


def _upsert_holding(conn, account_id: int, symbol: str, dq: float, dcost: float,
                    asset_class: str | None = None, name: str | None = None,
                    manual_price: float | None = None) -> sqlite3.Row:
    """Apply a delta to a holding, creating it when absent."""
    symbol = prices.normalize(symbol)
    row = get_holding(conn, account_id, symbol)
    if row is None:
        db.execute(conn, """
            INSERT INTO holdings (account_id, symbol, name, asset_class, quantity, cost_basis, manual_price)
            VALUES (?,?,?,?,?,?,?)
        """, (account_id, symbol, name or "", asset_class or _guess_class(symbol),
              qty(dq), money(dcost), manual_price))
    else:
        new_q = qty(row["quantity"] + dq)
        if new_q < -1e-9:
            raise LedgerError(
                f"Not enough {symbol}: holding is {row['quantity']:g}, tried to remove {-dq:g}.")
        # Selling reduces cost basis proportionally; buying adds to it.
        if dq < 0 and row["quantity"] > 0:
            new_cost = money(row["cost_basis"] * (max(new_q, 0.0) / row["quantity"]))
        else:
            new_cost = money(row["cost_basis"] + dcost)
        db.execute(conn, """
            UPDATE holdings SET quantity = ?, cost_basis = ?,
                   name = CASE WHEN ? != '' THEN ? ELSE name END,
                   asset_class = COALESCE(?, asset_class),
                   manual_price = COALESCE(?, manual_price),
                   updated_at = datetime('now')
             WHERE id = ?
        """, (max(new_q, 0.0), new_cost, name or "", name or "", asset_class,
              manual_price, row["id"]))
    return get_holding(conn, account_id, symbol)


# Widely-held ETFs, so the allocation chart separates funds from single stocks.
COMMON_ETFS = {
    "VOO", "VTI", "VT", "VXUS", "VEA", "VWO", "VUG", "VTV", "VYM", "VIG", "VNQ",
    "BND", "BNDX", "AGG", "TLT", "IEF", "SHY", "LQD", "HYG", "TIP",
    "SPY", "IVV", "QQQ", "QQQM", "DIA", "IWM", "IJH", "IJR", "MDY",
    "SCHD", "SCHB", "SCHG", "SCHF", "SCHX", "SCHA", "DGRO", "SPHD", "JEPI", "JEPQ",
    "ARKK", "SOXX", "SMH", "XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLU",
    "GLD", "IAU", "SLV", "IBIT", "FBTC", "XEQT", "VEQT", "VGRO", "VFV", "XIC", "ZSP",
}


def _guess_class(symbol: str) -> str:
    s = prices.normalize(symbol)
    if s in ("USD", "CASH"):
        return "cash"
    if prices.is_crypto(s):
        return "crypto"
    if s in COMMON_ETFS:
        return "etf"
    return "stock"


def _log(conn, kind: str, account_id: int | None, symbol: str = "", quantity: float = 0,
         price: float = 0, amount: float = 0, note: str = "",
         to_account_id: int | None = None) -> None:
    db.execute(conn, """
        INSERT INTO transactions (kind, account_id, to_account_id, symbol, quantity, price, amount, note)
        VALUES (?,?,?,?,?,?,?,?)
    """, (kind, account_id, to_account_id, prices.normalize(symbol), qty(quantity),
          money(price), money(amount), note))


def cash_balance(conn, account_id: int) -> float:
    row = get_holding(conn, account_id, CASH_SYMBOL)
    return money(row["quantity"]) if row else 0.0


# --------------------------------------------------------------------------
# Cash operations
# --------------------------------------------------------------------------

def deposit(conn, account_ref, amount: float, note: str = "") -> dict:
    """External money entering an account (paycheck, cash top-up)."""
    acct = get_account(conn, account_ref)
    amount = money(amount)
    if amount <= 0:
        raise LedgerError("Deposit amount must be greater than zero.")
    with db.tx(conn):
        _upsert_holding(conn, acct["id"], CASH_SYMBOL, amount, amount, "cash", "Cash")
        _log(conn, "deposit", acct["id"], CASH_SYMBOL, amount, 1.0, amount,
             note or f"Deposit into {acct['name']}")
    return {"account": acct["name"], "amount": amount, "cash_balance": cash_balance(conn, acct["id"])}


def withdraw(conn, account_ref, amount: float, note: str = "") -> dict:
    acct = get_account(conn, account_ref)
    amount = money(amount)
    if amount <= 0:
        raise LedgerError("Withdrawal amount must be greater than zero.")
    available = cash_balance(conn, acct["id"])
    if amount > available + 1e-9:
        raise LedgerError(f"{acct['name']} has ${available:,.2f} in cash, cannot withdraw ${amount:,.2f}.")
    with db.tx(conn):
        _upsert_holding(conn, acct["id"], CASH_SYMBOL, -amount, -amount, "cash", "Cash")
        _log(conn, "withdraw", acct["id"], CASH_SYMBOL, -amount, 1.0, -amount,
             note or f"Withdrawal from {acct['name']}")
    return {"account": acct["name"], "amount": amount, "cash_balance": cash_balance(conn, acct["id"])}


def transfer(conn, from_ref, to_ref, amount: float, note: str = "") -> dict:
    """Move cash between two accounts (e.g. cash account -> brokerage)."""
    src = get_account(conn, from_ref)
    dst = get_account(conn, to_ref)
    if src["id"] == dst["id"]:
        raise LedgerError("Source and destination accounts must be different.")
    amount = money(amount)
    if amount <= 0:
        raise LedgerError("Transfer amount must be greater than zero.")
    available = cash_balance(conn, src["id"])
    if amount > available + 1e-9:
        raise LedgerError(
            f"{src['name']} only has ${available:,.2f} in cash, cannot transfer ${amount:,.2f}.")
    with db.tx(conn):
        _upsert_holding(conn, src["id"], CASH_SYMBOL, -amount, -amount, "cash", "Cash")
        _upsert_holding(conn, dst["id"], CASH_SYMBOL, amount, amount, "cash", "Cash")
        _log(conn, "transfer", src["id"], CASH_SYMBOL, amount, 1.0, -amount,
             note or f"Transfer {src['name']} -> {dst['name']}", to_account_id=dst["id"])
    return {
        "from": src["name"], "to": dst["name"], "amount": amount,
        "from_cash": cash_balance(conn, src["id"]),
        "to_cash": cash_balance(conn, dst["id"]),
    }


# --------------------------------------------------------------------------
# Asset operations
# --------------------------------------------------------------------------

def _resolve_price(conn, symbol: str, price: float | None) -> float:
    if price is not None and price > 0:
        return float(price)
    q = prices.get_quote(conn, symbol)
    if q is None or not q.price:
        raise LedgerError(
            f"Could not fetch a live price for {prices.normalize(symbol)}. "
            "Pass an explicit price, or add it as a manual asset.")
    return q.price


def buy(conn, account_ref, symbol: str, quantity: float | None = None,
        amount: float | None = None, price: float | None = None,
        note: str = "", use_cash: bool = True) -> dict:
    """Buy an asset inside an account, funded from that account's cash sleeve."""
    acct = get_account(conn, account_ref)
    symbol = prices.normalize(symbol)
    if symbol == CASH_SYMBOL:
        raise LedgerError("Use deposit or transfer to move cash.")
    if quantity is None and amount is None:
        raise LedgerError("Specify either a quantity or a dollar amount to buy.")
    unit = _resolve_price(conn, symbol, price)
    if quantity is None:
        quantity = qty(float(amount) / unit)
    cost = money(quantity * unit)
    if quantity <= 0:
        raise LedgerError("Buy quantity must be greater than zero.")

    if use_cash:
        available = cash_balance(conn, acct["id"])
        if cost > available + 1e-9:
            raise LedgerError(
                f"{acct['name']} has ${available:,.2f} in cash but the purchase costs "
                f"${cost:,.2f}. Deposit or transfer cash first.")
    with db.tx(conn):
        if use_cash:
            _upsert_holding(conn, acct["id"], CASH_SYMBOL, -cost, -cost, "cash", "Cash")
        _upsert_holding(conn, acct["id"], symbol, quantity, cost)
        _log(conn, "buy", acct["id"], symbol, quantity, unit, -cost if use_cash else 0,
             note or f"Buy {quantity:g} {symbol} @ {unit:,.2f}")
    return {"account": acct["name"], "symbol": symbol, "quantity": qty(quantity),
            "price": unit, "cost": cost, "cash_balance": cash_balance(conn, acct["id"])}


def sell(conn, account_ref, symbol: str, quantity: float | None = None,
         amount: float | None = None, price: float | None = None, note: str = "") -> dict:
    """Sell an asset; proceeds land in the same account's cash sleeve."""
    acct = get_account(conn, account_ref)
    symbol = prices.normalize(symbol)
    holding = get_holding(conn, acct["id"], symbol)
    if holding is None or holding["quantity"] <= 0:
        raise LedgerError(f"{acct['name']} does not hold any {symbol}.")
    unit = _resolve_price(conn, symbol, price) if holding["asset_class"] != "manual" \
        else float(holding["manual_price"] or price or 0)
    if quantity is None:
        quantity = qty(float(amount) / unit) if amount is not None else holding["quantity"]
    quantity = qty(min(quantity, holding["quantity"]))
    if quantity <= 0:
        raise LedgerError("Sell quantity must be greater than zero.")
    proceeds = money(quantity * unit)
    with db.tx(conn):
        _upsert_holding(conn, acct["id"], symbol, -quantity, 0)
        _upsert_holding(conn, acct["id"], CASH_SYMBOL, proceeds, proceeds, "cash", "Cash")
        _log(conn, "sell", acct["id"], symbol, -quantity, unit, proceeds,
             note or f"Sell {quantity:g} {symbol} @ {unit:,.2f}")
    return {"account": acct["name"], "symbol": symbol, "quantity": qty(quantity),
            "price": unit, "proceeds": proceeds, "cash_balance": cash_balance(conn, acct["id"])}


def add_holding(conn, account_ref, symbol: str, quantity: float, cost_basis: float | None = None,
                asset_class: str | None = None, name: str | None = None,
                manual_price: float | None = None, note: str = "") -> dict:
    """Record an asset the user already owns, without spending account cash."""
    acct = get_account(conn, account_ref)
    symbol = prices.normalize(symbol)
    quantity = qty(quantity)
    if quantity <= 0:
        raise LedgerError("Quantity must be greater than zero.")
    asset_class = (asset_class or _guess_class(symbol)).lower()
    if asset_class not in ASSET_CLASSES:
        raise LedgerError(f"Unknown asset class '{asset_class}'.")
    if cost_basis is None:
        if asset_class == "manual":
            cost_basis = money((manual_price or 0) * quantity)
        else:
            try:
                cost_basis = money(_resolve_price(conn, symbol, None) * quantity)
            except LedgerError:
                cost_basis = 0.0
    with db.tx(conn):
        _upsert_holding(conn, acct["id"], symbol, quantity, money(cost_basis),
                        asset_class, name, manual_price)
        _log(conn, "adjust", acct["id"], symbol, quantity,
             money(cost_basis / quantity) if quantity else 0, 0,
             note or f"Added {quantity:g} {symbol} to {acct['name']}")
    return {"account": acct["name"], "symbol": symbol, "quantity": quantity,
            "cost_basis": money(cost_basis)}


def set_holding(conn, account_ref, symbol: str, quantity: float | None = None,
                cost_basis: float | None = None, manual_price: float | None = None,
                name: str | None = None, asset_class: str | None = None) -> dict:
    """Overwrite a holding's fields (the 'edit' path)."""
    acct = get_account(conn, account_ref)
    symbol = prices.normalize(symbol)
    row = get_holding(conn, acct["id"], symbol)
    if row is None:
        if quantity is None:
            raise LedgerError(f"{acct['name']} has no {symbol} holding to edit.")
        return add_holding(conn, acct["id"], symbol, quantity, cost_basis,
                           asset_class, name, manual_price)
    if quantity is not None and quantity < 0:
        raise LedgerError("Quantity cannot be negative.")
    with db.tx(conn):
        db.execute(conn, """
            UPDATE holdings
               SET quantity     = COALESCE(?, quantity),
                   cost_basis   = COALESCE(?, cost_basis),
                   manual_price = COALESCE(?, manual_price),
                   name         = COALESCE(?, name),
                   asset_class  = COALESCE(?, asset_class),
                   updated_at   = datetime('now')
             WHERE id = ?
        """, (qty(quantity) if quantity is not None else None,
              money(cost_basis) if cost_basis is not None else None,
              manual_price, name, asset_class, row["id"]))
        _log(conn, "adjust", acct["id"], symbol,
             qty(quantity) if quantity is not None else row["quantity"], 0, 0,
             f"Edited {symbol} in {acct['name']}")
    updated = get_holding(conn, acct["id"], symbol)
    return {"account": acct["name"], "symbol": symbol, "quantity": updated["quantity"],
            "cost_basis": updated["cost_basis"], "manual_price": updated["manual_price"]}


def remove_holding(conn, account_ref, symbol: str) -> dict:
    acct = get_account(conn, account_ref)
    symbol = prices.normalize(symbol)
    if symbol == CASH_SYMBOL:
        raise LedgerError("The cash sleeve cannot be deleted; set its quantity to 0 instead.")
    row = get_holding(conn, acct["id"], symbol)
    if row is None:
        raise LedgerError(f"{acct['name']} has no {symbol} holding.")
    with db.tx(conn):
        db.execute(conn, "DELETE FROM holdings WHERE id = ?", (row["id"],))
        _log(conn, "adjust", acct["id"], symbol, -row["quantity"], 0, 0,
             f"Removed {symbol} from {acct['name']}")
    return {"account": acct["name"], "symbol": symbol, "removed_quantity": row["quantity"]}
