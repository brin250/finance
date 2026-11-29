import pytest

from app import ledger, prices


def test_new_account_starts_with_zero_cash_sleeve(conn):
    acct = ledger.create_account(conn, "Savings", "cash")
    assert ledger.cash_balance(conn, acct["id"]) == 0.0
    assert ledger.get_holding(conn, acct["id"], "USD") is not None


def test_duplicate_account_name_rejected(conn):
    ledger.create_account(conn, "Savings", "cash")
    with pytest.raises(ledger.LedgerError, match="already exists"):
        ledger.create_account(conn, "savings", "cash")


def test_account_lookup_is_fuzzy(portfolio_conn):
    conn = portfolio_conn
    assert ledger.get_account(conn, "chequ")["name"] == "Chequing"
    assert ledger.get_account(conn, "Chequing")["name"] == "Chequing"
    with pytest.raises(ledger.LedgerError, match="No account matching"):
        ledger.get_account(conn, "nowhere")


def test_deposit_and_withdraw(portfolio_conn):
    conn = portfolio_conn
    assert ledger.cash_balance(conn, ledger.get_account(conn, "Chequing")["id"]) == 10_000
    ledger.withdraw(conn, "Chequing", 2_500)
    assert ledger.cash_balance(conn, ledger.get_account(conn, "Chequing")["id"]) == 7_500


def test_withdraw_beyond_balance_is_refused(portfolio_conn):
    with pytest.raises(ledger.LedgerError, match="cannot withdraw"):
        ledger.withdraw(portfolio_conn, "Chequing", 99_999)


def test_transfer_moves_cash_between_accounts(portfolio_conn):
    conn = portfolio_conn
    res = ledger.transfer(conn, "Chequing", "Brokerage", 4_000)
    assert res["from_cash"] == 6_000
    assert res["to_cash"] == 4_000


def test_transfer_requires_sufficient_funds(portfolio_conn):
    with pytest.raises(ledger.LedgerError, match="only has"):
        ledger.transfer(portfolio_conn, "Chequing", "Brokerage", 50_000)


def test_transfer_to_same_account_rejected(portfolio_conn):
    with pytest.raises(ledger.LedgerError, match="must be different"):
        ledger.transfer(portfolio_conn, "Chequing", "Chequing", 10)


def test_buy_spends_account_cash(portfolio_conn):
    conn = portfolio_conn
    ledger.transfer(conn, "Chequing", "Brokerage", 5_000)
    brokerage = ledger.get_account(conn, "Brokerage")["id"]
    res = ledger.buy(conn, brokerage, "VOO", amount=2_000)
    assert res["cost"] == pytest.approx(2_000, abs=1.0)
    assert ledger.cash_balance(conn, brokerage) == pytest.approx(3_000, abs=1.0)
    assert ledger.get_holding(conn, brokerage, "VOO")["quantity"] > 0


def test_buy_without_cash_is_refused(portfolio_conn):
    brokerage = ledger.get_account(portfolio_conn, "Brokerage")["id"]
    with pytest.raises(ledger.LedgerError, match="cash"):
        ledger.buy(portfolio_conn, brokerage, "VOO", amount=1_000)


def test_sell_returns_proceeds_to_cash(portfolio_conn):
    conn = portfolio_conn
    ledger.transfer(conn, "Chequing", "Brokerage", 5_000)
    brokerage = ledger.get_account(conn, "Brokerage")["id"]
    bought = ledger.buy(conn, brokerage, "AAPL", amount=3_000)
    cash_before = ledger.cash_balance(conn, brokerage)
    sold = ledger.sell(conn, brokerage, "AAPL", quantity=bought["quantity"])
    assert sold["proceeds"] > 0
    assert ledger.cash_balance(conn, brokerage) > cash_before
    assert ledger.get_holding(conn, brokerage, "AAPL")["quantity"] == 0


def test_sell_more_than_held_is_capped(portfolio_conn):
    conn = portfolio_conn
    brokerage = ledger.get_account(conn, "Brokerage")["id"]
    ledger.add_holding(conn, brokerage, "NVDA", 5)
    sold = ledger.sell(conn, brokerage, "NVDA", quantity=500)
    assert sold["quantity"] == 5


def test_add_holding_does_not_touch_cash(portfolio_conn):
    conn = portfolio_conn
    brokerage = ledger.get_account(conn, "Brokerage")["id"]
    ledger.add_holding(conn, brokerage, "MSFT", 12)
    assert ledger.cash_balance(conn, brokerage) == 0.0
    assert ledger.get_holding(conn, brokerage, "MSFT")["quantity"] == 12


def test_manual_asset_uses_manual_price(portfolio_conn):
    conn = portfolio_conn
    brokerage = ledger.get_account(conn, "Brokerage")["id"]
    ledger.add_holding(conn, brokerage, "HOUSE", 1, asset_class="manual", manual_price=650_000)
    holding = ledger.get_holding(conn, brokerage, "HOUSE")
    price, source, _ = prices.price_for_holding(conn, holding, {})
    assert price == 650_000 and source == "manual"


def test_selling_reduces_cost_basis_proportionally(portfolio_conn):
    conn = portfolio_conn
    brokerage = ledger.get_account(conn, "Brokerage")["id"]
    ledger.add_holding(conn, brokerage, "TSLA", 10, cost_basis=1_000)
    ledger.sell(conn, brokerage, "TSLA", quantity=4)
    holding = ledger.get_holding(conn, brokerage, "TSLA")
    assert holding["quantity"] == 6
    assert holding["cost_basis"] == pytest.approx(600, abs=0.01)


def test_cash_sleeve_cannot_be_deleted(portfolio_conn):
    with pytest.raises(ledger.LedgerError, match="cannot be deleted"):
        ledger.remove_holding(portfolio_conn, "Chequing", "USD")
