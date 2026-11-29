(() => {
  const $ = (id) => document.getElementById(id);
  let current = null, stationPage = '', askPrompt = '';

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  const say = (t) => { $('rb-msg').textContent = t; };

  async function api(body) {
    const r = await fetch('/api/rulebook', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'console' },
      body: JSON.stringify(body),
    });
    if (r.status === 401) { location.reload(); return null; }
    return r.json();
  }

  async function meta() {
    try {
      const d = await (await fetch('/api/rulebook', { credentials: 'same-origin' })).json();
      stationPage = d.station_page || ''; askPrompt = d.ask_prompt || '';
      const sel = $('rb-recent');
      sel.replaceChildren(new Option('Recent rulebooks…', ''), ...d.recent.map((r) =>
        new Option(`${r.device_id || '?'} · ${new Date(r.at * 1000).toISOString().slice(5, 16).replace('T', ' ')}${r.ok ? '' : ' · needs fixes'}`, r.id)));
    } catch (_) { /* keep what is there */ }
  }

  async function copy(text, done) {
    try { await navigator.clipboard.writeText(text); say(done); } catch (_) { say('Could not copy. Allow clipboard access and try again.'); }
  }

  function download(name, text) {
    const blob = new Blob([text], { type: 'text/csv' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = name;
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  function render(r) {
    current = r;
    const out = $('rb-out');
    out.replaceChildren();
    if (r.problem && !r.csv) {
      out.append(el('div', 'rbcard rbbad', r.problem));
      return;
    }
    const bad = r.checks.filter((c) => c.level === 'bad'), warn = r.checks.filter((c) => c.level === 'warn'), good = r.checks.filter((c) => c.level === 'ok');
    const card = el('div', 'rbcard');
    const head = el('div', 'rbhead');
    const title = el('div');
    title.append(el('h3', '', r.name || r.device_id), el('div', 'note', `device_id ${r.device_id}`));
    const verdict = r.ok ? (warn.length ? ['Ready, with notes', 'warn'] : ['Ready to submit', 'good']) : [`${bad.length} to fix`, 'bad'];
    head.append(title, el('span', `chip ${verdict[1]}`, verdict[0]));
    card.append(head);

    for (const c of [...bad, ...warn]) {
      const row = el('div', `rbcheck ${c.level}`);
      row.append(el('span', 'rbdot'), el('span', '', c.text));
      card.append(row);
    }
    if (good.length) {
      const d = el('details', 'info');
      d.append(el('summary', '', `${good.length} check${good.length === 1 ? '' : 's'} passed`));
      for (const c of good) { const row = el('div', 'rbcheck ok'); row.append(el('span', 'rbdot'), el('span', '', c.text)); d.append(row); }
      card.append(d);
    }
    if (r.guard) {
      const map = { approved: ['Same or stricter than the committed rulebook', 'good'], needs_review: ['Differs from the committed rulebook: a person should look', 'warn'],
        rejected: ['Weaker than the committed rulebook', 'bad'], unavailable: ['Comparison unavailable', 'warn'] };
      const [t, k] = map[r.guard.verdict] || [r.guard.verdict, 'warn'];
      const g = el('div', 'rbguard');
      g.append(el('span', `badge ${k}`, 'Guard'), el('span', '', t));
      card.append(g);
      if (r.guard.reasons && r.guard.reasons.length) {
        const d = el('details', 'info');
        d.append(el('summary', '', `${r.guard.reasons.length} difference${r.guard.reasons.length === 1 ? '' : 's'}`));
        for (const x of r.guard.reasons) d.append(el('div', 'note', x));
        card.append(d);
      }
    }
    if (r.csv) {
      const d = el('details', 'info');
      d.append(el('summary', '', 'View the CSV row'));
      d.append(el('pre', '', r.csv));
      card.append(d);
      const row = el('div', 'rbactions');
      const dl = el('button', 'primary', 'Download CSV'); dl.type = 'button';
      dl.disabled = !r.ok;
      dl.addEventListener('click', () => download(`${r.device_id}-rulebook.csv`, r.csv));
      const cp = el('button', '', 'Copy CSV'); cp.type = 'button'; cp.disabled = !r.ok;
      cp.addEventListener('click', () => copy(r.csv, 'CSV copied.'));
      const ca = el('button', '', 'Copy allow-list'); ca.type = 'button'; ca.disabled = !r.allow.length;
      ca.addEventListener('click', () => copy(r.allow.join('\n'), 'Allow-list copied.'));
      row.append(dl, cp, ca);
      if (stationPage) {
        const a = el('a', 'linkbtn', 'Open the station Rulebook page');
        a.href = stationPage; a.target = '_blank'; a.rel = 'noopener noreferrer';
        row.append(a);
      }
      card.append(row);
      card.append(el('p', 'note', 'Nothing was sent. On the station’s Rulebook page, paste or upload the CSV, add the allow-list lines and press Send to the desk.'));
    }
    out.append(card);
  }

  async function build() {
    const text = $('rb-in').value;
    if (!text.trim()) { say('Paste the AI’s answer first.'); return; }
    const allow = $('rb-allow').value.split('\n').map((s) => s.trim()).filter(Boolean);
    $('rb-go').disabled = true; say('Building…');
    try {
      const body = { action: 'build', text };
      if (allow.length) body.allow = allow;
      const d = await api(body);
      if (!d) return;
      if (d.error) { say(d.error); return; }
      render(d); say('');
      if (!allow.length && d.allow && d.allow.length) $('rb-allow').value = d.allow.join('\n');
      meta();
    } catch (_) { say('Could not reach the console.'); }
    finally { $('rb-go').disabled = false; }
  }

  async function open(id) {
    const d = await api({ action: 'get', id });
    if (d && !d.error) { $('rb-allow').value = (d.allow || []).join('\n'); render(d); say(''); }
    else say((d && d.error) || 'Could not open it.');
  }

  $('rb-go').addEventListener('click', build);
  $('rb-copy').addEventListener('click', () => askPrompt ? copy(askPrompt, 'Prompt copied. Paste it into your AI with a description of the device.') : say('Not loaded yet.'));
  $('rb-recent').addEventListener('change', (e) => { if (e.target.value) open(e.target.value); e.target.value = ''; });
  window.rulebookUI = { open: (id) => { document.getElementById('t-rulebook').click(); return open(id); }, refresh: meta };
  meta();
})();
