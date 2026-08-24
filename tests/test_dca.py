import pytest

from app import dca, ledger, portfolio


@pytest.fixture()
def plan_conn(portfolio_conn):
    conn = portfolio_conn
    funding = ledger.get_account(conn, "Chequing")["id"]
    plan = dca.create_plan(conn, "Monthly DCA", day_of_month=1, funding_account_ref=funding)
    dca.set_allocation(conn, plan["id"], "Brokerage", "VOO", 500)
    dca.set_allocation(conn, plan["id"], "Brokerage", "USD", 100)
    return conn, plan["id"]


def test_plan_totals_reflect_allocations(plan_conn):
    conn, plan_id = plan_conn
    assert dca.get_plan(conn, plan_id)["monthly_total"] == 600


def test_editing_an_allocation_updates_the_total(plan_conn):
    conn, plan_id = plan_conn
    dca.set_allocation(conn, plan_id, "Brokerage", "VOO", 900)
    plan = dca.get_plan(conn, plan_id)
    assert plan["monthly_total"] == 1_000
    assert len(plan["allocations"]) == 2  # edited in place, not duplicated


def test_run_transfers_funds_and_buys(plan_conn):
    conn, plan_id = plan_conn
    chequing_before = ledger.cash_balance(conn, ledger.get_account(conn, "Chequing")["id"])
    result = dca.run_plan(conn, plan_id)

    assert result["total"] == 600
    brokerage = ledger.get_account(conn, "Brokerage")["id"]
    assert ledger.get_holding(conn, brokerage, "VOO")["quantity"] > 0
    # 100 of the 600 was told to stay as cash inside the brokerage.
    assert ledger.cash_balance(conn, brokerage) == pytest.approx(100, abs=1.0)
    assert ledger.cash_balance(conn, ledger.get_account(conn, "Chequing")["id"]) \
        == pytest.approx(chequing_before - 600, abs=0.01)


def test_run_is_idempotent_within_a_month(plan_conn):
    conn, plan_id = plan_conn
    dca.run_plan(conn, plan_id)
    again = dca.run_plan(conn, plan_id)
    assert again["skipped"] is True and "Already executed" in again["reason"]


def test_force_rerun_is_allowed(plan_conn):
    conn, plan_id = plan_conn
    dca.run_plan(conn, plan_id)
    forced = dca.run_plan(conn, plan_id, force=True)
    assert forced["skipped"] is False


def test_run_refuses_when_funding_account_is_short(plan_conn):
    conn, plan_id = plan_conn
    dca.set_allocation(conn, plan_id, "Brokerage", "VOO", 500_000)
    with pytest.raises(ledger.LedgerError, match="only"):
        dca.run_plan(conn, plan_id)
    # Nothing was moved.
    assert ledger.cash_balance(conn, ledger.get_account(conn, "Chequing")["id"]) == 10_000


def test_dry_run_changes_nothing(plan_conn):
    conn, plan_id = plan_conn
    before = portfolio.snapshot(conn)["net_worth"]
    preview = dca.run_plan(conn, plan_id, dry_run=True)
    assert preview["dry_run"] is True and preview["total"] == 600
    assert len(preview["steps"]) == 2
    assert portfolio.snapshot(conn)["net_worth"] == pytest.approx(before, abs=0.02)


def test_plan_without_funding_account_deposits_new_money(portfolio_conn):
    conn = portfolio_conn
    plan = dca.create_plan(conn, "External DCA", day_of_month=1)
    dca.set_allocation(conn, plan["id"], "Brokerage", "VTI", 400)
    before = portfolio.snapshot(conn)["net_worth"]
    dca.run_plan(conn, plan["id"])
    assert portfolio.snapshot(conn)["net_worth"] == pytest.approx(before + 400, rel=0.01)


def test_run_due_only_fires_enabled_plans(plan_conn):
    conn, plan_id = plan_conn
    dca.update_plan(conn, plan_id, enabled=False)
    assert dca.run_due(conn) == []
    dca.update_plan(conn, plan_id, enabled=True)
    assert len(dca.run_due(conn)) == 1


def test_disabled_allocation_is_skipped(plan_conn):
    conn, plan_id = plan_conn
    alloc = dca.get_plan(conn, plan_id)["allocations"][0]
    dca.set_allocation(conn, plan_id, alloc["account_id"], alloc["symbol"], alloc["amount"],
                       enabled=False, allocation_id=alloc["id"])
    assert dca.get_plan(conn, plan_id)["monthly_total"] < 600
