"""대화 목록이 읽고 쓰는 DB — 목록과 정렬 시각, 이름 바꾸기, 삭제, 마크다운 내보내기에 쓸 기록.

사이드바는 여기서 값을 받아 그리기만 합니다. 예전에는 사이드바 안에 질의가 직접 들어 있어, 표를
하나 더하거나 컬럼을 바꾸면 화면 파일까지 고쳐야 했고, 대화를 지우는 순서(어느 표를 먼저 비우는지)가
화면의 버튼 처리기 안에 있었습니다.

내보낼 문서의 모양은 `app.export` 가 정합니다. 그쪽은 DB 를 모르는 순수 함수로 두고, 여기서 읽은
값을 넘깁니다.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import delete, desc, func, select

from app.database.models import (
    TURN_UNFINISHED,
    ArtifactModel,
    LedgerRevisionModel,
    MessageModel,
    SessionAgentModel,
    SessionModel,
    SpeechCommentModel,
    SpeechDraftModel,
    ToolCallRecordModel,
    TurnModel,
)
from app.orchestration.turns import usage_by_session
from app.session_ops import forget_checkpoints


# ---------------------------------------------------------------- 목록


async def sessions_by_recency(db) -> List[SessionModel]:
    """모든 대화, 최근에 바뀐 것부터."""
    result = await db.execute(select(SessionModel).order_by(desc(SessionModel.updated_at)))
    return list(result.scalars().all())


async def latest_session_id(db) -> Optional[str]:
    """가장 최근에 바뀐 대화. 대화가 하나도 없으면 None."""
    return await db.scalar(select(SessionModel.id).order_by(desc(SessionModel.updated_at)).limit(1))


async def unfinished_session_ids(db) -> Set[str]:
    """끊긴 턴이 남은 대화 (ADR-024). 열어서 이어 가기·결론 내기·버리기를 고릅니다."""
    result = await db.execute(
        select(TurnModel.session_id).where(TurnModel.status.in_(TURN_UNFINISHED))
    )
    return set(result.scalars().all())


async def first_user_message_times(db) -> Dict[str, datetime]:
    """대화별로 **사용자가 처음 말한 시각**.

    카드에 찍히던 것은 세션 행이 만들어진 시각이었습니다. 새 세션을 열어 두고
    나중에 말을 걸면 그 둘이 크게 벌어지고, 목록에서 "이 대화 언제 했더라" 를
    찾을 때 쓸모가 없습니다. 사람이 기억하는 것은 말을 건 시각입니다.

    발언 하나씩 훑지 않고 한 번의 집계로 가져옵니다. 목록은 자주 다시 그려지고,
    세션 수만큼 질의가 늘어나면 사이드바가 먼저 느려집니다.
    """
    stmt = (
        select(MessageModel.session_id, func.min(MessageModel.created_at))
        .where(MessageModel.sender_key == "user")
        .group_by(MessageModel.session_id)
    )
    result = await db.execute(stmt)
    return {session_id: started for session_id, started in result.all() if started}


async def last_completion_times(db) -> Dict[str, datetime]:
    """대화별로 **가장 최근 턴이 끝난 시각** — 그 턴을 마무리한 합성 발언의 `finished_at`.

    합성 발언에만 `turn_started_at` 이 채워지므로 그것이 "턴을 끝낸 발언" 의 표시입니다
    (`MessageModel.turn_started_at`). 발언 행의 `created_at` 은 정렬 키라 끝난 시각이
    아니고, 토론 중 개입이나 합성 뒤에 도착한 개입도 발언이라 "마지막 발언 시각" 으로는
    완료를 알 수 없습니다.

    시각 컬럼이 생기기 전의 대화에는 그 표시가 없습니다. 그런 대화는 마지막 오케스트레이터
    발언의 `created_at` 을 씁니다 — 그때의 턴은 합성으로 끝났고, 합성이 마지막
    오케스트레이터 발언입니다. 합성으로 끝난 턴이 하나도 없으면 목록에 없습니다 ("완료 전").
    """
    finished = await db.execute(
        select(MessageModel.session_id, func.max(MessageModel.finished_at))
        .where(MessageModel.turn_started_at.is_not(None))
        .group_by(MessageModel.session_id)
    )
    times = {sid: when for sid, when in finished.all() if when}

    legacy = await db.execute(
        select(MessageModel.session_id, func.max(MessageModel.created_at))
        .where(MessageModel.msg_type == "orchestrator", MessageModel.started_at.is_(None))
        .group_by(MessageModel.session_id)
    )
    for sid, when in legacy.all():
        if when and sid not in times:
            times[sid] = when
    return times


# ---------------------------------------------------------------- 바꾸기·지우기


async def rename_session(db, session_id: str, title: str) -> bool:
    """대화 이름을 바꾸고 커밋합니다. 그 대화가 없으면 False."""
    session = await db.get(SessionModel, session_id)
    if session is None:
        return False
    session.title = title
    await db.commit()
    return True


async def delete_session(db, session_id: str) -> None:
    """대화 하나와 그 기록 전부를 지우고 커밋합니다.

    표마다 지웁니다. 발언·도구 기록·산출물·초안·장부 개정·턴의 작업 공간 체크포인트 ref·에이전트
    페르소나가 함께 사라집니다. SQLite 는 외래키를 검사하지 않아(`PRAGMA foreign_keys` 를 켜지 않음)
    `ON DELETE CASCADE` 에 기댈 수 없으므로, 세션을 가리키는 표는 여기서 모두 지워야 합니다. 이 대화의 토론이 백그라운드에서 돌고 있으면 부르는 쪽이 먼저 멈춥니다
    (`DebateRunner.forget`) — 지워진 대화에 늦게 커밋하는 일을 막습니다.
    """
    await db.execute(delete(ToolCallRecordModel).where(ToolCallRecordModel.session_id == session_id))
    await db.execute(delete(SpeechCommentModel).where(SpeechCommentModel.session_id == session_id))
    await db.execute(delete(MessageModel).where(MessageModel.session_id == session_id))
    await db.execute(delete(ArtifactModel).where(ArtifactModel.session_id == session_id))
    await db.execute(delete(SpeechDraftModel).where(SpeechDraftModel.session_id == session_id))
    await db.execute(delete(LedgerRevisionModel).where(LedgerRevisionModel.session_id == session_id))
    await forget_checkpoints(db, session_id)
    await db.execute(delete(TurnModel).where(TurnModel.session_id == session_id))
    await db.execute(delete(SessionAgentModel).where(SessionAgentModel.session_id == session_id))
    await db.execute(delete(SessionModel).where(SessionModel.id == session_id))
    await db.commit()


# ---------------------------------------------------------------- 내보내기


@dataclass
class SessionExport:
    """`app.export.build_session_markdown` 에 넘길 대화 하나의 기록."""

    session: Dict[str, Any]
    messages: List[Dict[str, Any]] = field(default_factory=list)
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)


def _security_of(tc: ToolCallRecordModel) -> Dict[str, str]:
    return {
        "decision": tc.decision or "", "risk": tc.risk or "",
        "rule": tc.rule or "", "approver": tc.approver or "",
    }


async def load_session_export(db, session_id: str) -> Optional[SessionExport]:
    """대화 하나의 설정·발언·도구 실행·산출물. 대화가 없으면 None.

    진행 중인 토론도 그대로 읽습니다. 발언은 하나 끝날 때마다 DB 에 기록되므로, 그 시점까지의
    기록이 담깁니다.
    """
    res = await db.execute(select(SessionModel).where(SessionModel.id == session_id))
    session_obj = res.scalar_one_or_none()
    if session_obj is None:
        return None

    session_data = {
        "title": session_obj.title,
        "strategy": session_obj.strategy,
        "max_rounds": session_obj.max_rounds,
        "parallel_limit": session_obj.parallel_limit,
        "active_agents": session_obj.active_agents or [],
        "custom_instructions": session_obj.custom_instructions or "",
        "workspace_dir": session_obj.workspace_dir or "",
        "graph_snapshot": session_obj.graph_snapshot,
        "created_at": session_obj.created_at,
        "updated_at": session_obj.updated_at,
        "usage": (await usage_by_session(db, session_id)).get(session_id),
    }

    res_m = await db.execute(
        select(MessageModel)
        .where(MessageModel.session_id == session_id)
        .order_by(MessageModel.created_at)
    )
    messages = [
        {
            "id": m.id,
            "sender_key": m.sender_key,
            "sender_name": m.sender_name,
            "sender_role": m.sender_role,
            "content": m.content,
            "round_number": m.round_number,
            "msg_type": m.msg_type,
            "created_at": m.created_at,
            "started_at": m.started_at,
            "finished_at": m.finished_at,
            "turn_started_at": m.turn_started_at,
            "graph_node_id": m.graph_node_id,
            "graph_port": m.graph_port,
            "turn_meta": m.turn_meta,
            "llm_meta": m.llm_meta,
            "speech_no": m.speech_no,
            "tool_calls": [
                {
                    "tool_name": tc.tool_name,
                    "arguments": tc.arguments,
                    "output": tc.output,
                    "status": tc.status,
                    "security": _security_of(tc),
                    "created_at": tc.created_at,
                }
                for tc in (m.tool_calls or [])
            ],
        }
        for m in res_m.scalars().all()
    ]

    res_t = await db.execute(
        select(ToolCallRecordModel)
        .where(ToolCallRecordModel.session_id == session_id)
        .order_by(ToolCallRecordModel.created_at)
    )
    tool_calls = [
        {
            "message_id": tc.message_id,
            "agent_key": tc.agent_key,
            "tool_name": tc.tool_name,
            "arguments": tc.arguments,
            "output": tc.output,
            "status": tc.status,
            "security": _security_of(tc),
            "created_at": tc.created_at,
        }
        for tc in res_t.scalars().all()
    ]

    res_a = await db.execute(
        select(ArtifactModel)
        .where(ArtifactModel.session_id == session_id)
        .order_by(ArtifactModel.created_at)
    )
    artifacts = [
        {
            "artifact_type": a.artifact_type,
            "title": a.title,
            "content": a.content,
            "language": a.language,
        }
        for a in res_a.scalars().all()
    ]
    return SessionExport(session=session_data, messages=messages, artifacts=artifacts, tool_calls=tool_calls)
