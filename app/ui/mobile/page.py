"""휴대폰 화면 — `/mobile` (대화 목록)과 `/mobile/{session_id}` (대화 하나).

서버 PC 의 토론을 폰 브라우저에서 지켜보는 화면입니다 (설계: 위키 `ui/mobile.md`). 전문가 화면(`/`)은
사이드바·스플리터·넓은 대화상자처럼 넓은 화면을 전제로 짜여 있어, 고쳐 쓰지 않고 필요한 것만 따로 그립니다.

* 읽기 전용입니다. 승인·질문 답변·새 지시는 아직 PC 화면에서 합니다. 응답을 기다리는 물음이 있으면
  띠로 알려 줍니다.
* 토론은 화면이 아니라 실행기(`DebateRunner`)가 돌립니다. 화면은 `RunBinding` 으로 진행 중인 실행에 붙고,
  다음 턴이 PC 에서 시작되면 타이머로 알아채 다시 붙습니다 (발언 모아 보기 창과 같은 방식).
* 폰이 잠들면 웹소켓이 끊기고, 깨면 NiceGUI 가 페이지를 처음부터 다시 그립니다. 그래서 최근 턴만
  그리고(`recent_turns`), 이전 턴은 "더 보기"로 불러옵니다.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Set, Tuple

from nicegui import ui
from sqlalchemy import select

from app.about import APP_SHORT_NAME
from app.agents.personas import session_roster_agents
from app.agents.pool import get_agent_pool
from app.database.models import ArtifactModel, SessionModel
from app.database.session import get_session_factory
from app.events import Event, EventType
from app.headless import list_sessions
from app.orchestration.graph_run import node_labels
from app.orchestration.runner import get_debate_runner
from app.orchestration.turn_run import TurnRun, WaitingRequest
from app.routes import MOBILE_PAGE, mobile_url
from app.security import LOGOUT_PATH, client_is_local
from app.ui.attention import WaitingTabTitle, waiting_text
from app.ui.components.artifact_viewer import ArtifactViewer
from app.ui.components.chat_feed.cards import CardTimeline
from app.ui.components.chat_feed.common import STREAM_RENDER_INTERVAL
from app.ui.feed_messages import load_feed_messages, merge_live_messages
from app.ui.focus.filter import speaker_line
from app.ui.mermaid_export import MERMAID_EXPORT_JS, MERMAID_IMAGE_JS
from app.ui.mobile.view import DEFAULT_TURNS, MORE_TURNS, recent_turns, short_time, strategy_label
from app.ui.run_binding import RunBinding
from app.ui.theme import CUSTOM_CSS, FAVICON_SVG

logger = logging.getLogger(__name__)

# 대화 목록이 실행·대기 상태를 다시 읽는 주기(초).
LIST_REFRESH_INTERVAL = 3.0
# 대화 화면이 PC 에서 시작된 다음 턴과 응답 대기를 확인하는 주기(초).
RUN_WATCH_INTERVAL = 1.0
# 목록에 보이는 대화 수.
LIST_LIMIT = 50

MOBILE_CSS = """
/* 주소창이 접혔다 펴지는 폰 브라우저에서도 화면 높이에 맞게 (100vh 는 주소창 뒤까지 잡힙니다). */
.mado-mobile-root { height: 100dvh; min-height: 0; }
.mado-mobile-list { min-height: 100dvh; }
/* 당겨서 새로고침이 피드 스크롤을 가로채지 않게. */
body { overscroll-behavior-y: contain; }
.mado-mobile-root .debate-feed { margin: 0; padding-right: 0; }
.mado-mobile-root .debate-timeline { gap: 10px; }
.mado-mobile-tabbar { padding-bottom: env(safe-area-inset-bottom); }
.mado-mobile-row { transition: border-color .15s ease, background .15s ease; }
.mado-mobile-row:active { background: #111a33; border-color: #6366f1; }
"""


def _page_head(title: str) -> None:
    ui.dark_mode(True)
    ui.page_title(title)
    ui.add_head_html(
        f"<style>{CUSTOM_CSS}{MOBILE_CSS}</style>"
        f"<script>{MERMAID_EXPORT_JS}</script>"
        f"<script>{MERMAID_IMAGE_JS}</script>"
    )
    ui.query("body").classes("bg-slate-950 text-slate-100")
    # NiceGUI 의 기본 여백(1rem)을 걷어 화면 높이를 그대로 씁니다.
    ui.query(".nicegui-content").classes("p-0 gap-0")


def _waiting_line(requests: List[WaitingRequest]) -> str:
    if not requests:
        return ""
    line = waiting_text(requests[0])
    return line + (f" 외 {len(requests) - 1}건" if len(requests) > 1 else "")


def _logout_button(client: Any) -> None:
    """원격 화면에만 로그아웃. 서버 PC 앞에서는 로그인이 없습니다."""
    if client_is_local(client):
        return
    ui.button(icon="logout", on_click=lambda: ui.navigate.to(LOGOUT_PATH)).props(
        "flat dense round size=13px color=slate-4"
    ).tooltip("로그아웃")


def create_mobile_pages() -> None:
    """`/mobile` 과 `/mobile/{session_id}` 를 등록합니다."""

    @ui.page(MOBILE_PAGE, title=f"{APP_SHORT_NAME} 모바일", favicon=FAVICON_SVG)
    async def mobile_list_page():
        await MobileListPage().build()

    @ui.page(MOBILE_PAGE + "/{session_id}", title=f"{APP_SHORT_NAME} 모바일", favicon=FAVICON_SVG)
    async def mobile_session_page(session_id: str):
        await MobileSessionPage(session_id).build()


# ---------------------------------------------------------------------------- 대화 목록


class MobileListPage:
    """최근 대화 목록. 진행 중·응답 대기 표시는 주기적으로 다시 읽습니다."""

    def __init__(self) -> None:
        self.client = ui.context.client
        self.runner = get_debate_runner()
        self.container: Optional[ui.column] = None
        self.waiting_box: Optional[ui.column] = None
        self.tab_title = WaitingTabTitle(f"{APP_SHORT_NAME} 모바일", APP_SHORT_NAME)
        self._signature: Optional[Tuple[Any, ...]] = None

    async def build(self) -> None:
        _page_head(f"{APP_SHORT_NAME} 모바일")
        with ui.column().classes("mado-mobile-list w-full max-w-2xl mx-auto p-3 gap-3 flex-nowrap"):
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                ui.icon("forum", size="sm").classes("text-indigo-300")
                ui.label(APP_SHORT_NAME).classes("text-base font-bold text-slate-100")
                ui.label("대화 목록").classes("text-xs text-slate-400")
                ui.space()
                ui.button("데스크톱 화면", icon="desktop_windows", on_click=lambda: ui.navigate.to("/")).props(
                    "flat dense no-caps size=12px color=slate-4"
                )
                _logout_button(self.client)
            self.waiting_box = ui.column().classes("w-full gap-1")
            self.container = ui.column().classes("w-full gap-2")
        ui.timer(LIST_REFRESH_INTERVAL, self.refresh)
        await self.refresh()

    async def refresh(self) -> None:
        if self.container is None or self.container.is_deleted:
            return
        try:
            sessions = await list_sessions(LIST_LIMIT)
        except Exception as exc:  # noqa: BLE001 - 한 번 못 읽어도 다음 주기에 다시 읽습니다
            logger.warning("Could not read the session list for the mobile page: %s", exc)
            return
        waiting = self.runner.waiting_by_session()
        signature = tuple(
            (s["session_id"], s["title"], s["updated_at"], s["running"], len(waiting.get(s["session_id"], [])))
            for s in sessions
        )
        if signature == self._signature:
            return
        self._signature = signature
        self.tab_title.show(sum(len(r) for r in waiting.values()))
        self._render_waiting(sessions, waiting)
        self._render_list(sessions, waiting)

    def _render_waiting(self, sessions: List[Dict[str, Any]], waiting: Dict[str, List[WaitingRequest]]) -> None:
        assert self.waiting_box is not None
        self.waiting_box.clear()
        titles = {s["session_id"]: s["title"] for s in sessions}
        with self.waiting_box:
            for sid, requests in waiting.items():
                with ui.row().classes(
                    "w-full items-center gap-2 px-3 py-2 rounded-lg bg-amber-500/10 border border-amber-500/40 no-wrap"
                ):
                    ui.icon("pending_actions", size="xs").classes("text-amber-300 flex-shrink-0")
                    with ui.column().classes("gap-0 min-w-0"):
                        ui.label(titles.get(sid) or "다른 대화").classes("text-xs font-bold text-amber-200 truncate")
                        ui.label(f"{_waiting_line(requests)} PC 화면에서 응답해 주십시오.").classes(
                            "text-[12px] text-amber-100/80"
                        )

    def _render_list(self, sessions: List[Dict[str, Any]], waiting: Dict[str, List[WaitingRequest]]) -> None:
        assert self.container is not None
        self.container.clear()
        with self.container:
            if not sessions:
                with ui.column().classes("w-full items-center py-16 text-center text-slate-500"):
                    ui.icon("forum", size="xl").classes("text-slate-700")
                    ui.label("아직 대화가 없습니다. PC 화면에서 대화를 시작하십시오.").classes("text-sm")
                return
            for s in sessions:
                sid = s["session_id"]
                with ui.link(target=mobile_url(sid)).classes("w-full no-underline text-inherit"):
                    with ui.column().classes(
                        "mado-mobile-row w-full gap-1 px-3 py-2.5 rounded-xl bg-slate-900 border border-slate-800"
                    ):
                        with ui.row().classes("w-full items-center gap-2 no-wrap"):
                            if s["running"]:
                                ui.spinner("dots", size="xs", color="indigo-4").classes("flex-shrink-0")
                            ui.label(s["title"] or "제목 없음").classes(
                                "text-sm font-semibold text-slate-100 truncate min-w-0 flex-grow"
                            )
                            if waiting.get(sid):
                                ui.badge("응답 대기", color="amber-8").props("dense")
                        with ui.row().classes("w-full items-center gap-2 text-[12px] text-slate-400 no-wrap"):
                            ui.label(strategy_label(s["strategy"])).classes("truncate min-w-0")
                            ui.label("·")
                            ui.label("진행 중" if s["running"] else short_time(s["updated_at"])).classes(
                                "flex-shrink-0"
                            )


# ---------------------------------------------------------------------------- 대화 하나


class MobileTimeline(CardTimeline):
    """빈 상태 안내만 휴대폰 화면에 맞춘 타임라인."""

    def render_empty_placeholder(self) -> None:
        with ui.column().classes("w-full items-center justify-center py-16 text-center text-slate-500") as self._placeholder:
            ui.icon("forum", size="xl").classes("text-slate-700 mb-2")
            ui.label("아직 발언이 없습니다.").classes("text-sm font-bold text-slate-400")
            ui.label("PC 화면에서 요청을 보내면 토론이 여기에 이어서 나타납니다.").classes("text-xs max-w-xs")

    def show_top(self) -> None:
        """맨 위를 보여 주고 자동 스크롤을 멈춥니다 (이전 턴을 더 불러온 직후).

        다시 그리면 `render_all` 이 맨 아래로 한 번 더 내려가도록 예약해 두므로, 그 예약을 거둡니다.
        """
        self._scroll_settle_pending = False
        self._scroll_settle_forced = False
        self.handle_manual_scroll()
        if self.scroll_area is not None and not self.scroll_area.is_deleted:
            self.scroll_area.scroll_to(percent=0)


class MobileSessionPage:
    """대화 하나를 보는 화면. 아래쪽 탭으로 '토론'(발언 피드)과 '결과'(산출물)를 오갑니다."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.client = ui.context.client
        self.session_factory = get_session_factory()
        self.runner = get_debate_runner()
        self.title = ""
        self.keep_turns = DEFAULT_TURNS
        self.timeline = MobileTimeline(collapse_finished=True)
        self.viewer = ArtifactViewer()
        self.binding = RunBinding(self.client, self.apply, alive=lambda: self.timeline.alive, name="mobile page")
        self.tab_title = WaitingTabTitle(None, APP_SHORT_NAME)
        self._graph_spec: Optional[Dict[str, Any]] = None
        self._loading = False
        self._waiting_ids: Tuple[str, ...] = ()
        self.status_spinner: Optional[ui.spinner] = None
        self.status_label: Optional[ui.label] = None
        self.round_badge: Optional[ui.badge] = None
        self.waiting_row: Optional[ui.row] = None
        self.waiting_label: Optional[ui.label] = None
        self.more_button: Optional[ui.button] = None
        self.feed_pane: Optional[ui.column] = None
        self.result_pane: Optional[ui.column] = None
        self.tab_buttons: Dict[str, ui.button] = {}

    # ------------------------------------------------------------ 화면

    async def build(self) -> None:
        _page_head(f"{APP_SHORT_NAME} 모바일")
        if not await self._load_session_info():
            with ui.column().classes("w-full items-center py-16 gap-3 text-slate-400"):
                ui.icon("search_off", size="xl").classes("text-slate-600")
                ui.label("해당 대화를 찾을 수 없습니다. 삭제되었거나 잘못된 주소입니다.").classes("text-sm")
                ui.button("대화 목록", icon="list", on_click=lambda: ui.navigate.to(MOBILE_PAGE)).props(
                    "flat no-caps color=indigo-3"
                )
            return
        ui.page_title(f"{self.title} · {APP_SHORT_NAME} 모바일")
        self.tab_title.idle = f"{self.title} · {APP_SHORT_NAME} 모바일"

        with ui.column().classes("mado-mobile-root w-full max-w-3xl mx-auto gap-0 flex-nowrap overflow-hidden"):
            self._build_top_bar()
            with ui.column().classes("w-full flex-grow min-h-0 px-2 gap-1 flex-nowrap") as self.feed_pane:
                self.more_button = ui.button(icon="history", on_click=self._show_more).props(
                    "flat dense no-caps size=12px color=indigo-3"
                ).classes("self-center flex-shrink-0")
                self.more_button.set_visibility(False)
                self.timeline.build_area()
            with ui.column().classes("w-full flex-grow min-h-0 p-2 flex-nowrap") as self.result_pane:
                self.viewer.build_ui().classes("flex-grow min-h-0")
            self.result_pane.set_visibility(False)
            self._build_tab_bar()

        ui.timer(STREAM_RENDER_INTERVAL, self.timeline.flush_streams)
        ui.timer(0.2, self.timeline.settle_scroll)
        ui.timer(RUN_WATCH_INTERVAL, self._watch_run)
        await self.load()

    def _build_top_bar(self) -> None:
        with ui.column().classes("w-full gap-1 px-2 pt-2 pb-1 flex-shrink-0 border-b border-slate-800 bg-slate-950"):
            with ui.row().classes("w-full items-center gap-1 no-wrap"):
                ui.button(icon="arrow_back", on_click=lambda: ui.navigate.to(MOBILE_PAGE)).props(
                    "flat dense round size=13px color=slate-3"
                ).tooltip("대화 목록")
                ui.label(self.title or "제목 없음").classes("text-sm font-bold text-slate-100 truncate min-w-0 flex-grow")
                ui.button(icon="desktop_windows", on_click=lambda: ui.navigate.to("/")).props(
                    "flat dense round size=13px color=slate-4"
                ).tooltip("데스크톱 화면")
                _logout_button(self.client)
            with ui.row().classes("w-full items-center justify-between gap-2 px-1 text-xs no-wrap"):
                with ui.row().classes("items-center gap-2 min-w-0 no-wrap"):
                    self.status_spinner = ui.spinner("dots", size="sm", color="indigo-4")
                    self.status_spinner.set_visibility(False)
                    self.status_label = ui.label("대기 중").classes("font-semibold text-slate-300 truncate min-w-0")
                with ui.row().classes("items-center gap-1 flex-shrink-0 no-wrap"):
                    self.timeline.build_status_buttons()
                    self.round_badge = ui.badge("Ready", color="slate-700").props("dense")
            with ui.row().classes(
                "w-full items-start gap-2 px-3 py-2 rounded-lg bg-amber-500/10 border border-amber-500/40 no-wrap"
            ) as self.waiting_row:
                ui.icon("pending_actions", size="xs").classes("text-amber-300 flex-shrink-0 mt-0.5")
                self.waiting_label = ui.label("").classes("text-[12px] text-amber-100 min-w-0")
            self.waiting_row.set_visibility(False)

    def _build_tab_bar(self) -> None:
        with ui.row().classes(
            "mado-mobile-tabbar w-full gap-0 flex-shrink-0 border-t border-slate-800 bg-slate-950 no-wrap"
        ):
            for key, label, icon in (("feed", "토론", "forum"), ("result", "결과", "inventory_2")):
                self.tab_buttons[key] = ui.button(label, icon=icon, on_click=lambda _, k=key: self._show_tab(k)).props(
                    "flat no-caps stack size=12px"
                ).classes("flex-1 py-1")
        self._paint_tabs("feed")

    def _show_tab(self, key: str) -> None:
        if self.feed_pane is None or self.result_pane is None:
            return
        self.feed_pane.set_visibility(key == "feed")
        self.result_pane.set_visibility(key == "result")
        self._paint_tabs(key)
        if key == "feed":
            self.timeline.scroll_to_bottom()

    def _paint_tabs(self, active: str) -> None:
        for key, button in self.tab_buttons.items():
            button.props(f"color={'indigo-3' if key == active else 'grey-6'}")

    # ------------------------------------------------------------ 불러오기

    async def _load_session_info(self) -> bool:
        async with self.session_factory() as db:
            s_obj = await db.get(SessionModel, self.session_id)
            if s_obj is None:
                return False
            self.title = s_obj.title or ""
            # 잠긴 대화는 잠금 시점의 스타일로 그립니다. PC 화면의 카드와 색이 같아야 합니다.
            self.timeline.set_agent_styles(await session_roster_agents(db, s_obj, get_agent_pool()))
            self._graph_spec = s_obj.graph_snapshot or None
        return True

    async def _collect(self) -> Tuple[List[Dict[str, Any]], Set[str], Optional[TurnRun], List[Dict[str, Any]]]:
        """DB 기록에 진행 중인 턴의 스냅샷을 얹은 발언, 스트리밍 중인 발언 ID, 진행 중인 실행, 산출물."""
        async with self.session_factory() as db:
            _rows, messages = await load_feed_messages(db, self.session_id)
            arts = (await db.execute(
                select(ArtifactModel).where(ArtifactModel.session_id == self.session_id)
                .order_by(ArtifactModel.created_at)
            )).scalars().all()
        artifacts = [
            {"id": a.id, "artifact_type": a.artifact_type, "title": a.title, "content": a.content,
             "language": a.language, "created_at": a.created_at}
            for a in arts
        ]
        run = self.runner.get(self.session_id)
        if run is None or run.status != "running":
            return messages, set(), None, artifacts
        snapshot = run.snapshot()
        messages, streaming = merge_live_messages(messages, snapshot)
        graph = snapshot.get("graph") or {}
        if graph.get("spec"):
            self._graph_spec = graph["spec"]
        return messages, streaming, run, artifacts

    async def load(self) -> None:
        """DB 기록과 진행 중인 턴으로 화면을 다시 그리고, 진행 중이면 이벤트 구독을 붙입니다."""
        if self._loading or not self.timeline.alive:
            return
        self._loading = True
        try:
            self.binding.detach()
            messages, streaming, run, artifacts = await self._collect()
            if not self.timeline.alive:
                return
            shown, hidden = recent_turns(messages, self.keep_turns)
            self.timeline.set_graph_labels(node_labels(self._graph_spec))
            self.timeline.render_all(shown, streaming_ids=streaming, live_turn_id=run.turn_id if run else None)
            self._set_more(hidden)
            self.viewer.render_artifacts(artifacts)
            self._set_result_count(len(artifacts))
            if run is not None:
                self._set_status(True, run.status_text or "토론 진행 중", run.round_info)
                self.binding.attach(run)
            else:
                self._set_status(False, "대기 중 · PC 에서 다음 턴이 시작되면 이어서 보여 줍니다", "Ready")
            self._show_waiting()
        finally:
            self._loading = False

    def _set_more(self, hidden: int) -> None:
        if self.more_button is None or self.more_button.is_deleted:
            return
        self.more_button.set_text(f"이전 턴 {min(hidden, MORE_TURNS)}개 더 보기 (남은 {hidden}개)")
        self.more_button.set_visibility(hidden > 0)

    async def _show_more(self) -> None:
        self.keep_turns += MORE_TURNS
        await self.load()
        # 더 불러온 쪽은 위입니다. 맨 아래로 끌려가지 않게 맨 위를 보여 줍니다.
        self.timeline.show_top()

    def _set_result_count(self, count: int) -> None:
        button = self.tab_buttons.get("result")
        if button is not None and not button.is_deleted:
            button.set_text(f"결과 {count}" if count else "결과")

    async def _watch_run(self) -> None:
        """PC 에서 시작된 다음 턴을 알아채 붙고, 응답 대기 띠를 갱신합니다."""
        if self.binding.run is None and not self._loading and self.runner.is_running(self.session_id):
            await self.load()
            return
        self._show_waiting()

    def _show_waiting(self) -> None:
        requests = self.runner.waiting_by_session().get(self.session_id, [])
        ids = tuple(r.id for r in requests)
        if ids == self._waiting_ids:
            return
        self._waiting_ids = ids
        self.tab_title.show(len(requests))
        if self.waiting_row is None or self.waiting_row.is_deleted or self.waiting_label is None:
            return
        if requests:
            self.waiting_label.set_text(f"{_waiting_line(requests)} PC 화면에서 응답해 주십시오.")
        self.waiting_row.set_visibility(bool(requests))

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
        elif etype == EventType.MESSAGE_STREAM_START:
            self.timeline.start_streaming_message(event.get("message") or {})
        elif etype == EventType.MESSAGE_STREAM_CHUNK:
            self.timeline.append_stream_chunk(event.get("message_id", ""), event.get("delta", ""))
        elif etype == EventType.LLM_FALLBACK:
            self.timeline.mark_fallback(event.get("message_id", ""), event.get("llm_meta"))
        elif etype == EventType.TOOL_EXECUTED and isinstance(event.get("tool_call"), dict):
            self.timeline.add_tool_call(event.get("message_id", ""), event["tool_call"])
        elif etype == EventType.MESSAGE_ADDED:
            self.timeline.append_message(event.get("message") or {})
        elif etype == EventType.RUN_FINISHED:
            # DB 기록이 끝난 때입니다. 산출물과, 되돌리거나 다시 실행해 바뀐 발언도 여기서 맞춥니다.
            await self.load()
