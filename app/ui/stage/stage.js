// 3D 토론장 (three.js).
//
// 서버가 보내는 장면(app/ui/stage/state.py 의 `StageState.view()`)을 목표로 삼아 움직여 가기만 합니다. 누가 말하는지,
// 말풍선에 무엇을 적을지, 자리가 어디인지는 모두 서버가 정합니다. 장면은 이벤트가 아니라 지금 상태라서, 밀린 장면이
// 있어도 마지막 것만 따라가면 됩니다.
//
// three.js 는 따로 싣지 않고 NiceGUI 의 `ui.scene` 묶음(nicegui-scene)을 씁니다. 폐쇄망에서도 받을 것이 없습니다.
// 이름표와 말풍선은 캔버스 위에 얹은 HTML 입니다. 한글이 또렷하고, 이름표는 버튼이라 키보드로도 고를 수 있습니다.
import { THREE, OrbitControls } from "nicegui-scene";

const BACKGROUND = "#0b1220";
const DEFAULT_COLOR = "#1976d2";
const LIGHT = "#ffd98a";
const HEAD_TOP = 1.98;
// 바뀐 뒤 이만큼(ms)은 계속 그립니다. 그 뒤로 아무도 말하지 않으면 그리기를 쉽니다.
const SETTLE_MS = 1500;
// 말하는 동안의 프레임 간격(ms). 토론 내내 켜 두는 창이라 초당 30장이면 충분합니다.
const FRAME_MS = 30;
// 이만큼(px) 넘게 움직였으면 클릭이 아니라 시점 회전으로 봅니다.
const CLICK_SLOP = 5;
const GAP = 8;
// 이름표 한 줄의 높이(px, 사이 간격 포함).
const TAG_HEIGHT = 28;
// 말풍선에 보이는 줄 수. 여럿이 함께 말해 자리가 모자라면 한 줄까지 줄입니다.
const LINES = 3;
// 위로 올릴 자리가 없는 말풍선을 옆으로 옮겨 보는 거리(px). 가까운 곳부터 봅니다.
const SHIFTS = [0, -70, 70, -140, 140, -210, 210, -280, 280];

// 자문은 굵은 선, 인용은 가는 선. 같은 두 사람을 잇더라도 겹치지 않게 높이를 달리합니다.
const LINKS = {
  consult: { color: "#38bdf8", radius: 0.035, height: 1.3 },
  cite: { color: "#94a3b8", radius: 0.016, height: 0.85 },
};

const clamp = (v, lo, hi) => Math.max(lo, Math.min(Math.max(lo, hi), v));
const still = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const noHit = () => {};

function mesh(parent, geometry, material, x, y, z) {
  const m = new THREE.Mesh(geometry, material);
  m.position.set(x, y, z);
  parent.add(m);
  return m;
}

function solid(color) {
  return new THREE.MeshStandardMaterial({ color, roughness: 0.55 });
}

function glow(color, extra = {}) {
  return new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0, depthWrite: false, ...extra });
}

// 꼭짓점마다 밝기를 다르게 칠합니다. 더하기 혼합에서는 검은 곳이 보이지 않아, 가장자리가 부드럽게 사라집니다.
function shade(geometry, brightness) {
  const p = geometry.attributes.position;
  const colors = new Float32Array(p.count * 3);
  for (let i = 0; i < p.count; i++) colors.fill(brightness(p.getX(i), p.getY(i)), i * 3, i * 3 + 3);
  geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
  return geometry;
}

function dispose(object) {
  object.traverse((o) => { if (o.isMesh) { o.geometry.dispose(); o.material.dispose(); } });
  object.removeFromParent();
}

function element(tag, className, parent) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  parent?.append(e);
  return e;
}

// 쓰고 있는 도구를 나타내는 물체 (`state.py` 의 `tool_kind`).
const PROPS = {
  file: (g) => {
    mesh(g, new THREE.BoxGeometry(0.36, 0.46, 0.03), solid("#f8fafc"), 0, 0, 0);
    for (const y of [0.12, 0.02, -0.08]) mesh(g, new THREE.BoxGeometry(0.24, 0.025, 0.04), solid("#64748b"), 0, y, 0);
  },
  run: (g) => {
    mesh(g, new THREE.BoxGeometry(0.54, 0.4, 0.05), solid("#334155"), 0, 0, 0);
    mesh(g, new THREE.BoxGeometry(0.46, 0.32, 0.06), solid("#020617"), 0, 0, 0);
    mesh(g, new THREE.BoxGeometry(0.2, 0.035, 0.07), new THREE.MeshBasicMaterial({ color: "#4ade80" }), -0.09, 0.07, 0);
  },
  web: (g) => {
    mesh(g, new THREE.SphereGeometry(0.24, 14, 10), new THREE.MeshBasicMaterial({ color: "#38bdf8", wireframe: true }), 0, 0, 0);
    mesh(g, new THREE.SphereGeometry(0.21, 20, 14), solid("#0c4a6e"), 0, 0, 0);
  },
  other: (g) => mesh(g, new THREE.OctahedronGeometry(0.25), solid("#c4b5fd"), 0, 0, 0),
};

// 에이전트 하나: 몸, 드는 손, 쓰는 도구, 바닥의 고리, 말할 때 켜지는 빛기둥, 이름표, 말풍선.
class Figure {
  constructor(actor, scene, overlay, pick) {
    this.key = actor.key;
    this.lit = 0;
    this.phase = Math.random() * Math.PI * 2;
    this.raised = 0;
    this.shift = 0;
    this.home = new THREE.Vector3(actor.x, 0, actor.z);
    this.look = new THREE.Vector3();

    this.group = new THREE.Group();
    this.group.position.copy(this.home);
    this.group.userData.key = actor.key;
    scene.add(this.group);
    this.person = new THREE.Group();
    this.group.add(this.person);
    this.skin = solid(DEFAULT_COLOR);
    mesh(this.person, new THREE.CapsuleGeometry(0.36, 0.72, 8, 24), this.skin, 0, 0.73, 0);
    mesh(this.person, new THREE.SphereGeometry(0.27, 32, 24), solid("#f1f5f9"), 0, 1.61, 0);
    mesh(this.person, new THREE.BoxGeometry(0.3, 0.09, 0.08), solid("#0f172a"), 0, 1.64, 0.23);
    // 사람을 기다릴 때 드는 손. 어깨를 축으로 옆으로 돌려 올립니다.
    this.arm = new THREE.Group();
    this.arm.position.set(-0.33, 1.1, 0);
    mesh(this.arm, new THREE.CapsuleGeometry(0.085, 0.8, 6, 12), this.skin, 0, 0.45, 0);
    mesh(this.arm, new THREE.SphereGeometry(0.13, 20, 16), solid("#f1f5f9"), 0, 1, 0);
    this.person.add(this.arm);
    this.person.traverse((m) => { m.castShadow = true; });
    this.prop = new THREE.Group();
    this.prop.position.set(0.72, 1.2, 0.3);
    this.group.add(this.prop);

    this.ring = mesh(this.group, new THREE.RingGeometry(0.55, 0.64, 48), glow(DEFAULT_COLOR), 0, 0.02, 0);
    const light = { vertexColors: true, blending: THREE.AdditiveBlending };
    this.pool = mesh(
      this.group, shade(new THREE.CircleGeometry(1.3, 48), (x, y) => (x || y ? 0 : 1)), glow(LIGHT, light), 0, 0.012, 0,
    );
    this.ring.rotation.x = this.pool.rotation.x = -Math.PI / 2;
    this.beam = mesh(
      this.group, shade(new THREE.CylinderGeometry(0.1, 0.85, 7, 40, 2, true), (x, y) => (y ? 0 : 1)),
      glow(LIGHT, { ...light, side: THREE.DoubleSide }), 0, 3.5, 0,
    );
    this.ring.raycast = this.pool.raycast = this.beam.raycast = noHit;

    this.tag = element("button", "stage-tag", overlay);
    this.tag.type = "button";
    this.tag.addEventListener("click", () => pick(this.key));
    this.name = element("span", "", this.tag);
    this.side = element("em", "", this.tag);
    this.wait = element("em", "is-waiting", this.tag);
    this.bubble = element("div", "stage-bubble", overlay);
    this.title = element("b", "", this.bubble);
    this.text = element("div", "stage-bubble-text", this.bubble);
    this.words = element("span", "", this.text);
    this.note = element("small", "", this.bubble);
    this.update(actor, false);
  }

  update(actor, selected) {
    const color = actor.color || DEFAULT_COLOR;
    if (actor.speaking && !this.speaking) this.shift = 0;
    this.speaking = actor.speaking;
    this.selected = selected;
    this.waiting = Boolean(actor.waiting);
    this.home.set(actor.x, 0, actor.z);
    this.look.set(actor.look[0], 0, actor.look[1]);
    this.hold(actor.tool);
    this.skin.color.set(color);
    this.skin.emissive.set(color);
    this.ring.material.color.set(selected ? "#ffffff" : color);

    this.name.textContent = actor.name;
    this.side.textContent = actor.side;
    this.side.hidden = !actor.side;
    this.wait.textContent = actor.waiting;
    this.wait.hidden = !actor.waiting;
    this.tag.style.setProperty("--actor", color);
    this.tag.setAttribute("aria-pressed", String(selected));
    this.tag.title = `${actor.name}의 발언 전문 보기`;

    this.hasBubble = actor.speaking || Boolean(actor.text);
    this.bubble.hidden = !this.hasBubble;
    this.bubble.style.setProperty("--actor", color);
    this.bubble.classList.toggle("is-live", actor.speaking);
    this.bubble.classList.toggle("is-failed", actor.failed);
    this.title.textContent = actor.failed ? `${actor.name} · 실패` : actor.name;
    this.words.textContent = actor.text || "…";
    this.note.hidden = !actor.tool;
    this.note.textContent = actor.tool?.text || "";
    this.note.classList.toggle("is-running", Boolean(actor.tool?.running));
    this.measure();
  }

  // 배치할 때마다 재면 브라우저가 매 프레임 레이아웃을 다시 계산하므로, 글이나 줄 수가 바뀔 때만 잽니다.
  measure() {
    this.text.classList.toggle("is-cut", this.words.offsetHeight > this.text.clientHeight);
    this.tagWidth = this.tag.offsetWidth;
    this.bubbleWidth = this.bubble.offsetWidth;
    this.bubbleHeight = this.bubble.offsetHeight;
  }

  // 도구 물체를 바꿉니다. 끝난 도구는 발언이 끝날 때까지 작게 남깁니다.
  hold(tool) {
    const kind = tool?.kind || "";
    this.propSize = !kind ? 0 : tool.running ? 1 : 0.65;
    this.propTurns = Boolean(tool?.running);
    if (!kind || kind === this.propKind) return;
    this.propKind = kind;
    [...this.prop.children].forEach(dispose);
    this.prop.scale.setScalar(0.001);
    PROPS[kind](this.prop);
  }

  step(dt, time, calm) {
    const k = calm ? 1 : 1 - Math.exp(-dt * 7);
    this.group.position.lerp(this.home, k);
    this.group.lookAt(this.look);
    this.raised += ((this.waiting ? 1 : 0) - this.raised) * k;
    this.arm.visible = this.raised > 0.02;
    this.arm.rotation.z = Math.PI - (Math.PI - 0.18) * this.raised;
    this.prop.scale.setScalar(Math.max(0.001, this.prop.scale.x + (this.propSize - this.prop.scale.x) * k));
    this.prop.visible = this.prop.scale.x > 0.02;
    if (this.propTurns && !calm) this.prop.rotation.y = Math.sin(time * 2.2) * 0.7;
    this.lit += ((this.speaking ? 1 : 0) - this.lit) * k;
    this.skin.emissiveIntensity = 0.35 * this.lit;
    this.ring.material.opacity = Math.max(0.3 + 0.7 * this.lit, this.selected ? 1 : 0);
    this.pool.material.opacity = 0.5 * this.lit;
    this.beam.material.opacity = 0.22 * this.lit;
    this.beam.visible = this.pool.visible = this.lit > 0.01;
    this.person.position.y = calm ? 0 : Math.abs(Math.sin(time * 3 + this.phase)) * 0.05 * this.lit;
  }

  dispose() {
    dispose(this.group);
    this.tag.remove();
    this.bubble.remove();
  }
}

// 두 사람을 잇는 선: 자문(묻는 쪽에서 답하는 쪽으로 빛이 흐릅니다)과 인용.
class Link {
  constructor(link, from, to, scene, overlay) {
    this.from = from;
    this.to = to;
    this.wanted = true;
    this.shown = 0;
    this.style = LINKS[link.kind];
    this.group = new THREE.Group();
    scene.add(this.group);
    this.line = mesh(this.group, new THREE.BufferGeometry(), glow(this.style.color), 0, 0, 0);
    this.pulse = mesh(this.group, new THREE.SphereGeometry(0.09, 16, 12), glow("#e0f2fe"), 0, 0, 0);
    this.pulse.visible = this.flows = link.kind === "consult";
    this.group.traverse((o) => { o.raycast = noHit; });
    this.label = element("div", `stage-link is-${link.kind}`, overlay);
    this.ends = [new THREE.Vector3(NaN), new THREE.Vector3(NaN)];
    this.bend();
  }

  // 다른 사람을 가리지 않도록 반원의 빈 안쪽으로 휘어 지나갑니다.
  bend() {
    const [a, b] = [this.from, this.to].map((f) => f.group.position);
    if (this.ends[0].equals(a) && this.ends[1].equals(b)) return;
    this.ends[0].copy(a);
    this.ends[1].copy(b);
    // 몸 앞에서 시작해 몸 앞에서 끝납니다. 가운데에서 이으면 옆 사람과의 짧은 선이 몸에 묻힙니다.
    const [start, end] = [a, b].map((p) => new THREE.Vector3(p.x, this.style.height, p.z + 0.42));
    const middle = start.clone().lerp(end, 0.5);
    middle.x *= 0.6;
    middle.z += 0.9 + start.distanceTo(end) * 0.18;
    this.curve = new THREE.QuadraticBezierCurve3(start, middle, end);
    this.line.geometry.dispose();
    this.line.geometry = new THREE.TubeGeometry(this.curve, 40, this.style.radius, 8);
  }

  // 다 사라졌으면 false 를 돌려줍니다.
  step(dt, time, calm) {
    this.shown += ((this.wanted ? 1 : 0) - this.shown) * (calm ? 1 : 1 - Math.exp(-dt * 6));
    this.bend();
    this.line.material.opacity = 0.85 * this.shown;
    this.pulse.material.opacity = calm ? 0 : this.shown;
    if (this.flows) this.pulse.position.copy(this.curve.getPoint((time * 0.7) % 1));
    this.label.style.opacity = this.shown;
    return this.wanted || this.shown > 0.02;
  }

  dispose() {
    dispose(this.group);
    this.label.remove();
  }
}

class Stage {
  constructor(root, canvas, overlay, foot, pick) {
    this.root = root;
    this.overlay = overlay;
    this.foot = foot;
    this.pick = pick;
    this.figures = new Map();
    this.links = new Map();
    this.moved = false;
    this.last = 0;

    // WebGL 을 쓸 수 없으면 여기서 예외가 납니다. 나머지를 만들기 전에 먼저 부릅니다.
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
    this.renderer.shadowMap.enabled = true;
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(BACKGROUND);
    this.camera = new THREE.PerspectiveCamera(26, 1, 0.1, 300);
    this.scene.add(new THREE.HemisphereLight("#dbe4ff", "#1e293b", 1.5));
    this.sun = new THREE.DirectionalLight("#ffffff", 1.6);
    this.sun.castShadow = true;
    this.sun.shadow.mapSize.set(1024, 1024);
    this.scene.add(this.sun, this.sun.target);
    this.floor = mesh(this.scene, new THREE.CircleGeometry(1, 96), solid("#131d33"), 0, 0, 0);
    this.floor.rotation.x = -Math.PI / 2;
    this.floor.receiveShadow = true;

    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = true;
    this.controls.enablePan = false;
    this.controls.maxPolarAngle = Math.PI * 0.48;
    this.controls.addEventListener("change", () => this.wake());

    this.listenToPointer(canvas);
    canvas.addEventListener("webglcontextrestored", () => this.wake());
    this.observer = new ResizeObserver(() => this.resize());
    this.observer.observe(root);
    // 장부 판이 생기거나 사라지면 사람들이 가려지지 않게 다시 맞춥니다.
    this.observer.observe(foot);
    this.renderer.setAnimationLoop((now) => this.tick(now));
  }

  listenToPointer(canvas) {
    const ray = new THREE.Raycaster();
    const under = (e) => {
      const box = canvas.getBoundingClientRect();
      ray.setFromCamera(new THREE.Vector2(
        ((e.clientX - box.left) / box.width) * 2 - 1, 1 - ((e.clientY - box.top) / box.height) * 2,
      ), this.camera);
      let node = ray.intersectObjects([...this.figures.values()].map((f) => f.group))[0]?.object;
      while (node && !node.userData.key) node = node.parent;
      return node?.userData.key;
    };
    let down = null;
    const dragged = (e) => Math.hypot(e.clientX - down[0], e.clientY - down[1]) > CLICK_SLOP;
    canvas.addEventListener("pointerdown", (e) => { down = [e.clientX, e.clientY]; });
    canvas.addEventListener("pointerup", (e) => {
      const clicked = down && !dragged(e);
      down = null;
      const key = clicked && under(e);
      if (key) this.pick(key);
    });
    // 클릭만으로는 시점을 옮긴 것이 아닙니다. 그래야 발언 전문을 열어 칸이 좁아질 때 모두가 다시 들어오게 맞춥니다.
    canvas.addEventListener("pointermove", (e) => {
      if (!down) canvas.style.cursor = under(e) ? "pointer" : "grab";
      else if (dragged(e)) this.moved = true;
    });
    canvas.addEventListener("wheel", () => { this.moved = true; }, { passive: true });
    canvas.addEventListener("dblclick", (e) => {
      if (under(e)) return;
      this.moved = false;
      this.frame();
    });
  }

  show(view) {
    const speakers = view.actors.filter((a) => a.speaking).map((a) => a.key).join();
    if (speakers !== this.speakers) this.setLines(LINES);
    this.speakers = speakers;
    const keys = new Set(view.actors.map((a) => a.key));
    for (const [key, figure] of this.figures) {
      if (!keys.has(key)) { figure.dispose(); this.figures.delete(key); }
    }
    for (const actor of view.actors) {
      let figure = this.figures.get(actor.key);
      if (!figure) {
        figure = new Figure(actor, this.scene, this.overlay, this.pick);
        this.figures.set(actor.key, figure);
      }
      figure.update(actor, actor.key === view.selected);
    }
    this.connect(view.links);
    const seats = view.actors.map((a) => [a.key, a.x, a.z]).join();
    if (seats !== this.seats) {
      this.seats = seats;
      this.arrange();
    }
    // 글이 늘어난 말풍선을 다음 프레임까지 두면 그동안 옆 말풍선을 덮습니다.
    if (this.width) this.placeLabels();
    this.wake();
  }

  // 줄인 줄 수는 말하는 사람이 바뀌거나 화면 크기가 바뀔 때까지 둡니다. 글이 늘 때마다 되돌리면 말풍선이 출렁입니다.
  setLines(lines) {
    if (lines === this.lines) return;
    this.lines = lines;
    this.overlay.style.setProperty("--lines", lines);
    this.figures.forEach((f) => f.measure());
  }

  connect(links) {
    this.links.forEach((link) => { link.wanted = false; });
    for (const item of links) {
      const id = `${item.kind}:${item.from}:${item.to}`;
      const from = this.figures.get(item.from), to = this.figures.get(item.to);
      let link = this.links.get(id);
      if (!link) {
        link = new Link(item, from, to, this.scene, this.overlay);
        this.links.set(id, link);
      }
      link.wanted = true;
      link.label.textContent = item.label;
    }
    // 자리를 떠난 사람과 이어진 선은 서서히 지울 끝점이 없습니다.
    for (const [id, link] of this.links) {
      if (this.figures.get(link.from.key) !== link.from || this.figures.get(link.to.key) !== link.to) this.unlink(id);
    }
  }

  unlink(id) {
    this.links.get(id).dispose();
    this.links.delete(id);
  }

  // 자리가 바뀌면 바닥과 빛과 카메라를 맞춥니다.
  arrange() {
    const homes = [...this.figures.values()].map((f) => f.home);
    const reach = Math.max(2.5, ...homes.map((p) => Math.abs(p.x)));
    const depth = Math.min(0, ...homes.map((p) => p.z));
    this.center = new THREE.Vector3(0, 1.05, depth / 2);
    this.floor.scale.setScalar(reach + 2.2);
    this.floor.position.z = depth / 2;
    this.sun.position.set(reach * 0.6, 9, reach + 3);
    this.sun.target.position.copy(this.center);
    const cam = this.sun.shadow.camera;
    cam.left = cam.bottom = -reach - 2;
    cam.right = cam.top = reach + 2;
    cam.updateProjectionMatrix();
    this.frame();
  }

  resize() {
    const w = this.root.clientWidth, h = this.root.clientHeight;
    if (!w || !h) return;
    this.width = w;
    this.height = h;
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.setSize(w, h);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.setLines(LINES);
    this.frame();
  }

  // 장부 판이 가리는 범위 (화면 좌표 -1~1): 가운데에서 좌우로 얼마까지, 아래에서 어디까지.
  covered() {
    const board = this.foot.querySelector(".stage-board");
    if (!board) return { half: 0, top: -1 };
    const box = board.getBoundingClientRect();
    const top = box.top - this.root.getBoundingClientRect().top;
    // 이름표 줄이 판 위에 놓일 만큼 더 비웁니다. 좁은 화면에서는 이름표가 여러 줄로 내려갑니다.
    const tags = TAG_HEIGHT * (this.width < 700 ? 3.5 : 1.8);
    // 카메라는 화면 가운데를 봅니다. 한계가 가운데까지 올라오면 아무리 물러나도 발이 들어오지 않으므로 그 아래로 둡니다.
    return { half: (box.width + 120) / this.width, top: Math.min(-0.35, 1 - (2 * (top - tags)) / this.height) };
  }

  // 모두가 화면에 들어올 때까지 카메라를 물립니다. 위쪽은 말풍선 자리로 비워 둡니다. 사용자가 시점을 옮겼으면 그대로 둡니다.
  frame() {
    this.wake();
    if (this.moved || !this.center || !this.width) return;
    // 끌던 관성이 남아 있으면 맞춘 시점이 다시 밀립니다. 감쇠를 끄고 한 번 갱신하면 비워집니다.
    this.controls.enableDamping = false;
    this.controls.update();
    this.controls.enableDamping = true;
    const points = [...this.figures.values()].flatMap(({ home: p }) => [
      new THREE.Vector3(p.x - 0.9, 0, p.z + 0.6), new THREE.Vector3(p.x + 0.9, 0, p.z + 0.6),
      new THREE.Vector3(p.x, HEAD_TOP, p.z),
    ]);
    const direction = new THREE.Vector3(0, 0.3, 1).normalize();
    const board = this.covered();
    for (let distance = 6; distance < 200; distance *= 1.03) {
      this.camera.position.copy(this.center).addScaledVector(direction, distance);
      this.camera.lookAt(this.center);
      this.camera.updateMatrixWorld();
      const inside = points.every((p) => {
        const q = p.clone().project(this.camera);
        return Math.abs(q.x) < 0.96 && q.y > Math.max(-0.8, Math.abs(q.x) < board.half ? board.top : -1) && q.y < 0.5;
      });
      if (inside) break;
    }
    this.controls.target.copy(this.center);
    this.controls.update();
  }

  wake() {
    this.awakeUntil = performance.now() + SETTLE_MS;
  }

  tick(now) {
    this.controls.update();
    const speaking = [...this.figures.values()].some((f) => f.speaking);
    const calm = still();
    if (!this.width || (now > this.awakeUntil && (calm || !speaking))) return;
    if (now - this.last < FRAME_MS) return;
    const dt = Math.min(0.1, (now - this.last) / 1000);
    this.last = now;
    for (const f of this.figures.values()) f.step(dt, now / 1000, calm);
    for (const [id, link] of this.links) if (!link.step(dt, now / 1000, calm)) this.unlink(id);
    this.renderer.render(this.scene, this.camera);
    this.placeLabels();
    this.frames = (this.frames || 0) + 1;
  }

  // 이름표는 발밑에, 말풍선은 머리 위에 둡니다. 이름표끼리 겹치면 아래로 내리고, 말풍선이 다른 말풍선이나 옆 사람의
  // 얼굴과 겹치면 위로 올리고, 위에 자리가 없으면 옆으로 옮기고, 그래도 없으면 말풍선의 줄 수를 줄입니다.
  placeLabels() {
    const project = (p) => {
      p.project(this.camera);
      return [((p.x + 1) / 2) * this.width, ((1 - p.y) / 2) * this.height];
    };
    const toScreen = (f, y, dz) => project(f.group.position.clone().add(new THREE.Vector3(0, y, dz)));
    for (const link of this.links.values()) {
      const [x, y] = project(link.curve.getPoint(0.5));
      link.label.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px) translate(-50%, -50%)`;
    }
    const taken = [];
    const talkers = [];
    const tags = [];
    for (const f of this.figures.values()) {
      const w = f.tagWidth;
      tags.push([f, clamp(toScreen(f, 0, 0)[0] - w / 2, 2, this.width - w - 2), toScreen(f, 0, 0.8)[1]]);
      const [headX, headTop] = toScreen(f, HEAD_TOP, 0);
      const chin = toScreen(f, HEAD_TOP - 0.6, 0)[1];
      const half = (chin - headTop) / 2;
      taken.push({ owner: f, left: headX - half, right: headX + half, top: headTop, bottom: chin });
      // 손을 들고 있으면 말풍선을 손 위로 올립니다.
      if (f.hasBubble) talkers.push([f, headX, f.raised > 0.02 ? toScreen(f, HEAD_TOP + 0.32 * f.raised, 0)[1] : headTop]);
    }
    tags.sort((a, b) => a[2] - b[2]);
    const lines = [];
    for (const [f, left, y] of tags) {
      const right = left + f.tagWidth;
      let top = y;
      let hit;
      while ((hit = lines.find((r) => left < r.right && right > r.left && top < r.bottom && top + TAG_HEIGHT > r.top))) {
        top = hit.bottom;
      }
      lines.push({ left, right, top, bottom: top + TAG_HEIGHT });
      f.tag.style.transform = `translate(${Math.round(left)}px, ${Math.round(top)}px)`;
    }
    while (!this.placeBubbles(talkers, [...taken]) && this.lines > 1) this.setLines(this.lines - 1);
  }

  // 말하는 사람의 말풍선이 모두 자리를 찾았으면 true.
  placeBubbles(talkers, taken) {
    let roomy = true;
    talkers.sort((a, b) => b[0].speaking - a[0].speaking || a[1] - b[1]);
    for (const [f, x, y] of talkers) {
      const w = f.bubbleWidth, h = f.bubbleHeight;
      const place = (shift) => {
        const left = clamp(x + shift - w / 2, GAP, this.width - w - GAP);
        let top = y - h - GAP;
        let hit;
        while ((hit = taken.find((r) => r.owner !== f
          && left < r.right && left + w > r.left && top < r.bottom + GAP && top + h + GAP > r.top))) {
          top = hit.top - h - GAP - 1;
        }
        return { shift, left, top };
      };
      // 한 번 옮긴 말풍선은 글이 늘 때마다 오가지 않게 그 자리를 먼저 봅니다.
      const here = place(f.shift);
      const spot = here.top >= GAP || !f.speaking ? here : SHIFTS.map(place).find((s) => s.top >= GAP) || place(0);
      f.shift = spot.shift;
      const left = spot.left;
      let top = spot.top;
      // 어디에도 자리가 없으면 끝난 말풍선은 숨기고, 말하는 중이면 맨 위에 겹쳐서라도 보입니다.
      const fits = top >= GAP;
      f.bubble.style.visibility = fits || f.speaking ? "visible" : "hidden";
      if (!fits && !f.speaking) continue;
      roomy &&= fits;
      top = Math.max(GAP, top);
      taken.push({ left: left - GAP, top, right: left + w + GAP, bottom: top + h });
      f.bubble.style.transform = `translate(${Math.round(left)}px, ${Math.round(top)}px)`;
    }
    return roomy;
  }

  dispose() {
    this.renderer.setAnimationLoop(null);
    this.observer.disconnect();
    this.controls.dispose();
    this.links.forEach((link) => link.dispose());
    this.figures.forEach((f) => f.dispose());
    this.renderer.dispose();
  }
}

export default {
  template: `
    <div class="mado-stage">
      <canvas ref="canvas" aria-hidden="true"></canvas>
      <div ref="overlay" class="stage-overlay"></div>
      <div v-if="failed" class="stage-failed">
        <p>이 브라우저에서는 3D 화면을 그릴 수 없습니다 (WebGL 을 쓸 수 없음).</p>
        <a :href="fallback">발언 모아 보기로 열기</a>
      </div>
      <div v-show="!failed" ref="foot" class="stage-foot">
        <section v-if="board" class="stage-board" aria-label="결정 장부">
          <header><b>결정 장부</b><span>{{ board.counts }}</span><small v-if="board.more">외 {{ board.more }}건</small></header>
          <ul>
            <li v-for="item in board.items" :key="item.state + item.no + item.text" :class="'is-' + item.state" :title="item.text">
              <em>{{ item.no ? "I-" + item.no : "쟁점" }}</em><span>{{ item.text }}</span>
              <small v-if="item.state !== 'open'">{{ item.state === "new" ? "새 쟁점" : "닫힘" }}</small>
            </li>
          </ul>
        </section>
        <p class="stage-hint">에이전트를 누르면 발언 전문이 열립니다 · 끌면 시점 회전, 빈 곳을 두 번 누르면 처음 시점</p>
      </div>
    </div>`,
  props: { view: Object, fallback: String },
  data: () => ({ failed: false, board: null }),
  mounted() {
    try {
      const { canvas, overlay, foot } = this.$refs;
      this.stage = new Stage(this.$el, canvas, overlay, foot, (key) => this.$emit("pick", key));
    } catch (e) {
      console.warn("3D stage is not available:", e);
      this.failed = true;
      return;
    }
    this.show(this.view);
  },
  beforeUnmount() {
    this.stage?.dispose();
  },
  methods: {
    show(view) {
      this.board = view.board;
      this.stage?.show(view);
    },
  },
};
