(() => {
  const $ = (id) => document.getElementById(id);
  const UNITS = { distance_cm: 'cm', temp_c: '°C', humidity_pct: '%' };

  // ---- tabs --------------------------------------------------------------
  const tabs = [...document.querySelectorAll('.tabs button')];
  function show(name) {
    for (const b of tabs) {
      const on = b.dataset.tab === name;
      b.setAttribute('aria-selected', String(on));
      $('tab-' + b.dataset.tab).hidden = !on;
    }
    try { history.replaceState(null, '', '#' + name); } catch (_) { /* ignore */ }
  }
  tabs.forEach((b) => b.addEventListener('click', () => show(b.dataset.tab)));
  const wanted = (location.hash || '').slice(1);
  if (['live', 'run', 'chat', 'audit'].includes(wanted)) show(wanted);

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  const badge = (text, cls) => el('span', `badge ${cls || ''}`, text);

  // ---- sparkline ---------------------------------------------------------
  function sparkline(points, threshold, floor, ceil) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'spark');
    svg.setAttribute('viewBox', '0 0 300 34');
    svg.setAttribute('preserveAspectRatio', 'none');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', 'recent readings');
    if (points.length < 2) return svg;
    const vals = points.map((p) => p[1]);
    const lo = floor !== undefined ? floor : Math.min(...vals);
    const hi = Math.max(ceil !== undefined ? ceil : Math.max(...vals), lo + 1);
    const y = (v) => 32 - ((Math.min(Math.max(v, lo), hi) - lo) / (hi - lo)) * 30;
    if (threshold !== undefined && threshold >= lo && threshold <= hi) {
      const l = document.createElementNS(ns, 'line');
      l.setAttribute('x1', '0'); l.setAttribute('x2', '300');
      l.setAttribute('y1', y(threshold)); l.setAttribute('y2', y(threshold));
      svg.append(l);
    }
    const pl = document.createElementNS(ns, 'polyline');
    pl.setAttribute('points', vals.map((v, i) => `${(i / (vals.length - 1)) * 300},${y(v)}`).join(' '));
    svg.append(pl);
    return svg;
  }

  // ---- one reading tile ---------------------------------------------------
  function tile(name, r, limit, scn) {
    const t = el('div', 'tile');
    const row = el('div', 'row');
    row.append(el('span', 'name', name));
    const status = r ? r.status : 'waiting';
    row.append(badge(status, status === 'ok' ? 'good' : status === 'stale' ? 'warn' : status === 'error' ? 'bad' : ''));
    t.append(row);

    let text = '—';
    if (r && r.value !== null && r.value !== undefined) {
      if (name === 'guard_closed') text = r.value === 1 ? 'CLOSED' : 'OPEN';
      else if (name === 'distance_cm' && r.value === 0) text = '0 cm (no echo)';
      else text = `${r.value} ${UNITS[name] || ''}`.trim();
    }
    const val = el('div', 'val', text);
    if (status !== 'ok') val.style.opacity = '0.55';
    t.append(val);

    if (name === 'distance_cm' && r && r.value !== null) {
      const warn = scn && scn.profile ? scn.profile.sensors.distance_cm.warn_below : 0;
      const danger = scn && scn.profile ? scn.profile.sensors.distance_cm.danger_below : limit;
      const max = Math.max(150, Math.ceil(warn * 1.25 / 10) * 10);
      const g = el('div', 'gauge');
      const fill = el('div', 'fill' + (r.value <= danger ? ' near' : r.value <= warn ? ' mid' : ''));
      fill.style.width = `${Math.min(r.value, max) / max * 100}%`;
      const mark = el('div', 'mark');
      mark.style.left = `${danger / max * 100}%`;
      g.append(fill, mark);
      if (warn > danger) {
        const wm = el('div', 'mark warnmark');
        wm.style.left = `${warn / max * 100}%`;
        g.append(wm);
      }
      const lab = el('div', 'gauge-labels');
      lab.append(el('span', '', '0'), el('span', '', warn > danger ? `${danger} danger · ${warn} cm warning` : `${danger} cm interlock`), el('span', '', `${max}+`));
      t.append(g, lab);
    }
    if (r && r.history && r.history.length > 1) {
      if (name === 'distance_cm') t.append(sparkline(r.history, limit, 0, 150));
      else if (name !== 'guard_closed') t.append(sparkline(r.history));
      else t.append(sparkline(r.history, undefined, 0, 1));
    }
    const age = el('div', 'age', r && r.age_s !== null ? `updated ${r.age_s}s ago` : 'no reading yet');
    t.append(age);
    if (r && r.error) t.append(el('div', 'err', r.error));
    return t;
  }

  function render(snap) {
    const z = snap.zone || { state: 'UNKNOWN', reasons: [] };
    $('zone').className = `zone ${z.state.toLowerCase()}`;
    $('zone-label').textContent = z.state;
    $('zone-why').textContent = (z.reasons || []).join(' · ');
    const err = $('live-err');
    err.hidden = !snap.error;
    err.textContent = snap.error ? `Cannot reach the guard or station: ${snap.error}` : '';

    const box = $('devices');
    box.replaceChildren();
    if (!(snap.devices || []).length) box.append(el('p', 'note', 'No devices connected on the station yet.'));
    for (const d of snap.devices || []) {
      const card = el('div', 'dev');
      card.append(el('h2', '', d.device_id));
      const sub = el('div', 'sub', `${d.adapter || '?'} · `);
      sub.append(badge(d.contracted ? 'contract signed' : 'no contract', d.contracted ? 'good' : 'bad'));
      card.append(sub);
      if (!d.readings.length) card.append(el('p', 'note', 'No telemetry declared in its contract.'));
      for (const name of d.readings) card.append(tile(name, snap.readings[`${d.device_id}.${name}`], snap.interlock_cm, snap.scenario));
      box.append(card);
    }
  }

  async function refresh() {
    try {
      const r = await fetch('/api/live', { credentials: 'same-origin' });
      if (r.status === 401) { location.reload(); return; }
      if (r.status === 503) { $('live-err').hidden = false; $('live-err').textContent = 'Telemetry is not enabled on this console.'; return; }
      const snap = await r.json();
      render(snap);
      document.dispatchEvent(new CustomEvent('live', { detail: snap }));
    } catch (_) {
      $('live-err').hidden = false;
      $('live-err').textContent = 'Console unreachable.';
    }
  }
  refresh();
  setInterval(refresh, 2500);
})();
