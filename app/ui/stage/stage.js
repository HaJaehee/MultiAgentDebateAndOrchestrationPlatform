// 3D 토론장 (three.js).
//
// 서버가 보내는 장면(app/ui/stage/state.py 의 `StageState.view()`)을 목표로 삼아 움직여 가기만 합니다. 누가 말하는지,
// 말풍선에 무엇을 적을지, 자리가 어디인지는 모두 서버가 정합니다. 장면은 이벤트가 아니라 지금 상태라서, 밀린 장면이
// 있어도 마지막 것만 따라가면 됩니다.
//
// three.js 는 따로 싣지 않고 NiceGUI 의 `ui.scene` 묶음(nicegui-scene)을 씁니다. 폐쇄망에서도 받을 것이 없습니다.
// 이름표와 말풍선은 캔버스 위에 얹은 HTML 입니다. 한글이 또렷하고, 이름표는 버튼이라 키보드로도 고를 수 있습니다.
// 에이전트는 장난감 로봇이고, 모양과 동작을 모두 여기서 만듭니다. 따로 읽는 모델 파일은 없습니다.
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
// 두 줄짜리 이름표(그래프 무대)와 머리 사이의 간격(px).
const TAG_GAP = 4;
// 그래프 무대에서 맨 뒷사람의 머리 위로 비워 두는 높이(px): 이름표와 말풍선 한 줄.
const HEADROOM = 150;
// 말풍선에 보이는 줄 수. 여럿이 함께 말해 자리가 모자라면 한 줄까지 줄입니다.
const LINES = 3;
// 위로 올릴 자리가 없는 말풍선을 옆으로 옮겨 보는 거리(px). 가까운 곳부터 봅니다.
const SHIFTS = [0, -70, 70, -140, 140, -210, 210, -280, 280];

// 자문은 굵은 선, 인용은 가는 선. 같은 두 사람을 잇더라도 겹치지 않게 높이를 달리합니다. rise 는 멀리 잇는 선의 가운데를
// 드는 정도입니다: 인용 선이 사이에 앉은 사람의 이름표보다 위로 지나가면서, 자문 선이 얼굴에 닿지 않는 값입니다.
const LINKS = {
  consult: { color: "#38bdf8", radius: 0.035, height: 1.3, rise: 0.05 },
  cite: { color: "#94a3b8", radius: 0.016, height: 0.85, rise: 0.1 },
};
// 자문과 인용의 표시(`자문`, `S14`)를 놓아 보는 자리. 선의 가운데(0.5)부터 양쪽 끝으로 번갈아 보고, 선 위에 빈 곳이
// 없으면 위아래로 이만큼(px)씩 떨어져서 다시 봅니다.
const LINK_SPOTS = [0.5, ...Array.from({ length: 10 }, (_, i) => 0.04 * (i + 1)).flatMap((d) => [0.5 - d, 0.5 + d])];
const LINK_SHIFTS = [0, -14, 14, -28, 28, -42, 42, -56, 56];

// 그래프 무대: 발판의 크기, 상태마다의 테두리 색과 선의 색. 실행 중인 것만 빛과 같은 색을 씁니다.
const PAD = 0.8;
const PADS = { idle: "#475569", running: "#fbbf24", done: "#34d399", error: "#f87171" };
const PATHS = { idle: ["#64748b", 0.3], taken: ["#a5b4fc", 0.75], active: ["#fbbf24", 1] };
// 걷는 속도(초당 거리)와 걸리는 시간의 한계(초). 멀리 가더라도 말을 시작하고 곧 도착하게 합니다.
const WALK_SPEED = 3;
const WALK_TIME = [0.4, 1.2];

// 로봇의 관절: 목의 높이, 어깨와 다리의 자리. 팔은 어깨에서 ARM 만큼 뻗습니다.
const NECK = 1.06;
const SHOULDER = [0.34, 0.93];
const HIP = [0.16, 0.54];
const ARM = 0.385;
// 팔의 각도(라디안): 내려놓았을 때와 들었을 때. ARM_UP 은 짧은 팔의 손이 귀에 닿지 않는 가장 높은 각도라, 흔들 때는 그 아래로 내렸다 올립니다.
const ARM_DOWN = 0.46;
const ARM_UP = 2.42;
// 사람을 기다릴 때 손을 흔드는 시간과, 판정한 뒤 끄덕이거나 젓는 시간(초). 흔든 손은 든 채로 멈춥니다.
const WAVE_TIME = 2.4;
const GESTURE_TIME = 1.5;
// 눈을 깜박이는 간격과 감고 있는 시간(초).
const BLINK = [4.3, 0.14];

const clamp = (v, lo, hi) => Math.max(lo, Math.min(Math.max(lo, hi), v));
const still = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const noHit = () => {};
// (x, y) 를 가운데에 둔 글상자가 차지하는 자리(px). 둘레를 2px 비웁니다.
function around(x, y, { offsetWidth, offsetHeight }) {
  const w = offsetWidth / 2 + 2, h = offsetHeight / 2 + 2;
  return { x, y, left: x - w, right: x + w, top: y - h, bottom: y + h };
}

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

// 바닥에 긋는 선. 가운데가 직선에서 bend 만큼 벗어납니다 (`floor.py` 의 `curve` 와 같은 식).
function floorCurve(from, to, bend, y = 0) {
  const [x1, z1] = from, [x2, z2] = to;
  const k = (bend * 2) / (Math.hypot(x2 - x1, z2 - z1) || 1);
  return new THREE.QuadraticBezierCurve3(
    new THREE.Vector3(x1, y, z1),
    new THREE.Vector3((x1 + x2) / 2 - (z2 - z1) * k, y, (z1 + z2) / 2 + (x2 - x1) * k),
    new THREE.Vector3(x2, y, z2),
  );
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

// 모서리가 둥근 상자. 평평한 곳은 한 칸으로 두고 모서리만 잘게 나눕니다.
function roundBox(width, height, depth, radius, corner = 3) {
  const n = 2 * corner + 1;
  const g = new THREE.BoxGeometry(1, 1, 1, n, n, n);
  const { position, normal } = g.attributes;
  const core = new THREE.Vector3(), out = new THREE.Vector3();
  const bend = (t) => Math.sign(t) * Math.tan(((Math.abs(t) * n - 0.5) / corner) * (Math.PI / 4));
  for (let i = 0; i < position.count; i++) {
    out.fromBufferAttribute(position, i);
    core.set(
      Math.sign(out.x) * (width / 2 - radius), Math.sign(out.y) * (height / 2 - radius), Math.sign(out.z) * (depth / 2 - radius),
    );
    out.set(bend(out.x), bend(out.y), bend(out.z)).normalize();
    normal.setXYZ(i, out.x, out.y, out.z);
    core.addScaledVector(out, radius);
    position.setXYZ(i, core.x, core.y, core.z);
  }
  return g;
}

const ball = (x, y = x, z = x) => new THREE.SphereGeometry(1, 18, 12).scale(x, y, z);
const rod = (radius, length, sides = 20) => new THREE.CylinderGeometry(radius, radius, length, sides);

// 모양들을 하나로 합칩니다. 따로 그리면 사람이 많을 때 그리기 호출이 수백 번이 됩니다. 색은 꼭짓점에 칠합니다.
function fuse(pieces) {
  const data = { position: [], normal: [], color: [] };
  const index = [];
  for (const [geometry, color = "#ffffff"] of pieces) {
    const first = data.position.length / 3;
    const { r, g, b } = new THREE.Color(color);
    for (const i of geometry.index.array) index.push(first + i);
    for (const name of ["position", "normal"]) for (const v of geometry.attributes[name].array) data[name].push(v);
    for (let i = 0; i < geometry.attributes.position.count; i++) data.color.push(r, g, b);
    geometry.dispose();
  }
  const fused = new THREE.BufferGeometry().setIndex(index);
  for (const [name, values] of Object.entries(data)) fused.setAttribute(name, new THREE.Float32BufferAttribute(values, 3));
  return fused;
}

const CREAM = "#fff3df", STEEL = "#9aa5b5", INK = "#161b26";

// 로봇의 부위. 원점은 저마다의 관절입니다. skin 은 에이전트의 색을 입는 곳, trim 은 누구나 같은 색인 곳입니다.
const PARTS = {
  bodySkin: () => [[roundBox(0.62, 0.52, 0.44, 0.12).translate(0, 0.79, 0)]],
  bodyTrim: () => [
    [rod(0.13, 0.1).translate(0, 1.06, 0), STEEL],
    [ball(0.095).translate(-SHOULDER[0], SHOULDER[1], 0), STEEL],
    [ball(0.095).translate(SHOULDER[0], SHOULDER[1], 0), STEEL],
    [rod(0.115, 0.03, 36).rotateX(Math.PI / 2).translate(0, 0.82, 0.225), CREAM],
    [ball(0.06, 0.06, 0.03).translate(0, 0.82, 0.24), "#ff6b6b"],
  ],
  headSkin: () => [[roundBox(0.82, 0.64, 0.62, 0.17).translate(0, 1.4 - NECK, 0)]],
  headTrim: () => [
    [roundBox(0.64, 0.42, 0.08, 0.039).translate(0, 1.39 - NECK, 0.295), CREAM],
    ...[-1, 1].flatMap((s) => [
      [rod(0.1, 0.1, 6).rotateZ(Math.PI / 2).translate(s * 0.44, 1.4 - NECK, 0), CREAM],
      [ball(0.042, 0.026, 0.012).translate(s * 0.235, 1.315 - NECK, 0.332), "#ff9e9e"],
    ]),
    [rod(0.022, 0.16, 12).translate(0, 1.79 - NECK, 0), STEEL],
    [ball(0.075).translate(0, 1.89 - NECK, 0), "#ffcf4a"],
  ],
  eyes: () => [-1, 1].flatMap((s) => [
    [ball(0.062, 0.075, 0.03).translate(s * 0.15, 0, 0), INK],
    [new THREE.SphereGeometry(0.018, 10, 8).translate(s * 0.15 + 0.02, 0.03, 0.022), "#ffffff"],
  ]),
  smile: () => [[new THREE.TubeGeometry(new THREE.QuadraticBezierCurve3(
    new THREE.Vector3(-0.055, 0.014, 0), new THREE.Vector3(0, -0.036, 0.006), new THREE.Vector3(0.055, 0.014, 0),
  ), 10, 0.012, 6), INK]],
  mouth: () => [[ball(0.052, 0.045, 0.014), INK]],
  arm: () => [[new THREE.CapsuleGeometry(0.075, 0.18, 5, 16).translate(0, -0.165, 0), CREAM]],
  hand: () => [[new THREE.TorusGeometry(0.085, 0.036, 10, 18, Math.PI * 1.5).rotateZ(-Math.PI / 4).translate(0, -ARM, 0)]],
  legTrim: () => [[rod(0.085, 0.36).translate(0, -0.14, 0), CREAM]],
  legSkin: () => [[roundBox(0.27, 0.24, 0.38, 0.09).translate(0, 0.13 - HIP[1], 0.03)]],
};

// 장난감처럼 반들거리는 재질. 주변이 비치는 효과는 그래픽 카드가 없으면 그리는 시간이 두 배가 되어 쓰지 않고, 대신 색을 밝힙니다.
const SHEEN = 1.5;
function gloss(look) {
  return new THREE.MeshPhysicalMaterial({ roughness: 0.38, clearcoat: 1, clearcoatRoughness: 0.25, ...look });
}

// 로봇들이 함께 쓰는 것: 부위의 모양과, 누구나 같은 색인 재질.
class Kit {
  constructor() {
    this.parts = Object.fromEntries(Object.entries(PARTS).map(([name, pieces]) => [name, fuse(pieces())]));
    this.trim = gloss({ vertexColors: true, color: new THREE.Color().setScalar(SHEEN) });
  }

  dispose() {
    Object.values(this.parts).forEach((g) => g.dispose());
    this.trim.dispose();
  }
}

// 자세를 이루는 값(라디안, 장면의 단위). 동작은 이 가운데 달라지는 것만 냅니다.
const REST = { lift: 0, roll: 0, nod: 0, turn: 0, stride: 0, raise: ARM_DOWN, talk: 0 };
// 동작마다 시작한 뒤 t 초에 취할 자세. live 는 토론이 움직이는 동안 1 입니다: 쉴 때는 가만히 섭니다.
const MOTIONS = {
  idle: (t, live) => ({ lift: 0.006 * live * Math.sin(t * 2), turn: 0.05 * live * Math.sin(t * 0.7) }),
  talk: (t) => ({ lift: 0.02 * Math.abs(Math.sin(t * 3)), nod: 0.07 * Math.sin(t * 4.1), turn: 0.09 * Math.sin(t * 1.3), talk: Math.sin(t * 2.6) }),
  walk: (t) => ({ lift: 0.05 * Math.abs(Math.sin(t * 13)), roll: 0.06 * Math.sin(t * 13), stride: 0.95 * Math.sin(t * 13) }),
  wave: (t) => ({ raise: ARM_UP - (t < WAVE_TIME ? 0.3 * (1 - Math.cos(t * 9)) : 0), roll: 0.04 }),
  yes: (t) => ({ nod: 0.42 * Math.max(0, Math.sin((t / GESTURE_TIME) * Math.PI * 4)) }),
  no: (t) => ({ turn: 0.75 * Math.sin((t / GESTURE_TIME) * Math.PI * 4) }),
};

// 장난감 로봇 하나. 자세 사이는 부드럽게 이어 갑니다.
class Robot {
  constructor(kit, parent) {
    this.skin = gloss({ color: DEFAULT_COLOR });
    this.root = new THREE.Group();
    parent.add(this.root);
    const part = (group, name, material = kit.trim) => {
      const m = mesh(group, kit.parts[name], material, 0, 0, 0);
      m.castShadow = true;
      m.raycast = noHit;
      return m;
    };
    const joint = (x, y) => {
      const group = new THREE.Group();
      group.position.set(x, y, 0);
      this.root.add(group);
      return group;
    };
    part(this.root, "bodySkin", this.skin);
    part(this.root, "bodyTrim");
    this.head = joint(0, NECK);
    part(this.head, "headSkin", this.skin);
    part(this.head, "headTrim");
    this.eyes = part(this.head, "eyes");
    this.eyes.position.set(0, 1.42 - NECK, 0.335);
    this.smile = part(this.head, "smile");
    this.smile.position.set(0, 1.318 - NECK, 0.342);
    this.mouth = part(this.head, "mouth");
    this.mouth.position.set(0, 1.312 - NECK, 0.336);
    [this.arms, this.legs] = [SHOULDER, HIP].map(([x, y]) => [-1, 1].map((side) => Object.assign(joint(side * x, y), { side })));
    for (const arm of this.arms) {
      part(arm, "arm");
      part(arm, "hand", this.skin);
    }
    for (const leg of this.legs) {
      part(leg, "legTrim");
      part(leg, "legSkin", this.skin);
    }
    this.pose = { ...REST };
    this.hand = -1;
    this.open = 0;
    this.time = 0;
  }

  // 동작의 처음부터 지난 시간이 정해진 길이를 넘었는지.
  past(seconds) {
    return this.time >= seconds;
  }

  // 움직임을 줄이는 설정(calm)에서는 동작 대신 자세만 바꿉니다: 든 손과 벌린 입.
  step(dt, name, { calm, live, talking, blink, near }) {
    if (name !== this.doing) this.time = 0;
    // 옆을 보고 섰을 때 머리에 가리지 않게, 카메라에 가까운 쪽 손을 듭니다. 들고 있는 동안에는 바꾸지 않습니다.
    if (name === "wave" && this.doing !== "wave") this.hand = near;
    this.doing = name;
    this.time += dt;
    const want = { ...REST, ...(calm ? name === "wave" && MOTIONS.wave(WAVE_TIME) : MOTIONS[name](this.time, live ? 1 : 0)) };
    const k = calm ? 1 : 1 - Math.exp(-dt * 16);
    const { pose } = this;
    for (const key of Object.keys(REST)) pose[key] += (want[key] - pose[key]) * k;

    this.root.position.y = pose.lift;
    this.root.rotation.z = pose.roll;
    this.head.rotation.set(pose.nod, pose.turn, 0);
    for (const arm of this.arms) {
      const raise = arm.side === this.hand ? pose.raise : ARM_DOWN;
      arm.rotation.set(-0.15 + arm.side * pose.stride * 0.6 - 0.35 * Math.max(0, arm.side * pose.talk), 0, arm.side * raise);
    }
    for (const leg of this.legs) leg.rotation.x = -leg.side * pose.stride * 0.6;

    const t = this.time;
    const open = !talking ? 0 : calm ? 0.7 : 0.55 + 0.45 * Math.sin(t * 15) * Math.sin(t * 6.1);
    this.open += (open - this.open) * (calm ? 1 : 1 - Math.exp(-dt * 25));
    this.mouth.visible = this.open > 0.12;
    this.smile.visible = !this.mouth.visible;
    this.mouth.scale.y = Math.max(0.12, this.open);
    this.eyes.scale.y = blink ? 0.1 : 1;
  }

  dispose() {
    this.root.removeFromParent();
    this.skin.dispose();
  }
}

// 에이전트 하나: 로봇, 쓰는 도구, 바닥의 고리, 말할 때 켜지는 빛기둥, 이름표, 말풍선.
class Figure {
  constructor(actor, scene, overlay, kit, pick) {
    this.key = actor.key;
    this.lit = 0;
    this.phase = Math.random() * BLINK[0];
    this.shift = 0;
    this.home = new THREE.Vector3(actor.x, 0, actor.z);
    this.look = new THREE.Vector3();

    this.group = new THREE.Group();
    this.group.position.copy(this.home);
    this.group.userData.key = actor.key;
    this.group.rotation.y = this.heading(actor.look[0] - actor.x, actor.look[1] - actor.z);
    scene.add(this.group);
    this.robot = new Robot(kit, this.group);
    this.skin = this.robot.skin;
    // 클릭은 보이지 않는 상자가 받습니다. 손과 머리 사이의 틈을 눌러도 골라집니다.
    mesh(this.group, new THREE.BoxGeometry(1.2, 1.95, 0.8), solid("#000000"), 0, 0.97, 0).visible = false;
    this.prop = new THREE.Group();
    this.prop.position.set(0.78, 1.05, 0.7);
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
    this.spot = element("small", "", this.tag);
    // 인용 선이 이름표를 지나는 부분. 이름표의 글보다 위에 그립니다 (Stage.crossTags).
    this.tag.insertAdjacentHTML("beforeend", "<svg></svg>");
    this.wire = this.tag.lastElementChild;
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
    this.look.set(actor.look[0], 0, actor.look[1]);
    if (this.home.x !== actor.x || this.home.z !== actor.z) this.leave(actor);
    this.hold(actor.tool);
    this.skin.color.set(color).multiplyScalar(SHEEN);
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
  }

  // 지금 할 동작. 판정한 뒤의 끄덕임은 걸어서 도착한 다음에 합니다.
  motion() {
    if (this.route) return "walk";
    if (this.waiting) return "wave";
    return this.gesture || (this.speaking ? "talk" : "idle");
  }

  // 동작이 끝나기 전에 그리기를 쉬지 않게 합니다.
  get moving() {
    const waving = this.waiting && !(this.robot.doing === "wave" && this.robot.past(WAVE_TIME));
    return Boolean(this.route || this.gesture || waving);
  }

  // 서 있는 발판의 이름과 상태를 이름표 둘째 줄에 적습니다. 발판이 없으면 한 줄입니다.
  stand(pad) {
    this.spot.hidden = !pad;
    this.spot.textContent = pad ? [pad.label, pad.note].filter(Boolean).join(" · ") : "";
    this.spot.className = pad ? `is-${pad.state}` : "";
    this.measure();
  }

  heading(x, z) {
    return Math.atan2(x, z);
  }

  // 새 자리로 걷기 시작합니다. 멀리 갈 때는 사이에 선 사람을 피해 카메라 쪽으로 돌아갑니다.
  leave(to) {
    const at = this.group.position;
    this.home.set(to.x, 0, to.z);
    const distance = at.distanceTo(this.home);
    const around = distance > 3.2 ? Math.sign(to.x - at.x || 1) * 0.9 : 0;
    this.route = floorCurve([at.x, at.z], [to.x, to.z], around);
    this.walkTime = clamp(distance / WALK_SPEED, ...WALK_TIME);
    this.walked = 0;
  }

  // 걷는 동안에는 가는 쪽을, 도착하면 볼 곳을 향해 돌아섭니다.
  walk(dt, calm) {
    const at = this.group.position;
    this.walked = calm ? 1 : this.walked + dt / (this.walkTime || 1);
    if (this.route && this.walked >= 1) {
      this.route = null;
      at.copy(this.home);
    }
    if (this.route) at.copy(this.route.getPoint(this.walked));
    const toward = this.route ? this.route.getTangent(this.walked) : this.look.clone().sub(at);
    const turn = this.heading(toward.x, toward.z) - this.group.rotation.y;
    this.group.rotation.y += Math.atan2(Math.sin(turn), Math.cos(turn)) * (calm ? 1 : 1 - Math.exp(-dt * 10));
  }

  // 배치할 때마다 재면 브라우저가 매 프레임 레이아웃을 다시 계산하므로, 글이나 줄 수가 바뀔 때만 잽니다.
  measure() {
    this.text.classList.toggle("is-cut", this.words.offsetHeight > this.text.clientHeight);
    this.tagWidth = this.tag.offsetWidth;
    this.tagHeight = this.tag.offsetHeight;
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

  step(dt, time, calm, live) {
    const k = calm ? 1 : 1 - Math.exp(-dt * 7);
    this.walk(dt, calm);
    this.prop.scale.setScalar(Math.max(0.001, this.prop.scale.x + (this.propSize - this.prop.scale.x) * k));
    this.prop.visible = this.prop.scale.x > 0.02;
    if (this.propTurns && !calm) this.prop.rotation.y = Math.sin(time * 2.2) * 0.7;
    this.lit += ((this.speaking ? 1 : 0) - this.lit) * k;
    this.skin.emissiveIntensity = 0.18 * this.lit;
    this.ring.material.opacity = Math.max(0.3 + 0.7 * this.lit, this.selected ? 1 : 0);
    this.pool.material.opacity = 0.5 * this.lit;
    this.beam.material.opacity = 0.22 * this.lit;
    this.beam.visible = this.pool.visible = this.lit > 0.01;
    // 끄덕이다가 걷기 시작했으면 도착해서 되풀이하지 않습니다.
    if (calm || (this.route && this.robot.doing === this.gesture)) this.gesture = "";
    this.robot.step(dt, this.motion(), {
      calm, live, talking: this.speaking && !this.waiting, near: Math.sin(this.group.rotation.y) < -0.5 ? 1 : -1,
      blink: live && !calm && (time + this.phase) % BLINK[0] < BLINK[1],
    });
    if (this.gesture && this.robot.doing === this.gesture && this.robot.past(GESTURE_TIME)) this.gesture = "";
  }

  dispose() {
    this.robot.dispose();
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
    this.kind = link.kind;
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
    // 비켜 갈 자리가 없을 때 이름표나 말풍선의 위가 아니라 뒤에 놓이게 합니다.
    overlay.prepend(this.label);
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
    middle.y += start.distanceTo(end) * this.style.rise;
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

// 그래프의 노드 하나: 바닥의 발판과 그 이름, 상태.
class Pad {
  constructor(pad, parent, overlay) {
    this.at = new THREE.Vector3(pad.x, 0, pad.z);
    this.group = new THREE.Group();
    this.group.position.copy(this.at);
    parent.add(this.group);
    this.disc = mesh(this.group, new THREE.CircleGeometry(PAD, 48), solid("#1e293b"), 0, 0.006, 0);
    this.disc.receiveShadow = true;
    this.edge = mesh(this.group, new THREE.RingGeometry(PAD, PAD + 0.07, 64), glow(PADS.idle), 0, 0.01, 0);
    this.disc.rotation.x = this.edge.rotation.x = -Math.PI / 2;
    this.tag = element("div", "stage-pad", overlay);
    this.name = element("span", "", this.tag);
    this.note = element("em", "", this.tag);
  }

  update(pad) {
    this.running = pad.state === "running";
    this.disc.material.color.set("#1e293b").lerp(new THREE.Color(pad.color || "#64748b"), pad.state === "idle" ? 0.12 : 0.35);
    this.edge.material.color.set(PADS[pad.state]);
    this.tag.className = `stage-pad is-${pad.state}`;
    this.name.textContent = pad.label;
    this.note.textContent = pad.note;
    this.note.hidden = !pad.note;
  }

  step(time, calm) {
    const beat = this.running && !calm ? 0.5 + 0.5 * Math.sin(time * 4) : 1;
    this.edge.material.opacity = 0.55 + 0.45 * beat;
    this.edge.scale.setScalar(this.running ? 1.04 + 0.05 * beat : 1);
  }
}

// 두 발판을 잇는 선. 지금 실행 중인 노드로 들어간 선에는 빛이 흐릅니다. 판정에서 나가는 선에는 예·아니오를 적습니다.
class Path {
  constructor(edge, parent, overlay) {
    const whole = floorCurve(edge.from, edge.to, edge.bend, 0.03);
    const inside = whole.getPoints(80).filter((p) => p.distanceTo(whole.v0) > PAD + 0.12 && p.distanceTo(whole.v2) > PAD + 0.34);
    this.curve = new THREE.CatmullRomCurve3(inside);
    this.paint = glow("#ffffff");
    this.group = new THREE.Group();
    parent.add(this.group);
    mesh(this.group, new THREE.TubeGeometry(this.curve, 40, 0.035, 6), this.paint, 0, 0, 0);
    const tip = this.curve.getPoint(1), along = this.curve.getTangent(1);
    const arrow = mesh(this.group, new THREE.ConeGeometry(0.13, 0.3, 12), this.paint, tip.x + along.x * 0.12, tip.y, tip.z + along.z * 0.12);
    arrow.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), along);
    this.pulse = mesh(this.group, new THREE.SphereGeometry(0.1, 16, 12), glow("#fef3c7"), 0, 0, 0);
    this.tag = edge.label ? element("div", "stage-branch", overlay) : null;
    if (this.tag) this.tag.textContent = edge.label;
  }

  update(edge) {
    this.flows = edge.state === "active";
    const [color, opacity] = PATHS[edge.state];
    this.paint.color.set(color);
    this.paint.opacity = opacity;
    if (this.tag) this.tag.className = `stage-branch is-${edge.state}`;
  }

  step(time, calm) {
    this.pulse.material.opacity = this.flows && !calm ? 1 : 0;
    if (this.flows) this.pulse.position.copy(this.curve.getPoint((time * 0.8) % 1));
  }
}

// 그래프 무대의 바닥. 그래프가 바뀌면 통째로 새로 만들고, 상태만 바뀌면 색과 글만 바꿉니다.
class Ground {
  constructor(floor, scene, overlay) {
    this.group = new THREE.Group();
    scene.add(this.group);
    this.pads = floor.pads.map((pad) => new Pad(pad, this.group, overlay));
    this.paths = floor.edges.map((edge) => new Path(edge, this.group, overlay));
  }

  update(floor) {
    this.pads.forEach((pad, i) => pad.update(floor.pads[i]));
    this.paths.forEach((path, i) => path.update(floor.edges[i]));
    this.busy = this.pads.some((pad) => pad.running);
  }

  step(time, calm) {
    for (const part of [...this.pads, ...this.paths]) part.step(time, calm);
  }

  dispose() {
    dispose(this.group);
    for (const part of [...this.pads, ...this.paths]) part.tag?.remove();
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
    this.camera = new THREE.PerspectiveCamera(26, 1, 0.5, 300);
    this.scene.add(new THREE.HemisphereLight("#dbe4ff", "#1e293b", 1.5));
    this.sun = new THREE.DirectionalLight("#ffffff", 1.6);
    this.sun.castShadow = true;
    this.sun.shadow.mapSize.set(1024, 1024);
    this.scene.add(this.sun, this.sun.target);
    this.floor = mesh(this.scene, new THREE.CircleGeometry(1, 96), solid("#131d33"), 0, 0, 0);
    this.floor.rotation.x = -Math.PI / 2;
    this.floor.receiveShadow = true;

    this.kit = new Kit();

    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = true;
    this.controls.screenSpacePanning = false;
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
    this.lay(view.floor);
    const keys = new Set(view.actors.map((a) => a.key));
    for (const [key, figure] of this.figures) {
      if (!keys.has(key)) { figure.dispose(); this.figures.delete(key); }
    }
    for (const actor of view.actors) {
      let figure = this.figures.get(actor.key);
      if (!figure) {
        figure = new Figure(actor, this.scene, this.overlay, this.kit, this.pick);
        this.figures.set(actor.key, figure);
      }
      figure.update(actor, actor.key === view.selected);
      figure.stand(view.floor?.pads.find((pad) => pad.x === actor.x && pad.z === actor.z));
    }
    // 누가 서 있는 발판의 이름은 그 사람의 이름표에 있습니다.
    this.ground?.pads.forEach((pad) => { pad.tag.hidden = view.actors.some((a) => a.x === pad.at.x && a.z === pad.at.z); });
    // 새 판정이 나오면 판정한 사람이 끄덕이거나 젓습니다. 화면을 열었을 때 이미 나와 있던 판정에는 하지 않습니다.
    const verdict = view.floor?.verdict;
    if (verdict && verdict.step > this.judged) {
      const judge = this.figures.get(verdict.by);
      if (judge) judge.gesture = verdict.port === "yes" ? "yes" : "no";
    }
    this.judged = verdict ? verdict.step : 0;
    this.connect(view.links);
    // 발판 사이를 걷는 것만으로는 바닥과 카메라가 달라지지 않습니다.
    const spots = [...new Set([...(view.floor?.pads || []), ...view.actors].map((s) => `${s.x},${s.z}`))].sort();
    if (spots.join(" ") !== this.spots?.join(" ")) {
      this.spots = spots;
      this.arrange();
    }
    // 글이 늘어난 말풍선을 다음 프레임까지 두면 그동안 옆 말풍선을 덮습니다.
    if (this.width) this.placeLabels();
    this.wake();
  }

  // 그래프 무대를 깔거나 걷습니다. 넓은 그래프는 다 보이게 물러나면 작아지므로, 다가가서 옮겨 볼 수 있게 합니다.
  lay(floor) {
    const shape = floor ? JSON.stringify([floor.pads.map((p) => [p.id, p.x, p.z]), floor.edges.map((e) => [e.id, e.from, e.to])]) : "";
    if (shape !== this.shape) {
      this.shape = shape;
      this.ground?.dispose();
      this.ground = floor ? new Ground(floor, this.scene, this.overlay) : null;
      this.controls.enablePan = Boolean(floor);
      this.moved = false;
    }
    this.ground?.update(floor);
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
    this.homes = this.spots.map((spot) => new THREE.Vector3(+spot.split(",")[0], 0, +spot.split(",")[1]));
    const depth = Math.min(0, ...this.homes.map((p) => p.z));
    const reach = Math.max(2.5, -depth / 2, ...this.homes.map((p) => Math.abs(p.x)));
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
    // 그래프 무대의 이름표는 머리 위에 있어 발판이 들어갈 만큼이면 됩니다.
    const tags = TAG_HEIGHT * (this.ground ? 0.6 : this.width < 700 ? 3.5 : 1.8);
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
    const points = this.homes.flatMap((p) => [
      new THREE.Vector3(p.x - 0.9, 0, p.z + 0.6), new THREE.Vector3(p.x + 0.9, 0, p.z + 0.6),
      new THREE.Vector3(p.x, HEAD_TOP, p.z),
    ]);
    points.push(...(this.ground?.paths || []).map((path) => path.curve.getPoint(0.5)));
    // 그래프 무대는 앞줄이 뒷줄을 가리지 않고 바닥의 선이 보이도록 더 위에서 봅니다.
    const direction = new THREE.Vector3(0, this.ground ? 0.55 : 0.3, 1).normalize();
    const board = this.covered();
    this.camera.clearViewOffset();
    for (let distance = 6; distance < 200; distance *= 1.03) {
      this.camera.position.copy(this.center).addScaledVector(direction, distance);
      this.camera.lookAt(this.center);
      this.camera.updateMatrixWorld();
      const seen = points.map((p) => p.clone().project(this.camera));
      if (this.ground ? this.raise(seen, board.top) : seen.every((q) => (
        Math.abs(q.x) < 0.96 && q.y > Math.max(-0.8, Math.abs(q.x) < board.half ? board.top : -1) && q.y < 0.5
      ))) break;
    }
    this.controls.target.copy(this.center);
    this.controls.update();
  }

  // 넓고 깊은 그래프가 작아지지 않게, 그림을 통째로 위아래로 옮겨 장부 판과 이름표 사이의 빈 곳에 맞춥니다. 들어가면 true.
  raise(seen, floor) {
    const ys = seen.map((q) => q.y);
    const low = Math.max(-0.86, floor), high = 1 - (2 * HEADROOM) / this.height;
    const bottom = Math.min(...ys), top = Math.max(...ys);
    if (seen.some((q) => Math.abs(q.x) > 0.96) || top - bottom > Math.max(0.3, high - low)) return false;
    const up = (low + high) / 2 - (bottom + top) / 2;
    this.camera.setViewOffset(this.width, this.height, 0, (up * this.height) / 2, this.width, this.height);
    return true;
  }

  wake() {
    this.awakeUntil = performance.now() + SETTLE_MS;
  }

  tick(now) {
    this.controls.update();
    const busy = this.ground?.busy || [...this.figures.values()].some((f) => f.speaking || f.moving);
    const calm = still();
    // 움직임이 끝난 뒤에도 잠시 더 그립니다. 바로 쉬면 자세가 돌아오는 도중에 멈춥니다.
    if (busy && !calm) this.wake();
    if (!this.width || now > this.awakeUntil) return;
    if (now - this.last < FRAME_MS) return;
    const dt = Math.min(0.1, (now - this.last) / 1000);
    this.last = now;
    for (const f of this.figures.values()) f.step(dt, now / 1000, calm, busy);
    for (const [id, link] of this.links) if (!link.step(dt, now / 1000, calm)) this.unlink(id);
    this.ground?.step(now / 1000, calm);
    this.renderer.render(this.scene, this.camera);
    this.placeLabels();
    this.frames = (this.frames || 0) + 1;
  }

  // 이름표는 발밑에(그래프 무대에서는 머리 위에), 말풍선은 머리 위에 둡니다. 이름표끼리 겹치면 바깥으로 밉니다.
  // 말풍선이 다른 말풍선이나 옆 사람의 얼굴과 겹치면 위로 올리고, 위에 자리가 없으면 옆으로 옮기고, 그래도 없으면
  // 말풍선의 줄 수를 줄입니다. 자문과 인용의 표시는 마지막에, 남은 자리에 놓습니다.
  placeLabels() {
    const project = (p) => {
      p.project(this.camera);
      return [((p.x + 1) / 2) * this.width, ((1 - p.y) / 2) * this.height];
    };
    const toScreen = (f, y, dz) => project(f.group.position.clone().add(new THREE.Vector3(0, y, dz)));
    const put = (tag, x, y) => { tag.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`; };
    const pinned = [];
    const pin = (tag, at) => {
      const [x, y] = project(at);
      put(tag, x, y);
      if (this.links.size) pinned.push(around(x, y, tag));
    };
    for (const pad of this.ground?.pads || []) pin(pad.tag, pad.at.clone());
    for (const path of this.ground?.paths || []) if (path.tag) pin(path.tag, path.curve.getPoint(0.45));
    const above = Boolean(this.ground);
    const taken = [];
    const talkers = [];
    const tags = [];
    for (const f of this.figures.values()) {
      const [headX, headTop] = toScreen(f, HEAD_TOP, 0);
      const chin = toScreen(f, NECK, 0)[1];
      const half = (chin - headTop) * 0.55;
      taken.push({ owner: f, left: headX - half, right: headX + half, top: headTop, bottom: chin });
      const left = clamp(headX - f.tagWidth / 2, 2, this.width - f.tagWidth - 2);
      tags.push([f, left, above ? headTop - f.tagHeight - TAG_GAP : toScreen(f, 0, 0.8)[1]]);
      if (f.hasBubble) talkers.push([f, headX, headTop]);
    }
    // 앞사람의 이름표부터 놓습니다. 위로 미는 그래프 무대에서는 아래쪽이, 아래로 미는 반원에서는 위쪽이 먼저입니다.
    tags.sort((a, b) => (above ? b[2] - a[2] : a[2] - b[2]));
    const lines = [];
    for (const [f, left, y] of tags) {
      const right = left + f.tagWidth, height = above ? f.tagHeight + 2 : TAG_HEIGHT;
      let top = y;
      let hit;
      while ((hit = lines.find((r) => left < r.right && right > r.left && top < r.bottom && top + height > r.top))) {
        top = above ? hit.top - height : hit.bottom;
      }
      const box = { owner: f, left, right, top, bottom: top + height };
      lines.push(box);
      put(f.tag, left, top);
      if (!above) continue;
      taken.push(box);
      const talker = talkers.find((t) => t[0] === f);
      if (talker) talker[2] = top;
    }
    let filled = [...taken];
    while (!this.placeBubbles(talkers, filled) && this.lines > 1) {
      this.setLines(this.lines - 1);
      filled = [...taken];
    }
    if (this.links.size) this.placeLinks(project, [...filled, ...lines, ...pinned]);
    this.crossTags(lines);
  }

  // 이름표는 캔버스보다 앞에 있어 인용 선을 가립니다. 선이 이름표를 지나는 부분만 같은 굵기와 색으로 이름표 위에 이어 그립니다.
  crossTags(tags) {
    const zoom = (this.camera.projectionMatrix.elements[5] * this.height) / 2;
    const cites = [...this.links.values()].filter((link) => link.kind === "cite").map((link) => ({
      color: link.style.color,
      opacity: link.line.material.opacity.toFixed(2),
      points: link.curve.getPoints(40).map((p) => {
        const depth = -p.clone().applyMatrix4(this.camera.matrixWorldInverse).z;
        p.project(this.camera);
        return { x: ((p.x + 1) / 2) * this.width, y: ((1 - p.y) / 2) * this.height, width: (2 * link.style.radius * zoom) / depth, seen: depth > this.camera.near };
      }),
    }));
    for (const { owner, left, right, top, bottom } of tags) {
      const drawn = cites.map(({ color, opacity, points }) => {
        const parts = points.slice(1).map((b, i) => [points[i], b]).filter(([a, b]) => a.seen && b.seen
          && Math.min(a.x, b.x) < right && Math.max(a.x, b.x) > left && Math.min(a.y, b.y) < bottom && Math.max(a.y, b.y) > top);
        if (!parts.length) return "";
        const at = ({ x, y }) => `${(x - Math.round(left)).toFixed(1)} ${(y - Math.round(top)).toFixed(1)}`;
        const path = parts.map(([a, b], i) => (i && parts[i - 1][1] === a ? `L${at(b)}` : `M${at(a)}L${at(b)}`)).join("");
        const width = parts[parts.length >> 1][0].width.toFixed(1);
        return `<path d="${path}" fill="none" stroke="${color}" stroke-width="${width}" stroke-opacity="${opacity}"/>`;
      }).join("");
      if (owner.crossed !== drawn) owner.wire.innerHTML = owner.crossed = drawn;
    }
  }

  // 자문과 인용의 표시를 선을 따라 옮겨 이름표, 말풍선, 얼굴, 장부 판, 다른 표시를 피합니다. 근처에도 빈 곳이 없으면
  // 가운데에 둡니다.
  placeLinks(project, taken) {
    const board = this.foot.querySelector(".stage-board")?.getBoundingClientRect();
    const root = this.root.getBoundingClientRect();
    if (board) taken.push({ left: board.left - root.left, right: board.right - root.left, top: board.top - root.top, bottom: board.bottom - root.top });
    const free = (b) => b.left >= 0 && b.right <= this.width && b.top >= 0 && b.bottom <= this.height
      && !taken.some((r) => b.left < r.right && b.right > r.left && b.top < r.bottom && b.bottom > r.top);
    for (const { curve, label, wanted } of this.links.values()) {
      // 사라지는 중인 표시는 그 자리에서 사라집니다. 새 표시의 자리를 막지 않습니다.
      if (!wanted) continue;
      const line = LINK_SPOTS.map((t) => project(curve.getPoint(t)));
      let spot;
      for (const dy of LINK_SHIFTS) if (!spot) spot = line.map(([x, y]) => around(x, y + dy, label)).find(free);
      spot ||= around(...line[0], label);
      taken.push(spot);
      label.style.transform = `translate(${Math.round(spot.x)}px, ${Math.round(spot.y)}px) translate(-50%, -50%)`;
    }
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
    this.ground?.dispose();
    this.renderer.setAnimationLoop(null);
    this.observer.disconnect();
    this.controls.dispose();
    this.links.forEach((link) => link.dispose());
    this.figures.forEach((f) => f.dispose());
    this.kit.dispose();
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
        <p class="stage-hint">에이전트를 누르면 발언 전문이 열립니다 · 끌면 시점 회전{{ graph ? panning : "" }}, 빈 곳을 두 번 누르면 처음 시점</p>
      </div>
    </div>`,
  props: { view: Object, fallback: String },
  data: () => ({
    failed: false, board: null, graph: false,
    panning: window.matchMedia("(pointer: coarse)").matches ? ", 두 손가락으로 끌면 이동" : ", 오른쪽 버튼으로 끌면 이동",
  }),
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
      this.graph = Boolean(view.floor);
      this.stage?.show(view);
    },
  },
};
