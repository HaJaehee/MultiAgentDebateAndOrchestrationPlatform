"""피드에 표시할 발언 목록 생성: DB 기록을 카드용 딕셔너리로 변환하고, 진행 중인 턴의 스냅샷을 반영합니다.

전문가 화면(`/`)과 발언 모아 보기 창(`/focus/...`)이 동일한 형식의 목록으로 같은 카드를 그리도록
한곳에 모아 두었습니다. 한쪽에만 필드를 추가하면 두 창에서 같은 발언이 다르게 표시됩니다.
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence, Set, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import MessageModel
from app.orchestration import speech_comments, speech_retry
from app.ui.components.chat_feed.common import clip_reloaded_output


async def load_feed_messages(db: AsyncSession, session_id: str) -> Tuple[Sequence[MessageModel], List[Dict[str, Any]]]:
    """대화의 발언 DB 행과 카드용 딕셔너리 목록을 기록된 시간 순서대로 반환합니다."""
    rows = (
        await db.execute(
            select(MessageModel).where(MessageModel.session_id == session_id).order_by(MessageModel.created_at)
        )
    ).scalars().all()
    # 다시 실행한 발언의 지난 버전과 인라인 코멘트 (ADR-036).
    revisions = await speech_retry.revisions_with_tools(db, rows)
    for entries in revisions.values():
        for entry in entries:
            for call in entry["tool_calls"]:
                call["output"] = clip_reloaded_output(call["output"])
    comments = await speech_comments.comments_by_message(db, session_id)
    return rows, [_card_message(m, revisions, comments) for m in rows]


def _card_message(
    m: MessageModel, revisions: Dict[str, Any], comments: Dict[str, List[Dict[str, Any]]]
) -> Dict[str, Any]:
    return {
        "id": m.id,
        "sender_key": m.sender_key,
        "sender_name": m.sender_name,
        "sender_role": m.sender_role,
        "content": m.content,
        "round_number": m.round_number,
        "msg_type": m.msg_type,
        # 카드에 시작·종료 시각을 표시합니다. `created_at`은 정렬 키이므로
        # 시각 용도로 쓰지는 않지만, 두 컬럼이 도입되기 전의 발언에는 그것밖에
        # 없으므로 함께 넘깁니다 (`app.timestamps.speech_timing`).
        "created_at": m.created_at,
        "started_at": m.started_at,
        "finished_at": m.finished_at,
        "turn_started_at": m.turn_started_at,
        "graph_node_id": m.graph_node_id,
        "graph_port": m.graph_port,
        # 라운드 묶음 식별 키 (턴 ID, 라운드 번호).
        "turn_id": m.turn_id,
        # 발언 번호 (ADR-052). 카드의 `S14` 칩 렌더링 및 본문 인용 링크 연결에 사용됩니다.
        "speech_no": m.speech_no,
        "turn_meta": m.turn_meta,
        "llm_meta": m.llm_meta,
        "revisions": revisions.get(m.id),
        "comments": comments.get(m.id, []),
        "tool_calls": [
            {
                "tool_name": tc.tool_name,
                "arguments": tc.arguments,
                "output": clip_reloaded_output(tc.output),
                "status": tc.status,
                "security": {
                    "decision": tc.decision or "",
                    "risk": tc.risk or "",
                    "rule": tc.rule or "",
                    "approver": tc.approver or "",
                },
                "file_change": tc.file_change,
            }
            for tc in m.tool_calls
        ] if hasattr(m, "tool_calls") and m.tool_calls else [],
    }


def merge_live_messages(
    messages: List[Dict[str, Any]], snapshot: Dict[str, Any]
) -> Tuple[List[Dict[str, Any]], Set[str]]:
    """진행 중인 턴의 스냅샷에서 아직 DB에 저장되지 않은 발언을 반영하고, 현재 스트리밍 중인 발언 ID 집합을 반환합니다.

    종료된 토론은 모든 내용이 DB에 저장되어 있으므로 스냅샷을 참조하지 않습니다(호출하는 쪽에서 실행 중일 때만 호출합니다).
    """
    known = {m["id"] for m in messages if m.get("id")}
    merged = list(messages) + [m for m in snapshot["messages"] if m.get("id") not in known]
    streaming_ids: Set[str] = set(snapshot["streaming_ids"])
    # 재실행 중인 발언은 DB에 이전 내용이 남아 있으므로, 스트리밍 청크가 그 뒤에 이어 붙지 않도록 현재까지 수신된 내용으로 교체합니다.
    streamed = {m["id"]: m for m in snapshot["messages"] if m.get("id") in streaming_ids}
    return [streamed.get(m.get("id"), m) for m in merged], streaming_ids
