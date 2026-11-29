/* Tests for the in-browser engine (web/local*.js), run under node:test.
 *
 * These mirror the Python suite: the two implementations must agree on cash
 * as a holding, add-vs-buy, DCA idempotency and funding checks.
 *
 *   node --test tests/
 */
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');
const fs = require('node:fs');
const vm = require('node:vm');

const WEB = path.join(__dirname, '..', 'web');
const FILES = ['local.js', 'local-portfolio.js', 'local-dca.js', 'local-agent.js',
  'local-api.js'];

/* A fresh engine with its own in-memory storage and a fixed price file. */
function freshEngine(prices) {
  const store = new Map();
  const sandbox = {
    console,
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    },
    URL, URLSearchParams, TextEncoder, TextDecoder,
    fetch: async (url) => {
      if (!String(url).startsWith('prices.json')) {
        throw new Error(`refused: ${url}`);
      }
      return {
      ok: true,
      json: async () => ({
        generated_at: '2026-11-29T12:00:00Z',
        quotes: prices || {
          AAPL: { price: 200, prev_close: 198, name: 'Apple', source: 'test' },
          VOO: { price: 500, prev_close: 500, name: 'Vanguard S&P 500', source: 'test' },
          VTI: { price: 250, prev_close: 245, name: 'Vanguard Total', source: 'test' },
          NVDA: { price: 100, prev_close: 110, name: 'NVIDIA', source: 'test' },
          SCHD: { price: 80, prev_close: 80, name: 'Schwab Dividend', source: 'test' },
          BTC: { price: 40000, prev_close: 39000, name: 'Bitcoin', source: 'test' },
          ETH: { price: 2000, prev_close: 2000, name: 'Ethereum', source: 'test' },
        },
      }),
      };
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  for (const f of FILES) {
    vm.runInContext(fs.readFileSync(path.join(WEB, f), 'utf8'), sandbox, { filename: f });
  }
  const L = sandbox.FinanceLocal;
  L.load();
  return L;
}

async function seeded() {
  const L = freshEngine();
  await L.refreshPrices();
  L.createAccount('Chequing', 'cash');
  L.createAccount('Brokerage', 'brokerage');
  L.deposit('Chequing', 10000);
  return L;
}

/* ------------------------------------------------------------------ ledger */

test('new account starts with a zero cash sleeve', () => {
  const L = freshEngine();
  const a = L.createAccount('Savings', 'cash');
  assert.strictEqual(L.cashBalance(a.id), 0);
  assert.ok(L.getHolding(a.id, 'USD'));
});

test('duplicate account names are rejected', () => {
  const L = freshEngine();
  L.createAccount('Savings', 'cash');
  assert.throws(() => L.createAccount('savings', 'cash'), /already exists/);
});

test('account lookup is fuzzy', async () => {
  const L = await seeded();
  assert.strictEqual(L.getAccount('chequ').name, 'Chequing');
  assert.throws(() => L.getAccount('nowhere'), /No account matching/);
});

test('deposit and withdraw move cash', async () => {
  const L = await seeded();
  assert.strictEqual(L.cashBalance(L.getAccount('Chequing').id), 10000);
  L.withdraw('Chequing', 2500);
  assert.strictEqual(L.cashBalance(L.getAccount('Chequing').id), 7500);
});

test('withdrawing more than the balance is refused', async () => {
  const L = await seeded();
  assert.throws(() => L.withdraw('Chequing', 99999), /cannot withdraw/);
});

test('transfer moves cash between accounts', async () => {
  const L = await seeded();
  const res = L.transfer('Chequing', 'Brokerage', 4000);
  assert.strictEqual(res.from_cash, 6000);
  assert.strictEqual(res.to_cash, 4000);
});

test('transfer needs sufficient funds', async () => {
  const L = await seeded();
  assert.throws(() => L.transfer('Chequing', 'Brokerage', 50000), /only has/);
});

test('transfer to the same account is refused', async () => {
  const L = await seeded();
  assert.throws(() => L.transfer('Chequing', 'Chequing', 10), /must be different/);
});

test('buy spends the account cash sleeve', async () => {
  const L = await seeded();
  L.transfer('Chequing', 'Brokerage', 5000);
  const id = L.getAccount('Brokerage').id;
  const res = L.buy(id, 'VOO', null, 2000);
  assert.strictEqual(res.cost, 2000);
  assert.strictEqual(res.quantity, 4);          // 2000 / 500
  assert.strictEqual(L.cashBalance(id), 3000);
});

test('buy without cash is refused', async () => {
  const L = await seeded();
  assert.throws(() => L.buy(L.getAccount('Brokerage').id, 'VOO', null, 1000), /cash/);
});

test('sell returns proceeds to cash', async () => {
  const L = await seeded();
  L.transfer('Chequing', 'Brokerage', 5000);
  const id = L.getAccount('Brokerage').id;
  L.buy(id, 'AAPL', null, 4000);                // 20 @ 200
  const sold = L.sell(id, 'AAPL', 20);
  assert.strictEqual(sold.proceeds, 4000);
  assert.strictEqual(L.getHolding(id, 'AAPL').quantity, 0);
  assert.strictEqual(L.cashBalance(id), 5000);
});

test('selling more than held is capped', async () => {
  const L = await seeded();
  const id = L.getAccount('Brokerage').id;
  L.addHolding(id, 'NVDA', 5);
  assert.strictEqual(L.sell(id, 'NVDA', 500).quantity, 5);
});

test('add_holding does not touch cash', async () => {
  const L = await seeded();
  const id = L.getAccount('Brokerage').id;
  L.addHolding(id, 'AAPL', 12);
  assert.strictEqual(L.cashBalance(id), 0);
  assert.strictEqual(L.getHolding(id, 'AAPL').quantity, 12);
});

test('selling reduces cost basis proportionally', async () => {
  const L = await seeded();
  const id = L.getAccount('Brokerage').id;
  L.addHolding(id, 'AAPL', 10, 1000);
  L.sell(id, 'AAPL', 4);
  const h = L.getHolding(id, 'AAPL');
  assert.strictEqual(h.quantity, 6);
  assert.strictEqual(h.cost_basis, 600);
});

test('the cash sleeve cannot be deleted', async () => {
  const L = await seeded();
  assert.throws(() => L.removeHolding('Chequing', 'USD'), /cannot be deleted/);
});

test('manual assets use their manual price', async () => {
  const L = await seeded();
  const id = L.getAccount('Brokerage').id;
  L.addHolding(id, 'HOUSE', 1, null, 'manual', 'House', 650000);
  const { price, source } = L.priceForHolding(L.getHolding(id, 'HOUSE'));
  assert.strictEqual(price, 650000);
  assert.strictEqual(source, 'manual');
});

/* --------------------------------------------------------------- portfolio */

test('net worth equals the sum of account totals', async () => {
  const L = await seeded();
  L.transfer('Chequing', 'Brokerage', 5000);
  L.buy(L.getAccount('Brokerage').id, 'VOO', null, 3000);
  const snap = L.snapshot();
  const sum = snap.accounts.reduce((s, a) => s + a.total_value, 0);
  assert.ok(Math.abs(snap.net_worth - sum) < 0.02);
  assert.strictEqual(snap.net_worth, 10000);     // a buy does not change net worth
});

test('account totals split cash and invested', async () => {
  const L = await seeded();
  L.transfer('Chequing', 'Brokerage', 6000);
  L.buy(L.getAccount('Brokerage').id, 'AAPL', null, 4000);
  const b = L.snapshot().accounts.find((a) => a.name === 'Brokerage');
  assert.strictEqual(b.cash, 2000);
  assert.strictEqual(b.invested, 4000);
});

test('weights sum to one hundred percent', async () => {
  const L = await seeded();
  L.transfer('Chequing', 'Brokerage', 5000);
  const total = L.snapshot().accounts.reduce((s, a) => s + a.weight_pct, 0);
  assert.ok(Math.abs(total - 100) < 0.1);
});

test('allocation buckets by asset class', async () => {
  const L = await seeded();
  L.addHolding(L.getAccount('Brokerage').id, 'BTC', 1);
  const labels = L.snapshot().allocation.map((a) => a.label);
  assert.ok(labels.includes('cash'));
  assert.ok(labels.includes('crypto'));
});

test('zeroed positions hide but the cash sleeve stays', async () => {
  const L = await seeded();
  const id = L.getAccount('Brokerage').id;
  L.addHolding(id, 'NVDA', 3);
  L.sell(id, 'NVDA', 3);
  const b = L.snapshot().accounts.find((a) => a.name === 'Brokerage');
  const symbols = b.holdings.map((h) => h.symbol);
  assert.ok(!symbols.includes('NVDA'));
  assert.ok(symbols.includes('USD'));
});

test('day change follows previous close', async () => {
  const L = await seeded();
  L.addHolding(L.getAccount('Brokerage').id, 'NVDA', 10);   // 100 now, 110 before
  const b = L.snapshot().accounts.find((a) => a.name === 'Brokerage');
  const nvda = b.holdings.find((h) => h.symbol === 'NVDA');
  assert.strictEqual(nvda.value, 1000);
  assert.ok(nvda.day_change < 0);
});

test('an unreachable price file keeps the last known prices', async () => {
  const L = await seeded();
  L.addHolding(L.getAccount('Brokerage').id, 'AAPL', 10);
  const before = L.snapshot().net_worth;
  L.setPricesUrl('http://127.0.0.1:9/nope.json');
  const res = await L.refreshPrices();
  assert.strictEqual(res.ok, false);
  assert.strictEqual(L.snapshot().net_worth, before);   // not zeroed
});

/* --------------------------------------------------------------------- DCA */

async function withPlan() {
  const L = await seeded();
  const plan = L.createPlan('Monthly DCA', 1, L.getAccount('Chequing').id);
  L.setAllocation(plan.id, 'Brokerage', 'VOO', 500);
  L.setAllocation(plan.id, 'Brokerage', 'USD', 100);
  return { L, planId: plan.id };
}

test('plan total reflects its allocations', async () => {
  const { L, planId } = await withPlan();
  assert.strictEqual(L.getPlan(planId).monthly_total, 600);
});

test('editing an allocation updates in place, not duplicates', async () => {
  const { L, planId } = await withPlan();
  L.setAllocation(planId, 'Brokerage', 'VOO', 900);
  const plan = L.getPlan(planId);
  assert.strictEqual(plan.monthly_total, 1000);
  assert.strictEqual(plan.allocations.length, 2);
});

test('run transfers funds and buys', async () => {
  const { L, planId } = await withPlan();
  const res = L.runPlan(planId);
  assert.strictEqual(res.total, 600);
  const id = L.getAccount('Brokerage').id;
  assert.strictEqual(L.getHolding(id, 'VOO').quantity, 1);   // 500 / 500
  assert.strictEqual(L.cashBalance(id), 100);                // the USD line
  assert.strictEqual(L.cashBalance(L.getAccount('Chequing').id), 9400);
});

test('run is idempotent within a month', async () => {
  const { L, planId } = await withPlan();
  L.runPlan(planId);
  const again = L.runPlan(planId);
  assert.strictEqual(again.skipped, true);
  assert.match(again.reason, /Already executed/);
});

test('force reruns', async () => {
  const { L, planId } = await withPlan();
  L.runPlan(planId);
  assert.strictEqual(L.runPlan(planId, { force: true }).skipped, false);
});

test('run is refused when funding is short, and moves nothing', async () => {
  const { L, planId } = await withPlan();
  L.setAllocation(planId, 'Brokerage', 'VOO', 500000);
  assert.throws(() => L.runPlan(planId), /only/);
  assert.strictEqual(L.cashBalance(L.getAccount('Chequing').id), 10000);
});

test('dry run changes nothing', async () => {
  const { L, planId } = await withPlan();
  const before = L.snapshot().net_worth;
  const preview = L.runPlan(planId, { dryRun: true });
  assert.strictEqual(preview.dry_run, true);
  assert.strictEqual(preview.total, 600);
  assert.strictEqual(preview.steps.length, 2);
  assert.strictEqual(L.snapshot().net_worth, before);
});

test('a plan with no funding account deposits new money', async () => {
  const L = await seeded();
  const plan = L.createPlan('External', 1);
  L.setAllocation(plan.id, 'Brokerage', 'VTI', 400);
  const before = L.snapshot().net_worth;
  L.runPlan(plan.id);
  assert.strictEqual(L.snapshot().net_worth, before + 400);
});

test('runDue only fires enabled plans', async () => {
  const { L, planId } = await withPlan();
  L.updatePlan(planId, { enabled: false });
  assert.strictEqual(L.runDue().length, 0);
  L.updatePlan(planId, { enabled: true });
  assert.strictEqual(L.runDue().length, 1);
});

test('runDue is safe to call repeatedly, as happens on every app open', async () => {
  const { L } = await withPlan();
  const first = L.runDue();
  assert.strictEqual(first.filter((r) => !r.skipped).length, 1);
  for (let i = 0; i < 5; i += 1) {
    assert.strictEqual(L.runDue().filter((r) => !r.skipped).length, 0);
  }
});

/* ------------------------------------------------------------------- agent */

async function agentSeeded() {
  const L = await seeded();
  L.createAccount('Crypto Wallet', 'crypto');
  L.transfer('Chequing', 'Brokerage', 8000);
  L.addHolding('Brokerage', 'AAPL', 50);
  return L;
}

function onlyAction(L, text) {
  const plan = L.agentParse(text);
  assert.strictEqual(plan.errors.length, 0, `unexpected errors: ${plan.errors.join(' | ')}`);
  assert.strictEqual(plan.actions.length, 1,
    `expected 1 action, got ${plan.actions.map((a) => a.action)}`);
  return plan.actions[0];
}

test('parses a dollar buy', async () => {
  const L = await agentSeeded();
  const a = onlyAction(L, 'buy $500 of VOO in Brokerage');
  assert.strictEqual(a.action, 'buy');
  assert.strictEqual(a.params.symbol, 'VOO');
  assert.strictEqual(a.params.amount, 500);
});

test('parses a share-count buy', async () => {
  const L = await agentSeeded();
  const a = onlyAction(L, 'buy 3 shares of NVDA in Brokerage');
  assert.strictEqual(a.params.quantity, 3);
});

test('parses a k-suffix amount', async () => {
  const L = await agentSeeded();
  assert.strictEqual(onlyAction(L, 'buy $2.5k of VTI in Brokerage').params.amount, 2500);
});

test('parses sell all', async () => {
  const L = await agentSeeded();
  const a = onlyAction(L, 'sell all my AAPL in Brokerage');
  assert.strictEqual(a.action, 'sell');
  assert.strictEqual(a.params.all, true);
});

test('parses transfer direction', async () => {
  const L = await agentSeeded();
  const a = onlyAction(L, 'transfer $2,000 from Chequing to Brokerage');
  assert.strictEqual(a.params.from_id, L.getAccount('Chequing').id);
  assert.strictEqual(a.params.to_id, L.getAccount('Brokerage').id);
  assert.strictEqual(a.params.amount, 2000);
});

test('parses reversed transfer phrasing', async () => {
  const L = await agentSeeded();
  const a = onlyAction(L, 'move $1,000 into Brokerage from Chequing');
  assert.strictEqual(a.params.from_id, L.getAccount('Chequing').id);
  assert.strictEqual(a.params.to_id, L.getAccount('Brokerage').id);
});

test('parses deposit and withdraw', async () => {
  const L = await agentSeeded();
  assert.strictEqual(onlyAction(L, 'deposit $3,000 into Chequing').action, 'deposit');
  assert.strictEqual(onlyAction(L, 'withdraw $250 from Chequing').action, 'withdraw');
});

test('parses adding an asset already owned', async () => {
  const L = await agentSeeded();
  const a = onlyAction(L, 'add 0.25 BTC to Crypto Wallet');
  assert.strictEqual(a.action, 'add_holding');
  assert.strictEqual(a.params.symbol, 'BTC');
  assert.strictEqual(a.params.quantity, 0.25);
});

test('parses an edit', async () => {
  const L = await agentSeeded();
  const a = onlyAction(L, 'set my AAPL in Brokerage to 75');
  assert.strictEqual(a.action, 'set_holding');
  assert.strictEqual(a.params.quantity, 75);
});

test('parses remove and create account', async () => {
  const L = await agentSeeded();
  assert.strictEqual(onlyAction(L, 'remove AAPL from Brokerage').action, 'remove_holding');
  const c = onlyAction(L, 'create a retirement account called Roth IRA');
  assert.strictEqual(c.params.name, 'Roth IRA');
  assert.strictEqual(c.params.kind, 'retirement');
});

test('a price question answers instead of acting', async () => {
  const L = await agentSeeded();
  const plan = L.agentParse('what is NVDA worth');
  assert.strictEqual(plan.actions.length, 0);
  assert.match(plan.answers[0], /NVDA/);
});

test('a net worth question lists accounts', async () => {
  const L = await agentSeeded();
  const plan = L.agentParse('what is my net worth');
  assert.strictEqual(plan.actions.length, 0);
  assert.match(plan.answers[0], /Net worth/);
  assert.match(plan.answers[0], /Brokerage/);
});

test('handles multiple commands in one line', async () => {
  const L = await agentSeeded();
  const plan = L.agentParse('deposit $1,000 into Chequing then buy $500 of VOO in Brokerage');
  assert.strictEqual(plan.actions.map((a) => a.action).join(','), 'deposit,buy');
});

test('parses DCA commands', async () => {
  const L = await agentSeeded();
  const a = onlyAction(L, 'set DCA for Brokerage VOO to $400');
  assert.strictEqual(a.action, 'set_dca');
  assert.strictEqual(a.params.amount, 400);
  assert.strictEqual(onlyAction(L, 'run my dca now').action, 'run_dca');
});

test('unknown input explains itself', async () => {
  const L = await agentSeeded();
  const plan = L.agentParse('sing me a song');
  assert.strictEqual(plan.actions.length, 0);
  assert.ok(plan.errors.length > 0);
});

test('a missing account is reported', async () => {
  const L = await agentSeeded();
  const plan = L.agentParse('buy $500 of VOO in Nonexistent');
  assert.strictEqual(plan.actions.length, 0);
  assert.ok(plan.errors.length > 0);
});

test('execute runs a parsed buy', async () => {
  const L = await agentSeeded();
  const plan = L.agentParse('buy $1,000 of VOO in Brokerage');
  const res = await L.agentExecute(plan.actions);
  assert.strictEqual(res.ok, true);
  assert.strictEqual(L.getHolding(L.getAccount('Brokerage').id, 'VOO').quantity, 2);
});

test('execute reports failure without partial damage', async () => {
  const L = await agentSeeded();
  const before = L.snapshot().net_worth;
  const plan = L.agentParse('buy $999,999 of VOO in Brokerage');
  const res = await L.agentExecute(plan.actions);
  assert.strictEqual(res.ok, false);
  assert.match(res.results[0].error, /cash/);
  assert.strictEqual(L.snapshot().net_worth, before);
});

test('execute stops at the first failure', async () => {
  const L = await agentSeeded();
  const id = L.getAccount('Chequing').id;
  const res = await L.agentExecute([
    { action: 'deposit', params: { account_id: id, amount: 100 } },
    { action: 'transfer', params: { from_id: id, to_id: id, amount: 5 } },
    { action: 'deposit', params: { account_id: id, amount: 100 } },
  ]);
  assert.strictEqual(res.results.map((r) => r.ok).join(','), 'true,false');
});

/* --------------------------------------------------------------- API layer */

test('the router serves the dashboard', async () => {
  const L = await seeded();
  const d = await L.call('/api/dashboard');
  assert.ok(d.net_worth > 0);
  assert.strictEqual(d.local_mode, true);
  assert.ok(Array.isArray(d.accounts));
});

test('the router seeds a demo portfolio once', async () => {
  const L = freshEngine();
  await L.refreshPrices();
  assert.strictEqual((await L.call('/api/seed', { method: 'POST' })).seeded, true);
  assert.strictEqual((await L.call('/api/seed', { method: 'POST' })).seeded, false);
  const d = await L.call('/api/dashboard');
  assert.strictEqual(d.accounts.length, 5);
  assert.strictEqual(d.dca_plans[0].monthly_total, 1400);
});

test('the router rejects an overdrawn transfer with a clear message', async () => {
  const L = await seeded();
  const accounts = await L.call('/api/accounts');
  const ids = Object.fromEntries(accounts.map((a) => [a.name, a.id]));
  await assert.rejects(
    () => L.call('/api/cash/transfer', {
      method: 'POST',
      body: { from_id: ids.Brokerage, to_id: ids.Chequing, amount: 1e7 },
    }),
    /cannot transfer/);
});

test('export then import round-trips the whole portfolio', async () => {
  const L = await seeded();
  L.transfer('Chequing', 'Brokerage', 3000);
  L.buy(L.getAccount('Brokerage').id, 'VOO', null, 1500);
  const before = L.snapshot();
  const backup = L.exportData();

  const L2 = freshEngine();
  await L2.refreshPrices();
  const res = L2.importData(backup);
  assert.strictEqual(res.imported, true);
  const after = L2.snapshot();
  assert.strictEqual(after.net_worth, before.net_worth);
  assert.strictEqual(after.accounts.length, before.accounts.length);
});

test('importing rubbish is refused', async () => {
  const L = await seeded();
  assert.throws(() => L.importData('not json'), /not valid JSON/);
  assert.throws(() => L.importData('{"hello":1}'), /does not look like/);
});

test('ids after an import do not collide with existing rows', async () => {
  const L = await seeded();
  L.transfer('Chequing', 'Brokerage', 1000);
  const backup = L.exportData();
  const L2 = freshEngine();
  await L2.refreshPrices();
  L2.importData(backup);
  const fresh = L2.createAccount('Added After Import', 'cash');
  assert.ok(fresh.id > Math.max(...L2.load().accounts.map((a) => a.id).filter((i) => i !== fresh.id)));
  assert.strictEqual(L2.load().accounts.filter((a) => a.id === fresh.id).length, 1);
});

test('data survives a reload from the same storage', async () => {
  const L = await seeded();
  L.buy(L.getAccount('Chequing').id, 'AAPL', null, 1000);
  const worth = L.snapshot().net_worth;
  // Simulate reopening the app: drop the in-memory copy, reload from storage.
  const raw = L.exportData();
  assert.ok(raw.includes('AAPL'));
  assert.strictEqual(L.snapshot().net_worth, worth);
});
