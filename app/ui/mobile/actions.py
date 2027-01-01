"""모바일 대화 화면의 원격 승인·질문·한도·긴급 종료 패널 (`MobileActions`).

데스크톱의 `ApprovalCards`·`PlanApprovalCard`·`DecisionBar`를 모바일 전용 `응답` 탭 안에
그대로 재사용합니다. 보안 경계는 데스크톱 원격 화면과 동일합니다(`ADR-068`):

* `viewer_is_local` 이 `client_is_local(client)` 를 사용하므로 폰·원격 브라우저에서는
  `항상 허용/거부`(`conf.json` 쓰기) 버튼이 숨겨지고 `approver="remote"` 로 기록됩니다.
* 계획 승인의 긴급 종료(Abort)는 모바일 실수 탭을 막기 위해 확인 대화상자를 거친 뒤 실행합니다.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional

from nicegui import ui

from app.common.events import Event, EventType
from app.services.turn_records import TurnRecords
from app.ui.components.chat_feed.approvals import ApprovalCards, PlanApprovalCard
from app.ui.components.chat_feed.decisions import DecisionBar
from app.ui.shared.turn_controls import (
    TurnTexts,
    answer_decision,
    answer_plan_approval,
    answer_tool_approval,
    answer_user_question,
    approver_of,
    is_server_pc_viewer,
)

logger = logging.getLogger(__name__)

MOBILE_TURN_TEXTS = TurnTexts(
    running="이 대화의 토론이 이미 진행 중입니다.",
    start_failed="요청을 시작하지 못했습니다",
    resume_failed="턴을 다시 시작하지 못했습니다",
    resume_stale="이미 처리된 턴입니다.",
    decision_stale="이미 처리된 요청입니다 (시간이 만료되었거나 다른 화면에서 응답했습니다).",
    stop_requested="현재 발언을 마치는 대로 결론을 합성하도록 정지를 요청했습니다.",
    no_run="진행 중인 토론이 없습니다.",
    error_badge="Error",
    idle_badge="Ready",
    position="top",
)


class _MobileFeedAdapter:
    """`turn_controls` 공용 헬퍼가 필요로 하는 최소 피드 인터페이스 어댑터."""

    def __init__(self, actions: "MobileActions") -> None:
        self._actions = actions

    def remove_approval(self, request_id: str) -> None:
        self._actions.approvals.remove_approval(request_id)

    def clear_plan_approval(self, request_id: Optional[str] = None) -> None:
        self._actions.plan.clear_plan_approval(request_id)

    def clear_budget_request(self, request_id: Optional[str] = None) -> None:
        self._actions.decision.clear_request(request_id)


class MobileActions:
    """모바일 `응답` 탭의 승인·질문·한도·긴급 종료 제어기."""

    def __init__(
        self,
        *,
        session_id: str,
        runner: Any,
        client: Any,
        alive: Callable[[], bool],
        style_for: Callable[[str], Dict[str, Any]],
        on_changed: Callable[[], None],
        on_aborted: Callable[[str], Awaitable[None]],
    ) -> None:
        self.session_id = session_id
        self.runner = runner
        self.client = client
        self.alive = alive
        self.on_changed = on_changed
        self.on_aborted = on_aborted
        self.turns = TurnRecords()
        self._adapter = _MobileFeedAdapter(self)
        self._empty_box: Optional[ui.column] = None
        self._abort_dialog: Optional[ui.dialog] = None

        self.approvals = ApprovalCards(
            alive=alive,
            on_tool_approval=self._on_tool_approval,
            on_user_question=self._on_user_question,
            viewer_is_local=self.viewer_is_local,
        )
        self.plan = PlanApprovalCard(
            alive=alive,
            style_for=style_for,
            request_abort=self._open_abort_dialog,
            can_abort=True,
            on_plan_approval=self._on_plan_approval,
        )
        self.decision = DecisionBar(
            alive=alive,
            on_decision=self._on_decision,
        )

    def viewer_is_local(self) -> bool:
        return is_server_pc_viewer(self.client)

    def build(self) -> None:
        """모바일 `응답` 탭 내부 레이아웃과 긴급 종료 확인 대화상자를 그립니다."""
        self.decision.build()
        self.plan.build()
        self.approvals.build()
        # 모바일 전용 탭에서는 전체 높이를 스크롤 영역으로 쓰므로 데스크톱용 40~45vh 상한을 풉니다.
        if self.plan.column is not None:
            self.plan.column.classes(remove="max-h-[40vh] overflow-y-auto")
        if self.approvals.column is not None:
            self.approvals.column.classes(remove="max-h-[45vh] overflow-y-auto")
        with ui.column().classes("w-full items-center justify-center py-16 text-center text-slate-500") as self._empty_box:
            ui.icon("task_alt", size="xl").classes("text-slate-700 mb-2")
            ui.label("대기 중인 승인·질문이 없습니다.").classes("text-sm font-semibold text-slate-400")
            ui.label("도구 승인, 계획 승인, 에이전트 질문이 도착하면 이곳에 표시됩니다.").classes("text-xs max-w-xs")
        self._build_abort_dialog()

    def _build_abort_dialog(self) -> None:
        with ui.dialog() as self._abort_dialog, ui.card().classes(
            "bg-slate-900 border border-red-800 text-slate-200 max-w-sm w-[92vw]"
        ):
            ui.label("토론을 긴급 종료하시겠습니까?").classes("text-base font-bold text-red-300")
            ui.label(
                "진행 중인 턴을 즉시 중단하고, 이번 턴의 요청과 발언·산출물을 기록에서 삭제합니다. "
                "지금까지의 내용으로 결론을 받으려면 상단의 '정지' 버튼을 이용하십시오."
            ).classes("text-xs text-slate-300 leading-relaxed")
            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("취소", on_click=self._abort_dialog.close).props("flat dense no-caps color=grey-4")
                ui.button("긴급 종료", icon="cancel", on_click=self._confirm_abort).props(
                    "unelevated dense no-caps color=red-7"
                )

    def _open_abort_dialog(self) -> None:
        if self._abort_dialog is not None and not self._abort_dialog.is_deleted:
            self._abort_dialog.open()

    async def _confirm_abort(self) -> None:
        if self._abort_dialog is not None:
            self._abort_dialog.close()
        produced = await self.runner.abort(self.session_id)
        if produced is None:
            ui.notify("중단할 진행 중인 토론이 없습니다.", type="info", position="top")
            return
        if not produced.get("retry_target"):
            await self.turns.discard(
                self.session_id,
                produced.get("message_ids") or [],
                produced.get("artifact_ids") or [],
                turn_id=produced.get("turn_id"),
            )
        self.clear_all()
        ui.notify("진행 중인 턴을 긴급 종료하고 기록에서 삭제했습니다.", type="info", position="top")
        await self.on_aborted(str(produced.get("prompt") or ""))

    def pending_count(self) -> int:
        count = len(self.approvals._cards)  # noqa: SLF001 - 현재 표시 중인 승인·질문 카드 수
        if self.plan._card is not None:  # noqa: SLF001
            count += 1
        if self.decision._request is not None:  # noqa: SLF001
            count += 1
        return count

    def _sync_empty_state(self) -> None:
        if self._empty_box is not None and not self._empty_box.is_deleted:
            self._empty_box.set_visibility(self.pending_count() == 0)

    def clear_all(self) -> None:
        self.approvals.set_approvals([])
        self.approvals.set_questions([])
        self.plan.clear_plan_approval()
        self.decision.set_request(None)
        self._sync_empty_state()
        self.on_changed()

    def sync_snapshot(self, snapshot: Optional[Dict[str, Any]]) -> None:
        if not snapshot:
            self.clear_all()
            return
        self.approvals.set_approvals(snapshot.get("tool_approvals"))
        self.approvals.set_questions(snapshot.get("user_questions"))
        self.plan.set_plan_approval(snapshot.get("plan_approval"))
        self.decision.set_request(snapshot.get("decision_request"))
        self._sync_empty_state()
        self.on_changed()

    def handle_event(self, event: Event) -> bool:
        """승인·질문·한도 관련 이벤트를 반영합니다. 대기 상태가 변했으면 True."""
        etype = event.get("type")
        changed = False
        if etype == EventType.TOOL_APPROVAL_REQUESTED:
            self.approvals.add_approval(event)
            changed = True
        elif etype == EventType.TOOL_APPROVAL_RESOLVED:
            self.approvals.remove_approval(event.get("id"))
            changed = True
        elif etype == EventType.USER_QUESTION_REQUESTED:
            self.approvals.add_question(event)
            changed = True
        elif etype == EventType.USER_QUESTION_RESOLVED:
            self.approvals.remove_approval(event.get("id"))
            changed = True
        elif etype == EventType.PLAN_APPROVAL_REQUESTED:
            self.plan.set_plan_approval(event)
            changed = True
        elif etype == EventType.PLAN_APPROVAL_RESOLVED:
            self.plan.clear_plan_approval(event.get("id"))
            changed = True
        elif etype in (EventType.TOOL_BUDGET_EXHAUSTED, EventType.CONTEXT_WINDOW_EXHAUSTED):
            self.decision.set_request(event)
            changed = True
        elif etype in (EventType.TOOL_BUDGET_RESOLVED, EventType.CONTEXT_WINDOW_RESOLVED):
            self.decision.clear_request(event.get("id"))
            changed = True
        elif etype == EventType.RUN_FINISHED:
            self.clear_all()
            return True
        if changed:
            self._sync_empty_state()
            self.on_changed()
        return changed

    def tick_countdowns(self) -> None:
        self.approvals.tick_countdowns()
        self.plan.tick_countdown()
        self.decision.tick_countdown()

    # ------------------------------------------------------------ 응답 콜백

    async def _on_tool_approval(
        self, request_id: str, decision: str, scope: List[str], reason: str,
    ) -> bool:
        accepted = answer_tool_approval(
            self.runner, self.session_id, self._adapter, request_id, decision, scope, reason,
            approver=approver_of(self.viewer_is_local()),
            stale_message="이미 처리된 요청입니다 (시간이 만료되었거나 다른 화면에서 응답했습니다).",
            position="top",
        )
        self._sync_empty_state()
        self.on_changed()
        return accepted

    async def _on_plan_approval(
        self, request_id: str, decision: str, tasks: List[Dict[str, Any]],
        comment: str, task_comments: Dict[str, str],
    ) -> bool:
        accepted = answer_plan_approval(
            self.runner, self.session_id, self._adapter, request_id, decision,
            tasks, comment, task_comments,
            approver=approver_of(self.viewer_is_local()),
            stale_message="이미 처리된 계획 승인 요청입니다.",
            position="top",
        )
        self._sync_empty_state()
        self.on_changed()
        return accepted

    async def _on_user_question(self, request_id: str, answer: str) -> bool:
        done = answer_user_question(
            self.runner, self.session_id, request_id, answer,
            approver=approver_of(self.viewer_is_local()),
            stale_message="이미 답변이 완료되었거나 만료된 질문입니다.",
            position="top",
        )
        self._sync_empty_state()
        self.on_changed()
        return done

    async def _on_decision(self, extra: int, request_id: str) -> None:
        answer_decision(
            self.runner, self.session_id, self._adapter, extra, request_id, texts=MOBILE_TURN_TEXTS,
        )
        self._sync_empty_state()
        self.on_changed()
