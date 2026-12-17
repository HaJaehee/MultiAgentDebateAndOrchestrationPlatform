"""전문가 화면의 턴 제어: 보내기, 개입, 정지, 긴급 종료, 한도·도구·계획 승인과 확인 질문의 답, 끊긴 턴 이어 가기·버리기.

토론은 프로세스(`DebateRunner`)가 돌리고, 시작·재개·답하기의 공통 규칙은 세 화면이 같이 쓰는
`app.ui.shared.turn_controls` 에 있습니다. 여기서는 그것을 전문가 화면의 피드·로스터·사이드바와 잇습니다.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, List

from nicegui import ui

from app.ui.shared.turn_controls import (
    TurnTexts,
    answer_decision,
    answer_plan_approval,
    answer_tool_approval,
    approver_of,
    refuse_while_running,
    request_stop,
    resume_turn,
    start_turn,
)
from app.workdir.files import MentionReport

if TYPE_CHECKING:
    from app.ui.expert.page import ExpertPage

logger = logging.getLogger(__name__)

TURN_TEXTS = TurnTexts(
    running="이 세션의 토론이 아직 진행 중입니다.",
    start_failed="토론을 시작하지 못했습니다",
    resume_failed="턴을 다시 시작하지 못했습니다",
    resume_stale="이미 처리된 턴입니다.",
    decision_stale="이미 처리된 요청입니다 (유효 시간이 만료되어 자동으로 처리되었거나 토론이 종료되었습니다).",
    stop_requested=None,
    no_run="진행 중인 토론이 없습니다",
    error_badge="Error",
    idle_badge="Ready",
    position="bottom-right",
)


class TurnControl:
    def __init__(self, page: "ExpertPage") -> None:
        self.page = page

    # ------------------------------------------------------------ 시작·개입·정지

    async def on_send_message(self, prompt: str) -> None:
        """토론을 시작하고 이 화면을 붙입니다. 실제 실행은 러너가 맡습니다.

        `ChatFeed._handle_send()`가 이미 입력을 잠근 채로 들어오므로, 시작하지
        못하고 돌아갈 때는 반드시 다시 풀어 주어야 합니다.
        """
        page = self.page
        try:
            prompt, mentions = await page.mentions.with_references(prompt)
            if not page.current_session_id:
                page.current_session_id = await page.session_view.create(title=prompt[:30])
                page.sidebar.current_session_id = page.current_session_id
                page.roster_control.state.session_id = page.current_session_id

            if refuse_while_running(page.runner, page.current_session_id, page.chat_feed, texts=TURN_TEXTS):
                return

            # 시작하기 전에 지금 로스터의 설정을 저장합니다.
            await page.session_view.on_config_changed()
        except Exception as exc:  # noqa: BLE001 - 입력이 잠긴 채로 남으면 안 됩니다
            logger.error(f"Could not prepare the debate: {exc}", exc_info=True)
            page.chat_feed.set_busy(False, f"{TURN_TEXTS.start_failed}: {exc}", TURN_TEXTS.error_badge)
            ui.notify(f"{TURN_TEXTS.start_failed}: {exc}", type="negative", position="bottom-right")
            return

        # 토론은 이 페이지가 아니라 프로세스가 소유합니다. 새로고침하거나
        # 페르소나 화면에 다녀와도 중단되지 않고, 돌아오면 다시 이어 붙습니다.
        # 작업 공간이 상이한 타 세션이 실행 중이더라도 차단하지 않습니다. 폴더마다
        # MCP 서버 그룹이 독립 구동되기 때문입니다 (`app/mcp/pool.py`). 가용 슬롯이
        # 부족하면 대기열에 진입하며, 타임아웃 초과 시 `RuntimeCapacityError`로
        # 종료됩니다. 시작하지 못한 사유는 `start_turn` 이 안내합니다.
        run = start_turn(
            page.runner, page.current_session_id, page.chat_feed, prompt, texts=TURN_TEXTS,
            workspace=page.roster_control.state.workspace_dir,
            skill_designations=mentions.skill_designations, attachments=mentions.attachment_paths,
        )
        if run is None:
            return
        self._attach(run)

    def _attach(self, run: Any) -> None:
        """시작했거나 이어 가는 실행에 화면을 붙입니다. 이 대화가 도구를 쓰기 시작했으므로 MCP 구성은 여기서부터 잠깁니다."""
        page = self.page
        page.chat_feed.set_busy(True, run.status_text, run.round_info)
        page.roster_control.refresh_mcp_lock()
        page.binding.attach(run)
        if run.status != "running":
            page.chat_feed.set_busy(False, run.status_text, run.round_info)

    async def on_interject(self, text: str) -> None:
        """토론 실행 도중 전달된 사용자 개입 입력.

        새 턴을 열지 않고(러너는 세션당 하나만 돌립니다) 진행 중인 토론의
        다음 발언 차례에 유저 발언으로 끼워 넣습니다.
        """
        page = self.page
        outgoing, mentions = (
            await page.mentions.with_references(text) if page.current_session_id else (text, MentionReport())
        )
        if not page.current_session_id or not page.runner.interject(
            page.current_session_id, outgoing,
            skill_designations=mentions.skill_designations, attachments=mentions.attachment_paths,
        ):
            # 마지막 발언과 화면 갱신 사이에 눌린 경우. 글을 삼키지 않습니다.
            page.chat_feed.restore_input(text)
            page.chat_feed.set_busy(False, "진행 중인 토론이 없습니다", "Ready")
            ui.notify(
                "토론이 이미 종료되어 개입 메시지를 전달하지 못했습니다. 다시 전송하시면 새로운 턴으로 진행됩니다.",
                type="warning",
                position="bottom-right",
            )

    async def on_stop(self) -> None:
        """남은 라운드를 접고 지금까지의 토론으로 마무리하도록 요청합니다."""
        request_stop(self.page.runner, self.page.current_session_id, self.page.chat_feed, texts=TURN_TEXTS)

    async def on_abort(self) -> None:
        """요청을 잘못 보냈을 때. 토론을 끊고 그 요청을 없던 일로 되돌립니다.

        정지(`on_stop`)와 상반된 강제 취소입니다. 정상 정지는 현재까지의 논의를 기반으로
        결론을 도출하지만, 본 취소는 입력 프롬프트의 전제 오류 등으로 인해 턴 자체를
        취소합니다. 삭제된 입력 프롬프트를 입력창에 복원하여 사용자가 재작성할 수 있도록 합니다.
        """
        page = self.page
        sid = page.current_session_id
        if not sid:
            return
        current = page.runner.get(sid)
        if current is not None and current.status == "running" and current.retry_target:
            # 끝난 턴의 기록은 그대로입니다. 다시 그리고 알리기만 합니다.
            page.binding.detach()
            await page.runner.abort(sid)
            page.chat_feed.set_single_speech(False)
            await page.session_view.load(sid)
            ui.notify(
                "다시 실행을 취소했습니다. 기존 발언은 그대로이며, 이미 실행된 도구의 결과는 작업 공간에 남습니다.",
                type="info", position="bottom-right", multi_line=True,
            )
            return
        produced = await page.runner.abort(sid)
        if produced is None:
            page.chat_feed.set_busy(False, "진행 중인 토론이 없습니다", "Ready")
            ui.notify(
                "이미 종료된 토론입니다. 기록은 그대로 유지됩니다.",
                type="warning", position="bottom-right",
            )
            return

        page.binding.detach()
        started_over = await page.turns.discard(
            sid, produced["message_ids"], produced["artifact_ids"], turn_id=produced.get("turn_id"),
        )

        # 기록이 바뀌었으므로 화면을 DB 기준으로 다시 세웁니다. 취소된 실행의
        # 스냅샷은 여기서 참조되지 않습니다 (`SessionView.load` 는 실행 중인
        # 토론만 얹습니다).
        await page.session_view.load(sid)
        restored = page.chat_feed.restore_input(produced["prompt"])
        page.chat_feed.set_busy(
            False,
            "요청을 취소하였습니다 — 수정 후 다시 전송하십시오." if restored
            else "요청을 취소하였습니다 (입력창에 작성 중이던 내용이 있어 유지하였습니다).",
            "Ready",
        )
        await page.sidebar.refresh_list()
        ui.notify(
            ("토론을 중단하고 해당 요청을 기록에서 삭제하였습니다. 입력창의 내용을 수정한 후 다시 전송하십시오."
             if restored else
             "토론을 중단하고 해당 요청을 기록에서 삭제하였습니다. 입력창에 작성 중이던 내용이 있어 "
             "기존 입력 내용을 유지하였습니다.")
            + (" 아직 시작 전이므로 에이전트 구성을 다시 변경하실 수 있습니다." if started_over else ""),
            type="info", position="bottom-right",
        )

    # ------------------------------------------------------------ 토론이 기다리는 답

    async def on_decision(self, extra: int, request_id: str) -> None:
        """한도에 닿은 에이전트에게 확장 여부를 알려 줍니다 (도구 상한·컨텍스트 공통).

        답이 늦어 이미 자동 처리로 넘어갔을 수 있습니다. 그때는 조용히
        지나가지 않고, 무슨 일이 있었는지 알려 줍니다.
        """
        answer_decision(
            self.page.runner, self.page.current_session_id, self.page.chat_feed, extra, request_id, texts=TURN_TEXTS,
        )

    async def on_tool_approval(
        self, request_id: str, decision: str, scope: List[str], reason: str,
    ) -> bool:
        """도구 승인 카드의 답을 토론에 전합니다. 받아들여졌으면 True."""
        page = self.page
        if not page.current_session_id:
            return False
        return answer_tool_approval(
            page.runner, page.current_session_id, page.chat_feed, request_id, decision, scope, reason,
            approver=approver_of(page.viewer_is_local()), position="bottom-right",
            stale_message="이미 처리된 요청입니다 (유효 시간이 만료되어 거부되었거나 토론이 종료되었습니다).",
        )

    async def on_plan_approval(
        self, request_id: str, decision: str, tasks: List[Dict[str, Any]],
        comment: str, task_comments: Dict[str, str],
    ) -> bool:
        """계획 승인 카드의 답을 토론에 전합니다 (ADR-028). 받아들여졌으면 True."""
        page = self.page
        if not page.current_session_id:
            return False
        return answer_plan_approval(
            page.runner, page.current_session_id, page.chat_feed, request_id, decision,
            tasks, comment, task_comments,
            approver=approver_of(page.viewer_is_local()), position="bottom-right",
            stale_message="이미 처리된 요청입니다 (대기 시간이 끝났거나 토론이 종료되었습니다).",
        )

    async def on_user_question(self, request_id: str, answer: str) -> bool:
        """에이전트의 확인 질문에 답변을 전달합니다. 이미 처리되었거나 토론이 종료된 경우 안내합니다."""
        page = self.page
        if not page.current_session_id:
            return True
        approver = approver_of(page.viewer_is_local())
        if page.runner.resolve_user_question(page.current_session_id, request_id, answer, approver=approver):
            return True
        ui.notify("이미 답변이 완료되었거나 응답 대기 시간이 만료된 질문입니다.", type="info", position="bottom-right")
        return True

    # ------------------------------------------------------------ 끊긴 턴 (ADR-024)

    async def refresh_unfinished(self) -> None:
        """이 대화에 끊긴 턴이 있으면 안내 줄을 띄웁니다."""
        page = self.page
        if not page.current_session_id or page.runner.is_running(page.current_session_id):
            page.chat_feed.set_unfinished_turn(None)
            return
        info = await page.turns.unfinished(page.current_session_id)
        page.chat_feed.set_unfinished_turn(info.to_dict() if info else None)

    async def on_resume_turn(self, turn_id: str, mode: str) -> None:
        """끊긴 턴을 마무리하거나(`finish`) 이어 갑니다(`continue`). 실행은 러너가 맡습니다."""
        page = self.page
        session_id = page.current_session_id
        if not session_id:
            return
        resumed = await resume_turn(
            page.runner, page.turns, session_id, page.chat_feed, turn_id, mode,
            texts=TURN_TEXTS, on_stale=lambda: page.session_view.load(session_id),
        )
        if resumed is None:
            return
        run, _info = resumed
        self._attach(run)

    async def on_discard_turn(self, turn_id: str) -> None:
        """끊긴 턴을 버립니다. 긴급 종료처럼 요청 글을 입력창으로 돌려줍니다."""
        page = self.page
        sid = page.current_session_id
        if not sid:
            return
        discarded = await page.turns.discard_unfinished(sid, turn_id)
        if discarded is None:
            ui.notify("이미 처리된 턴입니다.", type="warning", position="bottom-right")
        await page.session_view.load(sid)
        if discarded is None:
            return
        info, started_over = discarded
        restored = page.chat_feed.restore_input(info.prompt)
        await page.sidebar.refresh_list()
        ui.notify(
            "끊긴 턴을 기록에서 삭제하였습니다."
            + (" 요청 내용을 입력창에 복원하였습니다." if restored else "")
            + (" 아직 시작 전이므로 에이전트 구성을 다시 변경하실 수 있습니다." if started_over else ""),
            type="info", position="bottom-right",
        )
