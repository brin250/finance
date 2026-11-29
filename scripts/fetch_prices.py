#!/usr/bin/env python3
"""Build prices.json for the static app.

A phone browser cannot call Yahoo Finance directly — it sends no CORS headers,
so the request is blocked. This runs in CI instead, where there is no browser
and no CORS, and writes a small JSON file the app reads from its own origin.

Symbols come from the command line, a SYMBOLS env var, or symbols.txt. The
previous prices.json is merged in, so a symbol that fails one run keeps its
last known price rather than disappearing.

    python scripts/fetch_prices.py --out site/prices.json AAPL VOO BTC
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
from datetime import datetime, timezone

import httpx

CRYPTO = {"BTC", "ETH", "SOL", "ADA", "XRP", "DOGE", "DOT", "AVAX", "MATIC",
          "LINK", "LTC", "BCH", "ATOM", "UNI", "NEAR", "APT", "ARB", "OP"}
COINGECKO_IDS = {
    "BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana", "ADA": "cardano",
    "XRP": "ripple", "DOGE": "dogecoin", "DOT": "polkadot", "AVAX": "avalanche-2",
    "MATIC": "matic-network", "LINK": "chainlink", "LTC": "litecoin",
    "BCH": "bitcoin-cash", "ATOM": "cosmos", "UNI": "uniswap", "NEAR": "near",
    "APT": "aptos", "ARB": "arbitrum", "OP": "optimism",
}
DEFAULT_SYMBOLS = ["VOO", "VTI", "SCHD", "AAPL", "NVDA", "MSFT", "BTC", "ETH"]
TIMEOUT = 15


def yahoo_symbol(symbol: str) -> str:
    return f"{symbol}-USD" if symbol in CRYPTO else symbol


def fetch_yahoo(symbols: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    headers = {"User-Agent": "Mozilla/5.0 (finance-tracker price job)"}
    with httpx.Client(timeout=TIMEOUT, headers=headers, follow_redirects=True) as client:
        for symbol in symbols:
            try:
                r = client.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(symbol)}",
                    params={"range": "2d", "interval": "1d"})
                r.raise_for_status()
                result = (r.json().get("chart") or {}).get("result") or []
                if not result:
                    continue
                meta = result[0].get("meta") or {}
                price = meta.get("regularMarketPrice")
                if price is None:
                    continue
                prev = meta.get("chartPreviousClose") or meta.get("previousClose")
                out[symbol] = {
                    "price": float(price),
                    "prev_close": float(prev) if prev is not None else None,
                    "name": meta.get("longName") or meta.get("shortName") or symbol,
                    "source": "yahoo",
                }
            except Exception as exc:
                print(f"  yahoo {symbol}: {type(exc).__name__}", file=sys.stderr)
    return out


def fetch_coingecko(symbols: list[str]) -> dict[str, dict]:
    wanted = {s: COINGECKO_IDS[s] for s in symbols if s in COINGECKO_IDS}
    if not wanted:
        return {}
    out: dict[str, dict] = {}
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            r = client.get("https://api.coingecko.com/api/v3/simple/price",
                           params={"ids": ",".join(sorted(set(wanted.values()))),
                                   "vs_currencies": "usd",
                                   "include_24hr_change": "true"})
            r.raise_for_status()
            data = r.json()
        for symbol, gecko_id in wanted.items():
            row = data.get(gecko_id) or {}
            price = row.get("usd")
            if price is None:
                continue
            change = row.get("usd_24h_change")
            prev = (float(price) / (1 + float(change) / 100)
                    if change not in (None, -100) else None)
            out[symbol] = {"price": float(price), "prev_close": prev,
                           "name": gecko_id.replace("-", " ").title(),
                           "source": "coingecko"}
    except Exception as exc:
        print(f"  coingecko: {type(exc).__name__}", file=sys.stderr)
    return out


def parse_symbol_file(text: str) -> list[str]:
    """One ticker per line; '#' starts a comment, blank lines ignored."""
    out: list[str] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.extend(line.replace(",", " ").split())
    return out


def resolve_symbols(args_symbols: list[str]) -> list[str]:
    if args_symbols:
        source = args_symbols
    elif os.environ.get("SYMBOLS"):
        source = os.environ["SYMBOLS"].replace(",", " ").split()
    elif pathlib.Path("symbols.txt").exists():
        source = parse_symbol_file(pathlib.Path("symbols.txt").read_text())
    else:
        source = DEFAULT_SYMBOLS
    seen: list[str] = []
    for raw in source:
        s = raw.strip().upper()
        if s and s not in ("USD", "CASH") and s not in seen:
            seen.append(s)
    return seen


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("symbols", nargs="*")
    ap.add_argument("--out", default="site/prices.json")
    args = ap.parse_args()

    symbols = resolve_symbols(args.symbols)
    print(f"Fetching {len(symbols)} symbols: {' '.join(symbols)}")

    quotes = fetch_yahoo(symbols)
    missing = [s for s in symbols if s not in quotes]
    if missing:
        print(f"Yahoo missed {missing}; trying CoinGecko for any crypto")
        quotes.update(fetch_coingecko(missing))

    out_path = pathlib.Path(args.out)
    # Keep the last good price for anything that failed this run.
    if out_path.exists():
        try:
            previous = json.loads(out_path.read_text()).get("quotes", {})
            for symbol, old in previous.items():
                if symbol not in quotes and isinstance(old, dict) and "price" in old:
                    old["source"] = f"stale:{old.get('source', 'unknown')}"
                    quotes[symbol] = old
        except Exception:
            pass

    if not quotes:
        print("No quotes resolved and no previous file to fall back on.", file=sys.stderr)
        return 1

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for q in quotes.values():
        q.setdefault("as_of", now)
    payload = {"generated_at": now, "quotes": dict(sorted(quotes.items()))}

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n")

    fresh = sum(1 for q in quotes.values() if not str(q.get("source", "")).startswith("stale"))
    print(f"Wrote {out_path}: {len(quotes)} quotes ({fresh} fresh)")
    for symbol, q in sorted(quotes.items()):
        print(f"  {symbol:<8} {q['price']:>12,.2f}  {q.get('source')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
