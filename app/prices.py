"""Live price lookup for stocks, ETFs and crypto.

Providers are tried in order until one returns a quote.  Results are cached in
SQLite with a short TTL so a dashboard refresh does not hammer the upstream API.

Set FINANCE_PRICES=mock to run entirely offline against deterministic synthetic
prices (useful for demos, tests, and locked-down networks).
"""
from __future__ import annotations

import hashlib
import math
import os
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Iterable

import httpx

from . import db

QUOTE_TTL_SECONDS = int(os.environ.get("FINANCE_PRICE_TTL", "60"))
HTTP_TIMEOUT = float(os.environ.get("FINANCE_HTTP_TIMEOUT", "8"))
MODE = os.environ.get("FINANCE_PRICES", "live").lower()  # live | mock

# Common crypto tickers that need a -USD suffix on Yahoo Finance.
CRYPTO_SYMBOLS = {
    "BTC", "ETH", "SOL", "ADA", "XRP", "DOGE", "DOT", "AVAX", "MATIC",
    "LINK", "LTC", "BCH", "ATOM", "UNI", "NEAR", "APT", "ARB", "OP",
}

COINGECKO_IDS = {
    "BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana", "ADA": "cardano",
    "XRP": "ripple", "DOGE": "dogecoin", "DOT": "polkadot", "AVAX": "avalanche-2",
    "MATIC": "matic-network", "LINK": "chainlink", "LTC": "litecoin",
    "BCH": "bitcoin-cash", "ATOM": "cosmos", "UNI": "uniswap",
    "NEAR": "near", "APT": "aptos", "ARB": "arbitrum", "OP": "optimism",
}


@dataclass
class Quote:
    symbol: str
    price: float
    currency: str = "USD"
    prev_close: float | None = None
    name: str = ""
    source: str = ""
    as_of: str = ""
    stale: bool = False

    @property
    def change_pct(self) -> float:
        if not self.prev_close:
            return 0.0
        return (self.price - self.prev_close) / self.prev_close * 100.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["change_pct"] = round(self.change_pct, 4)
        return d


def normalize(symbol: str) -> str:
    return (symbol or "").strip().upper()


def is_crypto(symbol: str) -> bool:
    s = normalize(symbol)
    return s in CRYPTO_SYMBOLS or s.endswith("-USD")


def yahoo_symbol(symbol: str) -> str:
    s = normalize(symbol)
    if s in CRYPTO_SYMBOLS:
        return f"{s}-USD"
    return s


# --------------------------------------------------------------------------
# Providers
# --------------------------------------------------------------------------

def _fetch_yahoo(symbols: list[str]) -> dict[str, Quote]:
    out: dict[str, Quote] = {}
    headers = {"User-Agent": "Mozilla/5.0 (finance-tracker)"}
    with httpx.Client(timeout=HTTP_TIMEOUT, headers=headers, follow_redirects=True) as client:
        for sym in symbols:
            try:
                r = client.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(sym)}",
                    params={"range": "2d", "interval": "1d"},
                )
                r.raise_for_status()
                result = (r.json().get("chart") or {}).get("result") or []
                if not result:
                    continue
                meta = result[0].get("meta") or {}
                price = meta.get("regularMarketPrice")
                if price is None:
                    continue
                out[sym] = Quote(
                    symbol=sym,
                    price=float(price),
                    currency=meta.get("currency") or "USD",
                    prev_close=_as_float(meta.get("chartPreviousClose") or meta.get("previousClose")),
                    name=meta.get("longName") or meta.get("shortName") or "",
                    source="yahoo",
                    as_of=_now_iso(),
                )
            except Exception:
                continue
    return out


def _fetch_coingecko(symbols: list[str]) -> dict[str, Quote]:
    wanted = {s: COINGECKO_IDS[normalize(s).replace("-USD", "")]
              for s in symbols if normalize(s).replace("-USD", "") in COINGECKO_IDS}
    if not wanted:
        return {}
    out: dict[str, Quote] = {}
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT) as client:
            r = client.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={
                    "ids": ",".join(sorted(set(wanted.values()))),
                    "vs_currencies": "usd",
                    "include_24hr_change": "true",
                },
            )
            r.raise_for_status()
            data = r.json()
        for sym, gecko_id in wanted.items():
            row = data.get(gecko_id)
            if not row or row.get("usd") is None:
                continue
            price = float(row["usd"])
            chg = row.get("usd_24h_change")
            prev = price / (1 + float(chg) / 100.0) if chg not in (None, -100) else None
            out[sym] = Quote(symbol=sym, price=price, currency="USD", prev_close=prev,
                             name=gecko_id.replace("-", " ").title(), source="coingecko",
                             as_of=_now_iso())
    except Exception:
        return out
    return out


def _mock_quote(symbol: str) -> Quote:
    """Deterministic synthetic price so the app is usable with no network."""
    s = normalize(symbol)
    seed = int(hashlib.sha256(s.encode()).hexdigest()[:8], 16)
    base = 20 + (seed % 480)
    if s in CRYPTO_SYMBOLS or s.endswith("-USD"):
        base = 500 + (seed % 60000)
    # Slow deterministic drift so refreshes visibly move.
    drift = math.sin(time.time() / 900.0 + (seed % 100)) * 0.02
    price = round(base * (1 + drift), 2)
    prev = round(base * (1 + math.sin((time.time() - 86400) / 900.0 + (seed % 100)) * 0.02), 2)
    return Quote(symbol=s, price=price, currency="USD", prev_close=prev,
                 name=f"{s} (simulated)", source="mock", as_of=_now_iso())


# --------------------------------------------------------------------------
# Cache + public API
# --------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _as_float(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _age_seconds(as_of: str) -> float:
    try:
        dt = datetime.fromisoformat(as_of)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except Exception:
        return float("inf")


def _read_cache(conn, symbols: list[str]) -> dict[str, Quote]:
    if not symbols:
        return {}
    marks = ",".join("?" for _ in symbols)
    rows = db.query(conn, f"SELECT * FROM price_cache WHERE symbol IN ({marks})", symbols)
    return {
        r["symbol"]: Quote(symbol=r["symbol"], price=r["price"], currency=r["currency"],
                           prev_close=r["prev_close"], name=r["name"], source=r["source"],
                           as_of=r["as_of"])
        for r in rows
    }


def _write_cache(conn, quotes: Iterable[Quote]) -> None:
    with db.tx(conn):
        for q in quotes:
            db.execute(conn, """
                INSERT INTO price_cache (symbol, price, currency, prev_close, name, source, as_of)
                VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(symbol) DO UPDATE SET
                    price=excluded.price, currency=excluded.currency,
                    prev_close=excluded.prev_close,
                    name=CASE WHEN excluded.name != '' THEN excluded.name ELSE price_cache.name END,
                    source=excluded.source, as_of=excluded.as_of
            """, (q.symbol, q.price, q.currency, q.prev_close, q.name, q.source, q.as_of))


def get_quotes(conn, symbols: Iterable[str], force: bool = False) -> dict[str, Quote]:
    """Return quotes for `symbols`, using cache unless `force` is set.

    Cash (USD) is always 1.0.  Symbols that cannot be priced by any provider
    fall back to the last cached value (flagged `stale`), so a transient API
    outage never zeroes out the user's net worth.
    """
    wanted = [normalize(s) for s in symbols if normalize(s)]
    wanted = list(dict.fromkeys(wanted))
    out: dict[str, Quote] = {}

    for s in list(wanted):
        if s in ("USD", "CASH"):
            out[s] = Quote(symbol=s, price=1.0, currency="USD", prev_close=1.0,
                           name="US Dollar", source="cash", as_of=_now_iso())
            wanted.remove(s)
    if not wanted:
        return out

    cached = _read_cache(conn, wanted)
    if not force:
        fresh = {s: q for s, q in cached.items() if _age_seconds(q.as_of) < QUOTE_TTL_SECONDS}
        out.update(fresh)
        wanted = [s for s in wanted if s not in fresh]
    if not wanted:
        return out

    fetched: dict[str, Quote] = {}
    if MODE == "mock":
        fetched = {s: _mock_quote(s) for s in wanted}
    else:
        fetched = _fetch_yahoo(wanted)
        missing = [s for s in wanted if s not in fetched]
        crypto_missing = [s for s in missing if is_crypto(s)]
        if crypto_missing:
            fetched.update(_fetch_coingecko(crypto_missing))

    if fetched:
        _write_cache(conn, fetched.values())
    out.update(fetched)

    # Anything still unresolved: serve the stale cache entry if we have one.
    for s in wanted:
        if s not in out and s in cached:
            q = cached[s]
            q.stale = True
            out[s] = q
    return out


def get_quote(conn, symbol: str, force: bool = False) -> Quote | None:
    return get_quotes(conn, [symbol], force=force).get(normalize(symbol))


def price_for_holding(conn, holding, quotes: dict[str, Quote]) -> tuple[float, str, float]:
    """Resolve (price, source, change_pct) for a holding row."""
    symbol = normalize(holding["symbol"])
    if holding["asset_class"] == "cash":
        return 1.0, "cash", 0.0
    if holding["asset_class"] == "manual":
        return float(holding["manual_price"] or 0.0), "manual", 0.0
    q = quotes.get(symbol)
    if q:
        return q.price, ("stale:" + q.source) if q.stale else q.source, q.change_pct
    if holding["manual_price"]:
        return float(holding["manual_price"]), "manual-fallback", 0.0
    return 0.0, "unpriced", 0.0
