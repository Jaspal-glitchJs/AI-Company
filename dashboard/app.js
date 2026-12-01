// AI Company dashboard: vanilla JS, hash routing, polls the API every 3 seconds.
const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => "$" + Number(n || 0).toFixed(n >= 100 ? 0 : 2);
const ago = (iso) => {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return `${Math.max(0, Math.floor(s))}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return new Date(iso).toLocaleDateString();
};
const STATUS_LABEL = {
  working: "Working", with_ceo: "With the CEO", needs_you: "Needs you", review: "Review", waiting: "Waiting on team", queued: "Queued", idle: "Idle", disabled: "Disabled",
  running: "Running", waiting_human: "Question for you", waiting_approval: "Approval needed", needs_review: "Needs review", waiting_delegate: "Waiting on team",
  done: "Done", failed: "Failed", cancelled: "Cancelled",
};
const pill = (s) => `<span class="pill"><span class="dot s-${s}"></span>${STATUS_LABEL[s] || s}</span>`;

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (res.status === 401) { location.href = "/login"; throw new Error("Please sign in"); }
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return res.json();
}
const post = (p, body = {}) => api(p, { method: "POST", body: JSON.stringify(body) });
async function uploadFiles(fileList, { client_id = null, task_id = null } = {}) {
  const ids = [];
  for (const file of fileList || []) {
    const fd = new FormData();
    fd.append("file", file);
    if (client_id) fd.append("client_id", client_id);
    if (task_id) fd.append("task_id", task_id);
    const res = await fetch("/api/files", { method: "POST", body: fd });
    if (res.status === 401) { location.href = "/login"; throw new Error("Please sign in"); }
    const j = await res.json();
    if (!res.ok) throw new Error(`${file.name}: ${j.detail || res.statusText}`);
    ids.push(j.id);
  }
  return ids;
}
let CLIENTS = [];
async function loadClients() { CLIENTS = await api("/api/clients"); return CLIENTS; }
const clientOptions = (sel) => `<option value="">No client</option>` + CLIENTS.map((c) => `<option value="${c.id}" ${+sel === c.id ? "selected" : ""}>${esc(c.name)}</option>`).join("");
const kb = (n) => n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
const fileIcon = (name) => ({ pdf: "📕", xlsx: "📗", xlsm: "📗", csv: "📊", tsv: "📊", docx: "📘", png: "🖼️", jpg: "🖼️", jpeg: "🖼️", webp: "🖼️", gif: "🖼️" }[name.split(".").pop().toLowerCase()] || "📄");
const fileList = (files, del = false) => files.length ? `<table>${files.map((f) => `<tr>
  <td>${fileIcon(f.name)} <a href="${f.url}" download>${esc(f.name)}</a><div class="muted">${f.source === "agent" ? "Made by " + esc(f.agent_title || "the team") : "Uploaded by you"} · ${kb(f.size)} · ${new Date(f.created_at).toLocaleDateString()}</div></td>
  <td style="text-align:right"><a class="btn small" href="${f.url}" download>Download</a>${del ? ` <button class="btn small danger" data-delfile="${f.id}">Delete</button>` : ""}</td></tr>`).join("")}</table>` : `<p class="muted">No files yet.</p>`;
function toast(msg) {
  const t = document.createElement("div");
  t.className = "toast"; t.textContent = msg; document.body.appendChild(t);
  setTimeout(() => t.remove(), 3000);
}

let AGENTS = [];
const ASSISTANT_ID = 101;
const state = { dept: "", status: "", phase: "", q: "" };

// ------------------------------------------------------------------ banner
async function refreshBanner() {
  const s = await api("/api/summary");
  const b = $("#banner");
  let msg = "";
  if (!s.api_configured) msg = "⚠ No AI provider key saved yet. Open the Models page and add a key (Claude, ChatGPT, NVIDIA, Gemini, Groq…). Agents can't work until then.";
  else if (s.blocked) msg = `⏸ Agents paused: ${s.blocked}.`;
  b.textContent = msg; b.classList.toggle("hidden", !msg);
  return s;
}

// ------------------------------------------------------------------ views
async function overview() {
  await loadClients();
  const [s, events, review, questions] = await Promise.all([
    refreshBanner(), api("/api/events?limit=40"),
    api("/api/tasks?status=needs_review&limit=20&for_owner=1"), api("/api/tasks?status=waiting_human,waiting_approval&limit=20&for_owner=1"),
  ]);
  const ac = s.agent_counts, tc = s.task_counts;
  const pct = s.daily_budget ? Math.min(100, (s.spent_today / s.daily_budget) * 100) : 0;
  const inbox = [...questions, ...review];
  view.innerHTML = `
  <div class="panel assistant">
    <h3>✍️ Tell your assistant what you need</h3>
    <p class="muted">Write it any way you like: short, broken English, or your own language. Your assistant rewrites it as a clear plan and shows it to you first. Nothing goes to the CEO until you approve.</p>
    <form id="askAssistant">
      <textarea name="msg" rows="4" required placeholder="e.g. need more client from uk, accounting firm, do linkedin and email, budget small, start next month"></textarea>
      <div class="row" style="margin-top:8px;justify-content:space-between">
        <div class="row"><label class="muted">Client <select name="client_id">${clientOptions("")}</select></label>
          <label class="muted">📎 Files <input type="file" name="files" multiple></label></div>
        <button class="btn primary">Send to my assistant</button></div>
    </form>
  </div>
  <h2>Overview</h2>
  <div class="grid kpis">
    ${kpi(ac.working || 0, "Agents working", "working")}
    ${kpi((ac.waiting || 0) + (ac.queued || 0) + (ac.with_ceo || 0), "In meetings / queued", "waiting")}
    ${kpi((ac.needs_you || 0) + (ac.review || 0), "Need your attention", "needs_you")}
    ${kpi(ac.idle || 0, "Idle", "idle")}
    ${kpi(s.done_today, "Tasks done today", "done")}
    <div class="panel kpi"><div class="num">${money(s.spent_today)}</div><div class="lbl">Spent today of ${money(s.daily_budget)}</div>
      <div class="bar" style="margin-top:8px"><div style="width:${pct}%"></div></div></div>
  </div>
  <div class="grid two">
    <div class="panel">
      <h3>Your inbox (${inbox.length})</h3>
      ${inbox.length ? `<table>${inbox.map((t) => `<tr class="click" data-task="${t.id}"><td>${pill(t.status)}</td><td><b>${esc(t.title)}</b><div class="muted">${esc(t.agent_title)}</div>${t.ceo_note ? `<div class="ceo-note">👔 CEO: ${esc(t.ceo_note.slice(0, 160))}</div>` : ""}</td><td class="muted">${ago(t.updated_at)}</td></tr>`).join("")}</table>`
        : `<p class="muted">Nothing needs you right now. The CEO handles the team's reviews and questions and only sends you what needs you.</p>`}
      <h3 style="margin-top:18px">Tasks by status</h3>
      <div class="row">${["queued", "running", "waiting_delegate", "waiting_approval", "waiting_human", "needs_review", "done", "failed"].map((k) => `<a href="#/tasks">${pill(k)} <b>${tc[k] || 0}</b></a>`).join(" ")}</div>
      <p class="muted" style="margin-top:14px">Autopilot (recurring duties): <b>${s.autopilot ? "ON" : "OFF"}</b> · Total spend: ${money(s.total_spend)} · Running now: ${s.running}</p>
    </div>
    <div class="panel"><h3>Live activity</h3>${feed(events)}</div>
  </div>`;
  $("#askAssistant").onsubmit = async (e) => { e.preventDefault(); const f = e.target; try { await sendToAssistant(f.msg.value, +f.client_id.value || null, f.files.files); } catch (err) { toast(err.message); } };
}
async function sendToAssistant(msg, client_id = null, files = []) {
  const words = msg.trim().split(/\s+/).slice(0, 8).join(" ");
  const file_ids = await uploadFiles(files, { client_id });
  const t = await post("/api/tasks", { agent_id: ASSISTANT_ID, title: "Owner request: " + words, instructions: msg.trim(), client_id, file_ids });
  toast("Sent to your assistant"); location.hash = `#/task/${t.id}`;
}
const kpi = (n, l, s) => `<div class="panel kpi"><div class="num"><span class="dot s-${s}"></span> ${n}</div><div class="lbl">${l}</div></div>`;
const feed = (events) => events.length ? `<ul class="feed">${events.map((e) => `<li><div class="t">${ago(e.ts)} · ${esc(e.agent_title)}</div>
  ${e.task_id ? `<a href="#/task/${e.task_id}">#${e.task_id}</a> ` : ""}<b>${esc(e.kind)}</b> ${esc(e.message.slice(0, 220))}</li>`).join("")}</ul>` : `<p class="muted">No activity yet.</p>`;

async function team() {
  await refreshBanner();
  AGENTS = await api("/api/agents");
  const depts = [...new Set(AGENTS.map((a) => a.department))].sort((a, b) => (b === "Owner's Office") - (a === "Owner's Office"));
  const list = AGENTS.filter((a) => (!state.dept || a.department === state.dept) && (!state.status || a.status === state.status)
    && (!state.phase || a.tier === state.phase) && (!state.q || a.title.toLowerCase().includes(state.q.toLowerCase())));
  const counts = {};
  AGENTS.forEach((a) => (counts[a.status] = (counts[a.status] || 0) + 1));
  view.innerHTML = `
  <h2>Team <span class="muted">· ${AGENTS.length} AI employees</span></h2>
  <div class="row filters">
    <input id="fq" placeholder="Search roles…" value="${esc(state.q)}">
    <select id="fd"><option value="">All departments</option>${depts.map((d) => `<option ${d === state.dept ? "selected" : ""}>${esc(d)}</option>`).join("")}</select>
    <select id="fs"><option value="">All statuses</option>${Object.keys(counts).map((s) => `<option value="${s}" ${s === state.status ? "selected" : ""}>${STATUS_LABEL[s]} (${counts[s]})</option>`).join("")}</select>
    <select id="fp"><option value="">All tiers</option>${["Core", "Growth", "Expansion"].map((p) => `<option ${p === state.phase ? "selected" : ""}>${p}</option>`).join("")}</select>
  </div>
  ${depts.map((d) => {
    const ag = list.filter((a) => a.department === d);
    if (!ag.length) return "";
    return `<section class="dept"><h3>${esc(d)} <span class="muted">${ag.length}</span></h3><div class="cards">${ag.map(card).join("")}</div></section>`;
  }).join("") || `<p class="muted">No agents match.</p>`}`;
  $("#fq").oninput = (e) => { state.q = e.target.value; team().then(() => { const f = $("#fq"); f.focus(); f.setSelectionRange(f.value.length, f.value.length); }); };
  $("#fd").onchange = (e) => { state.dept = e.target.value; team(); };
  $("#fs").onchange = (e) => { state.status = e.target.value; team(); };
  $("#fp").onchange = (e) => { state.phase = e.target.value; team(); };
}
const card = (a) => `<div class="card" data-agent="${a.id}">
  <div class="name"><span class="dot s-${a.status}" title="${STATUS_LABEL[a.status]}"></span><span>${esc(personName(a.id))} · ${esc(a.title)}</span></div>
  <div class="meta"><span>#${a.id} · ${a.tier} · ${a.model.replace("claude-", "").replace(/-\d.*$/, "")}</span><span>${a.done} done</span></div>
  <div class="cur ${a.task_title ? "" : "muted"}">${a.task_title ? `${STATUS_LABEL[a.status]}: ${esc(a.task_title)}` : "Idle"}</div></div>`;

async function agentPage(id) {
  await Promise.all([refreshBanner(), loadProviders()]);
  const a = await api(`/api/agents/${id}`);
  const list = (xs) => `<ul class="tight">${xs.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`;
  view.innerHTML = `
  <p><a href="#/team">← Team</a></p>
  <div class="row" style="justify-content:space-between"><h2><img class="face" style="width:44px;height:44px;vertical-align:middle;margin-right:8px" data-id="${a.id}" src="${faceUrl(a.id)}" alt="" onerror="fallbackFace(this)">${esc(personName(a.id))} <span class="muted">· ${esc(a.title)} #${a.id}</span></h2>${pill(a.status.status)}</div>
  <div class="grid two">
    <div class="grid">
      <div class="panel">
        <h3>Assign a task to this agent</h3>
        <form id="agentTask">
          <input name="title" placeholder="Title" required maxlength="200" style="width:100%;margin-bottom:8px">
          <textarea name="instructions" rows="5" required placeholder="Instructions, context, format, deadline…"></textarea>
          <div class="row end" style="margin-top:8px"><button class="btn primary">Assign</button></div>
        </form>
      </div>
      <div class="panel"><h3>Tasks (${a.tasks.length})</h3>${taskTable(a.tasks)}</div>
      <div class="panel"><h3>Role profile</h3>
        <p>${esc(a.purpose)}</p>
        <h3>Responsibilities</h3>${list(a.responsibilities)}
        <h3>Technical skills</h3>${list(a.technical_skills)}
        <h3>Soft skills</h3>${list(a.soft_skills)}
        <h3>Tools</h3>${list(a.tools)}
        <h3>KPIs</h3>${list(a.kpis)}
        ${a.ai_support ? `<h3>Specialist playbooks</h3><p>${esc(a.ai_support)}</p>` : ""}
        <p><a href="/api/agents/${a.id}/prompt" target="_blank">View full system prompt →</a></p>
      </div>
    </div>
    <div class="grid" style="align-content:start">
      <div class="panel"><div class="kv">
        <div>Department</div><div>${esc(a.department)}</div>
        <div>Tier</div><div>${a.tier} · Phase ${a.phase}</div>
        <div>Reports to</div><div>${a.chain.length ? `<a href="#/agent/${a.chain[0].id}">${esc(a.chain[0].title)}</a>` : "Board / Owners (you)"}</div>
        <div>Model</div><div>${a.model} · effort ${a.effort}</div>
        <div>Qualifications</div><div>${esc(a.qualifications)}</div>
      </div>
      <h3 style="margin-top:14px">Model for this agent</h3>
      ${pickerHtml("ag", a.model_override || "", true)}
      <div class="row" style="margin-top:10px">
        <button class="btn small ${a.enabled ? "danger" : ""}" id="toggleAgent">${a.enabled ? "Disable agent" : "Enable agent"}</button>
      </div></div>
      <div class="panel"><h3>Direct reports (${a.direct_reports.length})</h3>${a.direct_reports.length ? `<ul class="tight">${a.direct_reports.map((r) => `<li><a href="#/agent/${r.id}">${esc(r.title)}</a></li>`).join("")}</ul>` : `<p class="muted">None</p>`}</div>
      <div class="panel"><h3>Memory notes</h3>${a.notes.length ? list(a.notes.slice().reverse()) : `<p class="muted">No notes yet.</p>`}</div>
    </div>
  </div>`;
  $("#agentTask").onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const t = await post("/api/tasks", { agent_id: a.id, title: f.get("title"), instructions: f.get("instructions") });
    toast(`Task #${t.id} assigned`); location.hash = `#/task/${t.id}`;
  };
  wirePicker("ag", async (ref) => {
    await api(`/api/agents/${a.id}`, { method: "PATCH", body: JSON.stringify({ model_override: ref }) });
    toast(ref ? `Model set to ${ref}` : "Using the company default"); render();
  });
  $("#toggleAgent").onclick = async () => { await api(`/api/agents/${a.id}`, { method: "PATCH", body: JSON.stringify({ enabled: !a.enabled }) }); render(); };
}
const taskTable = (ts) => ts.length ? `<table><tr><th>#</th><th>Task</th><th>Status</th><th>Source</th><th>Cost</th><th>Updated</th></tr>
  ${ts.map((t) => `<tr class="click" data-task="${t.id}"><td>${t.id}</td><td>${esc(t.title)}<div class="muted">${esc(t.agent_title)}</div></td><td>${pill(t.status)}</td><td class="muted">${t.source}</td><td>${money(t.cost)}</td><td class="muted">${ago(t.updated_at)}</td></tr>`).join("")}</table>`
  : `<p class="muted">No tasks yet.</p>`;

async function tasksPage() {
  await refreshBanner();
  const ts = await api("/api/tasks?limit=400");
  const cols = [["queued", "Queued"], ["running", "In progress"], ["waiting_delegate", "Waiting on team"],
    ["waiting_approval", "Approval needed"], ["waiting_human", "Question for you"], ["needs_review", "Needs review"],
    ["done", "Done"]];
  const other = ts.filter((t) => ["failed", "cancelled"].includes(t.status));
  view.innerHTML = `<h2>Tasks</h2>
  <div class="board">${cols.map(([k, l]) => {
    const items = ts.filter((t) => t.status === k);
    return `<div class="col"><h3><span>${pill(k)}</span><span class="muted">${items.length}</span></h3>
      ${items.slice(0, 60).map((t) => `<div class="tcard" data-task="${t.id}"><b>#${t.id}</b> ${esc(t.title)}<div class="who">${esc(t.agent_title)} · ${ago(t.updated_at)}</div></div>`).join("")}</div>`;
  }).join("")}</div>
  ${other.length ? `<div class="panel" style="margin-top:14px"><h3>Failed / cancelled</h3>${taskTable(other)}</div>` : ""}`;
}

async function taskPage(id) {
  await refreshBanner();
  const t = await api(`/api/tasks/${id}`);
  const treeHtml = (n) => `<li class="${n.id === t.id ? "cur" : ""}"><span class="dot s-${n.status}"></span> <a href="#/task/${n.id}">#${n.id} ${esc(n.title)}</a> <span class="muted">— ${esc(n.agent_title)}</span>${n.children.length ? `<ul>${n.children.map(treeHtml).join("")}</ul>` : ""}</li>`;
  let actions = "";
  const isBrief = t.agent_id === ASSISTANT_ID;
  let pendingAction = null;
  if (t.status === "waiting_approval") {
    pendingAction = (await api(`/api/actions?task_id=${t.id}&status=pending`))[0] || null;
  }
  const withCeo = t.handler === "ceo" && ["needs_review", "waiting_human", "waiting_approval"].includes(t.status);
  const ceoBox = withCeo
    ? `<div class="panel ceo-box"><h3>👔 The CEO is deciding this</h3><p class="muted">You don't need to do anything. If the CEO needs you, it will show up in your inbox. You can still decide yourself below.</p></div>`
    : t.ceo_note && ["needs_review", "waiting_human", "waiting_approval"].includes(t.status)
      ? `<div class="panel ceo-box"><h3>👔 The CEO needs you</h3><p>${esc(t.ceo_note)}</p></div>` : "";
  if (pendingAction) {
    const args = pendingAction.arguments || {};
    const fields = Object.entries(args).filter(([, v]) => typeof v === "string");
    actions = `<div class="panel assistant"><h3>🔐 Approval needed</h3>
      <p><b>${esc(pendingAction.agent_title)}</b> wants to run <b>${esc(pendingAction.app)}: ${esc(pendingAction.tool)}</b>.
      Nothing has happened yet. It only runs if you approve.</p>
      ${fields.map(([k, v]) => `<label class="block">${esc(k)}<textarea data-arg="${esc(k)}" rows="${v.length > 120 ? 6 : 2}">${esc(v)}</textarea></label>`).join("")}
      <details ${fields.length ? "" : "open"}><summary class="muted">All details (advanced)</summary>
        <textarea id="argsJson" rows="8" style="font-family:monospace">${esc(JSON.stringify(args, null, 2))}</textarea></details>
      <div class="row end" style="margin-top:8px"><button class="btn primary" id="approveAction">Approve &amp; run</button></div>
      <textarea id="declineReason" rows="2" placeholder="Reason for declining (the agent will see it)" style="margin-top:10px"></textarea>
      <div class="row end" style="margin-top:6px"><button class="btn danger" id="declineAction">Decline</button></div></div>`;
  }
  else if (isBrief && t.status === "needs_review") actions = `
    <div class="panel assistant"><h3>Here's what I understood</h3><p>${esc(t.summary)}</p>
      <h3>Changes needed / suggestions</h3><div class="deliverable" style="max-height:220px">${esc(t.review_reason || "None")}</div>
      <h3 style="margin-top:14px">The plan for the CEO (you can edit it)</h3>
      <input id="bTitle" value="${esc(t.forward_title || t.title)}" style="width:100%;margin-bottom:8px">
      <textarea id="bBody" rows="16">${esc(t.deliverable || "")}</textarea>
      <div class="row end" style="margin-top:8px"><button class="btn primary" id="approveBrief">Approve &amp; send to CEO</button></div>
      <h3 style="margin-top:14px">Or tell your assistant what to change</h3>
      <textarea id="fb" rows="3" placeholder="e.g. no, budget is 2000 dollar, and also canada"></textarea>
      <div class="row end" style="margin-top:8px"><button class="btn" id="reject">Send corrections</button></div></div>`;
  else if (t.kind === "knowledge_update" && t.status === "needs_review") actions = `
    <div class="panel assistant"><h3>📚 Proposed update to company knowledge</h3>
      <p class="muted">If you approve, every agent will use this from their next task. You can edit it first.</p>
      <input id="bTitle" value="${esc(t.forward_title || t.summary || "")}" style="width:100%;margin-bottom:8px">
      <textarea id="bBody" rows="14">${esc(t.deliverable || "")}</textarea>
      <div class="row end" style="margin-top:8px"><button class="btn primary" id="approveBrief">Approve &amp; add to knowledge</button></div>
      <h3 style="margin-top:14px">Or send it back</h3>
      <textarea id="fb" rows="3" placeholder="What should be checked or changed?"></textarea>
      <div class="row end" style="margin-top:8px"><button class="btn" id="reject">Send back</button></div></div>`;
  else if (isBrief && t.forwarded_task_id) actions = `
    <div class="panel assistant"><h3>✅ Sent to the CEO</h3><p>Your approved plan is now <a href="#/task/${t.forwarded_task_id}">task #${t.forwarded_task_id}</a> with the CEO.</p></div>`;
  else if (t.status === "needs_review") actions = `
    <div class="panel"><h3>Your review</h3>${t.review_reason ? `<p class="muted">Agent says: ${esc(t.review_reason)}</p>` : ""}
      <textarea id="fb" rows="3" placeholder="Feedback (required to send back; optional note when approving)"></textarea>
      <div class="row end" style="margin-top:8px"><button class="btn" id="reject">Send back with feedback</button><button class="btn primary" id="approve">Approve</button></div></div>`;
  else if (t.status === "waiting_human") actions = `
    <div class="panel"><h3>Question for you</h3><p><b>${esc(t.question)}</b></p>
      <textarea id="ans" rows="3" placeholder="Your answer"></textarea>
      <div class="row end" style="margin-top:8px"><button class="btn primary" id="answer">Send answer</button></div></div>`;
  view.innerHTML = `
  <p><a href="#/tasks">← Tasks</a></p>
  <div class="row" style="justify-content:space-between"><h2>#${t.id} ${esc(t.title)}</h2>${pill(t.status)}</div>
  <div class="grid two">
    <div class="grid" style="align-content:start">
      ${ceoBox}${actions}
      ${t.deliverable && !((isBrief || t.kind === "knowledge_update") && t.status === "needs_review") ? `<div class="panel"><h3>${isBrief ? "Approved plan" : "Deliverable"}</h3>${t.summary ? `<p><b>${esc(t.summary)}</b></p>` : ""}<div class="deliverable">${esc(t.deliverable)}</div></div>` : ""}
      ${t.status === "done" && t.deliverable && t.events.some((e) => e.kind === "approved") ? `<div class="panel row" style="justify-content:space-between">
        <span>${t.example ? "📚 Agents learn from this approved work." : "🚫 Not used as an example."}</span>
        <button class="btn small" id="exToggle">${t.example ? "Don't learn from this" : "Use as an example"}</button></div>` : ""}
      ${t.error ? `<div class="panel"><h3>Error</h3><p>${esc(t.error)}</p><button class="btn" id="retry">Retry</button></div>` : ""}
      <div class="panel"><h3>📎 Files (${t.files.length})</h3>${fileList(t.files)}
        <div class="row" style="margin-top:8px"><input type="file" id="moreFiles" multiple><button class="btn small" id="addFiles">Attach to this task</button></div></div>
      <div class="panel"><h3>${isBrief ? "What you wrote" : "Instructions"}</h3><div class="deliverable">${esc(t.instructions)}</div></div>
    </div>
    <div class="grid" style="align-content:start">
      <div class="panel"><div class="kv">
        <div>Agent</div><div><a href="#/agent/${t.agent_id}">${esc(t.agent_title)}</a></div>
        <div>Client</div><div>${t.client ? `<a href="#/client/${t.client.id}">${esc(t.client.name)}</a>` : "—"}</div>
        <div>Source</div><div>${t.source}${t.parent_id ? ` (from <a href="#/task/${t.parent_id}">#${t.parent_id}</a>)` : ""}</div>
        <div>Model turns</div><div>${t.turns}</div>
        <div>Tokens</div><div>${(t.input_tokens + t.output_tokens).toLocaleString()}</div>
        <div>Cost</div><div>${money(t.cost)}</div>
        <div>Web searches</div><div>${t.searches || 0}</div>
        <div>Created</div><div>${new Date(t.created_at).toLocaleString()}</div>
      </div>
      ${["done", "failed", "cancelled"].includes(t.status) ? "" : `<div class="row end" style="margin-top:10px"><button class="btn small danger" id="cancel">Cancel task</button></div>`}</div>
      <div class="panel tree"><h3>Delegation tree</h3><ul>${treeHtml(t.tree)}</ul></div>
      <div class="panel"><h3>Activity</h3><ul class="feed">${t.events.slice().reverse().map((e) => `<li><div class="t">${ago(e.ts)} · ${esc(e.kind)}</div>${esc(e.message)}</li>`).join("")}</ul></div>
    </div>
  </div>`;
  const on = (sel, fn) => { const el = $(sel); if (el) el.onclick = async () => { try { await fn(); render(); } catch (e) { toast(e.message); } }; };
  on("#addFiles", async () => {
    const n = $("#moreFiles").files.length;
    if (!n) throw new Error("Choose a file first");
    await uploadFiles($("#moreFiles").files, { task_id: t.id, client_id: t.client_id });
    toast(`${n} file(s) attached. Agents see them next time they work on this task.`);
  });
  on("#approveAction", async () => {
    let args;
    try { args = JSON.parse($("#argsJson").value || "{}"); } catch { throw new Error("The advanced details are not valid JSON"); }
    view.querySelectorAll("[data-arg]").forEach((el) => { args[el.dataset.arg] = el.value; });
    toast("Running…");
    const r = await post(`/api/actions/${pendingAction.id}/approve`, { arguments: args });
    toast(r.status === "done" ? "Done ✅" : "It ran but reported an error. See the activity log.");
  });
  on("#declineAction", () => post(`/api/actions/${pendingAction.id}/decline`, { reason: $("#declineReason").value }));
  on("#approveBrief", () => post(`/api/tasks/${id}/approve`, { brief: $("#bBody").value, title: $("#bTitle").value }));
  on("#approve", () => post(`/api/tasks/${id}/approve`, { text: $("#fb").value }));
  on("#reject", () => post(`/api/tasks/${id}/reject`, { text: $("#fb").value }));
  on("#answer", () => post(`/api/tasks/${id}/answer`, { text: $("#ans").value }));
  on("#cancel", () => confirm("Cancel this task and its delegated sub-tasks?") && post(`/api/tasks/${id}/cancel`));
  on("#retry", () => post(`/api/tasks/${id}/retry`));
  on("#exToggle", () => post(`/api/tasks/${id}/example`, { use: !t.example }));
}


// ------------------------------------------------------------------ model picker (shared)
let PROVIDERS = [];
async function loadProviders() { PROVIDERS = await api("/api/providers"); return PROVIDERS; }
const usable = () => PROVIDERS.filter((p) => p.key_saved || !p.needs_key);
function splitRef(ref) {
  if (["opus", "sonnet", "haiku"].includes(ref)) return ["anthropic", { opus: "claude-opus-5-5", sonnet: "claude-sonnet-5-5", haiku: "claude-haiku-5-5" }[ref]];
  const i = (ref || "").indexOf(":");
  return i > 0 ? [ref.slice(0, i), ref.slice(i + 1)] : ["", ""];
}
function pickerHtml(id, ref, allowDefault) {
  const [pid, model] = splitRef(ref);
  return `<div class="row picker" id="${id}-picker">
    <select id="${id}-prov">
      ${allowDefault ? `<option value="">Company default</option>` : `<option value="">Choose provider…</option>`}
      ${PROVIDERS.map((p) => `<option value="${p.id}" ${p.id === pid ? "selected" : ""} ${p.key_saved || !p.needs_key ? "" : "disabled"}>${esc(p.name)}${p.key_saved || !p.needs_key ? "" : " (no key)"}</option>`).join("")}
    </select>
    <input id="${id}-model" data-keep list="${id}-list" placeholder="model name" value="${esc(model)}" style="min-width:220px">
    <datalist id="${id}-list"></datalist>
    <button class="btn small" type="button" id="${id}-load">Load models</button>
    <button class="btn small primary" type="button" id="${id}-save">Save</button>
  </div>`;
}
function wirePicker(id, onSave) {
  const prov = $(`#${id}-prov`), model = $(`#${id}-model`), list = $(`#${id}-list`);
  const fill = (models) => { list.innerHTML = models.map((m) => `<option value="${esc(m)}">`).join(""); };
  const load = async () => {
    if (!prov.value) return;
    const p = PROVIDERS.find((x) => x.id === prov.value);
    fill(p?.suggested || []);
    try { const r = await api(`/api/providers/${prov.value}/models`); fill(r.models); toast(`${r.models.length} models loaded, click the model box to pick`); }
    catch (e) { toast(e.message); }
  };
  $(`#${id}-load`).onclick = load;
  prov.onchange = () => { model.value = ""; if (prov.value) load(); };
  $(`#${id}-save`).onclick = async () => {
    if (prov.value && !model.value.trim()) return toast("Type or pick a model name first");
    try { await onSave(prov.value ? `${prov.value}:${model.value.trim()}` : ""); } catch (e) { toast(e.message); }
  };
}

async function modelsPage() {
  await refreshBanner();
  const [s] = await Promise.all([api("/api/settings"), loadProviders()]);
  const badge = (p) => p.free === true ? `<span class="pill" style="color:var(--done)">free tier</span>` : p.free === false ? `<span class="pill">paid</span>` : "";
  const status = (p) => !p.needs_key ? `<span class="pill"><span class="dot s-done"></span>no key needed</span>`
    : p.key_saved ? `<span class="pill"><span class="dot s-done"></span>saved ${esc(p.key_hint)}${p.key_source === "env" ? " (from .env)" : ""}</span>`
    : `<span class="pill"><span class="dot"></span>not set</span>`;
  view.innerHTML = `<h2>AI models &amp; API keys</h2>
  <div class="panel" style="margin-bottom:16px">
    <h3>Which model do the agents use?</h3>
    <label class="block"><input type="radio" name="mode" value="mix" ${s.cost_mode === "mix" ? "checked" : ""}> <b>Mix (cheapest)</b>: Claude for the CEO &amp; your assistant, a free model for everyone else (e.g. Ollama on this PC)</label>
    <div id="mix-box" class="${s.cost_mode === "mix" ? "" : "hidden"}">${pickerHtml("team", s.team_model, false)}
      <p class="muted">Team model now: <b>${esc(s.team_model || "none chosen yet")}</b>. Local models are free but slower, and do one task at a time. The CEO checks their work.</p></div>
    <label class="block"><input type="radio" name="mode" value="economy" ${s.cost_mode === "economy" ? "checked" : ""}> <b>Claude Economy</b>: Haiku for everyone, Sonnet for the CEO &amp; your assistant (cheapest Claude)</label>
    <label class="block"><input type="radio" name="mode" value="balanced" ${s.cost_mode === "balanced" ? "checked" : ""}> <b>Claude Balanced</b>: Opus executives, Sonnet specialists, Haiku juniors (best quality)</label>
    <label class="block"><input type="radio" name="mode" value="single" ${s.cost_mode === "single" ? "checked" : ""}> <b>One model for everyone</b> (any provider below)</label>
    <div id="single-box" class="${s.cost_mode === "single" ? "" : "hidden"}">${pickerHtml("def", s.default_model, false)}
      <p class="muted">Current: <b>${esc(s.default_model || "none chosen yet")}</b></p></div>
    <div class="panel" style="margin:12px 0;background:color-mix(in srgb,var(--done) 6%,var(--panel))">
      <h3>📚 Learning from approved work</h3>
      <p class="muted" style="margin:0 0 8px">Every task the CEO or you approved becomes an example. Agents get the closest examples when they start similar work, so they learn your firm's style with any model. <b>${s.examples}</b> approved example${s.examples === 1 ? "" : "s"} so far.</p>
      <a class="btn small" href="/api/training/export" download>Download as training data (.jsonl)</a>
      <span class="muted">Use this later to fine-tune your own open model.</span>
    </div>
    <p class="muted">You can also give any single agent its own model on its page. Web search and accurate cost tracking (daily cap) work with Claude only. For other providers, watch spending in their own dashboard.</p>
  </div>
  <div class="panel">
    <h3>API keys</h3>
    <p class="muted">Keys are saved only in this app's database on this computer and never shown in full again.</p>
    <table><tr><th>Provider</th><th>Status</th><th>Key</th><th></th></tr>
    ${PROVIDERS.map((p) => `<tr>
      <td><b>${esc(p.name)}</b> ${badge(p)}<div class="muted" style="max-width:360px">${esc(p.note)}${p.key_url ? ` <a href="${p.key_url}" target="_blank" rel="noopener">Get key →</a>` : ""}</div></td>
      <td>${status(p)}</td>
      <td>${p.custom_url || p.id === "ollama" ? `<input data-keep id="url-${p.id}" placeholder="https://…/v1" value="${esc(p.base_url || "")}" style="width:100%;margin-bottom:4px">` : ""}
          ${p.needs_key ? `<input data-keep id="key-${p.id}" type="password" autocomplete="off" placeholder="${p.key_saved ? "paste a new key to replace" : "paste API key"}" style="width:100%">` : ""}</td>
      <td class="row" style="flex-wrap:nowrap"><button class="btn small primary" data-save="${p.id}">Save</button>
          <button class="btn small" data-test="${p.id}">Test</button>
          ${p.key_saved && p.key_source === "saved" ? `<button class="btn small danger" data-del="${p.id}">Remove</button>` : ""}</td>
    </tr><tr class="hidden" id="res-${p.id}"><td colspan="4"></td></tr>`).join("")}
    </table>
  </div>`;
  const saveMode = async (mode, extra = {}) => { await api("/api/settings", { method: "PUT", body: JSON.stringify({ cost_mode: mode, ...extra }) }); };
  document.querySelectorAll('input[name=mode]').forEach((r) => r.onchange = async () => {
    $("#single-box").classList.toggle("hidden", r.value !== "single");
    $("#mix-box").classList.toggle("hidden", r.value !== "mix");
    if ((r.value !== "single" || s.default_model) && (r.value !== "mix" || s.team_model)) { await saveMode(r.value); toast("Saved"); }
  });
  wirePicker("team", async (ref) => { if (!ref) return toast("Choose a provider"); await saveMode("mix", { team_model: ref }); toast(`Team now uses ${ref}; CEO and assistant stay on Claude`); render(); });
  wirePicker("def", async (ref) => { if (!ref) return toast("Choose a provider"); await saveMode("single", { default_model: ref }); toast(`All agents now use ${ref}`); render(); });
  const result = (pid, ok, msg) => { const row = $(`#res-${pid}`); row.classList.remove("hidden"); row.firstElementChild.innerHTML = `${ok ? "✅" : "❌"} ${esc(msg)}`; };
  view.querySelectorAll("[data-save]").forEach((b) => b.onclick = async () => {
    const pid = b.dataset.save, k = $(`#key-${pid}`), u = $(`#url-${pid}`);
    const body = {};
    if (k && k.value.trim()) body.api_key = k.value.trim();
    if (u) body.base_url = u.value.trim();
    if (!Object.keys(body).length) return toast("Paste a key first");
    try { await api(`/api/providers/${pid}/key`, { method: "PUT", body: JSON.stringify(body) }); if (k) k.value = ""; toast("Saved, testing…");
      const t = await post(`/api/providers/${pid}/test`); await modelsPage(); result(pid, t.ok, t.message); }
    catch (e) { toast(e.message); }
  });
  view.querySelectorAll("[data-test]").forEach((b) => b.onclick = async () => {
    const pid = b.dataset.test; result(pid, true, "Testing…");
    const t = await post(`/api/providers/${pid}/test`); result(pid, t.ok, t.message);
  });
  view.querySelectorAll("[data-del]").forEach((b) => b.onclick = async () => {
    if (!confirm("Remove this saved key?")) return;
    await api(`/api/providers/${b.dataset.del}/key`, { method: "DELETE" }); toast("Key removed"); modelsPage();
  });
}


async function appsPage() {
  await refreshBanner();
  const { connections, departments } = await api("/api/connections");
  const ruleSel = (c, t) => `<select data-rule="${c.id}" data-tool="${esc(t.name)}">
    ${[["allowed", "Allowed (runs directly)"], ["approval", "Needs my approval"], ["blocked", "Blocked"]].map(([v, l]) => `<option value="${v}" ${t.rule === v ? "selected" : ""}>${l}</option>`).join("")}</select>`;
  const signin = new URLSearchParams(location.hash.split("?")[1] || "").get("signin");
  view.innerHTML = `<h2>Connected apps</h2>
  ${signin ? `<p class="${signin === "ok" ? "" : "error"}">${signin === "ok" ? "✅ Signed in. Agents can now use it; changes and uploads wait for approval." : "❌ Sign-in " + esc(signin)}</p>` : ""}
  <div class="panel" style="margin-bottom:16px">
    <h3>QuickBooks Online &amp; Xero (direct, free)</h3>
    <ol class="tight">
      <li>Create a free developer account: <a href="https://developer.intuit.com" target="_blank" rel="noopener">developer.intuit.com</a> (QuickBooks; it includes a free test company with sample data) or <a href="https://developer.xero.com/app/manage" target="_blank" rel="noopener">developer.xero.com</a> (Xero, choose "Web app").</li>
      <li>Create an app there and add this <b>Redirect URI</b>: <code>${esc(location.origin)}/api/oauth/callback</code></li>
      <li>Copy the app's <b>Client ID</b> and <b>Client Secret</b> below and click <b>Add</b>, then <b>Sign in</b> and choose the company.</li>
    </ol>
    <p class="muted">Safety: reading the books and reports runs directly. Creating or changing records waits for approval. Payments, deletions and voids always come to you. Tasks for these teams always run on Claude, never a free model.</p>
    <form id="addAcc" class="grid" style="grid-template-columns:1fr 1fr;gap:8px;max-width:820px">
      <label>App<select name="kind"><option value="quickbooks">QuickBooks Online</option><option value="xero">Xero</option></select></label>
      <label>Environment (QuickBooks)<select name="environment"><option value="sandbox">Test company (sandbox)</option><option value="production">Real companies (production)</option></select></label>
      <label>Client ID<input name="client_id" data-keep autocomplete="off" required style="width:100%"></label>
      <label>Client Secret<input name="client_secret" data-keep type="password" autocomplete="off" required style="width:100%"></label>
      <div></div><div class="row end"><button class="btn primary">Add</button></div>
    </form>
    <p id="accMsg"></p>
  </div>
  <div class="panel" style="margin-bottom:16px">
    <h3>YouTube (direct, free)</h3>
    <ol class="tight">
      <li>Go to <a href="https://console.cloud.google.com" target="_blank" rel="noopener">console.cloud.google.com</a>, create a project and enable <b>YouTube Data API v3</b>.</li>
      <li>Under <b>OAuth consent screen</b> pick "External" and add your own Google account as a test user.</li>
      <li>Under <b>Credentials</b> create an <b>OAuth client ID</b> (type "Web application") with this <b>Authorized redirect URI</b>: <code>${esc(location.origin)}/api/oauth/callback</code></li>
      <li>Paste the Client ID and Client Secret below, click <b>Add</b>, then <b>Sign in</b> with the Google account that owns your channel.</li>
    </ol>
    <p class="muted">Reading your channel runs directly. Uploads wait for approval unless you set UPLOAD_VIDEO to "Allowed". Google keeps API uploads <b>private</b> until your project passes its free audit (request it in Google Cloud once you are happy), and allows about 6 uploads a day. Turn on the daily video in <a href="#/settings">Settings</a>.</p>
    <form id="addYt" class="grid" style="grid-template-columns:1fr 1fr;gap:8px;max-width:820px">
      <label>Client ID<input name="client_id" data-keep autocomplete="off" required style="width:100%"></label>
      <label>Client Secret<input name="client_secret" data-keep type="password" autocomplete="off" required style="width:100%"></label>
      <div></div><div class="row end"><button class="btn primary">Add</button></div>
    </form>
    <p id="ytMsg"></p>
  </div>
  <div class="panel" style="margin-bottom:16px">
    <h3>How to connect your apps (Composio, free plan)</h3>
    <ol class="tight">
      <li>Sign up at <a href="https://composio.dev" target="_blank" rel="noopener">composio.dev</a> (free, no card).</li>
      <li>In Composio, connect the apps you want: Gmail, Google Drive, QuickBooks, HubSpot, LinkedIn, Facebook, Instagram, TikTok…</li>
      <li>Create an <b>MCP server</b> there and pick the actions agents may use. Copy its <b>URL</b> and your <b>API key</b>.</li>
      <li>Paste them below and click <b>Connect</b>. The app lists the tools and sets safe rules automatically.</li>
    </ol>
    <p class="muted">Safety: reading data runs directly. Anything that sends, posts, creates, edits, deletes or pays waits for your approval in your inbox. You can change any tool's rule below.</p>
    <form id="addConn" class="grid" style="grid-template-columns:1fr 2fr;gap:8px;max-width:820px">
      <label>Name<input name="name" value="Composio" maxlength="40" style="width:100%"></label>
      <label>MCP server URL<input name="url" data-keep placeholder="https://…" required style="width:100%"></label>
      <label>Key header<select name="header_name"><option value="x-api-key">x-api-key (Composio)</option><option value="x-consumer-api-key">x-consumer-api-key (Composio Connect)</option><option value="Authorization">Authorization: Bearer (Zapier)</option></select></label>
      <label>API key<input name="api_key" data-keep type="password" autocomplete="off" placeholder="paste key" style="width:100%"></label>
      <div></div><div class="row end"><button class="btn primary">Connect</button></div>
    </form>
    <p id="connMsg"></p>
  </div>
  ${connections.length ? connections.map((c) => `<div class="panel" style="margin-bottom:16px">
    <div class="row" style="justify-content:space-between"><h3>${esc(c.name)} ${c.enabled ? "" : '<span class="pill">disabled</span>'}</h3>
      <div class="row">${c.kind ? `<a class="btn small primary" href="/api/connections/${c.id}/signin">${c.signed_in ? "Sign in again" : "Sign in"}</a>` : `<button class="btn small" data-refresh="${c.id}">Refresh tools</button>`}
        <button class="btn small" data-toggle="${c.id}" data-on="${c.enabled ? 1 : 0}">${c.enabled ? "Disable" : "Enable"}</button>
        <button class="btn small danger" data-remove="${c.id}">Remove</button></div></div>
    <p class="muted">${c.kind ? (c.signed_in ? `✅ Signed in${c.org ? " to " + esc(c.org) : ""}` : "⚠️ Not signed in yet") : esc(c.url) + " · key " + esc(Object.values(c.headers)[0] || "none")} · ${c.tools.length} tools: ${c.counts.allowed} allowed, ${c.counts.approval} need approval, ${c.counts.blocked} blocked</p>
    <details><summary><b>Which departments can use it</b> (${c.departments.length})</summary>
      <div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(260px,1fr));margin-top:8px">
      ${departments.map((d) => `<label><input type="checkbox" data-dept="${c.id}" value="${esc(d)}" ${c.departments.includes(d) ? "checked" : ""}> ${esc(d)}</label>`).join("")}</div>
      <div class="row end"><button class="btn small primary" data-savedepts="${c.id}">Save departments</button></div></details>
    <details><summary><b>Tools &amp; rules</b></summary>
      <table>${c.tools.map((t) => `<tr><td><b>${esc(t.name)}</b><div class="muted">${esc(t.description)}</div></td><td>${ruleSel(c, t)}</td></tr>`).join("") || "<tr><td class='muted'>No tools yet. Click Refresh tools.</td></tr>"}</table></details>
  </div>`).join("") : `<p class="muted">No apps connected yet.</p>`}`;
  $("#addConn").onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    $("#connMsg").textContent = "Connecting…";
    try {
      const r = await post("/api/connections", { name: f.get("name"), url: f.get("url"), header_name: f.get("header_name"), api_key: f.get("api_key") });
      await appsPage(); $("#connMsg").textContent = (r.ok ? "✅ " : "❌ ") + r.message;
    } catch (err) { $("#connMsg").textContent = "❌ " + err.message; }
  };
  $("#addAcc").onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    try {
      await post("/api/connections/accounting", { kind: f.get("kind"), environment: f.get("environment"), client_id: f.get("client_id"), client_secret: f.get("client_secret") });
      await appsPage(); toast("Added. Now click Sign in on it.");
    } catch (err) { $("#accMsg").textContent = "❌ " + err.message; }
  };
  $("#addYt").onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    try {
      await post("/api/connections/accounting", { kind: "youtube", client_id: f.get("client_id"), client_secret: f.get("client_secret") });
      await appsPage(); toast("Added. Now click Sign in on it.");
    } catch (err) { $("#ytMsg").textContent = "❌ " + err.message; }
  };
  const put = (u, b) => api(u, { method: "PUT", body: JSON.stringify(b) });
  view.querySelectorAll("[data-rule]").forEach((sel) => sel.onchange = async () => {
    await put(`/api/connections/${sel.dataset.rule}/tools/${encodeURIComponent(sel.dataset.tool)}`, { rule: sel.value }); toast("Rule saved");
  });
  view.querySelectorAll("[data-savedepts]").forEach((b) => b.onclick = async () => {
    const id = b.dataset.savedepts;
    const depts = [...view.querySelectorAll(`[data-dept="${id}"]:checked`)].map((x) => x.value);
    await put(`/api/connections/${id}`, { departments: depts }); toast("Departments saved"); appsPage();
  });
  view.querySelectorAll("[data-refresh]").forEach((b) => b.onclick = async () => {
    const r = await post(`/api/connections/${b.dataset.refresh}/refresh`); await appsPage(); toast((r.ok ? "✅ " : "❌ ") + r.message);
  });
  view.querySelectorAll("[data-toggle]").forEach((b) => b.onclick = async () => {
    await put(`/api/connections/${b.dataset.toggle}`, { enabled: b.dataset.on !== "1" }); appsPage();
  });
  view.querySelectorAll("[data-remove]").forEach((b) => b.onclick = async () => {
    if (!confirm("Remove this app connection? Agents will lose access to its tools.")) return;
    await api(`/api/connections/${b.dataset.remove}`, { method: "DELETE" }); appsPage();
  });
}


async function clientsPage() {
  await refreshBanner();
  await loadClients();
  view.innerHTML = `<h2>Clients</h2>
  <div class="panel" style="margin-bottom:16px"><h3>Add a client</h3>
    <form id="addClient" class="grid" style="grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:8px">
      <input name="name" required placeholder="Client name, e.g. ACME Ltd">
      <input name="country" placeholder="Country, e.g. UK">
      <input name="industry" placeholder="Industry, e.g. e-commerce">
      <input name="services" placeholder="Services, e.g. bookkeeping, VAT, payroll">
      <button class="btn primary">Add client</button>
    </form></div>
  ${CLIENTS.length ? `<div class="cards">${CLIENTS.map((c) => `<a class="card" href="#/client/${c.id}" style="color:inherit">
      <div class="name">🏷️ <span>${esc(c.name)}</span></div>
      <div class="meta"><span>${esc([c.country, c.industry].filter(Boolean).join(" · ") || "No details yet")}</span></div>
      <div class="cur muted">${c.tasks} tasks · ${c.files} files${c.services ? " · " + esc(c.services) : ""}</div></a>`).join("")}</div>`
    : `<p class="muted">No clients yet. Add one, then upload their bank statements and documents on their page.</p>`}`;
  $("#addClient").onsubmit = async (e) => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.target));
    const c = await post("/api/clients", f);
    toast("Client added"); location.hash = `#/client/${c.id}`;
  };
}

async function clientPage(id) {
  await refreshBanner();
  if (!AGENTS.length) AGENTS = await api("/api/agents");
  const c = await api(`/api/clients/${id}`);
  const finance = AGENTS.filter((a) => /Accounting|Tax|Advisory/.test(a.department));
  view.innerHTML = `<p><a href="#/clients">← Clients</a></p>
  <h2>🏷️ ${esc(c.name)}</h2>
  <div class="grid two">
    <div class="grid" style="align-content:start">
      <div class="panel"><h3>📎 Files (${c.files.length})</h3>
        <p class="muted">Upload bank statements (PDF, CSV or Excel export), invoices, receipts, payroll reports, last year's accounts…</p>
        <div class="row"><input type="file" id="clientFiles" multiple><button class="btn primary" id="upClient">Upload</button></div>
        <div style="margin-top:10px">${fileList(c.files, true)}</div></div>
      <div class="panel"><h3>Give work for this client</h3>
        <form id="clientTask">
          <label class="block">Who <select name="agent_id">${AGENTS.map((a) => `<option value="${a.id}" ${a.id === 52 ? "selected" : ""}>${esc(personName(a.id))} · ${esc(a.title)}</option>`).join("")}</select></label>
          <div class="row" style="margin-bottom:8px">${[
            ["Categorise bank statement", 52, "Read the bank statement file(s) for this client. Categorise every transaction into a sensible chart of accounts for the client's country and industry. Write the categorised transactions to an Excel file (Date, Description, Amount, Category, VAT/GST note, Confidence). Then use table_totals to get exact totals by category and add a Summary sheet. List anything unclear for review."],
            ["Monthly P&L", 50, "Using this client's files (bank statements and any categorised transactions), prepare a monthly Profit & Loss in Excel with Excel formulas for totals, plus a short commentary in Word on the key movements. Flag assumptions."],
            ["Cash flow forecast", 69, "Using this client's files, build a 13-week cash flow forecast in Excel (opening balance, receipts, payments, closing balance with formulas) and a one-page Word summary of risks."],
            ["VAT / sales tax workings", 63, "Using this client's files, prepare the indirect tax (VAT/GST/sales tax) workings for the period in Excel, with output tax, input tax and the net amount, and a list of items needing a valid invoice or review."],
          ].map(([l, ag, ins]) => `<button type="button" class="btn small" data-preset="${ag}" data-ins="${esc(ins)}" data-title="${esc(l)}">${l}</button>`).join("")}</div>
          <input name="title" required placeholder="Title" style="width:100%;margin-bottom:8px">
          <textarea name="instructions" rows="5" required placeholder="What should they produce?"></textarea>
          <div class="row end" style="margin-top:8px"><button class="btn primary">Assign</button></div>
        </form></div>
      <div class="panel"><h3>Tasks (${c.tasks.length})</h3>${taskTable(c.tasks)}</div>
    </div>
    <div class="panel" style="align-content:start">
      <h3>Client details</h3>
      <form id="editClient">
        ${["name", "country", "industry", "services"].map((k) => `<label class="block">${k[0].toUpperCase() + k.slice(1)}<input name="${k}" value="${esc(c[k] || "")}" style="width:100%"></label>`).join("")}
        <label class="block">Notes (agents read these: year end, software used, contacts, special rules…)<textarea name="notes" rows="6">${esc(c.notes || "")}</textarea></label>
        <div class="row end"><button class="btn primary">Save</button></div>
      </form>
    </div>
  </div>`;
  $("#upClient").onclick = async () => {
    try { const n = (await uploadFiles($("#clientFiles").files, { client_id: c.id })).length; toast(`${n} file(s) uploaded`); clientPage(id); }
    catch (err) { toast(err.message); }
  };
  view.querySelectorAll("[data-delfile]").forEach((b) => b.onclick = async () => {
    if (!confirm("Delete this file permanently?")) return;
    await api(`/api/files/${b.dataset.delfile}`, { method: "DELETE" }); clientPage(id);
  });
  view.querySelectorAll("[data-preset]").forEach((b) => b.onclick = () => {
    const f = $("#clientTask"); f.agent_id.value = b.dataset.preset; f.title.value = `${b.dataset.title}: ${c.name}`; f.instructions.value = b.dataset.ins;
  });
  $("#clientTask").onsubmit = async (e) => {
    e.preventDefault();
    const f = e.target;
    const t = await post("/api/tasks", { agent_id: +f.agent_id.value, title: f.title.value, instructions: f.instructions.value, client_id: c.id });
    toast(`Task #${t.id} assigned`); location.hash = `#/task/${t.id}`;
  };
  $("#editClient").onsubmit = async (e) => {
    e.preventDefault();
    await api(`/api/clients/${c.id}`, { method: "PUT", body: JSON.stringify(Object.fromEntries(new FormData(e.target))) });
    toast("Saved"); clientPage(id);
  };
}


async function toolsPage() {
  await refreshBanner();
  const [svcs, md] = await Promise.all([api("/api/services"), api("/api/media")]);
  const ok = (b, yes, no) => b ? `✅ ${yes}` : `⚠️ ${no}`;
  view.innerHTML = `<h2>Free tools</h2>
  <div class="panel" style="margin-bottom:16px"><h3>🎬 On this PC (video, voice, captions, scanned documents)</h3>
    <ul class="tight">
      <li>${ok(md.ffmpeg, "FFmpeg: video making & editing (marketing, sales, executives)", "FFmpeg not found")}</li>
      <li>${ok(md.voice, md.kokoro ? "Kokoro voices: natural US and UK voiceovers" : "Piper voice: free English voiceovers (Kokoro not installed yet)", "Voice not installed")}</li>
      <li>${ok(md.captions, "Captions: speech-to-text via your free Groq key", "Captions need a Groq key (Models page)")}</li>
      <li>${ok(md.tesseract, "Tesseract: reads scanned PDFs and receipt photos (finance teams)", "Tesseract not installed yet")}</li>
    </ul></div>
  <p class="muted">Free online services your agents can use. Sign up (free), paste the key, click Save. It tests itself. Keys stay on this PC and only the last 4 characters are shown.</p>
  <div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(360px,1fr))">
  ${svcs.map((s) => `<div class="panel">
    <div class="row" style="justify-content:space-between"><h3>${esc(s.name)}</h3>${s.ready ? '<span class="pill"><span class="dot s-done"></span>ready</span>' : '<span class="pill"><span class="dot"></span>not set up</span>'}</div>
    <p>${esc(s.about)}</p>
    <p class="muted">Free: ${esc(s.free)} · <a href="${s.key_url}" target="_blank" rel="noopener">Sign up / get key →</a></p>
    <p class="muted">Used by: ${s.departments.length >= 11 ? "all departments" : esc(s.departments.join(", "))}</p>
    ${s.id === "jina" || s.needs.includes("key") ? `<input data-keep type="password" autocomplete="off" id="k-${s.id}" placeholder="${s.key_hint ? "saved " + s.key_hint + " (paste to replace)" : (s.needs.includes("key") ? "API key" : "optional free key")}" style="width:100%;margin-bottom:6px">` : ""}
    ${s.needs.includes("account") ? `<input data-keep id="a-${s.id}" placeholder="Cloudflare Account ID (dashboard right sidebar)" value="${esc(s.account)}" style="width:100%;margin-bottom:6px">` : ""}
    ${s.needs.includes("contact") ? `<input data-keep id="c-${s.id}" placeholder="Contact email the SEC asks for (sent only to sec.gov)" value="${esc(s.contact)}" style="width:100%;margin-bottom:6px">` : ""}
    <div class="row end"><button class="btn small" data-svtest="${s.id}">Test</button><button class="btn small primary" data-svsave="${s.id}">Save</button></div>
    <p id="r-${s.id}" class="muted"></p>
  </div>`).join("")}</div>`;
  view.querySelectorAll("[data-svsave]").forEach((b) => b.onclick = async () => {
    const id = b.dataset.svsave, body = {};
    const k = $(`#k-${id}`), a = $(`#a-${id}`), c = $(`#c-${id}`);
    if (k && k.value.trim()) body.key = k.value.trim();
    if (a) body.account = a.value.trim();
    if (c) body.contact = c.value.trim();
    $(`#r-${id}`).textContent = "Saving and testing…";
    try { const r = await api(`/api/services/${id}`, { method: "PUT", body: JSON.stringify(body) }); await toolsPage(); $(`#r-${id}`).textContent = (r.ok ? "✅ " : "❌ ") + r.message; }
    catch (e) { $(`#r-${id}`).textContent = "❌ " + e.message; }
  });
  view.querySelectorAll("[data-svtest]").forEach((b) => b.onclick = async () => {
    const id = b.dataset.svtest; $(`#r-${id}`).textContent = "Testing…";
    const r = await post(`/api/services/${id}/test`); $(`#r-${id}`).textContent = (r.ok ? "✅ " : "❌ ") + r.message;
  });
}

async function settingsPage() {
  await refreshBanner();
  const s = await api("/api/settings");
  view.innerHTML = `<h2>Settings</h2>
  <div class="panel" style="max-width:640px">
    <div class="kv" style="margin-bottom:16px">
      <div>AI providers</div><div>${s.api_configured ? "✅ Ready" : "❌ No key saved yet"} · <a href="#/models">Manage keys &amp; models →</a></div>
      <div>Balanced tiers</div><div>Executives ${s.models.opus} · Managers & specialists ${s.models.sonnet} · Junior roles ${s.models.haiku}</div>
    </div>
    <form id="sf">
      <label class="block"><input type="checkbox" name="autopilot" ${s.autopilot ? "checked" : ""}> Autopilot: agents run their recurring duties (weekly plans, briefings, reviews)</label>
      <div class="block" style="margin-left:24px">
        <label class="block"><input type="checkbox" name="daily_work" ${s.daily_work ? "checked" : ""}> <b>Every agent starts a daily work session</b> at
          <input type="time" name="daily_start" value="${esc(s.daily_start)}" style="width:110px"></label>
        <label class="block">Then again every <select name="session_hours">${[24, 12, 8, 6, 4, 3, 2].map((h) => `<option value="${h}" ${s.session_hours === h ? "selected" : ""}>${h === 24 ? "24 hours (once a day)" : h + " hours (" + 24 / h + " times a day)"}</option>`).join("")}</select></label>
        <label class="block">Time zone <input name="timezone" placeholder="blank = this computer's clock" value="${esc(s.timezone)}" style="width:220px"> <span class="muted">e.g. Asia/Kolkata</span></label>
        <label class="block">Company goal (every agent works toward it each day)<br>
          <textarea name="company_goal" rows="2" style="width:100%">${esc(s.company_goal)}</textarea></label>
        <label class="block"><input type="checkbox" name="youtube_daily" ${s.youtube_daily ? "checked" : ""}> <b>Daily YouTube video:</b> the Video Producer makes an AI animated video and uploads it at
          <input type="time" name="youtube_time" value="${esc(s.youtube_time)}" style="width:110px"> <span class="muted">(needs YouTube signed in on the <a href="#/apps">Apps</a> page)</span></label>
        <div class="block" style="margin-left:24px">
          <label>Type <select name="youtube_format"><option value="vertical" ${s.youtube_format === "vertical" ? "selected" : ""}>Shorts (vertical, under 1 min)</option><option value="landscape" ${s.youtube_format === "landscape" ? "selected" : ""}>Normal video (landscape, 1-2 min)</option></select></label>
          <label>Post as <select name="youtube_privacy">${["private", "unlisted", "public"].map((p) => `<option value="${p}" ${s.youtube_privacy === p ? "selected" : ""}>${p}</option>`).join("")}</select></label>
          <label class="block">Channel topic <input name="youtube_topic" maxlength="500" placeholder="blank = the company goal" value="${esc(s.youtube_topic)}" style="width:100%"></label>
          <p class="muted">Each upload waits for approval (the CEO's, or yours) unless you set YouTube UPLOAD_VIDEO to "Allowed" on the Apps page.</p>
        </div>
      </div>
      <label class="block"><input type="checkbox" name="leaders_free" ${s.leaders_free ? "checked" : ""}> <b>$0 mode:</b> in Mix mode the CEO and your assistant also use the free team model (weaker decisions, no Claude cost). Client work still uses Claude.</label>
      <label class="block"><input type="checkbox" name="ceo_handles" ${s.ceo_handles ? "checked" : ""}> <b>The CEO handles reviews, questions and app approvals.</b> You only get what the CEO can't decide. Payments and deletions always come to you.</label>
      <label class="block"><input type="checkbox" name="paused" ${s.paused ? "checked" : ""}> Pause all agents</label>
      <p class="muted">Model choice (Claude Economy / Balanced / any provider) is on the <a href="#/models">Models</a> page.</p>
      <label class="block"><input type="checkbox" name="web_search" ${s.web_search ? "checked" : ""}> Let agents search the web to check current laws, rates and deadlines (about $0.01 per search)</label>
      <label class="block">Agents working at the same time <input type="number" name="concurrency" min="1" max="20" value="${s.concurrency}"></label>
      <label class="block">Daily spending cap (USD) <input type="number" name="daily_budget" min="0" step="0.5" value="${s.daily_budget}"></label>
      <label class="block">Max model turns per task <input type="number" name="max_turns_per_task" min="5" max="200" value="${s.max_turns_per_task}"></label>
      <div class="row end"><button class="btn primary">Save</button></div>
    </form>
  </div>`;
  $("#sf").onsubmit = async (e) => {
    e.preventDefault();
    const f = e.target;
    await api("/api/settings", { method: "PUT", body: JSON.stringify({
      autopilot: f.autopilot.checked, paused: f.paused.checked, concurrency: +f.concurrency.value,
      daily_budget: +f.daily_budget.value, max_turns_per_task: +f.max_turns_per_task.value,
      web_search: f.web_search.checked, ceo_handles: f.ceo_handles.checked,
      daily_work: f.daily_work.checked, daily_start: f.daily_start.value, timezone: f.timezone.value,
      company_goal: f.company_goal.value, leaders_free: f.leaders_free.checked,
      session_hours: +f.session_hours.value, youtube_daily: f.youtube_daily.checked, youtube_time: f.youtube_time.value,
      youtube_format: f.youtube_format.value, youtube_privacy: f.youtube_privacy.value, youtube_topic: f.youtube_topic.value }) });
    toast("Settings saved"); render();
api("/api/me").then((m) => { if (m.login_enabled) $("#logout").classList.remove("hidden"); }).catch(() => {});
  };
}

// ------------------------------------------------------------------ router
async function render() {
  const [, page, id] = location.hash.split("?")[0].split("/");
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active",
    a.dataset.nav === ({ "": "office", office: "office", overview: "overview", clients: "clients", client: "clients", team: "team", agent: "team", tasks: "tasks", task: "tasks", settings: "settings", models: "models", apps: "apps", tools: "tools" }[page || ""])));
  try {
    if (page === "team") await team();
    else if (page === "agent") await agentPage(id);
    else if (page === "tasks") await tasksPage();
    else if (page === "task") await taskPage(id);
    else if (page === "settings") await settingsPage();
    else if (page === "models") await modelsPage();
    else if (page === "apps") await appsPage();
    else if (page === "tools") await toolsPage();
    else if (page === "overview") await overview();
    else if (page === "clients") await clientsPage();
    else if (page === "client") await clientPage(id);
    else await officePage();
  } catch (e) { view.innerHTML = `<div class="panel">Could not load: ${esc(e.message)}</div>`; }
}
function userIsTyping() {
  const el = document.activeElement;
  if (el && ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName)) return true;
  return [...document.querySelectorAll("main textarea, main input[type=text]:not([data-keep]), main input:not([type]):not([data-keep])")].some((x) => x.value)
    || [...document.querySelectorAll("main input[type=file]")].some((x) => x.files && x.files.length);
}
view.addEventListener("click", (e) => {
  const a = e.target.closest("[data-agent]"); if (a) location.hash = `#/agent/${a.dataset.agent}`;
  const t = e.target.closest("[data-task]"); if (t && !e.target.closest("a")) location.hash = `#/task/${t.dataset.task}`;
});
window.addEventListener("hashchange", render);
setInterval(() => { if (!userIsTyping() && !$("#taskDialog").open && !location.hash.startsWith("#/settings") && !location.hash.startsWith("#/models") && !location.hash.startsWith("#/apps") && !location.hash.startsWith("#/tools") && !location.hash.startsWith("#/client") && !$("#approveAction")) render(); }, 3000);

// New-task dialog
$("#newTaskBtn").onclick = async () => {
  if (!AGENTS.length) AGENTS = await api("/api/agents");
  const preset = location.hash.startsWith("#/agent/") ? +location.hash.split("/")[2] : ASSISTANT_ID;
  $("#agentSelect").innerHTML = AGENTS.map((a) => `<option value="${a.id}" ${a.id === preset ? "selected" : ""}>#${a.id} ${esc(a.title)} — ${esc(a.department)}</option>`).join("");
  await loadClients();
  $("#clientSelect").innerHTML = clientOptions(location.hash.startsWith("#/client/") ? location.hash.split("/")[2] : "");
  $("#taskDialog").showModal();
};
$("#cancelTask").onclick = () => $("#taskDialog").close();
$("#taskForm").onsubmit = async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    const client_id = +f.get("client_id") || null;
    const file_ids = await uploadFiles(e.target.files.files, { client_id });
    const t = await post("/api/tasks", { agent_id: +f.get("agent_id"), title: f.get("title"), instructions: f.get("instructions"), client_id, file_ids });
    $("#taskDialog").close(); e.target.reset(); toast(`Task #${t.id} assigned`); location.hash = `#/task/${t.id}`;
  } catch (err) { toast(err.message); }
};
render();
api("/api/me").then((m) => { if (m.login_enabled) $("#logout").classList.remove("hidden"); }).catch(() => {});
