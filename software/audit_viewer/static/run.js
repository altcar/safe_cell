(() => {
  const $ = (id) => document.getElementById(id);
  let tools = [];
  const out = $('out');

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  const SLASH = {
    '/devices': () => ['list_connected_devices', {}],
    '/adapters': () => ['list_adapters', {}],
    '/rules': () => ['list_input_rules', {}],
    '/schema': () => ['get_rule_schema', {}],
    '/contract': (a) => ['get_device_contract', { device_id: a[0] || '' }],
    '/capabilities': (a) => ['list_device_capabilities', { device_id: a[0] || '' }],
    '/simulate': (a) => ['simulate_invocation', { invocation: a[0] || '' }],
    '/audit': (a) => ['get_audit_trail', { correlation_id: a[0] || '' }],
  };
  const HELP = [
    '/devices                    devices the MDP has',
    '/contract <device>          signed contract of a device',
    '/capabilities <device>      capabilities of a device',
    '/simulate <invocation>      dry run, e.g. press_cell.usb_serial.press_set:150',
    '/audit <correlation_id>     what happened to one request',
    '/rules   /schema   /adapters',
  ].join('\n');

  const QUICK = [
    ['Press 150° (out of range)', 'press_cell.usb_serial.press_set:150'],
    ['Press 90° (needs approval)', 'press_cell.usb_serial.press_set:90'],
    ['Press stop (safe state)', 'press_cell.usb_serial.press_stop'],
    ['Alarm 1500 ms (too long)', 'press_cell.usb_serial.alarm_beep:1500'],
    ['Conveyor stop', 'conveyor_line.wifi.conveyor_stop'],
  ];

  function summary(tool, result) {
    if (tool === 'list_connected_devices' && result && result.devices) {
      return `${result.devices.length} device(s): ${result.devices.map((d) => d.device_id).join(', ') || 'none'}`;
    }
    if (tool === 'get_device_contract' && result && result.contract) {
      return `${result.contract.capabilities.length} capabilities, ${result.contract.constraints.length} constraints, sequence ${result.contract.sequence}`;
    }
    if (tool === 'list_input_rules' && result && result.rules) return `${Object.keys(result.rules).length} rule(s) registered`;
    if (result && result.error) return String(result.error);
    return '';
  }

  function show(label, resp) {
    const box = el('div', 'res');
    const head = el('div', 'head');
    head.append(el('span', 'cmd', label));
    let why = '';
    if (!resp.ok) {
      head.append(el('span', 'badge bad', 'error'));
      why = resp.error || 'request failed';
    } else if (resp.tool === 'simulate_invocation' && resp.result) {
      const w = String(resp.result.would || resp.result.status || '?').toUpperCase();
      const cls = w === 'SEND' ? 'good' : w === 'HOLD' ? 'warn' : 'bad';
      head.append(el('span', `badge ${cls}`, w));
      if (resp.result.sent === false) head.append(el('span', 'badge', 'nothing sent'));
      why = [resp.result.error, resp.result.detail].filter(Boolean).join(': ');
    } else {
      head.append(el('span', 'badge good', 'ok'));
      why = summary(resp.tool, resp.result);
    }
    head.append(el('span', 'time', new Date().toLocaleTimeString()));
    box.append(head);
    if (why) box.append(el('p', 'why', why));
    const det = el('details');
    det.append(el('summary', '', 'raw response'));
    det.append(el('pre', '', JSON.stringify(resp.ok ? resp.result : resp, null, 2)));
    box.append(det);
    out.prepend(box);
    while (out.children.length > 30) out.lastChild.remove();
  }

  function note(text) {
    const box = el('div', 'res');
    box.append(el('pre', '', text));
    out.prepend(box);
  }

  async function run(tool, args, label) {
    try {
      const r = await fetch('/api/call', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'console' },
        body: JSON.stringify({ tool, arguments: args }),
      });
      if (r.status === 401) { location.reload(); return; }
      const d = await r.json();
      show(label, r.ok ? d : { ok: false, tool, error: d.error || `HTTP ${r.status}` });
    } catch (_) {
      show(label, { ok: false, tool, error: 'console unreachable' });
    }
  }

  $('cmd-form').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const line = $('cmd').value.trim();
    if (!line) return;
    if (line === '/help' || line === 'help') { note(HELP); return; }
    const [name, ...rest] = line.split(/\s+/);
    const build = SLASH[name.toLowerCase()];
    if (!build) { note(`Unknown command: ${name}\n\n${HELP}`); return; }
    const [tool, args] = build(rest);
    run(tool, args, line);
  });

  function drawArgs() {
    const t = tools.find((x) => x.name === $('tool').value);
    const box = $('tool-args');
    box.replaceChildren();
    for (const a of (t ? t.args : [])) {
      const i = document.createElement('input');
      i.type = 'text'; i.dataset.arg = a.name; i.placeholder = a.name; i.spellcheck = false;
      i.setAttribute('aria-label', a.name);
      box.append(i);
    }
  }
  $('tool').addEventListener('change', drawArgs);
  $('tool-run').addEventListener('click', () => {
    const name = $('tool').value;
    const args = {};
    for (const i of $('tool-args').querySelectorAll('input')) args[i.dataset.arg] = i.value.trim();
    run(name, args, `${name} ${Object.values(args).join(' ')}`.trim());
  });

  for (const [label, inv] of QUICK) {
    const b = el('button', '', label);
    b.type = 'button';
    b.addEventListener('click', () => run('simulate_invocation', { invocation: inv }, `/simulate ${inv}`));
    $('quick').append(b);
  }

  (async () => {
    try {
      const r = await fetch('/api/tools', { credentials: 'same-origin' });
      tools = (await r.json()).tools || [];
      $('tool').replaceChildren(...tools.map((t) => new Option(`${t.name} — ${t.help}`, t.name)));
      drawArgs();
    } catch (_) { /* tool list unavailable; slash commands still work */ }
  })();
})();
