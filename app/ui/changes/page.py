"""파일 변경 내역 창 — `/changes/{session_id}?agents=coder&call=<발언 ID>:<순번>` (ADR-066).

쓰기 도구 호출이 완료될 때마다 해당 호출이 수정한 파일의 변경 내역(Diff)을 보여 주는 별도 브라우저 창입니다.
메인 화면 우측 패널은 폭이 좁아 좌우 비교 뷰를 배치하기 어렵고 결론·코드 탭과 영역이 겹치므로, 보조 모니터 등에
따로 띄워 둘 수 있는 독립 창으로 구성합니다. 메인 피드의 도구 카드 헤더(`경로 +12 −3`)와 카드 내부의 통합 diff는
이 창을 열지 않아도 항상 확인할 수 있습니다.

- 좌측에는 시간순 쓰기 호출 목록을, 우측에는 `DiffViewer`(좌우 비교 기본)를 배치합니다. diff는 변경 구간과 전후 3줄의 문맥만 표시합니다.
- **따라가기**: 새로운 쓰기 호출이 완료되면 자동으로 해당 항목을 열어 보여 줍니다. 목록에서 다른 항목을 클릭하거나
  diff 영역을 직접 스크롤하면 자동 추적이 해제되며, 스위치로 다시 켤 수 있습니다 (`CardTimeline.following`과 동일한 규칙).
- 읽기 전용 창입니다. 도구 승인·토론 정지·파일 되돌리기는 메인 화면에서만 수행합니다 (발언 모아 보기 창과 동일한 원칙).

토론은 이 창이 아니라 백그라운드 실행기(`DebateRunner`)가 구동합니다. 창은 진행 중인 실행에 `RunBinding`으로 연결되어
`TOOL_EXECUTED` 등의 실시간 이벤트를 수신하고, 메인 화면에서 다음 턴이 시작되면 1초 간격 타이머로 감지해 자동으로 다시 연결합니다.
턴 진행 도중에 창을 열더라도 실행기 스냅샷(`TurnRun._on_tool_executed`)을 통해 이미 완료된 쓰기 호출 내역을 그대로 받아옵니다.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Set

from nicegui import run, ui

from app.about import APP_SHORT_NAME
from app.agents.base import Agent
from app.agents.personas import session_roster_agents
from app.agents.pool import get_agent_pool
from app.database.models import SessionModel
from app.database.session import get_session_factory
from app.events import Event, EventType
from app.orchestration.runner import get_debate_runner
from app.orchestration.turn_run import TurnRun
from app.routes import CHANGES_PAGE, changes_url
from app.ui.changes.entries import ChangeEntry, ChangeFilter, entry_for, status_text
from app.ui.components.diff_viewer import SPLIT, DiffViewer, change_diff, change_message, change_summary
from app.ui.feed_messages import load_feed_messages, merge_live_messages
from app.ui.focus.filter import parse_agent_keys, speaker_line
from app.ui.run_binding import RunBinding
from app.ui.theme import CUSTOM_CSS, FAVICON_SVG

logger = logging.getLogger(__name__)

# 좌우 비교(Split) diff가 한눈에 들어오도록 보조 모니터 화면을 넓게 활용하는 기본 크기로 설정합니다.
WINDOW_FEATURES = "popup,width=1400,height=900"
# 메인 화면에서 다음 턴이 시작되었는지 확인하는 주기(초).
RUN_WATCH_INTERVAL = 1.0

_NOT_TRACKED = "샌드박스 코드나 명령 실행으로 변경된 파일은 여기에 표시되지 않습니다. 턴 완료 후 결론 카드의 변경된 파일 목록에서 확인해 주세요."


def create_changes_page() -> None:
    """`/changes/{session_id}` 페이지를 등록합니다."""

    @ui.page(CHANGES_PAGE + "/{session_id}", title="파일 변경 내역", favicon=FAVICON_SVG)
    async def changes_page(session_id: str, agents: str = "", call: str = ""):
        await ChangesPage(session_id, parse_agent_keys(agents), call).build()


async def open_changes_window(session_id: Optional[str], agent_keys: List[str], call: str = "") -> None:
    """파일 변경 내역 창을 엽니다. 브라우저 팝업 차단을 피하려면 버튼 클릭 핸들러 안에서 직접 호출해야 합니다.

    대화 세션마다 단일 창 이름을 사용하므로, 다른 도구 카드에서 다시 열면 새 창을 띄우는 대신 기존 창이 활성화되며 해당 항목으로 이동합니다.
    """
    if not session_id:
        ui.notify("먼저 대화를 시작하거나 선택하십시오.", type="warning", position="bottom-right")
        return
    url = changes_url(session_id, agent_keys, call)
    name = "mado-changes-" + session_id
    opened = await ui.run_javascript(
        f"(() => {{ const w = window.open({json.dumps(url)}, {json.dumps(name)}, {json.dumps(WINDOW_FEATURES)});"
        " if (w) { w.focus(); return true; } return false; })()"
    )
    if not opened:
        with ui.dialog() as dialog, ui.card().classes("bg-slate-900 border border-slate-700 text-slate-200"):
            ui.label("브라우저가 팝업 창을 차단했습니다.").classes("text-sm font-bold")
            ui.label("이 사이트의 팝업을 허용하시거나 아래 링크를 새 탭으로 여십시오.").classes("text-xs text-slate-400")
            ui.link("파일 변경 내역 열기", url, new_tab=True).classes("text-sm text-indigo-300")
            ui.button("닫기", on_click=dialog.close).props("flat dense no-caps color=grey-4")
        dialog.open()


class ChangesPage:
    """파일 변경 내역 창을 제어하는 페이지 클래스. 창을 닫아도 이벤트 구독만 해제되며 진행 중인 토론은 계속됩니다."""

    def __init__(self, session_id: str, agent_keys: List[str], call: str = "") -> None:
        self.session_factory = get_session_factory()
        self.runner = get_debate_runner()
        self.client = ui.context.client
        self.session_id = session_id
        self.filter = ChangeFilter(agent_keys)
        # 도구 카드에서 창을 열었을 때 처음 선택할 호출 키. 특정 호출을 확인하려는 경우이므로 자동 따라가기는 꺼 둡니다.
        self.wanted = call
        self.following = not call
        self.agents: List[Agent] = []
        self.session_title = ""
        self.entries: List[ChangeEntry] = []
        self.selected: Optional[str] = None
        self.rows: Dict[str, ui.element] = {}
        self.viewer = DiffViewer(mode=SPLIT)
        self.binding = RunBinding(self.client, self.apply, alive=lambda: self.viewer.alive, name="changes window")
        self._loading = False
        # 현재 스트리밍 중인 발언 사전 (발언 ID → 시작 이벤트의 메시지 정보). `TOOL_EXECUTED`에는 라운드·턴 정보가 없으므로 여기서 조회합니다.
        self._live: Dict[str, Dict[str, Any]] = {}
        # 발언별 완료된 도구 호출 수. 메인 피드의 도구 카드와 동일한 순번(`<발언 ID>:<순번>`)을 부여하기 위해 집계합니다.
        self._counts: Dict[str, int] = {}
        self.list_box: Optional[ui.column] = None
        self.empty_label: Optional[ui.label] = None
        self.count_label: Optional[ui.label] = None
        self.follow_switch: Optional[ui.switch] = None
        self.latest_switch: Optional[ui.switch] = None
        self.status_spinner: Optional[ui.spinner] = None
        self.status_label: Optional[ui.label] = None

    # ------------------------------------------------------------ 화면

    async def build(self) -> None:
        ui.dark_mode(True)
        ui.add_head_html(f"<style>{CUSTOM_CSS}</style>")
        ui.query("body").classes("bg-slate-950")

        if not await self._load_session_info():
            with ui.column().classes("w-full items-center py-16 text-slate-400"):
                ui.icon("search_off", size="xl").classes("text-slate-600")
                ui.label("해당 대화를 찾을 수 없습니다. 삭제되었거나 잘못된 주소입니다.").classes("text-sm")
            return

        with ui.column().classes("w-full h-screen p-3 gap-2 flex-nowrap overflow-hidden"):
            self._build_controls()
            with ui.row().classes(
                "w-full items-center justify-between px-3 py-1.5 bg-slate-900/90 border border-slate-800 "
                "rounded-lg text-xs flex-shrink-0 no-wrap"
            ):
                with ui.row().classes("items-center gap-2 min-w-0 no-wrap"):
                    self.status_spinner = ui.spinner("dots", size="sm", color="teal-4")
                    self.status_spinner.set_visibility(False)
                    self.status_label = ui.label("대기 중").classes("font-semibold text-slate-300 truncate min-w-0")
                self.count_label = ui.label("").classes("text-slate-400 font-mono flex-shrink-0")
            with ui.row().classes("w-full flex-grow min-h-0 no-wrap gap-3 items-stretch"):
                with ui.column().classes("w-80 flex-shrink-0 h-full gap-1 flex-nowrap"):
                    with ui.scroll_area().classes("w-full flex-grow min-h-0 border border-slate-800 rounded"):
                        self.empty_label = ui.label("").classes("text-xs text-slate-500 p-3")
                        self.list_box = ui.column().classes("w-full gap-0.5 p-1")
                    ui.label(_NOT_TRACKED).classes("text-[11px] text-slate-500 leading-snug flex-shrink-0")
                # 사용자가 직접 스크롤하면 자동 따라가기를 멈춥니다. 읽고 있는 diff가 새 쓰기 항목으로 덮어써지는 것을 방지합니다.
                with ui.element("div").classes("flex-1 min-w-0 h-full flex flex-col").on(
                    "wheel", self._on_manual_scroll, throttle=0.5,
                ):
                    self.viewer.build()

        ui.timer(RUN_WATCH_INTERVAL, self._watch_run)
        await self.load()

    def _build_controls(self) -> None:
        names = {a.key: a.name for a in self.agents}
        for key in self.filter.agent_keys:
            names.setdefault(key, key)
        with ui.column().classes("w-full gap-1 flex-shrink-0"):
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                ui.icon("difference", size="sm").classes("text-teal-300 flex-shrink-0")
                ui.label("파일 변경 내역").classes("text-sm font-bold text-slate-100 flex-shrink-0")
                ui.label(self.session_title).classes("text-xs text-slate-400 truncate min-w-0")
            with ui.row().classes("w-full items-center gap-3 no-wrap"):
                ui.select(
                    names, value=list(self.filter.agent_keys), multiple=True, label="에이전트 (비워 두면 전체)",
                    on_change=lambda e: self._on_agents_changed(e.value),
                ).props("dense outlined dark options-dense use-chips clearable").classes("flex-grow min-w-0 text-xs")
                self.latest_switch = ui.switch(
                    "최근 턴만", value=self.filter.latest_turn_only,
                    on_change=lambda e: self._on_latest_changed(bool(e.value)),
                ).props("dense dark color=teal-4").classes("text-xs text-slate-300 flex-shrink-0")
                self.follow_switch = ui.switch(
                    "따라가기", value=self.following, on_change=lambda e: self._on_follow_changed(bool(e.value)),
                ).props("dense dark color=teal-4").classes("text-xs text-slate-300 flex-shrink-0")
                self.follow_switch.tooltip(
                    "새로운 쓰기 호출이 완료되면 해당 변경 내역을 자동으로 표시합니다. 목록에서 다른 항목을 선택하거나 diff 영역을 스크롤하면 따라가기가 해제됩니다."
                )

    async def _load_session_info(self) -> bool:
        async with self.session_factory() as db:
            s_obj = await db.get(SessionModel, self.session_id)
            if s_obj is None:
                return False
            self.session_title = s_obj.title or ""
            self.agents = await session_roster_agents(db, s_obj, get_agent_pool())
        self._set_window_title()
        return True

    def _set_window_title(self) -> None:
        names = {a.key: a.name for a in self.agents}
        who = ", ".join(names.get(k, k) for k in self.filter.agent_keys) or "전체"
        ui.page_title(f"{who} · 파일 변경 내역 · {APP_SHORT_NAME}")

    # ------------------------------------------------------------ 불러오기

    async def _collect(self) -> tuple[List[Dict[str, Any]], Set[str], Optional[TurnRun]]:
        """DB 기록에 진행 중인 턴의 스냅샷을 병합한 발언 목록, 스트리밍 중인 발언 ID 집합, 진행 중인 실행 객체를 반환합니다."""
        async with self.session_factory() as db:
            _rows, messages = await load_feed_messages(db, self.session_id)
        run_ = self.runner.get(self.session_id)
        if run_ is None or run_.status != "running":
            return messages, set(), None
        messages, streaming = merge_live_messages(messages, run_.snapshot())
        return messages, streaming, run_

    async def load(self) -> None:
        """DB 기록과 진행 중인 턴 상태를 바탕으로 목록을 다시 구성하고, 실행 중이면 이벤트 구독을 연결합니다."""
        if self._loading or not self.viewer.alive:
            return
        self._loading = True
        try:
            self.binding.detach()
            messages, streaming, run_ = await self._collect()
            if not self.viewer.alive:
                return
            self._live = {m["id"]: m for m in messages if m.get("id") in streaming}
            self._counts = {mid: len(m.get("tool_calls") or []) for mid, m in self._live.items()}
            self.entries = self.filter.collect(messages)
            if self.wanted and self.filter.latest_turn_only and self.wanted not in {e.key for e in self.entries}:
                # 이전 턴의 도구 카드에서 창을 연 경우 해당 항목이 목록에 나타나도록 조회 범위를 대화 전체로 넓힙니다.
                self.filter = ChangeFilter(self.filter.agent_keys, latest_turn_only=False)
                self.entries = self.filter.collect(messages)
                if self.latest_switch is not None and not self.latest_switch.is_deleted:
                    self.latest_switch.set_value(False)
            self._render_list()
            keys = [e.key for e in self.entries]
            if self.wanted in keys:
                target: Optional[str] = self.wanted
                self.wanted = ""
            elif self.following or self.selected not in keys:
                target = keys[-1] if keys else None
            else:
                target = self.selected
            await self._show(target)
            if run_ is not None:
                self._set_status(True, run_.status_text or "토론 진행 중")
                self.binding.attach(run_)
            else:
                self._set_status(False, "대기 중 · 메인 화면에서 다음 턴이 시작되면 이어서 표시합니다")
        finally:
            self._loading = False

    async def _watch_run(self) -> None:
        """이 창에서는 새 턴을 시작하지 않으므로, 메인 화면에서 시작된 턴을 감지해 이벤트 구독을 연결합니다."""
        if self.binding.run is None and not self._loading and self.runner.is_running(self.session_id):
            await self.load()

    # ------------------------------------------------------------ 목록

    def _render_list(self) -> None:
        self.rows = {}
        if self.list_box is None or self.list_box.is_deleted:
            return
        self.list_box.clear()
        with self.list_box:
            for entry in self.entries:
                self.rows[entry.key] = self._render_row(entry)
        self._refresh_count()

    def _render_row(self, entry: ChangeEntry) -> ui.element:
        summary = change_summary(entry.change) if entry.change is not None else ("기록 없음" if entry.applied else "")
        with ui.column().classes(
            "w-full gap-0 px-1.5 py-1 rounded cursor-pointer hover:bg-slate-800"
        ).on("click", lambda _, key=entry.key: self._on_pick(key)) as row:
            with ui.row().classes("w-full items-center gap-1.5 no-wrap"):
                ui.label(entry.agent_name).classes("text-[11px] text-slate-400 truncate min-w-0 flex-grow")
                if entry.round_number:
                    ui.label(f"R{entry.round_number}").classes("text-[11px] font-mono text-slate-500 flex-shrink-0")
                if not entry.applied:
                    ui.badge(status_text(entry), color="red-9").props("dense text-[11px]")
            with ui.row().classes("w-full items-center gap-1.5 no-wrap"):
                ui.label(entry.path or entry.tool_name).classes(
                    "text-xs font-mono text-slate-200 truncate min-w-0 flex-grow"
                ).tooltip(f"{entry.path} · {entry.tool_name}" if entry.path else entry.tool_name)
                if summary:
                    ui.label(summary).classes("text-[11px] font-mono text-slate-400 whitespace-nowrap flex-shrink-0")
        return row

    def _refresh_count(self) -> None:
        if self.count_label is not None and not self.count_label.is_deleted:
            self.count_label.set_text(f"쓰기 {len(self.entries)}건")
        if self.empty_label is not None and not self.empty_label.is_deleted:
            self.empty_label.set_text(
                "" if self.entries else
                "아직 파일 쓰기 기록이 없습니다. 에이전트가 파일을 작성하거나 수정하면 여기에 순서대로 표시됩니다."
            )
            self.empty_label.set_visibility(not self.entries)

    # ------------------------------------------------------------ 상세 표시

    async def _show(self, key: Optional[str]) -> None:
        if self.selected in self.rows:
            self.rows[self.selected].classes(remove="bg-slate-800")
        self.selected = key
        entry = next((e for e in self.entries if e.key == key), None)
        if entry is None:
            self.viewer.set_caption("")
            self.viewer.show_message("표시할 파일 변경 내역이 없습니다.")
            return
        row = self.rows.get(entry.key)
        if row is not None:
            row.classes(add="bg-slate-800")
            ui.run_javascript(f"getHtmlElement({row.id})?.scrollIntoView({{block: 'nearest'}})")
        where = f" · Round {entry.round_number}" if entry.round_number else ""
        self.viewer.set_caption(f"{entry.path or entry.tool_name} · {entry.agent_name}{where}")
        if not entry.applied:
            self.viewer.show_message(f"적용되지 않은 호출입니다 ({status_text(entry)}). 파일 내용은 변경되지 않았습니다.")
            return
        change = entry.change
        if change is None:
            self.viewer.show_message(
                "이 호출에는 저장된 변경 내역이 없습니다. 변경 기록 기능이 추가되기 전의 호출이거나, 비교 대상이 아닌 호출(작업 공간 외부·미리 보기 등)입니다."
            )
            return
        message = change_message(change)
        if message is not None:
            self.viewer.show_message(message)
            return
        await self.viewer.load(lambda: run.io_bound(change_diff, change), old_label="쓰기 전", new_label="쓰기 후")

    # ------------------------------------------------------------ 조작

    async def _on_pick(self, key: str) -> None:
        self._set_following(key == (self.entries[-1].key if self.entries else None) and self.following)
        await self._show(key)

    def _on_manual_scroll(self, _event: Any = None) -> None:
        self._set_following(False)

    async def _on_follow_changed(self, value: bool) -> None:
        if value == self.following:
            return
        self.following = value
        if value and self.entries:
            await self._show(self.entries[-1].key)

    def _set_following(self, value: bool) -> None:
        self.following = value
        if self.follow_switch is not None and not self.follow_switch.is_deleted and self.follow_switch.value != value:
            self.follow_switch.set_value(value)

    async def _on_agents_changed(self, keys: Any) -> None:
        self.filter = ChangeFilter([str(k) for k in (keys or [])], latest_turn_only=self.filter.latest_turn_only)
        ui.run_javascript(
            f"history.replaceState(null, '', {json.dumps(changes_url(self.session_id, self.filter.agent_keys))})"
        )
        self._set_window_title()
        await self.load()

    async def _on_latest_changed(self, value: bool) -> None:
        if value == self.filter.latest_turn_only:
            return
        self.filter = ChangeFilter(self.filter.agent_keys, latest_turn_only=value)
        await self.load()

    def _set_status(self, busy: bool, text: str) -> None:
        if self.status_spinner is not None and not self.status_spinner.is_deleted:
            self.status_spinner.set_visibility(busy)
        if self.status_label is not None and not self.status_label.is_deleted and text:
            self.status_label.set_text(text)

    # ------------------------------------------------------------ 이벤트

    async def apply(self, event: Event) -> None:
        etype = event.get("type")
        line = speaker_line(event)
        if line is not None:
            self._set_status(True, line)
        if etype == EventType.MESSAGE_STREAM_START:
            msg = event.get("message") or {}
            if msg.get("id"):
                self._live[msg["id"]] = msg
                self._counts[msg["id"]] = len(msg.get("tool_calls") or [])
        elif etype == EventType.TOOL_EXECUTED:
            await self._on_tool_executed(event)
        elif etype == EventType.RUN_FINISHED:
            # DB 기록이 확정된 시점입니다. 긴급 종료로 삭제된 턴이나 재실행된 발언도 여기서 동기화합니다.
            await self.load()

    async def _on_tool_executed(self, event: Event) -> None:
        message_id = str(event.get("message_id") or "")
        call = event.get("tool_call")
        if not message_id or not isinstance(call, dict):
            return
        n = self._counts.get(message_id, 0)
        self._counts[message_id] = n + 1
        msg = self._live.get(message_id) or {
            "id": message_id, "sender_key": event.get("agent_key"), "sender_name": event.get("agent_name"),
        }
        if not self.filter.shows_agent(str(msg.get("sender_key") or "")):
            return
        entry = entry_for(msg, n, call)
        if entry is None:
            return
        # '최근 턴만' 보기 상태에서 새 턴의 첫 쓰기 호출이 도착하면 이전 턴의 목록을 비웁니다.
        if self.filter.latest_turn_only and self.entries and entry.turn_id and entry.turn_id != self.entries[-1].turn_id:
            self.entries = []
            self._render_list()
        self.entries.append(entry)
        if self.list_box is not None and not self.list_box.is_deleted:
            with self.list_box:
                self.rows[entry.key] = self._render_row(entry)
        self._refresh_count()
        if self.following:
            await self._show(entry.key)
