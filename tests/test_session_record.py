"""전문가 화면이 대화를 다시 그릴 때 DB 에서 읽는 것 (`app/services/session_records.py` 의 `read_session_record`)."""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio

from app.agents.pool import get_agent_pool
from app.database.models import (
    TURN_COMPLETED,
    TURN_RUNNING,
    ArtifactModel,
    MessageModel,
    SessionModel,
    TurnModel,
)
from app.database.session import get_session_factory, init_db
from app.orchestration.turns import EARLY_END_CONVERGED, KIND_EARLY_END, KIND_SPEECH, KIND_SYNTHESIS
from app.services.session_records import SessionRecord, read_session_record

pytestmark = pytest.mark.asyncio


def _msg(sid: str, turn: str, kind: str, **extra) -> MessageModel:
    return MessageModel(
        session_id=sid, turn_id=turn, sender_key=extra.pop("sender_key", "coder"), sender_name="X",
        content=extra.pop("content", kind), msg_type=extra.pop("msg_type", "agent"),
        turn_meta={"kind": kind, **extra.pop("meta", {})}, **extra,
    )


@pytest_asyncio.fixture
async def sid() -> str:
    await init_db("sqlite+aiosqlite:///:memory:")
    sid = f"rec-{uuid.uuid4().hex[:8]}"
    async with get_session_factory()() as db:
        db.add(SessionModel(id=sid, title="기록 읽기", decision_ledger="## 결정\n- A", graph_snapshot=None))
        # 1) 토론 턴: 합성이 결론 카드, 체크포인트가 있어 파일 수가 붙습니다.
        db.add(TurnModel(id=f"{sid}-t1", session_id=sid, status=TURN_COMPLETED, config={"strategy": "sequential"},
                         checkpoint={"end": "abc", "changed": 2}))
        db.add(_msg(sid, f"{sid}-t1", KIND_SPEECH, round_number=1))
        db.add(_msg(sid, f"{sid}-t1", KIND_EARLY_END, round_number=2,
                    meta={"reason": EARLY_END_CONVERGED, "round": 2}, sender_key="orchestrator"))
        db.add(_msg(sid, f"{sid}-t1", KIND_SYNTHESIS, id=f"{sid}-syn1", sender_key="orchestrator", msg_type="final"))
        # 2) 단일 에이전트 채팅의 끝난 턴: 마지막 전문가 발언이 결론 카드, 체크포인트가 만료되어 파일 수는 None.
        db.add(TurnModel(id=f"{sid}-t2", session_id=sid, status=TURN_COMPLETED, config={"strategy": "single_agent_chat"},
                         checkpoint={"changed": 1}))
        db.add(_msg(sid, f"{sid}-t2", KIND_SPEECH, id=f"{sid}-ans2"))
        # 3) 진행 중인 단일 에이전트 턴은 아직 결론이 없습니다.
        db.add(TurnModel(id=f"{sid}-t3", session_id=sid, status=TURN_RUNNING, config={"strategy": "single_agent_chat"}))
        db.add(_msg(sid, f"{sid}-t3", KIND_SPEECH, id=f"{sid}-ans3"))
        db.add(ArtifactModel(session_id=sid, artifact_type="code", title="main.py", content="print()", language="python"))
        await db.commit()
    return sid


async def _read(sid: str) -> SessionRecord:
    async with get_session_factory()() as db:
        return await read_session_record(db, sid, get_agent_pool())


async def test_a_missing_conversation_reads_as_empty(sid):
    record = await _read("no-such-session")
    assert record.session is None and record.messages == [] and record.closing_cards == []
    assert record.ledger_text == "" and record.artifacts == []


async def test_the_record_holds_messages_ledger_and_artifacts(sid):
    record = await _read(sid)
    assert record.session is not None and record.session.title == "기록 읽기"
    assert record.ledger_text == "## 결정\n- A"
    assert record.graph_spec is None
    assert len(record.messages) == 5
    assert [(a["title"], a["language"]) for a in record.artifacts] == [("main.py", "python")]


async def test_each_finished_turn_names_its_closing_card(sid):
    record = await _read(sid)
    assert sorted(record.closing_cards) == [(f"{sid}-ans2", f"{sid}-t2", None), (f"{sid}-syn1", f"{sid}-t1", 2)]


async def test_a_converged_turn_remembers_its_round(sid):
    assert (await _read(sid)).converged_rounds == {f"{sid}-t1": 2}
