"""Starter portfolio so a fresh install has something to look at."""
from __future__ import annotations

from . import db, dca, ledger

DEMO_ACCOUNTS = [
    ("Chequing", "cash", "Main bank"),
    ("High-Interest Savings", "cash", "Main bank"),
    ("Brokerage", "brokerage", "Wealthsimple"),
    ("TFSA", "retirement", "Questrade"),
    ("Crypto Wallet", "crypto", "Coinbase"),
]

DEMO_HOLDINGS = [
    ("Chequing", "USD", 8500, None),
    ("High-Interest Savings", "USD", 24000, None),
    ("Brokerage", "USD", 2500, None),
    ("Brokerage", "VOO", 42, None),
    ("Brokerage", "AAPL", 60, None),
    ("Brokerage", "NVDA", 25, None),
    ("TFSA", "USD", 1200, None),
    ("TFSA", "VTI", 85, None),
    ("TFSA", "SCHD", 140, None),
    ("Crypto Wallet", "BTC", 0.35, None),
    ("Crypto Wallet", "ETH", 4.2, None),
]


def seed_demo(conn) -> dict:
    if db.one(conn, "SELECT id FROM accounts LIMIT 1"):
        return {"seeded": False, "reason": "Database already has accounts."}

    for name, kind, institution in DEMO_ACCOUNTS:
        ledger.create_account(conn, name, kind, "USD", institution)

    for account, symbol, quantity, manual_price in DEMO_HOLDINGS:
        if symbol == ledger.CASH_SYMBOL:
            ledger.deposit(conn, account, quantity, note="Opening balance")
        else:
            ledger.add_holding(conn, account, symbol, quantity,
                               manual_price=manual_price, note="Opening position")

    savings = ledger.get_account(conn, "High-Interest Savings")
    plan = dca.create_plan(conn, "Monthly DCA", day_of_month=1,
                           funding_account_ref=savings["id"])
    for account, symbol, amount in [
        ("Brokerage", "VOO", 500),
        ("Brokerage", "AAPL", 200),
        ("TFSA", "VTI", 300),
        ("Crypto Wallet", "BTC", 150),
        ("High-Interest Savings", "USD", 250),
    ]:
        dca.set_allocation(conn, plan["id"], account, symbol, amount)

    return {"seeded": True, "accounts": len(DEMO_ACCOUNTS),
            "holdings": len(DEMO_HOLDINGS), "dca_plan_id": plan["id"]}
