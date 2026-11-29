/* Monthly DCA for the local engine. Mirrors app/dca.py.
 *
 * Without a server there is no background scheduler, so due plans are executed
 * when the app is opened. Runs stay keyed by (plan, YYYY-MM), so opening the
 * app five times in a day still contributes exactly once.
 */
(function (global) {
  'use strict';

  const L = global.FinanceLocal;
  const { money, qty, normalize, fail, fmt, CASH } = L;

  function createPlan(name, dayOfMonth, fundingRef, enabled) {
    const db = L.load();
    dayOfMonth = Math.max(1, Math.min(28, Number(dayOfMonth || 1)));
    let fundingId = null;
    if (fundingRef !== null && fundingRef !== undefined && fundingRef !== '' && fundingRef !== 0) {
      fundingId = L.getAccount(fundingRef).id;
    }
    const plan = {
      id: L.nextId('plan'), name: (name || 'Monthly DCA').trim() || 'Monthly DCA',
      day_of_month: dayOfMonth, enabled: enabled === false ? 0 : 1,
      funding_account_id: fundingId, created_at: L.nowIso(),
    };
    db.dca_plans.push(plan);
    L.save();
    return planView(plan);
  }

  function updatePlan(planId, patch) {
    const db = L.load();
    const plan = db.dca_plans.find((p) => p.id === Number(planId));
    if (!plan) fail(`No DCA plan with id ${planId}.`);
    if (patch.name !== undefined && patch.name !== null) plan.name = patch.name;
    if (patch.day_of_month !== undefined && patch.day_of_month !== null) {
      plan.day_of_month = Math.max(1, Math.min(28, Number(patch.day_of_month)));
    }
    if (patch.enabled !== undefined && patch.enabled !== null) {
      plan.enabled = patch.enabled ? 1 : 0;
    }
    if (patch.clear_funding) {
      plan.funding_account_id = null;
    } else if (patch.funding_account_id !== undefined && patch.funding_account_id !== null) {
      plan.funding_account_id = L.getAccount(patch.funding_account_id).id;
    }
    L.save();
    return planView(plan);
  }

  function deletePlan(planId) {
    const db = L.load();
    planId = Number(planId);
    db.dca_plans = db.dca_plans.filter((p) => p.id !== planId);
    db.dca_allocations = db.dca_allocations.filter((a) => a.plan_id !== planId);
    db.dca_runs = db.dca_runs.filter((r) => r.plan_id !== planId);
    L.save();
    return { deleted: planId };
  }

  function setAllocation(planId, accountRef, symbol, amount, assetClass, enabled, allocationId) {
    const db = L.load();
    planId = Number(planId);
    const plan = db.dca_plans.find((p) => p.id === planId);
    if (!plan) fail(`No DCA plan with id ${planId}.`);
    const acct = L.getAccount(accountRef);
    symbol = normalize(symbol) || CASH;
    amount = money(amount);
    if (amount < 0) fail('DCA amount cannot be negative.');
    if (!assetClass) {
      assetClass = symbol === CASH ? 'cash' : (L.isCrypto(symbol) ? 'crypto' : 'stock');
    }
    const on = enabled === false ? 0 : 1;

    let row = allocationId
      ? db.dca_allocations.find((a) => a.id === Number(allocationId) && a.plan_id === planId)
      : db.dca_allocations.find((a) => a.plan_id === planId
          && a.account_id === acct.id && a.symbol === symbol);

    if (row) {
      Object.assign(row, {
        account_id: acct.id, symbol, asset_class: assetClass, amount, enabled: on,
      });
    } else {
      db.dca_allocations.push({
        id: L.nextId('alloc'), plan_id: planId, account_id: acct.id, symbol,
        asset_class: assetClass, amount, enabled: on,
      });
    }
    L.save();
    return planView(plan);
  }

  function deleteAllocation(planId, allocationId) {
    const db = L.load();
    planId = Number(planId);
    db.dca_allocations = db.dca_allocations.filter(
      (a) => !(a.id === Number(allocationId) && a.plan_id === planId));
    L.save();
    return planView(db.dca_plans.find((p) => p.id === planId));
  }

  function planView(plan) {
    const db = L.load();
    if (!plan) fail('No DCA plan.');
    const names = Object.fromEntries(db.accounts.map((a) => [a.id, a]));
    const allocations = db.dca_allocations
      .filter((a) => a.plan_id === plan.id)
      .map((a) => Object.assign({}, a, {
        account_name: (names[a.account_id] || {}).name || '',
        account_kind: (names[a.account_id] || {}).kind || '',
      }))
      .sort((x, y) => x.account_name.localeCompare(y.account_name)
        || x.symbol.localeCompare(y.symbol));
    const runs = db.dca_runs
      .filter((r) => r.plan_id === plan.id)
      .sort((a, b) => b.period.localeCompare(a.period))
      .slice(0, 12);
    const current = L.period();
    const ranThisPeriod = runs.some((r) => r.period === current);
    return {
      id: plan.id, name: plan.name, day_of_month: plan.day_of_month,
      enabled: !!plan.enabled,
      funding_account_id: plan.funding_account_id,
      funding_account: plan.funding_account_id
        ? (names[plan.funding_account_id] || {}).name || null : null,
      monthly_total: money(allocations.filter((a) => a.enabled)
        .reduce((s, a) => s + a.amount, 0)),
      allocations, runs,
      current_period: current,
      ran_this_period: ranThisPeriod,
      due: isDue(plan, ranThisPeriod),
    };
  }

  const listPlans = () => L.load().dca_plans.map(planView);

  function getPlan(planId) {
    const plan = L.load().dca_plans.find((p) => p.id === Number(planId));
    if (!plan) fail(`No DCA plan with id ${planId}.`);
    return planView(plan);
  }

  function isDue(plan, alreadyRan, when) {
    const day = (when || new Date()).getDate();
    return !!plan.enabled && !alreadyRan && day >= plan.day_of_month;
  }

  function runPlan(planId, options) {
    options = options || {};
    const db = L.load();
    planId = Number(planId);
    const plan = db.dca_plans.find((p) => p.id === planId);
    if (!plan) fail(`No DCA plan with id ${planId}.`);
    const per = options.period || L.period();

    const existing = db.dca_runs.find((r) => r.plan_id === planId && r.period === per);
    if (existing && !options.force) {
      return {
        plan_id: planId, period: per, skipped: true,
        reason: `Already executed for ${per}.`,
        total: existing.total_amount, steps: existing.steps || [],
      };
    }

    const names = Object.fromEntries(db.accounts.map((a) => [a.id, a.name]));
    const allocs = db.dca_allocations
      .filter((a) => a.plan_id === planId && a.enabled && a.amount > 0)
      .sort((x, y) => (names[x.account_id] || '').localeCompare(names[y.account_id] || '')
        || x.symbol.localeCompare(y.symbol));

    if (!allocs.length) {
      return {
        plan_id: planId, period: per, skipped: true,
        reason: 'Plan has no enabled allocations.', total: 0, steps: [],
      };
    }

    const total = money(allocs.reduce((s, a) => s + a.amount, 0));
    const fundingId = plan.funding_account_id;

    // Fail before moving anything if the funding account cannot cover the month.
    if (fundingId) {
      const needed = money(allocs.filter((a) => a.account_id !== fundingId)
        .reduce((s, a) => s + a.amount, 0));
      const available = L.cashBalance(fundingId);
      if (needed > available + 1e-9) {
        fail(`DCA needs ${fmt(needed)} from ${names[fundingId]} but only `
           + `${fmt(available)} is available. Deposit more cash or lower the amounts.`);
      }
    }

    const steps = [];
    if (options.dryRun) {
      for (const a of allocs) {
        const q = a.symbol === CASH ? null : L.quoteFor(a.symbol);
        steps.push({
          account: names[a.account_id], symbol: a.symbol, amount: money(a.amount),
          price: q ? q.price : null,
          quantity: q && q.price ? qty(a.amount / q.price) : null,
          action: a.symbol === CASH ? 'hold as cash' : 'buy',
        });
      }
      return { plan_id: planId, period: per, dry_run: true, total, steps };
    }

    for (const a of allocs) {
      const amount = money(a.amount);
      const step = { account: names[a.account_id], symbol: a.symbol, amount };
      if (fundingId && a.account_id !== fundingId) {
        L.transfer(fundingId, a.account_id, amount, `DCA ${per}: fund ${step.account}`);
        step.funded_by = 'transfer';
      } else if (!fundingId) {
        L.deposit(a.account_id, amount, `DCA ${per}: contribution to ${step.account}`);
        step.funded_by = 'deposit';
      } else {
        step.funded_by = 'already in funding account';
      }

      if (a.symbol === CASH) {
        step.action = 'hold as cash';
      } else {
        try {
          const res = L.buy(a.account_id, a.symbol, null, amount, null,
            `DCA ${per}: buy ${a.symbol}`);
          Object.assign(step, {
            action: 'buy', quantity: res.quantity, price: res.price, cost: res.cost,
          });
        } catch (e) {
          // Money is already in the account; leave it as cash and say why.
          step.action = 'left as cash';
          step.error = String(e.message || e);
        }
      }
      L.logTx('dca', a.account_id, {
        symbol: a.symbol, amount, note: `DCA ${per} -> ${step.account}`,
      });
      steps.push(step);
    }

    const run = {
      plan_id: planId, period: per, executed_at: L.nowIso(),
      total_amount: total, steps,
    };
    const idx = db.dca_runs.findIndex((r) => r.plan_id === planId && r.period === per);
    if (idx >= 0) db.dca_runs[idx] = run; else db.dca_runs.push(run);
    L.save();
    L.recordHistory();
    return { plan_id: planId, period: per, total, steps, skipped: false };
  }

  /* Called on app open: contributes for any plan whose day has arrived. */
  function runDue(when) {
    const db = L.load();
    const per = L.period(when);
    const results = [];
    for (const plan of db.dca_plans.filter((p) => p.enabled)) {
      const already = db.dca_runs.some((r) => r.plan_id === plan.id && r.period === per);
      if (!isDue(plan, already, when)) continue;
      try {
        results.push(runPlan(plan.id, { period: per }));
      } catch (e) {
        results.push({
          plan_id: plan.id, period: per, error: String(e.message || e), skipped: true,
        });
      }
    }
    return results;
  }

  Object.assign(L, {
    createPlan, updatePlan, deletePlan, setAllocation, deleteAllocation,
    planView, listPlans, getPlan, isDue, runPlan, runDue,
  });
})(typeof window !== 'undefined' ? window : globalThis);
