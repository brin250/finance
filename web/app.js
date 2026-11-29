/* Finance Tracker — dashboard, assistant and DCA manager. */

const state = { data: null, open: new Set(), plan: null, auto: null };

/* ------------------------------------------------------------------ utils */
const $ = (sel) => document.querySelector(sel);
const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') n.className = v;
    else if (k === 'html') n.innerHTML = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined) n.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    n.appendChild(typeof kid === 'string' ? document.createTextNode(kid) : kid);
  }
  return n;
};

const money = (v) => (v < 0 ? '-$' : '$') + Math.abs(v ?? 0).toLocaleString('en-US',
  { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const signed = (v) => (v >= 0 ? '+' : '−') + money(Math.abs(v)).replace('-', '');
const pct = (v) => `${v >= 0 ? '+' : '−'}${Math.abs(v ?? 0).toFixed(2)}%`;
const num = (v) => Number(v).toLocaleString('en-US', { maximumFractionDigits: 8 });
// Shorter form for the phone summary line, where 8dp is unreadable noise.
const qshort = (v) => Number(v).toLocaleString('en-US',
  { maximumFractionDigits: Math.abs(v) >= 1 ? 4 : 6 });
const cls = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : 'muted');

/* In local mode every request is served by the in-page engine instead of a
 * server, so the whole app works as static files with no backend. */
const isLocal = () => !!(window.FINANCE_LOCAL && window.FinanceLocal);

async function api(path, opts = {}) {
  if (isLocal()) return window.FinanceLocal.call(path, opts);
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (res.status === 401) {
    showLock();
    throw new Error(data?.detail || 'Passcode required.');
  }
  if (!res.ok) throw new Error(data?.detail || `Request failed (${res.status})`);
  return data;
}

/* ------------------------------------------------------------------- lock */
function showLock() {
  const lock = $('#lockScreen');
  if (lock) { lock.hidden = false; $('#lockInput')?.focus(); }
}

function hideLock() {
  const lock = $('#lockScreen');
  if (lock) lock.hidden = true;
}

async function unlock(event) {
  event.preventDefault();
  const input = $('#lockInput');
  const btn = $('#lockBtn');
  const err = $('#lockError');
  err.innerHTML = '';
  btn.disabled = true;
  btn.textContent = 'Checking…';
  try {
    const res = await fetch('/api/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ passcode: input.value }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.detail || 'Incorrect passcode.');
    input.value = '';
    hideLock();
    await load(true);
  } catch (e) {
    err.appendChild(el('div', { class: 'notice err' }, e.message));
    input.select();
  }
  btn.disabled = false;
  btn.textContent = 'Unlock';
}

function toast(msg, kind = 'ok') {
  const t = el('div', { class: `toast ${kind}` }, msg);
  $('#toastRoot').appendChild(t);
  setTimeout(() => t.remove(), 4200);
}

/* ------------------------------------------------------------------ load */
async function load(refresh = false) {
  state.data = await api(`/api/dashboard${refresh ? '?refresh=true' : ''}`);
  if (!state.data.accounts.length) {
    await api('/api/seed', { method: 'POST' });
    state.data = await api('/api/dashboard?refresh=true');
  }
  render();
}

function render() {
  const d = state.data;
  $('#netWorth').textContent = money(d.net_worth);
  const day = $('#dayChange');
  day.textContent = `${signed(d.day_change)} (${pct(d.day_change_pct)})`;
  day.className = `v mono ${cls(d.day_change)}`;
  const gain = $('#totalGain');
  gain.textContent = `${signed(d.total_gain)} (${pct(d.total_gain_pct)})`;
  gain.className = `v mono ${cls(d.total_gain)}`;
  $('#totalCash').textContent = money(d.total_cash);
  $('#totalInvested').textContent = money(d.total_invested);

  $('#priceBadge').textContent = d.price_mode === 'mock' ? 'prices: simulated'
    : d.price_mode === 'file' ? 'prices: hourly' : 'prices: live';

  // A symbol with no quote is almost always one missing from symbols.txt.
  const unpriced = [...new Set(d.accounts.flatMap((a) => a.holdings)
    .filter((h) => h.price_source === 'unpriced').map((h) => h.symbol))];
  const warn = $('#unpricedBadge');
  if (warn) {
    warn.hidden = unpriced.length === 0;
    warn.textContent = unpriced.length
      ? `no price for ${unpriced.join(', ')} — add to symbols.txt`
      : '';
  }
  $('#updatedBadge').textContent = d.priced_at
    ? `quotes ${new Date(d.priced_at).toLocaleTimeString()}` : 'no live quotes yet';
  if (d.stale_symbols?.length) {
    $('#updatedBadge').textContent += ` · stale: ${d.stale_symbols.join(', ')}`;
  }
  $('#agentMode').textContent = d.agent_llm
    ? 'rules + Claude fallback' : 'rule-based (set ANTHROPIC_API_KEY for free-form phrasing)';

  drawSpark(d.history);
  drawAllocation(d.allocation);
  renderAccounts(d.accounts);
  renderDca(d.dca_plans, d.accounts);
  renderTransactions(d.recent_transactions);
  renderChips();
}

/* ------------------------------------------------------------------ chart */
const SVG_NS = 'http://www.w3.org/2000/svg';
const svgEl = (tag, attrs = {}, text) => {
  const n = document.createElementNS(SVG_NS, tag);
  Object.entries(attrs).forEach(([k, v]) => n.setAttribute(k, v));
  if (text !== undefined) n.textContent = text;
  return n;
};

function drawSpark(history) {
  const svg = $('#spark');
  svg.innerHTML = '';
  if (!history || history.length < 2) {
    svg.appendChild(svgEl('text', { x: 300, y: 64, 'text-anchor': 'middle',
      fill: 'currentColor', opacity: '.5', 'font-size': '13' },
      'Net-worth trend builds as days go by'));
    return;
  }
  const vals = history.map((h) => h.total);
  const min = Math.min(...vals), max = Math.max(...vals);
  const span = max - min || Math.max(max, 1) * 0.01;
  const x = (i) => (i / (history.length - 1)) * 600;
  const y = (v) => 110 - ((v - min) / span) * 96;
  const line = vals.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
  const rising = vals[vals.length - 1] >= vals[0];
  const color = rising ? 'var(--up)' : 'var(--down)';
  const mk = svgEl;
  svg.appendChild(mk('path', { d: `${line} L600,120 L0,120 Z`, fill: color, opacity: '.12' }));
  svg.appendChild(mk('path', { d: line, fill: 'none', stroke: color,
    'stroke-width': '2', 'stroke-linejoin': 'round' }));
  svg.appendChild(mk('circle', { cx: x(vals.length - 1), cy: y(vals[vals.length - 1]),
    r: '3.5', fill: color }));
}

const CLASS_COLORS = { cash: '#4f8cff', stock: '#29c07a', etf: '#8b6cf5', crypto: '#f0b23c', manual: '#8b9bb4' };

function drawAllocation(alloc) {
  const bar = $('#allocBar'), legend = $('#allocLegend');
  bar.innerHTML = ''; legend.innerHTML = '';
  if (!alloc?.length) return;
  for (const a of alloc) {
    const color = CLASS_COLORS[a.label] || '#8b9bb4';
    bar.appendChild(el('span', { style: `width:${a.pct}%;background:${color}` }));
    legend.appendChild(el('div', {},
      el('i', { style: `background:${color}` }),
      el('span', { class: 'muted' }, `${a.label} ${a.pct.toFixed(1)}% · ${money(a.value)}`)));
  }
}

/* --------------------------------------------------------------- accounts */
function renderAccounts(accounts) {
  const root = $('#accounts');
  root.innerHTML = '';
  if (!accounts.length) {
    root.appendChild(el('div', { class: 'panel empty' }, 'No accounts yet — create one to begin.'));
    return;
  }
  for (const a of accounts) {
    const open = state.open.has(a.id);
    const card = el('div', { class: `acct ${open ? 'open' : ''}` });
    card.appendChild(el('div', {
      class: 'acct-head',
      onclick: () => { state.open.has(a.id) ? state.open.delete(a.id) : state.open.add(a.id); render(); },
    },
      el('div', {},
        el('div', { class: 'acct-name' },
          el('span', { class: 'chev' }, '›'), a.name,
          el('span', { class: 'kind' }, a.kind)),
        el('div', { class: 'acct-sub' },
          `${money(a.cash)} cash · ${money(a.invested)} invested · ${a.weight_pct.toFixed(1)}% of total`)),
      el('div', {},
        el('div', { class: 'acct-total mono' }, money(a.total_value)),
        el('div', { class: `acct-sub mono ${cls(a.day_change)}` },
          `${signed(a.day_change)} today · ${signed(a.gain)} total`)),
    ));
    card.appendChild(el('div', { class: 'acct-meter' },
      el('span', { style: `width:${Math.min(a.weight_pct, 100)}%` })));
    if (open) card.appendChild(holdingsTable(a));
    root.appendChild(card);
  }
}

function holdingsTable(a) {
  const body = el('tbody');
  for (const h of a.holdings) {
    const cash = h.asset_class === 'cash';
    body.appendChild(el('tr', {},
      el('td', { 'data-label': 'Asset' }, el('div', { class: 'sym' }, h.symbol,
        el('small', {}, cash ? 'Cash balance'
          : `${h.name || h.asset_class} · ${h.price_source}`))),
      el('td', { class: 'mono', 'data-label': 'Qty' }, num(h.quantity)),
      el('td', { class: 'mono', 'data-label': 'Price' }, cash ? '—' : money(h.price)),
      el('td', { class: `mono ${cls(h.day_change_pct)}`, 'data-label': 'Today' },
        cash ? '—' : pct(h.day_change_pct)),
      el('td', { class: 'mono', 'data-label': 'Value' }, money(h.value)),
      el('td', { class: `mono ${cls(h.gain)}`, 'data-label': 'Gain' },
        cash ? '—' : `${signed(h.gain)}`),
      // Single-line summary used instead of the separate columns on phones.
      el('td', { class: 'detail mono' }, cash ? ''
        : `${qshort(h.quantity)} @ ${money(h.price)} · ${pct(h.day_change_pct)} today · ${signed(h.gain)}`),
      el('td', { class: 'actions' }, el('div', { class: 'row-actions' },
        el('button', { class: 'btn sm ghost', title: 'Edit',
          onclick: () => editHolding(a, h) }, '✎'),
        cash ? null
          : el('button', { class: 'btn sm ghost danger', title: 'Delete',
              onclick: () => deleteHolding(a, h) }, '×'))),
    ));
  }
  return el('div', { class: 'holdings' },
    el('table', {},
      el('thead', {}, el('tr', {},
        el('th', {}, 'Asset'), el('th', {}, 'Qty'), el('th', {}, 'Price'),
        el('th', {}, 'Today'), el('th', {}, 'Value'), el('th', {}, 'Gain'), el('th', {}, ''))),
      body));
}

async function deleteHolding(a, h) {
  if (!confirm(`Remove ${h.symbol} from ${a.name}?`)) return;
  try {
    await api(`/api/holdings/${h.id}`, { method: 'DELETE' });
    toast(`Removed ${h.symbol} from ${a.name}`);
    await load();
  } catch (e) { toast(e.message, 'err'); }
}

/* ------------------------------------------------------------------- DCA */
function renderDca(plans, accounts) {
  const root = $('#dcaBody');
  root.innerHTML = '';
  if (!plans?.length) {
    root.appendChild(el('div', { class: 'empty' },
      el('div', {}, 'No DCA plan yet.'),
      el('button', { class: 'btn primary', style: 'margin-top:12px', onclick: createPlan },
        'Create monthly plan')));
    return;
  }
  const p = plans[0];
  state.planId = p.id;

  const acctOptions = (sel) => accounts.map((a) =>
    el('option', { value: a.id, ...(a.id === sel ? { selected: '' } : {}) }, a.name));

  root.appendChild(el('div', { class: 'form-row', style: 'margin-bottom:16px' },
    el('div', { class: 'field' }, el('label', {}, 'Plan name'),
      el('input', { class: 'cell', value: p.name, id: 'planName',
        onchange: (e) => patchPlan({ name: e.target.value }) })),
    el('div', { class: 'field' }, el('label', {}, 'Runs on day of month'),
      el('input', { class: 'cell', type: 'number', min: 1, max: 28, value: p.day_of_month,
        onchange: (e) => patchPlan({ day_of_month: Number(e.target.value) }) })),
    el('div', { class: 'field' }, el('label', {}, 'Funded from'),
      el('select', { class: 'cell',
        onchange: (e) => patchPlan(e.target.value
          ? { funding_account_id: Number(e.target.value) }
          : { clear_funding: true }) },
        el('option', { value: '' }, 'External deposit (new money)'),
        acctOptions(p.funding_account_id))),
    el('div', { class: 'field', style: 'flex:0 0 auto' }, el('label', {}, 'Status'),
      el('button', { class: `btn ${p.enabled ? 'primary' : ''}`,
        onclick: () => patchPlan({ enabled: !p.enabled }) },
        p.enabled ? 'Enabled' : 'Paused')),
  ));

  const rows = el('tbody');
  for (const al of p.allocations) {
    rows.appendChild(el('tr', {},
      el('td', { 'data-label': 'Account' }, el('select', { class: 'cell',
        onchange: (e) => saveAlloc(p.id, al, { account_id: Number(e.target.value) }) },
        acctOptions(al.account_id))),
      el('td', { 'data-label': 'Buy each month' }, el('input', { class: 'cell', value: al.symbol,
        onchange: (e) => saveAlloc(p.id, al, { symbol: e.target.value.toUpperCase() || 'USD' }) })),
      el('td', { class: 'num', 'data-label': 'Amount ($)' },
        el('input', { class: 'cell mono', type: 'number', step: '1',
        min: '0', value: al.amount,
        onchange: (e) => saveAlloc(p.id, al, { amount: Number(e.target.value) }) })),
      el('td', { 'data-label': '' }, el('button', { class: `btn sm ${al.enabled ? 'primary' : ''}`,
        onclick: () => saveAlloc(p.id, al, { enabled: !al.enabled }) },
        al.enabled ? 'On' : 'Off')),
      el('td', { class: 'num', 'data-label': '' }, el('button', { class: 'btn sm ghost danger',
        onclick: () => delAlloc(p.id, al.id) }, '×')),
    ));
  }
  root.appendChild(el('table', { class: 'grid dca' },
    el('thead', {}, el('tr', {},
      el('th', {}, 'Account'), el('th', {}, 'Buy each month'),
      el('th', { class: 'num' }, 'Amount ($)'), el('th', {}, ''), el('th', {}, ''))),
    rows));

  root.appendChild(el('div', { class: 'form-row', style: 'margin-top:14px' },
    el('button', { class: 'btn sm', onclick: () => addAllocRow(p.id, accounts[0]?.id) },
      '+ Add allocation'),
    el('div', { style: 'margin-left:auto;text-align:right' },
      el('div', { class: 'muted', style: 'font-size:12px' }, 'Total per month'),
      el('div', { class: 'mono', style: 'font-size:20px;font-weight:650' },
        money(p.monthly_total)))));

  const status = p.ran_this_period
    ? `Already ran for ${p.current_period}.`
    : p.enabled
      ? `Next run on day ${p.day_of_month} of the month${p.due ? ' — due now.' : '.'}`
      : 'Plan is paused.';
  root.appendChild(el('div', { class: `notice ${p.due && !p.ran_this_period ? 'info' : 'info'}` },
    status + (p.funding_account ? ` Funded from ${p.funding_account}.`
      : ' Each run adds new external money.')));

  if (p.runs?.length) {
    const hist = el('tbody');
    for (const r of p.runs) {
      const steps = JSON.parse(r.detail || '[]');
      hist.appendChild(el('tr', {},
        el('td', {}, r.period),
        el('td', { class: 'num mono' }, money(r.total_amount)),
        el('td', { class: 'muted' }, steps.map((s) =>
          s.action === 'buy' ? `${s.symbol} ×${num(s.quantity)}`
            : `${s.symbol} ${s.action}`).join(', ') || '—'),
        el('td', { class: 'muted' }, new Date(r.executed_at + 'Z').toLocaleDateString())));
    }
    root.appendChild(el('h3', { style: 'margin:18px 0 6px' }, 'Run history'));
    root.appendChild(el('table', { class: 'grid' },
      el('thead', {}, el('tr', {}, el('th', {}, 'Month'), el('th', { class: 'num' }, 'Total'),
        el('th', {}, 'Bought'), el('th', {}, 'Executed'))), hist));
  }
}

const patchPlan = async (body) => {
  try { await api(`/api/dca/plans/${state.planId}`, { method: 'PATCH', body }); await load(); }
  catch (e) { toast(e.message, 'err'); }
};
const saveAlloc = async (planId, al, changes) => {
  try {
    await api(`/api/dca/plans/${planId}/allocations`, {
      method: 'POST',
      body: { allocation_id: al.id, account_id: al.account_id, symbol: al.symbol,
              amount: al.amount, enabled: !!al.enabled, ...changes },
    });
    await load();
  } catch (e) { toast(e.message, 'err'); }
};
const delAlloc = async (planId, id) => {
  try { await api(`/api/dca/plans/${planId}/allocations/${id}`, { method: 'DELETE' }); await load(); }
  catch (e) { toast(e.message, 'err'); }
};
const addAllocRow = async (planId, accountId) => {
  if (!accountId) return toast('Create an account first', 'err');
  try {
    await api(`/api/dca/plans/${planId}/allocations`, {
      method: 'POST', body: { account_id: accountId, symbol: 'USD', amount: 100 } });
    await load();
  } catch (e) { toast(e.message, 'err'); }
};
const createPlan = async () => {
  try { await api('/api/dca/plans', { method: 'POST', body: { name: 'Monthly DCA', day_of_month: 1 } }); await load(); }
  catch (e) { toast(e.message, 'err'); }
};

/* ---------------------------------------------------------- transactions */
function renderTransactions(txs) {
  const root = $('#txBody');
  root.innerHTML = '';
  if (!txs?.length) {
    root.appendChild(el('div', { class: 'empty' }, 'Nothing here yet.'));
    return;
  }
  const body = el('tbody');
  for (const t of txs) {
    body.appendChild(el('tr', {},
      el('td', { class: 'muted' }, new Date(t.ts + 'Z').toLocaleString()),
      el('td', {}, el('span', { class: 'kind' }, t.kind)),
      el('td', {}, t.to_account_name ? `${t.account_name} → ${t.to_account_name}`
        : (t.account_name || '—')),
      el('td', {}, t.symbol || '—'),
      el('td', { class: 'num mono' }, t.quantity ? num(t.quantity) : '—'),
      el('td', { class: `num mono ${cls(t.amount)}` }, t.amount ? signed(t.amount) : '—'),
      el('td', { class: 'muted' }, t.note || '')));
  }
  root.appendChild(el('table', { class: 'grid tx' },
    el('thead', {}, el('tr', {}, el('th', {}, 'When'), el('th', {}, 'Type'),
      el('th', {}, 'Account'), el('th', {}, 'Symbol'), el('th', { class: 'num' }, 'Qty'),
      el('th', { class: 'num' }, 'Cash'), el('th', {}, 'Note'))), body));
}

/* ----------------------------------------------------------------- agent */
const EXAMPLES = [
  'buy $500 of VOO in Brokerage',
  'transfer $2,000 from Chequing to TFSA',
  'add 0.25 BTC to Crypto Wallet',
  'sell 10 AAPL from Brokerage',
  'deposit $3,000 into Chequing',
  'what is NVDA worth',
  'set DCA for TFSA VTI to $400',
  'run my DCA now',
];

function renderChips() {
  const root = $('#agentChips');
  root.innerHTML = '';
  for (const ex of EXAMPLES) {
    root.appendChild(el('span', { class: 'chip',
      onclick: () => { $('#agentText').value = ex; sendAgent(); } }, ex));
  }
}

async function sendAgent() {
  const text = $('#agentText').value.trim();
  if (!text) return;
  const out = $('#agentOut');
  out.innerHTML = '';
  out.appendChild(el('div', { class: 'notice info' }, 'Thinking…'));
  try {
    const plan = await api('/api/agent', { method: 'POST', body: { text } });
    state.plan = plan;
    renderPlan(plan);
  } catch (e) {
    out.innerHTML = '';
    out.appendChild(el('div', { class: 'notice err' }, e.message));
  }
}

function renderPlan(plan) {
  const out = $('#agentOut');
  out.innerHTML = '';
  for (const a of plan.answers) out.appendChild(el('div', { class: 'notice ok' }, a));
  for (const e of plan.errors) out.appendChild(el('div', { class: 'notice err' }, e));
  if (!plan.actions.length) return;

  const list = el('ul');
  for (const a of plan.actions) {
    list.appendChild(el('li', {}, a.summary,
      a.warning ? el('span', { class: 'warn' }, ` ⚠ ${a.warning}`) : null));
  }
  out.appendChild(el('div', { class: 'plan' },
    el('strong', {}, plan.source === 'claude' ? 'Planned by Claude' : 'I will:'),
    list,
    el('div', { class: 'plan-actions' },
      el('button', { class: 'btn primary', onclick: confirmPlan }, 'Confirm'),
      el('button', { class: 'btn ghost', onclick: () => { $('#agentOut').innerHTML = ''; } },
        'Cancel'))));
}

async function confirmPlan() {
  try {
    const res = await api('/api/agent/execute',
      { method: 'POST', body: { actions: state.plan.actions } });
    const out = $('#agentOut');
    out.innerHTML = '';
    for (const r of res.results) {
      out.appendChild(el('div', { class: `notice ${r.ok ? 'ok' : 'err'}` },
        r.ok ? `✓ ${r.action} — ${describeResult(r.result)}` : `✗ ${r.action}: ${r.error}`));
    }
    $('#agentText').value = '';
    await load(true);
  } catch (e) { toast(e.message, 'err'); }
}

function describeResult(r) {
  if (Array.isArray(r)) return r.map(describeResult).join('; ');
  if (!r || typeof r !== 'object') return String(r ?? 'done');
  if (r.cost !== undefined) return `${num(r.quantity)} ${r.symbol} @ ${money(r.price)} = ${money(r.cost)}`;
  if (r.proceeds !== undefined) return `sold ${num(r.quantity)} ${r.symbol} for ${money(r.proceeds)}`;
  if (r.from && r.to) return `${money(r.amount)}: ${r.from} → ${r.to}`;
  if (r.cash_balance !== undefined) return `${r.account} cash is now ${money(r.cash_balance)}`;
  if (r.monthly_total !== undefined) return `plan total now ${money(r.monthly_total)}/month`;
  if (r.net_worth !== undefined) return `net worth ${money(r.net_worth)}`;
  if (r.total !== undefined) return `${money(r.total)} deployed for ${r.period}`;
  if (r.quantity !== undefined) return `${r.account}: ${r.symbol} = ${num(r.quantity)}`;
  return 'done';
}

/* ---------------------------------------------------------------- modals */
function modal(title, fields, onSubmit, submitLabel = 'Confirm') {
  const inputs = {};
  const rows = fields.map((f) => {
    let input;
    if (f.type === 'select') {
      input = el('select', { class: 'cell' },
        ...f.options.map((o) => el('option', { value: o.value }, o.label)));
      if (f.value !== undefined) input.value = f.value;
    } else {
      input = el('input', { class: 'cell', type: f.type || 'text',
        step: f.step || 'any', placeholder: f.placeholder || '', value: f.value ?? '' });
    }
    inputs[f.key] = input;
    return el('div', { class: 'form-row' },
      el('div', { class: 'field' }, el('label', {}, f.label), input));
  });

  const root = $('#modalRoot');
  const close = () => { root.innerHTML = ''; };
  const err = el('div');
  const box = el('div', { class: 'modal' },
    el('h2', {}, title), ...rows, err,
    el('div', { class: 'modal-actions' },
      el('button', { class: 'btn ghost', onclick: close }, 'Cancel'),
      el('button', { class: 'btn primary', onclick: async () => {
        const values = {};
        for (const [k, v] of Object.entries(inputs)) values[k] = v.value;
        try {
          await onSubmit(values);
          close();
          await load();
        } catch (e) {
          err.innerHTML = '';
          err.appendChild(el('div', { class: 'notice err' }, e.message));
        }
      } }, submitLabel)));
  root.innerHTML = '';
  root.appendChild(el('div', { class: 'modal-bg',
    onclick: (e) => { if (e.target.classList.contains('modal-bg')) close(); } }, box));
  const first = Object.values(inputs)[0];
  if (first) first.focus();
}

const acctOpts = () => state.data.accounts.map((a) => ({ value: a.id, label: `${a.name} (${money(a.total_value)})` }));
const cashOpts = () => state.data.accounts.map((a) => ({ value: a.id, label: `${a.name} — ${money(a.cash)} cash` }));

function openDeposit() {
  modal('Deposit cash', [
    { key: 'account_id', label: 'Into account', type: 'select', options: acctOpts() },
    { key: 'amount', label: 'Amount ($)', type: 'number', placeholder: '1000' },
    { key: 'note', label: 'Note (optional)', placeholder: 'Paycheque' },
  ], async (v) => {
    await api('/api/cash/deposit', { method: 'POST',
      body: { account_id: Number(v.account_id), amount: Number(v.amount), note: v.note } });
    toast(`Deposited ${money(Number(v.amount))}`);
  }, 'Deposit');
}

function openTransfer() {
  modal('Transfer cash between accounts', [
    { key: 'from_id', label: 'From', type: 'select', options: cashOpts() },
    { key: 'to_id', label: 'To', type: 'select', options: acctOpts() },
    { key: 'amount', label: 'Amount ($)', type: 'number', placeholder: '2000' },
    { key: 'note', label: 'Note (optional)' },
  ], async (v) => {
    await api('/api/cash/transfer', { method: 'POST',
      body: { from_id: Number(v.from_id), to_id: Number(v.to_id),
              amount: Number(v.amount), note: v.note } });
    toast(`Transferred ${money(Number(v.amount))}`);
  }, 'Transfer');
}

function openTrade() {
  modal('Buy or sell', [
    { key: 'side', label: 'Side', type: 'select',
      options: [{ value: 'buy', label: 'Buy' }, { value: 'sell', label: 'Sell' }] },
    { key: 'account_id', label: 'Account', type: 'select', options: cashOpts() },
    { key: 'symbol', label: 'Symbol', placeholder: 'VOO' },
    { key: 'amount', label: 'Dollar amount (leave blank to use quantity)', type: 'number' },
    { key: 'quantity', label: 'Quantity', type: 'number' },
    { key: 'price', label: 'Price override (blank = live price)', type: 'number' },
  ], async (v) => {
    if (!v.amount && !v.quantity) throw new Error('Enter a dollar amount or a quantity.');
    const res = await api(`/api/trade/${v.side}`, { method: 'POST', body: {
      account_id: Number(v.account_id), symbol: v.symbol,
      amount: v.amount ? Number(v.amount) : null,
      quantity: v.quantity ? Number(v.quantity) : null,
      price: v.price ? Number(v.price) : null } });
    toast(`${v.side === 'buy' ? 'Bought' : 'Sold'} ${num(res.quantity)} ${res.symbol} @ ${money(res.price)}`);
  }, 'Execute');
}

function openAddAsset() {
  modal('Record an asset you already own', [
    { key: 'account_id', label: 'Account', type: 'select', options: acctOpts() },
    { key: 'symbol', label: 'Symbol', placeholder: 'AAPL / BTC / MY-HOUSE' },
    { key: 'quantity', label: 'Quantity', type: 'number', placeholder: '10' },
    { key: 'asset_class', label: 'Type', type: 'select', options: [
      { value: '', label: 'Auto-detect' }, { value: 'stock', label: 'Stock' },
      { value: 'etf', label: 'ETF' }, { value: 'crypto', label: 'Crypto' },
      { value: 'manual', label: 'Manual (no live price)' }] },
    { key: 'manual_price', label: 'Manual price (for manual assets)', type: 'number' },
    { key: 'cost_basis', label: 'Cost basis (blank = live value)', type: 'number' },
  ], async (v) => {
    await api('/api/holdings', { method: 'POST', body: {
      account_id: Number(v.account_id), symbol: v.symbol, quantity: Number(v.quantity),
      asset_class: v.asset_class || null,
      manual_price: v.manual_price ? Number(v.manual_price) : null,
      cost_basis: v.cost_basis ? Number(v.cost_basis) : null } });
    toast(`Added ${v.symbol}`);
  }, 'Add');
}

function openNewAccount() {
  modal('New account', [
    { key: 'name', label: 'Name', placeholder: 'Wealthsimple TFSA' },
    { key: 'kind', label: 'Type', type: 'select', options: [
      { value: 'cash', label: 'Cash / bank' }, { value: 'brokerage', label: 'Brokerage' },
      { value: 'retirement', label: 'Retirement' }, { value: 'crypto', label: 'Crypto' }] },
    { key: 'institution', label: 'Institution (optional)' },
  ], async (v) => {
    await api('/api/accounts', { method: 'POST', body: v });
    toast(`Created ${v.name}`);
  }, 'Create');
}

function editHolding(a, h) {
  modal(`Edit ${h.symbol} in ${a.name}`, [
    { key: 'quantity', label: 'Quantity', type: 'number', value: h.quantity },
    { key: 'cost_basis', label: 'Cost basis ($)', type: 'number', value: h.cost_basis },
    { key: 'manual_price', label: 'Manual price (manual assets only)', type: 'number',
      value: h.price_source === 'manual' ? h.price : '' },
  ], async (v) => {
    await api(`/api/holdings/${h.id}`, { method: 'PATCH', body: {
      quantity: v.quantity === '' ? null : Number(v.quantity),
      cost_basis: v.cost_basis === '' ? null : Number(v.cost_basis),
      manual_price: v.manual_price === '' ? null : Number(v.manual_price) } });
    toast(`Updated ${h.symbol}`);
  }, 'Save');
}

/* ------------------------------------------------------------------ wire */
$('#refreshBtn').onclick = async (e) => {
  e.target.disabled = true;
  e.target.textContent = 'Refreshing…';
  try { await load(true); toast('Prices refreshed'); }
  catch (err) { toast(err.message, 'err'); }
  e.target.disabled = false;
  e.target.textContent = 'Refresh prices';
};
$('#autoBtn').onclick = (e) => {
  if (state.auto) {
    clearInterval(state.auto); state.auto = null;
    e.target.textContent = 'Auto-refresh: off';
  } else {
    state.auto = setInterval(() => load(true).catch(() => {}), 60000);
    e.target.textContent = 'Auto-refresh: 60s';
  }
};
$('#agentSend').onclick = sendAgent;
$('#agentText').addEventListener('keydown', (e) => { if (e.key === 'Enter') sendAgent(); });
$('#depositBtn').onclick = openDeposit;
$('#transferBtn').onclick = openTransfer;
$('#tradeBtn').onclick = openTrade;
$('#addAssetBtn').onclick = openAddAsset;
$('#newAcctBtn').onclick = openNewAccount;

function downloadBackup() {
  const json = window.FinanceLocal.exportData();
  const blob = new Blob([json], { type: 'application/json' });
  const a = el('a', {
    href: URL.createObjectURL(blob),
    download: `finance-backup-${new Date().toISOString().slice(0, 10)}.json`,
  });
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  toast('Backup downloaded');
}

function openRestore() {
  const input = el('input', { type: 'file', accept: '.json,application/json' });
  input.onchange = async () => {
    const file = input.files && input.files[0];
    if (!file) return;
    if (!confirm('Restoring replaces everything currently in this app. Continue?')) return;
    try {
      const res = window.FinanceLocal.importData(await file.text());
      toast(`Restored ${res.accounts} accounts`);
      await load();
    } catch (e) { toast(e.message, 'err'); }
  };
  input.click();
}

if ($('#backupBtn')) $('#backupBtn').onclick = downloadBackup;
if ($('#restoreBtn')) $('#restoreBtn').onclick = openRestore;
$('#dcaRunBtn').onclick = async () => {
  if (!state.planId) return toast('No plan yet', 'err');
  try {
    const res = await api(`/api/dca/plans/${state.planId}/run`, { method: 'POST' });
    toast(res.skipped ? res.reason : `DCA ran: ${money(res.total)} deployed`,
      res.skipped ? 'err' : 'ok');
    await load(true);
  } catch (e) { toast(e.message, 'err'); }
};
$('#dcaPreviewBtn').onclick = async () => {
  if (!state.planId) return toast('No plan yet', 'err');
  try {
    const res = await api(`/api/dca/plans/${state.planId}/run?dry_run=true`, { method: 'POST' });
    const lines = (res.steps || []).map((s) =>
      `${s.account}: ${money(s.amount)} → ${s.symbol}` +
      (s.quantity ? ` (~${num(s.quantity)} @ ${money(s.price)})` : ' (held as cash)'));
    modal(`DCA preview — ${res.period}`, [], async () => {}, 'Close');
    const box = document.querySelector('.modal');
    box.insertBefore(el('div', { class: 'notice info' },
      `${money(res.total)} total\n` + lines.join('\n')), box.children[1]);
  } catch (e) { toast(e.message, 'err'); }
};

$('#lockForm')?.addEventListener('submit', unlock);

async function detectMode() {
  if (window.FINANCE_LOCAL !== undefined) return;   // explicitly forced
  try {
    const res = await fetch('api/health', { cache: 'no-store' });
    window.FINANCE_LOCAL = !res.ok;                 // 404 on static hosting
  } catch {
    window.FINANCE_LOCAL = true;                    // no server at all
  }
}

async function boot() {
  await detectMode();
  if (isLocal()) {
    document.querySelectorAll('.local-only').forEach((n) => { n.hidden = false; });
    window.FinanceLocal.load();
    await window.FinanceLocal.refreshPrices();
    // No background scheduler without a server: catch up any due DCA on open.
    const fired = window.FinanceLocal.runDue().filter((r) => !r.skipped);
    await load();
    for (const r of fired) {
      toast(`Monthly DCA ran for ${r.period}: ${money(r.total)} invested`);
    }
    return;
  }
  try {
    const status = await (await fetch('/api/auth/status')).json();
    if (status.required && !status.authenticated) { showLock(); return; }
  } catch { /* fall through and let load() surface the problem */ }
  await load();
}

boot().catch((e) => {
  document.body.innerHTML =
    `<div class="wrap"><div class="panel notice err">${e.message}</div></div>`;
});
