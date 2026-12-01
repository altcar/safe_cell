(() => {
  const $ = (id) => document.getElementById(id);
  const log = $('chat-log');
  let busy = false;
  const cards = [];   // { inv, dry, send, note } for the visible proposals

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function scrollDown() { window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'smooth' }); }

  function addMsg(role, text, cls) {
    const empty = $('chat-empty');
    if (empty) empty.remove();
    const row = el('div', `msg ${role}${cls ? ' ' + cls : ''}`);
    if (role === 'ai') row.append(el('div', 'avatar', 'AI'));
    const bubble = el('div', 'bubble');
    bubble.append(el('div', 'body', text));     // textContent: model output is never interpreted as HTML
    row.append(bubble);
    log.append(row);
    while (log.children.length > 60) log.firstChild.remove();
    scrollDown();
    return bubble;
  }

  function typing() {
    const row = el('div', 'msg ai typing');
    row.append(el('div', 'avatar', 'AI'));
    const bubble = el('div', 'bubble');
    const dots = el('div', 'dots');
    dots.append(el('i'), el('i'), el('i'));
    bubble.append(dots);
    row.append(bubble);
    log.append(row);
    scrollDown();
    return row;
  }

  function rulebookCard(r) {
    const card = el('div', 'proposal');
    if (r.problem && !r.id) { card.append(el('div', 'ptitle', 'A rulebook was attached but could not be read'), el('div', 'pnote', r.problem)); return card; }
    card.append(el('div', 'ptitle', `Rulebook built: ${r.device_id}`));
    card.append(el('div', 'pnote', r.ok ? `Passes the checks${r.warn ? ` (${r.warn} note${r.warn === 1 ? '' : 's'})` : ''}. Nothing was sent.`
      : `${r.bad} problem${r.bad === 1 ? '' : 's'} to fix before it can be submitted.`));
    const row = el('div', 'prow');
    const open = el('button', '', 'Open in the Rulebook tab'); open.type = 'button';
    open.addEventListener('click', () => window.rulebookUI && window.rulebookUI.open(r.id));
    row.append(open);
    card.append(row);
    return card;
  }

  function proposalCard(p) {
    const card = el('div', 'proposal');
    card.append(el('div', 'ptitle', `The AI suggests: ${p.label}`));
    card.append(el('div', 'mono', p.invocation));
    const note = el('div', 'pnote', 'Nothing has been sent. A person must dry-run and confirm.');
    const dry = el('button', '', 'Dry run'); dry.type = 'button';
    const send = el('button', 'danger', 'Send…'); send.type = 'button'; send.disabled = true;
    const row = el('div', 'prow'); row.append(dry, send);
    card.append(row, note);
    dry.addEventListener('click', async () => {
      if (!window.consoleSend) { note.textContent = 'Send tools are not loaded.'; return; }
      note.textContent = 'asking the MDP…';
      const o = await window.consoleSend.dry(p.invocation);
      note.textContent = `Dry run: ${o.would.toUpperCase()}${o.text ? ' — ' + o.text : ''}`;
      refresh();
    });
    send.addEventListener('click', () => window.consoleSend && window.consoleSend.ask(p.invocation));
    cards.push({ inv: p.invocation, send });
    return card;
  }

  function profileCard(p) {
    const card = el('div', 'proposal profilecard');
    card.append(el('div', 'ptitle', `The AI proposes a scenario profile: ${p.profile.name}`));
    if (p.profile.summary) card.append(el('div', 'pnote', p.profile.summary));
    const s = p.profile.sensors;
    const lines = [
      `Distance: danger \u2264 ${s.distance_cm.danger_below} cm, warning \u2264 ${s.distance_cm.warn_below} cm`,
      'Guard door: must be closed',
      `Temperature: warning \u2265 ${s.temp_c.warn_above} \u00b0C, danger \u2265 ${s.temp_c.danger_above} \u00b0C`,
      `Humidity: ok between ${s.humidity_pct.warn_below} and ${s.humidity_pct.warn_above} %`,
    ];
    const ul = el('ul', 'plist');
    for (const l of lines) ul.append(el('li', '', l));
    card.append(ul);
    if (p.notes && p.notes.length) {
      const n = el('div', 'pclamp');
      n.append(el('strong', '', 'Kept within the safety limits:'));
      for (const t of p.notes.filter((x) => !x.endsWith('default kept'))) n.append(el('div', '', t));
      if (n.children.length > 1) card.append(n);
    }
    const row = el('div', 'prow');
    const apply = el('button', '', 'Apply to the dashboard'); apply.type = 'button';
    const status = el('span', 'pnote', 'Nothing changes until you press Apply. This only changes what the dashboard highlights.');
    apply.addEventListener('click', async () => {
      apply.disabled = true;
      try {
        const r = await fetch('/api/profile', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'console' },
          body: JSON.stringify({ action: 'apply', profile: p.profile }),
        });
        const d = await r.json();
        if (!r.ok) { status.textContent = d.error || `HTTP ${r.status}`; apply.disabled = false; return; }
        status.textContent = 'Applied. The Live tab now uses this scenario.';
        const go = el('button', '', 'Open the Live tab'); go.type = 'button';
        go.addEventListener('click', () => document.getElementById('t-live').click());
        row.append(go);
      } catch (_) { status.textContent = 'Could not reach the console.'; apply.disabled = false; }
    });
    row.append(apply);
    card.append(row, status);
    return card;
  }

  window.profileCard = profileCard;

  function refresh() {
    for (const c of cards) c.send.disabled = !(window.consoleSend && window.consoleSend.ready(c.inv));
  }

  async function ask(text) {
    if (busy || !text.trim()) return;
    busy = true; $('chat-send').disabled = true;
    addMsg('you', text);
    const waiting = typing();
    try {
      const resp = await fetch('/api/chat', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'console' },
        body: JSON.stringify({ message: text }),
      });
      if (resp.status === 401) { location.reload(); return; }
      const d = await resp.json();
      waiting.remove();
      if (!resp.ok) { addMsg('sys', d.error || `HTTP ${resp.status}`, 'bad'); return; }
      const box = addMsg('ai', d.reply || '(empty reply)');
      if (d.tools && d.tools.length) {
        box.append(el('div', 'ptools', 'Looked up: ' + d.tools.map((t) => `${t.name}${t.success ? '' : ' (failed)'}`).join(', ')));
      }
      for (const p of d.proposals || []) box.append(proposalCard(p));
      if (d.profile) box.append(profileCard(d.profile));
      if (d.profile_problem) box.append(el('div', 'ptools', `A scenario profile was attached but was ignored: ${d.profile_problem}.`));
      if (d.rulebook) box.append(rulebookCard(d.rulebook));
      scrollDown();
      refresh();
    } catch (_) {
      waiting.remove();
      addMsg('sys', 'The console could not reach the chat service.', 'bad');
    } finally {
      busy = false; syncSend();
    }
  }

  const input = $('chat-in');
  function syncSend() { $('chat-send').disabled = busy || !input.value.trim(); }
  function grow() { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 150) + 'px'; }
  input.addEventListener('input', () => { grow(); syncSend(); });
  input.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); $('chat-form').requestSubmit(); }
  });
  $('chat-form').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const t = input.value;
    if (!t.trim() || busy) return;
    input.value = ''; grow();
    ask(t);
  });
  for (const b of document.querySelectorAll('[data-prompt]')) {
    b.addEventListener('click', () => ask(b.dataset.prompt));
  }

  async function status() {
    try {
      const d = await (await fetch('/api/chat/status', { credentials: 'same-origin' })).json();
      const s = $('chat-status');
      s.textContent = !d.enabled ? 'chat is not configured on this console'
        : d.reachable ? 'AI backend: online' : 'AI backend: not reachable (start backend-qwen or backend-claude)';
      s.className = 'chip ' + (d.enabled && d.reachable ? 'good' : 'bad');
    } catch (_) { /* leave as is */ }
  }
  status();
  setInterval(status, 10000);
  setInterval(refresh, 1000);
})();
