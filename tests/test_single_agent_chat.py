"""단일 에이전트 채팅 (ADR-067).

고른 전문가 한 명과 한 턴에 한 번씩 주고받습니다. 다른 전략과 달라지는 것은 둘뿐입니다.

1. 라운드는 늘 1 — 대화 설정의 '최대 라운드' 를 쓰지 않습니다.
2. 오케스트레이터를 쓰지 않습니다 — 계획·승인도, 결정 장부(갱신도 프롬프트 탑재도)도, 최종 합성과
   산출물(토론 결과 뷰어)도 없습니다. 전문가의 답이 곧 그 턴의 답이고, 턴의 액션은 그 카드에 붙습니다.
"""

import uuid
from typing import List

import pytest
from sqlalchemy import select

from app.common.errors import UserInputError
from app.services import headless
from app.agents.base import Agent
from app.agents.pool import AgentPool
from app.config import AgentConfig
from app.database.models import TURN_COMPLETED, MessageModel, SessionModel, TurnModel
from app.database.session import get_session_factory, init_db
from app.orchestration import turns
from app.orchestration.engine import OrchestratorEngine
from app.orchestration.state import DebateMessage, DebateState
from app.orchestration.strategies import (
    DEFAULT_STRATEGY,
    STRATEGY_MAP,
    SingleAgentChatStrategy,
    chat_partner,
)
from app.ui.components.roster.state import RosterState, order_preview_note
from app.services.session_records import active_agent_count
from tests.fake_llm import FakeLLMCaller

CHAT = "single_agent_chat"


def _roster() -> List[Agent]:
    return [
        Agent(key="orchestrator", name="Orch", role="Lead", debate_priority=10),
        Agent(key="architect", name="Arch", role="Arch", debate_priority=20),
        Agent(key="coder", name="Dev", role="Coder", debate_priority=30),
    ]


# ------------------------------------------------------------------ 전략

def test_it_is_the_first_strategy_offered_but_not_the_default():
    assert next(iter(STRATEGY_MAP)) == CHAT
    assert DEFAULT_STRATEGY == "sequential_debate"


def test_it_runs_one_round_without_the_orchestrator():
    strategy = STRATEGY_MAP[CHAT]
    assert strategy.fixed_rounds == 1
    assert strategy.uses_orchestrator is False
    # 그 밖의 전략은 모두 오케스트레이터를 쓰고, 라운드는 대화 설정을 따릅니다.
    for name, other in STRATEGY_MAP.items():
        if name != CHAT:
            assert other.uses_orchestrator is True and other.fixed_rounds is None, name


def test_only_the_first_checked_specialist_answers():
    state = DebateState(session_id="s", user_prompt="안녕")
    speakers = SingleAgentChatStrategy().get_speakers_for_round(_roster(), 1, state)
    assert [a.key for a in speakers] == ["architect"]
    assert chat_partner(_roster()).key == "architect"
    assert chat_partner(_roster()[:1]) is None


def test_the_turn_can_be_continued_after_an_interruption():
    assert turns.can_continue(CHAT, "debating") is True


def test_the_closing_card_is_the_reply_not_a_synthesis():
    def msg(kind: str, mid: str) -> DebateMessage:
        return DebateMessage(id=mid, sender_key="coder", sender_name="Dev", sender_role="Coder", content="x",
                             turn_meta={"kind": kind})

    chat_turn = [msg(turns.KIND_OPENING, "u"), msg(turns.KIND_SPEECH, "a")]
    assert turns.closing_message(chat_turn, orchestrated=False).id == "a"
    # 합성 없이 끊긴 토론 턴의 마지막 발언은 결론이 아닙니다.
    assert turns.closing_message(chat_turn) is None
    debate_turn = chat_turn + [msg(turns.KIND_SYNTHESIS, "s")]
    assert turns.closing_message(debate_turn).id == "s"


# ------------------------------------------------------------------ 엔진

async def _session(strategy: str = CHAT, active=None, max_rounds: int = 3, ledger: str = "") -> tuple:
    db_url = "sqlite+aiosqlite:///:memory:"
    await init_db(db_url)
    factory = get_session_factory(db_url)
    sid = f"chat-{uuid.uuid4().hex[:8]}"
    async with factory() as db:
        db.add(SessionModel(
            id=sid, title="t", strategy=strategy, max_rounds=max_rounds,
            active_agents=list(active or ["orchestrator", "coder"]), decision_ledger=ledger,
        ))
        await db.commit()
    return factory, sid


@pytest.mark.asyncio
async def test_a_chat_turn_is_one_reply_from_the_chosen_agent():
    factory, sid = await _session(max_rounds=3, ledger="## 결정 사항\n- 이전 토론의 결정")
    llm = FakeLLMCaller()
    engine = OrchestratorEngine(llm_caller=llm)
    events = []

    async def capture(ev):
        events.append(ev)

    state = await engine.run_turn(session_id=sid, user_prompt="파이썬으로 피보나치", on_event=capture)

    # 오케스트레이터는 한 번도 불리지 않고(계획·장부·합성 없음), 대화 설정이 3라운드여도 1라운드입니다.
    assert llm.calls == ["coder"]
    assert state.max_rounds == 1 and state.current_round == 1
    # 결정 장부는 싣지도 고치지도 않습니다.
    assert llm.ledgers == [""]
    kinds = [turns.kind_of(m) for m in state.messages]
    assert kinds == [turns.KIND_OPENING, turns.KIND_SPEECH]
    assert state.artifacts == []
    types = [ev["type"] for ev in events]
    assert "artifacts_synthesized" not in types and "ledger_updated" not in types

    done = next(ev for ev in events if ev["type"] == "turn_completed")
    reply = state.messages[-1]
    assert done["chat"] is True and done["synthesis_id"] == reply.id
    assert done["consensus"] is False

    async with factory() as db:
        session = await db.get(SessionModel, sid)
        assert session.decision_ledger == "## 결정 사항\n- 이전 토론의 결정"
        turn = (await db.execute(select(TurnModel).where(TurnModel.session_id == sid))).scalar_one()
        assert turn.status == TURN_COMPLETED and turn.config["strategy"] == CHAT


@pytest.mark.asyncio
async def test_the_next_turn_keeps_the_conversation():
    factory, sid = await _session()
    llm = FakeLLMCaller()
    engine = OrchestratorEngine(llm_caller=llm)
    await engine.run_turn(session_id=sid, user_prompt="첫 질문")
    state = await engine.run_turn(session_id=sid, user_prompt="두 번째 질문")

    assert llm.calls == ["coder", "coder"]
    # 앞 턴의 요청과 답이 이번 턴의 맥락으로 실립니다.
    assert [m.content for m in state.messages if m.sender_key == "user"] == ["첫 질문", "두 번째 질문"]
    async with factory() as db:
        rows = (await db.execute(select(MessageModel).where(MessageModel.session_id == sid))).scalars().all()
        assert sum(1 for r in rows if r.sender_key == "coder") == 2


@pytest.mark.asyncio
async def test_a_chat_needs_a_specialist_and_stops_before_recording_anything():
    factory, sid = await _session(active=["orchestrator"])
    engine = OrchestratorEngine(llm_caller=FakeLLMCaller())
    with pytest.raises(ValueError, match="전문가 에이전트를 한 명"):
        await engine.run_turn(session_id=sid, user_prompt="누가 답하나요")
    async with factory() as db:
        assert (await db.execute(select(MessageModel).where(MessageModel.session_id == sid))).first() is None
        session = await db.get(SessionModel, sid)
        assert not session.personas_locked


# ------------------------------------------------------------------ 로스터

def _agent(key: str, priority: int) -> AgentConfig:
    return AgentConfig(name=key.title(), role=f"{key} role", model="fake/model", api_key="k", debate_priority=priority)


def _state(strategy: str = CHAT) -> RosterState:
    pool = AgentPool({
        "orchestrator": _agent("orchestrator", 10),
        "architect": _agent("architect", 20),
        "coder": _agent("coder", 30),
        "critic": _agent("critic", 40),
    })
    return RosterState(agent_pool=pool, strategy_name=strategy)


def test_checking_a_specialist_unchecks_the_others():
    state = _state()
    state.select_only("coder")
    assert state.selected_specialists() == ["coder"]
    assert state.selected_agents["orchestrator"] is True  # 저장 목록의 오케스트레이터는 그대로 둡니다
    assert [a.key for a in state.speaking_order()] == ["coder"]
    assert state.active_count == 1


def test_switching_to_chat_keeps_only_the_first_card():
    state = _state("sequential_debate")
    state.strategy_name = CHAT
    kept = state.keep_one_specialist()
    assert kept is not None and kept.key == "architect"
    assert state.selected_specialists() == ["architect"]
    # 이미 한 명이면 바꾸지 않습니다.
    assert state.keep_one_specialist() is None


def test_a_locked_session_keeps_its_checks_and_the_engine_picks_the_first():
    state = _state("sequential_debate")
    state.personas_locked = True
    state.strategy_name = CHAT
    assert state.keep_one_specialist() is None
    assert len(state.selected_specialists()) == 3
    assert [a.key for a in state.speaking_order()] == ["architect"]


def test_no_specialist_means_no_speaker_in_the_preview():
    state = _state()
    state.select_all_specialists(False)
    assert state.speaking_order() == []


def test_the_preview_note_says_there_is_no_orchestrator():
    note = order_preview_note(STRATEGY_MAP[CHAT], [], 3)
    assert "오케스트레이터" in note and "없습니다" in note


def test_the_session_card_counts_the_one_agent_that_answers():
    assert active_agent_count(SessionModel(strategy=CHAT, active_agents=["orchestrator", "coder"])) == 1
    assert active_agent_count(SessionModel(strategy=CHAT, active_agents=["orchestrator"])) == 0


# ------------------------------------------------------------------ API

@pytest.mark.asyncio
async def test_the_api_asks_for_exactly_one_specialist(monkeypatch):
    monkeypatch.setattr(headless, "_clean_agents", lambda agents: ["orchestrator", *(agents or ["coder", "critic"])])
    with pytest.raises(UserInputError, match="한 명만"):
        await headless.create_session(strategy=CHAT)


@pytest.mark.parametrize("case", ["chat", "hide_inactive"])
def test_redrawing_the_cards_under_the_clicked_checkbox_still_saves_the_session(case, ui_page, monkeypatch):
    """카드 줄을 다시 그리면 방금 누른 체크박스가 지워집니다. 저장 타이머가 그 안에 생기면 NiceGUI 가
    "parent element ... has been deleted" 로 거부하고 설정이 저장되지 않았습니다."""
    from nicegui import ui

    from app.orchestration import roster_service
    from app.ui.components.roster.control import AgentRosterControl

    pool = _state().agent_pool
    monkeypatch.setattr(roster_service, "get_agent_pool", lambda: pool)

    async def save() -> None:
        pass

    control = AgentRosterControl(on_config_changed=save)
    with ui_page:
        control.build_ui()
    if case == "chat":
        control.state.strategy_name = CHAT
        control.state.select_only("architect")
        key, value = "coder", True
    else:
        control.state.hide_inactive = True
        key, value = "coder", False

    with control.cards.cards_row:
        clicked = ui.element()  # 눌린 체크박스 자리: 핸들러는 이 슬롯 안에서 돕니다
    with clicked:
        control.cards.on_toggle(key, value)

    assert clicked.is_deleted
    timers = [e for e in control.expansion.descendants() if isinstance(e, ui.timer)]
    assert timers and timers[-1].callback is save
    if case == "chat":
        assert control.state.selected_specialists() == ["coder"]
    else:
        assert control.state.selected_agents["coder"] is False
