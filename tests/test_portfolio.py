import pytest

from app import ledger, portfolio


def test_snapshot_totals_match_sum_of_accounts(portfolio_conn):
    conn = portfolio_conn
    ledger.transfer(conn, "Chequing", "Brokerage", 5_000)
    brokerage = ledger.get_account(conn, "Brokerage")["id"]
    ledger.buy(conn, brokerage, "VOO", amount=3_000)

    snap = portfolio.snapshot(conn)
    assert snap["net_worth"] == pytest.approx(
        sum(a["total_value"] for a in snap["accounts"]), abs=0.02)
    assert snap["net_worth"] == pytest.approx(10_000, rel=0.001)


def test_account_totals_split_cash_and_invested(portfolio_conn):
    conn = portfolio_conn
    ledger.transfer(conn, "Chequing", "Brokerage", 6_000)
    brokerage_id = ledger.get_account(conn, "Brokerage")["id"]
    ledger.buy(conn, brokerage_id, "AAPL", amount=4_000)

    snap = portfolio.snapshot(conn)
    brokerage = next(a for a in snap["accounts"] if a["name"] == "Brokerage")
    assert brokerage["cash"] == pytest.approx(2_000, abs=1.0)
    assert brokerage["invested"] == pytest.approx(4_000, rel=0.01)
    assert brokerage["total_value"] == pytest.approx(
        brokerage["cash"] + brokerage["invested"], abs=0.02)


def test_weights_sum_to_one_hundred(portfolio_conn):
    conn = portfolio_conn
    ledger.transfer(conn, "Chequing", "Brokerage", 5_000)
    snap = portfolio.snapshot(conn)
    assert sum(a["weight_pct"] for a in snap["accounts"]) == pytest.approx(100.0, abs=0.1)


def test_allocation_buckets_by_asset_class(portfolio_conn):
    conn = portfolio_conn
    brokerage = ledger.get_account(conn, "Brokerage")["id"]
    ledger.add_holding(conn, brokerage, "BTC", 1.0)
    snap = portfolio.snapshot(conn)
    labels = {a["label"] for a in snap["allocation"]}
    assert "cash" in labels and "crypto" in labels


def test_zero_quantity_positions_are_hidden_but_cash_stays(portfolio_conn):
    conn = portfolio_conn
    brokerage = ledger.get_account(conn, "Brokerage")["id"]
    ledger.add_holding(conn, brokerage, "NVDA", 3)
    ledger.sell(conn, brokerage, "NVDA", quantity=3)
    snap = portfolio.snapshot(conn)
    acct = next(a for a in snap["accounts"] if a["name"] == "Brokerage")
    symbols = [h["symbol"] for h in acct["holdings"]]
    assert "NVDA" not in symbols and "USD" in symbols


def test_history_is_recorded(portfolio_conn):
    total = portfolio.record_history(portfolio_conn)
    hist = portfolio.history(portfolio_conn)
    assert hist and hist[-1]["total"] == total


def test_transactions_are_logged(portfolio_conn):
    conn = portfolio_conn
    ledger.transfer(conn, "Chequing", "Brokerage", 1_000)
    kinds = [t["kind"] for t in portfolio.transactions(conn)]
    assert "transfer" in kinds and "deposit" in kinds
