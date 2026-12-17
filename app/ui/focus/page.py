"""발언 모아 보기 창 — `/focus/{session_id}?agents=coder,critic`.

특정 대화에서 선택한 에이전트의 발언만 따로 띄우는 별도 브라우저 창입니다. 보조 모니터에 띄워 두고
에이전트의 발언을 연속으로 읽기 위한 용도이므로 완료된 발언도 접지 않습니다. 이 창은 읽기 전용이며,
메시지 입력·정지·승인은 메인 화면에서만 수행합니다.

진행 중인 실행에 붙고 다음 턴을 알아채는 골격은 `app/ui/side_window.py` 의 `LiveSessionWindow` 입니다. 이 창은
선택한 에이전트의 발언만 선별해 그립니다(`FocusFilter`).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Set

from nicegui import ui

from app.common.about import APP_SHORT_NAME
from app.agents.base import Agent
from app.agents.personas import session_roster_agents
from app.agents.pool import get_agent_pool
from app.database.models import SessionModel
from app.common.events import Event, EventType
from app.orchestration.graphs.graph_run import node_labels
from app.orchestration.run.turn_run import TurnRun
from app.common.routes import FOCUS_PAGE, focus_url
from app.ui.clipboard import copy_to_clipboard
from app.ui.components.chat_feed.cards import CardTimeline
from app.ui.components.chat_feed.common import STREAM_RENDER_INTERVAL
from app.ui.focus.filter import FocusFilter, parse_agent_keys
from app.ui.side_window import (
    RUN_WATCH_INTERVAL,
    LiveSessionWindow,
    apply_feed_event,
    dark_window_head,
    not_found_notice,
    open_side_window,
)
from app.ui.theme import FAVICON_SVG

logger = logging.getLogger(__name__)

# 팝업 창 크기. 메인 화면 옆이나 보조 모니터에 세로로 길게 배치하는 구성을 기준으로 설정했습니다.
WINDOW_FEATURES = "popup,width=720,height=920"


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
    name = "mado-focus-" + session_id + "-" + "-".join(agent_keys)
    await open_side_window(focus_url(session_id, agent_keys), name, WINDOW_FEATURES, "발언 모아 보기 열기")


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


class FocusPage(LiveSessionWindow):
    """발언 모아 보기 창을 제어하는 페이지 클래스. 창을 닫아도 이벤트 구독만 해제되며 진행 중인 토론은 계속됩니다."""

    def __init__(self, session_id: str, agent_keys: List[str]) -> None:
        self.focus = FocusFilter(agent_keys)
        self.agents: List[Agent] = []
        self.session_title = ""
        self.timeline = FocusTimeline(collapse_finished=False)
        super().__init__(session_id, name="focus window")

    def alive(self) -> bool:
        return self.timeline.alive

    # ------------------------------------------------------------ 화면

    async def build(self) -> None:
        dark_window_head()
        if not await self._load_session_info():
            not_found_notice()
            return
        self.timeline.set_agent_styles(self.agents)

        with ui.column().classes("w-full h-screen p-3 gap-2 flex-nowrap overflow-hidden"):
            self._build_controls()
            with ui.row().classes(
                "w-full items-center justify-between px-3 py-1.5 bg-slate-900/90 border border-slate-800 "
                "rounded-lg text-xs flex-shrink-0 no-wrap"
            ):
                with ui.row().classes("items-center gap-2 min-w-0 no-wrap"):
                    self.status.spinner = ui.spinner("dots", size="sm", color="indigo-4")
                    self.status.spinner.set_visibility(False)
                    self.status.label = ui.label("대기 중").classes("font-semibold text-slate-300 truncate min-w-0")
                with ui.row().classes("items-center gap-2 flex-shrink-0 no-wrap"):
                    self.timeline.build_status_buttons()
                    self.status.badge = ui.badge("Ready", color="slate-700").props("dense")
            self.timeline.build_area()

        # 메인 피드와 동일한 타이머들. 백그라운드 수신 태스크에서 생성한 타이머는 동작하지 않으므로 UI 빌드 시점에 등록합니다
        # (`ScrollFollow.scroll_to_bottom` 주석 참고).
        ui.timer(STREAM_RENDER_INTERVAL, self.timeline.flush_streams)
        ui.timer(0.2, self.timeline.scroll.settle)
        ui.timer(RUN_WATCH_INTERVAL, self.watch_run)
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

    async def render(self, messages: List[Dict[str, Any]], streaming: Set[str], run: Optional[TurnRun]) -> None:
        shown = self.focus.select(messages)
        self.focus.track(streaming, shown)
        self.timeline.set_graph_labels(node_labels(self._graph_spec))
        self.timeline.empty_text = (
            "위에서 모아 볼 에이전트를 선택하십시오." if not self.focus.agent_keys
            else "선택한 에이전트의 발언이 아직 없습니다."
        )
        self.timeline.render_all(shown, streaming_ids=self.focus.tracked)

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
        messages, _streaming, _run = await self.collect()
        text = focus_markdown(self.focus.select(messages))
        if not text:
            ui.notify("복사할 발언이 없습니다.", type="warning", position="bottom-right")
            return
        copy_to_clipboard(text)
        ui.notify("이 창의 발언을 Markdown으로 복사했습니다.", type="positive", position="bottom-right")

    # ------------------------------------------------------------ 이벤트

    async def apply(self, event: Event) -> None:
        self.show_progress(event)
        apply_feed_event(self.timeline, event, accepted=self.focus.accepts(event))
        if event.get("type") == EventType.RUN_FINISHED:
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
