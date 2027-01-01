"""전문가 화면(`/`): 세션 목록, 로스터, 토론 피드, 산출물 뷰어를 한 화면에 조립합니다.

토론은 이 화면이 아니라 프로세스(`DebateRunner`)가 돌립니다. 화면은 `RunBinding`으로 진행 중인
실행에 연결되어 이벤트를 그리고(`ExpertEventView`), 새로고침하면 DB 기록과 실행 스냅샷을 결합해 다시
구성합니다(`SessionView.load`).

`ExpertPage` 는 부품을 만들어 잇고, 대화 사이를 옮겨 다니는 일과 화면 배치만 직접 합니다. 나머지는 기능별 객체가 맡습니다.

- `SessionView` (`session_view.py`): 대화 하나를 다시 그리기, 설정·도구 규칙·장부 저장, 에이전트 재동기화
- `TurnControl` (`turn_control.py`): 보내기·개입·정지·긴급 종료, 승인·질문의 답, 끊긴 턴 이어 가기·버리기
- `TurnTools` (`turn_tools.py`): 결론 카드의 분기·스킬 초안·바꾼 파일·코드 버전
- `Mentions` (`mentions.py`): @언급 제안·해석과 업로드
- `SpeechRevisions` (`speech_revisions.py`): 발언 하나 다시 실행·되돌리기·코멘트
- `ExpertEventView` (`events.py`): 진행 중인 토론의 이벤트 그리기
"""

from __future__ import annotations

from typing import Optional

from nicegui import ui

from app.common.about import APP_NAME, APP_SHORT_NAME
from app.orchestration.run.runner import get_debate_runner
from app.services.session_records import SessionRecords
from app.services.turn_records import TurnRecords
from app.services.usage_records import UsageRecords
from app.ui.attention import ATTENTION_JS, WaitingTabTitle, WaitingWatcher
from app.ui.components.artifact_viewer import ArtifactViewer
from app.ui.components.chat_feed.feed import ChatFeed, FeedActions
from app.ui.components.chat_feed.common import CITATION_JS, reveal_js
from app.ui.components.chat_feed.speech_actions import SPEECH_COMMENT_JS
from app.ui.components.quiet_splitter import SPLITTER_FREEZE_JS, QuietSplitter
from app.ui.components.roster.control import AgentRosterControl
from app.ui.components.sidebar import SessionSidebar
from app.ui.components.skill_draft_dialog import SkillDraftDialog
from app.ui.components.turn_changes import TurnChangesDialog
from app.ui.components.usage_chart import UsageDialog, UsagePanel
from app.ui.components.workspace_download import WorkspaceDownloadDialog
from app.ui.diagnostics_script import CLIENT_DIAGNOSTICS_JS
from app.ui.expert.chrome import build_about_dialog, build_header
from app.ui.expert.events import ExpertEventView
from app.ui.expert.mentions import Mentions
from app.ui.expert.session_view import SessionView
from app.ui.expert.speech_revisions import SpeechRevisions
from app.ui.expert.turn_control import TurnControl
from app.ui.expert.turn_tools import TurnTools
from app.ui.changes.page import open_changes_window
from app.ui.focus.page import open_focus_window
from app.ui.mention_input import MENTION_JS
from app.ui.mermaid_export import MERMAID_EXPORT_JS, MERMAID_IMAGE_JS
from app.ui.run_binding import RunBinding
from app.ui.stage.page import open_stage_window
from app.ui.shared.turn_controls import is_server_pc_viewer
from app.common.routes import MOBILE_PAGE
from app.ui.theme import CUSTOM_CSS, FAVICON_SVG

def create_ui() -> None:
    """전문가 화면(`/`)을 등록합니다."""
    @ui.page("/", title=APP_NAME, favicon=FAVICON_SVG)
    async def index_page():
        await ExpertPage().build()


class ExpertPage:
    """브라우저 탭 하나의 전문가 화면. 탭마다 하나씩 만들어지고, 탭이 닫히면 구독만 끊깁니다."""

    def __init__(self) -> None:
        # 이 화면이 읽고 쓰는 기록은 컨트롤러를 거칩니다. 화면은 DB 세션을 직접 열지 않습니다.
        self.sessions = SessionRecords()
        self.turns = TurnRecords()
        self.usage = UsageRecords()
        self.runner = get_debate_runner()
        self.client = ui.context.client
        self.current_session_id: Optional[str] = None
        # 채팅 피드 | 산출물 뷰어 나눔과 그 오른쪽 칸 (`show_result_viewer`). 접을 때의 비율을 기억해 둡니다.
        self.splitter: Optional[QuietSplitter] = None
        self.viewer_column: Optional[ui.column] = None
        self.viewer_split: float = 58
        # 기능별 객체. 부품은 `build` 가 만들고, 각 객체는 그것을 이 화면을 거쳐 읽습니다.
        self.session_view = SessionView(self)
        self.turn_control = TurnControl(self)
        self.turn_tools = TurnTools(self)
        # 끝난 발언 하나를 다시 실행·되돌리기, 인라인 코멘트 (ADR-036).
        self.revisions = SpeechRevisions(self)

    async def build(self) -> None:
        ui.dark_mode(True)
        ui.add_head_html(
            f"<style>{CUSTOM_CSS}</style>"
            f"<script>{MERMAID_EXPORT_JS}</script>"
            f"<script>{MERMAID_IMAGE_JS}</script>"
            f"<script>{SPLITTER_FREEZE_JS}</script>"
            f"<script>{MENTION_JS}</script>"
            f"<script>{SPEECH_COMMENT_JS}</script>"
            f"<script>{CITATION_JS}</script>"
            f"<script>{CLIENT_DIAGNOSTICS_JS}</script>"
            f"<script>{ATTENTION_JS}</script>"
        )

        # 토큰·시간 분석의 크게 보기 다이얼로그. 사이드바와 결론 카드가 공유하여 사용합니다 (ADR-048).
        self.usage_dialog = UsageDialog(self.usage)
        self.usage_dialog.build()

        self.sidebar = SessionSidebar(self.on_session_selected, self.on_new_session)
        self.sidebar.on_open_message = self.open_search_hit
        self.sidebar.usage_dialog = self.usage_dialog
        drawer = self.sidebar.build_ui()

        view, turn, tools = self.session_view, self.turn_control, self.turn_tools
        self.roster_control = AgentRosterControl(view.on_config_changed, view.on_resync_agents)
        self.mentions = Mentions(self.roster_control)
        self.chat_feed = ChatFeed(
            FeedActions(
                turn.on_send_message,
                on_interject=turn.on_interject,
                on_stop=turn.on_stop,
                on_abort=turn.on_abort,
                on_decision=turn.on_decision,
                on_tool_approval=turn.on_tool_approval,
                on_plan_approval=turn.on_plan_approval,
                viewer_is_local=self.viewer_is_local,
                mention_provider=self.mentions.provider,
                on_upload_file=self.mentions.on_upload_file,
                upload_destination=self.mentions.upload_destination,
                on_resume_turn=turn.on_resume_turn,
                on_discard_turn=turn.on_discard_turn,
                on_open_turn_changes=tools.open_turn_changes,
                on_user_question=turn.on_user_question,
                on_fork_turn=tools.on_fork_turn,
                on_draft_skill=tools.on_draft_skill,
                on_retry_speech=self.revisions.on_retry_speech,
                retry_options=self.revisions.retry_options,
                on_restore_version=self.revisions.on_restore_version,
                on_add_comment=self.revisions.on_add_comment,
                on_delete_comment=self.revisions.on_delete_comment,
                render_turn_usage=self.render_turn_usage,
                on_open_ledger=self.open_ledger,
                on_focus_agent=lambda key: open_focus_window(self.current_session_id, [key]),
                on_open_focus_picker=self.roster_control.open_focus_picker,
                on_open_changes=lambda: open_changes_window(self.current_session_id, []),
                on_open_stage=lambda: open_stage_window(self.current_session_id),
                on_open_change=lambda key, message_id, n: open_changes_window(
                    self.current_session_id, [key], f"{message_id}:{n}",
                ),
            ),
            show_ledger_strip=True,
            group_rounds=True,
            link_citations=True,
        )
        # 결론으로 스킬 초안을 만드는 창. 초안은 토론과 같은 호출기로 씁니다 (바꿔 끼운 호출기도 그대로).
        self.skill_draft = SkillDraftDialog(
            self.turns, llm_caller=lambda: self.runner.engine.llm_caller,
            on_saved=lambda: self.roster_control.refresh_skills(force=True),
        )
        # 한 턴이 바꾼 파일을 보고 되돌리는 창. 되돌리면 그 사실이 대화에 남으므로 피드를 다시 그립니다.
        self.turn_changes = TurnChangesDialog(
            self.turns, is_running=self.runner.is_running, on_reverted=self.reload_current_session,
        )
        # 작업 공간 파일 다운로드. 입력란 아래와 보고서 탭, 두 곳에서 같은 창을 엽니다.
        self.workspace_download = WorkspaceDownloadDialog(self.mentions.workspace_root)
        self.roster_control.on_open_workspace_download = self.workspace_download.open
        self.roster_control.on_tool_rules_changed = view.on_tool_rules_changed
        self.roster_control.on_ledger_edited = view.on_ledger_edited
        self.roster_control.viewer_is_local = self.viewer_is_local
        self.roster_control.on_open_tool_call = self.open_tool_call
        self.roster_control.on_strategy_view = self.show_result_viewer
        self.roster_control.on_preset_applied = self.on_preset_applied
        self.artifact_viewer = ArtifactViewer(
            on_open_workspace_files=self.workspace_download.open, load_code_versions=tools.load_code_versions,
        )

        # 로스터가 카드를 다시 그릴 때마다 채팅 피드도 같은 스타일을 전달받습니다.
        # 잠긴 대화에서는 이 값이 conf.json이 아니라 잠금 시점에 고정된 스냅샷에서 오므로,
        # 나중에 색이나 아이콘을 바꿔도 지난 발언은 그대로 남습니다.
        self.roster_control.on_roster_changed = self.chat_feed.set_agent_styles
        # 첫 화면은 카드를 곧바로 그리므로 (`build_ui`) 위 콜백을 거치지 않습니다.
        # 여기서 한 번 맞춰 두지 않으면 대화를 하나 열기 전까지 발언 카드만
        # 기본 색으로 나옵니다.
        self.chat_feed.set_agent_styles(self.roster_control.roster_agents())

        # 이 화면이 붙어 있는 백그라운드 토론의 구독. 화면이 사라지면 구독만 끊고 토론은 계속됩니다.
        self.events = ExpertEventView(self)
        self.binding = RunBinding(
            self.client, self.events.apply, alive=lambda: self.chat_feed.alive, name="expert page",
        )
        # 위 구독은 지금 보는 대화 하나의 것입니다. 승인 대기는 모든 대화를 지켜봅니다 (ADR-037).
        self.waiting = WaitingWatcher(
            self.client, self.runner,
            tab_title=WaitingTabTitle(APP_NAME, APP_SHORT_NAME),
            is_showing=self.is_showing_run,
            on_changed=self.sidebar.refresh_list,
            on_open=self.open_waiting_session,
        )

        build_header(drawer, build_about_dialog(), self.viewer_is_local)
        # 폰처럼 좁은 화면에서만 보이는 '휴대폰 화면으로' 단추 (theme.py 의 `.mado-mobile-hint`).
        with ui.link(target=MOBILE_PAGE).classes("mado-mobile-hint"):
            ui.icon("smartphone", size="xs")
            ui.label("휴대폰 화면으로")

        # Main Splitter Workspace (58% Debate Feed / 42% Artifact Viewer)
        # 드래그하는 동안 서버가 값을 되돌려 보내지 않는 스플리터 (`QuietSplitter`).
        with QuietSplitter(value=58).classes("w-full h-[calc(100vh-65px)] overflow-hidden") as splitter:
            self.splitter = splitter
            with splitter.before:
                # flex-nowrap이 없으면 NiceGUI 컬럼 기본값(flex-wrap: wrap) 때문에
                # 로스터가 커졌을 때 채팅 카드가 다음 열로 줄바꿈되어 화면 밖으로 밀려납니다.
                with ui.column().classes(
                    "w-full h-full p-3 gap-3 overflow-hidden flex flex-col flex-nowrap"
                ):
                    self.roster_control.build_ui()
                    with ui.card().classes(
                        "w-full flex-grow bg-slate-900/70 border border-slate-800 p-3 rounded-xl "
                        "shadow-lg flex flex-col flex-nowrap min-h-[240px] overflow-hidden"
                    ):
                        self.chat_feed.build_ui()

            with splitter.after:
                with ui.column().classes(
                    "w-full h-full p-3 overflow-hidden flex flex-col flex-nowrap"
                ) as self.viewer_column:
                    self.artifact_viewer.build_ui()

        # 처음 열면 가장 최근 대화를, 없으면 새 대화를 엽니다.
        latest_id = await self.sessions.latest_id()

        if latest_id:
            self.current_session_id = latest_id
            self.sidebar.current_session_id = latest_id
            await view.load(latest_id)
        else:
            await self.on_new_session()

        await self.sidebar.refresh_list()
        self.waiting.start()

    # ------------------------------------------------------------ 화면 배치

    def show_result_viewer(self, shown: bool) -> None:
        """산출물·토론 결과 뷰어를 펴거나 접습니다. 단일 에이전트 채팅은 합성도 산출물도 없어 접습니다 (ADR-067).

        접을 때의 나눔 비율을 기억했다가 펼 때 되돌립니다. 접힌 동안에는 경계를 끌 수 없게 잠급니다.
        """
        splitter, column = self.splitter, self.viewer_column
        if splitter is None or splitter.is_deleted or column is None or column.is_deleted:
            return
        if shown == column.visible:
            return
        if shown:
            splitter.value = self.viewer_split
            splitter.props(remove="disable separator-class")
        else:
            self.viewer_split = splitter.value
            splitter.value = 100
            splitter.props('disable separator-class="hidden"')
        column.set_visibility(shown)

    def render_turn_usage(self, turn_id: str) -> None:
        """결론 카드 내부에 해당 턴의 토큰·시간 패널을 렌더링합니다."""
        UsagePanel(
            self.usage, self.usage_dialog, title="이 턴의 토큰·시간",
            session_id=self.current_session_id, turn_id=turn_id,
        ).build()

    async def refresh_usage_views(self) -> None:
        """펼쳐진 토큰·시간 패널 및 열려 있는 다이얼로그를 최신 데이터로 동기화합니다. 닫혀 있는 상태에서는 조회를 생략합니다."""
        if self.sidebar.usage_panel is not None:
            await self.sidebar.usage_panel.refresh()
        await self.usage_dialog.refresh()

    def open_ledger(self) -> None:
        """요약 띠의 쟁점 칩 또는 요약 통계를 클릭했을 때 호출됩니다. 로스터 및 결정 장부 패널을 펼치고 장부 위치로 부드럽게 스크롤합니다."""
        target = self.roster_control.open_ledger()
        if target is not None:
            # 로스터 아코디언은 펼침 전환 애니메이션이 있으므로, 레이아웃이 완전히 정돈된 후 스크롤을 수행합니다 (`reveal_js`).
            ui.run_javascript(reveal_js(target.id, "start"))

    def viewer_is_local(self) -> bool:
        """이 화면이 서버 PC에서 열렸는지 확인합니다. 알 수 없으면 원격으로 간주합니다.

        "항상 허용"은 conf.json을 수정합니다. 토큰 교체 버튼과 같은 원칙으로, 서버 PC
        앞의 사용자만 허용합니다.
        """
        return is_server_pc_viewer(self.client)

    # ------------------------------------------------------------ 대화 옮겨 다니기

    async def on_session_selected(self, sid: str) -> None:
        self.current_session_id = sid
        await self.session_view.load(sid)

    async def on_new_session(self) -> None:
        sid = await self.session_view.create()
        self.current_session_id = sid
        self.sidebar.current_session_id = sid
        self.roster_control.set_personas_locked(False)
        await self.session_view.load(sid)

    async def reload_current_session(self) -> None:
        if self.current_session_id:
            await self.session_view.load(self.current_session_id)

    async def on_preset_applied(self, session_id: Optional[str], created: bool) -> None:
        """토론 프리셋 적용·복구 직후 화면의 세션·사이드바·로스터를 동기화합니다 (ADR-072)."""
        if created and session_id:
            await self._show_session(session_id)
            return
        await self.reload_current_session()
        await self.sidebar.refresh_list()

    async def _show_session(self, session_id: str) -> None:
        if session_id != self.current_session_id:
            self.sidebar.current_session_id = session_id
            await self.on_session_selected(session_id)
            await self.sidebar.refresh_list()

    def is_showing_run(self, session_id: str) -> bool:
        """이 화면이 그 대화의 진행 중인 실행을 그리고 있는가 — 승인 카드가 이 화면에 떠 있는가."""
        run = self.runner.get(session_id)
        return session_id == self.current_session_id and run is not None and self.binding.run is run

    async def open_waiting_session(self, session_id: str) -> None:
        """데스크톱 알림을 눌렀습니다. 이미 그리고 있는 대화면 카드에 적던 의견이 사라지지 않게 그대로 둡니다."""
        if self.is_showing_run(session_id):
            return
        self.sidebar.current_session_id = session_id
        await self.on_session_selected(session_id)
        await self.sidebar.refresh_list()

    async def open_search_hit(self, session_id: str, message_id: str) -> None:
        """검색 결과에서 선택된 발언: 해당 대화 세션을 열고 대상 발언 카드로 이동합니다."""
        await self._show_session(session_id)
        if not self.chat_feed.reveal_message(message_id):
            ui.notify("해당 발언을 찾을 수 없습니다 (삭제되었을 수 있습니다).", type="warning", position="bottom-right")

    async def open_tool_call(self, session_id: str, message_id: Optional[str]) -> None:
        """보안 감사에서 고른 호출: 그 대화를 열고, 호출을 담은 발언 카드로 이동합니다.

        미완료 발언에서 실행된 도구 호출은 연결된 발언이 없으므로 세션만 포커스합니다.
        """
        if message_id:
            await self.open_search_hit(session_id, message_id)
        else:
            await self._show_session(session_id)
