(() => {
  const $ = (id) => document.getElementById(id);
  const LABEL = { distance_cm: 'Distance to the press', guard_closed: 'Guard door', temp_c: 'Temperature', humidity_pct: 'Humidity' };
  const UNIT = { distance_cm: 'cm', temp_c: '°C', humidity_pct: '%' };
  const LEVEL = { ok: ['OK', 'good'], warn: ['WARNING', 'warn'], danger: ['DANGER', 'bad'], unknown: ['UNKNOWN', 'warn'] };
  let built = false, aiUp = false, lastKey = '';

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  const say = (t) => { $('sc-msg').textContent = t; };

  function rule(name, c) {
    if (name === 'distance_cm') return `danger ≤ ${c.danger_below} cm · warning ≤ ${c.warn_below} cm`;
    if (name === 'guard_closed') return 'must be closed';
    if (name === 'temp_c') return `warning ≥ ${c.warn_above} °C · danger ≥ ${c.danger_above} °C`;
    return `ok between ${c.warn_below} and ${c.warn_above} %`;
  }

  async function post(path, body) {
    const r = await fetch(path, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'console' },
      body: JSON.stringify(body),
    });
    if (r.status === 401) { location.reload(); return null; }
    return r.json();
  }
  const profile = (body) => post('/api/profile', body);

  function showCard(p) {
    $('sc-out').replaceChildren(window.profileCard(p));
  }

  async function suggest() {
    const text = $('sc-ask').value.trim();
    if (!text) { say('Describe the situation first.'); return; }
    if (!aiUp) {
      $('sc-paste').open = true;
      say('AI offline. Use claude.ai below.');
      return;
    }
    const go = $('sc-go');
    go.disabled = true; say('Asking the AI…');
    try {
      const d = await post('/api/chat', { message: `Scenario: ${text}. Give me a safety profile for our four sensors.` });
      if (d && d.profile) { showCard(d.profile); say('Check it, then press Apply.'); }
      else say((d && (d.profile_problem || d.error)) || 'The AI answered without a usable profile. Try rephrasing.');
    } catch (_) { say('Could not reach the AI.'); }
    finally { go.disabled = false; }
  }

  function build() {
    $('sc-go').addEventListener('click', suggest);
    $('sc-ask').addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) suggest(); });
    $('sc-preset').addEventListener('change', async (ev) => {
      const v = ev.target.value;
      if (!v) return;
      const [kind, id] = v.split(':');
      const d = await profile(kind === 'saved' ? { action: 'load', id } : { action: 'preset', id });
      say(d && d.active ? `Loaded: ${d.active.name}` : (d && d.error) || 'could not load it');
      ev.target.value = '';
    });
    $('sc-reset').addEventListener('click', async () => {
      const d = await profile({ action: 'reset' });
      say(d && d.active ? 'Back to the default settings' : (d && d.error) || 'could not reset');
      $('sc-out').replaceChildren();
    });
    $('paste-copy').addEventListener('click', async () => {
      try {
        const g = await (await fetch('/api/profile', { credentials: 'same-origin' })).json();
        const t = $('sc-ask').value.trim();
        await navigator.clipboard.writeText(g.ask_prompt + t);
        say('Prompt copied. Paste it into Claude, then paste its reply below.');
      } catch (_) { say('Could not copy automatically. Allow clipboard access and try again.'); }
    });
    $('paste-read').addEventListener('click', async () => {
      try {
        const d = await profile({ action: 'parse', text: $('paste-in').value });
        if (d && d.profile) { showCard(d.profile); say('Check it, then press Apply.'); }
        else say((d && (d.problem || d.error)) || 'Nothing found.');
      } catch (_) { say('Could not reach the console.'); }
    });
    built = true;
  }

  function options(s) {
    const sel = $('sc-preset');
    const key = JSON.stringify([s.presets, s.library]);
    if (key === lastKey) return;
    lastKey = key;
    const g1 = document.createElement('optgroup'); g1.label = 'Presets';
    for (const p of s.presets) g1.append(new Option(p.name, `preset:${p.id}`));
    sel.replaceChildren(new Option('Load a preset or saved scenario…', ''), g1);
    if (s.library.length) {
      const g2 = document.createElement('optgroup'); g2.label = 'Saved from AI (works with the AI offline)';
      for (const l of s.library) g2.append(new Option(l.name, `saved:${l.id}`));
      sel.append(g2);
    }
  }

  function render(snap) {
    const s = snap && snap.scenario;
    if (!s) return;
    if (!built) build();
    options(s);
    const p = s.profile, ev = s.evaluation;
    $('sc-name').textContent = s.is_default ? 'Default settings' : p.name;
    $('sc-summary').textContent = p.summary || '';
    const [txt, cls] = LEVEL[ev.overall];
    const chip = $('sc-overall');
    chip.textContent = `Scenario status: ${txt}`;
    chip.className = `chip ${cls}`;
    const rows = $('sc-rows');
    rows.replaceChildren();
    for (const name of ['distance_cm', 'guard_closed', 'temp_c', 'humidity_pct']) {
      const e = ev.sensors[name], c = p.sensors[name];
      const [t, k] = LEVEL[e.level];
      const row = el('div', 'scrow');
      const left = el('div', 'sclabel');
      left.append(el('strong', '', LABEL[name]), el('small', '', rule(name, c)));
      const val = el('div', 'scval', e.value === null ? '—' : name === 'guard_closed' ? (e.value === 1 ? 'closed' : 'OPEN') : `${e.value} ${UNIT[name]}`);
      row.title = `${rule(name, c)}. ${e.reason}${c.why ? ' \u2014 ' + c.why : ''}`;
      row.append(left, val, el('span', `badge ${k}`, t), el('div', 'scwhy', e.reason));
      rows.append(row);
    }
    $('sc-ai').textContent = aiUp
      ? 'AI online. It only suggests; you apply.'
      : 'AI offline. The MDP, sensors, dashboard and saved scenarios keep working.';
  }

  async function probe() {
    try { const d = await (await fetch('/api/chat/status', { credentials: 'same-origin' })).json(); aiUp = !!(d.enabled && d.reachable); }
    catch (_) { aiUp = false; }
    $('sc-go').textContent = aiUp ? 'Ask the AI' : 'Suggest settings';
  }
  probe(); setInterval(probe, 10000);
  document.addEventListener('live', (ev) => render(ev.detail));
})();
