import os
import tempfile

import pytest
from fastapi.testclient import TestClient

from app import db, main


@pytest.fixture()
def client(monkeypatch):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    monkeypatch.setattr(db, "DEFAULT_DB_PATH", path)
    db.reset_connection()
    with TestClient(main.app) as c:
        yield c
    db.reset_connection()
    os.unlink(path)


@pytest.fixture()
def seeded(client):
    assert client.post("/api/seed").json()["seeded"] is True
    return client


def test_dashboard_is_empty_before_seeding(client):
    d = client.get("/api/dashboard").json()
    assert d["net_worth"] == 0 and d["accounts"] == []


def test_seed_creates_a_full_portfolio(seeded):
    d = seeded.get("/api/dashboard").json()
    assert len(d["accounts"]) == 5
    assert d["net_worth"] > 0
    assert d["dca_plans"][0]["monthly_total"] == 1_400
    names = {a["name"] for a in d["accounts"]}
    assert {"Chequing", "Brokerage", "TFSA", "Crypto Wallet"} <= names


def test_seed_is_not_applied_twice(seeded):
    assert seeded.post("/api/seed").json()["seeded"] is False


def test_net_worth_equals_sum_of_account_totals(seeded):
    d = seeded.get("/api/dashboard").json()
    assert d["net_worth"] == pytest.approx(
        sum(a["total_value"] for a in d["accounts"]), abs=0.02)


def test_deposit_then_transfer_moves_money(seeded):
    accounts = {a["name"]: a["id"] for a in seeded.get("/api/accounts").json()}
    seeded.post("/api/cash/deposit",
                json={"account_id": accounts["Chequing"], "amount": 1_000})
    res = seeded.post("/api/cash/transfer", json={
        "from_id": accounts["Chequing"], "to_id": accounts["Brokerage"], "amount": 2_500})
    assert res.status_code == 200
    assert res.json()["to_cash"] == 5_000  # 2500 seeded + 2500 transferred


def test_transfer_over_balance_returns_400(seeded):
    accounts = {a["name"]: a["id"] for a in seeded.get("/api/accounts").json()}
    res = seeded.post("/api/cash/transfer", json={
        "from_id": accounts["Brokerage"], "to_id": accounts["TFSA"], "amount": 10_000_000})
    assert res.status_code == 400 and "cannot transfer" in res.json()["detail"]


def test_buy_and_sell_round_trip(seeded):
    accounts = {a["name"]: a["id"] for a in seeded.get("/api/accounts").json()}
    buy = seeded.post("/api/trade/buy", json={
        "account_id": accounts["Brokerage"], "symbol": "MSFT", "amount": 1_000}).json()
    assert buy["quantity"] > 0
    sell = seeded.post("/api/trade/sell", json={
        "account_id": accounts["Brokerage"], "symbol": "MSFT",
        "quantity": buy["quantity"]}).json()
    assert sell["proceeds"] == pytest.approx(buy["cost"], rel=0.01)


def test_quote_endpoint(seeded):
    q = seeded.get("/api/quote/AAPL").json()
    assert q["symbol"] == "AAPL" and q["price"] > 0


def test_agent_preview_then_execute(seeded):
    plan = seeded.post("/api/agent",
                       json={"text": "buy $600 of VOO in Brokerage"}).json()
    assert plan["needs_confirmation"] is True
    assert plan["actions"][0]["action"] == "buy"

    before = seeded.get("/api/dashboard").json()
    res = seeded.post("/api/agent/execute", json={"actions": plan["actions"]}).json()
    assert res["ok"] is True

    after = seeded.get("/api/dashboard").json()
    # A buy moves money between sleeves; net worth is unchanged.
    assert after["net_worth"] == pytest.approx(before["net_worth"], rel=0.01)
    brokerage = next(a for a in after["accounts"] if a["name"] == "Brokerage")
    voo = next(h for h in brokerage["holdings"] if h["symbol"] == "VOO")
    assert voo["quantity"] > 42  # seeded position grew


def test_agent_answers_a_question_without_actions(seeded):
    plan = seeded.post("/api/agent", json={"text": "what is my net worth"}).json()
    assert plan["actions"] == [] and plan["answers"]


def test_dca_dry_run_then_real_run(seeded):
    plan_id = seeded.get("/api/dca/plans").json()[0]["id"]
    preview = seeded.post(f"/api/dca/plans/{plan_id}/run?dry_run=true").json()
    assert preview["total"] == 1_400 and len(preview["steps"]) == 5

    run = seeded.post(f"/api/dca/plans/{plan_id}/run").json()
    assert run["skipped"] is False and run["total"] == 1_400
    assert seeded.post(f"/api/dca/plans/{plan_id}/run").json()["skipped"] is True


def test_dca_allocation_can_be_edited(seeded):
    plans = seeded.get("/api/dca/plans").json()
    plan_id, alloc = plans[0]["id"], plans[0]["allocations"][0]
    seeded.post(f"/api/dca/plans/{plan_id}/allocations", json={
        "allocation_id": alloc["id"], "account_id": alloc["account_id"],
        "symbol": alloc["symbol"], "amount": 1_000})
    updated = seeded.get("/api/dca/plans").json()[0]
    assert updated["monthly_total"] == 1_400 - alloc["amount"] + 1_000


def test_holding_edit_and_delete(seeded):
    d = seeded.get("/api/dashboard").json()
    brokerage = next(a for a in d["accounts"] if a["name"] == "Brokerage")
    aapl = next(h for h in brokerage["holdings"] if h["symbol"] == "AAPL")

    patched = seeded.patch(f"/api/holdings/{aapl['id']}", json={"quantity": 100}).json()
    assert patched["quantity"] == 100
    assert seeded.delete(f"/api/holdings/{aapl['id']}").status_code == 200

    after = seeded.get("/api/dashboard").json()
    brokerage = next(a for a in after["accounts"] if a["name"] == "Brokerage")
    assert "AAPL" not in [h["symbol"] for h in brokerage["holdings"]]


def test_account_lifecycle(client):
    created = client.post("/api/accounts",
                          json={"name": "Side Fund", "kind": "brokerage"}).json()
    assert client.post("/api/accounts",
                       json={"name": "Side Fund"}).status_code == 400
    renamed = client.patch(f"/api/accounts/{created['id']}",
                           json={"name": "Growth Fund"}).json()
    assert renamed["name"] == "Growth Fund"
    assert client.delete(f"/api/accounts/{created['id']}").status_code == 200
    assert client.get("/api/accounts").json() == []


def test_index_page_is_served(client):
    res = client.get("/")
    assert res.status_code == 200 and "Finance Tracker" in res.text
