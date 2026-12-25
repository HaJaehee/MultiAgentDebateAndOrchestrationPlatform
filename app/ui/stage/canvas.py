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
.mado-stage { position: relative; width: 100%; height: 100%; overflow: hidden; background: #0b1220; }
.mado-stage canvas { display: block; touch-action: none; cursor: grab; }
.stage-overlay { position: absolute; inset: 0; overflow: hidden; pointer-events: none; }
.stage-tag, .stage-bubble { position: absolute; top: 0; left: 0; will-change: transform; }
.stage-tag { pointer-events: auto; cursor: pointer; padding: 3px 10px; border-radius: 999px; white-space: nowrap;
             font-size: 12px; line-height: 1.5; color: #e2e8f0; background: rgba(15,23,42,.88);
             border: 1px solid var(--actor); }
.stage-tag:hover { background: #1e293b; }
.stage-tag:focus-visible { outline: 2px solid #a5b4fc; outline-offset: 2px; }
.stage-tag[aria-pressed="true"] { background: #e2e8f0; color: #0f172a; }
.stage-bubble { width: 250px; padding: 7px 11px 8px; border-radius: 12px; color: #cbd5e1; opacity: .5;
                background: rgba(15,23,42,.92); border: 1px solid #334155; border-left: 3px solid var(--actor); }
.stage-bubble[hidden] { display: none; }
.stage-bubble.is-live { opacity: 1; color: #f1f5f9; border-color: #fbbf24; border-left-color: var(--actor); }
.stage-bubble.is-failed { border-color: #f87171; }
.stage-bubble.is-failed b { color: #fca5a5; }
.stage-bubble b { display: block; font-size: 11px; line-height: 1.5; color: #94a3b8; }
/* 마지막 세 줄만 보이게 아래로 붙이고 위를 자릅니다. */
.stage-bubble-text { display: flex; flex-direction: column; justify-content: flex-end; max-height: 60px; overflow: hidden;
                     font-size: 13px; line-height: 20px; overflow-wrap: anywhere; }
.stage-bubble-text span { flex-shrink: 0; }
.stage-bubble-text.is-cut { mask-image: linear-gradient(to bottom, transparent, #000 22px); }
.stage-failed { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center;
                justify-content: center; gap: 8px; padding: 24px; text-align: center; color: #cbd5e1; font-size: 14px; }
.stage-hint { position: absolute; left: 12px; bottom: 8px; margin: 0; font-size: 12px; color: #64748b; pointer-events: none; }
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
