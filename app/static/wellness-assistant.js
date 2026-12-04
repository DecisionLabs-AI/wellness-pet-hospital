// Predefined Q&A ("Quick Insights"). Fixed questions; every answer is calculated at click time from the
// verified data this dashboard already loaded and its active filters (window.wellnessDashboard, set by portal.js).
// No language model, no free text, no network calls.
(() => {
  const page = { '/management': 'management', '/crm': 'crm' }[location.pathname];
  const launcher = document.getElementById('wellness-assistant-open');
  const dialog = document.getElementById('wellness-assistant');
  const list = document.getElementById('wellness-assistant-questions');
  const log = document.getElementById('wellness-assistant-log');
  const history = document.getElementById('wellness-assistant-history');
  if (!page) {
    launcher.hidden = true;
    return;
  }

  const count = (n) => Number(n).toLocaleString('en-US');
  const money = (cents) => 'THB ' + (Number(cents) / 100).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const share = (part, whole) => (whole ? ((part / whole) * 100).toFixed(2) + '%' : '—');
  const plural = (n, word) => `${count(n)} ${word}${n === 1 ? '' : 's'}`;

  // ---- Management: Supabase PostgreSQL warehouse totals already shown on the page ----
  const managementContext = (d, table) => ({
    source: `Supabase PostgreSQL warehouse (verified, read-only) · ${table}`,
    period: `${d.trend?.[0]?.bucket ?? 'Earliest record'} to ${d.totals.through ?? '—'} (all loaded history)`,
    filters: `Branch: ${d.selected_branch.branch_name}`,
  });
  const management = [
    ['What is the total net revenue?', (d) => ({
      answer: `Total net billed revenue is ${money(d.totals.revenue_cents)} for ${d.selected_branch.branch_name}. This is net invoice-line billing, not cash collected.`,
      ...managementContext(d, 'fct_invoice_lines'),
    })],
    ['How many visits were recorded?', (d) => ({
      answer: `${plural(d.totals.visits, 'visit')} were recorded for ${d.selected_branch.branch_name}.`,
      ...managementContext(d, 'fct_visits'),
    })],
    ['What is the customer return rate?', (d) => {
      const r = d.retention;
      return {
        answer: `The 365-day return rate is ${share(r.returned, r.eligible)}: ${count(r.returned)} of ${count(r.eligible)} cohort-eligible pets returned within 365 days of their first completed visit.`,
        ...managementContext(d, 'fct_visits (completed visits)'),
        period: `First completed visits with a full 365-day window ending by ${d.totals.through ?? '—'}`,
      };
    }],
  ];

  // ---- OPS/CRM: the verified ML snapshot and the queue filters currently selected on the page ----
  const noFilters = { search: '', priority: '', risk: '', 'review-state': '', recency: '' };
  const crmAnswer = (b, condition, describe) => {
    const d = b.data;
    if (!d.queue_as_of_date) {
      return { answer: 'The daily follow-up queue has not been refreshed for this snapshot, so follow-up and return counts are not available yet.', ...crmContext(b) };
    }
    // 'history' = every scored pet; each question sets its own queue scope via `condition`.
    const filtered = b.pets({ 'queue-view': 'history' }).filter(condition).length;
    const filters = b.activeFilters();
    const total = filters.length ? b.pets({ 'queue-view': 'history', ...noFilters }).filter(condition).length : null;
    return { answer: describe(filtered) + (total == null ? '' : ` Without the current filters: ${count(total)}.`), ...crmContext(b) };
  };
  const crmContext = (b) => {
    const d = b.data, filters = b.activeFilters();
    return {
      source: `Verified ML snapshot · ${d.model_version ?? '—'} · ${d.branch}`,
      period: `Scored as of ${d.score_as_of_date ?? '—'}; queue through ${d.queue_as_of_date ?? 'not refreshed'}`,
      filters: filters.length ? filters.join(' · ') : `None (all scored pets for ${d.branch})`,
    };
  };
  const crm = [
    ['How many high-risk pets need follow-up?', (b) => crmAnswer(b, (p) => p.is_high_risk && p.is_actionable,
      (n) => `${plural(n, 'high-risk pet')} ${n === 1 ? 'is' : 'are'} in the active follow-up queue (not returned since scoring).`)],
    ['How many P1 pets require immediate attention?', (b) => crmAnswer(b, (p) => p.priority_group === 'P1' && p.is_actionable,
      (n) => `${plural(n, 'P1 pet')} (high risk · high value, review first) ${n === 1 ? 'is' : 'are'} in the active follow-up queue.`)],
    ['How many pets have returned since scoring?', (b) => crmAnswer(b, (p) => Boolean(p.returned_on),
      (n) => `${plural(n, 'scored pet')} ${n === 1 ? 'has' : 'have'} returned since scoring.`)],
  ];

  function answerFor(compute) {
    const bridge = window.wellnessDashboard;
    if (!bridge) return { answer: 'The dashboard data is still loading. Please try again in a moment.' };
    if (bridge.error) return { answer: `The dashboard data could not be loaded: ${bridge.error}` };
    if (bridge.page !== page) return { answer: 'This question is not available on this dashboard.' };
    if (page === 'crm' && !bridge.snapshotAvailable) return { answer: 'No verified CRM snapshot is published for this branch, so there is nothing to count.' };
    try {
      return compute(page === 'management' ? bridge.data : bridge);
    } catch (error) {
      return { answer: 'This answer could not be calculated from the dashboard data.' };
    }
  }

  function bubble(role, text) {
    const item = document.createElement('div');
    item.className = 'wellness-assistant-message ' + role;
    const body = document.createElement('div');
    body.className = 'wellness-assistant-bubble';
    const p = document.createElement('p');
    p.textContent = text;
    body.append(p);
    item.append(body);
    return { item, body };
  }

  // Only the chat history scrolls. Show the newest question and answer together when they fit; otherwise show
  // the whole answer; if the answer alone is taller than the pane, start at its first line.
  function scrollToLatest(questionItem, answerItem) {
    const pane = history.clientHeight, gap = 8;
    const answerTop = answerItem.offsetTop, answerBottom = answerTop + answerItem.offsetHeight;
    let top = questionItem.offsetTop - gap;
    if (answerBottom + gap - top > pane) top = answerItem.offsetHeight + 2 * gap <= pane ? answerBottom + gap - pane : answerTop - gap;
    top = Math.max(0, Math.min(top, history.scrollHeight - pane));
    const smooth = !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    history.scrollTo?.({ top, behavior: smooth ? 'smooth' : 'auto' });
  }

  function ask(question, compute) {
    const result = answerFor(compute);
    const asked = bubble('user', question).item;
    log.append(asked);
    const { item, body } = bubble('bot', result.answer);
    if (result.source) {
      const meta = document.createElement('dl');
      for (const [label, value] of [['Source', result.source], ['Period', result.period], ['Filters', result.filters]]) {
        const term = document.createElement('dt');
        term.textContent = label;
        const detail = document.createElement('dd');
        detail.textContent = value;
        meta.append(term, detail);
      }
      body.append(meta);
    }
    log.append(item);
    scrollToLatest(asked, item);
  }

  for (const [question, compute] of page === 'management' ? management : crm) {
    const item = document.createElement('button');
    item.type = 'button';
    item.textContent = question;
    item.addEventListener('click', () => ask(question, compute));
    list.append(item);
  }

  // The launcher toggles the popup. It opens non-modally so the launcher stays clickable above it.
  launcher.addEventListener('click', () => {
    if (dialog.open) {
      dialog.close();
      return;
    }
    dialog.show();
    launcher.setAttribute('aria-expanded', 'true');
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && dialog.open) dialog.close();
  });
  document.getElementById('wellness-assistant-minimize').addEventListener('click', () => dialog.close());
  document.getElementById('wellness-assistant-close').addEventListener('click', () => {
    log.replaceChildren(); // close starts a fresh conversation; minimize keeps it
    dialog.close();
  });
  dialog.addEventListener('close', () => {
    if (!dialog.open) {
      launcher.setAttribute('aria-expanded', 'false');
      launcher.focus();
    }
  });
})();
