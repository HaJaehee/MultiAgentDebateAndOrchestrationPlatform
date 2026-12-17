"""로스터 패널 — '라이브러리에서 추가': 라이브러리에서 에이전트를 검색·선택해 conf.json에 복사합니다."""

from __future__ import annotations

import logging
from typing import List, Optional, Tuple

from nicegui import ui

from app.agents.library import LibraryAgent
from app.services.roster_reads import RosterReads
from app.services.roster_writes import RosterWrites
from app.common.routes import LIBRARY_PAGE
from app.ui.components.agent_library import CopyDialog, LibraryBrowser, render_issues
from app.ui.components.roster.changes import RosterChanges
from app.ui.components.roster.state import RosterState

logger = logging.getLogger(__name__)


class LibraryAddComponent:
    """버튼과 선택 대화상자. 대화상자는 처음 열 때 한 번만 생성하고, 열 때마다 파일을 다시 읽습니다."""

    def __init__(self, state: RosterState, reads: RosterReads, writes: RosterWrites, changes: RosterChanges):
        self.state = state
        self.reads = reads
        self.writes = writes
        self.changes = changes
        self.button: Optional[ui.button] = None
        self.tooltip: Optional[ui.tooltip] = None
        self.host: Optional[ui.element] = None
        self.dialog: Optional[ui.dialog] = None
        self.copy_dialog = CopyDialog(reads, self._copy)

    def build_button(self) -> None:
        self.button = ui.button(
            "라이브러리에서 추가", icon="library_add", on_click=self.open,
        ).props("flat dense no-caps color=indigo-4").classes("text-[11px]")
        with self.button:
            self.tooltip = ui.tooltip("")
        # 대화상자가 위치할 컨테이너. 카드 목록처럼 다시 그려지는 영역 안에 두면 열려 있는 동안 사라질 수 있습니다.
        self.host = ui.element("div").classes("hidden")
        self.refresh_controls()

    def refresh_controls(self) -> None:
        if self.button is None or self.button.is_deleted:
            return
        reason = self.state.admin_lock_reason()
        self.button.disable() if reason else self.button.enable()
        self.tooltip.set_text(reason or "agent_library 폴더의 에이전트를 검색해 conf.json에 복사합니다.")

    def _build_dialog(self) -> None:
        with self.host, ui.dialog() as self.dialog, ui.card().classes(
            "p-4 w-[1000px] max-w-[95vw] bg-slate-900 text-white border border-slate-700 gap-2"
        ):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("라이브러리에서 에이전트 추가").classes("text-lg font-bold")
                ui.button(
                    "라이브러리 관리", icon="edit_note", on_click=lambda: ui.navigate.to(LIBRARY_PAGE),
                ).props("flat dense no-caps color=teal-3").classes("text-[11px] mado-flash-once").tooltip(
                    "라이브러리의 에이전트를 추가·수정·삭제하는 관리 페이지로 이동합니다.")
            self.issues_box = ui.column().classes("w-full")
            with ui.column().classes("w-full gap-2 max-h-[66vh] overflow-y-auto pr-1"):
                self.browser = LibraryBrowser(on_selection_changed=self._selection_changed)
                self.browser.build()
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("닫기", on_click=self.dialog.close).props("flat color=grey")
                self.add_btn = ui.button(
                    "추가", on_click=lambda: self.copy_dialog.open(self.browser.selected),
                ).props("unelevated color=indigo-6")
        with self.host:
            self.copy_dialog.build()

    def _selection_changed(self) -> None:
        count = len(self.browser.selected_ids)
        self.add_btn.set_text(f"선택한 {count}개 추가" if count else "추가")
        self.add_btn.set_enabled(bool(count))

    async def open(self) -> None:
        if self.changes.blocked_for_agent_admin():
            return
        view = await self.reads.library_view()
        if self.host is None or self.host.is_deleted:
            return
        if self.dialog is None:
            self._build_dialog()
        self.browser.selected_ids.clear()
        self.browser.set_view(view)
        render_issues(self.issues_box, view.issues)
        self.dialog.open()

    async def _copy(self, items: List[Tuple[LibraryAgent, str]]) -> None:
        if self.changes.blocked_for_agent_admin():
            return
        self.dialog.close()
        names = ", ".join(agent.name for agent, _ in items[:3]) + (" 등" if len(items) > 3 else "")
        await self.changes.apply_agent_change(
            lambda: self.writes.copy_from_library(items),
            f"라이브러리에서 에이전트 {len(items)}개를 추가하였습니다: {names}",
        )
