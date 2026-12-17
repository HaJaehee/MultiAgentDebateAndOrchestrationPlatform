"""전문가 화면이 대화 하나를 다시 그릴 때 DB 에서 읽는 것 (`ExpertPage.load_session_state`).

화면은 건드리지 않습니다. 대화 설정과 참여 에이전트, 피드 발언, 턴마다 결론 카드와 바꾼 파일 수,
결정 장부 개정 이력과 수렴으로 끝난 라운드, 산출물을 한 번에 읽어 `SessionRecord` 로 돌려줍니다.
진행 중인 토론의 스냅샷을 합치는 일은 화면 쪽이 합니다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.personas import effective_personas, session_roster_agents
from app.database.models import TURN_COMPLETED, ArtifactModel, SessionModel, TurnModel
from app.orchestration.memory import ledger_history
from app.orchestration.strategies import get_strategy
from app.orchestration.turns import EARLY_END_CONVERGED, KIND_EARLY_END, closing_message, kind_of
from app.services.session_ops import reviewable_changes
from app.ui.feed_messages import load_feed_messages


@dataclass
class SessionRecord:
    """DB 에 기록된 대화 하나. 대화가 없으면 `session` 이 None 이고 나머지는 빈 값입니다."""

    session: Optional[SessionModel] = None
    personas: Dict[str, Any] = field(default_factory=dict)
    # 잠긴 대화는 잠금 시점에 고정된 에이전트 스냅샷으로 로스터를 그립니다.
    # conf.json에서 삭제된 에이전트도 이 대화에서는 계속 발언합니다.
    frozen_agents: Any = None
    graph_spec: Optional[Dict[str, Any]] = None
    messages: List[Dict[str, Any]] = field(default_factory=list)
    # 턴마다 결론 카드 → (발언 ID, 턴 ID, 바꾼 파일 수). 체크포인트가 없는 턴은 파일 수가 None 입니다.
    closing_cards: List[Tuple[str, str, Optional[int]]] = field(default_factory=list)
    ledger_revisions: Any = None
    ledger_text: str = ""
    converged_rounds: Dict[str, int] = field(default_factory=dict)
    artifacts: List[Dict[str, Any]] = field(default_factory=list)


async def read_session_record(db: AsyncSession, sid: str, pool: Any) -> SessionRecord:
    record = SessionRecord()
    session = (await db.execute(select(SessionModel).where(SessionModel.id == sid))).scalar_one_or_none()
    if session is not None:
        record.session = session
        record.personas = await effective_personas(db, sid, pool)
        record.frozen_agents = await session_roster_agents(db, session, pool)
        record.graph_spec = session.graph_snapshot or None
        record.ledger_text = session.decision_ledger or ""

    rows, record.messages = await load_feed_messages(db, sid)
    record.closing_cards = await _closing_cards(db, sid, rows)
    # 결정 장부 요약 띠 데이터 (ADR-051). 개정 이력은 턴 도중에도 즉시 영속화되므로 진행 중인 턴의 라운드별 개정까지 모두 포함됩니다.
    record.ledger_revisions = await ledger_history.load_revisions(db, sid)
    record.converged_rounds = converged_rounds(rows)
    record.artifacts = await _artifacts(db, sid)
    return record


async def _closing_cards(db: AsyncSession, sid: str, rows: Sequence[Any]) -> List[Tuple[str, str, Optional[int]]]:
    """턴마다 결론 카드와 그 턴이 작업 공간에서 바꾼 파일 수.

    단일 에이전트 채팅의 턴은 합성이 없어 전문가의 답이 결론 카드입니다 (ADR-067, `turns.closing_message`).
    오케스트레이터가 없는 턴은 끝난 것만 셉니다.
    """
    turn_rows = (await db.execute(
        select(TurnModel.id, TurnModel.checkpoint, TurnModel.config, TurnModel.status)
        .where(TurnModel.session_id == sid)
    )).all()
    by_turn: Dict[str, List[Any]] = {}
    for m in rows:
        by_turn.setdefault(m.turn_id, []).append(m)
    cards: List[Tuple[str, str, Optional[int]]] = []
    for turn_id, checkpoint, config, status in turn_rows:
        orchestrated = get_strategy((config or {}).get("strategy")).uses_orchestrator
        if not orchestrated and status != TURN_COMPLETED:
            continue
        closing = closing_message(by_turn.get(turn_id, []), orchestrated=orchestrated)
        if closing is not None:
            cards.append((closing.id, turn_id, reviewable_changes(checkpoint)))
    return cards


def converged_rounds(rows: Sequence[Any]) -> Dict[str, int]:
    """의견이 모여 일찍 끝난 턴 → 그 라운드."""
    return {
        m.turn_id: int((m.turn_meta or {}).get("round") or m.round_number or 0)
        for m in rows
        if m.turn_id and kind_of(m) == KIND_EARLY_END
        and (m.turn_meta or {}).get("reason") == EARLY_END_CONVERGED
    }


async def _artifacts(db: AsyncSession, sid: str) -> List[Dict[str, Any]]:
    rows = (await db.execute(
        select(ArtifactModel).where(ArtifactModel.session_id == sid).order_by(ArtifactModel.created_at)
    )).scalars().all()
    return [
        {
            "id": a.id,
            "artifact_type": a.artifact_type,
            "title": a.title,
            "content": a.content,
            "language": a.language,
            "created_at": a.created_at,
        }
        for a in rows
    ]
