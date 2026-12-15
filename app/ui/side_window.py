"""대화 하나의 진행을 따라가는 읽기 전용 창의 공통 골격.

발언 모아 보기(`/focus`), 파일 변경 내역(`/changes`), 휴대폰 대화 화면(`/mobile/{id}`)이 씁니다. 세 창 모두
토론을 직접 돌리지 않고, 백그라운드 실행기(`DebateRunner`)의 진행 중인 실행에 `RunBinding` 으로 붙어 이벤트를
받습니다. 이 창들에서는 새 턴을 시작하지 않으므로, 다른 화면에서 다음 턴이 시작되면 1초 간격 타이머로 알아채
다시 붙습니다.

창마다 다른 것은 기록을 어떻게 그리느냐(`render`)와 이벤트를 어떻게 반영하느냐(`apply`)뿐입니다. 불러오기 순서,
상태 줄, 팝업 열기, 대화를 못 찾았을 때의 안내는 여기서 한 번만 정합니다.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Set, Tuple

from nicegui import ui

from app.database.session import get_session_factory
from app.events import Event, EventType
from app.orchestration.graph_run import node_labels
from app.orchestration.runner import get_debate_runner
from app.orchestration.turn_run import TurnRun
from app.ui.components.chat_feed.cards import CardTimeline
from app.ui.feed_messages import load_feed_messages, merge_live_messages
from app.ui.focus.filter import speaker_line
from app.ui.run_binding import RunBinding
from app.ui.theme import CUSTOM_CSS

# 다른 화면에서 다음 턴이 시작되었는지 확인하는 주기(초).
RUN_WATCH_INTERVAL = 1.0

NOT_FOUND_TEXT = "해당 대화를 찾을 수 없습니다. 삭제되었거나 잘못된 주소입니다."


async def open_side_window(url: str, name: str, features: str, link_text: str) -> None:
    """곁창을 팝업으로 엽니다. 브라우저 팝업 차단을 피하려면 버튼 클릭 핸들러 안에서 직접 불러야 합니다.

    같은 `name` 이면 새 창을 띄우지 않고 이미 열린 창을 앞으로 가져옵니다. 브라우저가 팝업을 막으면 사용자가
    직접 새 탭으로 열 수 있도록 링크가 든 안내 창을 띄웁니다.
    """
    opened = await ui.run_javascript(
        f"(() => {{ const w = window.open({json.dumps(url)}, {json.dumps(name)}, {json.dumps(features)});"
        " if (w) { w.focus(); return true; } return false; })()"
    )
    if opened:
        return
    with ui.dialog() as dialog, ui.card().classes("bg-slate-900 border border-slate-700 text-slate-200"):
        ui.label("브라우저가 팝업 창을 차단했습니다.").classes("text-sm font-bold")
        ui.label("이 사이트의 팝업을 허용하시거나 아래 링크를 새 탭으로 여십시오.").classes("text-xs text-slate-400")
        ui.link(link_text, url, new_tab=True).classes("text-sm text-indigo-300")
        ui.button("닫기", on_click=dialog.close).props("flat dense no-caps color=grey-4")
    dialog.open()


def dark_window_head() -> None:
    """곁창의 어두운 바탕과 공용 CSS."""
    ui.dark_mode(True)
    ui.add_head_html(f"<style>{CUSTOM_CSS}</style>")
    ui.query("body").classes("bg-slate-950")


def not_found_notice(*, gap: str = "") -> ui.column:
    """대화를 찾지 못했을 때의 안내. 돌려준 열 안에 버튼 등을 더 그릴 수 있습니다."""
    with ui.column().classes("w-full items-center py-16 text-slate-400" + (f" {gap}" if gap else "")) as column:
        ui.icon("search_off", size="xl").classes("text-slate-600")
        ui.label(NOT_FOUND_TEXT).classes("text-sm")
    return column


class StatusLine:
    """창 상단 상태 줄: 진행 표시(스피너), 상태 문구, 라운드 배지. 그리는 모양은 창마다 다르므로 위젯은 창이 만듭니다."""

    def __init__(self) -> None:
        self.spinner: Optional[ui.spinner] = None
        self.label: Optional[ui.label] = None
        self.badge: Optional[ui.badge] = None

    def set(self, busy: bool, text: str, round_info: str = "") -> None:
        if self.spinner is not None and not self.spinner.is_deleted:
            self.spinner.set_visibility(busy)
        if self.label is not None and not self.label.is_deleted and text:
            self.label.set_text(text)
        if self.badge is not None and not self.badge.is_deleted and round_info:
            self.badge.set_text(round_info)


def apply_feed_event(timeline: CardTimeline, event: Event, *, accepted: bool = True) -> None:
    """발언 스트리밍·도구 호출·완료 발언 이벤트를 타임라인에 옮깁니다.

    그래프 시작은 노드 배지에 쓰이므로 `accepted` 와 관계없이 반영합니다. `accepted` 가 False 면(모아 보지
    않는 에이전트의 발언) 그 밖의 이벤트는 건너뜁니다.
    """
    etype = event.get("type")
    if etype == EventType.GRAPH_STARTED:
        timeline.set_graph_labels(node_labels(event.get("spec")))
        return
    if not accepted:
        return
    if etype == EventType.MESSAGE_STREAM_START:
        timeline.start_streaming_message(event.get("message") or {})
    elif etype == EventType.MESSAGE_STREAM_CHUNK:
        timeline.append_stream_chunk(event.get("message_id", ""), event.get("delta", ""))
    elif etype == EventType.LLM_FALLBACK:
        timeline.mark_fallback(event.get("message_id", ""), event.get("llm_meta"))
    elif etype == EventType.TOOL_EXECUTED and isinstance(event.get("tool_call"), dict):
        timeline.add_tool_call(event.get("message_id", ""), event["tool_call"])
    elif etype == EventType.MESSAGE_ADDED:
        timeline.append_message(event.get("message") or {})


class LiveSessionWindow:
    """대화 하나의 기록과 진행 중인 턴을 그리는 읽기 전용 창. 창을 닫아도 구독만 끊기고 토론은 계속됩니다.

    하위 클래스는 `alive`(창이 아직 그려져 있는지), `render`(기록 그리기), `apply`(이벤트 하나 반영)를 채웁니다.
    """

    # 진행 중인 턴이 없을 때 상태 줄에 띄우는 문구.
    idle_text = "대기 중 · 메인 화면에서 다음 턴이 시작되면 이어서 표시합니다"
    # 라운드 시작 이벤트를 상태 줄에 옮길지. 라운드 배지가 없는 창은 끕니다.
    shows_rounds = True

    def __init__(self, session_id: str, *, name: str) -> None:
        self.session_factory = get_session_factory()
        self.runner = get_debate_runner()
        self.client = ui.context.client
        self.session_id = session_id
        self.status = StatusLine()
        self.binding = RunBinding(self.client, self.apply, alive=self.alive, name=name)
        self._loading = False
        # 그래프 토론 카드의 노드 배지에 쓸 그래프 정의. 끝난 턴은 대화에 저장된 스냅샷을, 진행 중인 턴은 실행기의 것을 씁니다.
        self._graph_spec: Optional[Dict[str, Any]] = None

    # ------------------------------------------------------------ 하위 클래스가 채우는 것

    def alive(self) -> bool:
        raise NotImplementedError

    async def render(self, messages: List[Dict[str, Any]], streaming: Set[str], run: Optional[TurnRun]) -> None:
        raise NotImplementedError

    async def apply(self, event: Event) -> None:
        raise NotImplementedError

    # ------------------------------------------------------------ 불러오기

    async def collect(self) -> Tuple[List[Dict[str, Any]], Set[str], Optional[TurnRun]]:
        """DB 기록에 진행 중인 턴의 스냅샷을 얹은 발언 목록, 스트리밍 중인 발언 ID, 진행 중인 실행."""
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
        """기록과 진행 중인 턴으로 창을 다시 그리고, 진행 중이면 이벤트 구독을 붙입니다."""
        if self._loading or not self.alive():
            return
        self._loading = True
        try:
            self.binding.detach()
            messages, streaming, run = await self.collect()
            if not self.alive():
                return
            await self.render(messages, streaming, run)
            if run is not None:
                self.status.set(True, run.status_text or "토론 진행 중", run.round_info)
                self.binding.attach(run)
            else:
                self.status.set(False, self.idle_text, "Ready")
        finally:
            self._loading = False

    async def watch_run(self) -> bool:
        """다른 화면에서 시작된 턴을 알아채 다시 불러옵니다. 다시 불러왔으면 True."""
        if self.binding.run is None and not self._loading and self.runner.is_running(self.session_id):
            await self.load()
            return True
        return False

    # ------------------------------------------------------------ 이벤트

    def show_progress(self, event: Event) -> None:
        """누가 발언 중인지, 몇 라운드인지를 상태 줄에 옮깁니다."""
        line = speaker_line(event)
        if line is not None:
            round_num = event.get("round", "")
            self.status.set(True, line, f"Round {round_num}" if round_num else "")
        elif self.shows_rounds and event.get("type") == EventType.ROUND_STARTED:
            r, mr = event.get("round", 1), event.get("max_rounds", 3)
            self.status.set(True, f"Round {r}/{mr} 토론 진행 중", f"Round {r}/{mr}")
