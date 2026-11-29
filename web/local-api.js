/* Routes the dashboard's REST calls to the in-page engine.
 *
 * The UI in app.js is unchanged: it still calls api('/api/dashboard') and so on.
 * In local mode those calls land here instead of going over the network.
 */
(function (global) {
  'use strict';

  const L = global.FinanceLocal;

  const DEMO_ACCOUNTS = [
    ['Chequing', 'cash', 'Main bank'],
    ['High-Interest Savings', 'cash', 'Main bank'],
    ['Brokerage', 'brokerage', 'Wealthsimple'],
    ['TFSA', 'retirement', 'Questrade'],
    ['Crypto Wallet', 'crypto', 'Coinbase'],
  ];
  const DEMO_HOLDINGS = [
    ['Chequing', 'USD', 8500], ['High-Interest Savings', 'USD', 24000],
    ['Brokerage', 'USD', 2500], ['Brokerage', 'VOO', 42],
    ['Brokerage', 'AAPL', 60], ['Brokerage', 'NVDA', 25],
    ['TFSA', 'USD', 1200], ['TFSA', 'VTI', 85], ['TFSA', 'SCHD', 140],
    ['Crypto Wallet', 'BTC', 0.35], ['Crypto Wallet', 'ETH', 4.2],
  ];

  function seed() {
    const db = L.load();
    if (db.accounts.length) return { seeded: false, reason: 'Already has accounts.' };
    for (const [name, kind, inst] of DEMO_ACCOUNTS) L.createAccount(name, kind, 'USD', inst);
    for (const [acct, symbol, quantity] of DEMO_HOLDINGS) {
      if (symbol === L.CASH) L.deposit(acct, quantity, 'Opening balance');
      else L.addHolding(acct, symbol, quantity, null, null, null, null, 'Opening position');
    }
    const plan = L.createPlan('Monthly DCA', 1, L.getAccount('High-Interest Savings').id);
    for (const [acct, symbol, amount] of [
      ['Brokerage', 'VOO', 500], ['Brokerage', 'AAPL', 200], ['TFSA', 'VTI', 300],
      ['Crypto Wallet', 'BTC', 150], ['High-Interest Savings', 'USD', 250],
    ]) L.setAllocation(plan.id, acct, symbol, amount);
    return { seeded: true, accounts: DEMO_ACCOUNTS.length, holdings: DEMO_HOLDINGS.length };
  }

  /* Export / import, since this data lives only in this browser. */
  function exportData() {
    const db = L.load();
    return JSON.stringify({
      exported_at: L.nowIso(), app: 'finance-tracker', version: db.version, data: db,
    }, null, 2);
  }

  function importData(json) {
    let parsed;
    try {
      parsed = typeof json === 'string' ? JSON.parse(json) : json;
    } catch {
      L.fail('That file is not valid JSON.');
    }
    const incoming = parsed && parsed.data ? parsed.data : parsed;
    if (!incoming || !Array.isArray(incoming.accounts) || !Array.isArray(incoming.holdings)) {
      L.fail('That does not look like a Finance Tracker backup.');
    }
    const merged = Object.assign(L.blank(), incoming);
    // Rebuild the id counters so new rows cannot collide with imported ones.
    merged.seq = {
      account: Math.max(1, ...merged.accounts.map((a) => a.id + 1)),
      holding: Math.max(1, ...merged.holdings.map((h) => h.id + 1)),
      tx: Math.max(1, ...(merged.transactions || []).map((t) => t.id + 1)),
      plan: Math.max(1, ...(merged.dca_plans || []).map((p) => p.id + 1)),
      alloc: Math.max(1, ...(merged.dca_allocations || []).map((a) => a.id + 1)),
    };
    L._replace(merged);
    return { imported: true, accounts: merged.accounts.length };
  }

  /* --------------------------------------------------------------- router */
  const routes = [
    ['GET', /^\/api\/health$/, () => ({ ok: true, mode: 'local' })],
    ['GET', /^\/api\/auth\/status$/, () => ({ required: false, authenticated: true })],

    ['GET', /^\/api\/dashboard$/, async (m, body, query) => {
      if (query.get('refresh') === 'true') await L.refreshPrices();
      const snap = L.snapshot();
      L.recordHistory(snap.net_worth);
      snap.dca_plans = L.listPlans();
      snap.recent_transactions = L.transactions(25);
      snap.agent_llm = false;
      snap.price_mode = 'file';
      snap.local_mode = true;
      return snap;
    }],

    ['GET', /^\/api\/accounts$/, () => L.load().accounts],
    ['POST', /^\/api\/accounts$/, (m, b) =>
      L.createAccount(b.name, b.kind, b.currency, b.institution)],
    ['PATCH', /^\/api\/accounts\/(\d+)$/, (m, b) =>
      (b.name ? L.renameAccount(Number(m[1]), b.name) : L.getAccount(Number(m[1])))],
    ['DELETE', /^\/api\/accounts\/(\d+)$/, (m) =>
      ({ deleted: L.deleteAccount(Number(m[1])) })],

    ['POST', /^\/api\/holdings$/, (m, b) =>
      L.addHolding(b.account_id, b.symbol, b.quantity, b.cost_basis,
        b.asset_class, b.name, b.manual_price)],
    ['PATCH', /^\/api\/holdings\/(\d+)$/, (m, b) => {
      const row = L.load().holdings.find((h) => h.id === Number(m[1]));
      if (!row) L.fail('No such holding.');
      return L.setHolding(row.account_id, row.symbol, b.quantity, b.cost_basis,
        b.manual_price, b.name, b.asset_class);
    }],
    ['DELETE', /^\/api\/holdings\/(\d+)$/, (m) => {
      const row = L.load().holdings.find((h) => h.id === Number(m[1]));
      if (!row) L.fail('No such holding.');
      return L.removeHolding(row.account_id, row.symbol);
    }],

    ['POST', /^\/api\/cash\/deposit$/, (m, b) => L.deposit(b.account_id, b.amount, b.note)],
    ['POST', /^\/api\/cash\/withdraw$/, (m, b) => L.withdraw(b.account_id, b.amount, b.note)],
    ['POST', /^\/api\/cash\/transfer$/, (m, b) =>
      L.transfer(b.from_id, b.to_id, b.amount, b.note)],

    ['POST', /^\/api\/trade\/buy$/, (m, b) =>
      L.buy(b.account_id, b.symbol, b.quantity, b.amount, b.price, b.note)],
    ['POST', /^\/api\/trade\/sell$/, (m, b) =>
      L.sell(b.account_id, b.symbol, b.quantity, b.amount, b.price, b.note)],

    ['GET', /^\/api\/quote\/([^/]+)$/, (m) => {
      const q = L.quoteFor(decodeURIComponent(m[1]));
      if (!q) L.fail(`No price found for ${m[1]}.`);
      return Object.assign({}, q, { change_pct: L.changePct(q) });
    }],
    ['POST', /^\/api\/prices\/refresh$/, async () => {
      const res = await L.refreshPrices();
      const snap = L.snapshot();
      L.recordHistory(snap.net_worth);
      return Object.assign({ net_worth: snap.net_worth, priced_at: snap.priced_at,
        stale_symbols: [] }, res);
    }],

    ['GET', /^\/api\/dca\/plans$/, () => L.listPlans()],
    ['POST', /^\/api\/dca\/plans$/, (m, b) =>
      L.createPlan(b.name, b.day_of_month, b.funding_account_id, b.enabled)],
    ['PATCH', /^\/api\/dca\/plans\/(\d+)$/, (m, b) => L.updatePlan(Number(m[1]), b)],
    ['DELETE', /^\/api\/dca\/plans\/(\d+)$/, (m) => L.deletePlan(Number(m[1]))],
    ['POST', /^\/api\/dca\/plans\/(\d+)\/allocations$/, (m, b) =>
      L.setAllocation(Number(m[1]), b.account_id, b.symbol, b.amount,
        b.asset_class, b.enabled, b.allocation_id)],
    ['DELETE', /^\/api\/dca\/plans\/(\d+)\/allocations\/(\d+)$/, (m) =>
      L.deleteAllocation(Number(m[1]), Number(m[2]))],
    ['POST', /^\/api\/dca\/plans\/(\d+)\/run$/, (m, b, q) =>
      L.runPlan(Number(m[1]), { force: q.get('force') === 'true',
        dryRun: q.get('dry_run') === 'true' })],
    ['POST', /^\/api\/dca\/run-due$/, () => L.runDue()],

    ['POST', /^\/api\/agent$/, (m, b) => L.agentParse(b.text)],
    ['POST', /^\/api\/agent\/execute$/, (m, b) => L.agentExecute(b.actions)],

    ['GET', /^\/api\/transactions$/, (m, b, q) =>
      L.transactions(Number(q.get('limit') || 100),
        q.get('account_id') ? Number(q.get('account_id')) : null)],

    ['POST', /^\/api\/seed$/, () => seed()],
    ['GET', /^\/api\/export$/, () => exportData()],
    ['POST', /^\/api\/import$/, (m, b) => importData(b.json)],
  ];

  /* Same contract as fetch-based api(): resolves with data, throws on error. */
  async function call(path, opts) {
    opts = opts || {};
    const method = (opts.method || 'GET').toUpperCase();
    const [rawPath, rawQuery] = String(path).split('?');
    const query = new URLSearchParams(rawQuery || '');
    for (const [verb, pattern, handler] of routes) {
      if (verb !== method) continue;
      const m = pattern.exec(rawPath);
      if (!m) continue;
      try {
        return await handler(m, opts.body || {}, query);
      } catch (e) {
        if (e instanceof L.LedgerError) throw new Error(e.message);
        throw e;
      }
    }
    throw new Error(`No local route for ${method} ${rawPath}`);
  }

  Object.assign(L, { call, seed, exportData, importData });
})(typeof window !== 'undefined' ? window : globalThis);
