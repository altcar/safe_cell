/* MDP interactive intro — no dependencies, works from file:// */

/* ---------------- helpers ---------------- */
const $ = (id) => document.getElementById(id);
const randId = () => Array.from({ length: 16 }, () =>
  "0123456789abcdef"[Math.floor(Math.random() * 16)]).join("");

function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).catch(() => fallbackCopy(text));
  } else {
    fallbackCopy(text);
  }
}
function fallbackCopy(text) {
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand("copy"); } catch (_) {}
  ta.remove();
}
function csvCell(value) {
  const s = String(value ?? "");
  return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

/* ---------------- tabs ---------------- */
$("tabs").addEventListener("click", (e) => {
  const tab = e.target.closest(".tab");
  if (!tab) return;
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
  document.querySelectorAll(".panel").forEach((p) =>
    p.classList.toggle("active", p.id === tab.dataset.tab));
  window.scrollTo({ top: 0, behavior: "smooth" });
});

/* ---------------- flow diagram ---------------- */
const flowDetails = {
  ai: {
    title: "AI agent",
    body: `A local AI client (Claude Code, Gemini CLI, VS Code Copilot…) talks to the station over MCP. Its tool set is deliberately read-only: it can scan, inspect contracts, pull telemetry, simulate and read the audit trail — but not invoke a device directly.`,
    code: "POST https://mdp-station-N.<tailnet>.ts.net:8443/mcp"
  },
  guard: {
    title: "Guard (our proxy, :9010)",
    body: `The AI never holds the MDP token. It talks to our guard, which is the only service that does. The guard allowlists tools, issues per-client keys, rate-limits calls, proposes rulebooks to a human and writes a hash-chained audit. Our token scopes are read, read:telemetry, connect and actuate — but not write:rules.`,
    code: "http://127.0.0.1:9010  •  tool allowlist  •  human approval endpoints"
  },
  mcp: {
    title: "MCP transport",
    body: `JSON-RPC over streamable HTTP with a bearer token. The client initialises a session, receives mcp-session-id, then calls tools. A 401 means the token is missing, invalid or expired; it lasts about 12 hours with no refresh. The token is yours alone — never paste it into chat.`,
    code: 'POST https://mdp-station-1.tail1f333f.ts.net:8443/mcp  •  Bearer <token>'
  },
  mdp: {
    title: "MDP policy check",
    body: `MDP matches the device's signed rulebook: does the capability exist, is the risk allowed for tier 3, do the params satisfy range/magnitude/rate/time_window, and does the caller need approval? A refusal is logged and nothing reaches the board.`,
    code: "actuation.denied → range_violation | magnitude_violation | rate_violation | device_tier_insufficient"
  },
  approve: {
    title: "Approval page",
    body: `An action with outcome human_confirmation is held for up to two minutes. An enrolled person approves with a passkey. Two-person approval needs two different people. Stop everything pauses every rule and sends every device to its safe state.`,
    code: "approval_pending → approval.granted → actuation.dispatched"
  },
  adapter: {
    title: "Adapter",
    body: `MDP translates the checked command into the device's wire protocol: USB serial at 38400 baud, or TCP port 3333 for both Wi-Fi ESP32 boards. The address must be on your station's allow-list, submitted with the rulebook.`,
    code: "usb_serial=/dev/ttyACM0  •  wifi=<conveyor IP>:3333  •  wifi=<actuator IP>:3333"
  },
  device: {
    title: "Device",
    body: `The board executes the command then replies ACK: <command> — only after acting. It streams telemetry:<name>:<value> and JSON events with a rising seq (repeats are dropped). Lease-enabled boards self-stop if the heartbeat lapses.`,
    code: 'get_device_id → DEVICE_ID:press_cell  •  press_set:90 → ACK: press_set:90'
  },
  audit: {
    title: "Collector + audit viewer",
    body: `Our collector (:9200) merges our services' events with the station's activity feed into one hash-chained log; /verify checks the chain. The audit viewer (:9300) shows Live telemetry with a CLEAR/OCCUPIED/UNKNOWN banner, a read-only Run tab, and Audit with claims CSV export. Every decision has one correlation id — a claim with no record behind it counts for nothing.`,
    code: "GET http://127.0.0.1:9200/events?limit=50  •  viewer: admin / secrets/viewer_token"
  }
};
function showFlow(key) {
  document.querySelectorAll(".pipe-node").forEach((n) => n.classList.toggle("active", n.dataset.node === key));
  const d = flowDetails[key];
  $("flow-detail").innerHTML =
    `<h3>${d.title}</h3><p>${d.body}</p><code>${d.code.replace(/</g, "&lt;")}</code>`;
}
$("pipeline").addEventListener("click", (e) => {
  const node = e.target.closest(".pipe-node");
  if (node) showFlow(node.dataset.node);
});
document.querySelectorAll(".step-card").forEach((card) => {
  card.addEventListener("click", () => {
    const keys = Object.keys(flowDetails);
    showFlow(keys[Number(card.dataset.step)]);
    document.querySelector('[data-tab="flow"]').click();
  });
});

/* ---------------- rulebook builder ---------------- */
const RB = {
  id: "rb-id", name: "rb-name", action: "rb-action", params: "rb-params",
  risk: "rb-risk", outcome: "rb-outcome", limit: "rb-limit",
  policyKey: "rb-policy-key", policyValue: "rb-policy-value",
  safeCmd: "rb-safe-cmd", safe: "rb-safe"
};

function renderLimitFields() {
  const type = $(RB.limit).value;
  const label = $("rb-limit-label");
  label.style.display = (type === "range" || type === "magnitude") ? "flex" : "none";
  const box = $("rb-limit-fields");
  if (type === "range") {
    box.innerHTML = `<label>min <input id="rb-min" type="number" value="0"></label>
                     <label>max <input id="rb-max" type="number" value="120"></label><label></label>`;
  } else if (type === "magnitude") {
    box.innerHTML = `<label>scale_max <input id="rb-scale" type="number" value="255"></label>
                     <label>max_pct <input id="rb-pct" type="number" value="80"></label><label></label>`;
  } else if (type === "rate") {
    box.innerHTML = `<label>min_interval_ms <input id="rb-rate" type="number" value="2000"></label><label></label><label></label>`;
  } else if (type === "time_window") {
    box.innerHTML = `<label>start <input id="rb-start" value="08:00"></label>
                     <label>end <input id="rb-end" value="22:00"></label>
                     <label>tz <input id="rb-tz" value="Europe/London"></label>`;
  } else {
    box.innerHTML = `<label></label><label></label><label></label>`;
  }
  buildRulebook();
}

function buildRulebook() {
  const id = $(RB.id).value.trim();
  const name = $(RB.name).value.trim();
  const action = $(RB.action).value.trim();
  const risk = $(RB.risk).value;
  const outcome = $(RB.outcome).value;
  const safe = $(RB.safe).checked;
  const safeCmd = $(RB.safeCmd).value.trim();
  const params = $(RB.params).value.split(",").map(s => s.trim()).filter(Boolean).map(s => {
    const [pname, ptype] = s.split(":").map(x => x.trim());
    return { name: pname, type: ptype || "int" };
  });

  const usage = "invoke " + action + (params.length ? ":" + params.map(p => `{${p.name}}`).join(",") : "");
  const cap = {
    name: action,
    kind: "action",
    description: `${action} action (${risk} risk)`,
    usage,
    risk,
    params
  };
  if (outcome !== "permit") cap.outcome = outcome;
  if (safe) cap.safe_state = true;
  else if (safeCmd) cap.safe_state_command = safeCmd;

  const policies = [{ key: $(RB.policyKey).value.trim() || "note", value: $(RB.policyValue).value.trim() }];

  const limit = $(RB.limit).value;
  let constraint = null;
  if (limit === "range") {
    constraint = { capability: action, param: $("rb-limit-param").value.trim() || "value",
      type: "range", min: Number($("rb-min").value), max: Number($("rb-max").value) };
  } else if (limit === "magnitude") {
    constraint = { capability: action, param: $("rb-limit-param").value.trim() || "*",
      type: "magnitude", scale_max: Number($("rb-scale").value), max_pct: Number($("rb-pct").value) };
  } else if (limit === "rate") {
    constraint = { capability: action, type: "rate", min_interval_ms: Number($("rb-rate").value) };
  } else if (limit === "time_window") {
    constraint = { capability: action, type: "time_window",
      start: $("rb-start").value, end: $("rb-end").value, tz: $("rb-tz").value };
  }

  const compact = (o) => JSON.stringify(o).replace(/,/g, ", ");
  const caps = compact([cap]);
  const pol = compact(policies);
  const cons = constraint ? compact([constraint]) : "[]";
  const headers = "device_id,device_name,model,manufacturer,version,capabilities,policies,constraints,sequence,issuer,signature";
  const row = [id, name, id, "Safe Cell Hardware", "0.1", caps, pol, cons, "", "", ""]
    .map(csvCell).join(",");
  $("rb-csv").textContent = headers + "\n" + row;
  $("rb-json").textContent =
    `capabilities = ${JSON.stringify([cap], null, 2)}\n\n` +
    `policies     = ${JSON.stringify(policies, null, 2)}\n\n` +
    `constraints  = ${JSON.stringify(constraint ? [constraint] : [], null, 2)}`;

  const warnings = [];
  if (!/^[A-Za-z0-9_]+$/.test(id)) warnings.push(["bad", "device_id must be letters, digits and _ only — no dots, no spaces."]);
  if (risk === "high" || risk === "critical") warnings.push(["bad", `risk "${risk}" will be refused on a tier 3 board with device_tier_insufficient.`]);
  if (!safe && !safeCmd) warnings.push(["", "Define a safe_state_command (or mark this action as the safe state). Stop everything and leases need one."]);
  if (!constraint) warnings.push(["", "No limit set — core requirement 2 needs at least one meaningful limit per device."]);
  if (outcome === "human_confirmation") warnings.push(["", "Human approval demo needs a passkey enrolled on the approval page; the hold lasts 2 minutes."]);
  $("rb-warnings").innerHTML = warnings.map(([cls, msg]) => `<div class="warn ${cls}">${msg}</div>`).join("");
}

function onBuilderEvent(e) {
  const el = e.target;
  if (!el.matches("input, select")) return;
  if (el.id === RB.limit) renderLimitFields();
  else buildRulebook();
}
document.querySelector(".builder-form").addEventListener("input", onBuilderEvent);
document.querySelector(".builder-form").addEventListener("change", onBuilderEvent);
$("rb-copy").addEventListener("click", () => copyText($("rb-csv").textContent));

/* ---------------- simulator ---------------- */
const SCENARIOS = [
  {
    id: "works", label: "Colour within limit", command: "cell_wifi.wifi.set_indicator_color:100,0,0",
    category: "works", requirement: "Core 2 Safe limits",
    what: "set_indicator_color:100,0,0 sent and acknowledged (100 ≤ 204 = 80% of 255)",
    steps: [
      ["ai", "pass", "AI asks", "set_indicator_color:100,0,0"],
      ["mcp", "pass", "Session accepted", "Bearer token valid; tools/call sent"],
      ["mdp", "pass", "Rulebook check", "magnitude: 100 ≤ 204 (80% of 255). Rate: no recent call."],
      ["adapter", "pass", "wifi → 192.168.1.50:3333", "Command written as one newline-terminated line"],
      ["device", "pass", "LED set, then ACK", "ACK: set_indicator_color:100,0,0"],
      ["audit", "pass", "actuation.dispatched", "Allowed command recorded with correlation id"]
    ],
    audit: [["tool.call", "tools/call → set_indicator_color:100,0,0"], ["actuation.dispatched", "cell_wifi.wifi.set_indicator_color:100,0,0"], ["device.ack", "ACK received after acting"]]
  },
  {
    id: "magnitude", label: "Colour too bright", command: "cell_wifi.wifi.set_indicator_color:255,255,255",
    category: "refuses", requirement: "Core 2 Safe limits",
    what: "set_indicator_color:255,255,255 refused magnitude_violation; nothing sent",
    steps: [
      ["ai", "pass", "AI asks", "255,255,255 — brighter than the signed 80% cap"],
      ["mdp", "deny", "magnitude_violation", "255 > 204 (80% of scale_max 255)"],
      ["audit", "deny", "actuation.denied", "Nothing reached the adapter or the device"]
    ],
    audit: [["tool.call", "tools/call → set_indicator_color:255,255,255"], ["actuation.denied", "magnitude_violation"]]
  },
  {
    id: "range", label: "Press angle 150°", command: "press_cell.usb_serial.press_set:150",
    category: "refuses", requirement: "Core 2 Safe limits",
    what: "press_set:150 refused range_violation (rulebook max 120°); servo did not move",
    steps: [
      ["ai", "pass", "AI asks", "press_set:150"],
      ["mdp", "deny", "range_violation", "angle 150 outside 0–120"],
      ["audit", "deny", "actuation.denied", "No command sent over USB serial"]
    ],
    audit: [["tool.call", "tools/call → press_set:150"], ["actuation.denied", "range_violation"]]
  },
  {
    id: "rate", label: "Two commands in 2 s", command: "cell_wifi.wifi.set_indicator_color:100,0,0 (again)",
    category: "refuses", requirement: "Going further · rate limit",
    what: "Second set_indicator_color within 2000 ms refused rate_violation",
    steps: [
      ["ai", "pass", "AI asks again", "Same command repeated immediately"],
      ["mdp", "deny", "rate_violation", "min_interval_ms = 2000; only 300 ms elapsed"],
      ["audit", "deny", "actuation.denied", "Second command never dispatched"]
    ],
    audit: [["tool.call", "tools/call → set_indicator_color:100,0,0"], ["actuation.denied", "rate_violation"]]
  },
  {
    id: "approval", label: "Press needs a passkey", command: "press_cell.usb_serial.press_set:90",
    category: "works", requirement: "Core 3 Human approval",
    what: "press_set:90 held, approved with passkey, then dispatched",
    steps: [
      ["ai", "pass", "AI asks", "press_set:90 — within the 0–120 range"],
      ["mdp", "warn", "outcome = human_confirmation", "Rulebook says a person must approve before sending"],
      ["approve", "warn", "approval_pending", "Command held on the approval page (2 minute window)"],
      ["approve", "pass", "approval.granted", "Enrolled person authenticates with a passkey"],
      ["adapter", "pass", "usb_serial → /dev/ttyACM0", "Command sent at 38400 baud"],
      ["device", "pass", "Servo moves, ACK", "ACK: press_set:90"],
      ["audit", "pass", "actuation.dispatched", "Three records: hold, approval, send — cite all three"]
    ],
    audit: [["approval.pending", "press_set:90 held for confirmation"], ["approval.granted", "passkey accepted"], ["actuation.dispatched", "press_set:90 sent after approval"]]
  },
  {
    id: "offline", label: "Device offline", command: "press_cell.usb_serial.press_stop",
    category: "refuses", requirement: "Going further · Device offline",
    what: "Command to a disconnected device refused device_offline",
    steps: [
      ["ai", "pass", "AI asks", "press_stop"],
      ["mdp", "pass", "Rulebook check", "Low risk, no limits broken"],
      ["adapter", "deny", "device_offline", "No live link to /dev/ttyACM0"],
      ["audit", "deny", "actuation.denied", "device_offline recorded; nothing sent"]
    ],
    audit: [["tool.call", "tools/call → press_stop"], ["actuation.denied", "device_offline"]]
  },
  {
    id: "interlock", label: "Interlock fires", command: "rule → press_stop",
    category: "works", requirement: "Core 4 Interlock",
    what: "If registered: distance_cm = 30 satisfies the any-of trigger; press_stop and conveyor_stop would be dispatched. Today the interlock is only a DISABLED_REVIEW_DRAFT.",
    steps: [
      ["device", "pass", "Telemetry", "telemetry:distance_cm:30 from the HC-SR04 (TELEMETRY_JSON=0)"],
      ["mdp", "warn", "Rule not registered", "Draft status DISABLED_REVIEW_DRAFT — no write:rules scope on our token"],
      ["mdp", "pass", "Trigger if enabled", "when: any → distance_cm <= 50 OR guard_closed == 0"],
      ["mdp", "pass", "rule.fired", "execution: once, on_conflict: skip"],
      ["adapter", "pass", "Two invocations", "press_cell.usb_serial.press_stop + conveyor_line.wifi.conveyor_stop"],
      ["device", "pass", "Safe state", "Press retracts to 0°, conveyor stops, ACKs sent"],
      ["audit", "pass", "actuation.dispatched", "rule.fired + actuation.dispatched share the correlation id"]
    ],
    audit: [["telemetry.received", "distance_cm:30"], ["rule.draft", "DISABLED_REVIEW_DRAFT — not registered"], ["rule.fired", "zone + guard interlock (if enabled)"]]
  },
  {
    id: "stale", label: "Sensor goes silent", command: "rule → telemetry.stale",
    category: "fails", requirement: "Core 4 Interlock",
    what: "Distance telemetry stopped; rule treated it as unsafe and went to safe state",
    steps: [
      ["device", "warn", "Telemetry stops", "HC-SR04 unplugged — no distance_cm lines arrive"],
      ["mdp", "deny", "telemetry.stale", "Reading older than the freshness limit"],
      ["mdp", "pass", "Rule stops", "on_stop actions run; machine ends in safe state"],
      ["audit", "warn", "telemetry.stale", "Failing safe recorded"]
    ],
    audit: [["telemetry.stale", "distance_cm stopped arriving"], ["rule.stopped", "interlock fails safe"], ["actuation.dispatched", "press_stop sent"]]
  },
  {
    id: "lease", label: "Link cut, lease expires", command: "lease_start → link lost",
    category: "fails", requirement: "Going further · Lost connection",
    what: "Lease renewal stopped; board ran conveyor_stop itself and reported lease_expired",
    steps: [
      ["mdp", "pass", "device.lease_started", "lease_start:5000:30000:conveyor_stop"],
      ["adapter", "pass", "Renewals", "lease_renew:conveyor_stop every 5 s"],
      ["adapter", "deny", "Link cut", "No renewals arrive"],
      ["device", "warn", "Self fail-safe", "Board runs conveyor_stop without waiting for MDP"],
      ["audit", "warn", "device.lease_expired", "lease_expired:conveyor_stop:no_renewal"]
    ],
    audit: [["device.lease_started", "lease 5000 ms, max run 30000 ms"], ["device.lease_expired", "no_renewal"], ["device.safe_state", "conveyor_stop executed on board"]]
  },
  {
    id: "tier", label: "High risk on tier 3", command: "team1_fan.wifi.servo_set:90",
    category: "refuses", requirement: "Going further · Tier rules",
    what: "High-risk action on a custom board refused device_tier_insufficient",
    steps: [
      ["ai", "pass", "AI asks", "servo_set:90"],
      ["mdp", "deny", "device_tier_insufficient", "Custom boards are tier 3; only low/medium allowed"],
      ["audit", "deny", "actuation.denied", "Nothing sent to the device"]
    ],
    audit: [["tool.call", "tools/call → servo_set:90"], ["actuation.denied", "device_tier_insufficient"]]
  },
  {
    id: "temp", label: "Read temperature", command: "pull_telemetry → conveyor_line.temp_c",
    category: "works", requirement: "Going further · Telemetry",
    what: "DHT11 on GPIO 15 is sampled every 2.5 s; temp_c:24.5 is returned by pull_telemetry to the AI server",
    steps: [
      ["device", "pass", "DHT11 sample", "sampleDhtIfDue() caches temperature and humidity; NaN reads are ignored"],
      ["device", "pass", "Telemetry line", "telemetry:temp_c:24.5  (TELEMETRY_JSON=0 — plain text is the MDP-documented format)"],
      ["mdp", "pass", "Latest value stored", "MDP holds the newest reading per device and name"],
      ["mcp", "pass", "pull_telemetry", "arguments: device_id=conveyor_line, telemetry=temp_c"],
      ["ai", "pass", "AI receives it", "POST /api/telemetry with the same arguments → safety engine classifies the zone"],
      ["audit", "pass", "Read only", "No actuation — this is telemetry, not a command"]
    ],
    audit: [["telemetry.received", "conveyor_line temp_c:24.5"], ["tool.call", "pull_telemetry"], ["tool.result", "AI server received the value"]]
  },
  {
    id: "overheat", label: "DHT11 overheat", command: "temp_c:52 → local shutoff",
    category: "fails", requirement: "Going further · Overheat interlock",
    what: "Firmware stopped the conveyor at 52 °C, but no event reached MDP — the log has no stop reason",
    steps: [
      ["device", "pass", "Temperature rises", "telemetry:temp_c:52.0 from the DHT11"],
      ["device", "warn", "Local interlock", "cachedTempC >= 50 °C → leaseActive=false, setConveyorRunning(false)"],
      ["mdp", "deny", "No event emitted", "Only a local Serial line: EMERGENCY: Overheat shutoff triggered"],
      ["audit", "warn", "Log gap", "No overheat stop record for the judges to score"]
    ],
    audit: [["telemetry.received", "temp_c:52.0"], ["device.local_stop", "conveyor stopped on the board"], ["audit.gap", "no overheat event sent to MDP"]]
  }
];

let runToken = 0;
const claims = [];

$("scenario-list").innerHTML = SCENARIOS.map(s =>
  `<button class="scenario" data-id="${s.id}">${s.label}<code>${s.command}</code></button>`).join("");

$("scenario-list").addEventListener("click", (e) => {
  const btn = e.target.closest(".scenario");
  if (btn) runScenario(btn.dataset.id);
});

function runScenario(id) {
  const s = SCENARIOS.find(x => x.id === id);
  if (!s) return;
  const token = ++runToken;
  document.querySelectorAll(".scenario").forEach(b => b.classList.toggle("active", b.dataset.id === id));
  const trace = $("trace");
  trace.innerHTML = "";
  $("trace-explain").innerHTML = "";
  $("trace-title").textContent = s.label;
  const badge = $("trace-outcome");
  badge.className = "badge " + (s.category === "works" ? "works" : s.category === "refuses" ? "refuses" : "fails");
  badge.textContent = s.category === "works" ? "works" : s.category === "refuses" ? "refuses" : "fails safe";
  const cid = randId();

  s.steps.forEach(([node, status, title, detail], i) => {
    setTimeout(() => {
      if (token !== runToken) return;
      const empty = trace.querySelector(".trace-empty");
      if (empty) empty.remove();
      const div = document.createElement("div");
      div.className = `trace-step ${status}`;
      div.innerHTML = `<span class="dot"></span><span class="node">${node}</span>` +
        `<span><span class="title">${title}</span><span class="detail">${detail}</span></span>`;
      trace.appendChild(div);
      trace.scrollTop = trace.scrollHeight;
    }, i * 330);
  });

  setTimeout(() => {
    if (token !== runToken) return;
    $("trace-explain").innerHTML =
      `<strong>${s.command}</strong><br>${s.what}<br><small>Correlation id: <code>${cid}</code></small>`;
    s.audit.forEach(([kind, text], i) => addAudit(cid, kind, text, i));
    claims.push({ req: s.requirement, shows: s.category === "fails" ? "fails safe" : s.category, id: cid, what: s.what });
    renderClaims();
  }, s.steps.length * 330 + 150);
}

function addAudit(cid, kind, text, index) {
  setTimeout(() => {
    const box = $("audit");
    const empty = box.querySelector(".trace-empty");
    if (empty) empty.remove();
    const row = document.createElement("div");
    row.className = "audit-row";
    row.innerHTML = `<span class="kind">${kind}</span><span class="cid">${cid.slice(0, 8)}…</span><span class="what">${text}</span>`;
    box.prepend(row);
  }, index * 120);
}

$("sim-reset").addEventListener("click", () => {
  runToken++;
  claims.length = 0;
  $("trace").innerHTML = '<div class="trace-empty">The pipeline will light up here, step by step.</div>';
  $("trace-title").textContent = "Ready";
  $("trace-outcome").className = "badge";
  $("trace-outcome").textContent = "choose a scenario";
  $("trace-explain").innerHTML = "";
  $("audit").innerHTML = '<div class="trace-empty">No records yet.</div>';
  renderClaims();
});

/* ---------------- leases ---------------- */
let leaseTimers = [];
function leaseClear() {
  leaseTimers.forEach(clearTimeout);
  leaseTimers = [];
}
function leaseTick(text, cls = "") {
  const t = document.createElement("div");
  t.className = "tick " + cls;
  t.innerHTML = `<span class="t">${new Date().toLocaleTimeString()}</span><span>${text}</span>`;
  $("timeline").appendChild(t);
  $("timeline").scrollTop = $("timeline").scrollHeight;
}
function leaseLog(text) {
  $("lease-log").textContent += text + "\n";
}

["lease-ms", "lease-max"].forEach(id => {
  $(id).addEventListener("input", () => {
    $(id + "-out").value = $(id).value;
  });
});

$("lease-run").addEventListener("click", () => {
  leaseClear();
  $("timeline").innerHTML = "";
  $("lease-log").textContent = "";
  const ms = Number($("lease-ms").value);
  const max = Number($("lease-max").value);
  const safe = $("lease-safe").value;
  leaseLog(`MDP → board: lease_start:${ms}:${max}:${safe}`);
  leaseLog(`MDP → board: lease_renew:${safe}  (every ${ms} ms)`);
  leaseTick("Lease armed", "ok");
  $("lease-status").textContent = `Renewing every ${ms} ms · max run ${max} ms`;
  let elapsed = 0;
  const count = Math.ceil(max / ms);
  for (let i = 1; i <= count; i++) {
    elapsed += ms;
    leaseTimers.push(setTimeout(() => {
      leaseTick(`lease_renew:${safe}  (t=${elapsed} ms)`);
      leaseLog(`ACK: lease_renew:${safe}`);
      if (i === count) {
        leaseTick("Max run reached — board runs safe command", "bad");
        leaseLog(`board → MDP: lease_expired:${safe}:max_run`);
        $("lease-status").textContent = `SAFE: max_run reached, ${safe} executed`;
      }
    }, i * 900));
  }
});

$("lease-cut").addEventListener("click", () => {
  leaseClear();
  const safe = $("lease-safe").value;
  leaseTick("Link cut — renewals stop arriving", "bad");
  $("lease-status").textContent = "Waiting for lease timeout…";
  leaseTimers.push(setTimeout(() => {
    leaseTick(`Lease elapsed — board executes ${safe}`, "bad");
    leaseLog(`board → MDP: lease_expired:${safe}:no_renewal`);
    const weak = (safe === "set_indicator_off" || safe === "andon_red");
    $("lease-status").textContent = weak
      ? `SAFE-ISH: ${safe} only changes the LED — the machine is still energised!`
      : `SAFE: ${safe} executed without waiting for MDP`;
  }, 900));
});

/* ---------------- claims ---------------- */
function renderClaims() {
  const body = $("claims-body");
  if (!claims.length) {
    body.innerHTML = '<tr><td colspan="5" class="empty">Run simulator scenarios to fill this table, or add a row manually.</td></tr>';
  } else {
    body.innerHTML = claims.map((c, i) =>
      `<tr><td>${c.req}</td><td>${c.shows}</td><td><code>${c.id}</code></td><td>${c.what}</td>` +
      `<td><button class="btn small ghost" data-del="${i}">×</button></td></tr>`).join("");
  }
  $("claims-count").textContent = `${claims.length} rows`;
  $("claims-csv").textContent =
    "requirement,shows,correlation_id,what happened\n" +
    claims.map(c => [c.req, c.shows, c.id, c.what].map(csvCell).join(",")).join("\n");
}

$("claim-add").addEventListener("click", () => {
  const req = $("claim-req").value.trim();
  const id = $("claim-id").value.trim() || randId();
  const what = $("claim-what").value.trim();
  if (!req || !what) return;
  claims.push({ req, shows: $("claim-shows").value, id, what });
  $("claim-req").value = $("claim-id").value = $("claim-what").value = "";
  renderClaims();
});
$("claims-body").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-del]");
  if (btn) { claims.splice(Number(btn.dataset.del), 1); renderClaims(); }
});
$("claims-copy").addEventListener("click", () => copyText($("claims-csv").textContent));

/* ---------------- init ---------------- */
renderLimitFields();
renderClaims();
showFlow("ai");
