import pytest

from app import agent, dca, ledger, portfolio


@pytest.fixture()
def agent_conn(conn):
    ledger.create_account(conn, "Chequing", "cash")
    ledger.create_account(conn, "Brokerage", "brokerage")
    ledger.create_account(conn, "Crypto Wallet", "crypto")
    ledger.deposit(conn, "Chequing", 20_000)
    ledger.transfer(conn, "Chequing", "Brokerage", 8_000)
    ledger.add_holding(conn, "Brokerage", "AAPL", 50)
    return conn


def plan_for(conn, text):
    return agent.parse(conn, text)


def only_action(conn, text):
    plan = plan_for(conn, text)
    assert plan.errors == [], plan.errors
    assert len(plan.actions) == 1, [a.action for a in plan.actions]
    return plan.actions[0]


# ---------------------------------------------------------------- parsing

def test_parses_dollar_buy(agent_conn):
    a = only_action(agent_conn, "buy $500 of VOO in Brokerage")
    assert a.action == "buy"
    assert a.params["symbol"] == "VOO"
    assert a.params["amount"] == 500
    assert a.params["account_id"] == ledger.get_account(agent_conn, "Brokerage")["id"]


def test_parses_share_count_buy(agent_conn):
    a = only_action(agent_conn, "buy 3 shares of NVDA in Brokerage")
    assert a.action == "buy" and a.params["symbol"] == "NVDA" and a.params["quantity"] == 3


def test_parses_k_suffix_amount(agent_conn):
    a = only_action(agent_conn, "buy $2.5k of VTI in Brokerage")
    assert a.params["amount"] == 2500


def test_parses_sell_all(agent_conn):
    a = only_action(agent_conn, "sell all my AAPL in Brokerage")
    assert a.action == "sell" and a.params.get("all") is True


def test_parses_transfer_direction(agent_conn):
    a = only_action(agent_conn, "transfer $2,000 from Chequing to Brokerage")
    assert a.action == "transfer"
    assert a.params["amount"] == 2000
    assert a.params["from_id"] == ledger.get_account(agent_conn, "Chequing")["id"]
    assert a.params["to_id"] == ledger.get_account(agent_conn, "Brokerage")["id"]


def test_parses_reversed_transfer_phrasing(agent_conn):
    a = only_action(agent_conn, "move $1,000 into Brokerage from Chequing")
    assert a.params["from_id"] == ledger.get_account(agent_conn, "Chequing")["id"]
    assert a.params["to_id"] == ledger.get_account(agent_conn, "Brokerage")["id"]


def test_parses_deposit(agent_conn):
    a = only_action(agent_conn, "deposit $3,000 into Chequing")
    assert a.action == "deposit" and a.params["amount"] == 3000


def test_parses_withdraw(agent_conn):
    a = only_action(agent_conn, "withdraw $250 from Chequing")
    assert a.action == "withdraw" and a.params["amount"] == 250


def test_parses_add_of_existing_asset(agent_conn):
    a = only_action(agent_conn, "add 0.25 BTC to Crypto Wallet")
    assert a.action == "add_holding"
    assert a.params["symbol"] == "BTC" and a.params["quantity"] == 0.25
    assert a.params["account_id"] == ledger.get_account(agent_conn, "Crypto Wallet")["id"]


def test_parses_edit_quantity(agent_conn):
    a = only_action(agent_conn, "set my AAPL in Brokerage to 75")
    assert a.action == "set_holding" and a.params["quantity"] == 75


def test_parses_remove(agent_conn):
    a = only_action(agent_conn, "remove AAPL from Brokerage")
    assert a.action == "remove_holding" and a.params["symbol"] == "AAPL"


def test_parses_create_account(agent_conn):
    a = only_action(agent_conn, "create a retirement account called Roth IRA")
    assert a.action == "create_account"
    assert a.params["name"] == "Roth IRA" and a.params["kind"] == "retirement"


def test_price_question_returns_an_answer_not_an_action(agent_conn):
    plan = plan_for(agent_conn, "what is NVDA worth")
    assert plan.actions == []
    assert plan.answers and "NVDA" in plan.answers[0]


def test_net_worth_question_lists_accounts(agent_conn):
    plan = plan_for(agent_conn, "what is my net worth")
    assert plan.actions == []
    assert "Net worth" in plan.answers[0] and "Brokerage" in plan.answers[0]


def test_multi_command_input(agent_conn):
    plan = plan_for(agent_conn,
                    "deposit $1,000 into Chequing then buy $500 of VOO in Brokerage")
    assert [a.action for a in plan.actions] == ["deposit", "buy"]


def test_dca_amount_change_is_parsed(agent_conn):
    a = only_action(agent_conn, "set DCA for Brokerage VOO to $400")
    assert a.action == "set_dca" and a.params["amount"] == 400 and a.params["symbol"] == "VOO"


def test_run_dca_is_parsed(agent_conn):
    a = only_action(agent_conn, "run my dca now")
    assert a.action == "run_dca"


def test_refresh_is_parsed(agent_conn):
    a = only_action(agent_conn, "refresh prices")
    assert a.action == "refresh_prices"


def test_unknown_input_explains_itself(agent_conn):
    plan = plan_for(agent_conn, "sing me a song")
    assert plan.actions == [] and plan.errors


def test_missing_account_is_reported(agent_conn):
    plan = plan_for(agent_conn, "buy $500 of VOO in Nonexistent")
    assert plan.actions == [] and plan.errors


# -------------------------------------------------------------- execution

def test_execute_runs_a_buy(agent_conn):
    plan = plan_for(agent_conn, "buy $1,000 of VOO in Brokerage")
    res = agent.execute(agent_conn, [a.to_dict() for a in plan.actions])
    assert res["ok"] is True
    brokerage = ledger.get_account(agent_conn, "Brokerage")["id"]
    assert ledger.get_holding(agent_conn, brokerage, "VOO")["quantity"] > 0


def test_execute_reports_failure_without_partial_damage(agent_conn):
    plan = plan_for(agent_conn, "buy $999,999 of VOO in Brokerage")
    before = portfolio.snapshot(agent_conn)["net_worth"]
    res = agent.execute(agent_conn, [a.to_dict() for a in plan.actions])
    assert res["ok"] is False
    assert "cash" in res["results"][0]["error"]
    assert portfolio.snapshot(agent_conn)["net_worth"] == pytest.approx(before, abs=0.02)


def test_execute_stops_at_first_failure(agent_conn):
    actions = [
        {"action": "deposit", "params": {"account_id": ledger.get_account(agent_conn, "Chequing")["id"], "amount": 100}},
        {"action": "transfer", "params": {"from_id": 1, "to_id": 1, "amount": 5}},
        {"action": "deposit", "params": {"account_id": ledger.get_account(agent_conn, "Chequing")["id"], "amount": 100}},
    ]
    res = agent.execute(agent_conn, actions)
    assert [r["ok"] for r in res["results"]] == [True, False]


def test_execute_set_dca_creates_a_plan_when_missing(agent_conn):
    plan = plan_for(agent_conn, "set DCA for Brokerage VOO to $250")
    agent.execute(agent_conn, [a.to_dict() for a in plan.actions])
    plans = dca.list_plans(agent_conn)
    assert plans and plans[0]["monthly_total"] == 250
