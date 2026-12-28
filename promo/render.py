"""MADO 홍보영상 렌더러.

    python promo/render.py preview             브라우저로 미리보기 (Ctrl+C 로 끝냄)
    python promo/render.py stills 3 9.5 40     그 시점(초)의 그림만 out/stills 에 저장
    python promo/render.py video [--fps 30]    프레임을 뽑고 MP4 로 묶음

여기서 나오는 영상에는 소리가 없습니다. 배경음악과 효과음은 이어서 `python promo/sound.py` 가 얹습니다.

로봇은 앱의 `app/ui/stage/stage.js` 를, three.js 는 NiceGUI 에 든 묶음을 그대로 씁니다. 브라우저는 설치된 Chrome 입니다.

같은 PC 에서 로컬 LLM 이 돌고 있을 수 있어 가볍게 돕니다: 우선순위를 낮추고, Chrome 은 하나만 띄우고, 프레임을 디스크에
다 쓴 뒤 Chrome 을 닫고 나서 인코딩합니다. 남은 메모리가 `--min-free` 아래로 내려가면 기다리고, 돌아오지 않으면 멈춥니다.
멈춘 뒤 `video --resume` 으로 이미 뽑은 프레임은 건너뜁니다.
"""

from __future__ import annotations

import argparse
import ctypes
import importlib.util
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "out"
FRAMES = OUT / "frames"
STAGE = ROOT / "app" / "ui" / "stage" / "stage.js"
THREE = Path(importlib.util.find_spec("nicegui").origin).parent / "elements" / "scene" / "dist" / "index.js"
EXPORTS = "\nexport { ARM_DOWN, ARM_UP, Kit, PROPS, Robot, gloss, mesh, roundBox, solid };\n"
BELOW_NORMAL = 0x00004000
TYPES = {".html": "text/html", ".js": "text/javascript"}


class MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
        (name, ctypes.c_ulonglong)
        for name in ("total", "available", "total_page", "available_page", "total_virtual", "available_virtual", "extended")
    ]


def free_mb() -> int:
    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.available // 2**20


def wait_for_memory(floor: int, patience: float = 60) -> None:
    """남은 메모리가 floor(MB) 이상일 때까지 기다립니다. patience 초 안에 돌아오지 않으면 멈춥니다."""
    began = time.monotonic()
    while (free := free_mb()) < floor:
        if time.monotonic() - began > patience:
            raise SystemExit(f"남은 메모리가 {free}MB 라서 멈췄습니다 (기준 {floor}MB). 나중에 --resume 으로 이어 가십시오.")
        time.sleep(1)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # 연결을 이어 씁니다. 프레임마다 새로 맺으면 가끔 끊깁니다.

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path == "/vendor/stage.js":
            self.reply(STAGE.read_bytes() + EXPORTS.encode(), "text/javascript")
        elif path == "/vendor/three.js":
            self.reply(THREE.read_bytes(), "text/javascript")
        else:
            file = (HERE / (path.lstrip("/") or "index.html")).resolve()
            if file.suffix in TYPES and file.is_relative_to(HERE) and file.is_file():
                self.reply(file.read_bytes(), TYPES[file.suffix])
            else:
                self.send_error(404)

    def do_POST(self) -> None:
        folder, _, name = self.path.removeprefix("/shot/").partition("/")
        if folder not in ("frames", "stills") or not name.removesuffix(".jpg").replace("-", "").isalnum():
            self.send_error(400)
            return
        data = self.rfile.read(int(self.headers["Content-Length"]))
        (OUT / folder / name).write_bytes(data)
        self.reply(b"", "text/plain")

    def reply(self, body: bytes, kind: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        pass


def serve(port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    # Chrome 은 6000, 10080 같은 몇몇 포트를 열지 않습니다. 빈 포트를 맡길 때는 그 위의 번호가 나올 때까지 다시 받습니다.
    while not port and server.server_port <= 10080:
        server.server_close()
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/"


def lower_priority() -> None:
    """자신을 낮은 우선순위로. 여기서 띄우는 Chrome 과 ffmpeg 도 물려받습니다."""
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.SetPriorityClass(ctypes.c_void_p(kernel.GetCurrentProcess()), BELOW_NORMAL)


def open_player(page, url: str) -> None:
    page.goto(url)
    page.wait_for_function("window.promo", timeout=30000)


def with_page(work) -> None:
    from playwright.sync_api import sync_playwright

    server, url = serve()
    problems: list[str] = []
    try:
        with sync_playwright() as p:
            args = ["--enable-gpu", "--use-angle=d3d11", "--disable-extensions", "--renderer-process-limit=1"]
            browser = p.chromium.launch(channel="chrome", headless=True, args=args)
            page = browser.new_page(viewport={"width": 640, "height": 420})
            page.on("pageerror", lambda e: problems.append(str(e)))
            page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
            try:
                open_player(page, url)
                work(page)
            finally:
                browser.close()
                for problem in dict.fromkeys(problems):
                    print("화면 오류:", problem)
    finally:
        server.shutdown()


def stills(times: list[float], size: float) -> None:
    (OUT / "stills").mkdir(parents=True, exist_ok=True)

    def work(page) -> None:
        for at in times:
            page.evaluate("([at, name, size]) => promo.shoot(at, name, 0.9, size)", [at, f"stills/{round(at * 100):05d}.jpg", size])

    with_page(work)


def shoot(page, frames: list[int], fps: int, tries: int = 3) -> None:
    from playwright.sync_api import Error

    for left in reversed(range(tries)):
        missing = [i for i in frames if not (FRAMES / f"{i:05d}.jpg").exists()]
        try:
            page.evaluate(
                "async ([list, fps]) => { for (const i of list) await promo.shoot(i / fps, `frames/${String(i).padStart(5, '0')}.jpg`); }",
                [missing, fps],
            )
            return
        except Error as e:
            if not left:
                raise
            print(f"{missing[0]} 프레임부터 다시 시도합니다: {str(e).splitlines()[0]}", flush=True)
            open_player(page, page.url)


def video(fps: int, resume: bool, floor: int, crf: int) -> None:
    if not resume:
        shutil.rmtree(FRAMES, ignore_errors=True)
        if any(FRAMES.glob("*.jpg")):
            raise SystemExit("예전 프레임을 지우지 못했습니다. promo/out/frames 를 연 프로그램을 닫고 다시 해 주십시오.")
    FRAMES.mkdir(parents=True, exist_ok=True)
    wait_for_memory(floor)
    began = time.monotonic()

    def work(page) -> None:
        total = round(page.evaluate("promo.length") * fps)
        todo = [i for i in range(total) if not (FRAMES / f"{i:05d}.jpg").exists()]
        for n in range(0, len(todo), 30):
            wait_for_memory(floor)
            # 보낸 그림이 브라우저에 쌓이지 않게 가끔 페이지를 새로 엽니다.
            if n and n % 240 == 0:
                open_player(page, page.url)
            shoot(page, todo[n:n + 30], fps)
            if n % 300 == 0:
                print(f"{todo[n]}/{total} 프레임 · {time.monotonic() - began:.0f}초 · 남은 메모리 {free_mb()}MB", flush=True)
        write_cues(page.evaluate("promo.scenes"), page.evaluate("promo.length"))

    with_page(work)
    print(f"프레임 완료 · {time.monotonic() - began:.0f}초", flush=True)
    wait_for_memory(floor)
    ffmpeg = next((HERE / ".tools" / "imageio_ffmpeg" / "binaries").glob("ffmpeg*.exe"))
    target = OUT / f"mado_promo_1080p{fps}.mp4"
    subprocess.run([
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-framerate", str(fps), "-i", FRAMES / "%05d.jpg",
        "-vf", "scale=in_range=full:out_range=limited:in_color_matrix=bt601:out_color_matrix=bt709,format=yuv420p",
        "-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-threads", "6", "-rc-lookahead", "20",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-movflags", "+faststart", target,
    ], check=True)
    print(f"{target} · {target.stat().st_size / 2**20:.1f}MB · 모두 {time.monotonic() - began:.0f}초")


def write_cues(scenes: list[dict], length: float) -> None:
    """음악과 효과음을 맞출 때 볼 장면 시각표."""
    rows = "".join(f"| {s['start']:.1f} | {s['start'] + s['dur']:.1f} | {s['name']} |\n" for s in scenes)
    (OUT / "cues.md").write_text(f"# 장면 시각표 (전체 {length:.1f}초)\n\n| 시작 | 끝 | 장면 |\n|---:|---:|---|\n{rows}", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="MADO 홍보영상 렌더러")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("preview").add_argument("--port", type=int, default=8791)
    still = commands.add_parser("stills")
    still.add_argument("times", type=float, nargs="+")
    still.add_argument("--size", type=float, default=0.5)
    movie = commands.add_parser("video")
    movie.add_argument("--fps", type=int, default=30)
    movie.add_argument("--crf", type=int, default=16)
    movie.add_argument("--resume", action="store_true")
    movie.add_argument("--min-free", type=int, default=350, help="남겨 둘 메모리(MB)")
    args = parser.parse_args()
    lower_priority()
    if args.command == "preview":
        server, url = serve(args.port)
        print(url, flush=True)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            server.shutdown()
    elif args.command == "stills":
        stills(args.times, args.size)
    else:
        video(args.fps, args.resume, args.min_free, args.crf)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
