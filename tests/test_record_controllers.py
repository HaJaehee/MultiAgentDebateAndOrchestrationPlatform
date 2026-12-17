"""화면이 쓰는 컨트롤러 `SessionRecords`·`TurnRecords` — DB 세션을 스스로 열고, 화면에는 일반 값만 돌려줍니다."""

from __future__ import annotations

import pytest

from app.database.models import TURN_INTERRUPTED, MessageModel, SessionModel, TurnModel
from app.database.session import get_session_factory, init_db
from app.services.session_records import SessionRecords, SessionSettings
from app.services.turn_records import TurnRecords

pytestmark = pytest.mark.asyncio
URL = "sqlite+aiosqlite:///:memory:"


def _settings(**changes) -> SessionSettings:
    values = dict(
        active_agents=["orchestrator", "coder"], known_agents=["orchestrator", "coder", "critic"],
        strategy="sequential_debate", max_rounds=4, parallel_limit=2, converge_early=False, token_budget=9,
        ask_user=False, project_instructions=False, sub_debates=True, sub_debate_rounds=3, tool_mode="review",
        custom_instructions="지침", workspace_dir="", graph_id="",
    )
    values.update(changes)
    return SessionSettings(**values)


async def _factory():
    await init_db(URL)
    return get_session_factory(URL)


async def test_an_expert_conversation_starts_with_questions_and_agents_md_on():
    factory = await _factory()
    records = SessionRecords(factory)
    sid = await records.create("제목", _settings())
    async with factory() as db:
        row = await db.get(SessionModel, sid)
    # 로스터의 값과 달리 새 대화는 프리셋(`new_session.EXPERT`)대로 켠 채로 시작합니다.
    assert row.ask_user is True and row.project_instructions is True
    assert (row.strategy, row.max_rounds, row.tool_mode, row.known_agents) == (
        "sequential_debate", 4, "review", ["orchestrator", "coder", "critic"]
    )
    assert await records.latest_id() == sid


async def test_saving_settings_says_whether_the_head_count_changed():
    factory = await _factory()
    records = SessionRecords(factory)
    sid = await records.create("제목", _settings())
    assert await records.save_settings(sid, _settings(custom_instructions="바뀐 지침")) is False
    assert await records.save_settings(sid, _settings(active_agents=["orchestrator"], ask_user=True)) is True
    assert await records.save_settings("no-such-session", _settings()) is False
    async with factory() as db:
        row = await db.get(SessionModel, sid)
    assert (row.active_agents, row.ask_user, row.custom_instructions) == (["orchestrator"], True, "지침")

    await records.save_tool_rules(sid, ["read(a/**)"], ["write(b)"])
    await records.save_tool_rules("no-such-session", ["x"], [])
    async with factory() as db:
        row = await db.get(SessionModel, sid)
    assert (row.tool_grants, row.tool_denials) == (["read(a/**)"], ["write(b)"])
    assert await records.resync_agents("no-such-session", pool=None) is None


async def test_discarding_an_unfinished_turn_only_when_it_is_still_the_one_shown():
    factory = await _factory()
    sid = await SessionRecords(factory).create("제목", _settings())
    async with factory() as db:
        db.add(TurnModel(id=f"{sid}-cut", session_id=sid, status=TURN_INTERRUPTED, opening_message_id=f"{sid}-m"))
        db.add(MessageModel(id=f"{sid}-m", session_id=sid, turn_id=f"{sid}-cut", sender_key="user", sender_name="U",
                            content="끊긴 요청", msg_type="user"))
        await db.commit()
    turns = TurnRecords(factory)
    assert (await turns.unfinished(sid)).prompt == "끊긴 요청"
    assert await turns.discard_unfinished(sid, "another-turn") is None
    info, _started_over = await turns.discard_unfinished(sid, f"{sid}-cut")
    assert info.prompt == "끊긴 요청"
    assert await turns.unfinished(sid) is None
    assert await turns.discard_unfinished(sid, f"{sid}-cut") is None
