import os
import sys
import tempfile

import pytest

os.environ.setdefault("FINANCE_PRICES", "mock")
os.environ.setdefault("FINANCE_SCHEDULER", "0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db, ledger, prices  # noqa: E402

prices.MODE = "mock"


@pytest.fixture()
def conn():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db.reset_connection()
    connection = db.connect(path)
    yield connection
    db.reset_connection()
    os.unlink(path)


@pytest.fixture()
def portfolio_conn(conn):
    """Two accounts: a funded cash account and an empty brokerage."""
    ledger.create_account(conn, "Chequing", "cash")
    ledger.create_account(conn, "Brokerage", "brokerage")
    ledger.deposit(conn, "Chequing", 10_000)
    return conn
