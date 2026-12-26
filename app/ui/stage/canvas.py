"""3D 토론장의 캔버스 요소. 그리는 일은 브라우저(`stage.js`)가 하고, 여기서는 장면을 넘기고 클릭을 받습니다.

three.js 는 NiceGUI 가 `ui.scene` 용으로 싣는 묶음을 빌려 씁니다. 따로 설치하거나 내려받을 것이 없는 대신, 묶음의
위치와 내보내는 이름은 NiceGUI 버전을 따라갑니다 (`tests/test_stage.py` 가 확인합니다).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict

import nicegui
from nicegui import ui

# NiceGUI 의 three.js 묶음 폴더.
THREE_DIST = Path(nicegui.__file__).parent / "elements" / "scene" / "dist"

STAGE_CSS = """
.mado-stage { position: relative; width: 100%; height: 100%; overflow: hidden; background: #0b1220; container-type: size; }
.mado-stage canvas { display: block; touch-action: none; cursor: grab; }
.stage-overlay { position: absolute; inset: 0; overflow: hidden; pointer-events: none; }
.stage-tag, .stage-bubble { position: absolute; top: 0; left: 0; will-change: transform; }
.stage-tag { pointer-events: auto; cursor: pointer; padding: 3px 10px; border-radius: 999px; white-space: nowrap;
             font-size: 12px; line-height: 1.5; color: #e2e8f0; background: rgba(15,23,42,.88);
             border: 1px solid var(--actor); }
.stage-tag:hover { background: #1e293b; }
.stage-tag:focus-visible { outline: 2px solid #a5b4fc; outline-offset: 2px; }
.stage-tag[aria-pressed="true"] { background: #e2e8f0; color: #0f172a; }
.stage-tag em { margin-left: 6px; font-style: normal; font-size: 11px; color: #94a3b8; }
.stage-tag[aria-pressed="true"] em { color: #475569; }
.stage-tag em.is-waiting, .stage-tag[aria-pressed="true"] em.is-waiting { padding: 1px 6px; border-radius: 999px;
             color: #451a03; background: #fbbf24; }
.stage-tag small { display: block; font-size: 11px; line-height: 1.45; text-align: center; color: #94a3b8; }
.stage-tag small[hidden], .stage-pad[hidden] { display: none; }
.stage-tag:has(small:not([hidden])) { border-radius: 10px; }
.stage-tag svg { position: absolute; top: -1px; left: -1px; width: calc(100% + 2px); height: calc(100% + 2px); pointer-events: none; }
.stage-tag small.is-running { color: #fcd34d; }
.stage-tag small.is-done { color: #6ee7b7; }
.stage-tag small.is-error { color: #fca5a5; }
.stage-tag[aria-pressed="true"] small { color: #475569; }
.stage-link { position: absolute; top: 0; left: 0; padding: 0 7px; border-radius: 999px; white-space: nowrap; font-size: 11px;
              line-height: 1.6; color: #0f172a; background: #94a3b8; will-change: transform; }
.stage-link.is-consult { background: #38bdf8; }
.stage-pad, .stage-branch { position: absolute; top: 0; left: 0; white-space: nowrap; will-change: transform; }
.stage-pad { translate: -50% -50%; padding: 1px 7px; border-radius: 6px; text-align: center; font-size: 11px; line-height: 1.45;
             color: #94a3b8; background: rgba(11,18,32,.72); }
.stage-pad em { display: block; font-style: normal; color: #cbd5e1; }
.stage-pad em[hidden] { display: none; }
.stage-pad.is-running { color: #fde68a; }
.stage-pad.is-running em { color: #fde68a; }
.stage-pad.is-done { color: #a7f3d0; }
.stage-pad.is-error { color: #fca5a5; }
.stage-branch { translate: -50% -50%; padding: 0 6px; border-radius: 999px; font-size: 11px; line-height: 1.5; color: #94a3b8;
                background: #1e293b; }
.stage-branch.is-taken { color: #0f172a; background: #a5b4fc; }
.stage-branch.is-active { color: #0f172a; background: #fbbf24; }
.stage-bubble { width: 250px; padding: 7px 11px 8px; border-radius: 12px; color: #cbd5e1; opacity: .5;
                background: rgba(15,23,42,.92); border: 1px solid #334155; border-left: 3px solid var(--actor); }
.stage-bubble[hidden] { display: none; }
.stage-bubble.is-live { opacity: 1; color: #f1f5f9; border-color: #fbbf24; border-left-color: var(--actor); }
.stage-bubble.is-failed { border-color: #f87171; }
.stage-bubble.is-failed b { color: #fca5a5; }
.stage-bubble b { display: block; font-size: 11px; line-height: 1.5; color: #94a3b8; }
/* 마지막 세 줄만 보이게 아래로 붙이고 위를 자릅니다. 자리가 모자라면 줄 수(--lines)를 줄입니다. */
.stage-bubble-text { display: flex; flex-direction: column; justify-content: flex-end; overflow: hidden;
                     max-height: calc(var(--lines, 3) * 20px);
                     font-size: 13px; line-height: 20px; overflow-wrap: anywhere; }
.stage-bubble-text span { flex-shrink: 0; }
.stage-bubble-text.is-cut { mask-image: linear-gradient(to bottom, transparent, #000 calc((var(--lines, 3) - 1) * 11px)); }
.stage-bubble small { display: block; margin-top: 3px; font-size: 11px; line-height: 1.5; color: #94a3b8;
                      white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.stage-bubble small[hidden] { display: none; }
.stage-bubble small.is-running { color: #fcd34d; }
.stage-foot { position: absolute; inset: auto 0 0; padding: 0 12px 8px; pointer-events: none; }
.stage-board { width: min(620px, 100%); height: 128px; margin: 0 auto 6px; padding: 7px 14px; border-radius: 10px; overflow: hidden;
               pointer-events: auto; font-size: 12px; line-height: 21px; color: #cbd5e1; background: rgba(15,23,42,.92);
               border: 1px solid #334155; }
.stage-board header { display: flex; gap: 10px; align-items: baseline; color: #94a3b8; }
.stage-board header b { font-size: 12px; color: #e2e8f0; }
.stage-board header small { margin-left: auto; font-size: 11px; }
.stage-board ul { margin: 2px 0 0; padding: 0; list-style: none; }
.stage-board li { display: flex; gap: 8px; align-items: baseline; }
.stage-board li em { flex-shrink: 0; font-style: normal; color: #a5b4fc; }
.stage-board li span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.stage-board li small { flex-shrink: 0; margin-left: auto; font-size: 11px; color: #fcd34d; }
.stage-board li.is-closed span { text-decoration: line-through; color: #64748b; }
.stage-board li.is-closed em { color: #64748b; }
.stage-board li.is-closed small { color: #6ee7b7; }
/* 그래프 무대는 좁은 화면에서 사람들이 다닥다닥 섭니다. 긴 이름은 줄이고(발판 이름과 색으로 알아봅니다) 전체 이름은 말풍선에 둡니다. */
@container (max-width: 700px) {
  .stage-tag:has(small:not([hidden])) { padding: 1px 6px; font-size: 11px; }
  .stage-tag:has(small:not([hidden])) > span { display: block; max-width: 72px; overflow: hidden; text-overflow: ellipsis; }
  .stage-pad, .stage-branch { padding: 0 4px; font-size: 10px; }
}
/* 발언 전문을 연 휴대폰처럼 높이가 모자라면 장부는 개수만 남기고 조작 안내를 숨깁니다. */
@container (max-height: 460px) { .stage-board { height: 36px; } .stage-board ul, .stage-hint { display: none; } }
.stage-failed { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center;
                justify-content: center; gap: 8px; padding: 24px; text-align: center; color: #cbd5e1; font-size: 14px; }
.stage-hint { margin: 0; font-size: 12px; color: #64748b; }
.stage-failed a { color: #a5b4fc; text-decoration: underline; }
"""


class StageCanvas(ui.element, component="stage.js", esm={"nicegui-scene": str(THREE_DIST)}):
    """장면 하나를 그리는 캔버스. `view` 는 `StageState.view()`, `fallback` 은 3D 를 못 쓸 때 안내할 주소입니다."""

    def __init__(self, view: Dict[str, Any], *, fallback: str, on_pick: Callable[[str], Any]) -> None:
        super().__init__()
        self._props["view"] = view
        self._props["fallback"] = fallback
        self.on("pick", lambda e: on_pick(str(e.args)))

    def show(self, view: Dict[str, Any]) -> None:
        self._props["view"] = view
        self.run_method("show", view)

    @staticmethod
    def add_styles() -> None:
        ui.add_css(STAGE_CSS)
