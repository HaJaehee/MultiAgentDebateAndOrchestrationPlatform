"""발언 카드 안의 도구 호출 아코디언 하나: 결과 배지, 보안 판정, 인자·출력, 쓰기 도구의 파일 변경 (ADR-066)."""

import json
from typing import Any, Callable, Dict, Optional, Tuple

from nicegui import run, ui

from app.mcp.policy import OUTCOME_LABELS, describe_verdict, tool_outcome
from app.ui.components.chat_feed.common import OUTCOME_STYLES
from app.ui.components.diff_viewer import UNIFIED, change_summary, render_change

# (발언자 키, 발언 ID, 발언 안 도구 순번). 파일 변경 내역 창이 어느 호출을 보여 줄지 정합니다.
ToolOwner = Tuple[str, str, int]
OpenChange = Callable[[str, str, int], Any]


def render_tool_accordion(
    tc: Dict[str, Any],
    owner: Optional[ToolOwner] = None,
    on_open_change: Optional[OpenChange] = None,
) -> None:
    """단일 도구 호출의 접이식 카드를 렌더링합니다.

    `on_open_change` 가 있고 `owner` 를 알면 쓰기 도구 카드에 파일 변경 내역 창을 여는 버튼을 둡니다.
    """
    tool_name = tc.get("tool_name", "unknown_tool")
    status = tc.get("status", "success")
    args = tc.get("arguments", {})
    output = tc.get("output", "")
    # 쓰기 도구의 파일 변경 정보 (ADR-066). 헤더에 파일 경로와 변경 줄 수를 표시해 카드를 펼치지 않고도 수정 내역을 파악할 수 있게 합니다.
    change = tc.get("file_change") if isinstance(tc.get("file_change"), dict) else None

    # 제목 줄은 결과 하나(배지), 본문 첫 줄은 판정 하나. 같은 사실을 여러 자리에서
    # 다른 말로 되풀이하지 않습니다 (`policy.describe_verdict` 주석 참고).
    security = tc.get("security") or {}
    outcome = tool_outcome(status, security)
    badge_color, icon, icon_color = OUTCOME_STYLES[outcome]
    verdict = describe_verdict(security)
    with ui.expansion().classes("w-full mcp-tool-accordion text-xs") as expansion:
        with expansion.add_slot("header"):
            with ui.row().classes("items-center gap-2 flex-nowrap flex-grow min-w-0"):
                ui.icon(icon, size="xs").classes(f"{icon_color} flex-shrink-0")
                if change is not None:
                    ui.label(str(change.get("path") or tool_name)).classes(
                        "font-mono text-slate-200 truncate min-w-0 flex-grow"
                    ).tooltip(tool_name)
                    ui.label(change_summary(change)).classes(
                        "font-mono text-[11px] text-slate-400 whitespace-nowrap flex-shrink-0"
                    )
                else:
                    ui.label(tool_name).classes("font-mono text-slate-200 truncate min-w-0 flex-grow")
                ui.badge(OUTCOME_LABELS[outcome], color=badge_color).props("dense")
        with ui.column().classes("p-2 gap-2 bg-slate-950/60 rounded"):
            if change is not None:
                _render_change_section(expansion, change, owner, on_open_change)
            if verdict:
                with ui.row().classes("items-baseline gap-2 w-full flex-nowrap"):
                    ui.label("판정").classes("font-semibold text-slate-400 flex-shrink-0")
                    ui.label(verdict).classes("text-slate-300 break-all min-w-0")

            ui.label("인자").classes("font-semibold text-slate-400 mt-1")
            args_str = json.dumps(args, indent=2, ensure_ascii=False) if isinstance(args, dict) else str(args)
            ui.code(args_str, language="json").classes("w-full text-xs")

            ui.label("출력").classes("font-semibold text-slate-400 mt-1")
            with ui.scroll_area().classes("w-full max-h-32 bg-black/40 p-2 rounded text-slate-300 font-mono text-[11px]"):
                ui.label(output).classes("mcp-tool-output")


def _render_change_section(
    expansion: ui.expansion,
    change: Dict[str, Any],
    owner: Optional[ToolOwner],
    on_open_change: Optional[OpenChange],
) -> None:
    """쓰기 도구 카드 내부의 `변경` 영역을 렌더링합니다. diff 본문은 카드를 처음 펼칠 때 생성합니다.

    지난 대화를 불러올 때 쓰기 카드 수십 개의 diff HTML을 한꺼번에 생성하면 렌더링이 지연되기 때문입니다.
    피드 폭이 좁으므로 여기서는 통합(Unified) 뷰만 표시하고, 좌우(Split) 비교는 파일 변경 내역 창에서 제공합니다.
    """
    with ui.row().classes("w-full items-center gap-2 no-wrap"):
        ui.label("변경").classes("font-semibold text-slate-400 flex-grow")
        if on_open_change is not None and owner is not None and owner[1]:
            key, message_id, n = owner
            ui.button(
                "파일 변경 내역 창", icon="open_in_new",
                on_click=lambda: on_open_change(key, message_id, n),
            ).props("flat dense no-caps size=11px color=teal-4").tooltip(
                "이 호출의 파일 변경 내역을 새 창에서 좌우 비교로 확인합니다 (진행 중이면 새 쓰기도 목록에 실시간으로 추가됩니다)"
            )
    box = ui.html('<div class="mado-diff-empty">변경 내역을 불러오는 중…</div>').classes(
        "w-full max-h-96 overflow-auto bg-slate-950/80 border border-slate-800 rounded"
    )
    drawn = {"done": False}

    async def draw(opened: bool) -> None:
        if not opened or drawn["done"]:
            return
        drawn["done"] = True
        html = await run.io_bound(render_change, change, UNIFIED)
        if html is not None and not box.is_deleted:
            box.set_content(html)

    expansion.on_value_change(lambda e: draw(bool(e.value)))
