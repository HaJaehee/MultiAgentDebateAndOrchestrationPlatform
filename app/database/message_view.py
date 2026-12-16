"""발언 DB 행을 화면·내보내기가 쓰는 딕셔너리로 옮기는 공통 부분.

전문가 화면의 피드(`app.ui.feed_messages`), 체험·쉬운 화면의 피드(`app.services.session_ops`), 대화 내보내기
(`app.services.session_records`)가 같은 발언을 각자 딕셔너리로 만들던 것을 여기 한 곳에 모았습니다. 발언 컬럼을
하나 더 화면에 실으려면 `message_fields` 만 고치면 됩니다. 도구 기록처럼 쓰는 곳마다 모양이 다른
부분은 각 호출부가 덧붙입니다.
"""

from __future__ import annotations

from typing import Any, Dict

from app.database.models import MessageModel, ToolCallRecordModel


def message_fields(m: MessageModel) -> Dict[str, Any]:
    """발언 행의 컬럼 값. 도구 기록·지난 버전·코멘트는 담지 않습니다."""
    return {
        "id": m.id,
        "sender_key": m.sender_key,
        "sender_name": m.sender_name,
        "sender_role": m.sender_role,
        "content": m.content,
        "round_number": m.round_number,
        "msg_type": m.msg_type,
        # 카드에 시작·종료 시각을 표시합니다. `created_at`은 정렬 키이므로 시각 용도로 쓰지는 않지만,
        # 두 컬럼이 도입되기 전의 발언에는 그것밖에 없으므로 함께 넘깁니다 (`app.common.timestamps.speech_timing`).
        "created_at": m.created_at,
        "started_at": m.started_at,
        "finished_at": m.finished_at,
        "turn_started_at": m.turn_started_at,
        "graph_node_id": m.graph_node_id,
        "graph_port": m.graph_port,
        # 라운드 묶음 식별 키 (턴 ID, 라운드 번호).
        "turn_id": m.turn_id,
        # 발언 번호 (ADR-052). 카드의 `S14` 칩과 본문 인용 링크에 씁니다.
        "speech_no": m.speech_no,
        "turn_meta": m.turn_meta,
        "llm_meta": m.llm_meta,
    }


def tool_security(tc: ToolCallRecordModel) -> Dict[str, str]:
    """도구 실행 하나의 보안 판정 (판정·위험도·규칙·승인자). 값이 없으면 빈 문자열."""
    return {
        "decision": tc.decision or "",
        "risk": tc.risk or "",
        "rule": tc.rule or "",
        "approver": tc.approver or "",
    }
