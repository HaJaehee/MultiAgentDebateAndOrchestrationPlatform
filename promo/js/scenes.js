// 장면들. 장면마다 draw(ctx, t) 하나이고 t 는 그 장면이 시작한 뒤의 시간(초)입니다.
// 길이·순서·전환은 맨 아래 TIMELINE 이 정합니다. 화면 속 토론은 예시 대본이고, 다운로드 코드의
// 경로 우회 취약점(../ 만 지우면 ....// 로 뚫림)을 찾아 고치는 한 이야기로 이어집니다.
import {
  C, H, MONO, W, around, box, check, chip, clamp, clipBubble, ease, fill, headline, lerp, logo, seg, shadow, speech, text, width, wire,
} from "./engine.js";
import * as R from "./robots.js";

const TAU = Math.PI * 2;
const DARK = "rgba(11,18,32,.72)";
const example = (ctx, color = "rgba(11,18,32,.5)") => text(ctx, "예시 화면", W - 60, H - 40, { size: 24, weight: 500, color, align: "right" });

function pill(ctx, str, cx, cy, k, { bg = C.coral, color = C.ink, size = 44, rot = 0 } = {}) {
  if (k <= 0) return;
  const w = width(ctx, str, size, 800) + size * 1.3, h = size * 1.75;
  around(ctx, cx, cy, { scale: ease.back(clamp(k)), rot }, () => {
    box(ctx, cx - w / 2, cy - h / 2, w, h, h / 2, bg);
    text(ctx, str, cx, cy + size * 0.35, { size, weight: 800, color, align: "center" });
  });
}

function cursor(ctx, x, y, press) {
  around(ctx, x, y, { scale: 1 - 0.16 * press }, () => {
    ctx.beginPath();
    [[0, 0], [0, 58], [14, 45], [25, 70], [37, 65], [26, 41], [45, 41]].forEach(([dx, dy], i) => (i ? ctx.lineTo(x + dx, y + dy) : ctx.moveTo(x + dx, y + dy)));
    ctx.closePath();
    ctx.fillStyle = C.white; ctx.strokeStyle = C.ink; ctx.lineWidth = 4; ctx.lineJoin = "round";
    ctx.fill(); ctx.stroke();
  });
}
// 누르는 순간 0→1→0.
const tap = (t, at) => Math.max(0, 1 - Math.abs(t - at) / 0.14);

// 위에서 떨어져 찌그러졌다 펴지는 움직임.
function drop(t, at, from = 7) {
  const k = clamp((t - at) / 0.42), after = t - at - 0.42;
  return { y: from * (1 - k * k), squash: after > 0 ? 0.3 * Math.exp(-after * 7) * Math.cos(after * 22) : 0 };
}

/* 1. 문제 --------------------------------------------------------------- */
const CODE = 'open("files/" + name.replace("../", ""))';
function problem(ctx, t) {
  fill(ctx, C.cream);
  const lift = seg(t, 2.7, 3.4, ease.inout);
  ctx.save();
  ctx.translate(0, lerp(170, 0, lift));
  const ask = seg(t, 0.25, 0.75, ease.back);
  around(ctx, 1450, 150, { scale: ask, alpha: seg(t, 0.25, 0.4) }, () => {
    box(ctx, 830, 46, 970, 212, 40, C.indigo);
    text(ctx, "이 다운로드 코드, 배포해도 될까?", 870, 118, { size: 46, weight: 700 });
    box(ctx, 862, 148, 906, 82, 20, C.card);
    text(ctx, CODE, 892, 201, { size: 34, weight: 500, color: "#fde68a", family: MONO, spacing: -0.02 });
  });
  const x = 120, y = 292, w = 1180, h = 220, k = seg(t, 1.0, 1.5, ease.back), broken = seg(t, 4.7, 5.1, ease.expo);
  const before = "../ 를 지우고 있으니 ", answer = before + "안전합니다.";
  const card = () => {
    shadow(ctx, () => box(ctx, x, y, w, h, 44, C.card));
    logo(ctx, x + 105, y + 111, 104, { fill: C.slate, dots: C.card, talk: t < 1.9 ? t : -1 });
    if (t > 1.9) text(ctx, answer.slice(0, Math.floor((t - 1.9) * 26)), x + 195, y + 130, { size: 56, weight: 700 });
  };
  // 금은 낱말 사이를 지나갑니다. 글자를 가르면 읽히지 않습니다.
  const gapAt = 195 + width(ctx, before, 56) - 6;
  const crack = [[-14, 0], [26, 52], [-3, 92], [4, 140], [-30, 172], [10, 220]].map(([dx, dy]) => [gapAt + dx, dy]);
  for (const side of k <= 0 ? [] : broken > 0 ? [-1, 1] : [0]) {
    ctx.save();
    ctx.translate(x + w / 2 + side * broken * 16, y + h / 2 + side * broken * 7);
    ctx.rotate(side * broken * 0.02);
    ctx.scale(k, k);
    ctx.translate(-x - w / 2, -y - h / 2);
    ctx.beginPath();
    if (broken > 0) {
      crack.forEach(([cx, cy], i) => (i ? ctx.lineTo(x + cx, y + cy) : ctx.moveTo(x + cx, y + cy - 90)));
      ctx.lineTo(x + gapAt + 10, y + h + 90);
      ctx.lineTo(side < 0 ? x - 200 : x + w + 200, y + h + 90);
      ctx.lineTo(side < 0 ? x - 200 : x + w + 200, y - 90);
      ctx.clip();
    }
    card();
    ctx.restore();
  }
  pill(ctx, "우회하면?", 1490, 345, (t - 5.0) / 0.45, { rot: 0.07 });
  pill(ctx, "실행해 봤나요?", 1590, 455, (t - 5.25) / 0.45, { rot: -0.05 });
  pill(ctx, "근거는?", 1420, 548, (t - 5.5) / 0.45, { rot: 0.04 });
  ctx.restore();
  headline(ctx, "AI 하나의 답,", 120, 760, t, { size: 168, color: C.ink, at: 3.0 });
  headline(ctx, "그대로 믿으시나요?", 120, 950, t, { size: 168, color: C.ink, at: 3.35 });
}

/* 2. 등장 --------------------------------------------------------------- */
const ROW = [["arch", -3.5, 0.55], ["crit", 1.75, 0.72], ["code", -1.75, 0.9], ["diag", 3.5, 1.06], ["orch", 0, 1.3]];
function lineup(ctx, t, { at = 0, cheer = 99, shift = 235 } = {}) {
  R.begin();
  R.view({ pos: [0, 2.0, 12], look: [0, 1, 0], shift: [0, shift] });
  for (const [key, x, t0] of ROW) {
    const { y, squash } = drop(t, at + t0);
    const joy = t > cheer;
    R.robot(key, { x, y, squash, t, scale: key === "orch" ? 1.12 : 1, mood: joy ? "cheer" : "idle", both: joy, raise: joy ? seg(t, cheer, cheer + 0.25) : 0 });
  }
  R.draw(ctx);
}
function title(ctx, t, at, y = 330) {
  const k = seg(t, at, at + 0.6, ease.back);
  if (t < at) return;
  const size = 270, w = width(ctx, "MADO", size, 900, undefined, -0.03), left = W / 2 - (w + 270) / 2;
  around(ctx, left + 115, y - 95, { scale: k, rot: (1 - k) * -0.6 }, () => logo(ctx, left + 115, y - 95, 250, { fill: C.indigo, talk: t }));
  headline(ctx, "MADO", left + 270, y, t, { size, color: C.ink, at: at + 0.15, stagger: 0.06, spacing: -0.03 });
  text(ctx, "Multi-Agent Debate & Orchestration", W / 2, y + 95, { size: 50, weight: 700, color: C.ink, align: "center", alpha: seg(t, at + 0.6, at + 1), spacing: -0.01 });
}
function reveal(ctx, t) {
  fill(ctx, C.yellow);
  lineup(ctx, t, { cheer: 4.3 });
  headline(ctx, "여럿이 토론해서", W / 2, 235, t, { size: 160, color: C.ink, align: "center", at: 1.0, out: 3.5 });
  headline(ctx, "결론을 냅니다", W / 2, 425, t, { size: 160, color: C.ink, align: "center", at: 1.35, out: 3.6 });
  title(ctx, t, 4.0);
}

/* 3. 계획 승인 ----------------------------------------------------------- */
const PLAN = [["System Architect", "arch", "파일 접근 구조 점검"], ["Security & Quality Critic", "crit", "경로 우회 공격 찾기"], ["Senior Python Engineer", "code", "취약점 수정과 테스트"]];
function plan(ctx, t) {
  fill(ctx, C.coral);
  R.begin();
  R.view({ pos: [0, 1.9, 12], look: [0, 1, 0], shift: [0, 235] });
  R.robot("orch", { x: -2.75, t, scale: 1.32, face: 0.42, mood: t < 4.7 ? "talk" : "cheer", raise: seg(t, 0.8, 1.3), hand: 1 });
  R.draw(ctx);
  headline(ctx, "당신이 승인해야", 110, 190, t, { size: 110, color: C.ink, at: 0.4 });
  headline(ctx, "토론이 시작됩니다", 110, 330, t, { size: 110, color: C.ink, at: 0.7 });
  const x = 1010, y = 150, w = 800, h = 780, k = seg(t, 1.0, 1.6, ease.back), go = t >= 4.7;
  around(ctx, x + w / 2, y + h / 2, { scale: lerp(0.8, 1, k), alpha: seg(t, 1.0, 1.2), dy: (1 - k) * 160 }, () => {
    shadow(ctx, () => box(ctx, x, y, w, h, 30, C.card));
    text(ctx, "계획 승인 — 오케스트레이터", x + 44, y + 78, { size: 38, weight: 800 });
    PLAN.forEach(([name, key, task], i) => {
      const at = 1.7 + i * 0.35, ry = y + 125 + i * 170, on = seg(t, 4.75 + i * 0.15, 5.0 + i * 0.15);
      around(ctx, x + w / 2, ry + 72, { alpha: seg(t, at, at + 0.3), dx: (1 - seg(t, at, at + 0.5, ease.expo)) * 90 }, () => {
        box(ctx, x + 36, ry, w - 72, 146, 20, "#16213a", on > 0 ? R.SKIN[key] : C.line, on > 0 ? 4 : 2);
        ctx.fillStyle = R.SKIN[key];
        ctx.beginPath(); ctx.arc(x + 92, ry + 73, 26, 0, 7); ctx.fill();
        text(ctx, name, x + 142, ry + 58, { size: 28, weight: 600, color: C.slate });
        text(ctx, task, x + 142, ry + 107, { size: 38, weight: 700 });
        check(ctx, x + w - 86, ry + 73, 25, on);
      });
    });
    const press = tap(t, 4.62), b = seg(t, 2.8, 3.1);
    around(ctx, x + 190, y + h - 78, { scale: 1 - 0.07 * press, alpha: b }, () => {
      box(ctx, x + 36, y + h - 122, 310, 88, 18, go ? "#10b981" : C.indigo);
      text(ctx, go ? "승인됨" : "승인", x + 191, y + h - 64, { size: 38, weight: 800, align: "center", color: C.white });
    });
    around(ctx, x + 500, y + h - 78, { alpha: b * (go ? 0.35 : 1) }, () => {
      box(ctx, x + 366, y + h - 122, 260, 88, 18, null, "#475569", 3);
      text(ctx, "수정 요청", x + 496, y + h - 64, { size: 34, weight: 700, align: "center", color: C.soft });
    });
  });
  const m = seg(t, 3.3, 4.4, ease.inout);
  if (t > 3.3 && t < 6.2) cursor(ctx, lerp(1980, x + 205, m), lerp(1120, y + h - 80, m), tap(t, 4.62));
  example(ctx);
}

/* 4. 토론 전략 ----------------------------------------------------------- */
// 전략마다 로봇의 자리 [x, z] 와 잇는 선 [누가, 누구에게, 휨]. all 은 모두 동시에 말하는지.
const FORMS = [
  { name: "순차 토론", note: "앞사람의 결론을 이어받아", at: { arch: [-3.6, 0], code: [-1.8, 0], crit: [0, 0], diag: [1.8, 0], orch: [3.6, 0] },
    links: [["arch", "code"], ["code", "crit"], ["crit", "diag"], ["diag", "orch"]], chain: true },
  { name: "디베이트", note: "제안과 비판이 맞붙고", at: { arch: [-2.6, -1], code: [-2.9, 1.2], crit: [2.6, -1], diag: [2.9, 1.2], orch: [0, -2.2] },
    links: [["arch", "crit", 0.5], ["crit", "arch", 0.5], ["code", "diag", 0.5], ["diag", "code", 0.5]] },
  { name: "오케스트레이터 지명", note: "지금 필요한 사람을 불러서", at: { arch: [-3.6, 0.3], code: [-1.5, 1.6], crit: [1.5, 1.6], diag: [3.6, 0.3], orch: [0, -1.6] },
    links: [["orch", "arch"], ["orch", "crit"], ["orch", "code"], ["orch", "diag"]], chain: true },
  { name: "병렬 지시", note: "일을 나눠 동시에", at: { arch: [-3.6, 1.2], code: [-1.2, 1.2], crit: [1.2, 1.2], diag: [3.6, 1.2], orch: [0, -1.8] },
    links: [["orch", "arch"], ["orch", "code"], ["orch", "crit"], ["orch", "diag"]], all: true },
  { name: "그래프 토론", note: "내가 그린 흐름대로", at: { arch: [-3.4, -1.3], code: [-3.4, 1.4], crit: [0, 0], diag: [3.4, -1.3], orch: [3.4, 1.4] },
    links: [["arch", "crit"], ["code", "crit"], ["crit", "diag"], ["crit", "orch"]] },
];
const NODES = { arch: [-3.9, 0, "코드 분석"], code: [-2.0, -1.9, "수정"], crit: [-0.7, 1.7, "보안 검토"], diag: [1.6, 0, "실행 진단"], orch: [4.1, 0, "종합"] };
const EDGES = [["arch", "code", 0], ["arch", "crit", 0], ["code", "diag", 0], ["crit", "diag", 0], ["diag", "code", 0.9], ["diag", "orch", 0]];
const STEP = 1.35, ADAPT = 0.4 + STEP * FORMS.length;

function floorLine(ctx, a, b, k, { bend = 0, color = C.amber, lw = 7, flow = null, alpha = 1, trim = 0.62 } = {}) {
  if (k <= 0 || alpha <= 0) return;
  const len = Math.hypot(b[0] - a[0], b[1] - a[1]), nx = -(b[1] - a[1]) / len, nz = (b[0] - a[0]) / len;
  const at = (u) => { const v = lerp(trim / len, 1 - trim / len, u), s = 4 * v * (1 - v) * bend; return R.project(lerp(a[0], b[0], v) + nx * s, 0.02, lerp(a[1], b[1], v) + nz * s); };
  ctx.save();
  ctx.globalAlpha *= alpha;
  ctx.strokeStyle = ctx.fillStyle = color;
  ctx.lineWidth = lw; ctx.lineCap = ctx.lineJoin = "round";
  ctx.beginPath();
  for (let i = 0; i <= 24; i++) { const p = at((i / 24) * k); i ? ctx.lineTo(...p) : ctx.moveTo(...p); }
  ctx.stroke();
  const tip = at(k), back = at(Math.max(0, k - 0.06)), angle = Math.atan2(tip[1] - back[1], tip[0] - back[0]);
  ctx.translate(...tip); ctx.rotate(angle);
  ctx.beginPath(); ctx.moveTo(16, 0); ctx.lineTo(-14, -15); ctx.lineTo(-14, 15); ctx.fill();
  ctx.restore();
  if (flow !== null) { ctx.save(); ctx.fillStyle = C.white; ctx.beginPath(); ctx.arc(...at(flow % 1), 10, 0, 7); ctx.fill(); ctx.restore(); }
}
function disc(ctx, x, z, r, color, stroke, lw = 5) {
  if (r <= 0) return;
  ctx.beginPath();
  for (let i = 0; i < 120; i++) { const p = R.project(x + Math.cos((i / 120) * TAU) * r, 0.01, z + Math.sin((i / 120) * TAU) * r); i ? ctx.lineTo(...p) : ctx.moveTo(...p); }
  ctx.closePath();
  if (color) { ctx.fillStyle = color; ctx.fill(); }
  if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw; ctx.stroke(); }
}
function strategies(ctx, t) {
  fill(ctx, C.ink);
  R.begin();
  const drift = Math.sin(t * 0.35) * 0.9;
  R.view({ pos: [drift, 7.7, 12.7], look: [0, 0.3, 0], fov: 27, shift: [0, 178], shade: 0.35 });
  disc(ctx, 0, 0, 5.6, "#121c33");
  const now = clamp(Math.floor((t - 0.4) / STEP), 0, FORMS.length), adaptive = now === FORMS.length;
  const s = t - 0.4 - now * STEP, move = seg(s, 0, 0.45, ease.inout), form = FORMS[now];
  const spot = (i, key) => (i >= FORMS.length ? NODES[key] : FORMS[Math.max(0, i)].at[key]);
  const seat = (key) => { const a = spot(now - (now ? 1 : 0), key), b = spot(now, key); return [lerp(a[0], b[0], move), lerp(a[1], b[1], move)]; };
  if (!adaptive) {
    form.links.forEach(([a, b, bend = 0], i) => {
      const at = 0.4 + (form.chain ? i * 0.13 : 0);
      floorLine(ctx, seat(a), seat(b), seg(s, at, at + 0.24), { bend, color: form.name === "디베이트" ? (i % 2 ? C.coral : C.green) : C.amber, alpha: 1 - seg(s, STEP - 0.12, STEP) });
    });
  } else {
    Object.values(NODES).forEach(([x, z], i) => { const k = seg(s, 0.35 + i * 0.22, 0.75 + i * 0.22, ease.back); disc(ctx, x, z, 0.92 * k, "#1e2b4d", C.indigo); });
    EDGES.forEach(([a, b, bend], i) => {
      const k = seg(s, 1.1 + i * 0.22, 1.5 + i * 0.22, ease.inout), again = i === 4;
      floorLine(ctx, NODES[a], NODES[b], k, { bend, trim: 1.0, color: again ? C.coral : C.yellow, flow: k === 1 ? s * 0.8 + i * 0.17 : null });
    });
  }
  const order = Object.keys(NODES);
  order.forEach((key, i) => {
    const [x, z] = seat(key), walking = move > 0.02 && move < 0.98 && now > 0;
    const turn = adaptive ? s > 1.4 && Math.floor(s * 1.5) % 5 === i : form.all ? key !== "orch" && s > 0.5 : Math.floor(s * 5) % 5 === i;
    const { y, squash } = drop(t, 0.05 + i * 0.07);
    R.robot(key, { x, z, y, squash, t, scale: 0.95, mood: walking ? "walk" : turn ? "talk" : "idle" });
  });
  R.draw(ctx);
  text(ctx, "6가지 토론 전략", 120, 106, { size: 40, weight: 700, color: C.yellow, alpha: seg(t, 0.2, 0.5) });
  FORMS.forEach((f, i) => {
    const at = 0.4 + i * STEP;
    headline(ctx, f.name, 116, 262, t, { size: 124, at, out: at + STEP - 0.3, stagger: 0.012 });
    if (now === i) text(ctx, f.note, 120, 338, { size: 44, weight: 500, color: C.soft, alpha: seg(s, 0.15, 0.35) });
  });
  headline(ctx, "흐름까지 스스로 그립니다", 116, 262, t, { size: 124, at: ADAPT + 0.1 });
  if (adaptive) {
    text(ctx, "적응형 그래프: 오케스트레이터가 문제에 맞는 순서를 설계합니다", 120, 338, { size: 44, weight: 500, color: C.soft, alpha: seg(s, 0.5, 0.9) });
    order.forEach((key, i) => {
      const [x, z, label] = NODES[key], [px, py] = R.project(x, 0, z + 0.95), k = seg(s, 0.8 + i * 0.22, 1.1 + i * 0.22);
      around(ctx, px, py + 32, { alpha: k }, () => {
        const w = width(ctx, label, 32, 800) + 36;
        box(ctx, px - w / 2, py + 6, w, 52, 26, C.white);
        text(ctx, label, px, py + 43, { size: 32, weight: 800, color: C.ink, align: "center" });
      });
    });
  }
  for (let i = 0; i < 6; i++) box(ctx, W - 120 - (6 - i) * 46, 92, i === now ? 36 : 36, 12, 6, i <= now ? C.yellow : "#33415f");
}

/* 5. 실행으로 검증 -------------------------------------------------------- */
const RUNS = [
  [1.1, "라운드 1", "REPRODUCED: 비밀번호 파일 유출", "입력: ....//.env", false],
  [2.6, "라운드 2", "REPRODUCED: 비밀번호 파일 유출", "입력: ......///.env", false],
  [6.0, "라운드 3", "우회 입력 모두 차단", "실제 경로가 files/ 안인지 확인", true],
];
function verify(ctx, t) {
  fill(ctx, C.yellow);
  R.begin();
  R.view({ pos: [0, 1.9, 12], look: [0, 1, 0], shift: [0, 235] });
  const failed = [1.9, 3.4].some((at) => t > at && t < at + 0.9), won = t > 6.8;
  R.robot("diag", { x: -3.1, t, scale: 1.3, face: 0.35, mood: won ? "cheer" : failed ? "idle" : "talk", turn: failed ? 0.5 * Math.sin(t * 14) : 0, both: won, raise: won ? seg(t, 6.8, 7.05) : 0 });
  R.prop("run", { x: -1.35, y: 1.6 + Math.sin(t * 2) * 0.07, z: 0.4, turn: -0.3 + Math.sin(t) * 0.2, scale: 1.7 * seg(t, 0.7, 1.1, ease.back) || 0.001 });
  R.draw(ctx);
  headline(ctx, "말이 아니라", 110, 190, t, { size: 134, color: C.ink, at: 0.35 });
  headline(ctx, "실행으로 검증", 110, 345, t, { size: 134, color: C.ink, at: 0.65 });
  text(ctx, "진단 에이전트가 공격을 직접 재현합니다", 116, 425, { size: 40, weight: 600, color: DARK, alpha: seg(t, 1.2, 1.6) });
  const x = 1010, y = 92, w = 800, h = 892, k = seg(t, 0.7, 1.2, ease.back);
  around(ctx, x + w / 2, y + h / 2, { scale: lerp(0.85, 1, k), alpha: seg(t, 0.7, 0.9) }, () => {
    shadow(ctx, () => box(ctx, x, y, w, h, 30, C.card));
    [C.red, C.amber, C.green].forEach((c, i) => { ctx.fillStyle = c; ctx.beginPath(); ctx.arc(x + 48 + i * 34, y + 48, 11, 0, 7); ctx.fill(); });
    text(ctx, "샌드박스 · repro_download.py", x + w - 40, y + 59, { size: 28, weight: 500, color: C.slate, align: "right", family: MONO, spacing: 0 });
    RUNS.forEach(([at, round, line, where, ok], i) => {
      if (t < at) return;
      const ry = y + 100 + (i < 2 ? i * 205 : 555), done = t > at + 0.8;
      around(ctx, x + w / 2, ry + 90, { alpha: seg(t, at, at + 0.2), dy: (1 - seg(t, at, at + 0.4, ease.expo)) * 50 }, () => {
        box(ctx, x + 32, ry, w - 64, i < 2 ? 185 : 200, 20, done ? (ok ? "#052e26" : "#3a1420") : "#16213a", done ? (ok ? C.green : C.red) : C.line, 3);
        text(ctx, round, x + 62, ry + 52, { size: 32, weight: 800, color: C.soft });
        if (!done) text(ctx, "실행 중" + ".".repeat(1 + (Math.floor(t * 6) % 3)), x + 62, ry + 120, { size: 40, weight: 600, color: C.amber });
        else {
          text(ctx, line, x + 62, ry + 110, { size: 44, weight: 700, color: ok ? C.green : C.red, family: ok ? undefined : MONO, spacing: -0.02 });
          text(ctx, where, x + 62, ry + 156, { size: 30, weight: 500, color: C.slate, family: ok ? undefined : MONO, spacing: -0.02 });
          if (ok) check(ctx, x + w - 92, ry + 98, 36, seg(t, at + 0.85, at + 1.2, ease.linear));
        }
      });
    });
    const s = seg(t, 4.3, 4.65, ease.back);
    if (t > 4.3) around(ctx, x + w / 2, y + 575, { scale: lerp(1.6, 1, s), alpha: seg(t, 4.3, 4.45), rot: Math.sin(t * 50) * 0.012 * (1 - seg(t, 4.5, 5)) }, () => {
      box(ctx, x + 14, y + 518, w - 28, 116, 20, C.amber);
      text(ctx, "같은 실패 2라운드 → 계획 재설계", x + w / 2, y + 592, { size: 44, weight: 900, color: C.ink, align: "center" });
    });
  });
  example(ctx);
}

/* 6. 근거 --------------------------------------------------------------- */
const TALK = [
  { at: 0.9, name: "System Architect", key: "arch", tag: "S2", lines: ["다운로드 코드가 ../ 만 지우고 파일을 엽니다."] },
  { at: 2.1, name: "Security & Quality Critic", key: "crit", tag: "S4", lines: ["....//.env 를 넣으면 비밀번호 파일이 샙니다."] },
  { at: 4.2, name: "Senior Python Engineer", key: "code", tag: "S6", lines: ["실제 경로가 files/ 안일 때만 열게 고쳤습니다."] },
];
const REPORT = [["원인", "../ 글자만 지움", 0], ["취약점", "비밀번호 파일 유출", 1], ["해결", "실제 경로를 확인", 2]];
function evidence(ctx, t) {
  fill(ctx, C.cream);
  headline(ctx, "모든 결론에, 근거가 남습니다", 116, 190, t, { size: 124, color: C.ink, at: 0.3 });
  const x = 120, w = 850, top = 280, gap = 232, rx = 1130, rw = 680, ry = 280, rh = 654;
  TALK.forEach((s, i) => { if (t > s.at) speech(ctx, x, top + i * gap, w, { ...s, color: R.SKIN[s.key], t: t - s.at, size: 38 }); });
  if (t > 3.1) {
    const closed = t > 5.3, pop = seg(t, 3.1, 3.5, ease.back) * (1 + 0.25 * Math.max(0, 1 - Math.abs(t - 5.4) / 0.18));
    chip(ctx, closed ? "I-1 닫힘" : "I-1 새 쟁점", x + w + 6, top + gap + 186, { size: 32, kind: closed ? "closed" : "issue", scale: pop, align: "center" });
  }
  const k = seg(t, 6.0, 6.6, ease.back);
  if (t > 6.0) {
    around(ctx, rx + rw / 2, ry + rh / 2, { scale: lerp(0.85, 1, k), alpha: seg(t, 6.0, 6.2), dx: (1 - k) * 140 }, () => {
      shadow(ctx, () => box(ctx, rx, ry, rw, rh, 30, C.white));
      text(ctx, "최종 결론", rx + 50, ry + 92, { size: 52, weight: 900, color: C.ink });
      ctx.fillStyle = C.indigo; ctx.fillRect(rx + 50, ry + 118, 96, 8);
    });
    REPORT.forEach(([label, value, to], i) => {
      const at = 6.5 + i * 0.3, yy = ry + 218 + i * 160, show = seg(t, at, at + 0.3);
      text(ctx, label, rx + 140, yy - 6, { size: 30, weight: 600, color: "#64748b", alpha: show });
      text(ctx, value, rx + 140, yy + 48, { size: 46, weight: 800, color: C.ink, alpha: show });
      if (t > at) chip(ctx, TALK[to].tag, rx + 82, yy + 16, { size: 32, scale: seg(t, at, at + 0.35, ease.back), align: "center" });
      const go = 7.6 + i * 0.35;
      wire(ctx, [rx + 36, yy + 16], [x + w + 12, top + to * gap + 78], seg(t, go, go + 0.6, ease.inout), { color: C.indigo, lw: 7, dot: 13 });
    });
  }
  example(ctx);
}

/* 7. 이어서 진행 ---------------------------------------------------------- */
const FILES = ["safe_path.py", "download.py", "upload.py", "test_path.py", "REPORT.md"];
const OFF = 2.9, ON = 4.2, PRESS = 5.3;
function resume(ctx, t) {
  fill(ctx, C.teal);
  const awake = t < OFF || t > PRESS;
  R.begin();
  R.view({ pos: [0, 1.9, 12], look: [0, 1, 0], shift: [0, 40] });
  R.robot("crit", { x: 3.1, t, scale: 1.35, face: -0.3, asleep: !awake, mood: t > PRESS + 0.1 ? (t > 7.0 ? "cheer" : "talk") : "idle", both: t > 7.0, raise: t > 7.0 ? seg(t, 7.0, 7.25) : 0 });
  R.draw(ctx);
  headline(ctx, "서버가 꺼져도,", 110, 230, t, { size: 158, at: 0.3 });
  headline(ctx, "멈춘 곳부터", 110, 420, t, { size: 158, color: C.yellow, at: ON + 0.2 });
  text(ctx, "끝난 작업은 다시 하지 않습니다", 116, 510, { size: 44, weight: 600, alpha: seg(t, ON + 0.8, ON + 1.2) });
  const doneAt = [0.9, 1.7, 6.0, 6.4, 6.8], bw = 316, gap = 24, left = (W - 5 * bw - 4 * gap) / 2, y = 760;
  FILES.forEach((name, i) => {
    const x = left + i * (bw + gap), done = t > doneAt[i], running = !done && t > (i ? doneAt[i - 1] : 0.4) && (t < OFF || t > PRESS), k = seg(t, 0.2 + i * 0.07, 0.6 + i * 0.07, ease.back);
    around(ctx, x + bw / 2, y + 85, { scale: k }, () => {
      box(ctx, x, y, bw, 170, 24, C.card, done ? C.green : running ? C.amber : "#334155", 5);
      text(ctx, name, x + 28, y + 66, { size: 34, weight: 700, family: MONO, spacing: -0.04 });
      text(ctx, done ? "파일 쓰기 완료" : running ? (i === 2 && t > PRESS ? "확인 후 이어서" : "쓰는 중") : i === 2 && t > OFF ? "여기서 멈춤" : "대기", x + 28, y + 124, { size: 30, weight: 600, color: done ? C.green : running ? C.amber : i === 2 && t > OFF ? C.coral : C.slate });
      if (done) check(ctx, x + bw - 8, y + 8, 30, seg(t, doneAt[i], doneAt[i] + 0.35, ease.linear));
    });
  });
  if (t > ON + 0.3 && t < PRESS + 0.45) {
    const bx = left + 2 * (bw + gap) + bw / 2, k = seg(t, ON + 0.35, ON + 0.75, ease.back) * (1 - seg(t, PRESS + 0.2, PRESS + 0.4)), m = seg(t, ON + 0.4, PRESS - 0.1, ease.inout);
    around(ctx, bx, 680, { scale: k * (1 - 0.08 * tap(t, PRESS)) }, () => {
      box(ctx, bx - 170, 634, 340, 92, 20, C.yellow);
      text(ctx, "이어서 진행", bx, 695, { size: 42, weight: 900, color: C.ink, align: "center" });
    });
    cursor(ctx, lerp(1500, bx + 60, m), lerp(1180, 690, m), tap(t, PRESS));
  }
  // 브라운관이 꺼지듯 한 줄로 접혔다가 다시 켜집니다.
  const shut = seg(t, OFF, OFF + 0.22, ease.in) * (1 - seg(t, ON, ON + 0.25, ease.out));
  if (shut > 0) {
    const open = (H / 2) * (1 - shut);
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, W, H / 2 - open);
    ctx.fillRect(0, H / 2 + open, W, H / 2);
    const flash = seg(t, OFF + 0.18, OFF + 0.6, ease.expo);
    if (t < OFF + 0.6) { ctx.fillStyle = "#fff"; ctx.globalAlpha = shut; ctx.fillRect((W / 2) * flash, H / 2 - 3, W * (1 - flash), 6); ctx.globalAlpha = 1; }
    if (shut === 1) text(ctx, "서버 종료", W / 2, H / 2 + 14, { size: 40, weight: 500, color: "#64748b", align: "center", alpha: seg(t, OFF + 0.55, OFF + 0.8) });
  }
  if (shut < 1) example(ctx, "rgba(255,255,255,.7)");
}

/* 8. 폐쇄망 번들 ---------------------------------------------------------- */
const PARTS = [["Python", "#ffcf4a"], ["Node.js", "#34d399"], ["MCP 도구", "#8b5cf6"], ["샌드박스", "#0097a7"], ["라이브러리", "#fff3df"], ["설명서", "#ff8f00"]];
const TURN = -0.32, BIG = 1.12; // 상자를 돌린 각도와 크기
function airgap(ctx, t) {
  fill(ctx, C.coral);
  const go = seg(t, 6.5, 8.0, ease.in), hop = Math.max(0, Math.sin(clamp((t - 5.75) / 0.45) * Math.PI)) * 0.5, cx = 2.95 + go * 9;
  R.begin();
  R.view({ pos: [0, 4.2, 15], look: [0, 1.5, 0], shift: [0, 75] });
  R.crate({ x: cx, y: hop, turn: TURN, lid: seg(t, 5.0, 5.4, ease.in), scale: seg(t, 0.3, 0.8, ease.back) * BIG });
  const spots = PARTS.map(([label, color], i) => {
    const at = 1.0 + i * 0.12, fall = 2.9 + i * 0.3, k = seg(t, at, at + 0.4, ease.back), f = clamp((t - fall) / 0.45);
    const hx = 2.95 + ((i % 3) - 1) * 1.75, hy = 4.62 - Math.floor(i / 3) * 1.45 + Math.sin(t * 2 + i) * 0.06;
    const x = lerp(hx, 2.95 + ((i % 3) - 1) * 0.72, ease.out(f)), y = f >= 1 ? 0.55 : lerp(hy, 0.55, f * f);
    if (f < 1) R.block("part" + i, { size: [0.74, 0.74, 0.74], color, x, y, z: lerp(0, i < 3 ? 0.3 : -0.3, f), turn: 0.4 + t * 0.5 + i, tilt: f * 1.4, scale: k });
    return { label, x, y, k, f };
  });
  R.draw(ctx);
  for (const { label, x, y, k, f } of spots) {
    if (f > 0.25) continue;
    const [px, py] = R.project(x, y - 0.62);
    text(ctx, label, px, py + 24, { size: 32, weight: 800, color: C.ink, align: "center", alpha: clamp(k) * (1 - f * 4) });
  }
  if (t > 5.35 && go < 0.9) {
    // 라벨은 상자 앞면의 한가운데에, 앞면과 같은 기울기로 붙습니다. (u, v) 는 앞면 가운데에서 잰 가로와 세로입니다.
    const face = (u, v) => R.project(cx + BIG * (u * Math.cos(TURN) + 1.1 * Math.sin(TURN)), hop + BIG * (0.735 + v), BIG * (1.1 * Math.cos(TURN) - u * Math.sin(TURN)));
    const [px, py] = face(0, 0), a = face(-0.5, 0), b = face(0.5, 0), c = face(0, 0.5), d = face(0, -0.5), unit = 184;
    ctx.save();
    ctx.transform((b[0] - a[0]) / unit, (b[1] - a[1]) / unit, (d[0] - c[0]) / unit, (d[1] - c[1]) / unit, px, py);
    around(ctx, 0, 0, { scale: seg(t, 5.35, 5.6, ease.back) }, () => {
      box(ctx, -200, -52, 400, 104, 18, C.white);
      text(ctx, "오프라인 번들", 0, 19, { size: 52, weight: 900, color: C.ink, align: "center" });
    });
    ctx.restore();
  }
  headline(ctx, "인터넷이", 110, 300, t, { size: 158, color: C.ink, at: 0.4 });
  headline(ctx, "없어도,", 110, 480, t, { size: 158, color: C.ink, at: 0.6 });
  headline(ctx, "번들 하나로", 110, 660, t, { size: 158, color: C.white, at: 5.2 });
  text(ctx, "실행 환경, 도구, 설명서까지", 116, 760, { size: 44, weight: 700, color: C.ink, alpha: seg(t, 3.2, 3.6) });
  text(ctx, "한 번에 반입합니다", 116, 822, { size: 44, weight: 700, color: C.ink, alpha: seg(t, 3.4, 3.8) });
}

/* 9. 중형 모델 ------------------------------------------------------------ */
const CREW = [["arch", -3.7, 0.7], ["code", -2.05, 1.3], ["crit", 2.05, 1.3], ["diag", 3.7, 0.7]];
const SAVE = [["도구 정의", 5292, 2175, "59%", 0], ["반복 파일 읽기", 715638, 408215, "43%", 1]];
const PHASE = 6.0;
function midsize(ctx, t) {
  fill(ctx, C.ink);
  R.begin();
  R.view({ pos: [Math.sin(t * 0.3) * 0.5, 3.8, 15], look: [0, 1, 0], shift: [0, 228], shade: 0.4 });
  disc(ctx, 0, 0.4, 5.3, "#121c33");
  const on = t > 1.6;
  CREW.forEach(([key, x, z], i) => floorLine(ctx, [0, 0], [x, z], seg(t, 1.6 + i * 0.12, 2.0 + i * 0.12), { trim: 0.95, color: C.yellow, lw: 6, flow: t > 2.2 ? t * 0.9 + i * 0.25 : null }));
  for (let i = 0; i < 3; i++) {
    const { y, squash } = drop(t, 0.35 + i * 0.16, 6);
    R.block("server" + i, { size: [1.9, 0.56, 1.3], color: "#475569", radius: 0.1, y: 0.3 + i * 0.6 + y, z: -0.1, scale: 1 - squash * 0.2 });
    for (let j = 0; j < 4; j++) {
      const lit = on && Math.sin(t * (7 + j * 2.3) + i * 2 + j) > -0.2;
      R.block(`led${i}${j}`, { size: [0.11, 0.11, 0.06], radius: 0.025, color: lit ? "#34d399" : "#1e293b", glow: lit ? 0.9 : 0, x: -0.7 + j * 0.2, y: 0.3 + i * 0.6 + y, z: 0.57 });
    }
  }
  CREW.forEach(([key, x, z], i) => R.robot(key, { x, z, t, face: -x * 0.09, asleep: t < 2.0 + i * 0.12, scale: 0.98, mood: t > 2.2 && Math.floor(t * 1.4) % 4 === i ? "talk" : "idle" }));
  R.draw(ctx);
  // 폐쇄망의 울타리.
  const k = seg(t, 0.1, 0.9, ease.inout);
  ctx.save();
  ctx.strokeStyle = C.coral; ctx.lineWidth = 6; ctx.setLineDash([26, 18]); ctx.lineDashOffset = -t * 14; ctx.globalAlpha = k;
  ctx.beginPath(); ctx.roundRect(44, 44, W - 88, H - 88, 44); ctx.stroke();
  ctx.restore();
  around(ctx, W / 2, 44, { scale: seg(t, 0.5, 0.9, ease.back) }, () => {
    box(ctx, W / 2 - 240, 12, 480, 66, 33, C.coral);
    text(ctx, "폐쇄망 · 외부 연결 없음", W / 2, 56, { size: 34, weight: 800, color: C.ink, align: "center" });
  });
  const [sx, sy] = R.project(0, 2.12, 0);
  pill(ctx, "35B급 로컬 LLM", sx, sy - 34, (t - 1.2) / 0.4, { bg: C.yellow, size: 36 });
  headline(ctx, "중형 모델로도", W / 2, 262, t, { size: 172, align: "center", at: 1.0, out: PHASE - 0.4 });
  headline(ctx, "동작합니다", W / 2, 452, t, { size: 172, color: C.yellow, align: "center", at: 1.35, out: PHASE - 0.3 });
  // 왜 되는가: 작은 창에 맞춘 절약과 점검.
  headline(ctx, "작은 모델일수록, 짐은 가볍게", W / 2, 212, t, { size: 96, align: "center", at: PHASE });
  const cw = 540, gap = 36, left = (W - 3 * cw - 2 * gap) / 2, y = 262, h = 240;
  SAVE.forEach(([label, before, after, cut, i]) => {
    const at = PHASE + 0.4 + i * 0.3, x = left + i * (cw + gap), s = seg(t, at, at + 0.5, ease.back), shrink = seg(t, at + 0.6, at + 1.5, ease.inout);
    if (t > at) around(ctx, x + cw / 2, y + h / 2, { scale: lerp(0.8, 1, s), alpha: seg(t, at, at + 0.2) }, () => {
      box(ctx, x, y, cw, h, 26, "#17223d", C.line);
      text(ctx, label, x + 34, y + 58, { size: 34, weight: 700, color: C.soft });
      text(ctx, "−" + cut, x + cw - 34, y + 76, { size: 66, weight: 900, color: C.yellow, align: "right", alpha: seg(t, at + 1.2, at + 1.5) });
      box(ctx, x + 34, y + 112, cw - 68, 44, 12, "#2b3a55");
      box(ctx, x + 34, y + 112, (cw - 68) * lerp(1, after / before, shrink), 44, 12, C.yellow);
      text(ctx, `${before.toLocaleString("ko-KR")} → ${Math.round(lerp(before, after, shrink)).toLocaleString("ko-KR")} 토큰`, x + 34, y + 206, { size: 36, weight: 700 });
    });
  });
  const at = PHASE + 1.0, x = left + 2 * (cw + gap);
  if (t > at) around(ctx, x + cw / 2, y + h / 2, { scale: lerp(0.8, 1, seg(t, at, at + 0.5, ease.back)), alpha: seg(t, at, at + 0.2) }, () => {
    box(ctx, x, y, cw, h, 26, "#17223d", C.line);
    text(ctx, "새 모델 적합성 점검", x + 34, y + 58, { size: 34, weight: 700, color: C.soft });
    for (let i = 0; i < 8; i++) {
      ctx.fillStyle = "#2b3a55"; ctx.beginPath(); ctx.arc(x + 62 + i * 59, y + 128, 23, 0, 7); ctx.fill();
      check(ctx, x + 62 + i * 59, y + 128, 23, (t - at - 0.6 - i * 0.12) / 0.3);
    }
    text(ctx, "짧은 요청 8건으로 확인", x + 34, y + 206, { size: 36, weight: 700 });
  });
}

/* 10. 다른 모델 ------------------------------------------------------------ */
// 로봇마다 [누구, 자리, 모델, 블록이 머리에 얹히는 때]. 앞의 셋은 프론티어 모델, 뒤의 둘은 System 1 모델입니다.
const BRAINS = [["arch", -4.55, "Claude", 1.2], ["code", -2.6, "Gemini", 1.6], ["crit", -0.65, "GPT", 2.0], ["orch", 2.35, "Jev", 3.2], ["diag", 4.3, "Laya", 3.6]];
const KINDS = [
  { x: -2.6, r: 3.0, at: 1.2, color: C.indigo, ink: C.white, floor: "#dcdcff", name: "프론티어 모델", note: "계획, 토론, 코드 작성" },
  { x: 3.325, r: 2.05, at: 3.2, color: C.coral, ink: C.ink, floor: "#ffd9d2", name: "System 1 모델", note: "발언자 선정과 품질 평가를 빠르게" },
];
const REST = 2.12; // 머리에 얹힌 블록의 가운데 높이
function models(ctx, t) {
  fill(ctx, C.cream);
  R.begin();
  R.view({ pos: [0, 3.2, 15], look: [0, 1, 0], shift: [0, 205] });
  for (const { x, r, at, floor } of KINDS) disc(ctx, x, 0.1, r * seg(t, at - 0.1, at + 0.5, ease.back), floor);
  const labels = BRAINS.map(([key, x, name, at], i) => {
    const kind = KINDS[i < 3 ? 0 : 1], after = t - at, on = after > 0, fall = clamp(after / 0.42 + 1);
    const squash = on ? 0.2 * Math.exp(-after * 7) * Math.cos(after * 22) : 0;
    const y = REST * (1 - squash) + 6 * (1 - fall * fall);
    // 한 차례는 0.625초이고, 말하는 동작은 차례의 처음과 끝에서 서서히 커지고 잦아듭니다.
    const turn = t * 1.6, says = after > 0.6 && Math.floor(turn) % 5 === i;
    R.robot(key, { x, t, squash, asleep: !on, face: -x * 0.05, mood: says ? "talk" : "idle", much: says ? Math.sin((turn % 1) * Math.PI) ** 0.7 * seg(after, 0.6, 0.9) : 1 });
    if (fall > 0) R.block("brain-" + key, { size: [1.72, 0.62, 0.8], color: kind.color, radius: 0.14, x, y });
    return { name, x, y, ink: kind.ink, fall };
  });
  R.draw(ctx);
  for (const { name, x, y, ink, fall } of labels) {
    if (fall <= 0) continue;
    const [px, py] = R.project(x, y, 0.4);
    text(ctx, name, px, py + 18, { size: 50, weight: 900, color: ink, align: "center" });
  }
  // 이름은 보기일 뿐이라 묶음마다 끝에 '등' 을 붙입니다.
  for (const i of [2, 4]) {
    const [, x, , at] = BRAINS[i], [px, py] = R.project(x + 1.0, REST, 0.4);
    text(ctx, "등", px, py + 18, { size: 50, weight: 900, color: C.ink, alpha: seg(t, at + 0.2, at + 0.5) });
  }
  headline(ctx, "물론, 프론티어 모델과", W / 2, 190, t, { size: 126, color: C.ink, align: "center", at: 0.4 });
  headline(ctx, "System 1 모델도 사용 가능합니다", W / 2, 345, t, { size: 126, color: C.ink, align: "center", at: 2.4 });
  for (const { x, at, color, ink, name, note } of KINDS) {
    const [px] = R.project(x, 0, 0.1);
    pill(ctx, name, px, 935, (t - at - 0.6) / 0.45, { bg: color, color: ink, size: 38 });
    text(ctx, note, px, 1020, { size: 36, weight: 700, color: C.ink, align: "center", alpha: seg(t, at + 0.9, at + 1.2) });
  }
}

/* 11. 에이전트마다 다르게 ----------------------------------------------------- */
// 로봇마다 [누구, 이름, 모델, 도구, 스킬, 직접 받는 입력 형식, 곁에 뜨는 도구]. git 은 앱의 물체에 없어 블록에 그립니다. 값은 보기이고, 도구와 입력 형식은 앱에 있는 것입니다.
const KIT = [
  ["arch", "System Architect", "Claude", "웹 문서 조회", "다이어그램 작성", ["이미지", "문서"], "web"],
  ["code", "Senior Python Engineer", "GPT", "파일 쓰기", "코딩 규칙", ["이미지"], "file"],
  ["crit", "Security & Quality Critic", "로컬 Qwen", "Git 이력 조회", "보안 점검표", ["문서"], "git"],
  ["diag", "Root-Cause Diagnostician", "Gemini", "샌드박스 실행", "버그 재현 절차", ["동영상", "음성"], "run"],
];
const SLOTS = [
  { at: 1.6, word: "LLM 모델", icon: "model", color: C.indigo, ink: C.white },
  { at: 2.8, word: "도구", icon: "tool", color: C.teal, ink: C.white },
  { at: 4.0, word: "스킬", icon: "skill", color: C.coral, ink: C.ink },
  { at: 5.2, word: "멀티모달", icon: "eye", color: C.green, ink: C.ink },
];
const EACH = 0.1, FULLY = 6.4; // 한 줄이 옆 로봇으로 번지는 간격, 네 칸이 다 찬 때
// 가운데가 (cx, cy)이고 한 변이 s 인 선 그림.
function icon(ctx, kind, cx, cy, s, color) {
  const line = (...points) => { ctx.beginPath(); points.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y))); ctx.stroke(); };
  const dot = (x, y, r) => { ctx.beginPath(); ctx.arc(x, y, r, 0, TAU); ctx.fill(); };
  const frame = (x, y, w, h, r) => { ctx.beginPath(); ctx.roundRect(x, y, w, h, r); ctx.stroke(); };
  ctx.save();
  ctx.translate(cx, cy); ctx.scale(s / 24, s / 24);
  ctx.strokeStyle = ctx.fillStyle = color; ctx.lineWidth = 2.4; ctx.lineCap = ctx.lineJoin = "round";
  if (kind === "model") {
    frame(-6.5, -6.5, 13, 13, 2.5); dot(0, 0, 2.2);
    for (const v of [-3, 3]) { line([v, -10.5], [v, -7]); line([v, 7], [v, 10.5]); line([-10.5, v], [-7, v]); line([7, v], [10.5, v]); }
  } else if (kind === "tool") {
    ctx.lineWidth = 4.4; line([-7.5, 7.5], [1.5, -1.5]);
    ctx.lineWidth = 3.4; ctx.beginPath(); ctx.arc(4.6, -4.6, 4.6, 0.1, TAU - 1.67); ctx.stroke();
  } else if (kind === "skill") {
    line([0, -6], [0, 9]);
    for (const side of [-1, 1]) line([0, -6], [side * 5, -8.5], [side * 10, -7.5], [side * 10, 6.5], [side * 5, 6], [0, 9]);
  } else if (kind === "git") {
    line([-5, -5], [-5, 5]); ctx.beginPath(); ctx.moveTo(-5, 3); ctx.quadraticCurveTo(6, 3, 6, -3); ctx.stroke();
    dot(-5, -7.5, 3); dot(-5, 7.5, 3); dot(6, -5.5, 3);
  } else if (kind === "eye") {
    ctx.beginPath(); ctx.moveTo(-10.5, 0); ctx.quadraticCurveTo(0, -12.5, 10.5, 0); ctx.quadraticCurveTo(0, 12.5, -10.5, 0); ctx.stroke(); dot(0, 0, 3.2);
  } else if (kind === "이미지") {
    frame(-10, -8, 20, 16, 2.5); dot(-4.5, -3, 1.9); line([-9, 6], [-2.5, 0.5], [1, 3.5], [5, -1.5], [9.5, 4]);
  } else if (kind === "문서") {
    frame(-7.5, -10, 15, 20, 2.5); for (const y of [-4.5, 0, 4.5]) line([-3.5, y], [y > 4 ? 0.5 : 3.5, y]);
  } else if (kind === "동영상") {
    frame(-10, -8, 20, 16, 3); ctx.beginPath(); ctx.moveTo(-2.8, -4); ctx.lineTo(4.4, 0); ctx.lineTo(-2.8, 4); ctx.closePath(); ctx.fill();
  } else [4, 8.5, 5.5, 9.5, 3.5].forEach((h, i) => line([-9 + i * 4.5, -h], [-9 + i * 4.5, h])); // 음성
  ctx.restore();
}
function loadout(ctx, t) {
  fill(ctx, C.yellow);
  const cw = 430, gap = 24, left = (W - 4 * cw - 3 * gap) / 2, top = 650, ch = 358, row = 72;
  const won = t > FULLY, got = (slot, i) => t - SLOTS[slot].at - i * EACH;
  R.begin();
  R.view({ pos: [0, 2.0, 12], look: [0, 1, 0], shift: [0, -100] });
  const spots = KIT.map(([key, , , , , , tool], i) => {
    const cx = left + i * (cw + gap) + cw / 2, x = (cx - W / 2) / 194.3;
    // 칸이 하나 찰 때마다 제자리에서 한 번 뜁니다.
    const hop = SLOTS.reduce((sum, _, s) => sum + 0.13 * Math.sin(clamp(got(s, i) / 0.32) * Math.PI), 0);
    R.robot(key, { x, t, y: hop, face: -x * 0.05, scale: 0.79, mood: won ? "cheer" : "idle", both: won, raise: won ? seg(t, FULLY, FULLY + 0.25) : 0, much: won ? seg(t, FULLY, FULLY + 0.3) : 1 });
    const float = Math.sin(t * 2 + i) * 0.04, hold = seg(got(1, i), 0, 0.4, ease.back), book = seg(got(2, i), 0, 0.4, ease.back);
    const git = tool === "git", at = { x: x + 0.79, y: 0.6 + float, z: 0.2 };
    if (hold > 0 && git) R.block("git", { size: [0.44, 0.44, 0.14], radius: 0.06, color: "#334155", ...at, scale: hold });
    if (hold > 0 && !git) R.prop(tool, { ...at, turn: -0.25 + Math.sin(t + i) * 0.2, scale: hold });
    if (book > 0) R.block("book-" + key, { size: [0.44, 0.44, 0.14], radius: 0.06, color: C.coral, x: x - 0.79, y: 0.6 - float, z: 0.2, scale: book });
    return { cx, x, float, book, git: git ? hold : 0 };
  });
  R.draw(ctx);
  KIT.forEach(([key, name, model, tool, skill, inputs], i) => {
    const { cx, x, float, book, git } = spots[i], see = seg(got(3, i), 0, 0.4, ease.back);
    for (const [kind, side, k, color] of [["skill", -1, book, C.ink], ["git", 1, git, C.white]]) {
      const [bx, by] = R.project(x + side * 0.79, 0.6 + side * float, 0.27);
      around(ctx, bx, by, { scale: k }, () => icon(ctx, kind, bx, by, 52, color));
    }
    if (see > 0) {
      const w = 34 + inputs.length * 56, [px, py] = [cx + 92 + w / 2, 398 - float * 90];
      around(ctx, cx + 80, py + 40, { scale: see }, () => {
        ctx.fillStyle = C.white; ctx.beginPath(); ctx.moveTo(px - w / 2 + 14, py + 22); ctx.lineTo(px - w / 2 - 12, py + 56); ctx.lineTo(px - w / 2 + 44, py + 36); ctx.fill();
        box(ctx, px - w / 2, py - 40, w, 80, 26, C.white);
        inputs.forEach((kind, j) => icon(ctx, kind, px + (j - (inputs.length - 1) / 2) * 56, py, 42, C.ink));
      });
    }
    const x0 = cx - cw / 2, rise = seg(t, 0.8 + i * 0.08, 1.35 + i * 0.08, ease.back);
    around(ctx, cx, top + ch / 2, { scale: lerp(0.85, 1, rise), alpha: seg(t, 0.8 + i * 0.08, 0.95 + i * 0.08), dy: (1 - rise) * 120 }, () => {
      shadow(ctx, () => box(ctx, x0, top, cw, ch, 26, C.card));
      ctx.fillStyle = R.SKIN[key]; ctx.beginPath(); ctx.arc(x0 + 42, top + 36, 14, 0, TAU); ctx.fill();
      text(ctx, name, x0 + 70, top + 46, { size: 28, weight: 700, color: C.soft });
      [model, tool, skill, inputs.join(", ")].forEach((value, s) => {
        const { color, ink, icon: kind } = SLOTS[s], after = got(s, i), y = top + 64 + s * row, k = seg(after, 0, 0.35, ease.back);
        box(ctx, x0 + 18, y + 4, cw - 36, row - 8, 16, "#17223d");
        if (after <= 0) { ctx.save(); ctx.setLineDash([7, 7]); box(ctx, x0 + 28, y + 12, 48, 48, 13, null, "#475569", 2.5); ctx.restore(); return; }
        ctx.save(); ctx.globalAlpha *= 0.85 * (1 - seg(after, 0.05, 0.6)); box(ctx, x0 + 18, y + 4, cw - 36, row - 8, 16, color); ctx.restore();
        around(ctx, x0 + 52, y + 36, { scale: k }, () => { box(ctx, x0 + 28, y + 12, 48, 48, 13, color); icon(ctx, kind, x0 + 52, y + 36, 32, ink); });
        text(ctx, value, x0 + 94 + (1 - seg(after, 0, 0.4, ease.expo)) * 50, y + 49, { size: 36, weight: 800, alpha: seg(after, 0.02, 0.18) });
      });
    });
  });
  headline(ctx, "에이전트마다 다르게 적용합니다", W / 2, 146, t, { size: 122, color: C.ink, align: "center", at: 0.4 });
  // 네 칸이 먼저 비어 있다가 차례로 채워집니다.
  const size = 48, wide = SLOTS.map(({ word }) => width(ctx, word, size, 800) + size * 1.3), space = 26;
  let px = (W - wide.reduce((a, b) => a + b, 0) - 3 * space) / 2;
  SLOTS.forEach(({ at, word, color, ink }, s) => {
    const cx = px + wide[s] / 2;
    ctx.save(); ctx.globalAlpha = seg(t, 0.9 + s * 0.06, 1.2 + s * 0.06) * (1 - seg(t, at, at + 0.1)); ctx.setLineDash([12, 10]);
    box(ctx, px, 240 - size * 0.875, wide[s], size * 1.75, size * 0.875, null, "rgba(11,18,32,.45)", 4);
    ctx.restore();
    pill(ctx, word, cx, 240, (t - at) / 0.4, { bg: color, color: ink, size });
    px += wide[s] + space;
  });
  example(ctx);
}

/* 12. 에이전트 라이브러리 --------------------------------------------------- */
// 이름과 분야는 agent_library/*.json 에 있는 그대로입니다 (2026-12-30 에 206개). 줄마다 [분야, 이름, 이름, ...] 묶음이 이어집니다.
const SHELF = [
  [["데이터·AI", "데이터 과학자", "프롬프트 엔지니어"], ["기획·제품", "서비스 기획자"], ["마케팅·영업", "카피라이터"], ["디자인·UX", "UX 디자이너"], ["보안", "침해 사고 대응 전문가"], ["교육·학습", "코딩 멘토"], ["인프라·운영", "데브옵스 엔지니어"], ["재무·회계", "내부 감사인", "재무 분석가"], ["글쓰기·콘텐츠", "편집자"]],
  [["데이터·AI", "데이터 분석가"], ["소프트웨어 개발", "코드 고고학자"], ["연구·분석", "사실 검증자"], ["보안", "위협 모델러"], ["기획·제품", "악마의 변호인"], ["인사·조직", "면접 설계자"], ["소프트웨어 개발", "백엔드 엔지니어"], ["제조·운영관리", "공정 엔지니어"], ["글쓰기·콘텐츠", "기술 문서 작성자"], ["연구·분석", "정책 분석가"], ["품질·테스트", "버그 재현 전문가"]],
  [["설계·아키텍처", "폐쇄망 아키텍트", "도메인 모델러"], ["교육·학습", "소크라테스식 튜터"], ["재무·회계", "세무 검토 담당자"], ["소프트웨어 개발", "게임 클라이언트 엔지니어"], ["품질·테스트", "QA 리드"], ["디자인·UX", "브랜드 디자이너"], ["마케팅·영업", "제안서 작성자"], ["인프라·운영", "장애 지휘자", "네트워크 엔지니어"]],
  [["품질·테스트", "엣지 케이스 사냥꾼", "코드 리뷰어"], ["기획·제품", "프로덕트 매니저"], ["글쓰기·콘텐츠", "영한 번역가", "시나리오 작가"], ["제조·운영관리", "안전 관리자"], ["보안", "암호 활용 검토자"], ["법무·컴플라이언스", "지식재산 자문가"], ["데이터·AI", "시계열 분석가"], ["인사·조직", "회의 진행자"]],
  [["인프라·운영", "쿠버네티스 엔지니어"], ["마케팅·영업", "홍보 담당자"], ["소프트웨어 개발", "임베디드 엔지니어", "API 설계자"], ["재무·회계", "예산 기획자"], ["연구·분석", "문헌 조사 전문가"], ["설계·아키텍처", "데이터 아키텍트"], ["디자인·UX", "접근성 디자이너"], ["교육·학습", "문항 출제자"], ["제조·운영관리", "물류 기획자"]],
  [["법무·컴플라이언스", "오픈소스 라이선스 검토자"], ["데이터·AI", "통계학자", "MLOps 엔지니어"], ["법무·컴플라이언스", "계약 검토 담당자"], ["품질·테스트", "부하 테스트 전문가"], ["인사·조직", "채용 담당자"], ["보안", "로그 분석가"], ["글쓰기·콘텐츠", "연설문 작성자"], ["소프트웨어 개발", "성능 최적화 엔지니어"], ["연구·분석", "경제 분석가"]],
  [["제조·운영관리", "공급망 기획자"], ["설계·아키텍처", "기술 스택 자문가"], ["마케팅·영업", "콘텐츠 마케터"], ["인프라·운영", "데이터베이스 관리자"], ["재무·회계", "원가 절감 전문가"], ["교육·학습", "강사"], ["소프트웨어 개발", "파이썬 엔지니어", "자바 엔지니어"], ["디자인·UX", "UI 디자이너"], ["기획·제품", "사용자 조사 전문가"]],
].map((row) => row.flatMap(([field, ...names]) => names.map((name) => ({ field, name }))));
const HUES = ["#6366f1", "#ff6b6b", "#10b981", "#ff8f00", "#0097a7", "#8b5cf6", "#d9a200"];
const FIELDS = [...new Set(SHELF.flat().map(({ field }) => field))];
// 풀에 담는 에이전트. 새 서비스를 만드는 한 팀으로, 기획·디자인·개발·검증 순서입니다: [이름, 되어 나오는 로봇, 고르는 때]. 라이브러리에서 풀로는 복사라서 원래 카드는 줄에 남습니다.
const PICKS = [["서비스 기획자", "arch", 4.4], ["UX 디자이너", "diag", 4.8], ["백엔드 엔지니어", "code", 5.2], ["QA 리드", "crit", 5.6]];
const COUNTED = 2.0, FLY = 0.5, GATHER = 6.4;
// 줄이 1초에 흐르는 길이와, 5초일 때 줄마다의 왼쪽 끝 x. 줄마다 번갈아 반대로 흐릅니다.
const FLOW = 120, STARTS = [-560, -600, -500, -640, -420, -560, -480];
function card(ctx, { field, name }, x, y, w, glow = 0) {
  const color = HUES[FIELDS.indexOf(field) % HUES.length];
  box(ctx, x, y, w, 92, 20, C.white, glow > 0 ? C.yellow : null, 9 * glow);
  box(ctx, x + 18, y + 20, 10, 52, 5, color);
  text(ctx, field, x + 44, y + 35, { size: 22, weight: 700, color: "#526077" });
  text(ctx, name, x + 44, y + 74, { size: 36, weight: 800, color: C.ink });
}
function library(ctx, t) {
  fill(ctx, C.indigo);
  const pitch = 110, top = 385, found = {};
  SHELF.forEach((row, r) => {
    const dir = r % 2 ? 1 : -1, enter = 1 - seg(t, 0.9 + r * 0.09, 2.0 + r * 0.09, ease.expo);
    let x = STARTS[r] + dir * FLOW * (t - 5) - dir * enter * 3600;
    const y = top + r * pitch;
    for (const item of row) {
      const w = Math.max(width(ctx, item.name, 36, 800), width(ctx, item.field, 22, 700)) + 72, pick = PICKS.find(([name]) => name === item.name);
      if (pick) found[item.name] = { item, x, y, w };
      if (x < W && x + w > 0) card(ctx, item, x, y, w, pick ? seg(t, pick[2] - 0.2, pick[2]) * (1 - seg(t, pick[2] + 0.5, pick[2] + 0.9)) : 0);
      x += w + 18;
    }
  });
  // 내 에이전트 풀: 아래에서 올라오는 무대.
  const up = seg(t, 3.7, 4.3, ease.back), floor = lerp(1200, 706, up);
  if (t > 3.7) {
    shadow(ctx, () => box(ctx, 130, floor, W - 260, 600, 44, C.cream), { dy: -6 });
    pill(ctx, "내 에이전트 풀 · 신규 서비스 개발팀", W / 2, floor + 8, (t - 4.0) / 0.4, { bg: C.yellow, size: 36 });
  }
  const won = t > GATHER, spot = (i) => 960 + (i - 1.5) * 395;
  R.begin();
  R.view({ pos: [0, 2.0, 12], look: [0, 1, 0], shift: [0, 262] });
  PICKS.forEach(([, key, at], i) => {
    const after = t - at - FLY, x = (spot(i) - W / 2) / 194.3;
    if (after <= 0) return;
    R.robot(key, {
      x, t, face: -x * 0.05, scale: 0.6 * seg(after, 0, 0.32, ease.back), squash: 0.25 * Math.exp(-after * 7) * Math.cos(after * 22),
      mood: won ? "cheer" : "idle", both: won, raise: won ? seg(t, GATHER, GATHER + 0.25) : 0, much: won ? seg(t, GATHER, GATHER + 0.3) : 1,
    });
  });
  R.draw(ctx);
  PICKS.forEach(([name, , at], i) => {
    const { item, x, y, w } = found[name], after = t - at, k = seg(after, 0, FLY, ease.inout), land = seg(after, FLY + 0.05, FLY + 0.3);
    text(ctx, name, spot(i), 1046, { size: 38, weight: 800, color: C.ink, align: "center", alpha: land });
    if (after <= 0 || after >= FLY + 0.12) return;
    // 고른 카드의 사본이 살짝 떠올랐다가 자리로 내려가며 로봇이 됩니다.
    const cx = x + w / 2, cy = y + 46;
    around(ctx, cx, cy, { dx: (spot(i) - cx) * k, dy: (890 - cy) * k - Math.sin(k * Math.PI) * 60, rot: Math.sin(k * Math.PI) * 0.1 * (i % 2 ? 1 : -1), scale: lerp(1.08, 0.5, k * k), alpha: 1 - seg(after, FLY - 0.02, FLY + 0.12) },
      () => shadow(ctx, () => card(ctx, item, x, y, w, 1)));
  });
  // 숫자가 0 에서 200 까지 오르고, 다 오르면 '이상의' 가 붙습니다.
  const big = 215, side = 132, num = width(ctx, "200", big, 900, undefined, -0.045), unit = width(ctx, "개", side, 900, undefined, -0.045);
  const rest = width(ctx, "이상의", side, 900, undefined, -0.045), left = (W - num - unit - rest - 52) / 2, hit = t - COUNTED;
  const bump = hit > 0 ? 1 + 0.12 * Math.exp(-hit * 8) * Math.cos(hit * 16) : 1, show = seg(t, 0.35, 0.6);
  around(ctx, left + num, 185, { scale: bump * lerp(0.7, 1, show), alpha: show }, () => {
    text(ctx, String(Math.round(200 * seg(t, 0.5, COUNTED, ease.out))), left + num, 200, { size: big, weight: 900, color: C.yellow, align: "right", spacing: -0.045 });
  });
  text(ctx, "개", left + num + 10, 200, { size: side, weight: 900, alpha: show, spacing: -0.045 });
  headline(ctx, "이상의", left + num + unit + 52, 200, t, { size: side, at: COUNTED - 0.15 });
  headline(ctx, "에이전트 라이브러리 제공", W / 2, 345, t, { size: side, align: "center", at: 0.6 });
}

/* 13. 맺음 --------------------------------------------------------------- */
function outro(ctx, t) {
  fill(ctx, C.yellow);
  lineup(ctx, t, { at: -0.3, cheer: 4.0 });
  headline(ctx, "여럿이 토론하고,", W / 2, 235, t, { size: 160, color: C.ink, align: "center", at: 0.7, out: 3.3 });
  headline(ctx, "근거로 결론냅니다", W / 2, 425, t, { size: 160, color: C.ink, align: "center", at: 1.05, out: 3.4 });
  title(ctx, t, 3.8);
}

export const TIMELINE = [
  { id: "problem", name: "문제 제기", dur: 7.6, draw: problem },
  { id: "reveal", name: "로봇 등장·로고", dur: 7.2, draw: reveal, into: ["bubble", 420, 330] },
  { id: "airgap", name: "오프라인 번들", dur: 8, draw: airgap, into: ["left"] },
  { id: "midsize", name: "폐쇄망에서 중형 모델", dur: 12, draw: midsize, into: ["left"] },
  { id: "models", name: "프론티어·System 1 모델", dur: 8, draw: models, into: ["up"] },
  { id: "loadout", name: "에이전트마다 다른 구성", dur: 8.8, draw: loadout, into: ["left"] },
  { id: "library", name: "에이전트 라이브러리", dur: 8, draw: library, into: ["up"] },
  { id: "plan", name: "계획 승인", dur: 7.2, draw: plan, into: ["bubble", 960, 560] },
  { id: "strategies", name: "토론 전략 6가지", dur: 13, draw: strategies, into: ["up"] },
  { id: "verify", name: "실행으로 검증", dur: 9.8, draw: verify, into: ["left"] },
  { id: "evidence", name: "근거 추적", dur: 11, draw: evidence, into: ["bubble", 1400, 780] },
  { id: "resume", name: "끊긴 턴 이어 가기", dur: 8.6, draw: resume, into: ["up"] },
  { id: "outro", name: "맺음", dur: 8, draw: outro, into: ["bubble", 960, 700] },
];
export const CUT = 0.7;
let clock = 0;
for (const s of TIMELINE) { s.start = clock; clock += s.dur; }
export const LENGTH = clock;

// time 초의 화면을 그립니다. 장면이 바뀐 뒤 CUT 초 동안은 앞 장면 위로 새 장면이 들어옵니다.
export function render(ctx, time) {
  const i = Math.max(0, TIMELINE.findLastIndex((s) => time >= s.start)), now = TIMELINE[i], t = time - now.start;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.globalAlpha = 1;
  if (!now.into || t >= CUT) { ctx.save(); now.draw(ctx, t); ctx.restore(); return; }
  const [kind, cx, cy] = now.into, before = TIMELINE[i - 1], k = ease.inout(t / CUT);
  const away = { left: [-W, 0], up: [0, -H] }[kind];
  ctx.save();
  if (away) ctx.translate(away[0] * k * 0.35, away[1] * k * 0.35);
  before.draw(ctx, before.dur + t);
  ctx.restore();
  ctx.save();
  if (away) { ctx.translate(-away[0] * (1 - k), -away[1] * (1 - k)); ctx.beginPath(); ctx.rect(0, 0, W, H); ctx.clip(); }
  else clipBubble(ctx, cx, cy, ease.in(t / CUT));
  now.draw(ctx, t);
  ctx.restore();
}
