"""전문가 화면 — 끝난 발언 하나를 다시 실행하거나 지난 버전으로 되돌리기, 발언에 인라인 코멘트 달기 (ADR-036).

카드의 버튼(`ChatFeed` 의 다시 실행 대화상자·버전 화살표·코멘트 입력)이 부르는 처리기입니다. 다시 실행은
토론 한 턴처럼 `DebateRunner` 가 돌리고, 화면은 그 실행에 붙어 흐르는 글을 보여 줍니다. 끝나면 이벤트 쪽
(`ExpertEventView`)이 `after_revision` 을 불러 기록을 다시 읽습니다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Optional

from nicegui import ui

from app.ui.shared.notices import notify_error
from app.config import get_config
from app.orchestration.speaking import speech_comments, speech_retry

if TYPE_CHECKING:
    from app.ui.expert.page import ExpertPage


class SpeechRevisions:
    """발언 다시 실행·되돌리기·코멘트. 지금 보고 있는 대화(`page.current_session_id`)에 대해 동작합니다."""

    def __init__(self, page: "ExpertPage") -> None:
        self.page = page

    def _busy_with_debate(self) -> bool:
        if not self.page.current_session_id or self.page.runner.is_running(self.page.current_session_id):
            ui.notify(
                "토론이 진행 중입니다. 끝난 뒤에 다시 시도해 주십시오. 지금 전할 말은 입력창이나 코멘트로 보낼 수 있습니다.",
                type="warning", position="bottom-right", multi_line=True,
            )
            return True
        return False

    async def retry_options(self, message_id: str) -> Optional[Dict[str, Any]]:
        """단일 발언 재실행 대화상자에 전달할 옵션을 구성합니다. 재실행할 수 없는 상태면 사유를 알리고 None을 반환합니다."""
        if self._busy_with_debate():
            return None
        try:
            async with self.page.session_factory() as db:
                row, _turn = await speech_retry.load_target(db, self.page.current_session_id, message_id)
                pending = await speech_comments.pending_for(
                    db, self.page.current_session_id, row.sender_key, message_id=message_id,
                )
        except speech_retry.SpeechRetryError as exc:
            notify_error(exc, position="bottom-right", multi_line=True)
            return None
        agents = self.page.roster_control.roster_agents()
        own = next((a for a in agents if a.key == row.sender_key), None)
        options = speech_retry.connection_choices(agents, get_config().llm)
        if own is not None:
            options.pop(speech_retry.connection_id(own), None)
        return {
            "agent_name": row.sender_name,
            "position": speech_retry.position_of(row),
            "model": own.model if own is not None else "",
            "options": options,
            "comments": len(pending),
        }

    def _watch_revision(self, run, message_id: str) -> None:
        self.page.chat_feed.reveal_message(message_id)
        self.page.chat_feed.set_single_speech(True)
        self.page.chat_feed.set_busy(True, run.status_text, run.round_info)
        self.page.roster_control.refresh_mcp_lock()
        self.page.binding.attach(run)

    async def on_retry_speech(self, message_id: str, connection: str, instruction: str) -> None:
        if self._busy_with_debate():
            return
        self._watch_revision(
            self.page.runner.retry_speech(
                self.page.current_session_id, message_id, connection=connection, instruction=instruction,
                workspace=self.page.roster_control.state.workspace_dir,
            ),
            message_id,
        )

    async def on_restore_version(self, message_id: str, version: int) -> None:
        if self._busy_with_debate():
            return
        self._watch_revision(
            self.page.runner.restore_speech(
                self.page.current_session_id, message_id, version, workspace=self.page.roster_control.state.workspace_dir,
            ),
            message_id,
        )

    async def after_revision(self, event: Dict[str, Any]) -> None:
        """단일 발언 재실행이 완료되었습니다. 버전·코멘트·안내가 모두 DB에 저장되었으므로 기록을 다시 불러온 뒤 해당 카드로 스크롤합니다."""
        self.page.chat_feed.set_single_speech(False)
        if not self.page.current_session_id:
            return
        await self.page.load_session_state(self.page.current_session_id)
        self.page.chat_feed.reveal_message(event["retry_target"])
        if event.get("status") == "failed":
            error = event.get("error") or "알 수 없는 오류"
            self.page.chat_feed.set_busy(False, f"발언을 고치지 못했습니다: {error}", "Ready")
            ui.notify(f"발언을 고치지 못했습니다: {error}", type="negative", position="bottom-right", multi_line=True)
        else:
            self.page.chat_feed.set_busy(False, "대기 중", "Ready")
        await self.page.sidebar.refresh_list()

    async def on_add_comment(self, message_id: str, quote: str, comment: str) -> Optional[Dict[str, Any]]:
        if not self.page.current_session_id:
            return None
        try:
            async with self.page.session_factory() as db:
                saved = await speech_comments.add_comment(db, self.page.current_session_id, message_id, quote, comment)
        except speech_comments.SpeechCommentError as exc:
            notify_error(exc, position="bottom-right", multi_line=True)
            return None
        ui.notify(
            "코멘트를 저장했습니다. 이 발언을 쓴 에이전트의 다음 발언에 전달합니다.", type="info", position="bottom-right",
        )
        return saved

    async def on_delete_comment(self, comment_id: str) -> bool:
        if not self.page.current_session_id:
            return False
        async with self.page.session_factory() as db:
            deleted = await speech_comments.delete_pending(db, self.page.current_session_id, comment_id)
        if not deleted:
            ui.notify("이미 전달된 코멘트입니다.", type="warning", position="bottom-right")
        return deleted
