"""끝난 턴 하나를 시각과 함께 읽습니다. 3D 토론장의 다시 보기(`app/ui/stage/replay.py`)가 씁니다.

피드가 읽는 발언(`load_feed_messages`)에 두 가지를 더합니다: 도구 호출마다의 시작·끝 시각과, 결정 장부가 갱신된
시각마다의 본문. 나중에 다시 실행한 발언은 토론 당시의 버전으로 돌려줍니다 — 뒤의 발언은 그 버전을 보고 쓰였습니다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from sqlalchemy import select

from app.agents.personas import session_roster_agents
from app.common.timestamps import as_utc
from app.database.models import (
    TURN_COMPLETED,
    TURN_RUNNING,
    LedgerRevisionModel,
    MessageModel,
    SessionModel,
    ToolCallRecordModel,
    TurnModel,
)
from app.orchestration.memory.ledger_history import KIND_RETRY
from app.orchestration import turns
from app.orchestration.strategies import get_strategy, order_by_priority, resolve_strategy_name
from app.services.feed_messages import load_feed_messages
from app.services.session_records import is_handed_over, participant_keys


@dataclass(frozen=True)
class ReplayTurn:
    """다시 볼 수 있는 턴. `number` 는 대화에서 몇 번째 턴인지입니다."""

    id: str
    number: int
    request: str


@dataclass(frozen=True)
class ToolRun:
    """도구 호출 하나. 실행되지 않았거나(거부) 시작 시각을 적기 전의 기록이면 `started` 가 None 입니다."""

    name: str
    arguments: Any
    status: str
    started: Optional[datetime]
    ended: datetime


@dataclass(frozen=True)
class TurnRecording:
    """끝난 턴 하나의 기록. 시각은 모두 UTC 입니다."""

    started: datetime
    ended: datetime
    strategy: str
    participants: List[str]
    # 이 턴이 따라간 그래프. 그래프로 진행하지 않았거나, 턴의 그래프를 적기 전의 기록이면 None 입니다.
    graph_spec: Optional[Dict[str, Any]]
    # 이 턴이 시작되기 전의 발언과 이 턴의 발언. 이 턴의 발언에는 모두 시작·종료 시각이 있습니다.
    earlier: List[Dict[str, Any]]
    messages: List[Dict[str, Any]]
    # 발언 id → 그 발언이 부른 도구, 끝난 순서대로.
    tools: Dict[str, List[ToolRun]] = field(default_factory=dict)
    # 턴을 시작할 때의 장부, 바뀐 쟁점을 가릴 때 견줄 장부, 턴 도중에 갱신된 장부와 그 시각.
    ledger: str = ""
    ledger_before: str = ""
    ledgers: List[Tuple[datetime, str]] = field(default_factory=list)


async def replayable_turns(db, session_id: str) -> List[ReplayTurn]:
    """끝난 턴 가운데 발언 시각이 남아 있는 것, 오래된 순서대로."""
    rows = (await db.execute(
        select(TurnModel.id, TurnModel.status).where(TurnModel.session_id == session_id).order_by(TurnModel.started_at)
    )).all()
    spoken = set((await db.scalars(
        select(MessageModel.turn_id).distinct().where(
            MessageModel.session_id == session_id, MessageModel.turn_id.is_not(None),
            MessageModel.sender_key.not_in(("user", "system")),
            MessageModel.started_at.is_not(None), MessageModel.finished_at.is_not(None),
        )
    )).all())
    requests: Dict[str, str] = {}
    for turn_id, content in (await db.execute(
        select(MessageModel.turn_id, MessageModel.content)
        .where(MessageModel.session_id == session_id, MessageModel.sender_key == "user")
        .order_by(MessageModel.created_at)
    )).all():
        requests.setdefault(turn_id, content or "")
    return [
        ReplayTurn(turn_id, number, " ".join(requests.get(turn_id, "").split()))
        for number, (turn_id, status) in enumerate(rows, start=1)
        if status != TURN_RUNNING and turn_id in spoken
    ]


async def latest_turn_graph(db, session_id: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """마지막 턴이 따라간 그래프: (턴 id, 그래프). 그래프로 진행하지 않았거나 아직 그리지 않았으면 None."""
    turn = await db.scalar(
        select(TurnModel).where(TurnModel.session_id == session_id).order_by(TurnModel.started_at.desc()).limit(1)
    )
    if turn is None:
        return None
    notes = (await db.scalars(
        select(MessageModel).where(MessageModel.turn_id == turn.id).order_by(MessageModel.created_at)
    )).all() if _strategy_of(turn).draws_graph else []
    graph = _graph_of(turn, notes)
    return (turn.id, graph) if graph else None


async def read_turn_recording(db, session_id: str, turn_id: str, pool: Any) -> Optional[TurnRecording]:
    """끝난 턴의 기록. 턴이 없거나, 아직 진행 중이거나, 발언 시각이 없으면 None."""
    session = await db.get(SessionModel, session_id)
    turn = await db.get(TurnModel, turn_id)
    if session is None or turn is None or turn.session_id != session_id or turn.status == TURN_RUNNING:
        return None
    started = as_utc(turn.started_at)
    _rows, feed = await load_feed_messages(db, session_id)
    earlier, messages, tools = _split_feed(feed, turn_id, started, await _tool_runs(db, session_id, turn_id))
    if not messages:
        return None

    before, ledgers = await _ledgers(db, session_id, turn_id, started)
    seated = _seated(session, turn)
    agents = await session_roster_agents(db, session, pool)
    ends = [msg["finished_at"] for msg in messages] + [at for at, _text in ledgers]
    if turn.status == TURN_COMPLETED and turn.finished_at is not None:
        ends.append(as_utc(turn.finished_at))
    # 그래프 파일은 그 뒤에 바뀌었을 수 있으므로, 참가자도 이 턴의 그래프에서 셉니다.
    graph = _graph_of(turn, messages)
    on_graph = {(seated.graph_id or "").strip(): [n["agent"] for n in graph["nodes"] if n.get("agent")]} if graph else None
    baseline = before
    if not before and ledgers and await is_handed_over(db, session_id):
        # 물려받은 장부의 내용은 남아 있지 않습니다. 물려받은 쟁점을 새 쟁점이라고 하지 않도록 첫 갱신과 견줍니다.
        baseline = ledgers[0][1]
    return TurnRecording(
        started=started, ended=max(ends), strategy=seated.strategy or "",
        participants=participant_keys(seated, on_graph, card_order=[a.key for a in order_by_priority(agents)]),
        graph_spec=graph, earlier=earlier, messages=messages, tools=tools, ledger=before, ledger_before=baseline, ledgers=ledgers,
    )


def _strategy_of(turn: TurnModel) -> Any:
    return get_strategy(resolve_strategy_name((turn.config or {}).get("strategy")))


def _graph_of(turn: TurnModel, messages: Sequence[Any]) -> Optional[Dict[str, Any]]:
    """이 턴의 그래프. 오케스트레이터가 그리는 전략이면 이 턴의 기록(`messages`)에, 아니면 턴의 구성에 있습니다."""
    strategy = _strategy_of(turn)
    if not strategy.runs_graph:
        return None
    return turns.drawn_graph(messages) if strategy.draws_graph else (turn.config or {}).get("graph")


def _seated(session: SessionModel, turn: TurnModel) -> SimpleNamespace:
    """그 턴의 전략과 참가자. 대화의 설정은 그 뒤에 바뀌었을 수 있습니다."""
    config = turn.config or {}
    return SimpleNamespace(**{
        name: config.get(name) or getattr(session, name) for name in ("strategy", "active_agents", "graph_id")
    })


def _split_feed(
    feed: List[Dict[str, Any]], turn_id: str, started: datetime, calls: List[Tuple[str, Optional[str], ToolRun]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, List[ToolRun]]]:
    """(이 턴 전의 발언, 이 턴의 발언, 발언마다 부른 도구). 이 턴보다 뒤의 기록은 버립니다."""
    earlier: List[Dict[str, Any]] = []
    messages: List[Dict[str, Any]] = []
    tools: Dict[str, List[ToolRun]] = {}
    for recorded in feed:
        msg, record_ids = _version_at(recorded, started)
        if msg["turn_id"] != turn_id:
            if not messages:
                earlier.append(msg)
        elif msg["started_at"] is not None and msg["finished_at"] is not None:
            messages.append(msg)
            tools[msg["id"]] = [
                run for record_id, message_id, run in calls
                if (record_id in record_ids if record_ids is not None else message_id == msg["id"])
            ]
    return earlier, messages, tools


def _version_at(msg: Dict[str, Any], turn_started: datetime) -> Tuple[Dict[str, Any], Optional[List[str]]]:
    """이 턴이 진행될 때의 버전과 그 버전이 부른 도구 기록의 id (지금 버전이면 None: 도구 기록이 발언을 가리킵니다).

    이 턴의 발언이면 처음 버전이고, 앞선 턴의 발언이면 이 턴이 시작되기 전에 마지막으로 쓴 버전입니다. 어느 버전이
    보이고 있었는지는 기록하지 않으므로, 옛 버전으로 되돌려 두었던 발언은 다르게 보일 수 있습니다.
    """
    live = {**msg, "started_at": _moment(msg["started_at"]), "finished_at": _moment(msg["finished_at"]), "revisions": None}
    if not msg.get("revisions"):
        return live, None
    versions: List[Tuple[Dict[str, Any], Optional[List[str]]]] = [(live, None)]
    for entry in msg["revisions"]:
        versions.append(({
            **live, "content": entry.get("content") or "", "msg_type": entry.get("msg_type") or live["msg_type"],
            "llm_meta": entry.get("llm_meta"), "tool_calls": entry.get("tool_calls") or [],
            "started_at": _moment(entry.get("started_at")), "finished_at": _moment(entry.get("finished_at")),
        }, list(entry.get("tool_record_ids") or [])))
    dated = sorted((v for v in versions if v[0]["finished_at"] is not None), key=lambda v: v[0]["finished_at"])
    if not dated:
        return live, None
    before = [v for v in dated if v[0]["finished_at"] <= turn_started and v[0]["msg_type"] != "error"]
    return before[-1] if before else dated[0]


def _moment(value: Any) -> Optional[datetime]:
    return as_utc(datetime.fromisoformat(value) if isinstance(value, str) and value else value or None)


async def _tool_runs(db, session_id: str, turn_id: str) -> List[Tuple[str, Optional[str], ToolRun]]:
    """이 턴이 부른 도구: (기록 id, 발언 id, 호출). 결과 본문은 크고 쓰지 않으므로 읽지 않습니다."""
    call = ToolCallRecordModel
    rows = (await db.execute(
        select(call.id, call.message_id, call.tool_name, call.arguments, call.status, call.started_at, call.created_at)
        .where(call.session_id == session_id, call.turn_id == turn_id).order_by(call.created_at)
    )).all()
    return [
        (rid, message_id, ToolRun(name, arguments, status, as_utc(started), as_utc(ended)))
        for rid, message_id, name, arguments, status, started, ended in rows
    ]


async def _ledgers(db, session_id: str, turn_id: str, started: datetime) -> Tuple[str, List[Tuple[datetime, str]]]:
    """(턴을 시작할 때의 장부, 턴 도중에 갱신된 시각과 장부). 턴이 끝난 뒤 발언을 다시 실행해 고친 장부는 뺍니다."""
    revision = LedgerRevisionModel
    before = ""
    during: List[Tuple[datetime, str]] = []
    for owner, kind, text, created_at in (await db.execute(
        select(revision.turn_id, revision.kind, revision.ledger, revision.created_at)
        .where(revision.session_id == session_id).order_by(revision.seq, revision.created_at)
    )).all():
        at = as_utc(created_at)
        if owner == turn_id:
            if kind != KIND_RETRY:
                during.append((at, text or ""))
        elif at < started:
            before = text or ""
    return before, during
