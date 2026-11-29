"""The assistant that turns plain-English requests into ledger operations.

Everything is parsed into an explicit, previewable plan first: the UI shows what
will happen (including live prices and resulting balances) and only executes
after confirmation.  Parsing is deterministic and rule-based so it works with no
API key; when ANTHROPIC_API_KEY is present, anything the rules cannot parse is
handed to Claude, which replies with the same JSON action shape.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, asdict

from . import db, dca, ledger, portfolio, prices

# Words that look like tickers but never are.
STOPWORDS = {
    "A", "ALL", "AN", "AND", "ARE", "AT", "BUY", "CASH", "DCA", "DO", "FOR", "FROM",
    "GET", "HAS", "HAVE", "HOW", "I", "IN", "INTO", "IS", "IT", "ME", "MUCH", "MY",
    "NEW", "NOW", "OF", "ON", "OUT", "PUT", "SELL", "SET", "SHARE", "SHARES", "SO",
    "THE", "TO", "UNIT", "UNITS", "UP", "USD", "WHAT", "WITH", "WORTH", "ADD",
    "MOVE", "SEND", "SHOW", "TOTAL", "VALUE", "ACCOUNT", "ACCOUNTS", "PRICE",
    "EACH", "MONTH", "MONTHLY", "EVERY", "PLAN", "COIN", "COINS", "STOCK", "STOCKS",
    "REMOVE", "DELETE", "EDIT", "CHANGE", "UPDATE", "TRANSFER", "DEPOSIT", "WORTHS",
    "REFRESH", "RUN", "AM", "PM", "S", "THAT", "THEN", "THIS", "WORTHLESS", "BE",
}

NUM = r"(\d[\d,]*(?:\.\d+)?|\.\d+)"
MONEY_RE = re.compile(rf"\$\s*{NUM}\s*([kKmM])?|{NUM}\s*([kKmM])?\s*(?:dollars?|usd|bucks)\b")
SYMBOLISH = re.compile(r"^[A-Za-z][A-Za-z0-9.\-]{0,9}$")

VERBS = ("buy", "sell", "add", "deposit", "withdraw", "transfer", "move", "set",
         "edit", "change", "remove", "delete", "create", "open", "run", "refresh",
         "price", "quote", "what", "how", "rename", "show")


@dataclass
class Action:
    """One executable step of a plan."""
    action: str
    params: dict = field(default_factory=dict)
    summary: str = ""
    detail: str = ""
    warning: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Plan:
    text: str
    actions: list[Action] = field(default_factory=list)
    answers: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    source: str = "rules"

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "actions": [a.to_dict() for a in self.actions],
            "answers": self.answers,
            "errors": self.errors,
            "source": self.source,
            "needs_confirmation": bool(self.actions),
        }


# --------------------------------------------------------------------------
# Small parsing helpers
# --------------------------------------------------------------------------

def _to_num(raw: str, suffix: str | None = None) -> float:
    val = float(raw.replace(",", ""))
    if suffix and suffix.lower() == "k":
        val *= 1_000
    elif suffix and suffix.lower() == "m":
        val *= 1_000_000
    return val


def find_money(text: str) -> tuple[float | None, tuple[int, int] | None]:
    m = MONEY_RE.search(text)
    if not m:
        return None, None
    if m.group(1):
        return _to_num(m.group(1), m.group(2)), m.span()
    return _to_num(m.group(3), m.group(4)), m.span()


def find_number(text: str, exclude: tuple[int, int] | None = None) -> float | None:
    for m in re.finditer(NUM, text):
        if exclude and not (m.end() <= exclude[0] or m.start() >= exclude[1]):
            continue
        return _to_num(m.group(1))
    return None


def known_accounts(conn) -> list[tuple[str, int]]:
    rows = db.query(conn, "SELECT id, name FROM accounts")
    return sorted(((r["name"], r["id"]) for r in rows), key=lambda t: -len(t[0]))


def match_accounts(conn, text: str) -> list[tuple[str, int, int]]:
    """Find known account names in `text`, longest first, as (name, id, position)."""
    found: list[tuple[str, int, int]] = []
    used: list[tuple[int, int]] = []
    low = text.lower()
    for name, acct_id in known_accounts(conn):
        for m in re.finditer(re.escape(name.lower()), low):
            if any(m.start() < e and m.end() > s for s, e in used):
                continue
            used.append(m.span())
            found.append((name, acct_id, m.start()))
            break
    return sorted(found, key=lambda t: t[2])


def _account_after(conn, text: str, prepositions: tuple[str, ...]) -> int | None:
    """Resolve the account named after 'in'/'to'/'from' etc., fuzzily."""
    for prep in prepositions:
        m = re.search(rf"\b{prep}\s+(?:my\s+|the\s+|our\s+)?([A-Za-z0-9 '&\-]+)", text, re.I)
        if not m:
            continue
        phrase = m.group(1).strip()
        # Trim trailing clause words that are not part of the account name.
        phrase = re.split(r"\b(?:and|then|for|with|at|worth|account)\b", phrase, 1, re.I)[0].strip()
        while phrase:
            try:
                return ledger.get_account(conn, phrase)["id"]
            except ledger.LedgerError:
                parts = phrase.split()
                if len(parts) <= 1:
                    break
                phrase = " ".join(parts[:-1])
    return None


def find_symbol(conn, text: str, exclude_accounts: list[str]) -> str | None:
    """Pull a ticker out of the sentence, ignoring account names and stopwords."""
    scrubbed = text
    for name in exclude_accounts:
        scrubbed = re.sub(re.escape(name), " ", scrubbed, flags=re.I)

    patterns = [
        rf"(?:shares?|units?|coins?|stock)\s+(?:of\s+)?([A-Za-z][A-Za-z0-9.\-]{{0,9}})\b",
        rf"{NUM}\s*(?:shares?|units?|coins?)?\s+(?:of\s+)?([A-Za-z][A-Za-z0-9.\-]{{0,9}})\b",
        r"\b(?:of|in|worth\s+of|into)\s+([A-Z]{1,5})\b",
        r"\b([A-Z]{2,5}(?:-USD)?)\b",
    ]
    for pat in patterns:
        for m in re.finditer(pat, scrubbed):
            cand = m.group(1)
            if not SYMBOLISH.match(cand):
                continue
            up = cand.upper()
            if up in STOPWORDS:
                continue
            return up
    # Last resort: a lone lowercase word that is a known held symbol.
    held = {r["symbol"] for r in db.query(conn, "SELECT DISTINCT symbol FROM holdings")}
    for word in re.findall(r"[A-Za-z][A-Za-z0-9.\-]{0,9}", scrubbed):
        if word.upper() in held and word.upper() not in STOPWORDS:
            return word.upper()
    return None


def split_commands(text: str) -> list[str]:
    """Split a multi-part request into individual commands."""
    parts = re.split(r"[\n;]+|\bthen\b", text, flags=re.I)
    out: list[str] = []
    for part in parts:
        chunk = part.strip()
        if not chunk:
            continue
        # Split on 'and' only when a new verb clearly begins.
        pieces = re.split(rf"\band\s+(?={'|'.join(VERBS)})", chunk, flags=re.I)
        out.extend(p.strip() for p in pieces if p.strip())
    return out or [text.strip()]


# --------------------------------------------------------------------------
# Rule-based intent parsing
# --------------------------------------------------------------------------

def parse_command(conn, text: str) -> tuple[list[Action], list[str], list[str]]:
    """Parse one command into (actions, answers, errors)."""
    actions: list[Action] = []
    answers: list[str] = []
    errors: list[str] = []
    t = text.strip()
    low = t.lower()
    accts = match_accounts(conn, t)
    acct_names = [a[0] for a in accts]
    amount, amount_span = find_money(t)

    def acct_name(acct_id: int) -> str:
        row = db.one(conn, "SELECT name FROM accounts WHERE id = ?", (acct_id,))
        return row["name"] if row else str(acct_id)

    # ---- refresh -------------------------------------------------------
    if re.search(r"\b(refresh|update)\b.*\b(price|prices|value|values|quote|quotes)\b", low) \
            or low in ("refresh", "refresh prices", "update prices"):
        actions.append(Action("refresh_prices", {},
                              "Refresh all live prices and revalue every account."))
        return actions, answers, errors

    # ---- DCA -----------------------------------------------------------
    if "dca" in low or "dollar cost" in low or "dollar-cost" in low:
        if re.search(r"\b(run|execute|trigger|do)\b", low):
            actions.append(Action("run_dca", {"force": bool(re.search(r"\bagain|force\b", low))},
                                  "Run every due monthly DCA plan now."))
            return actions, answers, errors
        if re.search(r"\b(set|change|edit|update|make)\b", low) and amount is not None:
            target = accts[0][1] if accts else _account_after(conn, t, ("to", "into", "for", "in"))
            symbol = find_symbol(conn, t, acct_names)
            if target is None:
                errors.append("Which account should that DCA amount go to? "
                              "Name an existing account.")
            else:
                actions.append(Action(
                    "set_dca", {"account_id": target, "symbol": symbol or "USD",
                                "amount": amount},
                    f"Set monthly DCA to ${amount:,.2f} into "
                    f"{symbol or 'cash'} in {acct_name(target)}."))
            return actions, answers, errors
        if re.search(r"\b(pause|disable|stop|off)\b", low):
            actions.append(Action("toggle_dca", {"enabled": False}, "Pause the monthly DCA plan."))
            return actions, answers, errors
        if re.search(r"\b(resume|enable|start|on)\b", low):
            actions.append(Action("toggle_dca", {"enabled": True}, "Enable the monthly DCA plan."))
            return actions, answers, errors

    # ---- create account -------------------------------------------------
    m = re.search(r"\b(?:create|open|add)\s+(?:a\s+|an\s+|new\s+)*"
                  r"(cash|brokerage|retirement|crypto)?\s*account\s+"
                  r"(?:called|named|for)?\s*([A-Za-z0-9 '&\-]+)", t, re.I)
    if m:
        kind = (m.group(1) or "brokerage").lower()
        name = m.group(2).strip().strip("'\"")
        actions.append(Action("create_account", {"name": name, "kind": kind},
                              f"Create a new {kind} account called '{name}'."))
        return actions, answers, errors

    # ---- transfer -------------------------------------------------------
    if re.search(r"\b(transfer|move|send)\b", low) and amount is not None:
        src = dst = None
        if len(accts) >= 2:
            # Order follows the sentence: "... from A to B".
            from_pos = low.find("from")
            to_pos = max(low.find(" to "), low.find(" into "))
            first, second = accts[0], accts[1]
            if 0 <= to_pos < from_pos:
                dst, src = first[1], second[1]
            else:
                src, dst = first[1], second[1]
        else:
            src = _account_after(conn, t, ("from", "out of"))
            dst = _account_after(conn, t, ("to", "into"))
        if src is None or dst is None:
            errors.append("Transfers need both a source and a destination account, "
                          "e.g. \"transfer $2,000 from Checking to Schwab\".")
        else:
            actions.append(Action(
                "transfer", {"from_id": src, "to_id": dst, "amount": amount},
                f"Transfer ${amount:,.2f} from {acct_name(src)} to {acct_name(dst)}."))
        return actions, answers, errors

    # ---- deposit / withdraw ---------------------------------------------
    if re.search(r"\b(deposit|withdraw|top\s*up|pay\s*in|take\s*out)\b", low) and amount is not None:
        is_withdraw = bool(re.search(r"\b(withdraw|take\s*out)\b", low))
        target = accts[0][1] if accts else _account_after(conn, t, ("into", "to", "in", "from"))
        if target is None:
            errors.append("Which account? e.g. \"deposit $1,000 into Checking\".")
        else:
            kind = "withdraw" if is_withdraw else "deposit"
            actions.append(Action(
                kind, {"account_id": target, "amount": amount},
                f"{'Withdraw' if is_withdraw else 'Deposit'} ${amount:,.2f} "
                f"{'from' if is_withdraw else 'into'} {acct_name(target)}."))
        return actions, answers, errors

    # ---- net worth question ----------------------------------------------
    if re.search(r"\b(net worth|total|how much do i have|portfolio)\b", low) \
            and not re.search(r"\b(buy|sell|add|deposit|transfer|set)\b", low):
        snap = portfolio.snapshot(conn)
        lines = [f"Net worth: ${snap['net_worth']:,.2f} "
                 f"({snap['day_change']:+,.2f} today, {snap['total_gain']:+,.2f} all-time)."]
        for a in snap["accounts"]:
            lines.append(f"  • {a['name']}: ${a['total_value']:,.2f} "
                         f"({a['weight_pct']:.1f}% of total)")
        answers.append("\n".join(lines))
        return actions, answers, errors

    # ---- price / valuation questions -------------------------------------
    if re.search(r"\b(price|quote|worth|trading at|how much is)\b", low) \
            and not re.search(r"\b(buy|sell|add|deposit|set|transfer)\b", low):
        symbol = find_symbol(conn, t, acct_names)
        if symbol:
            q = prices.get_quote(conn, symbol, force=True)
            if q:
                held = db.query(conn, """
                    SELECT h.quantity, a.name FROM holdings h JOIN accounts a ON a.id = h.account_id
                     WHERE h.symbol = ? AND h.quantity > 0
                """, (symbol,))
                line = (f"{symbol} is ${q.price:,.2f} ({q.change_pct:+.2f}% today), "
                        f"source: {q.source}.")
                if held:
                    total_q = sum(h["quantity"] for h in held)
                    where = ", ".join(f"{h['quantity']:g} in {h['name']}" for h in held)
                    line += (f" You hold {total_q:g} — {where} — worth "
                             f"${total_q * q.price:,.2f}.")
                answers.append(line)
            else:
                errors.append(f"No live price available for {symbol}.")
        else:
            errors.append("Which symbol should I price?")
        return actions, answers, errors

    # ---- remove ----------------------------------------------------------
    if re.search(r"\b(remove|delete|drop|get rid of)\b", low):
        symbol = find_symbol(conn, t, acct_names)
        target = accts[0][1] if accts else _account_after(conn, t, ("from", "in", "of"))
        if symbol and target:
            actions.append(Action("remove_holding", {"account_id": target, "symbol": symbol},
                                  f"Remove the entire {symbol} position from {acct_name(target)}.",
                                  warning="This deletes the holding."))
        else:
            errors.append("Tell me both the symbol and the account, "
                          "e.g. \"remove AAPL from Schwab\".")
        return actions, answers, errors

    # ---- buy / sell / add / edit ----------------------------------------
    is_sell = bool(re.search(r"\b(sell|reduce|trim)\b", low))
    is_buy = bool(re.search(r"\b(buy|purchase|invest)\b", low))
    is_edit = bool(re.search(r"\b(set|change|edit|update|correct)\b", low))
    is_add = bool(re.search(r"\b(add|i (?:now )?(?:have|own|hold)|record|track)\b", low))

    if is_sell or is_buy or is_edit or is_add:
        symbol = find_symbol(conn, t, acct_names)
        if not symbol:
            errors.append("I could not tell which asset you mean. "
                          "Include a ticker, e.g. \"buy 5 VOO in Schwab\".")
            return actions, answers, errors
        target = accts[0][1] if accts else _account_after(conn, t, ("in", "into", "to", "from", "of"))
        if target is None:
            only = db.query(conn, "SELECT id FROM accounts")
            if len(only) == 1:
                target = only[0]["id"]
            else:
                errors.append(f"Which account holds the {symbol}? Name one of your accounts.")
                return actions, answers, errors

        quantity = None
        sell_all = bool(re.search(r"\b(all|everything|entire|whole)\b", low))
        if amount is None:
            # A bare number is a share count, not dollars.
            scrubbed = t
            for name in acct_names:
                scrubbed = re.sub(re.escape(name), " ", scrubbed, flags=re.I)
            quantity = find_number(scrubbed)
        price_hint = None
        pm = re.search(rf"\b(?:at|@|for)\s*\$?\s*{NUM}\b", t, re.I)
        if pm and amount is None:
            price_hint = _to_num(pm.group(1))
            if quantity is not None and abs(quantity - price_hint) < 1e-9:
                quantity = None

        if is_sell:
            params = {"account_id": target, "symbol": symbol}
            if sell_all:
                params["all"] = True
                desc = f"Sell the entire {symbol} position in {acct_name(target)}"
            elif amount is not None:
                params["amount"] = amount
                desc = f"Sell ${amount:,.2f} of {symbol} in {acct_name(target)}"
            elif quantity:
                params["quantity"] = quantity
                desc = f"Sell {quantity:g} {symbol} from {acct_name(target)}"
            else:
                errors.append(f"How much {symbol} should I sell?")
                return actions, answers, errors
            if price_hint:
                params["price"] = price_hint
            actions.append(Action("sell", params, desc + "."))
            return actions, answers, errors

        if is_buy:
            params = {"account_id": target, "symbol": symbol}
            if amount is not None:
                params["amount"] = amount
                desc = f"Buy ${amount:,.2f} of {symbol} in {acct_name(target)}"
            elif quantity:
                params["quantity"] = quantity
                desc = f"Buy {quantity:g} {symbol} in {acct_name(target)}"
            else:
                errors.append(f"How much {symbol} should I buy?")
                return actions, answers, errors
            if price_hint:
                params["price"] = price_hint
            actions.append(Action("buy", params, desc + ", funded from that account's cash."))
            return actions, answers, errors

        if is_edit and not is_add:
            if quantity is None and amount is None:
                errors.append(f"What should the {symbol} position be set to?")
                return actions, answers, errors
            params = {"account_id": target, "symbol": symbol}
            if re.search(r"\bprice\b", low) and (amount is not None or quantity is not None):
                params["manual_price"] = amount if amount is not None else quantity
                desc = (f"Set the manual price of {symbol} in {acct_name(target)} to "
                        f"${params['manual_price']:,.2f}")
            else:
                params["quantity"] = quantity if quantity is not None else amount
                desc = (f"Set the {symbol} position in {acct_name(target)} to "
                        f"{params['quantity']:g} units")
            actions.append(Action("set_holding", params, desc + "."))
            return actions, answers, errors

        # Default: record something already owned, without spending cash.
        params = {"account_id": target, "symbol": symbol}
        if quantity is None and amount is not None:
            q = prices.get_quote(conn, symbol)
            if q and q.price:
                quantity = round(amount / q.price, 8)
                params["cost_basis"] = amount
        if not quantity:
            errors.append(f"How many units of {symbol} should I add?")
            return actions, answers, errors
        params["quantity"] = quantity
        if price_hint:
            params["cost_basis"] = round(quantity * price_hint, 2)
        actions.append(Action(
            "add_holding", params,
            f"Record {quantity:g} {symbol} in {acct_name(target)} "
            f"(no cash is spent — this logs an asset you already own)."))
        return actions, answers, errors

    errors.append(
        "I did not understand that. Try things like: \"buy $500 of VOO in Schwab\", "
        "\"transfer $2,000 from Checking to Schwab\", \"add 0.25 BTC to Coinbase\", "
        "\"what is NVDA worth\", or \"set DCA for Schwab VOO to $400\".")
    return actions, answers, errors


def parse(conn, text: str) -> Plan:
    plan = Plan(text=text)
    for cmd in split_commands(text):
        actions, answers, errors = parse_command(conn, cmd)
        plan.actions.extend(actions)
        plan.answers.extend(answers)
        plan.errors.extend(errors)
    if plan.errors and not plan.actions and llm_available():
        llm = llm_parse(conn, text)
        if llm is not None:
            return llm
    return plan


# --------------------------------------------------------------------------
# Optional LLM fallback
# --------------------------------------------------------------------------

def llm_available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


LLM_SYSTEM = """You convert personal-finance requests into JSON actions for a portfolio tracker.
Reply with ONLY a JSON object: {"actions": [{"action": "...", "params": {...}, "summary": "..."}], "answers": []}
Valid actions and params:
  buy            {account_id, symbol, quantity|amount, price?}
  sell           {account_id, symbol, quantity|amount|all, price?}
  add_holding    {account_id, symbol, quantity, cost_basis?, manual_price?, asset_class?}
  set_holding    {account_id, symbol, quantity?, cost_basis?, manual_price?}
  remove_holding {account_id, symbol}
  deposit        {account_id, amount}
  withdraw       {account_id, amount}
  transfer       {from_id, to_id, amount}
  create_account {name, kind}
  set_dca        {account_id, symbol, amount}
  run_dca        {}
  refresh_prices {}
Use the numeric account ids from the account list. If the request is a question, put a
plain-text reply in "answers" and leave "actions" empty. Never invent account ids."""


def llm_parse(conn, text: str) -> Plan | None:
    try:
        import httpx
    except ImportError:
        return None
    accounts = [f'{a["id"]}: {a["name"]} ({a["kind"]})'
                for a in db.query(conn, "SELECT id, name, kind FROM accounts ORDER BY id")]
    holdings = [f'{r["name"]}: {r["symbol"]} x{r["quantity"]:g}'
                for r in db.query(conn, """
                    SELECT a.name, h.symbol, h.quantity FROM holdings h
                    JOIN accounts a ON a.id = h.account_id WHERE h.quantity > 0""")]
    prompt = (f"Accounts:\n" + "\n".join(accounts) +
              "\n\nHoldings:\n" + "\n".join(holdings) +
              f"\n\nRequest: {text}")
    try:
        r = httpx.post(
            os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
            + "/v1/messages",
            headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"],
                     "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            json={"model": os.environ.get("FINANCE_AGENT_MODEL", "claude-sonnet-4-5"),
                  "max_tokens": 1024, "system": LLM_SYSTEM,
                  "messages": [{"role": "user", "content": prompt}]},
            timeout=30,
        )
        r.raise_for_status()
        body = "".join(b.get("text", "") for b in r.json().get("content", []))
        body = re.sub(r"^```(?:json)?|```$", "", body.strip(), flags=re.M).strip()
        data = json.loads(body)
    except Exception:
        return None

    plan = Plan(text=text, source="claude")
    for raw in data.get("actions", []):
        if not isinstance(raw, dict) or "action" not in raw:
            continue
        plan.actions.append(Action(raw["action"], raw.get("params") or {},
                                   raw.get("summary") or raw["action"]))
    plan.answers.extend(str(a) for a in data.get("answers", []))
    if not plan.actions and not plan.answers:
        return None
    return plan


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

def execute(conn, actions: list[dict]) -> dict:
    """Run a confirmed plan, stopping at the first failure."""
    results: list[dict] = []
    for raw in actions:
        name = raw.get("action")
        p = raw.get("params") or {}
        try:
            results.append({"action": name, "ok": True, "result": _dispatch(conn, name, p)})
        except ledger.LedgerError as exc:
            results.append({"action": name, "ok": False, "error": str(exc)})
            break
        except Exception as exc:  # unexpected: surface it rather than swallowing
            results.append({"action": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
            break
    portfolio.record_history(conn)
    return {"results": results, "ok": all(r["ok"] for r in results)}


def _dispatch(conn, name: str, p: dict):
    if name == "buy":
        return ledger.buy(conn, p["account_id"], p["symbol"], p.get("quantity"),
                          p.get("amount"), p.get("price"))
    if name == "sell":
        return ledger.sell(conn, p["account_id"], p["symbol"],
                           None if p.get("all") else p.get("quantity"),
                           p.get("amount"), p.get("price"))
    if name == "add_holding":
        return ledger.add_holding(conn, p["account_id"], p["symbol"], p["quantity"],
                                  p.get("cost_basis"), p.get("asset_class"),
                                  p.get("name"), p.get("manual_price"))
    if name == "set_holding":
        return ledger.set_holding(conn, p["account_id"], p["symbol"], p.get("quantity"),
                                  p.get("cost_basis"), p.get("manual_price"), p.get("name"))
    if name == "remove_holding":
        return ledger.remove_holding(conn, p["account_id"], p["symbol"])
    if name == "deposit":
        return ledger.deposit(conn, p["account_id"], p["amount"])
    if name == "withdraw":
        return ledger.withdraw(conn, p["account_id"], p["amount"])
    if name == "transfer":
        return ledger.transfer(conn, p["from_id"], p["to_id"], p["amount"])
    if name == "create_account":
        return dict(ledger.create_account(conn, p["name"], p.get("kind", "brokerage")))
    if name == "refresh_prices":
        snap = portfolio.snapshot(conn, refresh=True)
        return {"net_worth": snap["net_worth"], "priced_at": snap["priced_at"]}
    if name == "set_dca":
        plans = dca.list_plans(conn)
        plan_id = plans[0]["id"] if plans else dca.create_plan(conn)["id"]
        return dca.set_allocation(conn, plan_id, p["account_id"], p.get("symbol", "USD"),
                                  p["amount"])
    if name == "run_dca":
        plans = dca.list_plans(conn)
        if not plans:
            raise ledger.LedgerError("No DCA plan configured yet.")
        return [dca.run_plan(conn, pl["id"], force=p.get("force", False)) for pl in plans]
    if name == "toggle_dca":
        plans = dca.list_plans(conn)
        if not plans:
            raise ledger.LedgerError("No DCA plan configured yet.")
        return [dca.update_plan(conn, pl["id"], enabled=p.get("enabled", True)) for pl in plans]
    raise ledger.LedgerError(f"Unknown action '{name}'.")
