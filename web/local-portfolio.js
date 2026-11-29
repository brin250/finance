/* Trades, price resolution and valuation for the local engine.
 * Mirrors app/ledger.py (buy/sell) and app/portfolio.py (snapshot).
 */
(function (global) {
  'use strict';

  const L = global.FinanceLocal;
  const { money, qty, normalize, fail, fmt, CASH } = L;

  /* ---------------------------------------------------------------- prices
   * A phone browser cannot call Yahoo Finance directly (no CORS headers), so
   * quotes come from prices.json, refreshed on a schedule by CI and served
   * from the same origin. Manual assets and cash never need a lookup.
   */
  let pricesUrl = 'prices.json';

  async function refreshPrices() {
    const db = L.load();
    try {
      const res = await fetch(`${pricesUrl}?t=${Date.now()}`, { cache: 'no-store' });
      if (!res.ok) throw new Error(`prices.json returned ${res.status}`);
      const body = await res.json();
      const quotes = body.quotes || body;
      let count = 0;
      for (const [symbol, q] of Object.entries(quotes)) {
        if (!q || typeof q.price !== 'number') continue;
        db.prices[normalize(symbol)] = {
          price: q.price,
          prev_close: typeof q.prev_close === 'number' ? q.prev_close : null,
          name: q.name || '',
          source: q.source || 'file',
          as_of: q.as_of || body.generated_at || L.nowIso(),
        };
        count += 1;
      }
      L.save();
      return { ok: true, updated: count, generated_at: body.generated_at || null };
    } catch (e) {
      // Keep the last known prices rather than zeroing out net worth.
      return { ok: false, error: String(e.message || e), updated: 0 };
    }
  }

  function quoteFor(symbol) {
    const db = L.load();
    const s = normalize(symbol);
    if (s === CASH || s === 'CASH') {
      return { symbol: s, price: 1, prev_close: 1, name: 'US Dollar', source: 'cash' };
    }
    const q = db.prices[s];
    return q ? Object.assign({ symbol: s }, q) : null;
  }

  function changePct(q) {
    if (!q || !q.prev_close) return 0;
    return (q.price - q.prev_close) / q.prev_close * 100;
  }

  function priceForHolding(h) {
    if (h.asset_class === 'cash') return { price: 1, source: 'cash', change: 0 };
    if (h.asset_class === 'manual') {
      return { price: Number(h.manual_price || 0), source: 'manual', change: 0 };
    }
    const q = quoteFor(h.symbol);
    if (q) return { price: q.price, source: q.source, change: changePct(q) };
    if (h.manual_price) {
      return { price: Number(h.manual_price), source: 'manual-fallback', change: 0 };
    }
    return { price: 0, source: 'unpriced', change: 0 };
  }

  /* ---------------------------------------------------------------- trades */
  function resolvePrice(symbol, price) {
    if (price !== null && price !== undefined && price > 0) return Number(price);
    const q = quoteFor(symbol);
    if (!q || !q.price) {
      fail(`No price available for ${normalize(symbol)}. Pass a price, or add it `
         + 'as a manual asset.');
    }
    return q.price;
  }

  function buy(ref, symbol, quantity, amount, price, note, useCash) {
    useCash = useCash !== false;
    const acct = L.getAccount(ref);
    symbol = normalize(symbol);
    if (symbol === CASH) fail('Use deposit or transfer to move cash.');
    if ((quantity === null || quantity === undefined)
        && (amount === null || amount === undefined)) {
      fail('Specify either a quantity or a dollar amount to buy.');
    }
    const unit = resolvePrice(symbol, price);
    if (quantity === null || quantity === undefined) quantity = qty(Number(amount) / unit);
    const cost = money(quantity * unit);
    if (!(quantity > 0)) fail('Buy quantity must be greater than zero.');

    if (useCash) {
      const available = L.cashBalance(acct.id);
      if (cost > available + 1e-9) {
        fail(`${acct.name} has ${fmt(available)} in cash but the purchase costs `
           + `${fmt(cost)}. Deposit or transfer cash first.`);
      }
      L.upsertHolding(acct.id, CASH, -cost, -cost, 'cash', 'Cash');
    }
    L.upsertHolding(acct.id, symbol, quantity, cost);
    L.logTx('buy', acct.id, {
      symbol, quantity, price: unit, amount: useCash ? -cost : 0,
      note: note || `Buy ${quantity} ${symbol} @ ${fmt(unit)}`,
    });
    L.save();
    return {
      account: acct.name, symbol, quantity: qty(quantity), price: unit, cost,
      cash_balance: L.cashBalance(acct.id),
    };
  }

  function sell(ref, symbol, quantity, amount, price, note) {
    const acct = L.getAccount(ref);
    symbol = normalize(symbol);
    const holding = L.getHolding(acct.id, symbol);
    if (!holding || holding.quantity <= 0) {
      fail(`${acct.name} does not hold any ${symbol}.`);
    }
    const unit = holding.asset_class === 'manual'
      ? Number(holding.manual_price || price || 0)
      : resolvePrice(symbol, price);
    if (quantity === null || quantity === undefined) {
      quantity = (amount !== null && amount !== undefined)
        ? qty(Number(amount) / unit)
        : holding.quantity;
    }
    quantity = qty(Math.min(quantity, holding.quantity));
    if (!(quantity > 0)) fail('Sell quantity must be greater than zero.');
    const proceeds = money(quantity * unit);
    L.upsertHolding(acct.id, symbol, -quantity, 0);
    L.upsertHolding(acct.id, CASH, proceeds, proceeds, 'cash', 'Cash');
    L.logTx('sell', acct.id, {
      symbol, quantity: -quantity, price: unit, amount: proceeds,
      note: note || `Sell ${quantity} ${symbol} @ ${fmt(unit)}`,
    });
    L.save();
    return {
      account: acct.name, symbol, quantity: qty(quantity), price: unit, proceeds,
      cash_balance: L.cashBalance(acct.id),
    };
  }

  function addHolding(ref, symbol, quantity, costBasis, assetClass, name, manualPrice, note) {
    const acct = L.getAccount(ref);
    symbol = normalize(symbol);
    quantity = qty(quantity);
    if (!(quantity > 0)) fail('Quantity must be greater than zero.');
    assetClass = (assetClass || L.guessClass(symbol)).toLowerCase();
    if (!L.ASSET_CLASSES.includes(assetClass)) fail(`Unknown asset class '${assetClass}'.`);
    if (costBasis === null || costBasis === undefined) {
      if (assetClass === 'manual') {
        costBasis = money((manualPrice || 0) * quantity);
      } else {
        const q = quoteFor(symbol);
        costBasis = q ? money(q.price * quantity) : 0;
      }
    }
    L.upsertHolding(acct.id, symbol, quantity, money(costBasis), assetClass, name, manualPrice);
    L.logTx('adjust', acct.id, {
      symbol, quantity, price: quantity ? money(costBasis / quantity) : 0,
      note: note || `Added ${quantity} ${symbol} to ${acct.name}`,
    });
    L.save();
    return { account: acct.name, symbol, quantity, cost_basis: money(costBasis) };
  }

  function setHolding(ref, symbol, quantity, costBasis, manualPrice, name, assetClass) {
    const acct = L.getAccount(ref);
    symbol = normalize(symbol);
    const row = L.getHolding(acct.id, symbol);
    if (!row) {
      if (quantity === null || quantity === undefined) {
        fail(`${acct.name} has no ${symbol} holding to edit.`);
      }
      return addHolding(ref, symbol, quantity, costBasis, assetClass, name, manualPrice);
    }
    if (quantity !== null && quantity !== undefined) {
      if (quantity < 0) fail('Quantity cannot be negative.');
      row.quantity = qty(quantity);
    }
    if (costBasis !== null && costBasis !== undefined) row.cost_basis = money(costBasis);
    if (manualPrice !== null && manualPrice !== undefined) row.manual_price = manualPrice;
    if (name) row.name = name;
    if (assetClass) row.asset_class = assetClass;
    row.updated_at = L.nowIso();
    L.logTx('adjust', acct.id, {
      symbol, quantity: row.quantity, note: `Edited ${symbol} in ${acct.name}`,
    });
    L.save();
    return {
      account: acct.name, symbol, quantity: row.quantity,
      cost_basis: row.cost_basis, manual_price: row.manual_price,
    };
  }

  function removeHolding(ref, symbol) {
    const db = L.load();
    const acct = L.getAccount(ref);
    symbol = normalize(symbol);
    if (symbol === CASH) {
      fail('The cash sleeve cannot be deleted; set its quantity to 0 instead.');
    }
    const row = L.getHolding(acct.id, symbol);
    if (!row) fail(`${acct.name} has no ${symbol} holding.`);
    db.holdings = db.holdings.filter((h) => h.id !== row.id);
    L.logTx('adjust', acct.id, {
      symbol, quantity: -row.quantity, note: `Removed ${symbol} from ${acct.name}`,
    });
    L.save();
    return { account: acct.name, symbol, removed_quantity: row.quantity };
  }

  /* ------------------------------------------------------------- valuation */
  function holdingView(h) {
    const { price, source, change } = priceForHolding(h);
    const value = money(h.quantity * price);
    const cost = money(h.cost_basis);
    const prevValue = change ? value / (1 + change / 100) : value;
    return {
      id: h.id, symbol: h.symbol, name: h.name || h.symbol,
      asset_class: h.asset_class, quantity: h.quantity,
      price: Math.round(price * 1e6) / 1e6, price_source: source,
      value, cost_basis: cost,
      gain: money(value - cost),
      gain_pct: cost ? Math.round((value - cost) / cost * 10000) / 100 : 0,
      day_change_pct: Math.round(change * 100) / 100,
      day_change: money(value - prevValue),
      updated_at: h.updated_at,
    };
  }

  function snapshot() {
    const db = L.load();
    const accounts = [...db.accounts].sort((a, b) => a.name.localeCompare(b.name));
    let netWorth = 0; let totalCost = 0; let totalDay = 0; let totalCash = 0;
    const byClass = {}; const bySymbol = {};
    const views = [];

    for (const a of accounts) {
      const rows = db.holdings
        .filter((h) => h.account_id === a.id)
        .map(holdingView)
        .filter((h) => h.quantity !== 0 || h.asset_class === 'cash')
        .sort((x, y) => (x.asset_class === 'cash' ? -1 : y.asset_class === 'cash' ? 1
          : y.value - x.value));

      const total = money(rows.reduce((s, h) => s + h.value, 0));
      const cost = money(rows.reduce((s, h) => s + h.cost_basis, 0));
      const dayChange = money(rows.reduce((s, h) => s + h.day_change, 0));
      const cash = money(rows.filter((h) => h.asset_class === 'cash')
        .reduce((s, h) => s + h.value, 0));

      for (const h of rows) {
        byClass[h.asset_class] = money((byClass[h.asset_class] || 0) + h.value);
        if (h.quantity) {
          const agg = bySymbol[h.symbol] || (bySymbol[h.symbol] = {
            symbol: h.symbol, name: h.name, asset_class: h.asset_class,
            quantity: 0, value: 0, cost_basis: 0, accounts: [],
          });
          agg.quantity = qty(agg.quantity + h.quantity);
          agg.value = money(agg.value + h.value);
          agg.cost_basis = money(agg.cost_basis + h.cost_basis);
          agg.accounts.push(a.name);
        }
      }

      netWorth += total; totalCost += cost; totalDay += dayChange; totalCash += cash;
      views.push({
        id: a.id, name: a.name, kind: a.kind, currency: a.currency,
        institution: a.institution, total_value: total, cost_basis: cost, cash,
        invested: money(total - cash),
        gain: money(total - cost),
        gain_pct: cost ? Math.round((total - cost) / cost * 10000) / 100 : 0,
        day_change: dayChange,
        day_change_pct: (total - dayChange)
          ? Math.round(dayChange / (total - dayChange) * 10000) / 100 : 0,
        holdings: rows,
      });
    }

    netWorth = money(netWorth);
    totalCost = money(totalCost);
    for (const v of views) {
      v.weight_pct = netWorth ? Math.round(v.total_value / netWorth * 10000) / 100 : 0;
    }

    const allocation = Object.entries(byClass)
      .sort((a, b) => b[1] - a[1])
      .map(([label, value]) => ({
        label, value, pct: netWorth ? Math.round(value / netWorth * 10000) / 100 : 0,
      }));

    const top = Object.values(bySymbol).sort((a, b) => b.value - a.value);
    for (const t of top) {
      t.gain = money(t.value - t.cost_basis);
      t.pct = netWorth ? Math.round(t.value / netWorth * 10000) / 100 : 0;
      t.accounts = [...new Set(t.accounts)].sort();
    }

    const pricedAt = Object.values(db.prices)
      .map((q) => q.as_of).filter(Boolean).sort().pop() || '';

    return {
      net_worth: netWorth,
      total_cost_basis: totalCost,
      total_gain: money(netWorth - totalCost),
      total_gain_pct: totalCost
        ? Math.round((netWorth - totalCost) / totalCost * 10000) / 100 : 0,
      day_change: money(totalDay),
      day_change_pct: (netWorth - totalDay)
        ? Math.round(totalDay / (netWorth - totalDay) * 10000) / 100 : 0,
      total_cash: money(totalCash),
      total_invested: money(netWorth - totalCash),
      accounts: views,
      allocation,
      top_holdings: top.slice(0, 12),
      history: history(),
      priced_at: pricedAt,
      stale_symbols: [],
    };
  }

  function recordHistory(total) {
    const db = L.load();
    if (total === undefined) total = snapshot().net_worth;
    const day = L.today();
    const existing = db.history.find((h) => h.day === day);
    if (existing) existing.total = money(total);
    else db.history.push({ day, total: money(total) });
    db.history.sort((a, b) => a.day.localeCompare(b.day));
    if (db.history.length > 400) db.history = db.history.slice(-400);
    L.save();
    return money(total);
  }

  const history = () => L.load().history.slice(-180);

  function transactions(limit, accountId) {
    const db = L.load();
    const names = Object.fromEntries(db.accounts.map((a) => [a.id, a.name]));
    return db.transactions
      .filter((t) => !accountId
        || t.account_id === accountId || t.to_account_id === accountId)
      .slice()
      .reverse()
      .slice(0, limit || 100)
      .map((t) => Object.assign({}, t, {
        account_name: names[t.account_id] || null,
        to_account_name: t.to_account_id ? names[t.to_account_id] || null : null,
      }));
  }

  Object.assign(L, {
    setPricesUrl(u) { pricesUrl = u; },
    refreshPrices, quoteFor, changePct, priceForHolding, resolvePrice,
    buy, sell, addHolding, setHolding, removeHolding,
    holdingView, snapshot, recordHistory, history, transactions,
  });
})(typeof window !== 'undefined' ? window : globalThis);
