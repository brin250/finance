/* Local engine: everything the FastAPI backend does, running in the page.
 *
 * The dashboard talks to a small router here instead of over the network, so
 * the app works with no server at all. Data lives in this browser only.
 *
 * Semantics deliberately mirror app/ledger.py and app/portfolio.py — cash is a
 * holding, `add` does not spend cash, DCA is idempotent per month. Keep the two
 * in step if you change either.
 */
(function (global) {
  'use strict';

  const KEY = 'finance.v1';
  const CASH = 'USD';

  /* ---------------------------------------------------------------- money */
  const money = (x) => Math.round((Number(x) + Number.EPSILON) * 100) / 100;
  const qty = (x) => Math.round((Number(x) + Number.EPSILON) * 1e8) / 1e8;

  class LedgerError extends Error {}
  const fail = (msg) => { throw new LedgerError(msg); };

  /* -------------------------------------------------------------- storage */
  const blank = () => ({
    version: 1,
    accounts: [],
    holdings: [],
    transactions: [],
    dca_plans: [],
    dca_allocations: [],
    dca_runs: [],
    history: [],
    prices: {},          // symbol -> {price, prev_close, name, source, as_of}
    seq: { account: 1, holding: 1, tx: 1, plan: 1, alloc: 1 },
  });

  let db = null;
  let store = null;      // injected in tests; defaults to localStorage

  function storage() {
    if (store) return store;
    try {
      return global.localStorage || null;
    } catch {
      return null;
    }
  }

  function load() {
    if (db) return db;
    try {
      const raw = storage() && storage().getItem(KEY);
      db = raw ? Object.assign(blank(), JSON.parse(raw)) : blank();
    } catch {
      db = blank();
    }
    return db;
  }

  function save() {
    try {
      if (storage()) storage().setItem(KEY, JSON.stringify(db));
    } catch (e) {
      // Quota or private mode: keep working in memory rather than losing the turn.
      console.warn('Could not persist locally:', e);
    }
  }

  const nextId = (kind) => db.seq[kind]++;
  const nowIso = () => new Date().toISOString();
  const today = () => new Date().toISOString().slice(0, 10);
  const period = (d) => (d || new Date()).toISOString().slice(0, 7);

  /* ------------------------------------------------------------- accounts */
  const ACCOUNT_KINDS = ['cash', 'brokerage', 'retirement', 'crypto'];
  const ASSET_CLASSES = ['cash', 'stock', 'etf', 'crypto', 'manual'];

  function createAccount(name, kind, currency, institution) {
    kind = kind || 'brokerage';
    currency = currency || 'USD';
    institution = institution || '';
    name = (name || '').trim();
    if (!name) fail('Account name is required.');
    kind = kind.toLowerCase();
    if (!ACCOUNT_KINDS.includes(kind)) {
      fail(`Unknown account type '${kind}'. Use one of: ${ACCOUNT_KINDS.join(', ')}.`);
    }
    if (db.accounts.some((a) => a.name.toLowerCase() === name.toLowerCase())) {
      fail(`An account named '${name}' already exists.`);
    }
    const account = {
      id: nextId('account'), name, kind, currency: currency.toUpperCase(),
      institution, created_at: nowIso(),
    };
    db.accounts.push(account);
    // Every account carries a cash sleeve, even at zero.
    db.holdings.push({
      id: nextId('holding'), account_id: account.id, symbol: CASH, name: 'Cash',
      asset_class: 'cash', quantity: 0, cost_basis: 0, manual_price: null,
      updated_at: nowIso(),
    });
    save();
    return account;
  }

  function getAccount(ref) {
    if (ref === null || ref === undefined || ref === '') fail('No account specified.');
    if (typeof ref === 'number' || /^\d+$/.test(String(ref))) {
      const byId = db.accounts.find((a) => a.id === Number(ref));
      if (byId) return byId;
      fail(`No account with id ${ref}.`);
    }
    const name = String(ref).trim().toLowerCase();
    const exact = db.accounts.find((a) => a.name.toLowerCase() === name);
    if (exact) return exact;
    const hits = db.accounts.filter((a) => a.name.toLowerCase().includes(name));
    if (hits.length === 1) return hits[0];
    if (hits.length > 1) {
      fail(`'${ref}' matches several accounts: ${hits.map((h) => h.name).join(', ')}. `
         + 'Be more specific.');
    }
    return fail(`No account matching '${ref}'.`);
  }

  function renameAccount(ref, newName) {
    const acct = getAccount(ref);
    newName = (newName || '').trim();
    if (!newName) fail('New account name is required.');
    acct.name = newName;
    save();
    return acct;
  }

  function deleteAccount(ref) {
    const acct = getAccount(ref);
    db.holdings = db.holdings.filter((h) => h.account_id !== acct.id);
    db.dca_allocations = db.dca_allocations.filter((d) => d.account_id !== acct.id);
    db.accounts = db.accounts.filter((a) => a.id !== acct.id);
    save();
    return acct.name;
  }

  /* ------------------------------------------------------------- holdings */
  const CRYPTO = new Set(['BTC', 'ETH', 'SOL', 'ADA', 'XRP', 'DOGE', 'DOT', 'AVAX',
    'MATIC', 'LINK', 'LTC', 'BCH', 'ATOM', 'UNI', 'NEAR', 'APT', 'ARB', 'OP']);
  const ETFS = new Set(['VOO', 'VTI', 'VT', 'VXUS', 'VEA', 'VWO', 'VUG', 'VTV', 'VYM',
    'VIG', 'VNQ', 'BND', 'BNDX', 'AGG', 'TLT', 'IEF', 'SHY', 'LQD', 'HYG', 'TIP',
    'SPY', 'IVV', 'QQQ', 'QQQM', 'DIA', 'IWM', 'IJH', 'IJR', 'MDY', 'SCHD', 'SCHB',
    'SCHG', 'SCHF', 'SCHX', 'SCHA', 'DGRO', 'SPHD', 'JEPI', 'JEPQ', 'ARKK', 'SOXX',
    'SMH', 'XLK', 'XLF', 'XLE', 'XLV', 'XLY', 'XLP', 'XLI', 'XLU', 'GLD', 'IAU',
    'SLV', 'IBIT', 'FBTC', 'XEQT', 'VEQT', 'VGRO', 'VFV', 'XIC', 'ZSP']);

  const normalize = (s) => (s || '').trim().toUpperCase();
  const isCrypto = (s) => CRYPTO.has(normalize(s)) || normalize(s).endsWith('-USD');

  function guessClass(symbol) {
    const s = normalize(symbol);
    if (s === CASH || s === 'CASH') return 'cash';
    if (isCrypto(s)) return 'crypto';
    if (ETFS.has(s)) return 'etf';
    return 'stock';
  }

  const getHolding = (accountId, symbol) =>
    db.holdings.find((h) => h.account_id === accountId && h.symbol === normalize(symbol));

  function upsertHolding(accountId, symbol, dq, dcost, assetClass, name, manualPrice) {
    symbol = normalize(symbol);
    let row = getHolding(accountId, symbol);
    if (!row) {
      row = {
        id: nextId('holding'), account_id: accountId, symbol, name: name || '',
        asset_class: assetClass || guessClass(symbol), quantity: qty(dq),
        cost_basis: money(dcost),
        manual_price: (manualPrice === undefined ? null : manualPrice),
        updated_at: nowIso(),
      };
      db.holdings.push(row);
      return row;
    }
    const newQ = qty(row.quantity + dq);
    if (newQ < -1e-9) {
      fail(`Not enough ${symbol}: holding is ${row.quantity}, tried to remove ${-dq}.`);
    }
    // Selling reduces cost basis proportionally; buying adds to it.
    row.cost_basis = (dq < 0 && row.quantity > 0)
      ? money(row.cost_basis * (Math.max(newQ, 0) / row.quantity))
      : money(row.cost_basis + dcost);
    row.quantity = Math.max(newQ, 0);
    if (name) row.name = name;
    if (assetClass) row.asset_class = assetClass;
    if (manualPrice !== undefined && manualPrice !== null) row.manual_price = manualPrice;
    row.updated_at = nowIso();
    return row;
  }

  function logTx(kind, accountId, opts) {
    opts = opts || {};
    db.transactions.push({
      id: nextId('tx'), ts: nowIso(), kind, account_id: accountId,
      to_account_id: opts.to_account_id === undefined ? null : opts.to_account_id,
      symbol: normalize(opts.symbol || ''),
      quantity: qty(opts.quantity || 0), price: money(opts.price || 0),
      amount: money(opts.amount || 0), note: opts.note || '',
    });
  }

  const cashBalance = (accountId) => {
    const row = getHolding(accountId, CASH);
    return row ? money(row.quantity) : 0;
  };

  /* --------------------------------------------------------- cash movement */
  function deposit(ref, amount, note) {
    const acct = getAccount(ref);
    amount = money(amount);
    if (!(amount > 0)) fail('Deposit amount must be greater than zero.');
    upsertHolding(acct.id, CASH, amount, amount, 'cash', 'Cash');
    logTx('deposit', acct.id, {
      symbol: CASH, quantity: amount, price: 1, amount,
      note: note || `Deposit into ${acct.name}`,
    });
    save();
    return { account: acct.name, amount, cash_balance: cashBalance(acct.id) };
  }

  function withdraw(ref, amount, note) {
    const acct = getAccount(ref);
    amount = money(amount);
    if (!(amount > 0)) fail('Withdrawal amount must be greater than zero.');
    const available = cashBalance(acct.id);
    if (amount > available + 1e-9) {
      fail(`${acct.name} has ${fmt(available)} in cash, cannot withdraw ${fmt(amount)}.`);
    }
    upsertHolding(acct.id, CASH, -amount, -amount, 'cash', 'Cash');
    logTx('withdraw', acct.id, {
      symbol: CASH, quantity: -amount, price: 1, amount: -amount,
      note: note || `Withdrawal from ${acct.name}`,
    });
    save();
    return { account: acct.name, amount, cash_balance: cashBalance(acct.id) };
  }

  function transfer(fromRef, toRef, amount, note) {
    const src = getAccount(fromRef);
    const dst = getAccount(toRef);
    if (src.id === dst.id) fail('Source and destination accounts must be different.');
    amount = money(amount);
    if (!(amount > 0)) fail('Transfer amount must be greater than zero.');
    const available = cashBalance(src.id);
    if (amount > available + 1e-9) {
      fail(`${src.name} only has ${fmt(available)} in cash, cannot transfer ${fmt(amount)}.`);
    }
    upsertHolding(src.id, CASH, -amount, -amount, 'cash', 'Cash');
    upsertHolding(dst.id, CASH, amount, amount, 'cash', 'Cash');
    logTx('transfer', src.id, {
      symbol: CASH, quantity: amount, price: 1, amount: -amount,
      to_account_id: dst.id, note: note || `Transfer ${src.name} -> ${dst.name}`,
    });
    save();
    return {
      from: src.name, to: dst.name, amount,
      from_cash: cashBalance(src.id), to_cash: cashBalance(dst.id),
    };
  }

  const fmt = (v) => `$${Number(v).toLocaleString('en-US',
    { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

  global.FinanceLocal = {
    KEY, CASH, money, qty, fmt, LedgerError, fail,
    load, save, blank, nextId, nowIso, today, period,
    ACCOUNT_KINDS, ASSET_CLASSES, CRYPTO, ETFS,
    normalize, isCrypto, guessClass,
    createAccount, getAccount, renameAccount, deleteAccount,
    getHolding, upsertHolding, logTx, cashBalance,
    deposit, withdraw, transfer,
    get db() { return db; },
    _setStore(s) { store = s; db = null; },
    _reset() { db = blank(); save(); },
    _replace(next) { db = next; save(); return db; },
  };
})(typeof window !== 'undefined' ? window : globalThis);
