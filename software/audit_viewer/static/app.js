(() => {
  const $ = (id) => document.getElementById(id);
  const BAD = /(broken|down|reject|unauthor|denied|fail|refus|rate_limited|error|violation|stale|expired)/i;
  const WARN = /(held|duplicate|pending|needs_review|disregard)/i;
  const GOOD = /^(ok|observed|submitted|approved|done|sent|verified)$/i;
  let events = [], paused = false;
  const picked = new Set();

  const when = (e) => (e.args && e.args.at) ||
    new Date(e.ts * 1000).toISOString().replace('T', ' ').slice(0, 19);
  const corr = (e) => (e.args && e.args.correlation_id) || '';
  const device = (e) => (e.args && (e.args.device_id || (e.args.data && e.args.data.device_id))) || '';
  const severity = (e) => {
    const s = `${e.status} ${e.tool}`;
    return BAD.test(s) ? 'bad' : WARN.test(s) ? 'warn' : GOOD.test(e.status) ? 'good' : '';
  };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function filtered() {
    const q = $('q').value.trim().toLowerCase();
    const src = $('source').value, grp = $('group').value, sev = $('severity').value;
    return events.filter((e) => {
      if (src && e.client !== src) return false;
      if (grp && !e.tool.startsWith(grp)) return false;
      if (sev === 'bad' && severity(e) !== 'bad') return false;
      if (q) {
        const hay = `${e.tool} ${e.client} ${device(e)} ${corr(e)} ${e.detail} ${e.status}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function render() {
    const rows = filtered();
    const tb = $('rows');
    tb.replaceChildren();
    for (const e of rows) {
      const sev = severity(e);
      const tr = el('tr', sev === 'bad' ? 'bad' : sev === 'warn' ? 'warn' : '');
      const pick = el('td');
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.setAttribute('aria-label', 'Add to claims list');
      cb.checked = picked.has(e.hash);
      cb.addEventListener('change', () => {
        cb.checked ? picked.add(e.hash) : picked.delete(e.hash);
        $('picked').textContent = picked.size;
      });
      pick.append(cb);
      const c = el('td', 'mono corr', corr(e));
      c.title = 'Click to copy';
      c.addEventListener('click', () => navigator.clipboard && corr(e) && navigator.clipboard.writeText(corr(e)));
      const st = el('td'); st.append(el('span', `badge ${sev}`, e.status));
      tr.append(pick, el('td', 'mono', when(e)), el('td', '', e.client), el('td', 'mono', e.tool),
        el('td', 'mono', device(e)), c, st, el('td', 'detail', e.detail || ''));
      tb.append(tr);
    }
    $('count').textContent = `${rows.length} of ${events.length} records` + (paused ? ' (paused)' : '');
  }

  function fillSources() {
    const sel = $('source'), keep = sel.value;
    const names = [...new Set(events.map((e) => e.client))].sort();
    sel.replaceChildren(new Option('All sources', ''), ...names.map((n) => new Option(n, n)));
    sel.value = names.includes(keep) ? keep : '';
  }

  function chip(text, cls) { return el('span', `chip ${cls || ''}`, text); }

  async function loadStatus() {
    try {
      const r = await fetch('/api/status', { credentials: 'same-origin' });
      const s = await r.json();
      const chips = [];
      const ok = s.verify && s.verify.ok;
      chips.push(chip(`our chain ${ok ? 'verified' : 'BROKEN'} (${s.verify ? s.verify.entries : '?'})`, ok ? 'good' : 'bad'));
      chips.push(chip(`station ${s.station_reachable ? 'reachable' : 'UNREACHABLE'}`, s.station_reachable ? 'good' : 'bad'));
      const integ = [...events].reverse().find((e) => e.tool === 'mdp:integrity');
      if (integ) chips.push(chip(`station log ${integ.status === 'ok' ? 'intact' : 'BROKEN'}`, integ.status === 'ok' ? 'good' : 'bad'));
      $('chips').replaceChildren(...chips);
    } catch (_) {
      $('chips').replaceChildren(chip('status unavailable', 'bad'));
    }
  }

  async function load() {
    if (paused) return;
    try {
      const r = await fetch('/api/events?limit=500', { credentials: 'same-origin' });
      if (r.status === 401) { location.reload(); return; }
      const d = await r.json();
      events = (d.events || []).slice().reverse();   // newest first
      fillSources();
      render();
      loadStatus();
    } catch (_) {
      $('count').textContent = 'could not load events';
    }
  }

  const csvCell = (v) => `"${String(v ?? '').replace(/"/g, '""')}"`;
  function download(name, rows) {
    const blob = new Blob([rows.map((r) => r.map(csvCell).join(',')).join('\n') + '\n'], { type: 'text/csv' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = name;
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  $('claims-csv').addEventListener('click', () => {
    const chosen = events.filter((e) => picked.has(e.hash));
    if (!chosen.length) { $('count').textContent = 'tick at least one row first'; return; }
    download('claims.csv', [['requirement', 'shows', 'correlation_id', 'what happened'],
      ...chosen.map((e) => [$('requirement').value, $('shows').value, corr(e), `${e.tool}: ${e.detail || e.status}`])]);
  });
  $('all-csv').addEventListener('click', () => {
    download('audit-view.csv', [['time', 'source', 'event', 'device', 'correlation_id', 'status', 'detail'],
      ...filtered().map((e) => [when(e), e.client, e.tool, device(e), corr(e), e.status, e.detail])]);
  });
  $('pause').addEventListener('click', () => {
    paused = !paused; $('pause').textContent = paused ? 'Resume' : 'Pause'; if (!paused) load(); else render();
  });
  for (const id of ['q', 'source', 'group', 'severity']) $(id).addEventListener('input', render);

  load();
  setInterval(load, 5000);
})();
