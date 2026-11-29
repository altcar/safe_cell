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

  function addMsg(role, text, cls) {
    const box = el('div', `msg ${role}${cls ? ' ' + cls : ''}`);
    box.append(el('div', 'who', role === 'you' ? 'You' : role === 'ai' ? 'AI' : 'Console'));
    box.append(el('div', 'body', text));        // textContent: model output is never interpreted as HTML
    log.prepend(box);
    while (log.children.length > 40) log.lastChild.remove();
    return box;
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

  function refresh() {
    for (const c of cards) c.send.disabled = !(window.consoleSend && window.consoleSend.ready(c.inv));
  }

  async function ask(text) {
    if (busy || !text.trim()) return;
    busy = true; $('chat-send').disabled = true;
    addMsg('you', text);
    const waiting = addMsg('sys', 'thinking… (a local model can take a minute)');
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
      refresh();
    } catch (_) {
      waiting.remove();
      addMsg('sys', 'The console could not reach the chat service.', 'bad');
    } finally {
      busy = false; $('chat-send').disabled = false;
    }
  }

  $('chat-form').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const t = $('chat-in').value;
    $('chat-in').value = '';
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
