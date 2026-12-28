// 3D 토론장의 장난감 로봇을 홍보영상에 세웁니다. 로봇은 앱의 app/ui/stage/stage.js 를 그대로 불러 씁니다
// (render.py 가 내보내기 구문만 덧붙여 줍니다). 자세는 시간의 함수로 직접 정해, 어느 시점이든 같은 그림이 나옵니다.
import { THREE } from "nicegui-scene";
import { ARM_DOWN, ARM_UP, Kit, PROPS, Robot, gloss, mesh, roundBox, solid } from "/vendor/stage.js";
import { H, W, clamp, lerp } from "./engine.js";

export const SKIN = { orch: "#6366f1", arch: "#10b981", code: "#8b5cf6", crit: "#ff8f00", diag: "#0097a7" };

const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "high-performance" });
renderer.setPixelRatio(1);
renderer.setSize(W, H, false);
renderer.setClearColor(0, 0);
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(26, W / H, 0.5, 300);
scene.add(new THREE.HemisphereLight("#ffffff", "#aab4c8", 2.2));
const sun = new THREE.DirectionalLight("#ffffff", 1.7);
sun.position.set(4, 10, 7);
sun.castShadow = true;
sun.shadow.mapSize.set(2048, 2048);
sun.shadow.radius = 6;
Object.assign(sun.shadow.camera, { left: -9, right: 9, top: 9, bottom: -9 });
scene.add(sun, sun.target);
const ground = new THREE.Mesh(new THREE.PlaneGeometry(80, 80), new THREE.ShadowMaterial({ opacity: 0.2 }));
ground.rotation.x = -Math.PI / 2;
ground.receiveShadow = true;
scene.add(ground);

const kit = new Kit();
const cast = Object.fromEntries(Object.entries(SKIN).map(([key, color]) => {
  const robot = new Robot(kit, scene);
  // 바깥 묶음이 자리와 크기를, 로봇의 root 가 동작을 맡습니다.
  const stand = new THREE.Group();
  scene.add(stand);
  stand.add(robot.root);
  robot.skin.color.set(color);
  return [key, { robot, stand }];
}));

// 토이 블록과 상자. 한 번 만들어 두고 장면마다 자리만 바꿉니다.
const things = {};
function thing(name, build) {
  if (!things[name]) { things[name] = build(); scene.add(things[name]); }
  things[name].visible = true;
  return things[name];
}

export function begin() {
  for (const { stand } of Object.values(cast)) stand.visible = false;
  for (const g of Object.values(things)) g.visible = false;
}

export function view({ pos = [0, 2.2, 12], look = [0, 1, 0], fov = 26, shift = [0, 0], shade = 0.2 }) {
  camera.fov = fov;
  camera.position.set(...pos);
  camera.lookAt(...look);
  camera.setViewOffset(W, H, -shift[0], -shift[1], W, H);
  camera.updateProjectionMatrix();
  camera.updateMatrixWorld();
  sun.target.position.set(look[0], 0, look[2]);
  sun.position.set(look[0] + 4, 10, look[2] + 7);
  ground.material.opacity = shade;
}

// 로봇 하나를 그 순간의 자세로 놓습니다. t 는 눈 깜박임과 숨쉬기에 씁니다. much 는 mood 의 동작을 얼마나 할지(0~1)로,
// 서서히 올리고 내리면 동작이 바뀔 때 자세가 튀지 않습니다.
export function robot(key, o = {}) {
  const { x = 0, y = 0, z = 0, face = 0, scale = 1, squash = 0, t = 0, mood = "idle", raise = 0, hand = 1, both = false, nod = 0, turn = 0, roll = 0, asleep = false, much = 1 } = o;
  const { robot: r, stand } = cast[key];
  const phase = key.charCodeAt(0) * 0.7 + key.charCodeAt(1);
  const s = t + phase;
  const moods = {
    idle: { lift: 0.012 * Math.sin(s * 2), turn: 0.06 * Math.sin(s * 0.7) },
    talk: { lift: 0.03 * Math.abs(Math.sin(s * 3)), nod: 0.08 * Math.sin(s * 4.1), turn: 0.09 * Math.sin(s * 1.3), talk: Math.sin(s * 2.6) },
    walk: { lift: 0.06 * Math.abs(Math.sin(s * 11)), roll: 0.06 * Math.sin(s * 11), stride: 0.95 * Math.sin(s * 11) },
    cheer: { lift: 0.26 * Math.abs(Math.sin(s * 5.2)), roll: 0.05 * Math.sin(s * 5.2) },
  };
  const pose = asleep ? {} : { ...moods[mood] };
  if (much < 1) for (const key of new Set([...Object.keys(moods.idle), ...Object.keys(pose)])) pose[key] = lerp(moods.idle[key] || 0, pose[key] || 0, much);
  stand.visible = true;
  stand.position.set(x, y, z);
  stand.rotation.y = face;
  stand.scale.set(scale * (1 + squash * 0.6), scale * (1 - squash), scale * (1 + squash * 0.6));
  r.root.position.y = pose.lift || 0;
  r.root.rotation.z = (pose.roll || 0) + roll;
  r.head.rotation.set((pose.nod || 0) + nod + (asleep ? 0.42 : 0), (pose.turn || 0) + turn, 0);
  for (const arm of r.arms) {
    const up = both || arm.side === hand ? raise : 0;
    const wave = up > 0.6 ? 0.22 * Math.sin(s * 9) * up : 0;
    arm.rotation.set(-0.15 + arm.side * (pose.stride || 0) * 0.6 - 0.35 * Math.max(0, arm.side * (pose.talk || 0)), 0, arm.side * (ARM_DOWN + (ARM_UP - ARM_DOWN) * up - wave));
  }
  for (const leg of r.legs) leg.rotation.x = -leg.side * (pose.stride || 0) * 0.6;
  const open = mood === "talk" && !asleep ? much * (0.55 + 0.45 * Math.sin(s * 15) * Math.sin(s * 6.1)) : mood === "cheer" ? 0.9 : 0;
  r.mouth.visible = open > 0.12;
  r.smile.visible = !r.mouth.visible;
  r.mouth.scale.y = Math.max(0.12, open);
  r.eyes.scale.y = asleep || s % 3.7 < 0.13 ? 0.1 : 1;
}

// 로봇이 쓰는 도구 (3D 토론장과 같은 물체).
export function prop(kind, o) {
  const g = thing("prop-" + kind, () => { const made = new THREE.Group(); PROPS[kind](made); made.traverse((m) => { m.castShadow = true; }); return made; });
  g.position.set(o.x, o.y, o.z ?? 0);
  g.rotation.set(0, o.turn ?? 0, 0);
  g.scale.setScalar(o.scale ?? 1);
}

export function block(id, o) {
  const { size = [1, 1, 1], color = "#6366f1", radius = 0.12, x = 0, y = 0, z = 0, turn = 0, tilt = 0, roll = 0, scale = 1, glow = 0, alpha = 1 } = o;
  const g = thing("block-" + id, () => {
    const m = mesh(new THREE.Group(), roundBox(...size, radius), gloss({ color }), 0, 0, 0);
    m.castShadow = m.receiveShadow = true;
    return m.parent;
  });
  const { material } = g.children[0];
  material.color.set(color);
  material.emissive.set(color);
  material.emissiveIntensity = glow;
  material.transparent = alpha < 1;
  material.opacity = alpha;
  g.position.set(x, y, z);
  g.rotation.set(tilt, turn, roll);
  g.scale.setScalar(Math.max(0.0001, scale));
}

// 위가 열린 상자와 뚜껑. lid 는 0(열림)에서 1(닫힘)까지.
export function crate({ x = 0, y = 0, z = 0, turn = 0, lid = 0, scale = 1, color = "#6366f1" }) {
  const g = thing("crate", () => {
    const made = new THREE.Group(), skin = gloss({ color, side: THREE.DoubleSide }), inside = solid("#312e81");
    const part = (w, h, d, px, py, pz, m = skin) => { const p = mesh(made, roundBox(w, h, d, 0.05), m, px, py, pz); p.castShadow = p.receiveShadow = true; return p; };
    part(3.2, 0.14, 2.2, 0, 0.07, 0, inside);
    part(3.2, 1.5, 0.14, 0, 0.75, 1.03);
    part(3.2, 1.5, 0.14, 0, 0.75, -1.03);
    part(0.14, 1.5, 2.2, -1.53, 0.75, 0);
    part(0.14, 1.5, 2.2, 1.53, 0.75, 0);
    const hinge = new THREE.Group();
    hinge.position.set(0, 1.55, -1.1);
    made.add(hinge);
    const top = mesh(hinge, roundBox(3.36, 0.16, 2.36, 0.07), gloss({ color: "#818cf8" }), 0, 0, 1.1);
    top.castShadow = true;
    made.userData.hinge = hinge;
    return made;
  });
  g.position.set(x, y, z);
  g.rotation.y = turn;
  g.scale.setScalar(Math.max(0.0001, scale));
  g.userData.hinge.rotation.x = -(1 - clamp(lid)) * 2.7;
}

export function draw(ctx) {
  renderer.render(scene, camera);
  ctx.drawImage(renderer.domElement, 0, 0, W, H);
}

const probe = new THREE.Vector3();
export function project(x, y, z = 0) {
  probe.set(x, y, z).project(camera);
  return [(probe.x * 0.5 + 0.5) * W, (0.5 - probe.y * 0.5) * H];
}
export const gpu = () => {
  const gl = renderer.getContext(), d = gl.getExtension("WEBGL_debug_renderer_info");
  return d ? gl.getParameter(d.UNMASKED_RENDERER_WEBGL) : "unknown";
};
