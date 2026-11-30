// 3D office: every AI employee is a little person who walks between their desk, the meeting rooms, the game
// lounge, the library and the café, driven by live status from the API.
//   working            -> at their desk, typing (screen glows blue)
//   talking together   -> everyone in the conversation walks into a meeting room (2 people or 20)
//   needs you          -> stands by the desk waving
//   free               -> plays games, reads in the library, has coffee, or learns at the desk
// Uses three.js (global THREE, loaded from cdnjs) and helpers from office.js/app.js.

const O3_SKINS = [0xf1c27d, 0xe0ac69, 0xc68642, 0x8d5524, 0xffdbac, 0xa1665e];
const O3_HAIR = [0x2c1b0e, 0x5a3825, 0xb55239, 0xe8c07d, 0x111111, 0x7b4b2a, 0x9ca3af];
const O3_PANTS = [0x1f2937, 0x334155, 0x3f3f46, 0x1e3a5f, 0x6b5b45, 0x111827];
const O3_SPECIAL = {
  "@boardroom": { label: "Boardroom", icon: "🗣️", color: "#6366f1", w: 17, kind: "meeting" },
  "@huddleA": { label: "Huddle room A", icon: "💬", color: "#8b5cf6", w: 11, kind: "huddle" },
  "@huddleB": { label: "Huddle room B", icon: "💬", color: "#a855f7", w: 11, kind: "huddle" },
  "@lounge": { label: "Game lounge", icon: "🎮", color: "#f43f5e", w: 19, kind: "lounge" },
  "@library": { label: "Library & learning", icon: "📚", color: "#0ea5e9", w: 15, kind: "library" },
  "@cafe": { label: "Café", icon: "☕", color: "#b45309", w: 13, kind: "cafe" },
};
const O3_TOP = ["Owner's Office", "Executive Leadership", "@boardroom", "Marketing", "Sales & Business Development",
  "Revenue Operations & Client Success", "@cafe", "@huddleB"];
const O3_BOTTOM = ["Accounting & Bookkeeping Services", "Tax Services", "Financial Services & Advisory", "@huddleA",
  "Quality, Risk, Compliance & Legal", "Technology, Data, AI & Cybersecurity", "People, Talent & Learning",
  "Corporate Operations & Internal Finance", "@lounge", "@library"];
const O3_DEPTH = 12, O3_CORR = 3, O3_DX = 2.7, O3_DZ = 3.2;
const O3_ACT = {
  type: "⌨️ Working on", sit: "⏳ Up next", learn: "📖 Learning at the desk", meet: "💬 In a meeting",
  talk: "💬 In a meeting", read: "📚 Reading in the library", relax: "🛋️ Relaxing in the lounge",
  beanbag: "😌 Chilling on a bean bag", pingpong: "🏓 Playing ping-pong", arcade: "🕹️ Playing arcade games",
  foos: "⚽ Playing table football", coffee: "☕ Coffee break in the café", wave: "✋ Waiting for you", walk: "🚶 Walking",
};
const O3_ICON = { pingpong: "🏓", arcade: "🕹️", foos: "⚽", read: "📚", learn: "📖", coffee: "☕", relax: "😌", beanbag: "😌" };
const O3_PLAY = ["pingpong", "arcade", "foos", "relax", "beanbag"];

function o3hash(a, b = 0) {
  let h = Math.imul(a ^ 0x9e3779b9, 0x85ebca6b) ^ Math.imul(b + 0x632be5ab, 0xc2b2ae35);
  h = Math.imul(h ^ (h >>> 13), 0x27d4eb2f);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}
function o3TextSprite(text, { size = 44, color = "#111827", bg = "rgba(255,255,255,0.92)", scale = 0.01, depthTest = false } = {}) {
  const c = document.createElement("canvas"), g = c.getContext("2d");
  const font = `600 ${size}px "Segoe UI", system-ui, "Segoe UI Emoji", "Apple Color Emoji", sans-serif`;
  g.font = font;
  const w = Math.ceil(g.measureText(text).width + size * 0.9), h = Math.ceil(size * 1.55);
  c.width = w; c.height = h;
  g.font = font;
  if (bg) {
    const r = h / 2; g.fillStyle = bg; g.beginPath();
    g.moveTo(r, 0); g.lineTo(w - r, 0); g.arc(w - r, r, r, -Math.PI / 2, Math.PI / 2); g.lineTo(r, h); g.arc(r, r, r, Math.PI / 2, Math.PI * 1.5);
    g.fill();
  }
  g.fillStyle = color; g.textBaseline = "middle"; g.fillText(text, size * 0.45, h / 2 + 1);
  const tex = new THREE.CanvasTexture(c); tex.minFilter = THREE.LinearFilter;
  const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthTest, depthWrite: false }));
  sp.scale.set(w * scale, h * scale, 1); sp.renderOrder = 10;
  return sp;
}

class Office3D {
  constructor(stage, agents, office, hooks = {}) {
    this.stage = stage; this.hooks = hooks; this.alive = true;
    this.dark = window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches;
    const r = this.renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
    r.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.75));
    r.shadowMap.enabled = true; r.shadowMap.type = THREE.PCFSoftShadowMap;
    this.canvas = r.domElement; stage.prepend(this.canvas);
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(this.dark ? 0x0d1218 : 0xe6ecf2);
    this.camera = new THREE.PerspectiveCamera(42, 1, 0.5, 900);
    this.theta = -0.12; this.phi = 0.92; this.radius = 100; this.target = new THREE.Vector3();
    this.box = new THREE.BoxGeometry(1, 1, 1);
    this.cyl = new THREE.CylinderGeometry(0.5, 0.5, 1, 18);
    this.sph = new THREE.SphereGeometry(0.5, 16, 12);
    this.headGeo = new THREE.SphereGeometry(0.18, 16, 12);
    this.hairGeo = new THREE.SphereGeometry(0.19, 16, 10, 0, Math.PI * 2, 0, Math.PI * 0.52);
    this.hitMat = new THREE.MeshBasicMaterial({ visible: false });
    this.mats = {}; this.inst = {}; this.zones = {}; this.people = new Map(); this.desk = {}; this.hits = [];
    this.emojiMats = {}; this.extras = { arcade: [], pingpong: [], meetSprites: {} }; this.slotOwner = new Map();
    this.labelTimer = 0; this.frames = 0; this.ftime = 0;
    this.lights();
    this.layout(agents);
    this.buildWorld();
    this.flush();
    agents.forEach((a) => this.addPerson(a));
    this.addOwner();
    this.resize();
    this.homeView();
    this.radius = this.fly.radius; this.target.copy(this.fly.target); this.fly = null;
    this.update(agents, office, true);
    this.bind();
    this.ready = true;
    this.clock = new THREE.Clock();
    this.loop = this.loop.bind(this);
    requestAnimationFrame(this.loop);
  }

  // ------------------------------------------------------------------ helpers
  mat(hex, extra = {}) {
    const k = hex + JSON.stringify(extra);
    return this.mats[k] || (this.mats[k] = new THREE.MeshLambertMaterial({ color: hex, ...extra }));
  }
  add(key, mat, x, y, z, sx, sy, sz, ry = 0, color = null, geo = this.box, cast = true, recv = true) {
    const it = this.inst[key] || (this.inst[key] = { geo, mat, m: [], c: [], cast, recv });
    const q = new THREE.Quaternion().setFromEuler(new THREE.Euler(0, ry, 0));
    it.m.push(new THREE.Matrix4().compose(new THREE.Vector3(x, y, z), q, new THREE.Vector3(sx, sy, sz)));
    if (color != null) it.c.push(new THREE.Color(color));
    return it.m.length - 1;
  }
  flush() {
    for (const it of Object.values(this.inst)) {
      const im = new THREE.InstancedMesh(it.geo, it.mat, it.m.length);
      it.m.forEach((m, i) => im.setMatrixAt(i, m));
      if (it.c.length) it.c.forEach((c, i) => im.setColorAt(i, c));
      im.castShadow = it.cast; im.receiveShadow = it.recv;
      this.scene.add(im); it.mesh = im;
    }
  }
  mesh(geo, mat, x, y, z, sx = 1, sy = 1, sz = 1, parent = this.scene) {
    const m = new THREE.Mesh(geo, mat); m.position.set(x, y, z); m.scale.set(sx, sy, sz); parent.add(m); return m;
  }
  // Room-local coordinates: u along x from the room's left wall, v from the back wall towards the corridor.
  local(z, u, v) { return { x: z.x0 + u, z: z.top ? z.z0 + v : z.z1 - v }; }
  rot(z, rl) { return z.top ? rl : Math.PI - rl; }      // rl = 0 faces the corridor
  zoneAt(x, zz) {
    for (const z of Object.values(this.zones)) if (x >= z.x0 && x <= z.x1 && zz >= z.z0 && zz <= z.z1) return z;
    return null;
  }

  lights() {
    const hemi = new THREE.HemisphereLight(0xffffff, this.dark ? 0x3b342c : 0xbcb2a2, this.dark ? 0.8 : 0.9);
    this.scene.add(hemi);
    const sun = this.sun = new THREE.DirectionalLight(0xffffff, this.dark ? 0.5 : 0.62);
    sun.position.set(-35, 80, 45); sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    Object.assign(sun.shadow.camera, { left: -80, right: 80, top: 80, bottom: -80, near: 10, far: 260 });
    sun.shadow.bias = -0.0006;
    this.scene.add(sun);
  }

  // ------------------------------------------------------------------ layout
  layout(agents) {
    const byDept = {};
    agents.forEach((a) => (byDept[a.department] || (byDept[a.department] = [])).push(a));
    this.byDept = byDept;
    const width = (k) => {
      if (O3_SPECIAL[k]) return O3_SPECIAL[k].w;
      if (k === "Owner's Office") return 13;
      const n = (byDept[k] || []).length, cols = Math.max(2, Math.ceil(n / 3));
      return Math.max(9, cols * O3_DX + 2.6);
    };
    const keep = (k) => O3_SPECIAL[k] || k === "Owner's Office" || (byDept[k] || []).length;
    const top = O3_TOP.filter(keep), bottom = O3_BOTTOM.filter(keep);
    const known = new Set([...O3_TOP, ...O3_BOTTOM]);
    const rowW = (row) => row.reduce((s, k) => s + width(k), 0);
    Object.keys(byDept).filter((d) => !known.has(d)).forEach((d) => (rowW(top) <= rowW(bottom) ? top : bottom).push(d));
    this.worldW = Math.max(rowW(top), rowW(bottom));
    [[top, true], [bottom, false]].forEach(([row, isTop]) => {
      let x = -rowW(row) / 2;
      row.forEach((k, i) => {
        const w = width(k), sp = O3_SPECIAL[k], meta = sp || ROOM_META[k] || { icon: "🏢", color: "#888888", label: k };
        const z0 = isTop ? -O3_CORR - O3_DEPTH : O3_CORR, z1 = z0 + O3_DEPTH;
        const zone = { key: k, label: meta.label, icon: meta.icon, color: meta.color, kind: sp ? sp.kind : k === "Owner's Office" ? "owner" : "dept",
          x0: x, x1: x + w, z0, z1, w, cx: x + w / 2, cz: (z0 + z1) / 2, top: isTop, first: i === 0, last: i === row.length - 1,
          seats: [], stand: [], leisure: [] };
        zone.door = { x: zone.cx, z: isTop ? z1 : z0 };
        zone.inner = { x: zone.cx, z: isTop ? z1 - 1.1 : z0 + 1.1 };
        this.zones[k] = zone;
        x += w;
      });
    });
  }

  // ------------------------------------------------------------------ world
  buildWorld() {
    const W = this.worldW, dark = this.dark;
    const ground = this.mesh(new THREE.PlaneGeometry(W + 400, 400), this.mat(dark ? 0x161c23 : 0xdcd6cc), 0, 0, 0);
    this.scene.fog = new THREE.Fog(this.scene.background.getHex(), 60, 260);
    ground.rotation.x = -Math.PI / 2; ground.receiveShadow = true;
    const corr = this.mesh(new THREE.PlaneGeometry(W + 8, O3_CORR * 2), this.mat(dark ? 0x2b333d : 0xc5cdd8), 0, 0.005, 0);
    corr.rotation.x = -Math.PI / 2; corr.receiveShadow = true;
    const runner = this.mesh(new THREE.PlaneGeometry(W + 4, 1.1), this.mat(dark ? 0x3b4656 : 0xaeb9c8), 0, 0.008, 0);
    runner.rotation.x = -Math.PI / 2; runner.receiveShadow = true;
    // Reception at the west end of the corridor
    const rx = -W / 2 - 3.2;
    this.add("dark", this.mat(dark ? 0x334155 : 0x1f2937), rx, 0.55, 0, 1.0, 1.1, 3.2);
    this.add("wood", this.mat(0xc8a27a), rx, 1.13, 0, 1.2, 0.06, 3.4);
    const logo = o3TextSprite("◆ AI Company", { size: 56, color: "#2f6fed", scale: 0.022, depthTest: true });
    logo.position.set(rx, 3.2, 0); this.scene.add(logo);

    for (const z of Object.values(this.zones)) {
      const tint = new THREE.Color(dark ? 0x2a3038 : 0xf4efe7).lerp(new THREE.Color(z.color), dark ? 0.16 : 0.13);
      const floor = this.mesh(new THREE.PlaneGeometry(z.w - 0.12, O3_DEPTH - 0.12), this.mat(tint.getHex()), z.cx, 0.012, z.cz);
      floor.rotation.x = -Math.PI / 2; floor.receiveShadow = true;
      this.walls(z);
      this.floorSign(z);
      this.plant(z, 0.75, 0.75); this.plant(z, z.w - 0.75, 0.75);
      ({ dept: () => this.deptRoom(z), owner: () => this.ownerRoom(z), meeting: () => this.boardroom(z), huddle: () => this.huddle(z),
        lounge: () => this.lounge(z), library: () => this.library(z), cafe: () => this.cafe(z) })[z.kind]();
    }
  }

  // Room name painted on the corridor floor in front of the door: always readable, never in the way.
  floorSign(z) {
    const c = document.createElement("canvas"), g = c.getContext("2d"), size = 64;
    const font = `700 ${size}px "Segoe UI", system-ui, "Segoe UI Emoji", sans-serif`, text = `${z.icon} ${z.label}`;
    g.font = font;
    const w = Math.ceil(g.measureText(text).width + size), h = Math.ceil(size * 1.5);
    c.width = w; c.height = h; g.font = font;
    g.fillStyle = z.color; g.globalAlpha = 0.9;
    const r = h / 2; g.beginPath(); g.moveTo(r, 0); g.lineTo(w - r, 0); g.arc(w - r, r, r, -Math.PI / 2, Math.PI / 2); g.lineTo(r, h); g.arc(r, r, r, Math.PI / 2, Math.PI * 1.5); g.fill();
    g.globalAlpha = 1; g.fillStyle = "#fff"; g.textBaseline = "middle"; g.fillText(text, size / 2, h / 2 + 2);
    const tex = new THREE.CanvasTexture(c); tex.anisotropy = 4;
    const H = 1.05, W = Math.min(z.w - 1.2, (H * w) / h);
    const m = new THREE.Mesh(new THREE.PlaneGeometry(W, (W * h) / w), new THREE.MeshBasicMaterial({ map: tex, transparent: true, depthWrite: false }));
    m.rotation.x = -Math.PI / 2; m.position.set(z.cx, 0.02, z.top ? -O3_CORR + 1.15 : O3_CORR - 1.15); m.renderOrder = 1;
    this.scene.add(m);
  }

  walls(z) {
    const H = 1.15, T = 0.12, wall = this.mat(this.dark ? 0x475161 : 0xf8fafc);
    const sideH = z.top ? 2.4 : H;
    this.add("wall", wall, z.x0, sideH / 2, z.cz, T, sideH, O3_DEPTH);
    if (z.last) this.add("wall", wall, z.x1, sideH / 2, z.cz, T, sideH, O3_DEPTH);
    if (z.top) {
      this.add("wall", wall, z.cx, 1.2, z.z0, z.w, 2.4, T * 1.5);
      for (let u = 1.6; u < z.w - 1.2; u += 2.6)
        this.add("window", this.mat(0xbfe1ff, { emissive: 0x5d8fc4, emissiveIntensity: this.dark ? 0.55 : 0.3 }), z.x0 + u, 1.45, z.z0 + 0.1, 1.9, 1.3, 0.03, 0, null, this.box, false, false);
    } else {
      this.add("wall", wall, z.cx, 0.25, z.z1, z.w, 0.5, T);
    }
    // glass front with a door in the middle, and a coloured stripe so each room is easy to spot
    const gap = 2.6, seg = (z.w - gap) / 2, fz = z.top ? z.z1 : z.z0;
    const glass = this.mat(0xbfe3ff, { transparent: true, opacity: this.dark ? 0.16 : 0.24, depthWrite: false });
    const white = this.mat(0xffffff);
    [z.x0 + seg / 2, z.x1 - seg / 2].forEach((x) => {
      this.add("glass", glass, x, H / 2, fz, seg, H, 0.05, 0, null, this.box, false, false);
      this.add("stripe", white, x, H, fz, seg, 0.09, 0.09, 0, z.color, this.box, false, false);
    });
  }

  plant(z, u, v) {
    const p = this.local(z, u, v);
    this.add("pot", this.mat(0x9a6b4f), p.x, 0.25, p.z, 0.45, 0.5, 0.45, 0, null, this.cyl);
    this.add("leaf", this.mat(0xffffff), p.x, 0.85, p.z, 0.8, 0.95, 0.8, 0, [0x2f855a, 0x38a169, 0x276749][Math.floor(o3hash(Math.round(p.x * 10), 3) * 3)], this.sph);
  }

  chair(x, zz, rot, color = 0x374151) {
    const m = this.mat(color);
    this.add("chairSeat", m, x, 0.46, zz, 0.5, 0.08, 0.5, rot);
    this.add("chairBack", m, x - Math.sin(rot) * 0.24, 0.78, zz - Math.cos(rot) * 0.24, 0.5, 0.55, 0.06, rot);
    this.add("pole", this.mat(0x6b7280), x, 0.22, zz, 0.06, 0.44, 0.06);
  }

  workDesk(x, dz, id) {
    // the person sits at dz + 0.75 facing -z; the screen faces them
    this.add("deskTop", this.mat(this.dark ? 0xcbb89e : 0xe9dcc8), x, 0.74, dz, 1.5, 0.06, 0.75);
    [[-0.68, -0.32], [0.68, -0.32], [-0.68, 0.32], [0.68, 0.32]].forEach(([a, b]) => this.add("leg", this.mat(0x9ca3af), x + a, 0.36, dz + b, 0.05, 0.72, 0.05));
    this.add("monBack", this.mat(0x1f2937), x, 1.13, dz - 0.22, 0.68, 0.42, 0.04);
    this.add("monStand", this.mat(0x4b5563), x, 0.88, dz - 0.22, 0.06, 0.26, 0.06);
    const si = this.add("screen", new THREE.MeshBasicMaterial({ color: 0xffffff }), x, 1.13, dz - 0.198, 0.6, 0.35, 0.01, 0, 0x111827, this.box, false, false);
    this.add("keyboard", this.mat(0xd1d5db), x, 0.78, dz + 0.1, 0.46, 0.02, 0.15);
    this.chair(x, dz + 0.75, Math.PI);
    return si;
  }

  deskSlots(z, id, x, dz) {
    const via = [{ x: x + 1.35, z: z.inner.z }, { x: x + 1.35, z: dz + 0.75 }];
    const base = { x, z: dz + 0.75, rot: Math.PI, zone: z.key, loc: `desk:${id}`, via };
    this.desk[id] = { work: { ...base, pose: "type" }, sit: { ...base, pose: "sit" }, learn: { ...base, pose: "learn" },
      wave: { x: x + 0.9, z: dz + 1.25, rot: 0, zone: z.key, loc: `wave:${id}`, pose: "wave", via }, screen: this.workDesk(x, dz, id) };
  }

  deptRoom(z) {
    const people = (this.byDept[z.key] || []).slice().sort((a, b) => a.id - b.id);
    const cols = Math.max(2, Math.ceil(people.length / 3)), sx = z.cx - ((cols - 1) * O3_DX) / 2;
    people.forEach((a, i) => {
      const c = i % cols, r = Math.floor(i / cols);
      const dz = z.top ? z.z0 + 2.4 + r * O3_DZ : z.z1 - 3.0 - r * O3_DZ;
      this.deskSlots(z, a.id, sx + c * O3_DX, dz);
    });
  }

  ownerRoom(z) {
    (this.byDept[z.key] || []).forEach((a, i) => this.deskSlots(z, a.id, z.x0 + 2.3 + i * O3_DX, z.top ? z.z0 + 2.4 : z.z1 - 3.0));
    const d = this.local(z, z.w - 4, 4.2), face = this.rot(z, 0);
    this.add("darkwood", this.mat(0x5b3a24), d.x, 0.76, d.z, 2.6, 0.08, 1.2, face);
    this.add("darkwood", this.mat(0x5b3a24), d.x, 0.38, d.z, 2.4, 0.72, 0.1, face);
    this.add("monBack", this.mat(0x1f2937), d.x, 1.15, d.z, 0.9, 0.5, 0.04, face);
    const c = this.local(z, z.w - 4, 3.2);
    this.chair(c.x, c.z, face, 0xb7791f);
    this.ownerSeat = { x: c.x, z: c.z, rot: face };
    const rug = this.local(z, z.w - 4, 6.8);
    this.add("rug", this.mat(0xffffff), rug.x, 0.02, rug.z, 5, 0.02, 3.2, 0, z.color, this.box, false, true);
    const s = this.local(z, z.w - 4, 9.4);
    this.sofa(s.x, s.z, this.rot(z, Math.PI), 0x334155);
  }

  sofa(x, zz, rot, color) {
    const m = this.mat(color), bx = Math.sin(rot), bz = Math.cos(rot);
    this.add("sofa", m, x, 0.25, zz, 2.6, 0.5, 0.9, rot);
    this.add("sofa", m, x - bx * 0.38, 0.7, zz - bz * 0.38, 2.6, 0.6, 0.18, rot);
  }

  boardroom(z) {
    const len = z.w - 6.5, t = this.local(z, z.w / 2, 5.6);
    this.add("darkwood", this.mat(0x6b4a2f), t.x, 0.75, t.z, len, 0.08, 2.4);
    this.add("darkwood", this.mat(0x6b4a2f), t.x, 0.37, t.z, len - 0.6, 0.7, 0.3);
    const n = Math.floor(len / 1.25), far = this.local(z, 0, 5.6 - 1.75).z, near = this.local(z, 0, 5.6 + 1.75).z;
    const head = { x: t.x - len / 2 - 0.85, z: t.z, rot: Math.PI / 2 };
    const seats = [head];
    for (let i = 0; i < n; i++) {
      const x = t.x - len / 2 + 0.62 + i * 1.25;
      seats.push({ x, z: far, rot: far < t.z ? 0 : Math.PI, back: true }, { x, z: near, rot: near < t.z ? 0 : Math.PI });
    }
    seats.push({ x: t.x + len / 2 + 0.85, z: t.z, rot: -Math.PI / 2 });
    const around = t.x + len / 2 + 1.7;
    seats.forEach((s, i) => {
      this.chair(s.x, s.z, s.rot, 0x4b5563);
      z.seats.push({ ...s, zone: z.key, loc: `meet:${z.key}:${i}`, pose: "meet",
        via: s.back ? [{ x: around, z: z.inner.z }, { x: around, z: s.z }] : [{ x: s.x, z: z.inner.z }] });
    });
    for (let i = 0; i < 10; i++) {   // standing room along the walls
      const u = 1.2 + (i % 5) * ((z.w - 2.4) / 4), v = i < 5 ? 1.2 : 9.6, p = this.local(z, u, v);
      z.stand.push({ x: p.x, z: p.z, rot: this.rot(z, i < 5 ? 0 : Math.PI), zone: z.key, loc: `meet:${z.key}:s${i}`, pose: "talk" });
    }
    this.screenWall(z);
  }

  screenWall(z) {
    const p = this.local(z, z.w / 2, 0.15);
    this.add("tv", this.mat(0x111827), p.x, z.top ? 1.6 : 0.9, p.z, 3.4, 1.9, 0.08, 0, null, this.box, false, false);
  }

  huddle(z) {
    const c = this.local(z, z.w / 2, 5.6);
    this.add("roundTable", this.mat(0x8b6a4a), c.x, 0.75, c.z, 2.6, 0.08, 2.6, 0, null, this.cyl);
    this.add("pole", this.mat(0x6b7280), c.x, 0.37, c.z, 0.2, 0.72, 0.2, 0, null, this.cyl);
    for (let i = 0; i < 7; i++) {
      const a = (i / 7) * Math.PI * 2, x = c.x + Math.sin(a) * 2.0, zz = c.z + Math.cos(a) * 2.0, rot = a + Math.PI;
      this.chair(x, zz, rot, 0x6d28d9);
      z.seats.push({ x, z: zz, rot, zone: z.key, loc: `meet:${z.key}:${i}`, pose: "meet" });
    }
    for (let i = 0; i < 8; i++) {
      const a = (i / 8) * Math.PI * 2 + 0.2, x = c.x + Math.sin(a) * 3.4, zz = c.z + Math.cos(a) * 3.4;
      z.stand.push({ x, z: zz, rot: a + Math.PI, zone: z.key, loc: `meet:${z.key}:s${i}`, pose: "talk" });
    }
  }

  lounge(z) {
    const L = (u, v, rl, pose) => { const p = this.local(z, u, v); z.leisure.push({ x: p.x, z: p.z, rot: this.rot(z, rl), zone: z.key, loc: `fun:${z.key}:${z.leisure.length}`, pose }); };
    [3.6, 8.2].forEach((v) => {   // ping-pong tables, filled in pairs
      const t = this.local(z, 9.5, v);
      this.add("pingpong", this.mat(0x15803d), t.x, 0.76, t.z, 2.74, 0.06, 1.52);
      this.add("white", this.mat(0xffffff), t.x, 0.85, t.z, 0.02, 0.15, 1.6);
      [[-1.1, -0.6], [1.1, -0.6], [-1.1, 0.6], [1.1, 0.6]].forEach(([a, b]) => this.add("leg", this.mat(0x9ca3af), t.x + a, 0.37, t.z + b, 0.05, 0.74, 0.05));
      const i0 = z.leisure.length;
      L(9.5 - 1.95, v, Math.PI / 2, "pingpong"); L(9.5 + 1.95, v, -Math.PI / 2, "pingpong");
      const ball = this.mesh(this.sph, new THREE.MeshBasicMaterial({ color: 0xfff7ed }), t.x, 0.9, t.z, 0.08, 0.08, 0.08);
      ball.visible = false;
      this.extras.pingpong.push({ ball, a: z.leisure[i0], b: z.leisure[i0 + 1] });
    });
    [0x7c3aed, 0xdb2777, 0x2563eb].forEach((col, i) => {   // arcade cabinets on the back wall
      const u = 1.6 + i * 1.5, c = this.local(z, u, 0.55);
      this.add("arcade", this.mat(col), c.x, 0.9, c.z, 0.85, 1.8, 0.7);
      const s = this.local(z, u, 0.92);
      const scr = this.mesh(this.box, new THREE.MeshBasicMaterial({ color: 0x22d3ee }), s.x, 1.3, s.z, 0.62, 0.45, 0.02);
      this.extras.arcade.push(scr);
      L(u, 1.95, Math.PI, "arcade");
    });
    const f = this.local(z, 15, 3.2);
    this.add("foosball", this.mat(0x92400e), f.x, 0.75, f.z, 1.3, 0.25, 0.75);
    this.add("pingpong", this.mat(0x15803d), f.x, 0.88, f.z, 1.2, 0.02, 0.66);
    L(15 - 1.0, 3.2, Math.PI / 2, "foos"); L(15 + 1.0, 3.2, -Math.PI / 2, "foos");
    const s = this.local(z, 15, 9.6);
    this.sofa(s.x, s.z, this.rot(z, Math.PI), 0x0f766e);
    [-0.85, 0, 0.85].forEach((d) => L(15 + d, 9.45, Math.PI, "relax"));
    const tv = this.local(z, 15, 6.9);
    this.add("tv", this.mat(0x111827), tv.x, 1.0, tv.z, 2.2, 1.2, 0.08, 0, null, this.box, false, false);
    [[2.6, 6.2], [4.6, 6.8], [2.6, 8.8], [4.6, 9.4]].forEach(([u, v], i) => {
      const p = this.local(z, u, v);
      this.add("beanbag", this.mat(0xffffff), p.x, 0.25, p.z, 1.0, 0.55, 1.0, 0, [0xf97316, 0x3b82f6, 0xeab308, 0xec4899][i], this.sph);
      L(u, v, i % 2 ? Math.PI * 0.8 : Math.PI * 1.2, "beanbag");
    });
  }

  library(z) {
    const L = (u, v, rl) => { const p = this.local(z, u, v); z.leisure.push({ x: p.x, z: p.z, rot: this.rot(z, rl), zone: z.key, loc: `fun:${z.key}:${z.leisure.length}`, pose: "read" }); };
    const bookCols = [0xb91c1c, 0x1d4ed8, 0x047857, 0xa16207, 0x7c3aed, 0x0f766e, 0xbe185d, 0x374151, 0xd97706];
    for (let u = 1.6; u < z.w - 1.2; u += 2.9) {
      const p = this.local(z, u, 0.3);
      this.add("shelf", this.mat(0x7c4a2d), p.x, 1.2, p.z, 2.6, 2.4, 0.42);
      [0.42, 0.98, 1.54, 2.1].forEach((y, row) => {
        let x = p.x - 1.18;
        while (x < p.x + 1.15) {
          const bw = 0.07 + o3hash(Math.round(x * 100), row) * 0.06, bh = 0.28 + o3hash(row, Math.round(x * 100)) * 0.16;
          this.add("book", this.mat(0xffffff), x + bw / 2, y + bh / 2, p.z + (z.top ? 0.22 : -0.22), bw * 0.9, bh, 0.26, 0,
            bookCols[Math.floor(o3hash(Math.round(x * 97), row + 7) * bookCols.length)], this.box, false, false);
          x += bw;
        }
      });
    }
    [4.2, 10.8].forEach((u) => {
      const t = this.local(z, u, 5.6);
      this.add("wood", this.mat(0xc8a27a), t.x, 0.74, t.z, 2.2, 0.06, 1.1);
      this.add("pole", this.mat(0x6b7280), t.x, 0.37, t.z, 0.15, 0.72, 0.15);
      [-0.55, 0.55].forEach((d) => {
        const a = this.local(z, u + d, 4.75), b = this.local(z, u + d, 6.45);
        this.chair(a.x, a.z, this.rot(z, 0), 0x0369a1); this.chair(b.x, b.z, this.rot(z, Math.PI), 0x0369a1);
        L(u + d, 4.75, 0); L(u + d, 6.45, Math.PI);
      });
    });
    [2.4, 5.2, 9.8, 12.6].forEach((u) => {
      const p = this.local(z, u, 9.8);
      this.add("armchair", this.mat(0x9f1239), p.x, 0.3, p.z, 0.9, 0.6, 0.85);
      const b = this.local(z, u, 10.2);
      this.add("armchair", this.mat(0x9f1239), b.x, 0.75, b.z, 0.9, 0.7, 0.2);
      L(u, 9.75, Math.PI);
    });
  }

  cafe(z) {
    const L = (u, v, rl) => { const p = this.local(z, u, v); z.leisure.push({ x: p.x, z: p.z, rot: this.rot(z, rl), zone: z.key, loc: `fun:${z.key}:${z.leisure.length}`, pose: "coffee" }); };
    const c = this.local(z, z.w / 2, 0.6);
    this.add("counter", this.mat(0x44403c), c.x, 0.52, c.z, 6, 1.05, 0.75);
    this.add("white", this.mat(0xe7e5e4), c.x, 1.07, c.z, 6.1, 0.05, 0.85);
    this.add("dark", this.mat(0x111827), c.x - 1.8, 1.35, c.z, 0.6, 0.5, 0.45);
    this.add("redLight", this.mat(0xef4444, { emissive: 0xef4444 }), c.x - 1.8, 1.45, c.z + (z.top ? 0.23 : -0.23), 0.06, 0.06, 0.02, 0, null, this.box, false, false);
    L(z.w / 2 - 1, 1.75, Math.PI); L(z.w / 2 + 1, 1.75, Math.PI);
    [[3, 5.5], [z.w / 2, 8], [z.w - 3, 5.5]].forEach(([u, v]) => {
      const t = this.local(z, u, v);
      this.add("roundTable", this.mat(0xe7e5e4), t.x, 1.05, t.z, 0.95, 0.05, 0.95, 0, null, this.cyl);
      this.add("pole", this.mat(0x6b7280), t.x, 0.52, t.z, 0.08, 1.04, 0.08, 0, null, this.cyl);
      for (let i = 0; i < 3; i++) {
        const a = (i / 3) * Math.PI * 2 + 0.5;
        L(u + Math.sin(a) * 0.8, v + Math.cos(a) * 0.8, a + Math.PI);
      }
    });
  }

  // ------------------------------------------------------------------ people
  personMesh(id, shirtHex) {
    const g = new THREE.Group();
    const skin = this.mat(O3_SKINS[id % O3_SKINS.length]), hair = this.mat(O3_HAIR[(id * 7) % O3_HAIR.length]);
    const pants = this.mat(O3_PANTS[(id * 3) % O3_PANTS.length]), shirt = this.mat(shirtHex), B = this.box;
    const body = new THREE.Group(); body.position.y = 0.85; g.add(body);
    const hipL = new THREE.Group(), hipR = new THREE.Group();
    hipL.position.set(-0.1, 0, 0); hipR.position.set(0.1, 0, 0); body.add(hipL, hipR);
    this.mesh(B, pants, 0, -0.41, 0, 0.15, 0.82, 0.17, hipL); this.mesh(B, pants, 0, -0.41, 0, 0.15, 0.82, 0.17, hipR);
    const torso = this.mesh(B, shirt, 0, 0.31, 0, 0.46, 0.62, 0.26, body); torso.castShadow = true;
    const shL = new THREE.Group(), shR = new THREE.Group();
    shL.position.set(-0.3, 0.57, 0); shR.position.set(0.3, 0.57, 0); body.add(shL, shR);
    this.mesh(B, shirt, 0, -0.27, 0, 0.12, 0.56, 0.13, shL); this.mesh(B, shirt, 0, -0.27, 0, 0.12, 0.56, 0.13, shR);
    const headG = new THREE.Group(); headG.position.y = 0.64; body.add(headG);
    const head = this.mesh(this.headGeo, skin, 0, 0.19, 0, 1, 1, 1, headG); head.castShadow = true;
    const h = this.mesh(this.hairGeo, hair, 0, 0.215, -0.012, 1, 1, 1, headG); h.rotation.x = -0.28;
    if (id % 3 === 0) this.mesh(B, hair, 0, 0.12, -0.14, 0.34, 0.3, 0.08, headG);
    const eye = this.mat(0x111111);
    this.mesh(B, eye, -0.065, 0.2, 0.163, 0.035, 0.035, 0.02, headG); this.mesh(B, eye, 0.065, 0.2, 0.163, 0.035, 0.035, 0.02, headG);
    const book = this.mesh(B, this.mat(0xffffff), 0, 0.3, 0.44, 0.34, 0.04, 0.25, body);
    book.rotation.x = -0.7; book.visible = false;
    const cup = this.mesh(this.cyl, this.mat(0xffffff), 0, -0.6, 0.06, 0.09, 0.11, 0.09, shR); cup.visible = false;
    const hit = this.mesh(B, this.hitMat, 0, 0.9, 0, 0.75, 1.85, 0.75, g);
    hit.userData.agentId = id; this.hits.push(hit);
    const icon = new THREE.Sprite(this.emojiMat("✋")); icon.position.y = 2.2; icon.scale.set(0.46, 0.46, 1); icon.visible = false; icon.renderOrder = 11;
    g.add(icon);
    this.scene.add(g);
    return { g, parts: { body, hipL, hipR, shL, shR, headG, book, cup }, icon };
  }

  addPerson(a) {
    const exec = a.department === "Executive Leadership";
    const shirt = exec ? [0x1f2937, 0x27303f, 0x312e81, 0x3f3f46][a.id % 4]
      : new THREE.Color(ROOM_META[a.department]?.color || "#64748b").offsetHSL(0, -0.12 + o3hash(a.id, 1) * 0.15, -0.14 + o3hash(a.id, 2) * 0.26).getHex();
    const m = this.personMesh(a.id, shirt);
    this.people.set(a.id, { id: a.id, ...m, path: [], pose: "sit", rot: Math.PI, phase: o3hash(a.id, 5) * 6.28, slot: null,
      name: personName(a.id), title: shortTitle(a.title), pinLabel: a.id === 1 || a.id === ASSISTANT_ID });
  }

  addOwner() {
    if (!this.ownerSeat) return;
    const m = this.personMesh(0, 0xd4a017);
    const s = this.ownerSeat;
    m.g.position.set(s.x, 0, s.z); m.g.rotation.y = s.rot;
    this.owner = { id: 0, ...m, path: [], pose: "type", rot: s.rot, phase: 1, slot: { ...s, pose: "type", loc: "owner" }, name: "You", title: "Owner", pinLabel: true, owner: true };
    this.people.set(0, this.owner);
  }

  emojiMat(e) {
    if (this.emojiMats[e]) return this.emojiMats[e];
    const sp = o3TextSprite(e, { size: 64, bg: "rgba(255,255,255,0.95)", scale: 0.01 });
    return (this.emojiMats[e] = sp.material);
  }

  // ------------------------------------------------------------------ live state -> where everyone goes
  update(agents, office, initial = false) {
    this.agentById = new Map(agents.map((a) => [a.id, a]));
    const rooms = Object.values(this.zones).filter((z) => z.seats.length);
    rooms.forEach((r) => { r.used = 0; r.meetings = []; });
    const inMeet = new Map();
    for (const m of (office && office.meetings) || []) {
      const ids = m.agents.filter((id) => this.people.has(id) && this.agentById.get(id)?.enabled);
      if (ids.length < 2) continue;
      const cap = (r) => r.seats.length + r.stand.length;
      const free = rooms.filter((r) => !r.meetings.length).sort((a, b) => cap(a) - cap(b));
      const board = free.find((r) => r.kind === "meeting");
      let room = (ids.includes(1) && board) || free.find((r) => r.seats.length >= ids.length) || free.find((r) => cap(r) >= ids.length) || free[free.length - 1];
      if (!room) room = rooms.slice().sort((a, b) => (cap(b) - b.used) - (cap(a) - a.used))[0];
      room.meetings.push({ ...m, ids });
      const all = room.seats.concat(room.stand);
      ids.forEach((id) => { inMeet.set(id, all[Math.min(room.used, all.length - 1)]); room.used++; });
    }
    rooms.forEach((r) => this.meetingSign(r));

    const assign = new Map(), taken = new Set();
    for (const a of agents) {
      const p = this.people.get(a.id), d = this.desk[a.id];
      if (!p || !d) continue;
      if (!a.enabled) { assign.set(a.id, null); continue; }
      let slot = null;
      if (inMeet.has(a.id)) slot = inMeet.get(a.id);
      else if (a.status === "working") slot = d.work;
      else if (["queued", "waiting", "with_ceo"].includes(a.status)) slot = d.sit;
      else if (["needs_you", "review"].includes(a.status)) slot = d.wave;
      if (slot) assign.set(a.id, slot);
    }
    const now = Date.now() / 1000;
    const idle = agents.filter((a) => a.enabled && this.desk[a.id] && !assign.has(a.id));
    for (const a of idle) {   // keep what they are doing until their next break
      const p = this.people.get(a.id), bucket = Math.floor((now + a.id * 37) / 150);
      if (p.leisure && p.leisure.bucket === bucket && !taken.has(p.leisure.slot.loc)) {
        assign.set(a.id, p.leisure.slot); taken.add(p.leisure.slot.loc);
      }
    }
    for (const a of idle) {
      if (assign.has(a.id)) continue;
      const p = this.people.get(a.id), bucket = Math.floor((now + a.id * 37) / 150), r = o3hash(a.id, bucket);
      const order = r < 0.34 ? ["@lounge", "@library", "@cafe"] : r < 0.6 ? ["@library", "@cafe", "@lounge"] : r < 0.8 ? ["@cafe", "@lounge", "@library"] : [];
      let slot = null;
      for (const k of order) {
        const z = this.zones[k];
        slot = z && z.leisure.find((s) => !taken.has(s.loc));
        if (slot) break;
      }
      if (slot) taken.add(slot.loc); else slot = this.desk[a.id].learn;
      p.leisure = { bucket, slot };
      assign.set(a.id, slot);
    }

    this.slotOwner.clear();
    for (const [id, slot] of assign) {
      const p = this.people.get(id), a = this.agentById.get(id);
      p.status = a.status; p.taskTitle = a.task_title; p.taskId = a.task_id;
      p.meeting = inMeet.has(id) ? rooms.find((r) => r.meetings.some((m) => m.ids.includes(id))) : null;
      if (!slot) { p.g.visible = false; continue; }
      p.g.visible = true;
      this.slotOwner.set(slot.loc, p);
      if (initial || !p.slot) {
        p.g.position.set(slot.x, 0, slot.z); p.g.rotation.y = slot.rot; p.rot = slot.rot; p.pose = slot.pose; p.path = [];
      } else if (p.slot.loc !== slot.loc) {
        this.planPath(p, p.slot, slot);
      } else if (!p.path.length) {
        p.pose = slot.pose; p.rot = slot.rot;
      }
      p.slot = slot;
      const sc = this.desk[id] && this.inst.screen;
      if (sc) {
        const col = slot.pose === "type" ? 0x3b82f6 : slot.pose === "learn" ? 0x22c55e : slot.pose === "sit" ? 0x1e3a8a : slot.pose === "wave" ? 0xdc2626 : 0x111827;
        sc.mesh.setColorAt(this.desk[id].screen, new THREE.Color(col));
      }
    }
    if (this.inst.screen) this.inst.screen.mesh.instanceColor.needsUpdate = true;
    this.counts = this.countActivities();
    if (this.selId != null && this.hooks.onSelect) this.hooks.onSelect(this.info(this.selId));
  }

  meetingSign(room) {
    const m = room.meetings[0];
    const text = m ? `💬 ${(m.topic || "Team meeting").slice(0, 42)} · ${room.meetings.reduce((s, x) => s + x.ids.length, 0)} people` : "";
    const cur = this.extras.meetSprites[room.key];
    if (cur && cur.text === text) return;
    if (cur) { this.scene.remove(cur.sp); cur.sp.material.map.dispose(); cur.sp.material.dispose(); delete this.extras.meetSprites[room.key]; }
    if (!text) return;
    const sp = o3TextSprite(text, { size: 40, color: "#fff", bg: "rgba(99,102,241,0.92)", scale: 0.0085 });
    sp.position.set(room.cx, 2.9, room.cz); this.scene.add(sp);
    this.extras.meetSprites[room.key] = { sp, text };
  }

  planPath(p, from, to) {
    const pos = p.g.position, cur = this.zoneAt(pos.x, pos.z), dest = this.zones[to.zone];
    const lane = ((p.id % 7) - 3) * 0.28, walking = p.path.length > 0, pts = [];
    const outVia = !walking && from && from.via ? from.via.slice().reverse() : [];
    if (cur !== dest) {
      pts.push(...outVia);
      if (cur) pts.push({ x: cur.door.x + lane * 0.35, z: cur.inner.z }, { x: cur.door.x + lane * 0.35, z: lane });
      else pts.push({ x: pos.x, z: lane });
      pts.push({ x: dest.door.x + lane * 0.35, z: lane }, { x: dest.door.x + lane * 0.35, z: dest.inner.z });
      pts.push(...(to.via || []));
    } else {
      if (outVia.length) pts.push(outVia[0]);
      if (to.via && to.via.length) pts.push(to.via[to.via.length - 1]);
    }
    pts.push({ x: to.x, z: to.z });
    p.path = pts;
  }

  countActivities() {
    const c = { working: 0, meeting: 0, playing: 0, learning: 0, cafe: 0, waiting: 0, walking: 0 };
    for (const p of this.people.values()) {
      if (p.owner || !p.g.visible || !p.slot) continue;
      const pose = p.slot.pose;
      if (pose === "meet" || pose === "talk") c.meeting++;
      else if (pose === "type" || pose === "sit") c.working++;
      else if (pose === "wave") c.waiting++;
      else if (O3_PLAY.includes(pose)) c.playing++;
      else if (pose === "read" || pose === "learn") c.learning++;
      else if (pose === "coffee") c.cafe++;
    }
    return c;
  }

  info(id) {
    const p = this.people.get(id);
    if (!p) return null;
    if (p.owner) return { id: 0, owner: true, name: "You", title: "Owner" };
    const pose = p.path.length ? "walk" : p.slot ? p.slot.pose : "sit";
    let doing = O3_ACT[pose] || "";
    if (p.meeting) doing = `💬 In the ${p.meeting.label}: ${p.meeting.meetings[0]?.topic || "team meeting"}`;
    else if (pose === "type" && p.taskTitle) doing = `⌨️ Working on: ${p.taskTitle}`;
    else if (pose === "sit" && p.taskTitle) doing = `${p.status === "with_ceo" ? "👔 Waiting for the CEO's decision on" : "⏳ Up next"}: ${p.taskTitle}`;
    else if (pose === "wave") doing = `${p.status === "review" ? "📄 Sent you work to review" : "✋ Needs you"}: ${p.taskTitle || ""}`;
    else if (pose === "walk" && p.slot) doing = `🚶 Walking to the ${this.zones[p.slot.zone]?.label || "office"}`;
    return { id, name: p.name, title: p.title, doing, taskId: p.taskId, status: p.status };
  }

  // ------------------------------------------------------------------ animation
  loop() {
    if (!this.alive) return;
    if (!this.canvas.isConnected) { this.dispose(); return; }
    requestAnimationFrame(this.loop);
    if (document.hidden) { this.clock.getDelta(); return; }
    const dt = Math.min(this.clock.getDelta(), 0.05), t = this.clock.elapsedTime;
    this.updateCamera(dt);
    for (const p of this.people.values()) if (p.g.visible) this.step(p, dt, t);
    this.animateExtras(t);
    if ((this.labelTimer -= dt) <= 0) { this.labelTimer = 0.25; this.updateLabels(); }
    this.renderer.render(this.scene, this.camera);
    if (this.frames < 120) {   // slow PC: drop shadows to keep it smooth
      this.frames++; this.ftime += dt;
      if (this.frames === 120 && this.ftime / 120 > 0.035 && this.renderer.shadowMap.enabled) {
        this.renderer.shadowMap.enabled = false;
        this.scene.traverse((o) => { if (o.material) o.material.needsUpdate = true; });
      }
    }
  }

  step(p, dt, t) {
    const g = p.g;
    if (p.path.length) {
      const w = p.path[0], dx = w.x - g.position.x, dz = w.z - g.position.z, d = Math.hypot(dx, dz), s = 4.4 * dt;
      if (d <= s) {
        g.position.x = w.x; g.position.z = w.z; p.path.shift();
        if (!p.path.length) { p.pose = p.slot.pose; p.rot = p.slot.rot; }
      } else {
        g.position.x += (dx / d) * s; g.position.z += (dz / d) * s; p.rot = Math.atan2(dx, dz);
      }
      if (p.path.length) p.pose = "walk";
    }
    let dr = p.rot - g.rotation.y; dr = Math.atan2(Math.sin(dr), Math.cos(dr));
    g.rotation.y += dr * Math.min(1, dt * 9);
    this.pose(p, t, dt);
  }

  pose(p, t, dt) {
    const P = p.parts, ph = p.phase;
    let hl = 0, hr = 0, al = 0, ar = 0, arz = 0, by = 0, lean = 0, head = 0, book = false, cup = false;
    const sit = () => { hl = hr = -1.45; by = -0.3; };
    switch (p.pose) {
      case "walk": { const s = Math.sin(t * 9 + ph); hl = s * 0.6; hr = -s * 0.6; al = -s * 0.5; ar = s * 0.5; by = Math.abs(Math.cos(t * 9 + ph)) * 0.05; break; }
      case "type": sit(); al = -1.2 + Math.sin(t * 20 + ph) * 0.08; ar = -1.2 + Math.sin(t * 20 + ph + 1.7) * 0.08; head = Math.sin(t * 0.7 + ph) * 0.05; break;
      case "learn": sit(); al = ar = -1.0; head = 0.12 + Math.sin(t * 0.4 + ph) * 0.05; break;
      case "sit": sit(); al = ar = -0.6; break;
      case "meet": { sit(); al = ar = -0.95; if (Math.sin(t * 0.55 + ph * 3) > 0.55) { ar = -1.4 + Math.sin(t * 6 + ph) * 0.35; head = Math.sin(t * 3) * 0.08; } break; }
      case "talk": { al = -0.2; ar = Math.sin(t * 0.55 + ph * 3) > 0.4 ? -1.2 + Math.sin(t * 6 + ph) * 0.4 : -0.2; break; }
      case "read": sit(); al = ar = -1.1; head = 0.25; book = true; break;
      case "relax": sit(); lean = -0.22; al = ar = -0.3; break;
      case "beanbag": sit(); by = -0.6; lean = -0.4; al = ar = -0.4; break;
      case "pingpong": ar = -0.9 + Math.sin(t * 5.6 + ph) * 0.7; al = -0.3; by = Math.abs(Math.sin(t * 5.6 + ph)) * 0.03; break;
      case "arcade": case "foos": al = -1.15 + Math.sin(t * 14 + ph) * 0.1; ar = -1.15 + Math.sin(t * 11 + ph) * 0.12; break;
      case "coffee": { cup = true; const sip = Math.sin(t * 0.8 + ph) > 0.75; ar = sip ? -2.2 : -1.0; al = Math.sin(t * 0.55 + ph * 2) > 0.6 ? -1.0 + Math.sin(t * 5) * 0.3 : -0.15; head = sip ? 0.1 : 0; break; }
      case "wave": arz = 2.7 + Math.sin(t * 9 + ph) * 0.25; al = -0.1; break;
      default: al = ar = Math.sin(t * 1.3 + ph) * 0.04;
    }
    const k = Math.min(1, dt * 10), L = (o, prop, v) => { o[prop] += (v - o[prop]) * k; };
    L(P.hipL.rotation, "x", hl); L(P.hipR.rotation, "x", hr);
    L(P.shL.rotation, "x", al); L(P.shR.rotation, "x", ar); L(P.shR.rotation, "z", arz);
    L(P.body.position, "y", 0.85 + by); L(P.body.rotation, "x", lean); L(P.headG.rotation, "x", head);
    P.book.visible = book; P.cup.visible = cup;
  }

  animateExtras(t) {
    this.extras.arcade.forEach((s, i) => s.material.color.setHSL((t * 0.15 + i * 0.33) % 1, 0.8, 0.55));
    for (const pp of this.extras.pingpong) {
      const A = this.slotOwner.get(pp.a.loc), B = this.slotOwner.get(pp.b.loc);
      const on = A && B && !A.path.length && !B.path.length;
      pp.ball.visible = !!on;
      if (on) {
        const u = (t * 0.9) % 2, f = u < 1 ? u : 2 - u;
        pp.ball.position.x = pp.a.x + (pp.b.x - pp.a.x) * (0.08 + f * 0.84);
        pp.ball.position.y = 0.84 + 0.32 * Math.abs(Math.sin(f * Math.PI * 2));
        pp.ball.position.z = pp.a.z + Math.sin(t * 1.7) * 0.3;
      }
    }
  }

  updateLabels() {
    const cam = this.camera.position, close = this.radius < 30, mid = this.radius < 55;
    for (const p of this.people.values()) {
      const near = close && p.g.position.distanceTo(cam) < 24;
      const show = p.g.visible && (p.id === this.hoverId || p.id === this.selId || p.pinLabel || near);
      if (show && !p.label) {
        const txt = p.owner ? "👑 You" : `${p.name} · ${p.title}`;
        p.label = o3TextSprite(txt, { size: 40, color: p.owner ? "#92400e" : "#111827", scale: 0.0055 });
        p.label.position.y = 2.65; p.g.add(p.label);
      }
      if (p.label) p.label.visible = show;
      let e = null;
      if (!p.owner && p.slot && !p.path.length) {
        if (p.status === "needs_you") e = "✋"; else if (p.status === "review") e = "📄";
        else if (p.status === "with_ceo") e = "👔";
        else if (p.slot.pose === "meet" || p.slot.pose === "talk") e = mid && Math.sin(this.clock.elapsedTime * 0.55 + p.phase * 3) > 0.4 ? "💬" : null;
        else if (mid && O3_ICON[p.slot.pose]) e = O3_ICON[p.slot.pose];
      }
      if (e) { p.icon.material = this.emojiMat(e); p.icon.visible = true; } else p.icon.visible = false;
    }
  }

  // ------------------------------------------------------------------ camera & input
  updateCamera(dt) {
    if (this.follow != null) {
      const p = this.people.get(this.follow);
      if (p) this.fly = { target: p.g.position.clone(), radius: this.fly?.radius ?? Math.min(this.radius, 22), keep: true };
    }
    if (this.fly) {
      const k = Math.min(1, dt * 3.2);
      this.target.lerp(this.fly.target, k);
      this.radius += (this.fly.radius - this.radius) * k;
      if (!this.fly.keep && this.target.distanceTo(this.fly.target) < 0.05 && Math.abs(this.radius - this.fly.radius) < 0.1) this.fly = null;
    }
    const sp = Math.sin(this.phi);
    this.camera.position.set(this.target.x + this.radius * sp * Math.sin(this.theta), this.target.y + this.radius * Math.cos(this.phi),
      this.target.z + this.radius * sp * Math.cos(this.theta));
    this.camera.lookAt(this.target);
    if (this.scene.fog) { this.scene.fog.near = this.radius * 1.25; this.scene.fog.far = this.radius * 3.2 + 40; }
  }

  resize() {
    const w = this.stage.clientWidth || 800, h = this.stage.clientHeight || 500;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h; this.camera.updateProjectionMatrix();
    const hf = Math.atan(Math.tan((this.camera.fov * Math.PI) / 360) * this.camera.aspect);
    this.fitRadius = Math.min(320, Math.max(40, (this.worldW / 2 + 5) / Math.tan(hf) * 0.98));
    if (this.ready && !this.userMoved) { this.homeView(); this.radius = this.fly.radius; this.target.copy(this.fly.target); this.fly = null; }
  }

  flyTo(x, z, radius = 26) { this.follow = null; this.userMoved = true; this.fly = { target: new THREE.Vector3(x, 0, z), radius }; }
  flyToZone(key) { const z = this.zones[key]; if (z) this.flyTo(z.cx, z.cz, Math.max(20, z.w * 1.35)); }
  homeView() {
    const a = this.zones["Owner's Office"], b = this.zones["Marketing"] || this.zones["@boardroom"];
    const x = a && b ? (a.x0 + b.x1) / 2 : 0, span = a && b ? b.x1 - a.x0 : 50;
    const hf = Math.atan(Math.tan((this.camera.fov * Math.PI) / 360) * this.camera.aspect);
    this.follow = null; this.theta = -0.1; this.phi = 0.95;
    this.fly = { target: new THREE.Vector3(x, 0, -3), radius: Math.min(this.fitRadius, 62, Math.max(30, (span / 2 + 2) / Math.tan(hf))) };
  }
  resetView() { this.follow = null; this.theta = -0.12; this.phi = 0.92; this.fly = { target: new THREE.Vector3(), radius: this.fitRadius }; }
  zoom(f) { this.fly = null; this.follow = null; this.userMoved = true; this.radius = Math.min(Math.max(10, this.radius * f), Math.max(160, this.fitRadius * 1.4)); }

  pick(e) {
    const r = this.canvas.getBoundingClientRect();
    const v = new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    this.ray = this.ray || new THREE.Raycaster();
    this.ray.setFromCamera(v, this.camera);
    const hit = this.ray.intersectObjects(this.hits.filter((h) => h.parent.visible), false)[0];
    return hit ? hit.object.userData.agentId : null;
  }

  bind() {
    const c = this.canvas, pts = new Map();
    let drag = null, lastHover = 0;
    c.addEventListener("contextmenu", (e) => e.preventDefault());
    c.addEventListener("pointerdown", (e) => {
      pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
      drag = { x: e.clientX, y: e.clientY, moved: 0, pan: e.button === 2 || e.shiftKey, pinch: null };
      c.setPointerCapture(e.pointerId); c.style.cursor = "grabbing";
    });
    c.addEventListener("pointermove", (e) => {
      if (drag && pts.has(e.pointerId)) {
        const prev = pts.get(e.pointerId), dx = e.clientX - prev.x, dy = e.clientY - prev.y;
        pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
        drag.moved += Math.abs(dx) + Math.abs(dy);
        if (drag.moved > 4) { this.fly = null; this.follow = null; this.userMoved = true; }
        if (pts.size === 2) {
          const [a, b] = [...pts.values()], dist = Math.hypot(a.x - b.x, a.y - b.y);
          if (drag.pinch) this.zoom(drag.pinch / dist);
          drag.pinch = dist;
          this.panBy(dx / 2, dy / 2);
        } else if (drag.pan) this.panBy(dx, dy);
        else { this.theta -= dx * 0.006; this.phi = Math.min(1.38, Math.max(0.22, this.phi - dy * 0.005)); }
        return;
      }
      const now = performance.now();
      if (now - lastHover < 60) return;
      lastHover = now;
      const id = this.pick(e);
      this.hoverId = id;
      c.style.cursor = id != null ? "pointer" : "grab";
      if (this.hooks.onHover) this.hooks.onHover(id != null ? this.info(id) : null, e);
    });
    const up = (e) => {
      pts.delete(e.pointerId);
      if (drag && drag.moved < 5 && pts.size === 0) {
        const id = this.pick(e);
        this.selId = id;
        if (this.hooks.onSelect) this.hooks.onSelect(id != null ? this.info(id) : null);
      }
      if (pts.size === 0) { drag = null; c.style.cursor = "grab"; }
    };
    c.addEventListener("pointerup", up); c.addEventListener("pointercancel", up);
    c.addEventListener("pointerleave", () => { this.hoverId = null; if (this.hooks.onHover) this.hooks.onHover(null); });
    c.addEventListener("wheel", (e) => { e.preventDefault(); this.zoom(Math.exp(e.deltaY * 0.0012)); }, { passive: false });
    c.addEventListener("dblclick", (e) => {
      const id = this.pick(e);
      if (id != null) { this.follow = id; return; }
      const r = this.canvas.getBoundingClientRect(), v = new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
      this.ray = this.ray || new THREE.Raycaster(); this.ray.setFromCamera(v, this.camera);
      const p = new THREE.Vector3();
      if (this.ray.ray.intersectPlane(new THREE.Plane(new THREE.Vector3(0, 1, 0), 0), p)) this.flyTo(p.x, p.z, Math.min(this.radius, 28));
    });
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(this.stage);
  }

  panBy(dx, dy) {
    const k = this.radius * 0.0016, th = this.theta;
    const right = new THREE.Vector3(Math.cos(th), 0, -Math.sin(th)), fwd = new THREE.Vector3(-Math.sin(th), 0, -Math.cos(th));
    this.target.addScaledVector(right, -dx * k).addScaledVector(fwd, dy * k);
    const lim = this.worldW / 2 + 10;
    this.target.x = Math.max(-lim, Math.min(lim, this.target.x));
    this.target.z = Math.max(-25, Math.min(25, this.target.z));
  }

  dispose() {
    this.alive = false;
    if (this.ro) this.ro.disconnect();
    this.scene.traverse((o) => {
      if (o.geometry) o.geometry.dispose();
      if (o.material) { if (o.material.map) o.material.map.dispose(); o.material.dispose(); }
    });
    this.renderer.dispose();
  }
}

// ------------------------------------------------------------------ the page around the 3D view
let O3 = null;
window.O3_FAILED = false;
async function office3dPage() {
  const [s, agents, office, events] = await Promise.all([refreshBanner(), api("/api/agents"), api("/api/office"), api("/api/events?limit=25")]);
  AGENTS = agents;
  if (!(O3 && O3.alive && O3.canvas.isConnected)) {
    view.innerHTML = `<div class="o3">
      <div class="office-top" id="o3top"></div>
      <div class="o3-stage" id="o3stage">
        <div class="o3-tip hidden" id="o3tip"></div>
        <div class="o3-card hidden" id="o3card"></div>
        <aside class="o3-side" id="o3side"></aside>
        <div class="o3-ctrl">
          <button class="btn small" data-o3="home" title="Back to the start view">🏠 Start view</button>
          <button class="btn small" data-o3="reset" title="Show the whole office">⟲ Whole office</button>
          <button class="btn small" data-o3="in" title="Zoom in">＋</button><button class="btn small" data-o3="out" title="Zoom out">－</button>
          <select class="btn small" id="o3go"><option value="">Go to room…</option></select>
        </div>
        <div class="o3-help muted">Drag to turn · right-drag or Shift-drag to move · scroll to zoom · click a person</div>
      </div>
      <div class="ticker" id="o3ticker"></div>
    </div>`;
    const stage = $("#o3stage");
    try {
      O3 = new Office3D(stage, agents, office, { onHover: o3Hover, onSelect: o3Select });
    } catch (e) {
      console.error("3D office failed", e);
      O3 = null; window.O3_FAILED = true;
      return officePage();
    }
    $("#o3go").innerHTML += Object.values(O3.zones).map((z) => `<option value="${esc(z.key)}">${z.icon} ${esc(z.label)}</option>`).join("");
    $("#o3go").onchange = (e) => { if (e.target.value) O3.flyToZone(e.target.value); e.target.value = ""; };
    stage.addEventListener("click", (e) => {
      const b = e.target.closest("[data-o3]");
      if (b) {
        const a = b.dataset.o3;
        if (a === "reset") O3.resetView(); else if (a === "home") O3.homeView(); else if (a === "in") O3.zoom(0.75); else if (a === "out") O3.zoom(1.33);
        else if (a === "follow") O3.follow = +b.dataset.id;
        else if (a === "close") { O3.selId = null; o3Select(null); }
        else if (a === "give") o3GiveTask(+b.dataset.id);
        return;
      }
      const f = e.target.closest("[data-fly]");
      if (f) O3.flyToZone(f.dataset.fly);
    });
  } else {
    O3.update(agents, office);
  }
  o3Hud(s, agents, office, events);
}

function o3Hud(s, agents, office, events) {
  const c = O3.counts, hour = new Date().getHours();
  const greeting = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const forYou = agents.filter((a) => ["needs_you", "review"].includes(a.status)).length;
  $("#o3top").innerHTML = `
    <div><h2>${greeting} 👋</h2><p class="muted">${new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })} · ${agents.length} people in the office
      · <a href="#" onclick="setOfficeView('2d');return false">Floor plan view</a></p></div>
    <div class="office-kpis">
      <div><b>${c.working}</b><span>⌨️ working</span></div>
      <div><b>${c.meeting}</b><span>💬 in meetings</span></div>
      <div><b>${c.playing}</b><span>🎮 playing</span></div>
      <div><b>${c.learning}</b><span>📚 learning</span></div>
      <div><b>${c.cafe}</b><span>☕ café</span></div>
      <div class="${forYou ? "hot" : ""}"><b>${forYou}</b><span>✋ need you</span></div>
      <div><b>$${(s.spent_today || 0).toFixed(2)}</b><span>spent today</span></div>
    </div>`;
  const meetings = (office.meetings || []).filter((m) => m.agents.length >= 2);
  const roomOf = (m) => Object.values(O3.zones).find((z) => (z.meetings || []).some((x) => x.task_id === m.task_id && x.agents.join() === m.agents.join()));
  $("#o3side").innerHTML = `
    <h3>💬 Meetings now (${meetings.length})</h3>
    ${meetings.length ? meetings.map((m) => { const z = roomOf(m); return `<div class="o3-meet" ${z ? `data-fly="${esc(z.key)}"` : ""}>
      <b>${esc(m.topic || "Team meeting")}</b><div class="muted">${z ? esc(z.label) + " · " : ""}${m.agents.length} people</div>
      <div class="o3-names">${m.agents.slice(0, 8).map((id) => esc(id === 1 ? "CEO" : personName(id))).join(", ")}${m.agents.length > 8 ? ` +${m.agents.length - 8}` : ""}</div></div>`; }).join("")
      : `<p class="muted">Nobody is talking right now. When agents work together, they walk into a meeting room.</p>`}
    <h3 style="margin-top:14px">👔 Your CEO</h3>
    <p class="muted" style="margin:0">The CEO answers the team's questions and reviews their work. ${forYou ? `<a href="#/overview"><b>${forYou} item${forYou > 1 ? "s" : ""} need you →</b></a>` : "Nothing needs you right now."}</p>
    <h3 style="margin-top:14px">What the colours mean</h3>
    <div class="o3-legend"><span><i style="background:#3b82f6"></i>Screen blue: working</span><span><i style="background:#22c55e"></i>Screen green: learning</span>
      <span><i style="background:#dc2626"></i>Red / ✋: needs you</span><span>👔 waiting for the CEO</span><span>🎮 📚 ☕ free time</span></div>`;
  const tick = events.filter((e) => e.agent_id).slice(0, 12);
  $("#o3ticker").innerHTML = `<span class="live">● LIVE</span><div class="ticker-track">${tick.length ? tick.map((e) =>
    `<span><b>${esc(personName(e.agent_id))}</b> (${esc(shortTitle(e.agent_title || ""))}) ${esc(tickerVerb(e.kind))} ${esc(e.message.slice(0, 90))}</span>`).join("")
    : "<span>The office is quiet. Give your assistant a task to get everyone moving.</span>"}</div>`;
}

function o3Hover(info, e) {
  const tip = $("#o3tip");
  if (!tip) return;
  if (!info || !e) { tip.classList.add("hidden"); return; }
  const r = $("#o3stage").getBoundingClientRect();
  tip.innerHTML = info.owner ? "<b>You</b> · your desk (click for your inbox)" : `<b>${esc(info.name)}</b> · ${esc(info.title)}<br>${esc(info.doing)}`;
  tip.style.left = `${e.clientX - r.left}px`; tip.style.top = `${e.clientY - r.top}px`;
  tip.classList.remove("hidden");
}

function o3Select(info) {
  const card = $("#o3card");
  if (!card) return;
  if (!info) { card.classList.add("hidden"); return; }
  if (info.owner) { if (O3) O3.selId = null; location.hash = "#/overview"; return; }
  card.innerHTML = `<button class="o3-x" data-o3="close" aria-label="Close">×</button>
    <div class="o3-who"><img class="face" data-id="${info.id}" src="${faceUrl(info.id)}" alt="" onerror="fallbackFace(this)">
      <div><b>${esc(info.name)}</b><div class="muted">${esc(info.title)}</div></div></div>
    <p>${esc(info.doing)}</p>
    <div class="row">
      <a class="btn small" href="#/agent/${info.id}">Profile</a>
      ${info.taskId ? `<a class="btn small" href="#/task/${info.taskId}">Open task</a>` : ""}
      <button class="btn small" data-o3="follow" data-id="${info.id}">👁 Follow</button>
      <button class="btn small primary" data-o3="give" data-id="${info.id}">Give a task</button>
    </div>`;
  card.classList.remove("hidden");
}

async function o3GiveTask(id) {
  await $("#newTaskBtn").onclick();
  $("#agentSelect").value = String(id);
}
