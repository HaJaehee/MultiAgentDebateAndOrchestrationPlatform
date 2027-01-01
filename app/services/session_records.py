"""화면이 대화(세션) 하나를 읽고 쓰는 곳 — 저장소 함수와 컨트롤러 `SessionRecords`.

- **저장소 함수**는 `db` 를 받아 질의만 합니다. 다른 서비스와 시험이 한 트랜잭션 안에서 이어 부릅니다.
- **컨트롤러** `SessionRecords` 는 화면의 동작 하나마다 DB 세션을 열고 닫으며 일반 값만 돌려줍니다. 화면은 `db` 도
  SQLAlchemy 도 모릅니다. 예전에는 사이드바와 전문가 화면 안에 질의가 직접 들어 있어, 표를 하나 더하거나 컬럼을
  바꾸면 화면 파일까지 고쳐야 했고, 대화를 지우는 순서(어느 표를 먼저 비우는지)가 화면의 버튼 처리기 안에 있었습니다.

턴 단위의 일(끊긴 턴, 버리기, 분기, 장부 편집)은 `app.services.turn_records.TurnRecords` 가 맡습니다. 내보낼 문서의
모양은 `app.services.export` 가 정합니다. 그쪽은 DB 를 모르는 순수 함수로 두고, 여기서 읽은 값을 넘깁니다.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from sqlalchemy import delete, desc, func, select

from app.agents.personas import (
    effective_personas,
    reset_persona,
    resync_agent_configs,
    save_persona,
    session_roster_agents,
)
from app.common.names import ORCHESTRATOR_KEY
from app.database.message_view import message_fields, tool_security
from app.database.models import (
    TURN_COMPLETED,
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
from app.database.search import SearchResults, search_sessions
from app.database.session import get_session_factory
from app.orchestration.graphs.graph_files import graph_agent_keys
from app.orchestration.memory import ledger_history
from app.orchestration.strategies import get_strategy, order_by_priority
from app.orchestration.turns import EARLY_END_CONVERGED, KIND_EARLY_END, closing_message, kind_of, usage_by_session
from app.services.feed_messages import load_feed_messages
from app.services.new_session import EXPERT, add_new_session
from app.services.session_fork import compare_view
from app.services.session_ops import continue_session, forget_checkpoints, reviewable_changes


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
    """`app.services.export.build_session_markdown` 에 넘길 대화 하나의 기록."""

    session: Dict[str, Any]
    messages: List[Dict[str, Any]] = field(default_factory=list)
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)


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
            **message_fields(m),
            "tool_calls": [
                {
                    "tool_name": tc.tool_name,
                    "arguments": tc.arguments,
                    "output": tc.output,
                    "status": tc.status,
                    "security": tool_security(tc),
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
            "security": tool_security(tc),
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


# ---------------------------------------------------------------- 참여 인원


def participant_keys(
    session: SessionModel, graph_keys: Optional[Dict[str, List[str]]] = None, card_order: Sequence[str] = ()
) -> List[str]:
    """해당 대화에 실제 참여하는 에이전트의 키.

    그래프 토론의 경우 로스터 체크박스가 아닌 **그래프에 배치된 에이전트**가 실제 참여자입니다
    (엔진의 `run_turn` 및 로스터 카드의 활성 표시와 동일한 기준). 그래프 기반 대화에서
    단순히 `active_agents` 를 집계하면 그래프 노드에 2명만 배치되었더라도 체크된 전체 인원이
    표시되는 문제가 발생합니다. 오케스트레이터는 그래프 배치 여부와 관계없이 항상 참여하므로 합산합니다.

    `graph_keys` 는 세션 목록 렌더링 중 조회한 그래프 정보를 캐싱하는 딕셔너리입니다. 동일한
    그래프를 참조하는 대화가 여러 개 있더라도 파일 I/O 는 1회만 발생합니다.

    `card_order` 는 카드 순서(`order_by_priority`)로 늘어놓은 키이고, 주면 결과도 그 순서입니다. **누구인지**까지
    쓰려면 반드시 주어야 합니다. 체크된 전문가가 여럿인 단일 에이전트 채팅에서 엔진은 카드 순서의 맨 앞 한 명을
    고르기 때문입니다 (`chat_partner`). 수만 셀 때는 필요 없습니다.
    """
    rank = {key: i for i, key in enumerate(card_order)}

    def ordered(keys: Iterable[str]) -> List[str]:
        return sorted(keys, key=lambda k: rank.get(k, len(rank)))

    strategy = get_strategy(session.strategy)
    if not strategy.uses_orchestrator:
        # 단일 에이전트 채팅은 오케스트레이터를 쓰지 않고 전문가 한 명만 답합니다 (ADR-067).
        return ordered(k for k in session.active_agents or [] if k != ORCHESTRATOR_KEY)[:1]
    if not strategy.uses_graph_file:
        return ordered(session.active_agents or [])
    graph_id = (session.graph_id or "").strip()
    cache = graph_keys if graph_keys is not None else {}
    if graph_id not in cache:
        cache[graph_id] = graph_agent_keys(graph_id)
    return ordered(dict.fromkeys([ORCHESTRATOR_KEY, *cache[graph_id]]))


def active_agent_count(
    session: SessionModel, graph_keys: Optional[Dict[str, List[str]]] = None
) -> int:
    """세션 카드의 'N Agents'. 세는 규칙은 `participant_keys` 입니다."""
    return len(participant_keys(session, graph_keys))


# ---------------------------------------------------------------- 대화 설정


@dataclass(frozen=True)
class SessionSettings:
    """화면(로스터)에서 고르는 대화 설정 — 새 대화를 만들 때와 설정을 저장할 때 같은 값을 씁니다."""

    active_agents: List[str]
    known_agents: List[str]
    strategy: str
    max_rounds: int
    parallel_limit: int
    converge_early: bool
    token_budget: int
    ask_user: bool
    project_instructions: bool
    sub_debates: bool
    sub_debate_rounds: int
    tool_mode: str
    custom_instructions: str
    workspace_dir: str
    graph_id: str
    round_mode: str = "fixed"
    safety_max_rounds: int = 10


async def save_session_settings(db, session_id: str, settings: SessionSettings) -> bool:
    """대화 설정을 저장하고 커밋합니다. 참여 인원(`active_agent_count`)이 바뀌었으면 True, 대화가 없으면 False."""
    session = await db.get(SessionModel, session_id)
    if session is None:
        return False
    graph_keys: Dict[str, List[str]] = {}
    before = active_agent_count(session, graph_keys)
    session.active_agents = list(settings.active_agents)
    # 지금 무엇이 있었는지 함께 남깁니다. 나중에 에이전트가 추가되면
    # 이 목록과 비교해 "새로 생긴 것" 만 켜진 채로 보여줍니다.
    session.known_agents = list(settings.known_agents)
    session.strategy = settings.strategy
    session.max_rounds = settings.max_rounds
    session.round_mode = settings.round_mode
    session.safety_max_rounds = settings.safety_max_rounds
    session.parallel_limit = settings.parallel_limit
    session.converge_early = settings.converge_early
    session.token_budget = settings.token_budget
    session.ask_user = settings.ask_user
    session.project_instructions = settings.project_instructions
    session.sub_debates = settings.sub_debates
    session.sub_debate_rounds = settings.sub_debate_rounds
    session.tool_mode = settings.tool_mode
    session.custom_instructions = settings.custom_instructions
    session.workspace_dir = settings.workspace_dir
    session.graph_id = settings.graph_id
    changed = active_agent_count(session, graph_keys) != before
    await db.commit()
    return changed


async def save_tool_rules(db, session_id: str, grants: Sequence[str], denials: Sequence[str]) -> None:
    """'이 대화에서 허용·거부' 규칙을 저장하고 커밋합니다. 대화가 없으면 아무것도 하지 않습니다."""
    session = await db.get(SessionModel, session_id)
    if session is not None:
        session.tool_grants = list(grants)
        session.tool_denials = list(denials)
        await db.commit()


@dataclass
class AgentResync:
    """잠긴 대화의 에이전트 구성을 conf.json 값으로 다시 고정한 결과."""

    updated: List[str]
    agents: Any
    personas: Dict[str, Any]


async def resync_session_agents(db, session_id: str, pool: Any) -> Optional[AgentResync]:
    """잠긴 대화가 고정해 둔 에이전트 구성을 현재 conf.json 값으로 다시 맞춥니다. 대화가 없으면 None."""
    session = await db.get(SessionModel, session_id)
    if session is None:
        return None
    updated = await resync_agent_configs(db, session, pool)
    agents = await session_roster_agents(db, session, pool)
    personas = await effective_personas(db, session_id, pool)
    return AgentResync(updated=updated, agents=agents, personas=personas)


# ---------------------------------------------------------------- 전문가 화면이 다시 그릴 기록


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


async def read_session_record(db, sid: str, pool: Any) -> SessionRecord:
    """대화 설정과 참여 에이전트, 피드 발언, 턴마다 결론 카드와 바꾼 파일 수, 결정 장부 개정 이력과 수렴으로 끝난
    라운드, 산출물을 한 번에 읽습니다 (`SessionView.load`, `app/ui/expert/session_view.py`). 진행 중인 토론의 스냅샷을 합치는 일은
    화면 쪽이 합니다."""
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


async def _closing_cards(db, sid: str, rows: Sequence[Any]) -> List[Tuple[str, str, Optional[int]]]:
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


async def _artifacts(db, sid: str) -> List[Dict[str, Any]]:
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


# ---------------------------------------------------------------- 곁창·페르소나 화면이 읽는 것


@dataclass(frozen=True)
class SessionHeader:
    """곁창(발언 모아 보기·파일 변경 내역·휴대폰·3D 토론장)이 머리에 그리는 것: 제목, 카드 스타일을 정할 에이전트, 그래프 정의.

    `agents` 에는 이 대화가 잠길 때 고정된 에이전트가 모두 들어 있습니다. 그중 실제로 참여하는 에이전트의 키는
    `participants` 입니다 (`participant_keys`).
    """

    title: str
    agents: List[Any]
    graph_spec: Optional[Dict[str, Any]]
    participants: List[str]
    strategy: str
    workspace_dir: str = ""


async def read_session_header(db, session_id: str, pool: Any) -> Optional[SessionHeader]:
    """대화가 없으면 None. 페르소나가 잠긴 대화는 잠글 때 고정된 참가자(스타일 스냅샷)로 돌려줍니다."""
    session = await db.get(SessionModel, session_id)
    if session is None:
        return None
    agents = await session_roster_agents(db, session, pool)
    participants = participant_keys(session, card_order=[a.key for a in order_by_priority(agents)])
    return SessionHeader(
        title=session.title or "", agents=agents, graph_spec=session.graph_snapshot or None,
        participants=participants, strategy=session.strategy or "",
        workspace_dir=session.workspace_dir or "",
    )


@dataclass(frozen=True)
class LedgerSpan:
    """대화에 저장된 결정 장부와, 마지막 턴이 시작될 때의 장부.

    장부는 턴이 끝까지 갔을 때 저장합니다. 그래서 턴이 진행 중이면 `saved` 가 그 턴을 시작할 때의 장부입니다.
    """

    saved: str = ""
    before_last_turn: str = ""


async def read_ledger_span(db, session_id: str) -> LedgerSpan:
    saved = await db.scalar(select(SessionModel.decision_ledger).where(SessionModel.id == session_id))
    # 턴마다 끝났을 때의 장부가 남아 있습니다 (`persist_memory`). 취소된 턴에는 없으므로 건너뜁니다.
    earlier = (await db.scalars(
        select(TurnModel.memory).where(TurnModel.session_id == session_id)
        .order_by(TurnModel.started_at.desc()).offset(1).limit(10)
    )).all()
    before = next((memory.get("decision_ledger") or "" for memory in earlier if memory), None)
    if before is None:
        # 첫 턴은 빈 장부에서 시작합니다. 다른 대화를 이어받았으면(`continue_session`) 물려받은 장부에서 시작하는데 그
        # 내용은 남아 있지 않습니다. 물려받은 쟁점을 새 쟁점이라고 하지 않도록 바뀐 것이 없다고 봅니다.
        before = saved if await is_handed_over(db, session_id) else ""
    return LedgerSpan(saved=saved or "", before_last_turn=before or "")


async def is_handed_over(db, session_id: str) -> bool:
    """다른 대화를 이어받아 만든 대화인가. 이런 대화에는 턴에 속하지 않은 오케스트레이터 발언(인수인계 메모)이 있습니다."""
    return await db.scalar(select(MessageModel.id).where(
        MessageModel.session_id == session_id, MessageModel.sender_key == ORCHESTRATOR_KEY,
        MessageModel.turn_id.is_(None),
    ).limit(1)) is not None


async def session_titles(db, session_ids: Iterable[str]) -> Dict[str, str]:
    """대화 id → 제목. 제목이 비면 `Untitled Debate`."""
    rows = await db.execute(select(SessionModel.id, SessionModel.title).where(SessionModel.id.in_(list(session_ids))))
    return {sid: title or "Untitled Debate" for sid, title in rows.all()}


@dataclass(frozen=True)
class PersonaSheet:
    """페르소나 편집 화면(`/personas/{id}`)이 그리는 것."""

    title: str
    locked: bool
    personas: Dict[str, Any]
    agents: List[Any]
    message_count: int


async def read_persona_sheet(db, session_id: str, pool: Any) -> Optional[PersonaSheet]:
    """대화가 없으면 None. 잠긴 대화는 잠글 때 고정된 에이전트를 돌려줍니다 — 그 사이 conf.json 에서 지워진
    에이전트도 이 대화에서는 계속 발언하므로 카드가 있어야 합니다."""
    session = await db.get(SessionModel, session_id)
    if session is None:
        return None
    personas = await effective_personas(db, session_id, pool)
    agents = await session_roster_agents(db, session, pool)
    count = await db.scalar(select(func.count(MessageModel.id)).where(MessageModel.session_id == session_id))
    return PersonaSheet(session.title, bool(session.personas_locked), personas, agents, int(count or 0))


# ---------------------------------------------------------------- 사이드바가 읽는 것


@dataclass
class SidebarListing:
    """사이드바 목록 한 번 그리는 데 드는 값. `completed` 는 완료 순 정렬일 때만 채웁니다."""

    sessions: List[SessionModel]
    started: Dict[str, datetime]
    completed: Dict[str, datetime]
    unfinished: Set[str]
    usage: Dict[str, Any]


async def read_sidebar_listing(db, *, with_completion: bool) -> SidebarListing:
    return SidebarListing(
        sessions=await sessions_by_recency(db),
        started=await first_user_message_times(db),
        completed=await last_completion_times(db) if with_completion else {},
        unfinished=await unfinished_session_ids(db),
        usage=await usage_by_session(db),
    )


# ---------------------------------------------------------------- 컨트롤러


class SessionRecords:
    """화면이 대화 기록을 읽고 쓰는 입구(컨트롤러). 동작 하나마다 DB 세션을 열고 닫습니다.

    `session_factory` 는 시험이 다른 DB 를 줄 때만 넘깁니다. 생략하면 앱의 DB 입니다.
    """

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        self._factory = session_factory or get_session_factory()

    async def latest_id(self) -> Optional[str]:
        """가장 최근에 바뀐 대화. 없으면 None."""
        async with self._factory() as db:
            return await latest_session_id(db)

    async def create(self, title: str, settings: SessionSettings) -> str:
        """전문가 화면의 새 대화 (`new_session.EXPERT`). 질문 도구와 AGENTS.md 는 프리셋대로 켠 채로 시작합니다."""
        async with self._factory() as db:
            sid = add_new_session(
                db, EXPERT,
                title=title,
                strategy=settings.strategy,
                max_rounds=settings.max_rounds,
                round_mode=settings.round_mode,
                safety_max_rounds=settings.safety_max_rounds,
                parallel_limit=settings.parallel_limit,
                converge_early=settings.converge_early,
                token_budget=settings.token_budget,
                sub_debates=settings.sub_debates,
                sub_debate_rounds=settings.sub_debate_rounds,
                tool_mode=settings.tool_mode,
                active_agents=settings.active_agents,
                known_agents=settings.known_agents,
                custom_instructions=settings.custom_instructions,
                workspace_dir=settings.workspace_dir,
                graph_id=settings.graph_id,
            )
            await db.commit()
        return sid

    async def save_settings(self, session_id: str, settings: SessionSettings) -> bool:
        async with self._factory() as db:
            return await save_session_settings(db, session_id, settings)

    async def save_tool_rules(self, session_id: str, grants: Sequence[str], denials: Sequence[str]) -> None:
        async with self._factory() as db:
            await save_tool_rules(db, session_id, grants, denials)

    async def resync_agents(self, session_id: str, pool: Any) -> Optional[AgentResync]:
        async with self._factory() as db:
            return await resync_session_agents(db, session_id, pool)

    async def load(self, session_id: str, pool: Any) -> SessionRecord:
        async with self._factory() as db:
            return await read_session_record(db, session_id, pool)

    async def feed(self, session_id: str) -> Tuple[List[Any], List[Dict[str, Any]]]:
        """피드에 그릴 발언 (`feed_messages.load_feed_messages`): (DB 행, 카드 딕셔너리)."""
        async with self._factory() as db:
            return await load_feed_messages(db, session_id)

    async def header(self, session_id: str, pool: Any) -> Optional[SessionHeader]:
        async with self._factory() as db:
            return await read_session_header(db, session_id, pool)

    async def ledger(self, session_id: str) -> LedgerSpan:
        async with self._factory() as db:
            return await read_ledger_span(db, session_id)

    async def artifacts(self, session_id: str) -> List[Dict[str, Any]]:
        """이 대화의 산출물, 만든 순서대로."""
        async with self._factory() as db:
            return await _artifacts(db, session_id)

    async def titles(self, session_ids: Iterable[str]) -> Dict[str, str]:
        async with self._factory() as db:
            return await session_titles(db, session_ids)

    # ------------------------------------------------------------ 사이드바

    async def listing(self, *, with_completion: bool) -> SidebarListing:
        async with self._factory() as db:
            return await read_sidebar_listing(db, with_completion=with_completion)

    async def search(self, query: str) -> SearchResults:
        async with self._factory() as db:
            return await search_sessions(db, query)

    async def export(self, session_id: str) -> Optional[SessionExport]:
        async with self._factory() as db:
            return await load_session_export(db, session_id)

    async def rename(self, session_id: str, title: str) -> bool:
        async with self._factory() as db:
            return await rename_session(db, session_id, title)

    async def delete(self, session_id: str) -> None:
        """대화와 그 기록 전부를 지웁니다. 돌고 있는 토론은 부르는 쪽이 먼저 멈춥니다 (`DebateRunner.forget`)."""
        async with self._factory() as db:
            await delete_session(db, session_id)

    async def continue_from(
        self, session_id: str, *, orchestrator_name: str, orchestrator_role: str,
    ) -> Optional[Dict[str, Any]]:
        """이전 대화를 이어받는 새 대화 (`session_ops.continue_session`). 원본이 없으면 None."""
        async with self._factory() as db:
            return await continue_session(
                db, session_id, orchestrator_name=orchestrator_name, orchestrator_role=orchestrator_role,
            )

    # ------------------------------------------------------------ 비교·페르소나

    async def compare(self, session_ids: Iterable[str]) -> List[Dict[str, Any]]:
        """비교 화면(/compare)의 대화 요약 (`session_fork.compare_view`)."""
        async with self._factory() as db:
            return await compare_view(db, session_ids)

    async def persona_sheet(self, session_id: str, pool: Any) -> Optional[PersonaSheet]:
        async with self._factory() as db:
            return await read_persona_sheet(db, session_id, pool)

    async def save_persona(
        self, session_id: str, agent_key: str, name: str, role: str, system_prompt: str,
        *, card_color: str = "", icon: str = "",
    ) -> bool:
        """이 대화의 페르소나 초안을 저장합니다. 대화가 없으면 False, 잠긴 대화면 `PersonasLockedError`."""
        async with self._factory() as db:
            session = await db.get(SessionModel, session_id)
            if session is None:
                return False
            await save_persona(db, session, agent_key, name, role, system_prompt, card_color=card_color, icon=icon)
            return True

    async def reset_persona(self, session_id: str, agent_key: str) -> bool:
        """초안을 지워 conf.json 기본값으로 되돌립니다. 대화가 없으면 False, 잠긴 대화면 `PersonasLockedError`."""
        async with self._factory() as db:
            session = await db.get(SessionModel, session_id)
            if session is None:
                return False
            await reset_persona(db, session, agent_key)
            return True
