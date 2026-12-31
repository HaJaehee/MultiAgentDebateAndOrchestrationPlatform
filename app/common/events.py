"""토론이 화면에 알리는 이벤트의 이름표.

엔진·단계 실행기·도구 게이트·LLM 호출부가 `{"type": ..., ...}` 사전을 `on_event` 로 보내고,
실행기(`TurnRun`)가 스냅샷에 반영한 뒤 붙어 있는 화면들에 나눠 줍니다. 받는 쪽은 전문가 화면,
체험·쉬운 화면, 세션 목록, 그래프 진행 표시 등 여럿이라, 이름을 문자열로 흩어 두면 한쪽만 바뀌어도
아무 오류 없이 그 이벤트가 무시됩니다. 이름은 여기 한 곳에만 둡니다.

`EventType` 은 `str` 이므로 `event["type"] == EventType.MESSAGE_ADDED` 와 `== "message_added"` 가 같고,
JSON 으로도 그대로 나갑니다. 페이로드의 모양은 각 이벤트를 내보내는 자리의 docstring 과
`wiki/orchestration/engine-lifecycle.md` 의 표를 따릅니다.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Awaitable, Callable, Dict


class EventType(StrEnum):
    # 턴의 시작과 끝
    TURN_OPENED = "turn_opened"
    STATUS_CHANGED = "status_changed"
    RUNTIME_QUEUED = "runtime_queued"  # MCP 런타임 가용 슬롯 대기 중 (`ahead`: 선행 대기 턴 수, ADR-044)
    ROUND_STARTED = "round_started"
    DEBATE_ENDED_EARLY = "debate_ended_early"  # 결정 장부 수렴, 진단 완료 검증, 정체 회로 차단 또는 토큰 예산 초과로 인한 토론 종료
    VERDICT_RECORDED = "verdict_recorded"  # `until_verified` 모드에서 라운드별 진단 완료 판정 결과 기록
    STAGNATION_DETECTED = "stagnation_detected"  # 외부 관찰자가 N회 연속 동일 실패를 감지해 오케스트레이터 재설계로 전환 (ADR-049)
    TURN_COMPLETED = "turn_completed"
    SESSION_TITLED = "session_titled"  # 새 대화의 세션 제목이 오케스트레이터의 첫 공식 발언을 기반으로 자동 확정됨
    WORKSPACE_CHECKPOINTED = "workspace_checkpointed"  # 턴 종료 후 워크스페이스 파일 변경 내역 체크포인트 기록 완료 (v1.5)
    RUN_FINISHED = "run_finished"  # 엔진이 아니라 DebateRunner 가 보냅니다
    PERSIST_FAILED = "persist_failed"

    # 발언
    MESSAGE_STREAM_START = "message_stream_start"
    MESSAGE_STREAM_CHUNK = "message_stream_chunk"
    MESSAGE_ADDED = "message_added"
    SPEECH_REVISED = "speech_revised"  # 단일 발언 재실행 또는 이전 버전 복원 발생 (ADR-036)
    SPEECH_COMMENTS_DELIVERED = "speech_comments_delivered"  # 대상 에이전트의 발언에 인라인 코멘트 주입 완료 (ADR-036)
    LLM_FALLBACK = "llm_fallback"
    TOOL_STARTED = "tool_started"  # 도구가 보안 판정을 통과해 실행에 들어감. 거부되었거나 이름을 못 읽은 호출은 보내지 않습니다
    TOOL_EXECUTED = "tool_executed"
    PEER_CONSULTATION_STARTED = "peer_consultation_started"
    PEER_CONSULTATION_FINISHED = "peer_consultation_finished"

    # 사람의 개입
    STOP_REQUESTED = "stop_requested"
    INTERJECTION_QUEUED = "interjection_queued"
    INTERJECTIONS_DEFERRED = "interjections_deferred"

    # 한도 도달에 따른 사용자 결정 요청 (`<kind>_exhausted` / `<kind>_resolved`)
    TOOL_BUDGET_EXHAUSTED = "tool_budget_exhausted"
    TOOL_BUDGET_RESOLVED = "tool_budget_resolved"
    CONTEXT_WINDOW_EXHAUSTED = "context_window_exhausted"
    CONTEXT_WINDOW_RESOLVED = "context_window_resolved"

    # 승인 카드
    TOOL_APPROVAL_REQUESTED = "tool_approval_requested"
    TOOL_APPROVAL_RESOLVED = "tool_approval_resolved"
    PLAN_TASKS_STARTED = "plan_tasks_started"
    PLAN_APPROVAL_REQUESTED = "plan_approval_requested"
    PLAN_APPROVAL_RESOLVED = "plan_approval_resolved"
    USER_QUESTION_REQUESTED = "user_question_requested"  # 에이전트의 사용자 확인 질문 요청 (v1.5)
    USER_QUESTION_RESOLVED = "user_question_resolved"

    # 대화 기억
    CONTEXT_TRIMMED = "context_trimmed"
    CONTEXT_SUMMARIZING = "context_summarizing"
    CONTEXT_SUMMARIZED = "context_summarized"
    CONTEXT_SUMMARY_FAILED = "context_summary_failed"
    LEDGER_UPDATE_STARTED = "ledger_update_started"
    LEDGER_UPDATED = "ledger_updated"
    LEDGER_UPDATE_FAILED = "ledger_update_failed"

    # 그래프 토론
    GRAPH_STARTED = "graph_started"
    GRAPH_STEP_STARTED = "graph_step_started"
    GRAPH_GATE_DECIDED = "graph_gate_decided"
    GRAPH_FINISHED = "graph_finished"

    # 합성
    MERMAID_REPAIR_STARTED = "mermaid_repair_started"
    MERMAID_REPAIR_FINISHED = "mermaid_repair_finished"
    ARTIFACTS_SYNTHESIZED = "artifacts_synthesized"


# 결정 요청 종류(`DecisionRequest.kind`) → 응답 처리 시 발행하는 이벤트 매핑.
DECISION_RESOLVED = {
    "tool_budget": EventType.TOOL_BUDGET_RESOLVED,
    "context_window": EventType.CONTEXT_WINDOW_RESOLVED,
}

# 턴이 끝났다는 신호 둘. 화면은 둘 중 먼저 오는 것으로 입력을 다시 엽니다.
TURN_END_EVENTS = frozenset({EventType.TURN_COMPLETED, EventType.RUN_FINISHED})


def runtime_queue_label(ahead: int) -> str:
    """`RUNTIME_QUEUED` 이벤트의 상태 안내 문구를 반환합니다. 스냅샷과 실시간 화면에서 동일하게 사용합니다."""
    place = f"앞에 {ahead}개 대기" if ahead else "다음 차례"
    return f"MCP 런타임 자리를 기다리는 중입니다 ({place}). 다른 대화가 끝나거나 라운드를 마치면 시작합니다."

# 사용자 입력 및 승인 대기 상태의 변경을 유발하는 이벤트 목록 (`TurnRun.waiting_requests`).
# 물음은 턴이 끝날 때도 함께 걷히므로 턴의 끝도 포함합니다.
WAITING_EVENTS = frozenset({
    EventType.TOOL_BUDGET_EXHAUSTED, EventType.TOOL_BUDGET_RESOLVED,
    EventType.CONTEXT_WINDOW_EXHAUSTED, EventType.CONTEXT_WINDOW_RESOLVED,
    EventType.TOOL_APPROVAL_REQUESTED, EventType.TOOL_APPROVAL_RESOLVED,
    EventType.PLAN_APPROVAL_REQUESTED, EventType.PLAN_APPROVAL_RESOLVED,
    EventType.USER_QUESTION_REQUESTED, EventType.USER_QUESTION_RESOLVED,
    *TURN_END_EVENTS,
})

# 대화를 가리지 않고 물음의 변화를 듣는 이벤트 버스 채널. 대화별 채널(`session:<id>`)과 달리 바뀐
# 대화의 id 만 실립니다 — 듣는 쪽은 러너의 `waiting_by_session()` 을 읽습니다.
WAITING_CHANNEL = "waiting"

Event = Dict[str, Any]
EventCallback = Callable[[Event], Awaitable[None]]
