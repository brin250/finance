"""Valuation: turns accounts + holdings + live quotes into dashboard numbers."""
from __future__ import annotations

from datetime import date

from . import db, ledger, prices


def _holding_view(row, price: float, source: str, change_pct: float) -> dict:
    quantity = float(row["quantity"])
    value = ledger.money(quantity * price)
    cost = ledger.money(row["cost_basis"])
    prev_value = value / (1 + change_pct / 100.0) if change_pct else value
    return {
        "id": row["id"],
        "symbol": row["symbol"],
        "name": row["name"] or row["symbol"],
        "asset_class": row["asset_class"],
        "quantity": quantity,
        "price": round(price, 6),
        "price_source": source,
        "value": value,
        "cost_basis": cost,
        "gain": ledger.money(value - cost),
        "gain_pct": round((value - cost) / cost * 100.0, 2) if cost else 0.0,
        "day_change_pct": round(change_pct, 2),
        "day_change": ledger.money(value - prev_value),
        "updated_at": row["updated_at"],
    }


def snapshot(conn, refresh: bool = False) -> dict:
    """Full dashboard payload: every account, its holdings, and the totals."""
    accounts = db.query(conn, "SELECT * FROM accounts ORDER BY name")
    holdings = db.query(conn, "SELECT * FROM holdings ORDER BY symbol")

    symbols = [h["symbol"] for h in holdings
               if h["asset_class"] not in ("cash", "manual") and h["quantity"] != 0]
    quotes = prices.get_quotes(conn, symbols, force=refresh) if symbols else {}

    by_account: dict[int, list[dict]] = {a["id"]: [] for a in accounts}
    for h in holdings:
        price, source, change = prices.price_for_holding(conn, h, quotes)
        if h["account_id"] in by_account:
            by_account[h["account_id"]].append(_holding_view(h, price, source, change))

    account_views = []
    net_worth = 0.0
    total_cost = 0.0
    total_day_change = 0.0
    total_cash = 0.0
    by_class: dict[str, float] = {}
    by_symbol: dict[str, dict] = {}

    for a in accounts:
        rows = by_account[a["id"]]
        # Hide zeroed-out positions, but always keep the cash sleeve visible.
        visible = [h for h in rows if h["quantity"] != 0 or h["asset_class"] == "cash"]
        visible.sort(key=lambda h: (h["asset_class"] != "cash", -h["value"]))
        total = ledger.money(sum(h["value"] for h in visible))
        cost = ledger.money(sum(h["cost_basis"] for h in visible))
        day_change = ledger.money(sum(h["day_change"] for h in visible))
        cash = ledger.money(sum(h["value"] for h in visible if h["asset_class"] == "cash"))

        for h in visible:
            by_class[h["asset_class"]] = ledger.money(
                by_class.get(h["asset_class"], 0.0) + h["value"])
            if h["quantity"]:
                agg = by_symbol.setdefault(
                    h["symbol"], {"symbol": h["symbol"], "name": h["name"],
                                  "asset_class": h["asset_class"], "quantity": 0.0,
                                  "value": 0.0, "cost_basis": 0.0, "accounts": []})
                agg["quantity"] = ledger.qty(agg["quantity"] + h["quantity"])
                agg["value"] = ledger.money(agg["value"] + h["value"])
                agg["cost_basis"] = ledger.money(agg["cost_basis"] + h["cost_basis"])
                agg["accounts"].append(a["name"])

        net_worth += total
        total_cost += cost
        total_day_change += day_change
        total_cash += cash
        account_views.append({
            "id": a["id"], "name": a["name"], "kind": a["kind"],
            "currency": a["currency"], "institution": a["institution"],
            "total_value": total, "cost_basis": cost, "cash": cash,
            "invested": ledger.money(total - cash),
            "gain": ledger.money(total - cost),
            "gain_pct": round((total - cost) / cost * 100.0, 2) if cost else 0.0,
            "day_change": day_change,
            "day_change_pct": round(day_change / (total - day_change) * 100.0, 2)
                              if (total - day_change) else 0.0,
            "holdings": visible,
        })

    net_worth = ledger.money(net_worth)
    total_cost = ledger.money(total_cost)
    for a in account_views:
        a["weight_pct"] = round(a["total_value"] / net_worth * 100.0, 2) if net_worth else 0.0

    allocation = [{"label": k, "value": v,
                   "pct": round(v / net_worth * 100.0, 2) if net_worth else 0.0}
                  for k, v in sorted(by_class.items(), key=lambda kv: -kv[1])]
    top = sorted(by_symbol.values(), key=lambda h: -h["value"])
    for t in top:
        t["gain"] = ledger.money(t["value"] - t["cost_basis"])
        t["pct"] = round(t["value"] / net_worth * 100.0, 2) if net_worth else 0.0
        t["accounts"] = sorted(set(t["accounts"]))

    return {
        "net_worth": net_worth,
        "total_cost_basis": total_cost,
        "total_gain": ledger.money(net_worth - total_cost),
        "total_gain_pct": round((net_worth - total_cost) / total_cost * 100.0, 2)
                          if total_cost else 0.0,
        "day_change": ledger.money(total_day_change),
        "day_change_pct": round(total_day_change / (net_worth - total_day_change) * 100.0, 2)
                          if (net_worth - total_day_change) else 0.0,
        "total_cash": ledger.money(total_cash),
        "total_invested": ledger.money(net_worth - total_cash),
        "accounts": account_views,
        "allocation": allocation,
        "top_holdings": top[:12],
        "history": history(conn),
        "priced_at": max((q.as_of for q in quotes.values()), default=""),
        "stale_symbols": sorted(s for s, q in quotes.items() if q.stale),
    }


def record_history(conn, total: float | None = None) -> float:
    """Store today's net worth so the dashboard can draw a trend line."""
    if total is None:
        total = snapshot(conn)["net_worth"]
    with db.tx(conn):
        db.execute(conn, """
            INSERT INTO networth_history (day, total) VALUES (?,?)
            ON CONFLICT(day) DO UPDATE SET total = excluded.total,
                                           recorded_at = datetime('now')
        """, (date.today().isoformat(), ledger.money(total)))
    return ledger.money(total)


def history(conn, limit: int = 180) -> list[dict]:
    rows = db.query(conn,
        "SELECT day, total FROM networth_history ORDER BY day DESC LIMIT ?", (limit,))
    return [{"day": r["day"], "total": r["total"]} for r in reversed(rows)]


def transactions(conn, limit: int = 100, account_id: int | None = None) -> list[dict]:
    sql = """
        SELECT t.*, a.name AS account_name, b.name AS to_account_name
          FROM transactions t
          LEFT JOIN accounts a ON a.id = t.account_id
          LEFT JOIN accounts b ON b.id = t.to_account_id
    """
    args: list = []
    if account_id:
        sql += " WHERE t.account_id = ? OR t.to_account_id = ? "
        args += [account_id, account_id]
    sql += " ORDER BY t.id DESC LIMIT ?"
    args.append(limit)
    return [dict(r) for r in db.query(conn, sql, args)]
