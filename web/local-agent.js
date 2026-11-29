/* Plain-English command parsing for the local engine. Mirrors app/agent.py.
 *
 * Deterministic and rule-based, so it needs no API key and runs offline. Every
 * request becomes an explicit action list the user confirms before anything is
 * written.
 */
(function (global) {
  'use strict';

  const L = global.FinanceLocal;
  const { normalize, money, qty, fmt, CASH } = L;

  const STOPWORDS = new Set(['A', 'ALL', 'AN', 'AND', 'ARE', 'AT', 'BUY', 'CASH',
    'DCA', 'DO', 'FOR', 'FROM', 'GET', 'HAS', 'HAVE', 'HOW', 'I', 'IN', 'INTO',
    'IS', 'IT', 'ME', 'MUCH', 'MY', 'NEW', 'NOW', 'OF', 'ON', 'OUT', 'PUT',
    'SELL', 'SET', 'SHARE', 'SHARES', 'SO', 'THE', 'TO', 'UNIT', 'UNITS', 'UP',
    'USD', 'WHAT', 'WITH', 'WORTH', 'ADD', 'MOVE', 'SEND', 'SHOW', 'TOTAL',
    'VALUE', 'ACCOUNT', 'ACCOUNTS', 'PRICE', 'EACH', 'MONTH', 'MONTHLY', 'EVERY',
    'PLAN', 'COIN', 'COINS', 'STOCK', 'STOCKS', 'REMOVE', 'DELETE', 'EDIT',
    'CHANGE', 'UPDATE', 'TRANSFER', 'DEPOSIT', 'REFRESH', 'RUN', 'AM', 'PM', 'S',
    'THAT', 'THEN', 'THIS', 'BE', 'WORTHS']);

  const NUM = '(\\d[\\d,]*(?:\\.\\d+)?|\\.\\d+)';
  const MONEY_RE = new RegExp(`\\$\\s*${NUM}\\s*([kKmM])?|${NUM}\\s*([kKmM])?\\s*(?:dollars?|usd|bucks)\\b`);
  const SYMBOLISH = /^[A-Za-z][A-Za-z0-9.\-]{0,9}$/;
  const VERBS = ['buy', 'sell', 'add', 'deposit', 'withdraw', 'transfer', 'move',
    'set', 'edit', 'change', 'remove', 'delete', 'create', 'open', 'run',
    'refresh', 'price', 'quote', 'what', 'how', 'rename', 'show'];

  const toNum = (raw, suffix) => {
    let v = parseFloat(String(raw).replace(/,/g, ''));
    if (suffix && suffix.toLowerCase() === 'k') v *= 1000;
    if (suffix && suffix.toLowerCase() === 'm') v *= 1000000;
    return v;
  };

  function findMoney(text) {
    const m = MONEY_RE.exec(text);
    if (!m) return { amount: null, span: null };
    const amount = m[1] ? toNum(m[1], m[2]) : toNum(m[3], m[4]);
    return { amount, span: [m.index, m.index + m[0].length] };
  }

  function findNumber(text) {
    const m = new RegExp(NUM).exec(text);
    return m ? toNum(m[1]) : null;
  }

  function matchAccounts(text) {
    const db = L.load();
    const low = text.toLowerCase();
    const found = [];
    const used = [];
    const byLength = [...db.accounts].sort((a, b) => b.name.length - a.name.length);
    for (const a of byLength) {
      const idx = low.indexOf(a.name.toLowerCase());
      if (idx < 0) continue;
      const end = idx + a.name.length;
      if (used.some(([s, e]) => idx < e && end > s)) continue;
      used.push([idx, end]);
      found.push({ name: a.name, id: a.id, pos: idx });
    }
    return found.sort((x, y) => x.pos - y.pos);
  }

  function accountAfter(text, preps) {
    for (const prep of preps) {
      const m = new RegExp(`\\b${prep}\\s+(?:my\\s+|the\\s+|our\\s+)?([A-Za-z0-9 '&\\-]+)`, 'i')
        .exec(text);
      if (!m) continue;
      let phrase = m[1].trim()
        .split(/\b(?:and|then|for|with|at|worth|account)\b/i)[0].trim();
      while (phrase) {
        try {
          return L.getAccount(phrase).id;
        } catch {
          const parts = phrase.split(/\s+/);
          if (parts.length <= 1) break;
          phrase = parts.slice(0, -1).join(' ');
        }
      }
    }
    return null;
  }

  function findSymbol(text, excludeNames) {
    let scrubbed = text;
    for (const name of excludeNames) {
      scrubbed = scrubbed.replace(new RegExp(name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi'), ' ');
    }
    const patterns = [
      /(?:shares?|units?|coins?|stock)\s+(?:of\s+)?([A-Za-z][A-Za-z0-9.\-]{0,9})\b/g,
      new RegExp(`${NUM}\\s*(?:shares?|units?|coins?)?\\s+(?:of\\s+)?([A-Za-z][A-Za-z0-9.\\-]{0,9})\\b`, 'g'),
      /\b(?:of|in|into)\s+([A-Z]{1,5})\b/g,
      /\b([A-Z]{2,5}(?:-USD)?)\b/g,
    ];
    for (const pat of patterns) {
      pat.lastIndex = 0;
      let m;
      while ((m = pat.exec(scrubbed)) !== null) {
        const cand = m[m.length - 1];
        if (!SYMBOLISH.test(cand)) continue;
        const up = cand.toUpperCase();
        if (STOPWORDS.has(up)) continue;
        return up;
      }
    }
    const held = new Set(L.load().holdings.map((h) => h.symbol));
    for (const w of scrubbed.match(/[A-Za-z][A-Za-z0-9.\-]{0,9}/g) || []) {
      const up = w.toUpperCase();
      if (held.has(up) && !STOPWORDS.has(up)) return up;
    }
    return null;
  }

  function splitCommands(text) {
    const parts = text.split(/[\n;]+|\bthen\b/i);
    const out = [];
    for (const part of parts) {
      const chunk = part.trim();
      if (!chunk) continue;
      // Split on 'and' only when a new verb clearly begins.
      out.push(...chunk.split(new RegExp(`\\band\\s+(?=${VERBS.join('|')})`, 'i'))
        .map((p) => p.trim()).filter(Boolean));
    }
    return out.length ? out : [text.trim()];
  }

  const pctStr = (v) => `${v >= 0 ? '+' : ''}${v.toFixed(2)}%`;

  function parseCommand(text) {
    const actions = []; const answers = []; const errors = [];
    const t = text.trim();
    const low = t.toLowerCase();
    const accts = matchAccounts(t);
    const acctNames = accts.map((a) => a.name);
    const { amount } = findMoney(t);
    const nameOf = (id) => (L.load().accounts.find((a) => a.id === id) || {}).name || String(id);

    /* refresh */
    if (/\b(refresh|update)\b.*\b(price|prices|value|values|quote|quotes)\b/.test(low)
        || ['refresh', 'refresh prices', 'update prices'].includes(low)) {
      actions.push({ action: 'refresh_prices', params: {},
        summary: 'Refresh prices and revalue every account.' });
      return { actions, answers, errors };
    }

    /* DCA */
    if (low.includes('dca') || low.includes('dollar cost') || low.includes('dollar-cost')) {
      if (/\b(run|execute|trigger|do)\b/.test(low)) {
        actions.push({ action: 'run_dca', params: { force: /\bagain|force\b/.test(low) },
          summary: 'Run every due monthly DCA plan now.' });
        return { actions, answers, errors };
      }
      if (/\b(set|change|edit|update|make)\b/.test(low) && amount !== null) {
        const target = accts.length ? accts[0].id
          : accountAfter(t, ['to', 'into', 'for', 'in']);
        const symbol = findSymbol(t, acctNames);
        if (target === null) {
          errors.push('Which account should that DCA amount go to? Name an existing account.');
        } else {
          actions.push({
            action: 'set_dca',
            params: { account_id: target, symbol: symbol || CASH, amount },
            summary: `Set monthly DCA to ${fmt(amount)} into ${symbol || 'cash'} in ${nameOf(target)}.`,
          });
        }
        return { actions, answers, errors };
      }
      if (/\b(pause|disable|stop|off)\b/.test(low)) {
        actions.push({ action: 'toggle_dca', params: { enabled: false },
          summary: 'Pause the monthly DCA plan.' });
        return { actions, answers, errors };
      }
      if (/\b(resume|enable|start|on)\b/.test(low)) {
        actions.push({ action: 'toggle_dca', params: { enabled: true },
          summary: 'Enable the monthly DCA plan.' });
        return { actions, answers, errors };
      }
    }

    /* create account */
    const ca = /\b(?:create|open|add)\s+(?:a\s+|an\s+|new\s+)*(cash|brokerage|retirement|crypto)?\s*account\s+(?:called|named|for)?\s*([A-Za-z0-9 '&\-]+)/i.exec(t);
    if (ca) {
      const kind = (ca[1] || 'brokerage').toLowerCase();
      const name = ca[2].trim().replace(/^['"]|['"]$/g, '');
      actions.push({ action: 'create_account', params: { name, kind },
        summary: `Create a new ${kind} account called '${name}'.` });
      return { actions, answers, errors };
    }

    /* transfer */
    if (/\b(transfer|move|send)\b/.test(low) && amount !== null) {
      let src = null; let dst = null;
      if (accts.length >= 2) {
        const fromPos = low.indexOf('from');
        const toPos = Math.max(low.indexOf(' to '), low.indexOf(' into '));
        if (toPos >= 0 && toPos < fromPos) {
          dst = accts[0].id; src = accts[1].id;
        } else {
          src = accts[0].id; dst = accts[1].id;
        }
      } else {
        src = accountAfter(t, ['from', 'out of']);
        dst = accountAfter(t, ['to', 'into']);
      }
      if (src === null || dst === null) {
        errors.push('Transfers need both a source and a destination account, '
          + 'e.g. "transfer $2,000 from Chequing to TFSA".');
      } else {
        actions.push({
          action: 'transfer', params: { from_id: src, to_id: dst, amount },
          summary: `Transfer ${fmt(amount)} from ${nameOf(src)} to ${nameOf(dst)}.`,
        });
      }
      return { actions, answers, errors };
    }

    /* deposit / withdraw */
    if (/\b(deposit|withdraw|top\s*up|pay\s*in|take\s*out)\b/.test(low) && amount !== null) {
      const isWithdraw = /\b(withdraw|take\s*out)\b/.test(low);
      const target = accts.length ? accts[0].id
        : accountAfter(t, ['into', 'to', 'in', 'from']);
      if (target === null) {
        errors.push('Which account? e.g. "deposit $1,000 into Chequing".');
      } else {
        actions.push({
          action: isWithdraw ? 'withdraw' : 'deposit',
          params: { account_id: target, amount },
          summary: `${isWithdraw ? 'Withdraw' : 'Deposit'} ${fmt(amount)} `
            + `${isWithdraw ? 'from' : 'into'} ${nameOf(target)}.`,
        });
      }
      return { actions, answers, errors };
    }

    /* net worth question — must beat the price branch, "net worth" has "worth" */
    if (/\b(net worth|total|how much do i have|portfolio)\b/.test(low)
        && !/\b(buy|sell|add|deposit|transfer|set)\b/.test(low)) {
      const snap = L.snapshot();
      const lines = [`Net worth: ${fmt(snap.net_worth)} (${snap.day_change >= 0 ? '+' : ''}`
        + `${fmt(snap.day_change)} today, ${snap.total_gain >= 0 ? '+' : ''}`
        + `${fmt(snap.total_gain)} all-time).`];
      for (const a of snap.accounts) {
        lines.push(`  • ${a.name}: ${fmt(a.total_value)} (${a.weight_pct.toFixed(1)}% of total)`);
      }
      answers.push(lines.join('\n'));
      return { actions, answers, errors };
    }

    /* price question */
    if (/\b(price|quote|worth|trading at|how much is)\b/.test(low)
        && !/\b(buy|sell|add|deposit|set|transfer)\b/.test(low)) {
      const symbol = findSymbol(t, acctNames);
      if (!symbol) {
        errors.push('Which symbol should I price?');
        return { actions, answers, errors };
      }
      const q = L.quoteFor(symbol);
      if (!q) {
        errors.push(`No price available for ${symbol}.`);
        return { actions, answers, errors };
      }
      const db = L.load();
      const names = Object.fromEntries(db.accounts.map((a) => [a.id, a.name]));
      const held = db.holdings.filter((h) => h.symbol === symbol && h.quantity > 0);
      let line = `${symbol} is ${fmt(q.price)} (${pctStr(L.changePct(q))} today), `
        + `source: ${q.source}.`;
      if (held.length) {
        const totalQ = held.reduce((s, h) => s + h.quantity, 0);
        const where = held.map((h) => `${h.quantity} in ${names[h.account_id]}`).join(', ');
        line += ` You hold ${totalQ} — ${where} — worth ${fmt(totalQ * q.price)}.`;
      }
      answers.push(line);
      return { actions, answers, errors };
    }

    /* remove */
    if (/\b(remove|delete|drop|get rid of)\b/.test(low)) {
      const symbol = findSymbol(t, acctNames);
      const target = accts.length ? accts[0].id : accountAfter(t, ['from', 'in', 'of']);
      if (symbol && target !== null) {
        actions.push({
          action: 'remove_holding', params: { account_id: target, symbol },
          summary: `Remove the entire ${symbol} position from ${nameOf(target)}.`,
          warning: 'This deletes the holding.',
        });
      } else {
        errors.push('Tell me both the symbol and the account, e.g. "remove AAPL from Brokerage".');
      }
      return { actions, answers, errors };
    }

    /* buy / sell / add / edit */
    const isSell = /\b(sell|reduce|trim)\b/.test(low);
    const isBuy = /\b(buy|purchase|invest)\b/.test(low);
    const isEdit = /\b(set|change|edit|update|correct)\b/.test(low);
    const isAdd = /\b(add|i (?:now )?(?:have|own|hold)|record|track)\b/.test(low);

    if (isSell || isBuy || isEdit || isAdd) {
      const symbol = findSymbol(t, acctNames);
      if (!symbol) {
        errors.push('I could not tell which asset you mean. Include a ticker, '
          + 'e.g. "buy 5 VOO in Brokerage".');
        return { actions, answers, errors };
      }
      let target = accts.length ? accts[0].id
        : accountAfter(t, ['in', 'into', 'to', 'from', 'of']);
      if (target === null) {
        const all = L.load().accounts;
        if (all.length === 1) target = all[0].id;
        else {
          errors.push(`Which account holds the ${symbol}? Name one of your accounts.`);
          return { actions, answers, errors };
        }
      }

      let quantity = null;
      const sellAll = /\b(all|everything|entire|whole)\b/.test(low);
      if (amount === null) {
        let scrubbed = t;
        for (const n of acctNames) {
          scrubbed = scrubbed.replace(new RegExp(n.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi'), ' ');
        }
        quantity = findNumber(scrubbed);
      }
      let priceHint = null;
      const pm = new RegExp(`\\b(?:at|@|for)\\s*\\$?\\s*${NUM}\\b`, 'i').exec(t);
      if (pm && amount === null) {
        priceHint = toNum(pm[1]);
        if (quantity !== null && Math.abs(quantity - priceHint) < 1e-9) quantity = null;
      }

      if (isSell) {
        const params = { account_id: target, symbol };
        let desc;
        if (sellAll) {
          params.all = true;
          desc = `Sell the entire ${symbol} position in ${nameOf(target)}`;
        } else if (amount !== null) {
          params.amount = amount;
          desc = `Sell ${fmt(amount)} of ${symbol} in ${nameOf(target)}`;
        } else if (quantity) {
          params.quantity = quantity;
          desc = `Sell ${quantity} ${symbol} from ${nameOf(target)}`;
        } else {
          errors.push(`How much ${symbol} should I sell?`);
          return { actions, answers, errors };
        }
        if (priceHint) params.price = priceHint;
        actions.push({ action: 'sell', params, summary: `${desc}.` });
        return { actions, answers, errors };
      }

      if (isBuy) {
        const params = { account_id: target, symbol };
        let desc;
        if (amount !== null) {
          params.amount = amount;
          desc = `Buy ${fmt(amount)} of ${symbol} in ${nameOf(target)}`;
        } else if (quantity) {
          params.quantity = quantity;
          desc = `Buy ${quantity} ${symbol} in ${nameOf(target)}`;
        } else {
          errors.push(`How much ${symbol} should I buy?`);
          return { actions, answers, errors };
        }
        if (priceHint) params.price = priceHint;
        actions.push({
          action: 'buy', params,
          summary: `${desc}, funded from that account's cash.`,
        });
        return { actions, answers, errors };
      }

      if (isEdit && !isAdd) {
        if (quantity === null && amount === null) {
          errors.push(`What should the ${symbol} position be set to?`);
          return { actions, answers, errors };
        }
        const params = { account_id: target, symbol };
        let desc;
        if (/\bprice\b/.test(low) && (amount !== null || quantity !== null)) {
          params.manual_price = amount !== null ? amount : quantity;
          desc = `Set the manual price of ${symbol} in ${nameOf(target)} to ${fmt(params.manual_price)}`;
        } else {
          params.quantity = quantity !== null ? quantity : amount;
          desc = `Set the ${symbol} position in ${nameOf(target)} to ${params.quantity} units`;
        }
        actions.push({ action: 'set_holding', params, summary: `${desc}.` });
        return { actions, answers, errors };
      }

      // Default: record something already owned, without spending cash.
      const params = { account_id: target, symbol };
      if (quantity === null && amount !== null) {
        const q = L.quoteFor(symbol);
        if (q && q.price) {
          quantity = Math.round(amount / q.price * 1e8) / 1e8;
          params.cost_basis = amount;
        }
      }
      if (!quantity) {
        errors.push(`How many units of ${symbol} should I add?`);
        return { actions, answers, errors };
      }
      params.quantity = quantity;
      if (priceHint) params.cost_basis = Math.round(quantity * priceHint * 100) / 100;
      actions.push({
        action: 'add_holding', params,
        summary: `Record ${quantity} ${symbol} in ${nameOf(target)} `
          + '(no cash is spent — this logs an asset you already own).',
      });
      return { actions, answers, errors };
    }

    errors.push('I did not understand that. Try things like: "buy $500 of VOO in '
      + 'Brokerage", "transfer $2,000 from Chequing to TFSA", "add 0.25 BTC to '
      + 'Crypto Wallet", "what is NVDA worth", or "set DCA for TFSA VTI to $400".');
    return { actions, answers, errors };
  }

  function parse(text) {
    const plan = { text, actions: [], answers: [], errors: [], source: 'rules' };
    for (const cmd of splitCommands(text)) {
      const r = parseCommand(cmd);
      plan.actions.push(...r.actions);
      plan.answers.push(...r.answers);
      plan.errors.push(...r.errors);
    }
    plan.needs_confirmation = plan.actions.length > 0;
    return plan;
  }

  function dispatch(name, p) {
    switch (name) {
      case 'buy':
        return L.buy(p.account_id, p.symbol, p.quantity ?? null, p.amount ?? null, p.price ?? null);
      case 'sell':
        return L.sell(p.account_id, p.symbol, p.all ? null : (p.quantity ?? null),
          p.amount ?? null, p.price ?? null);
      case 'add_holding':
        return L.addHolding(p.account_id, p.symbol, p.quantity, p.cost_basis ?? null,
          p.asset_class ?? null, p.name ?? null, p.manual_price ?? null);
      case 'set_holding':
        return L.setHolding(p.account_id, p.symbol, p.quantity ?? null,
          p.cost_basis ?? null, p.manual_price ?? null, p.name ?? null);
      case 'remove_holding':
        return L.removeHolding(p.account_id, p.symbol);
      case 'deposit':
        return L.deposit(p.account_id, p.amount);
      case 'withdraw':
        return L.withdraw(p.account_id, p.amount);
      case 'transfer':
        return L.transfer(p.from_id, p.to_id, p.amount);
      case 'create_account':
        return L.createAccount(p.name, p.kind || 'brokerage');
      case 'refresh_prices':
        return L.refreshPrices().then(() => ({ net_worth: L.snapshot().net_worth }));
      case 'set_dca': {
        const plans = L.listPlans();
        const planId = plans.length ? plans[0].id : L.createPlan().id;
        return L.setAllocation(planId, p.account_id, p.symbol || CASH, p.amount);
      }
      case 'run_dca': {
        const plans = L.listPlans();
        if (!plans.length) L.fail('No DCA plan configured yet.');
        return plans.map((pl) => L.runPlan(pl.id, { force: !!p.force }));
      }
      case 'toggle_dca': {
        const plans = L.listPlans();
        if (!plans.length) L.fail('No DCA plan configured yet.');
        return plans.map((pl) => L.updatePlan(pl.id, { enabled: p.enabled !== false }));
      }
      default:
        return L.fail(`Unknown action '${name}'.`);
    }
  }

  async function execute(actions) {
    const results = [];
    for (const raw of actions) {
      try {
        results.push({ action: raw.action, ok: true, result: await dispatch(raw.action, raw.params || {}) });
      } catch (e) {
        results.push({ action: raw.action, ok: false, error: String(e.message || e) });
        break;
      }
    }
    L.recordHistory();
    return { results, ok: results.every((r) => r.ok) };
  }

  Object.assign(L, {
    agentParse: parse, agentExecute: execute, agentDispatch: dispatch,
    splitCommands, findSymbol, findMoney, matchAccounts,
  });
})(typeof window !== 'undefined' ? window : globalThis);
