"""3D 토론장 — `/stage` (대화 목록)와 `/stage/{session_id}` (대화 하나).

에이전트들이 토론하는 모습을 보여 주는 읽기 전용 화면입니다. 누가 말하고, 어떤 도구를 쓰고, 누구에게 묻거나 누구를
인용하고, 사람의 답을 기다리는지가 보입니다. 보통은 반원으로 서고, 그래프로 진행하는 토론은 그래프 모양의 무대에
섭니다. 에이전트를 누르면 옆에 그 에이전트의 발언 전문이 열립니다. 메시지 입력·정지·승인은 메인 화면에서만 합니다.
끝난 턴은 시간 막대로 다시 볼 수 있습니다 (`replay.py`, `replay_bar.py`). 메인 화면의 상태 막대에서 엽니다.

* 진행 중인 실행에 붙고 다음 턴을 알아채는 골격은 다른 곁창과 같은 `LiveSessionWindow` 입니다.
* 장면은 `StageState` 가 만들고 `StageCanvas` 가 그립니다. 이벤트마다 보내지 않고 `STREAM_RENDER_INTERVAL` 마다
  바뀐 장면만 보냅니다.
* 발언 전문은 발언 모아 보기 창의 필터(`FocusFilter`)와 카드 타임라인을 그대로 씁니다.
* 다시 보는 동안에는 실행에서 떨어져 있습니다. 새 턴이 시작되어도 장면을 바꾸지 않고, 돌아가는 단추로만 알립니다.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from nicegui import ui

from app.agents.base import Agent
from app.agents.pool import get_agent_pool
from app.common.about import APP_SHORT_NAME
from app.common.events import Event, EventType
from app.common.routes import STAGE_PAGE, focus_url, stage_url
from app.orchestration.graphs.graph_run import GraphRunTracker, node_labels
from app.orchestration.run.turn_run import TurnRun
from app.services.headless import list_sessions
from app.services.session_records import LedgerSpan
from app.services.turn_recording import ReplayTurn
from app.services.turn_records import TurnRecords
from app.ui.components.chat_feed.cards import CardTimeline
from app.ui.components.chat_feed.common import STREAM_RENDER_INTERVAL
from app.ui.focus.filter import FocusFilter
from app.ui.mobile.view import short_time, strategy_label
from app.ui.side_window import (
    RUN_WATCH_INTERVAL,
    LiveSessionWindow,
    apply_feed_event,
    dark_window_head,
    not_found_notice,
    open_side_window,
)
from app.ui.stage.canvas import StageCanvas
from app.ui.stage.floor import graph_progress
from app.ui.stage.replay import Replay
from app.ui.stage.replay_bar import ReplayBar
from app.ui.stage.seats import Actor
from app.ui.stage.state import Activity, StageState
from app.ui.theme import FAVICON_SVG

TITLE = "3D 토론장"
# 목록에 보이는 대화 수.
LIST_LIMIT = 50
WINDOW_FEATURES = "popup,width=1400,height=900"


def create_stage_pages() -> None:
    """`/stage` 와 `/stage/{session_id}` 를 등록합니다."""

    @ui.page(STAGE_PAGE, title=f"{TITLE} · {APP_SHORT_NAME}", favicon=FAVICON_SVG)
    async def stage_list_page():
        await build_stage_list()

    @ui.page(STAGE_PAGE + "/{session_id}", title=f"{TITLE} · {APP_SHORT_NAME}", favicon=FAVICON_SVG)
    async def stage_page(session_id: str):
        await StagePage(session_id).build()


async def open_stage_window(session_id: Optional[str]) -> None:
    """3D 토론장 창을 엽니다. 대화마다 창은 하나이고, 이미 열려 있으면 앞으로 가져옵니다."""
    if not session_id:
        ui.notify("먼저 대화를 시작하거나 선택하십시오.", type="warning", position="bottom-right")
        return
    await open_side_window(stage_url(session_id), "mado-stage-" + session_id, WINDOW_FEATURES, f"{TITLE} 열기")


async def build_stage_list() -> None:
    """최근 대화 목록. 고르면 그 대화의 토론장으로 갑니다."""
    dark_window_head()
    sessions = await list_sessions(LIST_LIMIT)
    with ui.column().classes("w-full max-w-2xl mx-auto p-3 gap-2"):
        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            ui.icon("groups", size="sm").classes("text-indigo-300")
            ui.label(TITLE).classes("text-base font-bold text-slate-100")
            ui.label("볼 대화를 선택하십시오").classes("text-xs text-slate-400")
        if not sessions:
            ui.label("아직 대화가 없습니다. 메인 화면에서 대화를 시작하십시오.").classes("text-sm text-slate-500 py-8")
        for s in sessions:
            with ui.link(target=stage_url(s["session_id"])).classes("w-full no-underline text-inherit"):
                with ui.row().classes(
                    "w-full items-center gap-2 px-3 py-2.5 rounded-lg bg-slate-900 border border-slate-800 "
                    "hover:border-indigo-400 no-wrap"
                ):
                    if s["running"]:
                        ui.spinner("dots", size="xs", color="indigo-4").classes("flex-shrink-0")
                    ui.label(s["title"] or "제목 없음").classes("text-sm text-slate-100 truncate min-w-0 flex-grow")
                    ui.label(strategy_label(s["strategy"])).classes("text-xs text-slate-400 flex-shrink-0")
                    ui.label("진행 중" if s["running"] else short_time(s["updated_at"])).classes(
                        "text-xs text-slate-400 flex-shrink-0"
                    )


class SpeechTimeline(CardTimeline):
    """빈 상태 안내만 발언 전문 패널에 맞춘 타임라인."""

    def render_empty_placeholder(self) -> None:
        with ui.column().classes("w-full items-center py-12 text-center text-slate-500") as self._placeholder:
            ui.label("이 에이전트의 발언이 아직 없습니다.").classes("text-sm text-slate-400")
            ui.label("발언이 시작되면 여기에 이어서 나타납니다.").classes("text-xs")


class StagePage(LiveSessionWindow):
    """대화 하나의 토론장. 창을 닫아도 구독만 끊기고 토론은 계속됩니다."""

    def __init__(self, session_id: str) -> None:
        self.state = StageState()
        self.agents: List[Agent] = []
        self.participants: List[str] = []
        self.session_title = ""
        self.strategy = ""
        self.ledger = LedgerSpan()
        # 진행 중인 턴. 도구·자문·대기·장부는 그릴 때마다 여기서 읽습니다.
        self.run: Optional[TurnRun] = None
        # 발언 전문을 열어 둔 에이전트. 비어 있으면 패널을 닫습니다.
        self.selected = ""
        self.focus = FocusFilter([], with_requests=False)
        self.timeline = SpeechTimeline(collapse_finished=False)
        self.canvas: Optional[StageCanvas] = None
        self.panel: Optional[ui.column] = None
        self.panel_title: Optional[ui.label] = None
        self._shown: Dict[str, Any] = {}
        self.turns = TurnRecords()
        # 마지막 턴이 따라간 그래프: (턴 id, 그래프).
        self.turn_graph: Optional[Tuple[str, Dict[str, Any]]] = None
        self.bar = ReplayBar(on_move=self.paint, on_leave=self.leave_replay)
        self._replayed: Optional[ReplayTurn] = None
        # 다시 보는 동안 발언 전문에 그려 둔 발언의 id. 새 발언이 시작될 때만 다시 그립니다.
        self._panel_ids: Optional[Tuple[str, ...]] = None
        super().__init__(session_id, name="stage page")

    def alive(self) -> bool:
        return self.canvas is not None and not self.canvas.is_deleted

    # ------------------------------------------------------------ 화면

    async def build(self) -> None:
        dark_window_head()
        if not await self._load_session_info():
            not_found_notice()
            return
        ui.page_title(f"{self.session_title or '제목 없음'} · {TITLE} · {APP_SHORT_NAME}")
        ui.query(".nicegui-content").classes("p-0 gap-0")
        StageCanvas.add_styles()
        ReplayBar.add_styles()

        with ui.column().classes("w-full h-screen gap-0 flex-nowrap overflow-hidden"):
            self._build_status_row()
            with ui.element("div").classes("w-full flex-grow min-h-0 flex flex-col md:flex-row"):
                with ui.element("div").classes("relative flex-1 min-w-0 min-h-0"):
                    self._shown = self.state.view()
                    self.canvas = StageCanvas(
                        self._shown, fallback=focus_url(self.session_id, self.participants), on_pick=self.select,
                    ).classes("absolute inset-0")
                self._build_panel()
            self.bar.build()

        # 백그라운드 수신 태스크에서 만든 타이머는 동작하지 않으므로 화면을 만들 때 등록합니다.
        ui.timer(STREAM_RENDER_INTERVAL, self._on_frame)
        ui.timer(0.2, self.timeline.scroll.settle)
        ui.timer(RUN_WATCH_INTERVAL, self.watch_run)
        await self.load()

    def _build_status_row(self) -> None:
        with ui.row().classes(
            "w-full items-center gap-2 px-3 py-2 bg-slate-900 border-b border-slate-800 text-xs flex-shrink-0 no-wrap"
        ):
            ui.button(icon="arrow_back", on_click=lambda: ui.navigate.to(STAGE_PAGE)).props(
                "flat dense round size=12px color=slate-3 aria-label='대화 목록'"
            ).tooltip("대화 목록")
            ui.label(self.session_title or "제목 없음").classes(
                "text-sm font-bold text-slate-100 truncate flex-shrink-0 max-w-[45%]"
            )
            with ui.button(on_click=self._choose_turn).props(
                "flat dense no-caps size=12px color=indigo-3 aria-label='다시 보기'"
            ).classes("flex-shrink-0"):
                ui.icon("history", size="18px")
                ui.label("다시 보기").classes("max-sm:hidden ml-1")
                self.turn_menu = ui.menu().props("no-parent-event").classes("bg-slate-900 border border-slate-700")
            ui.space()
            self.status.spinner = ui.spinner("dots", size="sm", color="indigo-4")
            self.status.spinner.set_visibility(False)
            self.status.label = ui.label("대기 중").classes("text-slate-300 truncate min-w-0")
            self.status.badge = ui.badge("Ready", color="slate-700").props("dense").classes("flex-shrink-0")

    def _build_panel(self) -> None:
        with ui.column().classes(
            "w-full h-1/2 md:h-full md:w-[460px] flex-shrink-0 px-3 pt-2 gap-1 flex-nowrap bg-slate-950 "
            "border-t md:border-t-0 md:border-l border-slate-800"
        ) as self.panel:
            with ui.row().classes("w-full items-center gap-2 flex-shrink-0 no-wrap"):
                self.panel_title = ui.label("").classes("text-sm font-bold text-slate-100 truncate min-w-0 flex-grow")
                self.timeline.build_status_buttons()
                ui.button(icon="close", on_click=lambda: self.select("")).props(
                    "flat dense round size=12px color=slate-3 aria-label='발언 전문 닫기'"
                ).tooltip("닫기")
            self.timeline.build_area()
        self.panel.set_visibility(False)

    async def _load_session_info(self) -> bool:
        head = await self.sessions.header(self.session_id, get_agent_pool())
        if head is None:
            return False
        self.session_title = head.title
        self.agents = head.agents
        self.participants = head.participants
        self.strategy = head.strategy
        self.ledger = await self.sessions.ledger(self.session_id)
        self._graph_spec = head.graph_spec
        self.turn_graph = await self.turns.latest_graph(self.session_id)
        self.timeline.set_agent_styles(head.agents)
        return True

    # ------------------------------------------------------------ 불러오기

    async def load(self) -> None:
        if self.bar.replay is not None:
            return
        # 참가자는 첫 메시지를 보낼 때 정해지므로, 창을 먼저 열어 두었다면 턴이 시작될 때 자리가 바뀔 수 있습니다.
        await self._load_session_info()
        await super().load()

    async def render(self, messages: List[Dict[str, Any]], streaming: Set[str], run: Optional[TurnRun]) -> None:
        self.run = run
        self.state.load(
            self._actors(), self.participants,
            messages, streaming, strategy=self.strategy, graph=self._progress(messages), ledger=self.ledger.saved,
            ledger_before=self.ledger.saved if run is not None else self.ledger.before_last_turn,
        )
        self._render_panel(messages, streaming)
        self.paint()

    def _progress(self, messages: Sequence[Dict[str, Any]] = ()) -> Optional[GraphRunTracker]:
        """마지막 턴의 그래프가 어디까지 실행됐는지. 진행 중인 턴은 그래프가 시작된 뒤로는 실행기의 것을 봅니다."""
        if self.turn_graph is None:
            return None
        turn_id, spec = self.turn_graph
        return graph_progress(spec, [msg for msg in messages if msg.get("turn_id") == turn_id])

    def _actors(self) -> List[Actor]:
        return [Actor(a.key, a.name, a.badge_color, a.debate_stance) for a in self.agents]

    def _render_panel(self, messages: List[Dict[str, Any]], streaming: Set[str]) -> None:
        if self.panel is None or self.panel_title is None:
            return
        actor = self.state.actor(self.selected)
        self.panel.set_visibility(actor is not None)
        if actor is None:
            self.selected = ""
            return
        self.panel_title.set_text(f"{actor.name} · 발언 전문")
        self._panel_ids = None
        shown = self.focus.select(messages)
        self.focus.track(streaming, shown)
        self.timeline.set_graph_labels(node_labels(self._graph_spec))
        self.timeline.render_all(shown, streaming_ids=self.focus.tracked)

    # ------------------------------------------------------------ 조작

    async def select(self, key: str) -> None:
        """에이전트의 발언 전문을 엽니다. 열려 있는 에이전트를 다시 누르거나 빈 값을 주면 닫습니다."""
        self.selected = "" if key == self.selected else key
        self.focus = FocusFilter([self.selected] if self.selected else [], with_requests=False)
        if self.bar.replay is None:
            await self.load()
            return
        # 읽는 동안 장면이 지나가지 않게 멈춥니다.
        if self.selected:
            self.bar.pause()
        self._panel_ids = None
        self.paint()

    # ------------------------------------------------------------ 다시 보기

    async def _choose_turn(self) -> None:
        """다시 볼 턴의 목록을 엽니다. 최근 턴이 위에 있습니다."""
        found = await self.turns.replayable(self.session_id)
        self.turn_menu.clear()
        with self.turn_menu:
            if not found:
                ui.label("다시 볼 수 있는 끝난 턴이 없습니다.").classes("px-4 py-3 text-xs text-slate-300")
            for turn in reversed(found):
                with ui.menu_item(on_click=lambda t=turn: self.start_replay(t)).classes("max-w-[min(90vw,420px)]"):
                    ui.label(f"{turn.number}번째 턴").classes("text-xs font-bold whitespace-nowrap mr-2 self-center")
                    ui.label(turn.request or "요청 없음").classes("text-xs text-slate-400 truncate min-w-0 self-center")
        self.turn_menu.open()

    async def start_replay(self, turn: ReplayTurn) -> None:
        recording = await self.turns.recording(self.session_id, turn.id, get_agent_pool())
        if recording is None:
            ui.notify("이 턴의 기록을 찾을 수 없습니다. 삭제되었을 수 있습니다.", type="warning")
            return
        self.binding.detach()
        self.run = None
        self._replayed, self._panel_ids = turn, None
        self.bar.announce_run(self.runner.is_running(self.session_id))
        self.timeline.set_graph_labels(node_labels(recording.graph_spec))
        self.bar.open(Replay(recording, self._actors()))
        self.paint()

    async def leave_replay(self) -> None:
        """다시 보기를 끝내고 대화의 지금 모습으로 돌아갑니다. 진행 중인 토론이 있으면 이어서 따라갑니다."""
        self.bar.close()
        self._replayed = None
        await self.load()

    async def watch_run(self) -> bool:
        if self.bar.replay is not None:
            self.bar.announce_run(self.runner.is_running(self.session_id))
            return False
        return await super().watch_run()

    def _paint_replay(self, replay: Replay) -> Dict[str, Any]:
        """재생 위치의 상태 줄과 발언 전문을 맞추고 장면을 돌려줍니다."""
        position = self.bar.player.position
        view = replay.view(position, self.selected)
        speaking = [a["name"] for a in view["actors"] if a["speaking"]]
        self.status.set(
            self.bar.player.playing, f"{', '.join(speaking)} 발언 중" if speaking else "다시 보기",
            f"{self._replayed.number}번째 턴" if self._replayed else "",
        )
        if self.panel is None or self.panel_title is None:
            return view
        actor = replay.actor(self.selected, position) if self.selected else None
        self.panel.set_visibility(actor is not None)
        if actor is not None:
            shown = self.focus.select(replay.messages(position))
            ids = tuple(m["id"] for m in shown)
            if ids != self._panel_ids:
                self._panel_ids = ids
                self.panel_title.set_text(f"{actor.name} · 발언 전문")
                self.timeline.render_all(shown, streaming_ids=set())
        return view

    # ------------------------------------------------------------ 이벤트

    async def apply(self, event: Event) -> None:
        if self.bar.replay is not None:
            return
        self.show_progress(event)
        if event.get("type") == EventType.TURN_OPENED:
            # 창이 턴보다 먼저 붙었으면 아직 지난 턴의 그래프를 보고 있습니다.
            self.turn_graph = await self.turns.latest_graph(self.session_id)
            self.state.follow_graph(self._progress())
        self.state.apply(event)
        if self.selected:
            apply_feed_event(self.timeline, event, accepted=self.focus.accepts(event))
        if event.get("type") == EventType.RUN_FINISHED:
            # DB 기록이 완료된 시점입니다. 긴급 종료로 지운 턴이나 다시 실행한 발언도 여기서 맞춥니다.
            await self.load()

    def _on_frame(self) -> None:
        if self.bar.replay is not None:
            self.bar.tick()
        self.paint()

    def paint(self) -> None:
        """바뀐 장면과 스트리밍 카드를 그립니다. 바뀐 것이 없으면 아무것도 보내지 않습니다."""
        if self.canvas is None or self.canvas.is_deleted:
            return
        self.timeline.flush_streams()
        if self.bar.replay is not None:
            view = self._paint_replay(self.bar.replay)
        else:
            view = self.state.view(self.selected, Activity.of(self.run))
        if view != self._shown:
            self._shown = view
            self.canvas.show(view)
