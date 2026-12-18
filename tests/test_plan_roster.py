"""0라운드 계획 발언이 참여 전문가 목록(이름·역할·도구 서버)을 받는지.

예전 첫 턴 계획 프롬프트에는 "(Architect, Coder, Critic)" 이 박혀 있어, 로스터가 다른
세션에서 오케스트레이터가 없는 사람에게 일을 나눴습니다. 이후 턴에는 목록 자체가 없었습니다.
발언자 지명·태스크 분배 호출에는 목록이 있었는데, 가장 먼저 일을 나누는 자리에만 없었습니다.
"""

import pytest

from app.agents.pool import AgentPool
from app.config import AgentConfig, SequentialThinkingConfig
from app.config.schema.decision import DecisionLLMConfig
from app.orchestration.artifacts import ROSTER_SYSTEM1_LABEL, ROSTER_SYSTEM1_NOTE, format_roster
from tests.fake_llm import FakeLLMCaller
from tests.test_resilience import _engine, _make_session


class PromptRecorder(FakeLLMCaller):
    """오케스트레이터가 받은 프롬프트를 순서대로 남깁니다."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.orchestrator_prompts = []

    def _reply_for(self, agent, messages):
        if agent.key == "orchestrator" and messages:
            self.orchestrator_prompts.append(messages[-1]["content"])
        return super()._reply_for(agent, messages)


def _pool_with_tools() -> AgentPool:
    thinking = SequentialThinkingConfig(enabled=True, mode="mcp", mcp_server="sequential_thinking")
    return AgentPool({
        "orchestrator": AgentConfig(name="Master Orchestrator", role="Moderator", model="fake/model"),
        "coder": AgentConfig(
            name="Senior Python Engineer", role="Implementation", model="fake/model",
            allowed_mcp_servers=["filesystem", "sequential_thinking"], sequential_thinking=thinking,
        ),
        "critic": AgentConfig(name="Quality Critic", role="Review", model="fake/model"),
    })


def test_roster_lists_name_role_and_work_tools_only():
    pool = _pool_with_tools()
    roster = format_roster([pool.get("coder"), pool.get("critic")])

    assert roster.splitlines() == [
        "- Senior Python Engineer (Implementation) · 도구: filesystem",
        "- Quality Critic (Review) · 도구: 없음",
    ]
    assert "sequential_thinking" not in roster, "단계적 사고 서버는 일을 하는 도구가 아닙니다"


def test_roster_for_json_calls_carries_the_agent_key():
    pool = _pool_with_tools()
    assert format_roster([pool.get("coder")], with_keys=True) == (
        "- coder: Senior Python Engineer (Implementation) · 도구: filesystem"
    )


def test_system1_specialists_are_listed_as_judge_only_with_reassignment_note():
    """System 1 전문가에게 설치·실행·파일 작성을 맡기던 일(2026-12-19): 도구 대신 판단 전용이라고 적습니다."""
    diagnostician = AgentConfig(
        name="Root-Cause Diagnostician", role="Diagnosis", model="fake/model",
        allowed_mcp_servers=["sandbox"],
        decision_llm=DecisionLLMConfig(enabled=True, backend="jev"),
    )
    agents = AgentPool({"diag": diagnostician, "critic": AgentConfig(name="Quality Critic", role="Review", model="fake/model")})
    roster = format_roster([agents.get("diag"), agents.get("critic")], with_keys=True)
    lines = roster.splitlines()

    assert lines[0] == f"- diag: Root-Cause Diagnostician (Diagnosis){ROSTER_SYSTEM1_LABEL}"
    assert "sandbox" not in roster, "System 1 전문가는 도구를 부르지 못합니다"
    assert lines[1] == "- critic: Quality Critic (Review) · 도구: 없음", "System 2 전문가 표기는 그대로입니다"
    assert lines[-1] == ROSTER_SYSTEM1_NOTE
    assert "three fixed questions" in ROSTER_SYSTEM1_NOTE, "고정 질문에만 답한다는 것을 알립니다"
    assert "cannot pick between options" in ROSTER_SYSTEM1_NOTE, "A/B 고르기를 맡기지 않게 합니다"


def test_roster_without_system1_has_no_system1_note():
    pool = _pool_with_tools()
    assert ROSTER_SYSTEM1_NOTE not in format_roster([pool.get("coder"), pool.get("critic")])


def test_roster_never_includes_system_prompts():
    agent = AgentConfig(name="A", role="R", model="fake/model", system_prompt="아주 긴 페르소나 지침")
    roster = format_roster(AgentPool({"a": agent}).list_all())
    assert "페르소나 지침" not in roster


@pytest.mark.asyncio
async def test_the_first_turn_plan_names_the_sessions_specialists():
    sid = await _make_session()
    caller = PromptRecorder()

    await _engine(llm_caller=caller).run_turn(session_id=sid, user_prompt="캐시를 설계해 주세요.")

    plan = caller.orchestrator_prompts[0]
    assert "[Specialists in this debate]" in plan
    for line in ("- System Architect (Architecture)", "- Senior Engineer (Implementation)",
                 "- Quality Critic (Review)"):
        assert line in plan
    assert "Master Orchestrator" not in plan, "오케스트레이터 자신은 일을 받는 쪽이 아닙니다"
    assert "(Architect, Coder, Critic)" not in plan
    assert "exact name on the list" in plan


@pytest.mark.asyncio
async def test_later_turn_plans_also_get_the_roster():
    sid = await _make_session()
    caller = PromptRecorder()
    engine = _engine(llm_caller=caller)

    await engine.run_turn(session_id=sid, user_prompt="첫 요청")
    caller.orchestrator_prompts.clear()
    await engine.run_turn(session_id=sid, user_prompt="보안을 보완해 주세요.")

    plan = caller.orchestrator_prompts[0]
    assert "[Earlier conversation]" in plan
    assert "[Specialists in this debate]" in plan
    assert "- Quality Critic (Review)" in plan
