(() => {
  const $ = (id) => document.getElementById(id);
  const out = $('out');
  const dry = new Map();            // invocation -> { t: ms, would: 'send'|'hold'|... }
  let windowMs = 60000, enabled = false, rows = [];

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  const post = (path, body) => fetch(path, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'console' },
    body: JSON.stringify(body),
  });

  function result(label, cls, text, extra) {
    const box = el('div', 'res');
    const head = el('div', 'head');
    head.append(el('span', 'cmd', label), el('span', `badge ${cls}`, text));
    head.append(el('span', 'time', new Date().toLocaleTimeString()));
    box.append(head);
    if (extra) box.append(el('p', 'why', extra));
    out.prepend(box);
    while (out.children.length > 30) out.lastChild.remove();
    return box;
  }

  const inv = (a, input) => (a.arg ? `${a.invocation}:${input.value.trim()}` : a.invocation);
  function fresh(i) {
    const d = dry.get(i);
    return d && Date.now() - d.t <= windowMs ? d : null;
  }

  function refreshButtons() {
    for (const r of rows) {
      const i = inv(r.a, r.input), d = fresh(i);
      r.send.disabled = !(enabled && d && d.would === 'send');
      r.state.textContent = !d ? 'dry run needed'
        : d.would === 'send' ? `ready · ${Math.max(0, Math.ceil((windowMs - (Date.now() - d.t)) / 1000))}s left`
        : `dry run said ${d.would.toUpperCase()}`;
    }
  }

  async function dryRun(r) { await dryRunInv(inv(r.a, r.input)); }

  // returns { would, text } so other panels (the chat) can show the decision inline
  async function dryRunInv(i) {
    let outcome = { would: 'error', text: 'console unreachable' };
    try {
      const resp = await post('/api/call', { tool: 'simulate_invocation', arguments: { invocation: i } });
      if (resp.status === 401) { location.reload(); return; }
      const d = await resp.json();
      if (!resp.ok || !d.ok) {
        outcome = { would: 'error', text: d.error || `HTTP ${resp.status}` };
        result(`dry run ${i}`, 'bad', 'error', outcome.text);
      } else {
        const would = String(d.result.would || '?').toLowerCase();
        dry.set(i, { t: Date.now(), would });
        outcome = { would, text: [d.result.error, d.result.detail].filter(Boolean).join(': ') || 'nothing was sent' };
        result(`dry run ${i}`, would === 'send' ? 'good' : would === 'hold' ? 'warn' : 'bad', would.toUpperCase(), outcome.text);
      }
    } catch (_) {
      result(`dry run ${i}`, 'bad', 'error', 'console unreachable');
    }
    refreshButtons();
    return outcome;
  }

  const dlg = $('confirm');
  let pending = null;
  function askConfirm(r) { askConfirmInv(inv(r.a, r.input)); }

  function askConfirmInv(i) {
    if (!fresh(i)) { refreshButtons(); return; }
    pending = i;
    $('confirm-cmd').textContent = i;
    const w = (dry.get(i) || {}).would;
    $('confirm-why').textContent = w === 'hold'
      ? 'The MDP will hold this until a person approves it with a passkey on the station.'
      : 'The MDP dry run said SEND. This will go to the real hardware.';
    dlg.showModal();
  }
  $('confirm-cancel').addEventListener('click', () => { pending = null; dlg.close(); });
  $('confirm-ok').addEventListener('click', async () => {
    const i = pending; pending = null; dlg.close();
    if (!i) return;
    try {
      const resp = await post('/api/send', { invocation: i, confirm: true });
      if (resp.status === 401) { location.reload(); return; }
      const d = await resp.json();
      dry.delete(i);
      if (resp.ok) {
        // "sent" only means queued; the guard reports what the board really did.
        const oc = String(d.outcome || d.status || 'unknown');
        const good = oc === 'acknowledged';
        const warn = ['pending', 'unacknowledged', 'pending_approval'].includes(oc);
        const label = { acknowledged: 'ACKNOWLEDGED', failed: 'FAILED', unacknowledged: 'NO ACK',
          pending: 'UNCONFIRMED', pending_approval: 'WAITING FOR APPROVAL' }[oc] || oc.toUpperCase();
        let text = `correlation id ${d.correlation_id || 'n/a'}`;
        if (good) text += ' \u2014 confirmed by the board';
        if (oc === 'failed') text += ` \u2014 ${d.reason || 'the board did not get the command'}`;
        if (oc === 'unacknowledged') text += ' \u2014 the board did not confirm in time';
        if (oc === 'pending') text += ' \u2014 no answer yet; check the Audit tab';
        if (d.retried) text += ` \u2014 retried once automatically (${(d.attempts || []).map((a) => a.outcome).join(' then ')})`;
        result(`SENT ${i}`, good ? 'good' : warn ? 'warn' : 'bad', label, text);      } else {
        result(`NOT SENT ${i}`, 'bad', `refused (${resp.status})`, d.error || '');
      }
    } catch (_) {
      result(`NOT SENT ${i}`, 'bad', 'error', 'console unreachable');
    }
    refreshButtons();
  });

  function build(a) {
    const row = el('div', 'arow');
    const lbl = el('div', 'lbl', a.label);
    lbl.append(el('small', '', a.invocation));
    row.append(lbl);
    const input = document.createElement('input');
    if (a.arg) {
      input.type = 'number'; input.min = a.arg.min; input.max = a.arg.max; input.step = 1;
      input.value = a.arg.min === 1 ? 200 : a.arg.min;
      input.setAttribute('aria-label', `${a.label} argument`);
      row.append(input);
      input.addEventListener('input', refreshButtons);
    }
    const dryBtn = el('button', '', 'Dry run'); dryBtn.type = 'button';
    const send = el('button', 'danger', 'Send…'); send.type = 'button'; send.disabled = true;
    const state = el('span', 'state', 'dry run needed');
    row.append(dryBtn, send, state);
    const r = { a, input, send, state };
    dryBtn.addEventListener('click', () => dryRun(r));
    send.addEventListener('click', () => askConfirm(r));
    rows.push(r);
    return row;
  }

  async function loadActions() {
    try {
      const resp = await fetch('/api/actions', { credentials: 'same-origin' });
      const d = await resp.json();
      const off = $('act-off');
      if (!resp.ok) { off.hidden = false; off.textContent = d.error || 'actions unavailable'; return; }
      windowMs = (d.send_window_s || 60) * 1000;
      $('win').textContent = String(d.send_window_s || 60);
      enabled = !!d.enabled && !!d.allowed_here;
      off.hidden = enabled;
      off.textContent = !d.enabled ? 'Sending is switched off on the guard (GUARD_ACTUATION=off).'
        : !d.allowed_here ? 'This console is not allowed to send commands.' : '';
      rows = [];
      $('actions').replaceChildren(...d.allowed.map(build));
      refreshButtons();
    } catch (_) {
      $('act-off').hidden = false; $('act-off').textContent = 'Could not load the command list.';
    }
  }

  async function loadApprovals() {
    try {
      const d = await (await fetch('/api/approvals', { credentials: 'same-origin' })).json();
      const link = $('station-link');
      if (d.station && d.station.startsWith('https://')) { link.href = d.station; link.hidden = false; }
      const box = $('approvals');
      box.replaceChildren();
      const evs = (d.events || []).slice().reverse();
      if (!evs.length) box.append(el('div', 'ap note', 'No approval activity recorded yet.'));
      for (const e of evs.slice(0, 10)) {
        const when = (e.args && e.args.at) || new Date(e.ts * 1000).toISOString().replace('T', ' ').slice(0, 19);
        const row = el('div', 'ap');
        row.append(el('span', 'mono', `${when}  `), el('span', '', e.detail || e.tool));
        if (e.args && e.args.correlation_id) row.append(el('span', 'mono', `  ${e.args.correlation_id}`));
        box.append(row);
      }
    } catch (_) { /* leave the panel as it was */ }
  }

  // used by the chat panel's proposal cards: same dry-run rule, same dialog, same server checks
  window.consoleSend = {
    dry: dryRunInv,
    ask: askConfirmInv,
    ready: (i) => { const d = fresh(i); return !!(d && (d.would === 'send' || (d.would === 'hold' && i.startsWith('press_cell.usb_serial.press_set')))); },
  };

  loadActions();
  loadApprovals();
  setInterval(refreshButtons, 1000);
  setInterval(loadApprovals, 10000);
})();
