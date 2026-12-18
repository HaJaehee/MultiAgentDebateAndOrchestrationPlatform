"""대화 세션 분기(Fork): 특정 턴 시점의 상태를 기반으로 새 세션을 생성하고 전략·참여자·모델을 변경하여 재실행 (v1.5).

'새 대화로 이어가기'(`session_ops.continue_session`)가 컨텍스트 정리를 위해 과거 발언을 비우고 결론 요약 및 지식 그래프만
계승하는 반면, 세션 분기(Fork)는 **해당 턴 시점까지의 발언 및 작업 공간 기록 전체**를 그대로 복제합니다.
동일한 분기점에서 토론 전략, 모델, 참여자를 변경했을 때의 결과를 비교 분석하기 위한 기능이며, `/compare` 페이지에서
두 세션을 좌우로 나란히 비교할 수 있습니다.

복제 대상 (해당 턴 시점까지):

* 발언 메시지, 도구 실행 기록, 아티팩트, 턴 기록 — 새로운 고유 ID가 부여되며 상호 참조 ID(계획 승인 대상 등)도 자동 갱신됩니다.
* 해당 턴 완료 시점의 대화 기억(결정 장부 및 요약, `TurnModel.memory`). 마지막 턴인 경우 세션의 최신 기억을 사용합니다.
* 결정 장부 개정 이력(`ledger_revisions`, ADR-051) — 메시지와 동일한 분기 시점 경계로 필터링하며 턴 ID 및 안내 메시지 ID를 새로 발급된 ID로 매핑합니다.
* 에이전트 구성 스냅샷 — 페르소나 잠금이 해제된 상태로 복제되어 다음 턴 시작 전에 모델 및 구성을 변경할 수 있습니다.
* 작업 공간 — 해당 턴 완료 시점의 스냅샷(`app/workspace_checkpoint.export`)을 기반으로 **별도의 독립 디렉터리**를 생성합니다.
  동일 파일 동시 수정으로 인한 충돌을 방지합니다. 스냅샷이 없는 경우 현재 디렉터리를 복사합니다.
* 지식 그래프 — 분기된 새 작업 공간 디렉터리로 복사됩니다.

복제 제외 대상: 대상 턴 이후의 후속 기록, 미완료 발언 초안, 세션별 임시 도구 허용 규칙(새 세션에서 재확인),
기존 턴 체크포인트(새 작업 공간 디렉터리에는 과거 Git ref가 없으므로 롤백 불가).
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import select

from app.workdir import checkpoint as workspace_checkpoint
from app.config import resolve_workspace_dir
from app.database.models import (
    TURN_UNFINISHED,
    ArtifactModel,
    LedgerRevisionModel,
    MessageModel,
    SessionAgentModel,
    SessionModel,
    SpeechCommentModel,
    ToolCallRecordModel,
    TurnModel,
    utc_now,
)
from app.common.errors import UserInputError
from app.orchestration.memory import ledger_history
# 비교 화면은 화면 없는 길(`app/services/headless.py`)과 같은 결과 모양을 씁니다.
from app.services.headless import turn_result
from app.mcp.manager import memory_graph_dir

logger = logging.getLogger(__name__)

# 이어가기의 " (이어서)" 와 같은 모양입니다.
FORK_TITLE_SUFFIX = " (갈래)"


class ForkError(UserInputError):
    pass


@dataclass
class ForkResult:
    session_id: str
    title: str
    workspace: str
    # 작업 공간을 해당 턴의 스냅샷으로 생성했는지 여부 (False인 경우 현재 디렉터리를 복사)
    from_snapshot: bool
    messages: int
    graph_copied: bool


def _columns(row: Any) -> Dict[str, Any]:
    return {c.key: getattr(row, c.key) for c in type(row).__table__.columns}


def _remap(value: Any, ids: Dict[str, str]) -> Any:
    """데이터 구조 내에서 이전 ID를 참조하는 문자열을 새 ID로 재귀적으로 치환합니다."""
    if isinstance(value, str):
        return ids.get(value, value)
    if isinstance(value, dict):
        return {k: _remap(v, ids) for k, v in value.items()}
    if isinstance(value, list):
        return [_remap(v, ids) for v in value]
    return value


def _fork_folder(source: Path, new_id: str) -> Path:
    return source.parent / f"{source.name}-fork-{new_id[:8]}"


def _copy_graph(source_ws: Path, source_sid: str, target_ws: Path, target_sid: str) -> bool:
    source_dir, target_dir = memory_graph_dir(source_ws), memory_graph_dir(target_ws)
    if source_dir is None or target_dir is None:
        return False
    source = source_dir / f"{source_sid}.jsonl"
    if not source.is_file() or source.stat().st_size == 0:
        return False
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target_dir / f"{target_sid}.jsonl")
    except OSError as exc:
        logger.warning(f"Could not copy the knowledge graph for a fork: {exc}")
        return False
    return True


@dataclass
class _ForkPlan:
    """분기 시점까지 남길 행과, 원본 id → 새 id 대응표."""

    source: SessionModel
    turn: TurnModel
    is_latest: bool
    # 다음 턴이 시작되기 전까지가 이 턴의 몫입니다 (산출물은 결론 발언보다 조금 뒤에 기록됩니다). 마지막 턴이면 None.
    # 벽시계(`utc_now`)로 적는 행(산출물·장부 개정)은 `boundary`(다음 턴의 `started_at`)와 비교합니다.
    boundary: Any
    # 발언 행의 `created_at` 은 벽시계가 아니라 정렬 시각(`order_time`)이라 벽시계보다 몇 ms 앞설 수 있고, Windows 에서는
    # 벽시계가 약 15ms 단위로 움직여 같은 값이 되기도 합니다. 그래서 턴 밖 발언(장부 편집 메모 등)은 같은 시계인 다음 턴 첫
    # 발언의 `created_at` 과 비교합니다 — 정렬 시각은 늘 앞으로만 가므로 먼저 쓴 발언이 늘 작습니다.
    message_boundary: Any
    kept_turns: List[TurnModel]
    kept_messages: List[MessageModel]
    tool_rows: List[ToolCallRecordModel]
    ids: Dict[str, str]

    @property
    def new_id(self) -> str:
        return self.ids[self.source.id]

    @property
    def kept_turn_ids(self) -> Set[str]:
        return {t.id for t in self.kept_turns}

    @property
    def kept_message_ids(self) -> Set[str]:
        return {m.id for m in self.kept_messages}

    def before_boundary(self, at: Any) -> bool:
        return self.boundary is None or (at is not None and at < self.boundary)

    def before_message_boundary(self, at: Any) -> bool:
        return self.message_boundary is None or (at is not None and at < self.message_boundary)

    def new(self, old_id: Optional[str]) -> Optional[str]:
        """원본 id 의 새 id. 비어 있으면 None (대응표에 없는 id 도 None)."""
        return self.ids.get(old_id) if old_id else None


async def _rows(db, model: Any, session_id: str, order: Any = None) -> List[Any]:
    query = select(model).where(model.session_id == session_id)
    if order is not None:
        query = query.order_by(order)
    return list((await db.execute(query)).scalars().all())


def _first_message_time(messages: List[MessageModel], turn: TurnModel) -> Any:
    """그 턴 첫 발언의 정렬 시각. 발언이 하나도 없는 턴이면 턴의 `started_at` 으로 갈음합니다."""
    return next((m.created_at for m in messages if m.turn_id == turn.id), turn.started_at)


async def _plan_fork(db, source_session_id: str, turn_id: str) -> _ForkPlan:
    """분기할 수 있는지 확인하고, 남길 턴·발언·도구 기록과 새 id 를 정합니다."""
    source = await db.get(SessionModel, source_session_id)
    if source is None:
        raise ForkError("원본 대화 세션을 찾을 수 없습니다.")
    turns = await _rows(db, TurnModel, source_session_id, TurnModel.started_at)
    cut = next((i for i, t in enumerate(turns) if t.id == turn_id), None)
    if cut is None:
        raise ForkError("분기 대상 턴을 찾을 수 없습니다.")
    turn = turns[cut]
    if turn.status in TURN_UNFINISHED:
        raise ForkError("진행 중이거나 비정상 종료된 턴에서는 세션을 분기할 수 없습니다. 턴 완료 후 다시 시도해 주세요.")
    is_latest = cut == len(turns) - 1
    messages = await _rows(db, MessageModel, source_session_id, MessageModel.created_at)
    next_turn = None if is_latest else turns[cut + 1]
    plan = _ForkPlan(
        source=source, turn=turn, is_latest=is_latest,
        boundary=None if next_turn is None else next_turn.started_at,
        message_boundary=None if next_turn is None else _first_message_time(messages, next_turn),
        kept_turns=turns[:cut + 1], kept_messages=[], tool_rows=[], ids={},
    )
    kept_turn_ids = plan.kept_turn_ids
    plan.kept_messages = [
        m for m in messages
        if (m.turn_id in kept_turn_ids)
        or (m.turn_id is None and plan.before_message_boundary(m.created_at)
            # 작업 공간 롤백 메모는 원본 작업 공간의 내역이므로 분기 세션에는 계승하지 않습니다.
            and not (m.turn_meta or {}).get("reverted_turn"))
    ]
    kept_message_ids = plan.kept_message_ids
    plan.tool_rows = [
        row for row in await _rows(db, ToolCallRecordModel, source_session_id)
        if row.message_id in kept_message_ids or row.turn_id in kept_turn_ids
    ]
    plan.ids = {source_session_id: str(uuid.uuid4())}
    plan.ids.update({t.id: str(uuid.uuid4()) for t in plan.kept_turns})
    plan.ids.update({m.id: str(uuid.uuid4()) for m in plan.kept_messages})
    # 다시 실행한 발언의 지난 버전(`revisions`)이 도구 기록을 id 로 가리킵니다.
    plan.ids.update({row.id: str(uuid.uuid4()) for row in plan.tool_rows})
    return plan


async def _fork_workspace(plan: _ForkPlan) -> Tuple[Path, Path, bool]:
    """`(원본 작업 공간, 새 작업 공간, 스냅샷에서 만들었는지)`. 해당 턴이 끝난 시점의 스냅샷으로 독립된 폴더를 만듭니다."""
    source_ws = resolve_workspace_dir(plan.source.workspace_dir or None)
    target_ws = _fork_folder(source_ws, plan.new_id)
    end_ref = workspace_checkpoint.turn_ref(plan.turn.id, workspace_checkpoint.END)
    from_snapshot = await asyncio.to_thread(workspace_checkpoint.export, source_ws, end_ref, target_ws)
    if not from_snapshot and not await asyncio.to_thread(workspace_checkpoint.copy_folder, source_ws, target_ws):
        target_ws.mkdir(parents=True, exist_ok=True)
    return source_ws, target_ws, from_snapshot


def _remembered(plan: _ForkPlan) -> Dict[str, Any]:
    """그 턴이 끝난 시점의 대화 기억. 마지막 턴이면 세션의 최신 기억입니다."""
    if not plan.is_latest:
        return dict(plan.turn.memory or {})
    source = plan.source
    return {
        "decision_ledger": source.decision_ledger or "",
        "ledger_through_id": source.ledger_through_id,
        "transcript_summary": source.transcript_summary or "",
        "summary_through_id": source.summary_through_id,
    }


def _fork_title(source: SessionModel) -> str:
    title = source.title or "Untitled Debate"
    return title if title.endswith(FORK_TITLE_SUFFIX) else title + FORK_TITLE_SUFFIX


def _forked_session(plan: _ForkPlan, title: str, target_ws: Path) -> SessionModel:
    source, ids = plan.source, plan.ids
    remembered = _remembered(plan)
    fields = _columns(source)
    fields.update(
        id=plan.new_id,
        title=title,
        decision_ledger=remembered.get("decision_ledger") or "",
        ledger_through_id=ids.get(remembered.get("ledger_through_id") or "") or None,
        transcript_summary=remembered.get("transcript_summary") or "",
        summary_through_id=ids.get(remembered.get("summary_through_id") or "") or None,
        workspace_dir=str(target_ws),
        # 아직 다음 턴 전입니다. 모델·참여자를 바꿀 수 있게 잠금을 풉니다 (다음 턴에 다시 고정됩니다).
        personas_locked=False,
        # "이 대화에서 허용·거부" 는 원본에서 사람이 본 호출에 대한 답입니다. 새 대화에서 다시 묻습니다.
        tool_grants=[],
        tool_denials=[],
        forked_from={"session_id": source.id, "turn_id": plan.turn.id, "title": source.title or ""},
    )
    for key in ("created_at", "updated_at"):
        fields.pop(key, None)
    return SessionModel(**fields)


def _copy_turns_and_messages(db, plan: _ForkPlan) -> None:
    ids, new_id = plan.ids, plan.new_id
    for t in plan.kept_turns:
        fields = _remap(_columns(t), ids)
        fields.update(id=ids[t.id], session_id=new_id, checkpoint=None)
        db.add(TurnModel(**fields))
    for m in plan.kept_messages:
        fields = _columns(m)
        fields.update(
            id=ids[m.id], session_id=new_id, turn_id=plan.new(m.turn_id),
            turn_meta=_remap(m.turn_meta, ids), revisions=_remap(m.revisions, ids),
        )
        db.add(MessageModel(**fields))


async def _copy_comments(db, plan: _ForkPlan) -> None:
    """인라인 코멘트도 그 발언과 함께 갑니다. 아직 전달되지 않은 것은 새 대화의 다음 발언에 전달됩니다."""
    kept_message_ids = plan.kept_message_ids
    for row in await _rows(db, SpeechCommentModel, plan.source.id):
        if row.message_id not in kept_message_ids:
            continue
        fields = _columns(row)
        fields.update(
            id=str(uuid.uuid4()), session_id=plan.new_id, message_id=plan.ids[row.message_id],
            delivered_message_id=plan.ids.get(row.delivered_message_id or ""),
        )
        db.add(SpeechCommentModel(**fields))


def _copy_tool_rows(db, plan: _ForkPlan) -> None:
    for row in plan.tool_rows:
        fields = _columns(row)
        fields.update(
            id=plan.ids[row.id], session_id=plan.new_id,
            message_id=plan.new(row.message_id), turn_id=plan.new(row.turn_id),
        )
        db.add(ToolCallRecordModel(**fields))


async def _copy_ledger_revisions(db, plan: _ForkPlan) -> None:
    """결정 장부 개정 이력 (ADR-051). 메시지와 같은 분기 경계로 고릅니다.

    남는 턴의 것이라도 분기 시점 뒤에 다시 실행해 고친 장부(`retry`)는 뺍니다. 턴 밖의 개정(직접 수정)은 그 개정을
    알린 발언이 남을 때만 남깁니다 — 시각으로 따로 가르면 벽시계 해상도 때문에 메모와 개정이 갈라질 수 있습니다.
    쟁점 번호는 그대로라 새 세션에서도 번호가 이어집니다.
    """
    kept_turn_ids = plan.kept_turn_ids
    kept_message_ids = plan.kept_message_ids
    for row in await _rows(db, LedgerRevisionModel, plan.source.id, LedgerRevisionModel.seq):
        if row.turn_id in kept_turn_ids:
            if row.kind == ledger_history.KIND_RETRY and not plan.before_boundary(row.created_at):
                continue
        elif row.turn_id is not None:
            continue
        elif row.message_id is not None:
            if row.message_id not in kept_message_ids:
                continue
        elif not plan.before_boundary(row.created_at):
            continue
        fields = _columns(row)
        fields.update(
            id=str(uuid.uuid4()), session_id=plan.new_id,
            turn_id=plan.new(row.turn_id), message_id=plan.new(row.message_id),
        )
        db.add(LedgerRevisionModel(**fields))


async def _copy_artifacts_and_personas(db, plan: _ForkPlan) -> None:
    for row in await _rows(db, ArtifactModel, plan.source.id):
        if not plan.before_boundary(row.created_at):
            continue
        fields = _columns(row)
        fields.update(id=str(uuid.uuid4()), session_id=plan.new_id)
        db.add(ArtifactModel(**fields))
    for row in await _rows(db, SessionAgentModel, plan.source.id):
        fields = _columns(row)
        fields.update(id=str(uuid.uuid4()), session_id=plan.new_id)
        for key in ("created_at", "updated_at"):
            fields.pop(key, None)
        db.add(SessionAgentModel(**fields))


async def fork_session(db, source_session_id: str, turn_id: str) -> ForkResult:
    """`turn_id` 시점까지의 대화 세션을 새 세션으로 분기 생성하고 DB에 커밋합니다."""
    plan = await _plan_fork(db, source_session_id, turn_id)
    source_ws, target_ws, from_snapshot = await _fork_workspace(plan)
    title = _fork_title(plan.source)
    db.add(_forked_session(plan, title, target_ws))
    _copy_turns_and_messages(db, plan)
    await _copy_comments(db, plan)
    _copy_tool_rows(db, plan)
    await _copy_ledger_revisions(db, plan)
    await _copy_artifacts_and_personas(db, plan)
    await db.commit()
    graph_copied = await asyncio.to_thread(_copy_graph, source_ws, source_session_id, target_ws, plan.new_id)
    return ForkResult(
        session_id=plan.new_id, title=title, workspace=str(target_ws), from_snapshot=from_snapshot,
        messages=len(plan.kept_messages), graph_copied=graph_copied,
    )


async def compare_view(db, session_ids: Iterable[str]) -> List[Dict[str, Any]]:
    """비교 화면(/compare) 표시용 세션 요약 데이터 구성: 설정, 최종 턴 결론, 결정 장부, 사용량, 평가."""
    out: List[Dict[str, Any]] = []
    for sid in session_ids:
        session = await db.get(SessionModel, sid)
        if session is None:
            continue
        result = await turn_result(sid)
        turn = await db.get(TurnModel, result["turn_id"]) if result.get("turn_id") else None
        out.append({
            "session_id": sid,
            "title": session.title,
            "strategy": session.strategy,
            "max_rounds": session.max_rounds,
            "agents": list(session.active_agents or []),
            "forked_from": session.forked_from,
            "rating": turn.rating if turn is not None else None,
            **{k: result.get(k) for k in (
                "turn_id", "status", "request", "conclusion", "decision_ledger", "usage", "ended_early",
                "files_changed", "failed_agents", "started_at", "finished_at",
            )},
        })
    return out


async def rate_turn(db, turn_id: str, score: int, note: str = "") -> bool:
    """턴에 대한 사용자의 정량 평가(👍 1, 👎 -1, 초기화 0) 및 피드백 메모를 저장합니다."""
    turn = await db.get(TurnModel, turn_id)
    if turn is None:
        return False
    turn.rating = None if score == 0 else {
        "score": 1 if score > 0 else -1, "note": (note or "").strip()[:500], "at": utc_now().isoformat(),
    }
    await db.commit()
    return True
