"""발언 모아 보기 창 — `/focus/{session_id}?agents=coder,critic`.

특정 대화에서 선택한 에이전트의 발언만 따로 띄우는 별도 브라우저 창입니다. 보조 모니터에 띄워 두고
에이전트의 발언을 연속으로 읽기 위한 용도이므로 완료된 발언도 접지 않습니다. 이 창은 읽기 전용이며,
메시지 입력·정지·승인은 메인 화면에서만 수행합니다.

토론은 이 창이 아니라 백그라운드 실행기(`DebateRunner`)가 구동합니다. 창은 진행 중인 실행에 `RunBinding`으로
연결되어 이벤트를 수신하고, 선택한 에이전트의 발언만 선별해 그립니다(`FocusFilter`). 이 창에서는 새 턴을
시작하지 않으므로, 메인 화면에서 다음 턴이 시작되면 1초 간격 타이머로 감지해 자동으로 다시 연결합니다.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Set, Tuple

from nicegui import ui

from app.about import APP_SHORT_NAME
from app.agents.base import Agent
from app.agents.personas import session_roster_agents
from app.agents.pool import get_agent_pool
from app.database.models import SessionModel
from app.database.session import get_session_factory
from app.events import Event, EventType
from app.orchestration.graph_run import node_labels
from app.orchestration.runner import get_debate_runner
from app.orchestration.turn_run import TurnRun
from app.routes import FOCUS_PAGE, focus_url
from app.ui.clipboard import copy_to_clipboard
from app.ui.components.chat_feed.cards import CardTimeline
from app.ui.components.chat_feed.common import STREAM_RENDER_INTERVAL
from app.ui.feed_messages import load_feed_messages, merge_live_messages
from app.ui.focus.filter import FocusFilter, parse_agent_keys, speaker_line
from app.ui.run_binding import RunBinding
from app.ui.theme import CUSTOM_CSS, FAVICON_SVG

logger = logging.getLogger(__name__)

# 팝업 창 크기. 메인 화면 옆이나 보조 모니터에 세로로 길게 배치하는 구성을 기준으로 설정했습니다.
WINDOW_FEATURES = "popup,width=720,height=920"
# 메인 화면에서 다음 턴이 시작되었는지 확인하는 주기(초).
RUN_WATCH_INTERVAL = 1.0


def create_focus_page() -> None:
    """`/focus/{session_id}` 페이지를 등록합니다."""

    @ui.page(FOCUS_PAGE + "/{session_id}", title="발언 모아 보기", favicon=FAVICON_SVG)
    async def focus_page(session_id: str, agents: str = ""):
        await FocusPage(session_id, parse_agent_keys(agents)).build()


async def open_focus_window(session_id: Optional[str], agent_keys: List[str]) -> None:
    """선택한 에이전트의 발언 모아 보기 창을 엽니다. 브라우저 팝업 차단을 피하려면 버튼 클릭 핸들러 안에서 직접 호출해야 합니다.

    동일한 대화와 에이전트 조합에는 같은 창 이름을 부여하므로, 다시 열면 새 창을 띄우는 대신 기존 창이 앞으로 활성화됩니다.
    """
    if not session_id:
        ui.notify("먼저 대화를 시작하거나 선택하십시오.", type="warning", position="bottom-right")
        return
    if not agent_keys:
        ui.notify("모아 볼 에이전트를 하나 이상 선택하십시오.", type="warning", position="bottom-right")
        return
    url = focus_url(session_id, agent_keys)
    name = "mado-focus-" + session_id + "-" + "-".join(agent_keys)
    opened = await ui.run_javascript(
        f"(() => {{ const w = window.open({json.dumps(url)}, {json.dumps(name)}, {json.dumps(WINDOW_FEATURES)});"
        " if (w) { w.focus(); return true; } return false; })()"
    )
    if not opened:
        # 브라우저가 팝업을 차단한 경우, 사용자가 직접 새 탭으로 열 수 있도록 안내 대화상자와 링크를 띄웁니다.
        with ui.dialog() as dialog, ui.card().classes("bg-slate-900 border border-slate-700 text-slate-200"):
            ui.label("브라우저가 팝업 창을 차단했습니다.").classes("text-sm font-bold")
            ui.label("이 사이트의 팝업을 허용하시거나 아래 링크를 새 탭으로 여십시오.").classes("text-xs text-slate-400")
            ui.link("발언 모아 보기 열기", url, new_tab=True).classes("text-sm text-indigo-300")
            ui.button("닫기", on_click=dialog.close).props("flat dense no-caps color=grey-4")
        dialog.open()


class FocusTimeline(CardTimeline):
    """빈 상태 안내 문구만 발언 모아 보기 창에 맞게 재정의한 타임라인."""

    empty_text = "선택한 에이전트의 발언이 아직 없습니다."

    def render_empty_placeholder(self) -> None:
        with ui.column().classes(
            "w-full items-center justify-center py-16 text-center text-slate-500"
        ) as self._placeholder:
            ui.icon("record_voice_over", size="xl").classes("text-slate-700 mb-2")
            ui.label(self.empty_text).classes("text-sm font-bold text-slate-400")
            ui.label("토론이 진행 중이면 발언이 시작되는 대로 여기에 이어서 나타납니다.").classes("text-xs max-w-md")


class FocusPage:
    """발언 모아 보기 창을 제어하는 페이지 클래스. 창을 닫아도 이벤트 구독만 해제되며 진행 중인 토론은 계속됩니다."""

    def __init__(self, session_id: str, agent_keys: List[str]) -> None:
        self.session_factory = get_session_factory()
        self.runner = get_debate_runner()
        self.client = ui.context.client
        self.session_id = session_id
        self.focus = FocusFilter(agent_keys)
        self.agents: List[Agent] = []
        self.session_title = ""
        self.timeline = FocusTimeline(collapse_finished=False)
        self.binding = RunBinding(self.client, self.apply, alive=lambda: self.timeline.alive, name="focus window")
        self._loading = False
        # 그래프 토론 카드의 노드 배지를 표시할 때 참조할 그래프 정의. 완료된 턴은 세션에 저장된 스냅샷을, 진행 중인 턴은 실행기(Runner)의 그래프를 사용합니다.
        self._graph_spec: Optional[Dict[str, Any]] = None
        self.status_spinner: Optional[ui.spinner] = None
        self.status_label: Optional[ui.label] = None
        self.round_badge: Optional[ui.badge] = None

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
        self.timeline.set_agent_styles(self.agents)

        with ui.column().classes("w-full h-screen p-3 gap-2 flex-nowrap overflow-hidden"):
            self._build_controls()
            with ui.row().classes(
                "w-full items-center justify-between px-3 py-1.5 bg-slate-900/90 border border-slate-800 "
                "rounded-lg text-xs flex-shrink-0 no-wrap"
            ):
                with ui.row().classes("items-center gap-2 min-w-0 no-wrap"):
                    self.status_spinner = ui.spinner("dots", size="sm", color="indigo-4")
                    self.status_spinner.set_visibility(False)
                    self.status_label = ui.label("대기 중").classes("font-semibold text-slate-300 truncate min-w-0")
                with ui.row().classes("items-center gap-2 flex-shrink-0 no-wrap"):
                    self.timeline.build_status_buttons()
                    self.round_badge = ui.badge("Ready", color="slate-700").props("dense")
            self.timeline.build_area()

        # 메인 피드와 동일한 타이머들. 백그라운드 수신 태스크에서 생성한 타이머는 동작하지 않으므로 UI 빌드 시점에 등록합니다
        # (`CardTimeline.scroll_to_bottom` 주석 참고).
        ui.timer(STREAM_RENDER_INTERVAL, self.timeline.flush_streams)
        ui.timer(0.2, self.timeline.settle_scroll)
        ui.timer(RUN_WATCH_INTERVAL, self._watch_run)
        await self.load()

    def _build_controls(self) -> None:
        names = {a.key: a.name for a in self.agents}
        # conf.json에서 삭제된 에이전트라도 URL에 포함되어 있으면 선택 항목으로 유지합니다 (이전 발언이 남아 있을 수 있습니다).
        for key in self.focus.agent_keys:
            names.setdefault(key, key)
        with ui.column().classes("w-full gap-1 flex-shrink-0"):
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                ui.icon("record_voice_over", size="sm").classes("text-indigo-300 flex-shrink-0")
                ui.label("발언 모아 보기").classes("text-sm font-bold text-slate-100 flex-shrink-0")
                ui.label(self.session_title).classes("text-xs text-slate-400 truncate min-w-0")
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                ui.select(
                    names, value=list(self.focus.agent_keys), multiple=True, label="에이전트",
                    on_change=lambda e: self._on_agents_changed(e.value),
                ).props("dense outlined dark options-dense use-chips").classes("flex-grow min-w-0 text-xs")
                ui.button(icon="content_copy", on_click=self._copy_all).props(
                    "flat dense round size=12px color=slate-4"
                ).tooltip("이 창에 표시된 발언을 Markdown으로 복사합니다")
            with ui.row().classes("w-full items-center gap-3"):
                ui.switch(
                    "요청 함께 보기", value=self.focus.with_requests,
                    on_change=lambda e: self._set_option(with_requests=e.value),
                ).props("dense dark color=indigo-4").classes("text-xs text-slate-300").tooltip(
                    "사용자가 보낸 요청과 개입 메시지도 함께 표시합니다. 에이전트가 어떤 내용에 답하는지 맥락을 놓치지 않도록 기본으로 켜 둡니다."
                )
                ui.switch(
                    "최근 턴만", value=self.focus.latest_turn_only,
                    on_change=lambda e: self._set_option(latest_turn_only=e.value),
                ).props("dense dark color=indigo-4").classes("text-xs text-slate-300")

    async def _load_session_info(self) -> bool:
        async with self.session_factory() as db:
            s_obj = await db.get(SessionModel, self.session_id)
            if s_obj is None:
                return False
            self.session_title = s_obj.title or ""
            # 페르소나가 잠긴 대화는 잠금 시점에 고정된 스타일 스냅샷으로 그립니다. 메인 화면 카드와 색상이 일치해야 합니다.
            self.agents = await session_roster_agents(db, s_obj, get_agent_pool())
            self._graph_spec = s_obj.graph_snapshot or None
        self._set_window_title()
        return True

    def _set_window_title(self) -> None:
        names = {a.key: a.name for a in self.agents}
        who = ", ".join(names.get(k, k) for k in self.focus.agent_keys) or "에이전트 없음"
        ui.page_title(f"{who} · 발언 모아 보기 · {APP_SHORT_NAME}")

    # ------------------------------------------------------------ 불러오기

    async def _collect(self) -> Tuple[List[Dict[str, Any]], Set[str], Optional[TurnRun]]:
        """DB 기록에 진행 중인 턴의 스냅샷을 반영한 전체 발언 목록, 스트리밍 중인 발언 ID 집합, 진행 중인 실행 객체를 반환합니다."""
        async with self.session_factory() as db:
            _rows, messages = await load_feed_messages(db, self.session_id)
        run = self.runner.get(self.session_id)
        if run is None or run.status != "running":
            return messages, set(), None
        snapshot = run.snapshot()
        messages, streaming = merge_live_messages(messages, snapshot)
        graph = snapshot.get("graph") or {}
        if graph.get("spec"):
            self._graph_spec = graph["spec"]
        return messages, streaming, run

    async def load(self) -> None:
        """DB 기록과 진행 중인 턴 상태를 바탕으로 화면을 다시 그리고, 실행 중이면 이벤트 구독을 연결합니다."""
        if self._loading or not self.timeline.alive:
            return
        self._loading = True
        try:
            self.binding.detach()
            messages, streaming, run = await self._collect()
            if not self.timeline.alive:
                return
            shown = self.focus.select(messages)
            self.focus.track(streaming, shown)
            self.timeline.set_graph_labels(node_labels(self._graph_spec))
            self.timeline.empty_text = (
                "위에서 모아 볼 에이전트를 선택하십시오." if not self.focus.agent_keys
                else "선택한 에이전트의 발언이 아직 없습니다."
            )
            self.timeline.render_all(shown, streaming_ids=self.focus.tracked)
            if run is not None:
                self._set_status(True, run.status_text or "토론 진행 중", run.round_info)
                self.binding.attach(run)
            else:
                self._set_status(False, "대기 중 · 메인 화면에서 다음 턴이 시작되면 이어서 표시합니다", "Ready")
        finally:
            self._loading = False

    async def _watch_run(self) -> None:
        """이 창에서는 새 턴을 시작하지 않으므로, 메인 화면에서 시작된 턴을 감지해 이벤트 구독을 연결합니다."""
        if self.binding.run is None and not self._loading and self.runner.is_running(self.session_id):
            await self.load()

    # ------------------------------------------------------------ 조작

    async def _on_agents_changed(self, keys: Any) -> None:
        self.focus = FocusFilter(
            [str(k) for k in (keys or [])],
            with_requests=self.focus.with_requests, latest_turn_only=self.focus.latest_turn_only,
        )
        # 새로고침해도 동일한 에이전트 선택이 유지되도록 창을 다시 열지 않고 URL만 갱신합니다.
        ui.run_javascript(f"history.replaceState(null, '', {json.dumps(focus_url(self.session_id, self.focus.agent_keys))})")
        self._set_window_title()
        await self.load()

    async def _set_option(self, **option: bool) -> None:
        self.focus = FocusFilter(
            self.focus.agent_keys,
            with_requests=option.get("with_requests", self.focus.with_requests),
            latest_turn_only=option.get("latest_turn_only", self.focus.latest_turn_only),
        )
        await self.load()

    async def _copy_all(self) -> None:
        messages, _streaming, _run = await self._collect()
        text = focus_markdown(self.focus.select(messages))
        if not text:
            ui.notify("복사할 발언이 없습니다.", type="warning", position="bottom-right")
            return
        copy_to_clipboard(text)
        ui.notify("이 창의 발언을 Markdown으로 복사했습니다.", type="positive", position="bottom-right")

    def _set_status(self, busy: bool, text: str, round_info: str = "") -> None:
        if self.status_spinner is not None and not self.status_spinner.is_deleted:
            self.status_spinner.set_visibility(busy)
        if self.status_label is not None and not self.status_label.is_deleted and text:
            self.status_label.set_text(text)
        if self.round_badge is not None and not self.round_badge.is_deleted and round_info:
            self.round_badge.set_text(round_info)

    # ------------------------------------------------------------ 이벤트

    async def apply(self, event: Event) -> None:
        etype = event.get("type")
        line = speaker_line(event)
        if line is not None:
            round_num = event.get("round", "")
            self._set_status(True, line, f"Round {round_num}" if round_num else "")
        elif etype == EventType.ROUND_STARTED:
            r, mr = event.get("round", 1), event.get("max_rounds", 3)
            self._set_status(True, f"Round {r}/{mr} 토론 진행 중", f"Round {r}/{mr}")

        if etype == EventType.GRAPH_STARTED:
            self.timeline.set_graph_labels(node_labels(event.get("spec")))
        if self.focus.accepts(event):
            if etype == EventType.MESSAGE_STREAM_START:
                self.timeline.start_streaming_message(event.get("message") or {})
            elif etype == EventType.MESSAGE_STREAM_CHUNK:
                self.timeline.append_stream_chunk(event.get("message_id", ""), event.get("delta", ""))
            elif etype == EventType.LLM_FALLBACK:
                self.timeline.mark_fallback(event.get("message_id", ""), event.get("llm_meta"))
            elif etype == EventType.TOOL_EXECUTED and isinstance(event.get("tool_call"), dict):
                self.timeline.add_tool_call(event.get("message_id", ""), event["tool_call"])
            elif etype == EventType.MESSAGE_ADDED:
                self.timeline.append_message(event.get("message") or {})

        if etype == EventType.RUN_FINISHED:
            # DB 기록이 완료된 시점입니다. 긴급 종료로 삭제된 턴이나 재실행으로 교체된 발언도 여기서 동기화합니다.
            await self.load()


def focus_markdown(messages: List[Dict[str, Any]]) -> str:
    """창에 표시된 발언 목록을 Markdown 문자열로 변환합니다. 발언자와 라운드 정보를 제목으로 사용합니다."""
    parts: List[str] = []
    for m in messages:
        content = (m.get("content") or "").strip()
        if not content:
            continue
        who = m.get("sender_name") or m.get("sender_key") or ""
        round_num = m.get("round_number")
        heading = f"### {who}" + (f" · Round {round_num}" if round_num else "")
        parts.append(f"{heading}\n\n{content}")
    return "\n\n---\n\n".join(parts)
