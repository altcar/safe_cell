(() => {
  const $ = (id) => document.getElementById(id);
  const TEXT = {
    ok: ['Safe to work', 'good'], warn: ['Warning: take care', 'warn'],
    danger: ['Danger: keep clear', 'bad'], unknown: ['No fresh sensor data', 'warn'],
  };
  const DOT = { green: 'good', yellow: 'warn', red: 'bad' };
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  let pressBusy = false;

  async function requestPress(inv, angle) {
    const msg = $('sg-press-msg');
    if (!window.consoleSend) { msg.textContent = 'Send tools are not loaded.'; return; }
    pressBusy = true; $('sg-press-btn').disabled = true;
    try {
      msg.textContent = 'Checking with the MDP (dry run)…';
      const o = await window.consoleSend.dry(inv);
      if (window.consoleSend.ready(inv)) {
        window.consoleSend.ask(inv);
        msg.textContent = `Confirm to ask the station. It will then wait for approval with a passkey on the station page.`;
      } else {
        msg.textContent = 'The MDP refused this in the dry run, so nothing was sent. See the Run tab for its answer.';
      }
    } catch (_) { msg.textContent = 'Could not reach the console.'; }
    finally { pressBusy = false; }
  }

  function render(snap) {
    const s = snap && snap.signal;
    const card = $('signal');
    card.hidden = !s;
    if (!s) return;
    const lvl = s.level;
    const [text, cls] = TEXT[lvl] || ['Starting…', ''];
    $('sg-dot').className = 'sgdot ' + (s.mode === 'off' || !s.light ? '' : DOT[s.light] || '');
    $('sg-title').textContent = s.mode === 'off' ? 'Status signal: off' : text;
    const bits = [];
    if (s.light) bits.push(`${s.light} light`);
    bits.push(s.beeping ? `buzzer every ${s.beep_every_s} s` : 'buzzer quiet');
    if (s.improving_to) bits.push(`improving to ${s.improving_to}, waiting ${s.calm_s} s`);
    $('sg-line').textContent = s.mode === 'off' ? 'Switched off in the settings.' : bits.join(' · ');
    const chip = $('sg-chip');
    chip.className = 'chip ' + (s.mode === 'dry_run' ? 'warn' : s.mode === 'off' ? '' : s.light_confirmed ? 'good' : 'warn');
    chip.textContent = s.mode === 'dry_run' ? 'dry run: nothing sent' : s.mode === 'off' ? 'off' : s.light_confirmed ? 'light confirmed' : 'light not confirmed';
    const row = $('sg-press');
    const p = s.press;
    row.hidden = !(p && p.enabled && s.mode !== 'off');
    if (!row.hidden) {
      const b = $('sg-press-btn');
      b.textContent = `Request press to ${p.angle}°`;
      b.disabled = pressBusy || !p.available;
      b.onclick = () => requestPress(p.invocation, p.angle);
      if (!pressBusy && !$('sg-press-msg').dataset.keep) {
        $('sg-press-msg').textContent = p.available ? 'Safe now. Needs approval on the station.' : 'Only offered while the status is safe.';
      }
    }
    const notes = [...(s.settings_notes || []), ...(s.settings_error ? [s.settings_error] : [])];
    $('sg-detail').textContent = notes.length ? `Settings: ${notes.join(' | ')}` : `Sensors say: ${s.sensors_say || '—'}. Lamp: ${s.lamp || '—'}. Beeps sent: ${s.beeps_sent}.`;
    const log = $('sg-log');
    log.replaceChildren();
    for (const e of (s.log || []).slice().reverse()) {
      const t = new Date(e.at * 1000).toISOString().slice(11, 19);
      log.append(el('div', 'mono' + (e.ok ? '' : ' bad-text'), `${t}  ${e.command}  ${e.ok ? 'ok' : 'failed'}  ${e.detail}`));
    }
  }
  document.addEventListener('live', (ev) => render(ev.detail));
})();
