"""에이전트 라이브러리 관리 페이지 — `/agent-library`.

`agent_library/*.json`의 에이전트를 검색하고, 추가·수정·삭제하거나 풀에 복사합니다. 라이브러리 파일만 수정하는 작업은
진행 중인 토론과 무관하므로 잠그지 않으며, 풀에 복사하는 작업만 로스터의 '에이전트 추가'와 동일한 규칙으로 제한합니다.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from nicegui import ui

from app.ui.shared.notices import notify_error
from app.agents.host_tools import host_tool_switches
from app.agents.library import (
    DEFAULT_LIBRARY_FILE,
    LIBRARY_DIR,
    UNCATEGORIZED,
    LibraryAgent,
    LibraryError,
    LibraryView,
    add_library_agent,
    advanced_fields,
    compose_block,
    parse_advanced,
    remove_library_agent,
    update_library_agent,
)
from app.config import DEBATE_STANCES
from app.services.roster_apply import Notice, RosterApply
from app.services.roster_reads import RosterReads
from app.services.roster_writes import RosterWrites
from app.common.routes import LIBRARY_PAGE
from app.ui.components.agent_appearance import AgentAppearanceEditor
from app.ui.components.agent_library import CopyDialog, LibraryBrowser, render_issues
from app.ui.components.roster.common import STANCE_LABELS
from app.ui.theme import CUSTOM_CSS, FAVICON_SVG

logger = logging.getLogger(__name__)

# 저장할 파일 선택란에서 '새 파일'을 뜻하는 값. 파일 이름은 .json으로 끝나므로 겹치지 않습니다.
NEW_FILE = "+"


def _notify(message: str, level: str = "positive") -> None:
    ui.notify(message, type=level, position="bottom-right", multi_line=True)


class LibraryEditDialog:
    """추가·수정 대화상자. 기본 항목은 입력란으로, 나머지 항목은 고급 JSON 입력란으로 편집합니다."""

    def __init__(self, reads: RosterReads, on_saved: Callable[[str], Awaitable[None]]):
        self.reads = reads
        self.on_saved = on_saved
        self.agent: Optional[LibraryAgent] = None

    def build(self) -> None:
        with ui.dialog().props("persistent") as self.dialog, ui.card().classes(
            "p-4 w-[760px] max-w-[95vw] bg-slate-900 text-white border border-slate-700 gap-2"
        ):
            self.title = ui.label("").classes("text-lg font-bold")
            self.form = ui.column().classes("w-full gap-2 max-h-[72vh] overflow-y-auto pr-1")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("취소", on_click=self.dialog.close).props("flat color=grey")
                self.save_btn = ui.button("저장", icon="save", on_click=self._save).props(
                    "unelevated color=indigo-6")

    def open(self, view: LibraryView, agent: Optional[LibraryAgent] = None) -> None:
        """`agent`가 없으면 추가, 있으면 수정입니다."""
        self.agent = agent
        self.title.set_text("라이브러리 에이전트 수정" if agent else "라이브러리에 에이전트 추가")
        self.form.clear()
        with self.form:
            self._build_form(view, agent)
        self.save_btn.enable()
        self.dialog.open()

    def _build_form(self, view: LibraryView, agent: Optional[LibraryAgent]) -> None:
        block = agent.block if agent else {}
        if agent:
            ui.label(f"파일: {agent.file}").classes("text-[12px] font-mono text-slate-400")
        else:
            default = view.files[0] if view.files else NEW_FILE
            with ui.row().classes("w-full gap-2 no-wrap items-center"):
                self.file_in = ui.select(
                    {**{f: f for f in view.files}, NEW_FILE: "새 파일 만들기…"}, value=default, label="저장할 파일",
                ).props("outlined dense dark options-dense").classes("w-64 text-xs")
                self.new_file_in = ui.input(
                    "새 파일 이름", value="" if view.files else DEFAULT_LIBRARY_FILE, placeholder="my_agents.json",
                ).props("outlined dense dark").classes("flex-grow text-xs")
                self.new_file_in.bind_visibility_from(self.file_in, "value", value=NEW_FILE)

        with ui.row().classes("w-full gap-2 no-wrap"):
            self.key_in = ui.input("에이전트 키 *", value=agent.key if agent else "", placeholder="data_analyst").props(
                "outlined dense dark").classes("w-52 text-xs")
            self.name_in = ui.input("이름 *", value=agent.name if agent else "").props(
                "outlined dense dark").classes("flex-grow text-xs")
        with ui.row().classes("w-full gap-2 no-wrap"):
            self.role_in = ui.input("역할 *", value=agent.role if agent else "").props(
                "outlined dense dark").classes("flex-grow text-xs")
            self.stance_in = ui.select(
                {s: STANCE_LABELS[s] for s in DEBATE_STANCES}, value=agent.stance if agent else "neutral",
                label="디베이트 진영",
            ).props("outlined dense dark options-dense").classes("w-36 text-xs")
        with ui.row().classes("w-full gap-2 no-wrap"):
            category = agent.category if agent and agent.category != UNCATEGORIZED else ""
            self.category_in = ui.input(
                "분야", value=category, placeholder="데이터·AI",
                autocomplete=[c for c in view.categories if c != UNCATEGORIZED],
            ).props("outlined dense dark").classes("w-52 text-xs")
            self.tags_in = ui.input(
                "태그 (쉼표로 구분)", value=", ".join(agent.tags) if agent else "", placeholder="통계, 시각화",
            ).props("outlined dense dark").classes("flex-grow text-xs")

        ui.label("카드 색 & 아이콘").classes("text-[11px] font-semibold text-slate-400")
        self.appearance = AgentAppearanceEditor(
            lambda: (self.key_in.value or "").strip(),
            card_color=agent.card_color if agent else None, icon=agent.icon if agent else None,
        )
        self.prompt_in = ui.textarea(
            "페르소나 (시스템 프롬프트)", value=agent.system_prompt if agent else "",
        ).props("outlined dense dark rows=8").classes("w-full text-xs")

        self.server_boxes = self._choices(
            "사용할 도구 서버", self._known_servers(), agent.servers if agent else (), "conf.json에 없음")
        self.skill_boxes = self._choices(
            "사용할 스킬", [s.name for s in self.reads.skills_view()[0]], agent.skills if agent else (),
            "스킬 폴더에 없음")

        advanced = advanced_fields(block)
        with ui.expansion("고급 설정 (JSON)", icon="data_object", value=False).classes(
            "w-full bg-slate-800/40 rounded-lg border border-slate-800"
        ):
            ui.label(
                "model, temperature, sequential_thinking, decision_llm 등 위 양식에 없는 항목을 JSON 객체로 입력합니다. "
                "입력하지 않은 항목은 conf.json의 llm 설정을 상속합니다. API 키는 값을 직접 적지 말고 "
                "${OPENAI_API_KEY}처럼 환경변수로 입력하십시오."
            ).classes("text-[12px] text-slate-500 leading-snug px-2")
            self.advanced_in = ui.textarea(
                value=json.dumps(advanced, ensure_ascii=False, indent=2) if advanced else "",
                placeholder='{\n  "temperature": 0.3,\n  "max_tokens": 8000\n}',
            ).props("outlined dense dark rows=8 spellcheck=false").classes("w-full text-xs font-mono p-2")

    def _known_servers(self) -> List[str]:
        try:
            servers = list(self.reads.config().mcp_servers)
        except Exception as exc:  # noqa: BLE001 - 설정 오류로 화면이 죽지 않게
            logger.warning("Could not read MCP servers for the library form: %s", exc)
            servers = []
        return servers + [name for name in host_tool_switches() if name not in servers]

    @staticmethod
    def _choices(label: str, known: List[str], chosen: Tuple[str, ...], unknown_note: str) -> Dict[str, ui.checkbox]:
        """체크박스 목록을 생성합니다. 이 PC에 없는 항목도 이미 설정되어 있으면 함께 표시하여 저장 시 누락되지 않도록 합니다."""
        boxes: Dict[str, ui.checkbox] = {}
        ui.label(label).classes("text-[11px] font-semibold text-slate-400")
        names = known + [name for name in chosen if name not in known]
        with ui.row().classes("w-full gap-x-4 gap-y-1 flex-wrap"):
            if not names:
                ui.label("선택할 항목이 없습니다.").classes("text-xs text-slate-500")
            for name in names:
                with ui.row().classes("items-center gap-1 no-wrap"):
                    boxes[name] = ui.checkbox(name, value=name in chosen).props(
                        "dense dark color=indigo-4").classes("text-xs")
                    if name not in known:
                        ui.badge(unknown_note, color="amber-9").props("dense").classes("text-[11px]")
        return boxes

    async def _save(self) -> None:
        agent = self.agent
        key = (self.key_in.value or "").strip()
        new_file = agent is None and self.file_in.value == NEW_FILE
        file = agent.file if agent else ((self.new_file_in if new_file else self.file_in).value or "").strip()
        self.save_btn.disable()
        try:
            block = compose_block(
                {
                    "name": self.name_in.value, "role": self.role_in.value, "category": self.category_in.value,
                    "tags": self.tags_in.value or "", "card_color": self.appearance.card_color,
                    "icon": self.appearance.icon, "debate_stance": self.stance_in.value,
                    "allowed_mcp_servers": [n for n, box in self.server_boxes.items() if box.value],
                    "allowed_skills": [n for n, box in self.skill_boxes.items() if box.value],
                    "system_prompt": self.prompt_in.value,
                },
                parse_advanced(self.advanced_in.value or "", agent.block if agent else None),
                agent.block if agent else None,
            )
            if agent:
                await asyncio.to_thread(
                    update_library_agent, agent.file, agent.key, key, block, expected=agent.block)
            else:
                await asyncio.to_thread(add_library_agent, file, key, block, new_file=new_file)
        except LibraryError as exc:
            notify_error(exc, position="bottom-right", multi_line=True)
            return
        except Exception as exc:  # noqa: BLE001 - 저장 실패로 화면이 죽지 않게
            logger.error("Could not save the library agent %s: %s", key, exc, exc_info=True)
            _notify(f"저장하지 못했습니다: {exc}", "negative")
            return
        finally:
            self.save_btn.enable()
        self.dialog.close()
        await self.on_saved(f"'{(self.name_in.value or '').strip()}' 에이전트를 라이브러리에 저장하였습니다.")


class LibraryPage:
    """에이전트 라이브러리 관리 페이지 UI 구성."""

    def __init__(
        self,
        reads: Optional[RosterReads] = None,
        writes: Optional[RosterWrites] = None,
        apply: Optional[RosterApply] = None,
    ):
        self.reads = reads or RosterReads()
        self.writes = writes or RosterWrites()
        self.apply = apply or RosterApply()
        self.copy_dialog = CopyDialog(self.reads, self._copy)
        self.edit_dialog = LibraryEditDialog(self.reads, self._saved)
        self.delete_target: Optional[LibraryAgent] = None

    async def build(self) -> None:
        with ui.header().classes("bg-slate-900 border-b border-slate-800 px-4 py-2 items-center justify-between"):
            with ui.row().classes("items-center gap-2.5"):
                ui.button(icon="arrow_back", on_click=lambda: ui.navigate.to("/")).props(
                    "flat dense round color=grey-4").tooltip("토론 화면으로 돌아가기")
                ui.icon("local_library", size="sm").classes("text-indigo-400")
                with ui.column().classes("gap-0"):
                    ui.label("에이전트 라이브러리").classes("text-base font-bold text-white tracking-wide")
                    ui.label(f"{LIBRARY_DIR.name} 폴더의 모든 .json 파일").classes("text-[11px] text-slate-400")
            with ui.row().classes("items-center gap-2"):
                ui.button("새로고침", icon="refresh", on_click=self._refresh_clicked).props(
                    "flat dense no-caps color=teal-4").classes("text-xs")
                ui.button("에이전트 추가", icon="person_add", on_click=lambda: self.edit_dialog.open(self.view)).props(
                    "flat dense no-caps color=indigo-3").classes("text-xs")
                self.copy_btn = ui.button(
                    "풀에 추가", icon="library_add", on_click=self._open_copy,
                ).props("unelevated dense no-caps color=indigo-6").classes("text-xs px-3")

        with ui.column().classes("w-full max-w-6xl mx-auto p-4 gap-3"):
            self.issues_box = ui.column().classes("w-full")
            self.browser = LibraryBrowser(
                on_selection_changed=self._selection_changed, row_actions=self._row_actions)
            self.browser.build()

        self.copy_dialog.build()
        self.edit_dialog.build()
        with ui.dialog() as self.delete_dialog, ui.card().classes(
            "p-4 w-96 bg-slate-900 text-white border border-slate-700"
        ):
            ui.label("라이브러리에서 삭제").classes("text-lg font-bold text-red-400")
            self.delete_label = ui.label("").classes("text-xs text-slate-300 leading-snug")
            ui.label("삭제한 항목은 복구할 수 없습니다. 이미 풀에 복사한 에이전트에는 영향을 주지 않습니다.").classes(
                "text-[12px] text-slate-500 leading-snug")
            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("취소", on_click=self.delete_dialog.close).props("flat color=grey")
                ui.button("삭제", on_click=self._delete).props("unelevated color=red-6")
        await self.refresh()

    @property
    def view(self) -> LibraryView:
        return self.browser.view

    async def refresh(self) -> None:
        view = await self.reads.library_view()
        if self.issues_box.is_deleted:
            return
        self.browser.set_view(view)
        render_issues(self.issues_box, view.issues)

    async def _refresh_clicked(self) -> None:
        await self.refresh()
        _notify(f"라이브러리를 다시 불러왔습니다 — 에이전트 {len(self.view.agents)}개")

    async def _saved(self, message: str) -> None:
        await self.refresh()
        _notify(message)

    def _selection_changed(self) -> None:
        count = len(self.browser.selected_ids)
        self.copy_btn.set_text(f"선택한 {count}개 풀에 추가" if count else "풀에 추가")
        self.copy_btn.set_enabled(bool(count))

    def _row_actions(self, agent: LibraryAgent) -> None:
        ui.button(icon="library_add", on_click=lambda: self._open_copy([agent])).props(
            "flat dense round size=sm color=indigo-3").tooltip("에이전트 풀에 추가")
        ui.button(icon="edit", on_click=lambda: self.edit_dialog.open(self.view, agent)).props(
            "flat dense round size=sm color=teal-3").tooltip("수정")
        ui.button(icon="delete_outline", on_click=lambda: self._open_delete(agent)).props(
            "flat dense round size=sm color=rose-4").tooltip("삭제")

    # ------------------------------------------------------------ 삭제

    def _open_delete(self, agent: LibraryAgent) -> None:
        self.delete_target = agent
        self.delete_label.set_text(f"{agent.file}에서 '{agent.name}' ({agent.key}) 에이전트를 삭제합니다.")
        self.delete_dialog.open()

    async def _delete(self) -> None:
        agent, self.delete_target = self.delete_target, None
        self.delete_dialog.close()
        if agent is None:
            return
        try:
            await asyncio.to_thread(remove_library_agent, agent.file, agent.key, expected=agent.block)
        except LibraryError as exc:
            notify_error(exc, position="bottom-right", multi_line=True)
            return
        except Exception as exc:  # noqa: BLE001 - 삭제 실패로 화면이 죽지 않게
            logger.error("Could not delete the library agent %s: %s", agent.id, exc, exc_info=True)
            _notify(f"삭제하지 못했습니다: {exc}", "negative")
            return
        await self._saved(f"'{agent.name}' 에이전트를 라이브러리에서 삭제하였습니다.")

    # ------------------------------------------------------------ 풀에 복사

    def _blocked(self) -> bool:
        reason = self.reads.running_debate_lock_reason()
        if reason:
            _notify(
                "토론이 진행 중인 대화가 있어 지금은 에이전트 풀에 추가할 수 없습니다. "
                "모든 토론이 끝난 뒤 다시 시도하십시오.", "warning",
            )
        return bool(reason)

    def _open_copy(self, agents: object = None) -> None:
        # 버튼 클릭 이벤트로 호출되면 이벤트 객체가 전달되므로, 목록이 전달된 경우에만 해당 목록을 사용합니다.
        if not self._blocked():
            self.copy_dialog.open(agents if isinstance(agents, list) else self.browser.selected)

    async def _copy(self, items: List[Tuple[LibraryAgent, str]]) -> None:
        if self._blocked():
            return
        notice: Optional[Notice] = self.apply.write_conf(lambda: self.writes.copy_from_library(items))
        if notice is None:
            notice = await self.apply.apply_to_running_app(
                f"에이전트 {len(items)}개를 풀에 추가하였습니다: {', '.join(key for _, key in items)}",
                restart_servers=False,
            )
            if notice.level == "positive":
                self.browser.selected_ids -= {agent.id for agent, _ in items}
                self.browser.render()
                self._selection_changed()
        _notify(notice.message, notice.level)


def create_library_page() -> None:
    """`/agent-library` 페이지를 등록합니다."""

    @ui.page(LIBRARY_PAGE, title="에이전트 라이브러리", favicon=FAVICON_SVG)
    async def library_page():
        ui.dark_mode(True)
        ui.add_head_html(f"<style>{CUSTOM_CSS}</style>")
        await LibraryPage().build()
