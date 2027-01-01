"""휴대폰 화면 — `/mobile` (대화 목록)과 `/mobile/{session_id}` (대화 하나).

서버 PC 의 토론을 폰 브라우저에서 지켜보고, 진행 중인 승인·질문·한도 요청에 바로 응답하거나
끼어들기·정지·후속 요청을 보낼 수 있는 화면입니다 (설계: 위키 `ui/mobile.md`).

* 보안 경계(`ADR-068`): `항상 허용/거부`(`conf.json` 쓰기), 새 대화 생성, 로스터·모델·작업 공간
  편집은 여전히 서버 PC 화면 전용입니다. 폰에서는 1회/이 대화 승인·질문·계획 승인·한도 결정·정지·
  끼어들기·후속 요청 전송만 지원합니다.
* 토론은 화면이 아니라 실행기(`DebateRunner`)가 돌립니다. 대화 화면은 `LiveSessionWindow` 골격으로
  진행 중인 실행에 붙고, 폰이 잠들었다 깨어나 재연결되면 정본 스냅샷에서 대기 중인 카드까지 복원합니다.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Set, Tuple

from nicegui import ui

from app.common.about import APP_SHORT_NAME
from app.agents.pool import get_agent_pool
from app.common.events import Event, EventType
from app.services.headless import list_sessions
from app.orchestration.graphs.graph_run import node_labels
from app.orchestration.run.runner import get_debate_runner
from app.orchestration.run.turn_run import TurnRun, WaitingRequest
from app.common.routes import MOBILE_PAGE, mobile_url
from app.common.security import LOGOUT_PATH, client_is_local
from app.ui.attention import WaitingTabTitle, waiting_text
from app.ui.components.artifact_viewer import ArtifactViewer
from app.ui.components.chat_feed.cards import CardTimeline
from app.ui.components.chat_feed.common import STREAM_RENDER_INTERVAL
from app.ui.mermaid_export import MERMAID_EXPORT_JS, MERMAID_IMAGE_JS
from app.ui.mobile.actions import MOBILE_TURN_TEXTS, MobileActions
from app.ui.mobile.view import DEFAULT_TURNS, MORE_TURNS, recent_turns, short_time, strategy_label
from app.ui.shared.turn_controls import request_stop, start_turn
from app.ui.side_window import RUN_WATCH_INTERVAL, LiveSessionWindow, apply_feed_event, not_found_notice
from app.ui.theme import CUSTOM_CSS, FAVICON_SVG

logger = logging.getLogger(__name__)

# 대화 목록이 실행·대기 상태를 다시 읽는 주기(초). 대화 화면은 곁창과 같은 `RUN_WATCH_INTERVAL` 로
# PC 에서 시작된 다음 턴과 응답 대기를 확인합니다.
LIST_REFRESH_INTERVAL = 3.0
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
/* iOS Safari 입력창 자동 확대 방지(16px 이상) */
.mado-mobile-root input, .mado-mobile-root textarea { font-size: 16px; }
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
    async def mobile_session_page(session_id: str, tab: str = "feed"):
        await MobileSessionPage(session_id, initial_tab=tab).build()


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
                with ui.link(target=f"{mobile_url(sid)}?tab=action").classes("w-full no-underline text-inherit"):
                    with ui.row().classes(
                        "mado-mobile-row w-full items-center gap-2 px-3 py-2 rounded-lg "
                        "bg-amber-500/10 border border-amber-500/40 no-wrap"
                    ):
                        ui.icon("pending_actions", size="xs").classes("text-amber-300 flex-shrink-0")
                        with ui.column().classes("gap-0 min-w-0 flex-grow"):
                            ui.label(titles.get(sid) or "다른 대화").classes("text-xs font-bold text-amber-200 truncate")
                            ui.label(f"{_waiting_line(requests)} · 탭하여 바로 응답").classes(
                                "text-[12px] text-amber-100/85"
                            )
                        ui.icon("chevron_right", size="xs").classes("text-amber-300 flex-shrink-0")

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


class MobileSessionPage(LiveSessionWindow):
    """대화 하나를 보고 원격 승인·질문·개입·후속 요청을 처리하는 모바일 화면."""

    idle_text = "대기 중 · 아래 입력창에서 후속 요청을 보낼 수 있습니다"

    def __init__(self, session_id: str, *, initial_tab: str = "feed") -> None:
        self.title = ""
        self._workspace_dir = ""
        self._active_tab = initial_tab if initial_tab in ("feed", "action", "result") else "feed"
        self.keep_turns = DEFAULT_TURNS
        self.timeline = MobileTimeline(collapse_finished=True)
        self.viewer = ArtifactViewer()
        self.tab_title = WaitingTabTitle(None, APP_SHORT_NAME)
        self._waiting_ids: Tuple[str, ...] = ()
        self.waiting_row: Optional[ui.row] = None
        self.waiting_label: Optional[ui.label] = None
        self.stop_button: Optional[ui.button] = None
        self.more_button: Optional[ui.button] = None
        self.feed_pane: Optional[ui.column] = None
        self.action_pane: Optional[ui.column] = None
        self.result_pane: Optional[ui.column] = None
        self.composer_row: Optional[ui.row] = None
        self.prompt_input: Optional[ui.input] = None
        self.send_button: Optional[ui.button] = None
        self.tab_buttons: Dict[str, ui.button] = {}
        super().__init__(session_id, name="mobile page")
        self.actions = MobileActions(
            session_id=session_id,
            runner=self.runner,
            client=self.client,
            alive=self.alive,
            style_for=self.timeline.style_for,
            on_changed=self._sync_action_badge,
            on_aborted=self._on_aborted,
        )

    def alive(self) -> bool:
        return self.timeline.alive

    # ------------------------------------------------------------ 화면

    async def build(self) -> None:
        _page_head(f"{APP_SHORT_NAME} 모바일")
        if not await self._load_session_info():
            with not_found_notice(gap="gap-3"):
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
            with ui.column().classes("w-full flex-grow min-h-0 p-2 gap-2 overflow-y-auto flex-nowrap") as self.action_pane:
                self.actions.build()
            with ui.column().classes("w-full flex-grow min-h-0 p-2 flex-nowrap") as self.result_pane:
                self.viewer.build_ui().classes("flex-grow min-h-0")
            self._build_composer()
            self._build_tab_bar()
            self._show_tab(self._active_tab)

        ui.timer(STREAM_RENDER_INTERVAL, self.timeline.flush_streams)
        ui.timer(0.2, self.timeline.scroll.settle)
        ui.timer(RUN_WATCH_INTERVAL, self._watch_run)
        ui.timer(1.0, self.actions.tick_countdowns)
        await self.load()

    def _build_top_bar(self) -> None:
        with ui.column().classes("w-full gap-1 px-2 pt-2 pb-1 flex-shrink-0 border-b border-slate-800 bg-slate-950"):
            with ui.row().classes("w-full items-center gap-1 no-wrap"):
                ui.button(icon="arrow_back", on_click=lambda: ui.navigate.to(MOBILE_PAGE)).props(
                    "flat dense round size=13px color=slate-3"
                ).tooltip("대화 목록")
                ui.label(self.title or "제목 없음").classes("text-sm font-bold text-slate-100 truncate min-w-0 flex-grow")
                self.stop_button = ui.button("정지", icon="stop_circle", on_click=self._on_stop).props(
                    "flat dense no-caps size=12px color=amber-4"
                ).tooltip("현재 발언을 마친 뒤 지금까지의 논의로 결론을 합성합니다.")
                self.stop_button.set_visibility(False)
                ui.button(icon="desktop_windows", on_click=lambda: ui.navigate.to("/")).props(
                    "flat dense round size=13px color=slate-4"
                ).tooltip("데스크톱 화면")
                _logout_button(self.client)
            with ui.row().classes("w-full items-center justify-between gap-2 px-1 text-xs no-wrap"):
                with ui.row().classes("items-center gap-2 min-w-0 no-wrap"):
                    self.status.spinner = ui.spinner("dots", size="sm", color="indigo-4")
                    self.status.spinner.set_visibility(False)
                    self.status.label = ui.label("대기 중").classes("font-semibold text-slate-300 truncate min-w-0")
                with ui.row().classes("items-center gap-1 flex-shrink-0 no-wrap"):
                    self.timeline.build_status_buttons()
                    self.status.badge = ui.badge("Ready", color="slate-700").props("dense")
            with ui.row().classes(
                "w-full items-center gap-2 px-3 py-2 rounded-lg bg-amber-500/15 border border-amber-500/50 "
                "no-wrap cursor-pointer"
            ) as self.waiting_row:
                ui.icon("pending_actions", size="xs").classes("text-amber-300 flex-shrink-0")
                self.waiting_label = ui.label("").classes("text-[12px] text-amber-100 min-w-0 flex-grow")
                ui.icon("chevron_right", size="xs").classes("text-amber-300 flex-shrink-0")
            self.waiting_row.on("click", lambda: self._show_tab("action"))
            self.waiting_row.set_visibility(False)

    def _build_composer(self) -> None:
        with ui.row().classes(
            "w-full items-center gap-1.5 px-2 py-1.5 flex-shrink-0 border-t border-slate-800 bg-slate-950 no-wrap"
        ) as self.composer_row:
            self.prompt_input = ui.input(placeholder="후속 요청 입력...").props(
                "outlined dense dark rounded"
            ).classes("flex-grow min-w-0")
            self.prompt_input.on("keydown.enter", lambda _e: self._on_send())
            self.send_button = ui.button(icon="send", on_click=self._on_send).props(
                "unelevated round dense color=indigo-6 size=13px"
            ).tooltip("전송")

    def _build_tab_bar(self) -> None:
        with ui.row().classes(
            "mado-mobile-tabbar w-full gap-0 flex-shrink-0 border-t border-slate-800 bg-slate-950 no-wrap"
        ):
            for key, label, icon in (
                ("feed", "토론", "forum"),
                ("action", "응답", "pending_actions"),
                ("result", "결과", "inventory_2"),
            ):
                self.tab_buttons[key] = ui.button(label, icon=icon, on_click=lambda _, k=key: self._show_tab(k)).props(
                    "flat no-caps stack size=12px"
                ).classes("flex-1 py-1")
        self._paint_tabs(self._active_tab)

    def _show_tab(self, key: str) -> None:
        if self.feed_pane is None or self.action_pane is None or self.result_pane is None:
            return
        self._active_tab = key
        self.feed_pane.set_visibility(key == "feed")
        self.action_pane.set_visibility(key == "action")
        self.result_pane.set_visibility(key == "result")
        if self.composer_row is not None and not self.composer_row.is_deleted:
            self.composer_row.set_visibility(key == "feed")
        self._paint_tabs(key)
        if key == "feed":
            self.timeline.scroll.scroll_to_bottom()

    def _paint_tabs(self, active: str) -> None:
        pending = self.actions.pending_count()
        for key, button in self.tab_buttons.items():
            if key == "action" and pending > 0 and active != "action":
                color = "amber-4"
            else:
                color = "indigo-3" if key == active else "grey-6"
            button.props(f"color={color}")

    # ------------------------------------------------------------ 불러오기

    async def _load_session_info(self) -> bool:
        # 잠긴 대화는 잠금 시점의 스타일로 그립니다. PC 화면의 카드와 색이 같아야 합니다.
        head = await self.sessions.header(self.session_id, get_agent_pool())
        if head is None:
            return False
        self.title = head.title
        self._workspace_dir = str(getattr(head, "workspace_dir", "") or "")
        self.timeline.set_agent_styles(head.agents)
        self._graph_spec = head.graph_spec
        return True

    async def render(self, messages: List[Dict[str, Any]], streaming: Set[str], run: Optional[TurnRun]) -> None:
        shown, hidden = recent_turns(messages, self.keep_turns)
        self.timeline.set_graph_labels(node_labels(self._graph_spec))
        self.timeline.render_all(shown, streaming_ids=streaming, live_turn_id=run.turn_id if run else None)
        self._set_more(hidden)
        artifacts = await self.sessions.artifacts(self.session_id)
        self.viewer.render_artifacts(artifacts)
        self._set_result_count(len(artifacts))

    async def load(self) -> None:
        """기록과 진행 중인 턴으로 화면을 다시 그리고, 응답 카드·입력창 상태도 맞춥니다."""
        await super().load()
        run = self.runner.get(self.session_id)
        running = run is not None and run.status == "running"
        self.actions.sync_snapshot(run.snapshot() if running else None)
        self._sync_controls(running)
        self._show_waiting()

    def _sync_controls(self, running: bool) -> None:
        if self.stop_button is not None and not self.stop_button.is_deleted:
            self.stop_button.set_visibility(running)
        if self.prompt_input is not None and not self.prompt_input.is_deleted:
            self.prompt_input.props(
                f'placeholder="{"진행 중 끼어들기 입력..." if running else "후속 요청 입력..."}"'
            )

    def _sync_action_badge(self) -> None:
        pending = self.actions.pending_count()
        btn = self.tab_buttons.get("action")
        if btn is not None and not btn.is_deleted:
            btn.set_text(f"응답 {pending}" if pending else "응답")
        self._paint_tabs(self._active_tab)
        self._show_waiting()

    async def _on_aborted(self, prompt: str) -> None:
        self.binding.detach()
        await self.load()
        if prompt and self.prompt_input is not None and not self.prompt_input.is_deleted:
            if not str(self.prompt_input.value or "").strip():
                self.prompt_input.value = prompt

    async def _on_stop(self) -> None:
        request_stop(self.runner, self.session_id, _MobileStatusFeed(self), texts=MOBILE_TURN_TEXTS)

    async def _on_send(self) -> None:
        if self.prompt_input is None or self.prompt_input.is_deleted:
            return
        text = str(self.prompt_input.value or "").strip()
        if not text:
            return
        self.prompt_input.value = ""
        if self.runner.is_running(self.session_id):
            if self.runner.interject(self.session_id, text):
                ui.notify("끼어들기를 전달했습니다. 다음 발언 순서에 반영됩니다.", type="positive", position="top")
            else:
                self.prompt_input.value = text
                ui.notify("토론이 방금 종료되어 끼어들기를 전달하지 못했습니다.", type="warning", position="top")
            return
        run = start_turn(
            self.runner,
            self.session_id,
            _MobileStatusFeed(self),
            text,
            texts=MOBILE_TURN_TEXTS,
            workspace=self._workspace_dir or None,
            attended=True,
        )
        if run is None:
            self.prompt_input.value = text
            return
        await self.load()

    def _set_more(self, hidden: int) -> None:
        if self.more_button is None or self.more_button.is_deleted:
            return
        self.more_button.set_text(f"이전 턴 {min(hidden, MORE_TURNS)}개 더 보기 (남은 {hidden}개)")
        self.more_button.set_visibility(hidden > 0)

    async def _show_more(self) -> None:
        self.keep_turns += MORE_TURNS
        await self.load()
        # 더 불러온 쪽은 위입니다. 맨 아래로 끌려가지 않게 맨 위를 보여 줍니다.
        self.timeline.scroll.show_top()

    def _set_result_count(self, count: int) -> None:
        button = self.tab_buttons.get("result")
        if button is not None and not button.is_deleted:
            button.set_text(f"결과 {count}" if count else "결과")

    async def _watch_run(self) -> None:
        """PC 에서 시작된 다음 턴을 알아채 붙고, 응답 대기 띠를 갱신합니다."""
        if not await self.watch_run():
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
            self.waiting_label.set_text(f"{_waiting_line(requests)} · 탭하여 응답")
        self.waiting_row.set_visibility(bool(requests))

    # ------------------------------------------------------------ 이벤트

    async def apply(self, event: Event) -> None:
        self.show_progress(event)
        apply_feed_event(self.timeline, event)
        self.actions.handle_event(event)
        if event.get("type") == EventType.RUN_FINISHED:
            # DB 기록이 끝난 때입니다. 산출물과, 되돌리거나 다시 실행해 바뀐 발언도 여기서 맞춥니다.
            await self.load()


class _MobileStatusFeed:
    """`turn_controls` 공용 헬퍼가 상태 줄만 갱신하도록 넘기는 최소 어댑터."""

    def __init__(self, page: MobileSessionPage) -> None:
        self._page = page

    def set_busy(self, busy: bool, text: str, badge: str = "") -> None:
        self._page.status.set(busy, text, badge)

    def set_unfinished_turn(self, _info: Any) -> None:
        return None
