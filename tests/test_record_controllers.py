"""화면이 쓰는 컨트롤러 — `SessionRecords`·`TurnRecords`·`UsageRecords`·`TrialRecords`·`EasyRecords`.

DB 세션을 스스로 열고 닫으며 화면에는 일반 값만 돌려줍니다 (화면이 DB 를 모르는 규칙은 `test_layering.py`).
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agents.personas import PersonasLockedError
from app.agents.pool import AgentPool
from app.config import AgentConfig
from app.database.models import TURN_INTERRUPTED, ArtifactModel, Base, MessageModel, SessionModel, TurnModel
from app.database.session import get_session_factory, init_db
from app.easy.models import EasySessionModel
from app.easy.records import EasyRecords
from app.services.session_records import SessionRecords, SessionSettings
from app.services.turn_records import TurnRecords
from app.services.usage_records import UsageRecords
from app.trial.models import TrialSessionModel, TrialUserModel
from app.trial.records import TrialRecords
from app.trial.templates import parse_template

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


# ---------------------------------------------------------------- 따로 만든 DB 에서 컨트롤러 전부


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _pool() -> AgentPool:
    return AgentPool({
        "orchestrator": AgentConfig(name="Master Orchestrator", role="Moderator", model="openai/gpt-4o",
                                    system_prompt="토론을 중재하세요."),
        "critic": AgentConfig(name="Critic", role="Reviewer", model="openai/gpt-4o",
                              system_prompt="비판적으로 검토하세요."),
    })


async def _conversation(factory, title: str = "꿀벌 연구", **columns) -> str:
    async with factory() as db:
        row = SessionModel(title=title, active_agents=["orchestrator", "critic"], **columns)
        db.add(row)
        await db.flush()
        db.add(MessageModel(session_id=row.id, sender_key="user", sender_name="User", content="꿀벌 이야기",
                            msg_type="user"))
        db.add(ArtifactModel(session_id=row.id, title="정리", content="# 꿀벌", language="markdown"))
        await db.commit()
        return row.id


async def test_the_sidebar_reads_searches_renames_exports_and_deletes_through_one_controller(factory):
    records = SessionRecords(factory)
    sid = await _conversation(factory)

    listing = await records.listing(with_completion=True)
    assert [s.id for s in listing.sessions] == [sid] and sid in listing.started
    assert [hit.session_id for hit in await records.search("꿀벌")] == [sid]
    assert await records.titles([sid, "없는-대화"]) == {sid: "꿀벌 연구"}

    assert await records.rename(sid, "새 이름") is True
    assert await records.rename("없는-대화", "x") is False
    exported = await records.export(sid)
    assert exported.session["title"] == "새 이름" and len(exported.messages) == 1
    assert await records.export("없는-대화") is None

    await records.delete(sid)
    assert await records.latest_id() is None
    assert (await records.listing(with_completion=False)).sessions == []


async def test_side_windows_read_the_header_feed_and_artifacts(factory):
    records = SessionRecords(factory)
    sid = await _conversation(factory, graph_snapshot={"nodes": []})
    head = await records.header(sid, _pool())
    assert head.title == "꿀벌 연구" and head.graph_spec == {"nodes": []}
    assert [a.key for a in head.agents] == ["orchestrator", "critic"]
    assert await records.header("없는-대화", _pool()) is None
    _rows, cards = await records.feed(sid)
    assert [c["content"] for c in cards] == ["꿀벌 이야기"]
    assert [a["title"] for a in await records.artifacts(sid)] == ["정리"]


async def test_personas_are_read_saved_and_reset_only_while_unlocked(factory):
    records = SessionRecords(factory)
    sid = await _conversation(factory)
    sheet = await records.persona_sheet(sid, _pool())
    assert (sheet.locked, sheet.message_count, sheet.personas["critic"].name) == (False, 1, "Critic")

    assert await records.save_persona(sid, "critic", "날카로운 비평가", "Reviewer", "엄하게") is True
    assert (await records.persona_sheet(sid, _pool())).personas["critic"].name == "날카로운 비평가"
    assert await records.reset_persona(sid, "critic") is True
    assert (await records.persona_sheet(sid, _pool())).personas["critic"].name == "Critic"

    assert await records.save_persona("없는-대화", "critic", "x", "y", "z") is False
    assert await records.reset_persona("없는-대화", "critic") is False
    assert await records.persona_sheet("없는-대화", _pool()) is None
    locked = await _conversation(factory, personas_locked=True)
    with pytest.raises(PersonasLockedError):
        await records.save_persona(locked, "critic", "x", "y", "z")


async def test_the_usage_dialog_falls_back_to_the_whole_conversation_for_a_turn_without_records(factory):
    sid = await _conversation(factory)
    data = await UsageRecords(factory).dialog(sid, "기록-없는-턴", core_tools=(), loading_enabled=False)
    assert data.turn_id is None and data.candidates == []
    assert await UsageRecords(factory).total(sid) is None


async def test_trial_records_keep_each_visitor_to_their_own_rows(factory):
    trial = TrialRecords(factory)
    async with factory() as db:
        mine, other = (TrialUserModel(name=n, name_key=n, pin_hash="h") for n in ("나", "남"))
        db.add_all([mine, other])
        await db.commit()
    sid = await _conversation(factory)
    async with factory() as db:
        db.add(TrialSessionModel(session_id=sid, user_id=mine.id, template_ref="t:demo", template_title="데모"))
        await db.commit()

    view = await trial.open_session(mine.id, sid, _pool())
    assert view.session.id == sid and [m["content"] for m in view.messages] == ["꿀벌 이야기"]
    assert await trial.open_session(other.id, sid, _pool()) is None

    template = parse_template({
        "id": "demo", "title": "데모",
        "participants": [{"key": "orchestrator", "name": "사회자"}, {"key": "a", "name": "검토자"}],
        "inputs": [{"id": "q", "label": "질문"}], "prompt": "{q}",
    })
    copy = await trial.create_copy(mine.id, template, "t:demo")
    assert (await trial.copy_template(mine.id, copy.id)).title == "데모 (내 사본)"
    assert await trial.copy_template(other.id, copy.id) is None
    assert await trial.save_copy(mine.id, copy.id, template) is True
    await trial.delete_copy(mine.id, copy.id)
    assert await trial.save_copy(mine.id, copy.id, template) is False


async def test_easy_records_open_only_the_viewers_own_runs(factory):
    sid = await _conversation(factory)
    async with factory() as db:
        db.add(EasySessionModel(session_id=sid, user_id="나"))
        await db.commit()
    easy = EasyRecords(factory)
    assert (await easy.open_session("나", sid, owner=False, pool=_pool())).session.id == sid
    assert await easy.open_session("남", sid, owner=False, pool=_pool()) is None
    assert (await easy.open_session("주인", sid, owner=True, pool=_pool())).session.id == sid
