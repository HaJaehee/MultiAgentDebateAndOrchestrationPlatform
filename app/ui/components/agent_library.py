"""에이전트 라이브러리 UI 컴포넌트 — 검색·필터 목록(`LibraryBrowser`)과 풀 복사 확인 창(`CopyDialog`).

로스터의 '라이브러리에서 추가' 창과 관리 페이지(`/agent-library`)가 함께 사용합니다. 파일 입출력은
`app/agents/library.py`가, conf.json 기록은 `RosterService`가 담당합니다.
"""

from __future__ import annotations

import logging
from typing import Awaitable, Callable, Dict, List, Optional, Sequence, Set, Tuple

from nicegui import ui

from app.agents.base import style_for_agent
from app.agents.host_tools import host_tool_switches
from app.agents.library import (
    LibraryAgent,
    LibraryFilter,
    LibraryIssue,
    LibraryView,
    advanced_fields,
    missing_references,
    plan_copies,
)
from app.config import BARE_KEY_PATTERN
from app.orchestration.roster_service import RosterService
from app.ui.components.roster.common import STANCE_COLORS, STANCE_LABELS

logger = logging.getLogger(__name__)

PAGE_SIZE = 20
MAX_TAG_BADGES = 4


def agent_avatar(agent: LibraryAgent, size: str = "sm") -> None:
    style = style_for_agent(agent.key, agent.card_color, agent.icon)
    ui.avatar(style["avatar"], color=style["color"], text_color="white", size=size)


def render_issues(container: ui.element, issues: Sequence[LibraryIssue]) -> None:
    """읽지 못한 파일·항목을 안내하는 접이식 패널. 문제가 없으면 숨깁니다."""
    container.clear()
    container.set_visibility(bool(issues))
    if not issues:
        return
    with container, ui.expansion(
        f"읽지 못한 라이브러리 파일·항목 {len(issues)}건 (나머지 항목은 정상적으로 사용할 수 있습니다)", icon="warning",
    ).classes("w-full bg-amber-950/40 border border-amber-800/60 rounded-lg text-amber-200 text-xs"):
        with ui.column().classes("w-full gap-1 p-2 max-h-[30vh] overflow-y-auto"):
            for issue in issues:
                where = " · ".join(part for part in (issue.file, issue.key) if part)
                ui.label(f"{where}: {issue.message}" if where else issue.message).classes(
                    "text-[12px] text-amber-100/90 break-all"
                )


class LibraryBrowser:
    """검색어·분야·태그·진영·파일 조건으로 필터링하고, 여러 에이전트를 선택하는 목록 컴포넌트."""

    def __init__(
        self,
        *,
        on_selection_changed: Callable[[], None],
        row_actions: Optional[Callable[[LibraryAgent], None]] = None,
        page_size: int = PAGE_SIZE,
    ):
        self.on_selection_changed = on_selection_changed
        self.row_actions = row_actions
        self.page_size = page_size
        self.view = LibraryView()
        self.filter = LibraryFilter()
        self.selected_ids: Set[str] = set()
        self._shown: List[LibraryAgent] = []
        self._page = 1
        # 코드에서 선택 컨트롤 값을 변경하는 동안 활성화해, 변경 이벤트로 목록이 중복 렌더링되지 않도록 합니다.
        self._syncing = False

    # ------------------------------------------------------------ 그리기

    def build(self) -> None:
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            self.query_in = ui.input(
                placeholder="이름, 역할, 태그, 시스템 프롬프트 검색 (공백으로 구분 시 모두 포함)",
                on_change=lambda e: self._set("query", e.value or ""),
            ).props("outlined dense dark clearable debounce=250").classes("flex-grow min-w-[240px] text-xs")
            with self.query_in.add_slot("prepend"):
                ui.icon("search", size="xs")
            self.category_in = self._select("분야", "모든 분야", "category", "w-40")
            self.stance_in = self._select("진영", "모든 진영", "stance", "w-32")
            self.file_in = self._select("파일", "모든 파일", "file", "w-44")
            self.tags_in = ui.select(
                [], label="태그 (모두 포함)", multiple=True, with_input=True, value=[],
                on_change=lambda e: self._set("tags", list(e.value or [])),
            ).props("outlined dense dark options-dense use-chips clearable").classes("min-w-[180px] text-xs")
        with ui.row().classes("w-full items-center gap-2"):
            self.count_label = ui.label("").classes("text-[12px] text-slate-400 flex-grow")
            ui.button("검색 결과 모두 선택", on_click=self._select_all_shown).props(
                "flat dense no-caps color=indigo-4").classes("text-[11px]")
            ui.button("선택 해제", on_click=self._clear_selection).props(
                "flat dense no-caps color=grey-5").classes("text-[11px]")
            ui.button("필터 초기화", icon="filter_alt_off", on_click=self.reset_filter).props(
                "flat dense no-caps color=grey-5").classes("text-[11px]")
        self.list_box = ui.column().classes("w-full gap-1.5")
        self.pager_box = ui.row().classes("w-full justify-center")

    def _select(self, label: str, all_label: str, field: str, width: str) -> ui.select:
        return ui.select(
            {"": all_label}, value="", label=label, on_change=lambda e: self._set(field, e.value or ""),
        ).props("outlined dense dark options-dense").classes(f"{width} text-xs")

    def _set(self, field: str, value: object) -> None:
        if self._syncing:
            return
        setattr(self.filter, field, value)
        self._page = 1
        self.render()

    def set_view(self, view: LibraryView) -> None:
        """다시 불러온 라이브러리로 목록을 갱신합니다. 유효한 선택 상태와 필터 조건은 유지합니다."""
        self.view = view
        self.selected_ids &= {a.id for a in view.agents}
        files = list(dict.fromkeys(a.file for a in view.agents))
        self._syncing = True
        try:
            for element, field, all_label, options in (
                (self.category_in, "category", "모든 분야", {c: c for c in view.categories}),
                (self.stance_in, "stance", "모든 진영", dict(STANCE_LABELS)),
                (self.file_in, "file", "모든 파일", {f: f for f in files}),
            ):
                if getattr(self.filter, field) not in options:
                    setattr(self.filter, field, "")
                element.set_options({"": all_label, **options}, value=getattr(self.filter, field))
            tags = view.tags
            self.filter.tags = [t for t in self.filter.tags if t in tags]
            self.tags_in.set_options(tags, value=list(self.filter.tags))
        finally:
            self._syncing = False
        self.render()
        self.on_selection_changed()

    def reset_filter(self) -> None:
        self._syncing = True
        try:
            self.query_in.set_value("")
            for element in (self.category_in, self.stance_in, self.file_in):
                element.set_value("")
            self.tags_in.set_value([])
        finally:
            self._syncing = False
        self.filter = LibraryFilter()
        self._page = 1
        self.render()

    def render(self) -> None:
        self._shown = self.filter.apply(self.view.agents)
        pages = max(1, (len(self._shown) + self.page_size - 1) // self.page_size)
        self._page = min(max(1, self._page), pages)
        self.list_box.clear()
        with self.list_box:
            if not self.view.agents:
                ui.label("라이브러리에 등록된 에이전트가 없습니다.").classes("text-xs text-slate-500 py-4")
            elif not self._shown:
                ui.label("검색 조건에 맞는 에이전트가 없습니다.").classes("text-xs text-slate-500 py-4")
            start = (self._page - 1) * self.page_size
            for agent in self._shown[start:start + self.page_size]:
                self._render_row(agent)
        self.pager_box.clear()
        if pages > 1:
            with self.pager_box:
                ui.pagination(1, pages, value=self._page, direction_links=True, on_change=self._go).props(
                    "max-pages=7 color=indigo-6 dark")
        self._update_count()

    def _go(self, event) -> None:
        self._page = int(event.value or 1)
        self.render()

    def _render_row(self, agent: LibraryAgent) -> None:
        """목록의 한 행을 그립니다. 예상치 못한 값으로 오류가 나더라도 해당 행만 오류 안내로 대체하고 나머지는 계속 그립니다."""
        row = ui.row().classes(
            "w-full items-center gap-2 no-wrap px-2 py-1.5 rounded-lg bg-slate-900/70 border border-slate-800"
        )
        try:
            with row:
                ui.checkbox(
                    value=agent.id in self.selected_ids, on_change=lambda e, i=agent.id: self._toggle(i, bool(e.value)),
                ).props("dense dark color=indigo-4")
                agent_avatar(agent)
                with ui.column().classes("gap-0 flex-grow min-w-0 cursor-pointer").on(
                    "click", lambda _, a=agent: self._open_detail(a)
                ):
                    with ui.row().classes("items-center gap-1.5 no-wrap min-w-0 w-full overflow-hidden"):
                        ui.label(agent.name).classes("text-[13px] font-semibold text-slate-100 truncate")
                        ui.label(agent.key).classes("text-[11px] font-mono text-slate-500 truncate")
                    ui.label(agent.role).classes("text-[12px] text-slate-400 truncate w-full")
                with ui.row().classes("items-center gap-1 flex-wrap justify-end max-w-[45%] max-md:hidden"):
                    ui.badge(agent.category, color="indigo-9").props("dense").classes("text-[11px]")
                    ui.badge(STANCE_LABELS[agent.stance], color=STANCE_COLORS[agent.stance]).props("dense").classes(
                        "text-[11px]")
                    for tag in agent.tags[:MAX_TAG_BADGES]:
                        ui.badge(tag, color="blue-grey-9").props("dense").classes("text-[11px]")
                    if len(agent.tags) > MAX_TAG_BADGES:
                        ui.badge(f"+{len(agent.tags) - MAX_TAG_BADGES}", color="blue-grey-9").props("dense").classes(
                            "text-[11px]")
                if self.row_actions is not None:
                    self.row_actions(agent)
        except Exception as exc:  # noqa: BLE001 - 항목 하나 때문에 화면이 비면 안 됩니다
            logger.error("Could not render the library agent %s: %s", agent.id, exc, exc_info=True)
            row.clear()
            with row:
                ui.label(f"{agent.id} 항목을 표시하지 못했습니다.").classes("text-[12px] text-amber-300")

    def _open_detail(self, agent: LibraryAgent) -> None:
        with self.list_box.client.content, ui.dialog() as dialog, ui.card().classes(
            "p-4 w-[640px] max-w-full bg-slate-900 text-white border border-slate-700 gap-2"
        ):
            with ui.row().classes("items-center gap-2.5 no-wrap"):
                agent_avatar(agent, "md")
                with ui.column().classes("gap-0 min-w-0"):
                    ui.label(agent.name).classes("text-base font-bold")
                    ui.label(f"{agent.key} · {agent.file}").classes("text-[11px] font-mono text-slate-500")
            ui.label(agent.role).classes("text-[13px] text-slate-300")
            extra = [k for k in advanced_fields(agent.block) if not k.lstrip().startswith("//")]
            for label, value in (
                ("분야", agent.category), ("태그", ", ".join(agent.tags)), ("진영", STANCE_LABELS[agent.stance]),
                ("도구 서버", ", ".join(agent.servers)), ("스킬", ", ".join(agent.skills)),
                ("추가 설정", ", ".join(extra)),
            ):
                with ui.row().classes("w-full gap-2 no-wrap text-[12px]"):
                    ui.label(label).classes("w-20 shrink-0 text-slate-500")
                    ui.label(value or "없음").classes("text-slate-200 break-all")
            ui.label("시스템 프롬프트").classes("text-[12px] text-slate-500")
            ui.label(agent.system_prompt or "(비어 있음)").classes(
                "w-full text-[12px] text-slate-200 whitespace-pre-wrap max-h-[45vh] overflow-y-auto "
                "bg-slate-950/60 rounded-lg p-2"
            )
            with ui.row().classes("w-full justify-end"):
                ui.button("닫기", on_click=dialog.close).props("flat color=grey")
        dialog.on("hide", dialog.delete)
        dialog.open()

    # ------------------------------------------------------------ 선택

    @property
    def selected(self) -> List[LibraryAgent]:
        return [a for a in self.view.agents if a.id in self.selected_ids]

    def _toggle(self, agent_id: str, value: bool) -> None:
        (self.selected_ids.add if value else self.selected_ids.discard)(agent_id)
        self._update_count()
        self.on_selection_changed()

    def _select_all_shown(self) -> None:
        self.selected_ids |= {a.id for a in self._shown}
        self.render()
        self.on_selection_changed()

    def _clear_selection(self) -> None:
        self.selected_ids.clear()
        self.render()
        self.on_selection_changed()

    def _update_count(self) -> None:
        self.count_label.set_text(
            f"{len(self._shown)}개 표시 / 전체 {len(self.view.agents)}개 · 선택 {len(self.selected_ids)}개"
        )


class CopyDialog:
    """선택한 에이전트가 풀에서 사용할 키를 미리 보여 주고, 수정한 뒤 추가할 수 있는 확인 창."""

    def __init__(
        self,
        service: RosterService,
        on_confirm: Callable[[List[Tuple[LibraryAgent, str]]], Awaitable[None]],
    ):
        self.service = service
        self.on_confirm = on_confirm
        self._inputs: Dict[str, ui.input] = {}
        self._agents: List[LibraryAgent] = []

    def build(self) -> None:
        with ui.dialog() as self.dialog, ui.card().classes(
            "p-4 w-[680px] max-w-full bg-slate-900 text-white border border-slate-700 gap-2"
        ):
            ui.label("에이전트 풀에 추가").classes("text-lg font-bold")
            ui.label(
                "conf.json의 agents 항목에 복사합니다. 복사한 뒤에는 라이브러리와 연결되지 않으므로 한쪽을 수정해도 "
                "다른 쪽에는 반영되지 않습니다. 이미 사용 중인 키에는 번호가 붙으며, 키는 직접 수정할 수 있습니다."
            ).classes("text-[12px] text-slate-400 leading-snug")
            self.rows = ui.column().classes("w-full gap-2 max-h-[55vh] overflow-y-auto pr-1")
            with ui.row().classes("w-full justify-end gap-2 mt-1"):
                ui.button("취소", on_click=self.dialog.close).props("flat color=grey")
                self.confirm_btn = ui.button("추가", on_click=self._confirm).props("unelevated color=indigo-6")

    def open(self, agents: Sequence[LibraryAgent]) -> None:
        if not agents:
            ui.notify("추가할 에이전트를 먼저 선택하십시오.", type="warning", position="bottom-right")
            return
        try:
            cfg = self.service.config()
        except Exception as exc:  # noqa: BLE001 - 설정 오류는 화면에 그대로 알립니다
            ui.notify(f"conf.json을 읽지 못했습니다: {exc}", type="negative", position="bottom-right")
            return
        servers = set(cfg.mcp_servers) | set(host_tool_switches())
        skills = [s.name for s in self.service.skills_view()[0]]
        taken = self.service.pool_keys()
        restricted = set(cfg.tool_security.agents)

        self._agents = list(agents)
        self._inputs.clear()
        self.rows.clear()
        with self.rows:
            for agent, key in plan_copies(self._agents, taken):
                with ui.column().classes("w-full gap-1 p-2 rounded-lg bg-slate-800/50"):
                    with ui.row().classes("w-full items-center gap-2 no-wrap"):
                        agent_avatar(agent)
                        with ui.column().classes("gap-0 flex-grow min-w-0"):
                            ui.label(agent.name).classes("text-[13px] font-semibold truncate w-full")
                            ui.label(f"{agent.key} · {agent.file}").classes(
                                "text-[11px] font-mono text-slate-500 truncate w-full")
                        self._inputs[agent.id] = ui.input("풀에서 사용할 키", value=key).props(
                            "outlined dense dark").classes("w-56 text-xs")
                    for note in copy_notes(agent, key, servers, skills, restricted):
                        ui.label(note).classes("text-[12px] text-amber-300/90 leading-snug")
        self.confirm_btn.set_text(f"{len(self._agents)}개 추가")
        self.confirm_btn.enable()
        self.dialog.open()

    async def _confirm(self) -> None:
        items = [(agent, (self._inputs[agent.id].value or "").strip()) for agent in self._agents]
        problem = key_problem([key for _, key in items], self.service.pool_keys())
        if problem:
            ui.notify(problem, type="warning", position="bottom-right")
            return
        # 중복 클릭으로 같은 에이전트가 두 번 추가되지 않도록 비활성화합니다.
        self.confirm_btn.disable()
        self.dialog.close()
        await self.on_confirm(items)


def key_problem(keys: Sequence[str], taken: Sequence[str]) -> str:
    """풀에 추가할 키들의 유효성 오류 메시지를 반환합니다. 문제가 없으면 빈 문자열을 반환합니다."""
    for key in keys:
        if not BARE_KEY_PATTERN.fullmatch(key):
            return f"키 '{key}'는 사용할 수 없습니다. 영문, 숫자, 밑줄(_), 하이픈(-)만 사용할 수 있으며 숫자나 하이픈으로 시작할 수 없습니다."
        if key in taken:
            return f"'{key}' 키를 가진 에이전트가 풀에 이미 있습니다."
        if list(keys).count(key) > 1:
            return f"'{key}' 키가 두 번 이상 입력되었습니다."
    return ""


def copy_notes(
    agent: LibraryAgent, key: str, servers: Set[str], skills: Sequence[str], restricted: Set[str],
) -> List[str]:
    """복사하기 전에 안내할 주의 사항 목록을 반환합니다."""
    notes: List[str] = []
    no_servers, no_skills = missing_references(agent, servers, skills)
    if no_servers:
        notes.append(f"conf.json에 없는 도구 서버입니다 (이름은 그대로 복사됩니다): {', '.join(no_servers)}")
    if no_skills:
        notes.append(f"스킬 폴더에 없는 스킬입니다 (이름은 그대로 복사됩니다): {', '.join(no_skills)}")
    if key != agent.key and agent.key in restricted and key not in restricted:
        notes.append(
            f"tool_security.agents.{agent.key}의 도구 제한은 키를 기준으로 적용되므로 '{key}'에는 적용되지 않습니다."
        )
    return notes
