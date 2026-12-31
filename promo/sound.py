"""MADO 홍보영상의 배경음악과 효과음.

    python promo/sound.py [--fps 60] [--music 0] [--sfx 0]    음악·효과음을 만들어 영상에 얹음 (숫자는 dB 가감)

외부 음원 없이 numpy 로 모두 합성합니다. 영상은 다시 인코딩하지 않고 그대로 복사하므로 화면은 바뀌지 않습니다.
장면의 순서와 길이는 js/scenes.js 의 TIMELINE 에서 읽습니다. 음악(SONG)과 효과음(cues_*)은 장면마다 따로 적혀 있어
장면 순서를 바꿔도 따라갑니다. 장면 길이를 바꾸면 SONG 의 박자 합도 맞춰야 하고, 어긋나면 알려 주고 멈춥니다.

박자는 150BPM 입니다. 장면이 바뀌는 시각이 모두 0.2초(8분음표)의 배수라서 장면마다 첫 박에서 새로 시작합니다.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
SR = 48000
BEAT = 0.4
STEP = BEAT / 4  # 16분음표
TARGET = -14.0  # LUFS. 유튜브가 맞추는 크기입니다.
CEILING = 10 ** (-2.2 / 20)
rng = np.random.default_rng(7)


def timeline() -> dict[str, tuple[float, float]]:
    """장면 id -> (시작, 길이)."""
    found = re.findall(r'\{ id: "(\w+)", name: "[^"]*", dur: ([\d.]+)', (HERE / "js" / "scenes.js").read_text(encoding="utf-8"))
    out, clock = {}, 0.0
    for name, dur in found:
        out[name] = (round(clock, 3), float(dur))
        clock += float(dur)
    return out


# ---------------------------------------------------------------- 소리의 재료
def hz(note: str) -> float:
    names = {"C": 0, "Db": 1, "D": 2, "Eb": 3, "E": 4, "F": 5, "Gb": 6, "G": 7, "Ab": 8, "A": 9, "Bb": 10, "B": 11}
    name, octave = re.fullmatch(r"([A-G]b?)(\d)", note).groups()
    return 440.0 * 2 ** ((names[name] + 12 * (int(octave) + 1) - 69) / 12)


def ts(dur: float) -> np.ndarray:
    return np.arange(int(dur * SR)) / SR


def edge(x: np.ndarray, attack: float = 0.002, release: float = 0.01) -> np.ndarray:
    """양 끝을 부드럽게 해 딸깍 소리를 없앱니다."""
    n = x.shape[-1]
    a, r = min(n // 2, int(attack * SR)), min(n // 2, int(release * SR))
    env = np.ones(n)
    if a:
        env[:a] = np.linspace(0, 1, a)
    if r:
        env[-r:] *= np.linspace(1, 0, r)
    return x * env


def band(x: np.ndarray, lo: float = 0, hi: float = 0, order: int = 2) -> np.ndarray:
    """lo 아래와 hi 위를 완만하게 깎습니다."""
    n = x.shape[-1]
    size = 2 ** int(np.ceil(np.log2(n + 2048)))
    f = np.fft.rfftfreq(size, 1 / SR)
    gain = np.ones_like(f)
    if hi:
        gain /= np.sqrt(1 + (f / hi) ** (2 * order))
    if lo:
        gain /= np.sqrt(1 + (lo / np.maximum(f, 1e-3)) ** (2 * order))
    return np.fft.irfft(np.fft.rfft(x, size) * gain, size)[..., :n]


def glide(path: np.ndarray, shape=np.sin) -> np.ndarray:
    return shape(2 * np.pi * np.cumsum(path) / SR)


def noise(dur: float, stereo: bool = False) -> np.ndarray:
    n = int(dur * SR)
    return rng.standard_normal((2, n) if stereo else n) * 0.35


def saw(f: float, t: np.ndarray, phase: float) -> np.ndarray:
    dt = f / SR
    p = (f * t + phase) % 1
    y = 2 * p - 1
    a, b = p < dt, p > 1 - dt
    x = p[a] / dt
    y[a] -= 2 * x - x * x - 1
    x = (p[b] - 1) / dt
    y[b] -= x * x + 2 * x + 1
    return y


def sweep(dur: float, start: float, end: float, peak: float = 0.6, width: float = 0.55, curve: float = 1.0) -> np.ndarray:
    """잡음의 중심 음높이가 start 에서 end 로 움직이는 소리. peak 는 가장 커지는 때(0~1)입니다."""
    src, t = noise(dur, True), np.linspace(0, 1, int(dur * SR))
    centre = np.log(start) + (np.log(end) - np.log(start)) * t**curve
    out = np.zeros_like(src)
    for f in np.geomspace(min(start, end) * 0.6, min(16000, max(start, end) * 1.6), 14):
        out += band(src, f * 0.8, f * 1.25, 2) * np.exp(-(((np.log(f) - centre) / width) ** 2))
    env = np.where(t < peak, (t / peak) ** 2, ((1 - t) / (1 - peak)) ** 1.6)
    return out * env


def bell(f: float, dur: float = 0.8, bright: float = 1.6, ratio: float = 2.0) -> np.ndarray:
    t = ts(dur)
    return edge(np.sin(2 * np.pi * f * t + bright * np.exp(-t / 0.07) * np.sin(2 * np.pi * f * ratio * t)) * np.exp(-t / (dur * 0.3)))


def pluck(f: float, dur: float = 0.5) -> np.ndarray:
    t, out = ts(dur), 0
    for k in range(1, 13):
        if f * k < 12000:
            out = out + np.sin(2 * np.pi * f * k * t + k) / k * np.exp(-t * (5 + 3.2 * k))
    return edge(out)


def pop(f: float, dur: float = 0.13) -> np.ndarray:
    t = ts(dur)
    return edge(glide(f * (0.55 + 0.75 * np.minimum(1, t / 0.05) ** 0.6)) * np.exp(-t / 0.035))


def thud(f: float = 95, dur: float = 0.28, click: float = 0.25) -> np.ndarray:
    t = ts(dur)
    return edge(glide(f * (0.55 + 0.9 * np.exp(-t / 0.03))) * np.exp(-t / 0.07) + click * band(noise(dur), 300, 2500) * np.exp(-t / 0.012))


def tick(f: float = 3200, dur: float = 0.03) -> np.ndarray:
    t = ts(dur)
    return edge((np.sin(2 * np.pi * f * t) * 0.6 + band(noise(dur), 2000, 9000)) * np.exp(-t / 0.005), 0.0005)


def chirp(notes: list[str], each: float = 0.09) -> np.ndarray:
    """로봇의 짧은 말소리."""
    out = []
    for note in notes:
        t = ts(each)
        path = hz(note) * (0.86 + 0.14 * np.minimum(1, t / 0.03)) * (1 + 0.012 * np.sin(2 * np.pi * 28 * t))
        out.append(edge(glide(path) + 0.35 * glide(path * 2) + 0.18 * glide(path * 3), 0.006, 0.03))
    return np.concatenate(out)


def crash(dur: float = 2.2) -> np.ndarray:
    return edge(band(noise(dur, True), 3500, 13000) * np.exp(-ts(dur) / (dur * 0.22)), 0.001, 0.2)


def boom(dur: float = 1.1) -> np.ndarray:
    t = ts(dur)
    return edge(np.tanh(1.8 * glide(38 + 75 * np.exp(-t / 0.05)) * np.exp(-t / 0.3)), 0.002, 0.1)


class Bus:
    def __init__(self, length: float) -> None:
        self.x = np.zeros((2, int(length * SR) + 1))

    def add(self, sound: np.ndarray, at: float, gain: float = 1.0, pan: float = 0.0) -> None:
        start = round(at * SR)
        if start < 0:
            sound, start = sound[..., -start:], 0
        n = min(sound.shape[-1], self.x.shape[1] - start)
        if n <= 0:
            return
        angle = (pan + 1) * np.pi / 4
        side = np.array([[np.cos(angle)], [np.sin(angle)]]) * np.sqrt(2)
        self.x[:, start:start + n] += gain * side * sound[..., :n]


def reverb(x: np.ndarray, seconds: float, lo: float = 300, hi: float = 6500) -> np.ndarray:
    t = ts(seconds)
    ir = band(np.random.default_rng(3).standard_normal((2, t.size)) * np.exp(-t * 6.9 / seconds), lo, hi)
    ir /= np.sqrt((ir**2).sum(1, keepdims=True))
    size = 2 ** int(np.ceil(np.log2(x.shape[1] + t.size)))
    return np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(ir, size), size)[:, : x.shape[1]]


def echo(x: np.ndarray, delay: float, feedback: float = 0.35, times: int = 4) -> np.ndarray:
    out, n = np.zeros_like(x), round(delay * SR)
    for k in range(1, times + 1):
        out[:, n * k:] += feedback**k * (x if k % 2 else x[::-1])[:, : x.shape[1] - n * k]
    return out


# ---------------------------------------------------------------- 음악
# 내림마장조. 화음마다 [베이스, 화음의 음들, 주선율(16분음표 자리, 음)].
CHORDS = {
    "Ab": ("Ab1", ["Ab3", "C4", "Eb4", "G4"], [(0, "C5"), (3, "Eb5"), (6, "G5"), (10, "F5"), (12, "Eb5"), (14, "C5")]),
    "Bb": ("Bb1", ["Bb3", "D4", "F4", "C5"], [(0, "D5"), (3, "F5"), (6, "Bb5"), (10, "G5"), (12, "F5"), (14, "D5")]),
    "Gm": ("G1", ["G3", "Bb3", "D4", "F4"], [(0, "D5"), (3, "G5"), (6, "Bb5"), (10, "G5"), (12, "F5"), (14, "D5")]),
    "Cm": ("C2", ["G3", "C4", "Eb4", "Bb4"], [(0, "Eb5"), (3, "G5"), (6, "C6"), (10, "Bb5"), (12, "G5"), (14, "F5")]),
    "Eb": ("Eb2", ["G3", "Bb3", "Eb4", "F4"], [(0, "G5"), (3, "Bb5"), (6, "Eb6"), (10, "D6"), (12, "Bb5"), (14, "G5")]),
    "Fm": ("F1", ["Ab3", "C4", "F4", "G4"], [(0, "C5"), (3, "F5"), (6, "Ab5"), (10, "G5"), (12, "F5"), (14, "C5")]),
    "G": ("G1", ["G3", "B3", "D4", "F4"], [(0, "D5"), (3, "G5"), (6, "B5"), (10, "G5"), (12, "F5"), (14, "D5")]),
}
# 악기: p 튕기는 소리 · c 잔잔한 화음 · S 두꺼운 화음 · b 베이스 · k 북 · h 심벌 · t 째깍 · m 주선율 · f 몰아치는 북
#       r 다음 마디로 차오르는 소리 · ! 첫 박의 강조
FULL = "pSbkhm"
SONG: dict[str, list[tuple[float, str, str]]] = {
    "problem": [(4, "Cm", "pc"), (4, "Ab", "pct"), (3.75, "Fm", "pct"), (7.25, "Bb", "cr")],
    "reveal": [(4, "Ab", "pbh!"), (4, "Bb", "pbhk"), (2, "Bb", "pfr"), (4, "Eb", FULL + "!"), (4, "Cm", FULL)],
    "airgap": [(4, "Ab", FULL + "!"), (4, "Bb", FULL), (4, "Gm", FULL), (4, "Cm", FULL), (4, "Bb", "pcr")],
    "midsize": [(4, "Cm", "bct!"), (4, "Ab", "bctkh"), (4, "Eb", "bcpkh"), (3, "Bb", "bcpfr"),
                (4, "Ab", FULL + "!"), (4, "Bb", FULL), (4, "Gm", FULL), (3, "Cm", "Sbkr")],
    "models": [(4, "Eb", "pSbkh!"), (4, "Bb", "pSbkh"), (4, "Cm", FULL), (4, "Ab", FULL), (4, "Bb", "pcr")],
    "loadout": [(4, "Cm", "pcb!"), (3, "Ab", "pcbkh"), (3, "Eb", "pcbkh"), (3, "Fm", "pSbkh"), (3, "Bb", "pSbkhr"), (4, "Eb", FULL + "!"), (2, "Bb", "Sbr")],
    "library": [(5, "Cm", "pcbr!"), (4, "Ab", FULL + "!"), (3, "Eb", "pSbkh"), (4, "Fm", "pSbkhr"), (4, "Bb", FULL + "!")],
    "plan": [(4, "Ab", "pc!"), (4, "Eb", "pch"), (4, "Bb", "pcr"), (4, "Ab", FULL + "!"), (2, "Bb", "Sbf")],
    "strategies": [(4, "Cm", "pSbkh!"), (4, "Ab", "pSbkh"), (4, "Eb", "pSbkh"), (4, "Bb", "pSbkh"), (2, "Bb", "pfr"),
                   (4, "Ab", FULL + "!"), (4, "Bb", FULL), (4, "Gm", FULL), (2.5, "Cm", "cr")],
    "verify": [(4, "Cm", "bt!"), (4, "Ab", "btc"), (4, "Fm", "btch"), (5, "G", "btcr"), (4, "Eb", FULL + "!"), (3.5, "Ab", FULL)],
    "evidence": [(4, "Ab", "pb"), (4, "Eb", "pb"), (4, "Cm", "pbh"), (3, "Bb", "pbhr"),
                 (4, "Ab", "pcbkhm!"), (4, "Bb", "pcbkhm"), (4.5, "Eb", "pcbkhr")],
    "resume": [(4, "Cm", "pSbkh!"), (4, "Ab", "pSbkh"), (2.5, "Ab", ""), (3, "Bb", "cr"), (4, "Ab", FULL + "!"), (4, "Bb", FULL + "f")],
    "outro": [(4, "Ab", "pcbkh!"), (4, "Bb", "pcbkhm"), (2, "Bb", "pfr"), (4, "Eb", FULL + "!"), (6, "Eb", "e")],
}
# 음악이 끊기는 자리: 장면, 시작, 다시 들리는 때, 테이프가 늘어지듯 멈추는지.
STOPS = [("problem", 4.7, 4.95, False), ("resume", 2.9, 4.2, True)]


def riser(dur: float) -> np.ndarray:
    n = int(dur * SR)
    k = np.linspace(0, 1, n)
    tone = glide(hz("Bb3") * 2 ** (k**2)) + 0.4 * glide(hz("Bb4") * 2 ** (k**2))
    return edge(sweep(dur, 500, 9000, peak=0.97, curve=1.4) * 1.5 + 0.05 * tone * k**2, 0.01, 0.02)


def stab(notes: list[str], dur: float, open_to: float) -> np.ndarray:
    t, out = ts(dur), np.zeros((2, int(dur * SR)))
    for note in notes:
        for d in (-0.13, -0.08, -0.03, 0, 0.04, 0.09, 0.14):
            angle = (np.clip(d * 6, -0.9, 0.9) * rng.choice([-1, 1]) + 1) * np.pi / 4
            out += saw(hz(note) * 2 ** (d / 12), t, rng.random()) * np.array([[np.cos(angle)], [np.sin(angle)]])
    return band(out, 180, open_to, 2) / 9


def compose(scenes: dict[str, tuple[float, float]], length: float) -> np.ndarray:
    drums, low, wide, keys, tops = (Bus(length) for _ in range(5))
    kicks: list[float] = []
    t = ts(0.32)
    kick = edge(np.tanh(1.6 * glide(47 + 130 * np.exp(-t / 0.022)) * np.exp(-t / 0.11)) + 0.12 * band(noise(0.32), 2500) * np.exp(-t / 0.004), 0.001)
    t = ts(0.3)
    snare = edge(band(noise(0.3), 900, 9500) * np.exp(-t / 0.075) * 1.3 + 0.45 * glide(185 + 60 * np.exp(-t / 0.02)) * np.exp(-t / 0.05), 0.001)
    clap = sum(np.pad(band(noise(0.2), 1100, 7000) * np.exp(-ts(0.2) / 0.03), (int(d * SR), 960 - int(d * SR))) for d in (0, 0.009, 0.019))
    hat = edge(band(noise(0.06), 7500) * np.exp(-ts(0.06) / 0.014), 0.0005)
    ride = edge(band(noise(0.22), 7000) * np.exp(-ts(0.22) / 0.06), 0.0005)
    for scene, bars in SONG.items():
        at, dur = scenes[scene]
        total = sum(beats for beats, _, _ in bars) * BEAT
        if abs(total - dur) > 1e-6:
            raise SystemExit(f"{scene} 장면은 {dur}초인데 음악이 {total:.1f}초입니다. SONG 의 박자를 맞춰 주십시오.")
        for beats, chord, parts in bars:
            root, notes, tune = CHORDS[chord]
            steps, span = round(beats * 4), beats * BEAT
            full = "S" in parts
            if "!" in parts:
                tops.add(crash(), at, 0.22)
                drums.add(boom(), at, 0.35)
                if "k" not in parts:
                    drums.add(kick, at, 0.8)
            if "e" in parts:  # 끝맺음: 화음을 울린 채 둡니다.
                ring = np.exp(-ts(span) / 0.75)
                wide.add(edge(stab([*notes, "Eb5"], span, 4200) * ring, 0.004, 0.3), at, 0.55)
                low.add(edge(np.sin(2 * np.pi * hz(root) * ts(span)) * ring, 0.004, 0.3), at, 0.55)
                for i, note in enumerate(("Eb5", "G5", "Bb5", "Eb6")):
                    keys.add(bell(hz(note), 2.0), at + i * STEP, 0.3, (-0.4, 0.4)[i % 2])
                drums.add(kick, at, 0.9)
                tops.add(crash(2.4), at, 0.22)
                kicks.append(at)
            if "p" in parts:
                line = [*notes, *(n[:-1] + str(int(n[-1]) + 1) for n in notes)]
                order = (0, 2, 4, 3, 5, 4, 6, 3)
                for i in range(0, steps, 1 if full else 2):
                    k = order[(i if full else i // 2) % 8]
                    keys.add(pluck(hz(line[k])), at + i * STEP, (0.2 if full else 0.34) * (1 if i % 4 == 0 else 0.72), 0.55 * np.sin(i * 1.9))
            if "c" in parts:
                wide.add(edge(stab(notes, span + 0.12, 900), 0.12, 0.16), at, 0.3)
            if full:
                for i, long in ((0, 3), (3, 3), (6, 3), (10, 2), (12, 2), (14, 2)):
                    if i < steps:
                        d = min(long, steps - i) * STEP
                        wide.add(edge(stab(notes, d, 5200) * (0.55 + 0.45 * np.exp(-ts(d) / 0.1)), 0.004, 0.03), at + i * STEP, 0.55)
            if "b" in parts:
                # 북이 있으면 북과 함께, 째깍거리는 긴장 구간은 8분음표로 두근거리고, 나머지는 여리게 짚습니다.
                if "k" in parts:
                    hits, loud, fade = ((0, 5), (6, 3), (10, 5)), 0.5, 9.0
                elif "t" in parts:
                    hits, loud, fade = tuple((i, 2) for i in range(0, steps, 2)), 0.42, 0.11
                else:
                    hits, loud, fade = ((0, 6), (6, 2), (8, 6)), 0.34, 0.45
                for i, long in hits:
                    if i < steps:
                        d = min(long, steps - i) * STEP
                        tone = np.sin(2 * np.pi * hz(root) * ts(d)) * np.exp(-ts(d) / fade)
                        low.add(edge(np.tanh(3 * tone) * 0.5 + tone * 0.2, 0.006, 0.03), at + i * STEP, loud)
            if "k" in parts:
                for i in range(steps):
                    if i % 16 in (0, 6, 10):
                        drums.add(kick, at + i * STEP, 0.95 if i % 16 == 0 else 0.75)
                        kicks.append(at + i * STEP)
                    if i % 16 == 8:
                        drums.add(snare, at + i * STEP, 0.62)
                        drums.add(clap, at + i * STEP, 0.4)
            if "h" in parts:
                for i in range(0, steps):
                    if i % 2 == 0 or (full and i % 16 in (13, 15)):
                        tops.add(ride if i % 8 == 4 else hat, at + i * STEP, 0.26 if i % 4 == 0 else 0.17, 0.25)
            if "t" in parts:
                for i in range(0, steps, 2):
                    tops.add(tick(2300 if i % 4 else 3100), at + i * STEP, 0.3 if i % 4 == 0 else 0.18, -0.3)
            if "m" in parts:
                for i, note in tune:
                    if i < steps:
                        keys.add(bell(hz(note), 0.55, 1.1), at + i * STEP, 0.42, -0.12)
                        keys.add(bell(hz(note) * 2, 0.3, 0.4), at + i * STEP, 0.1, 0.3)
            if "f" in parts:
                for i in range(max(0, steps - 8), steps):
                    drums.add(snare, at + i * STEP, 0.14 + 0.38 * ((i - steps + 9) / 8) ** 1.5)
            if "r" in parts:
                long = min(span, 3.2)
                tops.add(riser(long), at + span - long, 0.5)
            at += span
    # 큰북이 울릴 때마다 화음과 베이스가 잠깐 물러납니다.
    duck, dip = np.ones(low.x.shape[1]), 1 - 0.72 * np.exp(-ts(0.34) / 0.1)
    for k in kicks:
        a = round(k * SR)
        n = min(dip.size, duck.size - a)
        duck[a:a + n] = np.minimum(duck[a:a + n], dip[:n])
    keys.x += echo(band(keys.x, 400, 5000), 3 * STEP * 2) * 0.55
    dry = drums.x + low.x * (0.35 + 0.65 * duck) + wide.x * duck + keys.x * (0.5 + 0.5 * duck) + tops.x
    music = dry + reverb(keys.x * 0.8 + wide.x * duck * 0.45 + drums.x * 0.08, 1.9) * 0.3
    for scene, off, on, tape in STOPS:
        a, b, end = (round((scenes[scene][0] + s) * SR) for s in (off, on, off + (0.5 if tape else 0.04)))
        n = end - a
        k = np.arange(n) / n
        if tape:
            source = a + np.cumsum((1 - k) ** 1.3)
            music[:, a:end] = [np.interp(source, np.arange(a, end), ch[a:end]) for ch in music]
        music[:, a:end] *= 1 - k**3
        music[:, end:b] = 0
        music[:, b:b + 480] *= np.linspace(0, 1, 480)
    return music


# ---------------------------------------------------------------- 효과음
# 시각은 scenes.js 의 장면 안 시각과 같은 값입니다. 음높이가 있는 소리는 음악과 같은 조로 맞췄습니다.
class Sfx(Bus):
    base = 0.0

    def play(self, sound: np.ndarray, t: float, gain: float, pan: float = 0.0) -> None:
        self.add(sound, self.base + t, gain, pan)

    def pop(self, t: float, note: str = "Bb4", gain: float = 0.5, pan: float = 0.0) -> None:
        self.play(pop(hz(note)), t, gain, pan)

    def swish(self, t: float, gain: float = 0.32, up: bool = True) -> None:
        self.play(sweep(0.42, *((700, 4200) if up else (4200, 700)), peak=0.35), t, gain)

    def chime(self, t: float, notes: list[str], gap: float = 0.07, gain: float = 0.36, pan: float = 0.0) -> None:
        for i, note in enumerate(notes):
            self.play(bell(hz(note), 0.7, 1.0, 3.0), t + i * gap, gain, pan)

    def slide(self, vertical: bool = False) -> None:
        """장면이 밀려 들어옵니다. 전환은 0.35초쯤에 가장 빠릅니다."""
        wind = sweep(0.75, *((350, 5200) if vertical else (450, 3600)), peak=0.48)
        if not vertical:
            k = np.linspace(0, 1, wind.shape[1])
            wind = wind * np.array([0.35 + 0.65 * k, 1 - 0.65 * k])  # 오른쪽에서 왼쪽으로
        self.play(wind, 0, 1.15)

    def bubble(self) -> None:
        """말풍선이 자라 화면을 덮습니다."""
        t = ts(0.5)
        self.play(edge(glide(160 * 2 ** (2.4 * (t / 0.5) ** 1.5)) * np.sin(np.pi * t / 0.5) ** 0.7), 0.02, 0.34)
        self.play(sweep(0.75, 300, 3800, peak=0.65), 0, 0.85)

    def cheer(self, t: float) -> None:
        for i, (notes, pan) in enumerate(((["G5", "C6"], -0.6), (["Bb5", "Eb6"], 0.35), (["Eb5", "Bb5"], -0.3), (["F5", "Bb5"], 0.6), (["Bb4", "Eb5"], 0))):
            self.play(chirp(notes, 0.1), t + i * 0.045, 0.13, pan)

    def lineup(self, at: float) -> None:
        # ROW 의 자리와 떨어지는 때. 0.42초 뒤에 땅에 닿습니다.
        for x, t0, f in ((-3.5, 0.55, 120), (1.75, 0.72, 110), (-1.75, 0.9, 115), (3.5, 1.06, 105), (0, 1.3, 78)):
            self.play(thud(f), at + t0 + 0.42, 0.62 if x else 0.85, x / 5)
            self.play(chirp(["Eb5"] if x else ["Bb4", "Eb5"], 0.06), at + t0 + 0.47, 0.09, x / 5)

    def hit(self, t: float, gain: float = 0.8) -> None:
        """장면의 큰 순간. 낮은 울림은 음악의 '!' 가 맡고 여기서는 부딪는 소리만 보탭니다."""
        self.play(thud(130, 0.35, 0.8), t, gain)
        self.play(crash(1.6), t, gain * 0.3)

    def click(self, t: float) -> None:
        self.play(tick(1700, 0.04), t, 0.9)
        self.play(tick(2600, 0.03), t + 0.075, 0.55)

    def typing(self, t: float, chars: int, rate: float, f: float = 2400, gain: float = 0.22) -> None:
        for i in range(0, chars, 2):
            self.play(tick(f * rng.uniform(0.85, 1.15)), t + i / rate, gain * rng.uniform(0.7, 1), rng.uniform(-0.2, 0.2))


def problem(s: Sfx) -> None:
    s.pop(0.27, "Eb5", 0.55, 0.4)
    s.pop(1.02, "Bb4", 0.5, -0.4)
    s.typing(1.9, 22, 26)
    s.swish(2.75, 0.4)
    s.swish(3.0)
    s.swish(3.35)
    crackle = np.zeros(int(0.5 * SR))
    for at, size in ((0, 1.0), (0.035, 0.7), (0.06, 0.5), (0.11, 0.45), (0.17, 0.3), (0.26, 0.2)):
        burst = band(noise(0.09), 900, 8000) * np.exp(-ts(0.09) / 0.012) * size
        a = int(at * SR)
        crackle[a:a + burst.size] += burst
    s.play(crackle, 4.7, 1.7)
    s.play(thud(70, 0.5, 0.6), 4.7, 1.0)
    for i, (note, pan) in enumerate((("Bb4", 0.4), ("Db5", 0.6), ("E5", 0.3))):
        s.pop(5.02 + i * 0.25, note, 0.62, pan)


def reveal(s: Sfx) -> None:
    s.bubble()
    s.lineup(0)
    s.swish(1.0)
    s.swish(1.35)
    s.swish(3.5, 0.3)
    s.hit(4.0)
    s.cheer(4.3)


def airgap(s: Sfx) -> None:
    s.slide()
    s.play(thud(90), 0.42, 0.6, 0.5)
    for i, note in enumerate(("Eb4", "G4", "Bb4", "C5", "Eb5", "G5")):
        s.pop(1.03 + i * 0.12, note, 0.42, 0.25 + 0.2 * (i % 3))
    for i, note in enumerate(("Eb4", "F4", "G4", "Bb4", "C5", "Eb5")):  # 부품이 상자에 떨어짐
        s.play(thud(150 + 8 * i, 0.2, 0.5), 3.35 + i * 0.3, 0.5, 0.45)
        s.play(bell(hz(note), 0.35, 0.8, 3.0), 3.35 + i * 0.3, 0.22, 0.45)
    s.play(thud(75, 0.4, 0.9), 5.38, 1.0, 0.45)
    s.pop(5.45, "Bb4", 0.4, 0.5)
    s.pop(5.75, "Eb4", 0.35, 0.45)
    s.play(thud(85), 6.18, 0.7, 0.45)
    s.play(sweep(1.5, 300, 5000, peak=0.85, curve=1.6), 6.5, 0.9, 0.5)


def midsize(s: Sfx) -> None:
    s.slide()
    for i in range(3):  # 서버가 쌓임
        s.play(thud(80 + 14 * i, 0.35, 0.8), 0.77 + i * 0.16, 0.8)
        s.play(bell(hz(("Eb4", "G4", "Bb4")[i]), 0.25, 2.2, 3.7), 0.77 + i * 0.16, 0.12)
    s.pop(1.25, "Eb5", 0.4)
    t = ts(0.6)
    s.play(edge(glide(hz("Eb3") * 2 ** (1.0 * (t / 0.6) ** 0.5)) * np.sin(np.pi * t / 0.6) * 0.8), 1.55, 0.3)
    for i, (x, notes) in enumerate(((-0.6, ["G5", "Bb5"]), (-0.3, ["F5", "Bb5"]), (0.3, ["Bb5", "C6"]), (0.6, ["Bb5", "Eb6"]))):
        s.play(tick(2800), 1.6 + i * 0.12, 0.35, x)
        s.play(chirp(notes, 0.07), 2.0 + i * 0.12, 0.16, x)
    s.swish(6.0, 0.4)
    for i, (note, pan) in enumerate((("Eb4", -0.5), ("G4", 0), ("Bb4", 0.5))):
        s.pop(6.42 + i * 0.3, note, 0.45, pan)
    for i, pan in enumerate((-0.5, 0)):  # 막대가 줄어듦
        t = ts(0.8)
        s.play(edge(glide(hz("Eb5") * 2 ** (-1.2 * t / 0.8)) * np.sin(np.pi * t / 0.8) ** 0.5, 0.02, 0.1), 7.0 + i * 0.3, 0.13, pan)
        s.chime(7.62 + i * 0.3, ["Bb5"], gain=0.3, pan=pan)
    for i, note in enumerate(("Eb5", "F5", "G5", "Bb5", "C6", "Eb6", "F6", "G6")):
        s.play(bell(hz(note), 0.25, 0.6, 3.0), 7.65 + i * 0.12, 0.17, 0.3 + 0.05 * i)


def models(s: Sfx) -> None:
    s.slide(vertical=True)
    s.swish(0.4)
    s.swish(2.4)
    # BRAINS 의 블록이 머리에 얹히면 로봇이 깨어납니다. 프론티어 모델은 낮고 묵직하게, System 1 모델은 짧고 빠르게 울립니다.
    for x, at, note, voice in ((-0.7, 1.2, "Eb4", ["G5", "Bb5"]), (-0.4, 1.6, "G4", ["Bb5", "C6"]), (-0.1, 2.0, "Bb4", ["Bb5", "Eb6"])):
        s.play(thud(105, 0.3, 0.6), at, 0.75, x)
        s.play(bell(hz(note), 0.5, 0.9, 3.0), at, 0.26, x)
        s.play(chirp(voice, 0.07), at + 0.12, 0.15, x)
    for x, at, note in ((0.4, 3.2, "Bb5"), (0.7, 3.6, "Eb6")):
        s.play(thud(150, 0.2, 0.6), at, 0.65, x)
        s.chime(at, [note, note], 0.06, 0.28, x)
        s.play(chirp([note], 0.05), at + 0.12, 0.15, x)
    s.pop(1.83, "Eb5", 0.35, -0.4)
    s.pop(3.83, "G5", 0.35, 0.5)


def loadout(s: Sfx) -> None:
    s.slide()
    s.swish(0.4)
    for i in range(4):
        s.pop(0.85 + i * 0.08, ("Eb4", "G4", "Bb4", "C5")[i], 0.6, -0.6 + 0.4 * i)
    # SLOTS 의 네 줄. 줄마다 왼쪽 로봇부터 0.1초 간격으로 채워지고, 모델·도구·스킬·멀티모달이 서로 다른 소리를 냅니다.
    for i in range(4):
        pan = -0.6 + 0.4 * i
        s.play(thud(105 + 6 * i, 0.26, 0.6), 1.6 + i * 0.1, 0.6, pan)
        s.play(bell(hz(("Eb4", "G4", "Bb4", "Eb5")[i]), 0.45, 0.9, 3.0), 1.6 + i * 0.1, 0.26, pan)
        s.play(tick(1900 + 150 * i, 0.05), 2.8 + i * 0.1, 0.6, pan)
        s.play(bell(hz(("Bb4", "Eb5", "F5", "G5")[i]), 0.3, 2.0, 3.7), 2.8 + i * 0.1, 0.22, pan)
        s.play(sweep(0.16, 1800, 6500, peak=0.4), 4.0 + i * 0.1, 0.55, pan)
        s.pop(4.03 + i * 0.1, ("C5", "F5", "Ab5", "C6")[i], 0.4, pan)
        s.play(chirp([("F5", "Bb5"), ("Bb5", "D6"), ("D5", "F5"), ("F5", "D6")][i], 0.07), 5.2 + i * 0.1, 0.17, pan)
        s.play(bell(hz(("F5", "Bb5", "D6", "F6")[i]), 0.35, 0.6, 3.0), 5.2 + i * 0.1, 0.18, pan)
    s.hit(6.4, 0.6)
    s.cheer(6.5)


def library(s: Sfx) -> None:
    s.slide(vertical=True)
    # 숫자가 처음에는 빠르게, 끝으로 갈수록 천천히 오릅니다. 화면의 200 * (1 - (1 - k)^3) 이 10 씩 느는 때입니다.
    for i in range(1, 20):
        k = 1 - (1 - i / 20) ** (1 / 3)
        s.play(bell(hz(("Eb5", "F5", "G5", "Bb5", "C6")[i % 5]) * (1 if i < 10 else 2), 0.12, 0.8, 3.0), 0.5 + 1.5 * k, 0.4, -0.3 + 0.03 * i)
    s.swish(0.6)
    s.swish(1.0, 0.4)
    s.swish(1.35, 0.4, up=False)
    s.hit(2.0, 0.7)
    s.chime(2.02, ["Eb5", "G5", "Bb5", "Eb6"], 0.05, 0.34)
    s.swish(3.7, 0.45)
    s.pop(4.05, "Bb4", 0.5)
    # PICKS: 카드를 고르고, 날아가고, 로봇이 되어 내려섭니다.
    for i, (note, voice) in enumerate((("Eb5", ["Eb5", "G5"]), ("F5", ["F5", "Bb5"]), ("G5", ["G5", "Bb5"]), ("Bb5", ["Bb5", "Eb6"]))):
        at, pan = 4.4 + i * 0.4, -0.6 + 0.4 * i
        s.pop(at, note, 0.5, pan)
        s.play(sweep(0.45, 900, 4200, peak=0.6), at + 0.05, 0.4, pan)
        s.play(thud(110 + 6 * i, 0.26, 0.6), at + 0.5, 0.65, pan)
        s.play(chirp(voice, 0.07), at + 0.56, 0.17, pan)
    s.hit(6.4, 0.6)
    s.cheer(6.5)


def plan(s: Sfx) -> None:
    s.bubble()
    s.swish(0.4)
    s.swish(0.7)
    s.pop(1.05, "Eb4", 0.5, 0.4)
    for i, note in enumerate(("Eb5", "F5", "G5")):
        s.pop(1.72 + i * 0.35, note, 0.36, 0.4)
    s.pop(2.82, "Bb4", 0.3, 0.3)
    s.click(4.6)
    s.chime(4.78, ["Eb5", "G5", "Bb5", "Eb6"], 0.15, 0.42, 0.3)


def strategies(s: Sfx) -> None:
    s.slide(vertical=True)
    for i in range(5):
        s.play(thud(110), 0.47 + i * 0.07, 0.35, -0.6 + 0.3 * i)
    # FORMS 의 다섯 전략. 차례로 잇는 전략(chain)은 음도 차례로, 디베이트는 두 음이 주고받듯 울립니다.
    notes = ("Eb5", "G5", "Bb5", "Eb6")
    for i, gap in enumerate((0.13, 0, 0.13, 0, 0)):
        at = 0.4 + i * 1.35
        if i:
            s.swish(at, 0.42)
        s.chime(at + 0.42, list(notes if i != 1 else ("Bb4", "F5") * 2), 0.1 if i == 1 else gap, 0.24 if gap or i == 1 else 0.15)
    at = 0.4 + 5 * 1.35
    s.hit(at + 0.05, 0.5)
    s.swish(at, 0.42)
    for i, note in enumerate(("Eb4", "G4", "Bb4", "C5", "Eb5")):
        s.pop(at + 0.38 + i * 0.22, note, 0.45, -0.6 + 0.3 * i)
    for i in range(6):
        s.play(sweep(0.36, 1200, 5200, peak=0.8), at + 1.1 + i * 0.22, 0.3, -0.5 + 0.2 * i)
        s.chime(at + 1.46 + i * 0.22, [("G5", "Bb5", "C6", "Eb6", "F5", "G6")[i]], gain=0.2, pan=-0.5 + 0.2 * i)


def verify(s: Sfx) -> None:
    s.slide()
    s.swish(0.35)
    s.swish(0.65)
    s.pop(0.75, "Eb4", 0.4, 0.4)
    for at, ok in ((1.1, False), (2.6, False), (6.0, True)):
        s.pop(at, "Bb4", 0.35, 0.4)
        for i in range(6):
            s.play(bell(1400 + 90 * (i % 3), 0.05, 0.3), at + 0.12 + i * 0.11, 0.13, 0.4)
        if ok:
            s.hit(at + 0.8, 0.6)
            s.chime(at + 0.82, ["Eb5", "G5", "Bb5", "Eb6"], 0.08, 0.42, 0.2)
            s.cheer(at + 0.95)
        else:  # 실패: 낮게 두 번
            for i, f in enumerate((hz("G3"), hz("Gb3"))):
                t = ts(0.17)
                s.play(edge(band(np.sign(np.sin(2 * np.pi * f * t)) + 0.6 * np.sign(np.sin(2 * np.pi * f * 1.06 * t)), 0, 1900), 0.004, 0.03), at + 0.8 + i * 0.19, 0.3, 0.3)
    s.play(thud(60, 0.5, 1.2), 4.38, 1.15)  # 계획 재설계 도장
    s.play(crash(0.9), 4.38, 0.3)


def evidence(s: Sfx) -> None:
    s.bubble()
    s.swish(0.3)
    for at, voice in ((0.9, ("G4", "Bb4", "G4", "C5", "Bb4")), (2.1, ("Bb4", "Eb5", "C5", "Eb5", "Bb4")), (4.2, ("Eb4", "G4", "F4", "Bb4", "G4"))):
        s.pop(at + 0.03, "Eb5", 0.45, -0.45)
        for i, note in enumerate(voice * 2):  # 로봇이 조잘조잘 말함
            s.play(chirp([note], 0.06), at + 0.27 + i * 0.09, 0.15, -0.4)
    s.chime(3.12, ["Bb5", "Gb5"], 0.1, 0.38, -0.05)
    s.chime(5.36, ["Bb5", "Eb6"], 0.08, 0.38, -0.05)
    s.pop(6.05, "Eb4", 0.5, 0.45)
    for i, note in enumerate(("Eb5", "G5", "Bb5")):
        s.pop(6.53 + i * 0.3, note, 0.32, 0.4)
        s.play(sweep(0.6, 900, 5000, peak=0.8), 7.6 + i * 0.35, 0.42, 0.1)
        s.chime(8.16 + i * 0.35, [("Eb5", "G5", "Bb5")[i], ("G5", "Bb5", "Eb6")[i]], 0.02, 0.3, -0.35)


def resume(s: Sfx) -> None:
    s.slide(vertical=True)
    s.swish(0.35)
    for i in range(5):
        s.pop(0.25 + i * 0.07, ("Eb4", "F4", "G4", "Bb4", "C5")[i], 0.3, -0.6 + 0.3 * i)
    for at, note, pan in ((0.9, "Eb5", -0.6), (1.7, "F5", -0.3), (6.0, "G5", 0), (6.4, "Bb5", 0.3), (6.8, "Eb6", 0.6)):
        s.chime(at, [note], gain=0.4, pan=pan)
    t = ts(0.7)
    s.play(edge(glide(520 * 2 ** (-4.2 * (t / 0.7) ** 0.7)) * (1 - t / 0.7) + 0.2 * band(noise(0.7), 200, 3000) * np.exp(-t / 0.03), 0.002, 0.1), 2.9, 0.75)
    t = ts(0.6)
    s.play(edge(glide(90 * 2 ** (2.6 * (t / 0.6) ** 0.8)) * np.sin(np.pi * t / 0.6) ** 0.6, 0.01, 0.1), 4.15, 0.5)
    s.swish(4.4)
    s.pop(4.6, "Bb4", 0.45)
    s.click(5.28)
    s.hit(5.42, 0.45)
    s.cheer(7.05)


def outro(s: Sfx) -> None:
    s.bubble()
    s.lineup(-0.3)
    s.swish(0.7)
    s.swish(1.05)
    s.swish(3.3, 0.3)
    s.hit(4.0)
    s.cheer(4.1)


# ---------------------------------------------------------------- 마무리
def ffmpeg_path() -> Path:
    return next((HERE / ".tools" / "imageio_ffmpeg" / "binaries").glob("ffmpeg*.exe"))


def save(path: Path, x: np.ndarray) -> None:
    with wave.open(str(path), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(SR)
        f.writeframes((np.clip(x.T, -1, 1) * 32767).astype("<i2").tobytes())


def loudness(path: Path) -> float:
    log = subprocess.run([ffmpeg_path(), "-hide_banner", "-nostats", "-i", path, "-af", "ebur128", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stderr
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", log)[-1])


def limit(x: np.ndarray, window: float = 0.004) -> np.ndarray:
    """꼭대기가 CEILING 을 넘지 않게 그 둘레만 살짝 누릅니다."""
    need = np.minimum(1, CEILING / np.maximum(np.abs(x).max(0), 1e-9))
    n = int(window * SR) | 1
    wide = np.lib.stride_tricks.sliding_window_view(np.pad(need, n // 2, constant_values=1), n).min(1)
    smooth = np.convolve(np.pad(wide, n // 2, mode="edge"), np.ones(n) / n, "valid")
    return x * np.minimum(smooth, need)


def main() -> None:
    parser = argparse.ArgumentParser(description="MADO 홍보영상의 배경음악과 효과음")
    parser.add_argument("--fps", type=int, default=60)
    parser.add_argument("--music", type=float, default=0, help="음악 크기 가감(dB)")
    parser.add_argument("--sfx", type=float, default=0, help="효과음 크기 가감(dB)")
    args = parser.parse_args()
    video = OUT / f"mado_promo_1080p{args.fps}.mp4"
    if not video.exists():
        raise SystemExit(f"{video} 가 없습니다. 먼저 render.py video --fps {args.fps} 로 영상을 뽑아 주십시오.")
    scenes = timeline()
    length = sum(dur for _, dur in scenes.values())
    makers = {f.__name__: f for f in (problem, reveal, airgap, midsize, models, loadout, library, plan, strategies, verify, evidence, resume, outro)}
    if missing := set(scenes) ^ set(SONG) | set(scenes) ^ set(makers):
        raise SystemExit(f"소리가 없거나 사라진 장면이 있습니다: {', '.join(sorted(missing))}")
    music = compose(scenes, length) * 0.62 * 10 ** (args.music / 20)
    effects = Sfx(length)
    for name, (start, _) in scenes.items():
        effects.base = start
        makers[name](effects)
    sfx = (effects.x + reverb(effects.x, 0.9) * 0.14) * 0.8 * 10 ** (args.sfx / 20)
    # 효과음이 크게 울리는 동안 음악이 조금 물러납니다.
    level = np.convolve(np.abs(sfx).max(0), np.ones(2400) / 2400, "same")
    music = music * (1 - 0.4 * np.clip(level / 0.22, 0, 1))
    tail = np.ones(music.shape[1])
    tail[-int(0.25 * SR):] = np.linspace(1, 0, int(0.25 * SR))
    music, sfx = music * tail, sfx * tail
    # 목표 크기에 맞춘 뒤 꼭대기를 누릅니다. 누르면 조금 작아지므로 두 번 맞춥니다.
    gain, mix = 0.5, OUT / "mix.wav"
    for _ in range(3):
        save(mix, limit((music + sfx) * gain))
        gain *= 10 ** ((TARGET - loudness(mix)) / 20)
    save(mix, limit((music + sfx) * gain))
    save(OUT / "music.wav", limit(music * gain))
    save(OUT / "sfx.wav", limit(sfx * gain))
    target = OUT / f"mado_promo_1080p{args.fps}_sound.mp4"
    subprocess.run([ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "error", "-i", video, "-i", mix, "-map", "0:v", "-map", "1:a",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-t", f"{length:.3f}", "-movflags", "+faststart", target], check=True)
    print(f"{target} · {target.stat().st_size / 2**20:.1f}MB · {loudness(mix):.1f} LUFS")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
