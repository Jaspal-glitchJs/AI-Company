// The Office: a live floor plan where every AI employee sits at a desk in their department's room.
// Loaded after app.js; uses its helpers ($, api, esc, view, refreshBanner, STATUS_LABEL, ago).

const FIRST = ["Sarah", "James", "Priya", "Michael", "Aisha", "Daniel", "Mei", "Carlos", "Olivia", "Arjun", "Emma",
  "Liam", "Fatima", "Noah", "Sofia", "Ethan", "Zara", "Lucas", "Hannah", "Omar", "Chloe", "Ravi", "Grace", "Mateo",
  "Amelia", "Yusuf", "Isla", "Kenji", "Ava", "Diego", "Nadia", "Samuel", "Leah", "Hiro", "Maya", "Ibrahim", "Ella",
  "Vikram", "Ruby", "Andre", "Layla", "Thomas", "Anika", "Felix", "Jasmine", "Marcus", "Aaliyah", "Oscar", "Ines",
  "Kwame", "Freya", "Rohan", "Lucy", "Tariq", "Mia", "Benjamin", "Sana", "Adrian", "Clara", "Dev", "Nora", "Elijah",
  "Amara", "Leo", "Kavya", "Gabriel", "Sophie", "Hassan", "Iris", "Julian", "Meera", "Theo", "Yasmin", "Isaac",
  "Tara", "Samir", "Alice", "Kofi", "Eva", "Arash", "Lina", "Patrick", "Riya", "Nathan", "Elena", "Bilal", "Zoe",
  "Raj", "Charlotte", "Malik", "Ingrid", "Ananya", "Henry", "Selin", "Victor", "Divya", "Owen", "Farah", "Rafael",
  "Naomi", "Aditya"];
const LAST = "ABCDEFGHJKLMNPRSTVWY";
const personName = (id) => `${FIRST[(id * 37) % FIRST.length]} ${LAST[(id * 11) % LAST.length]}.`;

function shortTitle(t) {
  const paren = t.match(/\(([^)]{2,14})\)/);
  if (paren && /^[A-Z&/ ]+$/.test(paren[1])) return paren[1].split("/")[0].trim();
  return t.split(" / ")[0].replace(/\(.*?\)/g, "").trim();
}

function faceUrl(id) {
  return `https://api.dicebear.com/9.x/notionists/svg?seed=${encodeURIComponent(personName(id) + id)}&backgroundColor=transparent`;
}
// Offline fallback: a simple drawn person in a colour picked from the id.
function fallbackFace(img) {
  const id = +img.dataset.id || 1;
  const skins = ["#f1c27d", "#e0ac69", "#c68642", "#8d5524", "#ffdbac", "#a1665e"];
  const hairs = ["#2c1b0e", "#5a3825", "#b55239", "#e8c07d", "#111", "#7b4b2a"];
  const s = skins[id % skins.length], h = hairs[(id * 7) % hairs.length];
  img.onerror = null;
  img.src = "data:image/svg+xml," + encodeURIComponent(`<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>
    <circle cx='32' cy='26' r='14' fill='${s}'/><path d='M18 24c0-10 6-15 14-15s14 5 14 15c-4-6-9-7-14-7s-10 1-14 7z' fill='${h}'/>
    <circle cx='27' cy='27' r='1.6' fill='#222'/><circle cx='37' cy='27' r='1.6' fill='#222'/>
    <path d='M27 33q5 4 10 0' stroke='#222' stroke-width='1.5' fill='none'/></svg>`);
}

const ROOM_META = {
  "Owner's Office": { icon: "🏠", color: "#14b8a6", label: "Your office" },
  "Executive Leadership": { icon: "🏛️", color: "#6366f1", label: "Executive suite" },
  "Marketing": { icon: "📣", color: "#ec4899", label: "Marketing studio" },
  "Sales & Business Development": { icon: "🤝", color: "#f59e0b", label: "Sales floor" },
  "Revenue Operations & Client Success": { icon: "💬", color: "#10b981", label: "Client success" },
  "Accounting & Bookkeeping Services": { icon: "📒", color: "#3b82f6", label: "Accounting" },
  "Tax Services": { icon: "🧾", color: "#ef4444", label: "Tax room" },
  "Financial Services & Advisory": { icon: "📈", color: "#8b5cf6", label: "Advisory & CFO" },
  "Quality, Risk, Compliance & Legal": { icon: "⚖️", color: "#64748b", label: "Compliance & legal" },
  "Technology, Data, AI & Cybersecurity": { icon: "🖥️", color: "#06b6d4", label: "Tech & AI lab" },
  "People, Talent & Learning": { icon: "🌱", color: "#22c55e", label: "People & HR" },
  "Corporate Operations & Internal Finance": { icon: "🏢", color: "#a16207", label: "Operations" },
};
const ROOM_ORDER = Object.keys(ROOM_META);

const STATE = {
  working: { prop: "⌨️", text: "Working on" },
  waiting: { prop: "👥", text: "In a meeting with the team about" },
  with_ceo: { prop: "👔", text: "Waiting for the CEO's decision on" },
  queued: { prop: "⏳", text: "Up next" },
  needs_you: { prop: "✋", text: "Needs you" },
  review: { prop: "📄", text: "Sent you for review" },
  idle: { prop: "☕", text: "On a coffee break" },
  disabled: { prop: "🚪", text: "Away (disabled)" },
};

function deskHtml(a) {
  const st = STATE[a.status] || STATE.idle;
  const tip = a.task_title ? `${st.text}: ${a.task_title}` : st.text;
  return `<div class="desk st-${a.status}" data-agent="${a.id}" title="${esc(personName(a.id))}, ${esc(a.title)}\n${esc(tip)}">
    ${a.task_title && a.status !== "idle" ? `<div class="bubble">${esc(a.task_title.slice(0, 60))}</div>` : ""}
    <div class="prop">${st.prop}</div>
    <img class="face" data-id="${a.id}" src="${faceUrl(a.id)}" alt="" loading="lazy" onerror="fallbackFace(this)">
    <div class="table"><div class="monitor"><div class="screen"><i></i><i></i><i></i></div></div></div>
    <div class="nameplate"><b>${esc(personName(a.id))}</b><span>${esc(shortTitle(a.title))}</span></div>
  </div>`;
}

let officeTicker = [];
function officeView() { try { return localStorage.getItem("office_view") || "3d"; } catch { return "3d"; } }
function setOfficeView(v) { try { localStorage.setItem("office_view", v); } catch {} if (v === "3d") window.O3_FAILED = false; render(); }
async function officePage() {
  if (officeView() === "3d" && window.THREE && !window.O3_FAILED && typeof office3dPage === "function") return office3dPage();
  const [s, agents, events] = await Promise.all([refreshBanner(), api("/api/agents"), api("/api/events?limit=25")]);
  AGENTS = agents;
  const byDept = {};
  agents.forEach((a) => (byDept[a.department] ||= []).push(a));
  const count = (st) => agents.filter((a) => a.status === st).length;
  const now = new Date();
  const hours = now.getHours();
  const greeting = hours < 12 ? "Good morning" : hours < 18 ? "Good afternoon" : "Good evening";
  officeTicker = events.filter((e) => e.agent_id).slice(0, 12);
  const dept = (d) => {
    const people = byDept[d] || [];
    if (!people.length) return "";
    const m = ROOM_META[d] || { icon: "🏢", color: "#888", label: d };
    const busy = people.filter((a) => ["working", "waiting", "queued"].includes(a.status)).length;
    const alert = people.filter((a) => ["needs_you", "review"].includes(a.status)).length;
    return `<section class="room ${d === "Owner's Office" ? "room-owner" : ""}" style="--room:${m.color}">
      <header><span class="room-icon">${m.icon}</span><div><b>${esc(m.label)}</b><small>${esc(d)}</small></div>
        <span class="room-stats">${busy ? `<em class="busy">${busy} busy</em>` : ""}${alert ? `<em class="alert">${alert} need you</em>` : ""}<em>${people.length}</em></span></header>
      <div class="desks">${d === "Owner's Office" ? ownerDesk() : ""}${people.map(deskHtml).join("")}</div>
      <div class="plant"></div>
    </section>`;
  };
  view.innerHTML = `
  <div class="office-top">
    <div><h2>${greeting} 👋</h2><p class="muted">${now.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })} · ${agents.length} people in the office · ${window.THREE ? `<a href="#" onclick="setOfficeView('3d');return false">🧊 3D office</a>` : ""}</p></div>
    <div class="office-kpis">
      <div><b>${count("working")}</b><span>⌨️ working</span></div>
      <div><b>${count("waiting") + count("queued")}</b><span>👥 in meetings / queued</span></div>
      <div class="${count("needs_you") + count("review") ? "hot" : ""}"><b>${count("needs_you") + count("review")}</b><span>✋ waiting for you</span></div>
      <div><b>${count("idle")}</b><span>☕ free</span></div>
      <div><b>$${(s.spent_today || 0).toFixed(2)}</b><span>spent today</span></div>
    </div>
  </div>
  <div class="legend">${Object.entries(STATE).map(([k, v]) => `<span>${v.prop} ${k === "waiting" ? "Meeting / waiting on team" : k === "needs_you" ? "Needs you" : k === "review" ? "Review" : k[0].toUpperCase() + k.slice(1)}</span>`).join("")}</div>
  <div class="floor">${ROOM_ORDER.map(dept).join("")}${Object.keys(byDept).filter((d) => !ROOM_META[d]).map(dept).join("")}</div>
  <div class="ticker"><span class="live">● LIVE</span><div class="ticker-track">${officeTicker.length ? officeTicker.map((e) =>
    `<span><b>${esc(e.agent_id ? personName(e.agent_id) : "Office")}</b> (${esc(shortTitle(e.agent_title || ""))}) ${esc(tickerVerb(e.kind))} ${esc(e.message.slice(0, 90))}</span>`).join("") : "<span>The office is quiet. Give your assistant a task to get everyone moving.</span>"}</div></div>`;
}
function ownerDesk() {
  return `<a class="desk owner-desk" href="#/overview" title="Your inbox: approvals, reviews and questions">
    <div class="prop">👑</div><div class="face owner-face">You</div>
    <div class="table"><div class="monitor"><div class="screen"><i></i><i></i><i></i></div></div></div>
    <div class="nameplate"><b>You</b><span>Owner · inbox</span></div></a>`;
}
function tickerVerb(kind) {
  return { started: "started:", done: "finished:", delegated: "delegated:", review: "→ review:", approval: "→ approval:",
    question: "asks:", failed: "hit a problem:", app: "used", search: "researched:", approved: "→", rejected: "→",
    created: "got a new task:", resumed: "resumed:", waiting: "", thought: "is thinking:",
    with_ceo: "→ CEO:", escalated: "→ you:", answered: "got an answer:", declined: "→" }[kind] || kind + ":";
}
