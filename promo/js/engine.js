// 2D 모션그래픽 도구 모음. 모든 함수는 시간(초)을 받아 그 순간의 그림만 그립니다. 상태가 없으므로
// 아무 시점이나 바로 그릴 수 있고, 미리보기와 렌더 결과가 같습니다.
export const W = 1920, H = 1080;

// 로봇의 부위에서 뽑은 색.
export const C = {
  ink: "#0b1220", card: "#0f172a", line: "#2b3a55", slate: "#94a3b8", soft: "#cbd5e1", white: "#ffffff",
  cream: "#fff3df", indigo: "#6366f1", yellow: "#ffcf4a", coral: "#ff6b6b", green: "#34d399", red: "#f87171",
  amber: "#fbbf24", teal: "#0097a7",
};
export const SANS = '"Noto Sans KR", "Malgun Gothic", sans-serif';
export const MONO = '"Cascadia Mono", Consolas, "Noto Sans KR", monospace';

export const clamp = (v, lo = 0, hi = 1) => Math.max(lo, Math.min(hi, v));
export const lerp = (a, b, k) => a + (b - a) * k;
export const ease = {
  linear: (k) => k,
  out: (k) => 1 - (1 - k) ** 3,
  expo: (k) => (k >= 1 ? 1 : 1 - 2 ** (-10 * k)),
  inout: (k) => (k < 0.5 ? 4 * k ** 3 : 1 - (-2 * k + 2) ** 3 / 2),
  in: (k) => k ** 3,
  back: (k) => 1 + 2.4 * (k - 1) ** 3 + 1.4 * (k - 1) ** 2,
};
// a~b 초 사이를 0~1 로. 앞뒤는 0 과 1 로 고정합니다.
export const seg = (t, a, b, f = ease.out) => f(clamp((t - a) / (b - a)));

export function font(ctx, size, weight = 700, family = SANS, spacing = 0) {
  ctx.font = `${weight} ${size}px ${family}`;
  ctx.letterSpacing = `${spacing * size}px`;
}

export function text(ctx, str, x, y, o = {}) {
  const { size = 32, weight = 700, color = C.white, align = "left", alpha = 1, family = SANS, spacing = -0.02 } = o;
  if (alpha <= 0) return 0;
  ctx.save();
  font(ctx, size, weight, family, spacing);
  ctx.globalAlpha *= alpha;
  ctx.fillStyle = color;
  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  const w = ctx.measureText(str).width;
  ctx.fillText(str, x - (align === "center" ? w / 2 : align === "right" ? w : 0), y);
  ctx.restore();
  return w;
}

export function width(ctx, str, size, weight = 700, family = SANS, spacing = -0.02) {
  ctx.save();
  font(ctx, size, weight, family, spacing);
  const w = ctx.measureText(str).width;
  ctx.restore();
  return w;
}

// 큰 제목: 글자가 줄 아래에서 차례로 올라오고, out 이 있으면 위로 빠져나갑니다.
export function headline(ctx, str, x, y, t, o = {}) {
  const { size = 128, color = C.white, align = "left", at = 0, out = Infinity, stagger = 0.028, weight = 900, spacing = -0.045 } = o;
  if (t < at || t > out + 1) return;
  ctx.save();
  font(ctx, size, weight, SANS, spacing);
  ctx.fillStyle = color;
  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  const total = ctx.measureText(str).width;
  const left = x - (align === "center" ? total / 2 : align === "right" ? total : 0);
  ctx.beginPath();
  ctx.rect(left - size, y - size * 1.02, total + size * 2, size * 1.32);
  ctx.clip();
  [...str].forEach((ch, i) => {
    const up = seg(t, at + i * stagger, at + i * stagger + 0.7, ease.expo);
    const off = out === Infinity ? 0 : seg(t, out + i * stagger * 0.4, out + i * stagger * 0.4 + 0.32, ease.in);
    const dy = (1 - up) * size * 1.35 - off * size * 1.35;
    ctx.fillText(ch, left + ctx.measureText(str.slice(0, i)).width, y + dy);
  });
  ctx.restore();
}

export function box(ctx, x, y, w, h, r, fill, stroke, lw = 2) {
  ctx.beginPath();
  ctx.roundRect(x, y, w, h, r);
  if (fill) { ctx.fillStyle = fill; ctx.fill(); }
  if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw; ctx.stroke(); }
}

// 가운데(cx, cy)를 기준으로 키우거나 기울여 그립니다.
export function around(ctx, cx, cy, { scale = 1, sx = 1, sy = 1, rot = 0, alpha = 1, dx = 0, dy = 0 }, draw) {
  if (alpha <= 0 || scale <= 0) return;
  ctx.save();
  ctx.globalAlpha *= alpha;
  ctx.translate(cx + dx, cy + dy);
  ctx.rotate(rot);
  ctx.scale(scale * sx, scale * sy);
  ctx.translate(-cx, -cy);
  draw();
  ctx.restore();
}

// 앱의 인용 표식과 같은 모양: 발언은 [S4], 쟁점은 [I-1].
export function chip(ctx, label, x, y, o = {}) {
  const { size = 30, kind = "speech", scale = 1, align = "left" } = o;
  const look = {
    speech: ["#334155", "#fde68a", null], issue: ["#451a03", "#fbbf24", "#b45309"], closed: ["#064e3b", "#6ee7b7", "#10b981"],
  }[kind];
  const w = width(ctx, label, size, 700, MONO, 0) + size * 0.8, h = size * 1.5;
  const left = align === "center" ? x - w / 2 : x;
  around(ctx, left + w / 2, y, { scale }, () => {
    box(ctx, left, y - h / 2, w, h, size * 0.3, look[0], look[2], 3);
    text(ctx, label, left + w / 2, y + size * 0.36, { size, weight: 700, color: look[1], align: "center", family: MONO, spacing: 0 });
  });
  return { x: left, y: y - h / 2, w, h, cx: left + w / 2, cy: y };
}

// 두 점을 잇는 부드러운 선. k 만큼만 긋고 끝에 점을 찍습니다.
export function wire(ctx, a, b, k, o = {}) {
  const { color = C.amber, lw = 5, bend = 0.5, vertical = false, dot = 9, alpha = 1, dash = null, flow = 0 } = o;
  if (k <= 0 || alpha <= 0) return;
  const [x1, y1] = a, [x2, y2] = b;
  const c1 = vertical ? [x1, lerp(y1, y2, bend)] : [lerp(x1, x2, bend), y1];
  const c2 = vertical ? [x2, lerp(y2, y1, bend)] : [lerp(x2, x1, bend), y2];
  const at = (u) => [0, 1].map((i) => (1 - u) ** 3 * a[i] + 3 * (1 - u) ** 2 * u * c1[i] + 3 * (1 - u) * u ** 2 * c2[i] + u ** 3 * b[i]);
  ctx.save();
  ctx.globalAlpha *= alpha;
  ctx.strokeStyle = ctx.fillStyle = color;
  ctx.lineWidth = lw;
  ctx.lineCap = "round";
  if (dash) { ctx.setLineDash(dash); ctx.lineDashOffset = -flow; }
  ctx.beginPath();
  for (let i = 0; i <= 48; i++) { const p = at((i / 48) * k); i ? ctx.lineTo(...p) : ctx.moveTo(...p); }
  ctx.stroke();
  if (dot) { ctx.beginPath(); ctx.arc(...at(k), dot, 0, 7); ctx.fill(); }
  ctx.restore();
}

// 로고의 말풍선 (app/ui/static/favicon.svg). 가운데는 (16, 14.5) 입니다.
const BUBBLE = new Path2D("M16 3C8.82 3 3 8.148 3 14.5c0 3.23 1.487 6.155 3.924 8.273L5 28.5l6.398-1.828c1.442.538 3.037.828 4.602.828 7.18 0 13-5.148 13-11.5S23.18 3 16 3z");
export function logo(ctx, cx, cy, size, { fill = C.indigo, dots = C.white, talk = -1 } = {}) {
  ctx.save();
  ctx.translate(cx, cy);
  ctx.scale(size / 32, size / 32);
  ctx.translate(-16, -15.5);
  ctx.fillStyle = fill;
  ctx.fill(BUBBLE);
  ctx.fillStyle = dots;
  [10, 16, 22].forEach((x, i) => {
    const hop = talk < 0 ? 0 : Math.max(0, Math.sin(talk * 7 - i * 0.9)) * 1.8;
    ctx.beginPath();
    ctx.arc(x, 14.5 - hop, 1.8, 0, 7);
    ctx.fill();
  });
  ctx.restore();
}
// 말풍선이 (cx, cy)에서 자라 화면을 덮습니다. 그 안에만 다음 장면을 그립니다.
export function clipBubble(ctx, cx, cy, k) {
  const s = 1 + k * 128, p = new Path2D();
  p.addPath(BUBBLE, new DOMMatrix([s, 0, 0, s, cx - 16 * s, cy - 14.5 * s]));
  ctx.clip(p);
}

// 앱의 발언 카드와 같은 구성의 카드.
export function speech(ctx, x, y, w, o) {
  const { name, color, tag, lines, h = 190, t = 9, size = 34 } = o;
  const k = seg(t, 0, 0.55, ease.back);
  around(ctx, x + w / 2, y + h / 2, { scale: lerp(0.86, 1, k), alpha: seg(t, 0, 0.2), dy: (1 - k) * 60 }, () => {
    shadow(ctx, () => box(ctx, x, y, w, h, 22, C.card, C.line, 2));
    ctx.fillStyle = color;
    ctx.beginPath(); ctx.arc(x + 48, y + 48, 22, 0, 7); ctx.fill();
    text(ctx, name, x + 84, y + 59, { size: 30, weight: 800 });
    if (tag) chip(ctx, tag, x + w - 100, y + 48, { size: 26 });
    let left = Math.floor(clamp((t - 0.25) / 0.9) * lines.join("").length);
    lines.forEach((line, i) => {
      text(ctx, line.slice(0, Math.max(0, left)), x + 30, y + 122 + i * size * 1.45, { size, weight: 500, color: "#e2e8f0" });
      left -= line.length;
    });
  });
}
export function shadow(ctx, draw, { color = "rgba(11,18,32,.28)", blur = 40, dy = 16 } = {}) {
  ctx.save();
  ctx.shadowColor = color; ctx.shadowBlur = blur; ctx.shadowOffsetY = dy;
  draw();
  ctx.restore();
}
export function fill(ctx, color) { ctx.fillStyle = color; ctx.fillRect(0, 0, W, H); }
export function check(ctx, cx, cy, r, k, color = C.green) {
  if (k <= 0) return;
  around(ctx, cx, cy, { scale: ease.back(clamp(k)) }, () => {
    ctx.fillStyle = color;
    ctx.beginPath(); ctx.arc(cx, cy, r, 0, 7); ctx.fill();
    ctx.strokeStyle = C.ink; ctx.lineWidth = r * 0.24; ctx.lineCap = ctx.lineJoin = "round";
    ctx.beginPath(); ctx.moveTo(cx - r * 0.42, cy + r * 0.04); ctx.lineTo(cx - r * 0.1, cy + r * 0.36); ctx.lineTo(cx + r * 0.46, cy - r * 0.32); ctx.stroke();
  });
}
