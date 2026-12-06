let META = { triggers: [], actions: [] };
let actions = [];

const $ = (id) => document.getElementById(id);

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data.detail && JSON.stringify(data.detail)) || res.statusText);
  return data;
}

function triggerConfigFields(type) {
  const box = $("triggerConfig");
  box.innerHTML = "";
  if (type === "schedule") {
    box.innerHTML = `<label>Run every (seconds)
      <input id="cfgInterval" type="number" min="5" value="3600"></label>`;
  } else if (type === "file_watch") {
    box.innerHTML = `<label>Watch folder (relative to the app)
      <input id="cfgFolder" value="data/watch"></label>`;
  } else if (type === "webhook") {
    box.innerHTML = `<p class="hint">This Zap runs when something POSTs JSON to
      <code>/api/hooks/&lt;zap id&gt;</code>. Save the Zap first, then use its id.</p>`;
  } else if (type === "new_row") {
    box.innerHTML = `<p class="hint">This Zap runs when a row is added to the inbox
      (POST <code>/api/inbox</code>). Event fields are the row's payload fields.</p>`;
  } else {
    box.innerHTML = `<p class="hint">Run it by hand with the Test button.</p>`;
  }
}

function actionFields(type) {
  switch (type) {
    case "log": case "notify":
      return `<label>Message <input data-f="message" placeholder="Hello {{event.filename}}"></label>`;
    case "write_csv":
      return `<label>CSV file <input data-f="path" value="data/output.csv"></label>
        <label>Columns as JSON, e.g. {"name": "{{event.name}}"}
        <input data-f="fields" value='{"value": "{{event}}"}'></label>`;
    case "webhook":
      return `<label>URL <input data-f="url" placeholder="https://example.com/hook"></label>
        <label>Body JSON (optional — defaults to the whole event)
        <input data-f="body" placeholder='{"key": "{{event.field}}"}'></label>`;
    case "email":
      return `<label>To <input data-f="to" placeholder="team@example.com"></label>
        <label>Subject <input data-f="subject" placeholder="New {{event.source}} row"></label>
        <label>Body <textarea data-f="body">Details: {{event}}</textarea></label>`;
    case "python":
      return `<label>Python code — <code>event</code> is available, set <code>result</code> to return a value
        <textarea data-f="code">print("Got event:", event)</textarea></label>`;
    default: return "";
  }
}

function renderActions() {
  const box = $("actionList");
  box.innerHTML = "";
  actions.forEach((a, i) => {
    const div = document.createElement("div");
    div.className = "action-box";
    div.innerHTML = `<div class="row"><b>${i + 1}. ${a.type}</b>
      <button class="btn danger small" data-del="${i}">Remove</button></div>` + actionFields(a.type);
    div.querySelectorAll("[data-f]").forEach((el) => {
      el.value = a[el.dataset.f] ?? el.value;
      el.addEventListener("input", () => { a[el.dataset.f] = el.value; });
    });
    box.appendChild(div);
  });
  box.querySelectorAll("[data-del]").forEach((btn) =>
    btn.addEventListener("click", () => { actions.splice(+btn.dataset.del, 1); renderActions(); }));
}

async function loadZaps() {
  const zaps = await api("/api/zaps");
  const box = $("zapList");
  if (!zaps.length) {
    box.innerHTML = `<p class="muted">No Zaps yet — build one or load the demo Zaps.</p>`;
    return;
  }
  box.innerHTML = "";
  zaps.forEach((z) => {
    const div = document.createElement("div");
    div.className = "zap" + (z.enabled ? "" : " disabled");
    div.innerHTML = `<div class="title">${z.name}
        <span class="badge ${z.enabled ? "on" : "off"}">${z.enabled ? "enabled" : "disabled"}</span></div>
      <div class="meta">Trigger: <b>${z.trigger_type}</b>
        ${z.trigger_type === "webhook" ? `· webhook: <code>/api/hooks/${z.id}</code>` : ""}
        · ${z.actions.length} action(s): ${z.actions.map((a) => a.type).join(", ")}</div>
      <button class="btn small" data-test="${z.id}">▶ Test run</button>
      <button class="btn small" data-toggle="${z.id}">${z.enabled ? "Disable" : "Enable"}</button>
      <button class="btn danger small" data-del="${z.id}">Delete</button>`;
    box.appendChild(div);
  });
  box.querySelectorAll("[data-test]").forEach((b) => b.addEventListener("click", async () => {
    const r = await api(`/api/zaps/${b.dataset.test}/test`, { method: "POST", body: "{}" });
    $("builderMsg").textContent = `Test run: ${r.status}`;
    refresh();
  }));
  box.querySelectorAll("[data-toggle]").forEach((b) => b.addEventListener("click", async () => {
    await api(`/api/zaps/${b.dataset.toggle}/toggle`, { method: "POST" });
    refresh();
  }));
  box.querySelectorAll("[data-del]").forEach((b) => b.addEventListener("click", async () => {
    if (confirm("Delete this Zap?")) { await api(`/api/zaps/${b.dataset.del}`, { method: "DELETE" }); refresh(); }
  }));
}

async function loadRuns() {
  const runs = await api("/api/runs");
  const zaps = await api("/api/zaps");
  const names = Object.fromEntries(zaps.map((z) => [z.id, z.name]));
  const tb = document.querySelector("#runTable tbody");
  if (!runs.length) { tb.innerHTML = `<tr><td colspan="5" class="muted">No runs yet.</td></tr>`; return; }
  tb.innerHTML = runs.slice(0, 30).map((r) =>
    `<tr><td>${r.id}</td><td>${names[r.zap_id] || "zap " + r.zap_id}</td>
     <td><span class="badge ${r.status === "success" ? "ok" : "fail"}">${r.status}</span></td>
     <td>${r.started_at}</td><td><pre>${r.log.replace(/</g, "&lt;")}</pre></td></tr>`).join("");
}

async function loadNotifs() {
  const notifs = await api("/api/notifications");
  const ul = $("notifList");
  ul.innerHTML = notifs.length
    ? notifs.map((n) => `<li>${n.message} <span class="muted">— ${n.created_at}</span></li>`).join("")
    : `<li class="muted">No notifications yet.</li>`;
}

function refresh() { loadZaps(); loadRuns(); loadNotifs(); }

async function init() {
  META = await api("/api/triggers");
  $("triggerType").innerHTML = META.triggers.map((t) =>
    `<option value="${t.type}">${t.label}</option>`).join("");
  $("actionType").innerHTML = META.actions.map((a) =>
    `<option value="${a.type}">${a.label}</option>`).join("");
  $("triggerType").addEventListener("change", (e) => triggerConfigFields(e.target.value));
  triggerConfigFields($("triggerType").value);
  $("addActionBtn").addEventListener("click", () => {
    const type = $("actionType").value;
    const a = { type };
    if (type === "write_csv") a.path = "data/output.csv";
    if (type === "webhook") a.url = "";
    actions.push(a);
    renderActions();
  });
  $("saveZapBtn").addEventListener("click", async () => {
    const type = $("triggerType").value;
    const cfg = {};
    if (type === "schedule") cfg.interval_seconds = +($("cfgInterval")?.value || 60);
    if (type === "file_watch") cfg.folder = $("cfgFolder")?.value || "data/watch";
    const payload = {
      name: $("zapName").value.trim(),
      trigger_type: type,
      trigger_config: cfg,
      actions: actions.map((a) => {
        const out = { ...a };
        if (out.type === "write_csv" && typeof out.fields === "string") {
          try { out.fields = JSON.parse(out.fields); } catch { out.fields = {}; }
        }
        if (out.type === "webhook" && out.body) {
          try { out.body = JSON.parse(out.body); } catch { /* keep as template string */ }
        }
        return out;
      }),
    };
    try {
      await api("/api/zaps", { method: "POST", body: JSON.stringify(payload) });
      $("builderMsg").textContent = "Zap saved ✓";
      actions = []; renderActions(); $("zapName").value = "";
      refresh();
    } catch (e) { $("builderMsg").textContent = "Could not save: " + e.message; }
  });
  $("seedBtn").addEventListener("click", async () => {
    await api("/api/demo/seed", { method: "POST" });
    refresh();
  });
  $("checkBtn").addEventListener("click", async () => {
    const r = await api("/api/triggers/check", { method: "POST" });
    $("builderMsg").textContent = `Trigger check done — ${r.runs.length} run(s) fired.`;
    refresh();
  });
  renderActions();
  refresh();
  setInterval(refresh, 8000);
}

init();
