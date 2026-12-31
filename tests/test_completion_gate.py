"""진단 완료 모드(`until_verified`) 단위·통합 검증.

검증 항목:
1. 고정 완료 기준(AC) 추출·변형 표기 파싱·재설계 후 최초 AC 유지
2. 구조화 판정 파싱(`VERDICT`, `CRITERIA`, `NEXT_FOCUS`) 및 `## 완료 판정` 범위 한정·중복 제거
3. 이중 검증 게이트 (`evaluate_round_completion`):
   - 정책 1-A: 실행 도구 보유 시 미실행/실패면 `COMPLETE` → `CONTINUE` 강제 보류; 비실행 세션에서는 판정만으로 통과
   - S2 + S1 AND 결합: 둘 다 참여 시 한쪽이라도 미충족이면 보류, 둘 다 통과 시 완료
   - S1 단독 + 실행 세션: 구현자 마지막 실행 실패(`impl_failures`) 시 보류
4. `[시도·검증 이력]` 최신 라운드 역순 보존 (`format_attempt_history`)
5. 비실행 작업 AC 미충족 반복 정체 감지 (`observe_stagnation` + `extra_failure_signatures`)
6. 결정 장부 `## 완료 기준 상태` 섹션 보존 (`context_memory.fit_ledger`)
7. `OrchestratorEngine` 통합:
   - 정책 3-A: 진단자 없는 세션에서 `until_verified` 실행 차단
   - R1 미완료 → R2 완료 검증 즉시 종료 (`verified_round=2`, `is_consensus_reached=True`, `converge_early` 간섭 없음)
   - S2 + S1 AND 결합 통합: R1 S1 보류 → R2 양쪽 통과 종료
   - 정책 2-A: 정체 재설계 한도 초과 시 회로 차단 (`stagnation_stopped=True`, `EARLY_END_STAGNATION`)
   - 안전 상한 도달 (`cap_reached=True`, `EARLY_END_ROUND_CAP`)
   - `orchestrator_led` 진단자 자동 포함 및 `parallel_dispatch` 병렬 취합 후 진단자 순차 검증
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from app.agents.base import Agent
from app.agents.llm.decision import SPECIALIST_REPORT_TITLE
from app.agents.pool import AgentPool
from app.common.events import EventType
from app.config.schema.decision import DecisionLLMConfig
from app.database.models import SessionModel
from app.database.session import get_session_factory, init_db
from app.orchestration import completion_gate, diagnostic_loop, turns
from app.orchestration.engine import OrchestratorEngine
from app.orchestration.memory import context_memory as memory
from app.orchestration.state import DebateMessage, DebateState
from tests.fake_llm import LEDGER_REPLY, SYNTHESIS_REPLY, FakeLLMCaller


def _exec_pass(summary: str = "10 passed in 0.02s") -> Dict[str, Any]:
    return {
        "tool_name": "sandbox__run_python_file",
        "arguments": {"file": "pytest"},
        "status": "success",
        "output": f"execution_status: RAN_SUCCESSFULLY\n--- stdout ---\n{summary}",
    }


def _exec_fail(exc: str = "KeyError: 'stale_token'", line_no: int = 12) -> Dict[str, Any]:
    return {
        "tool_name": "sandbox__run_python_file",
        "arguments": {"file": "check.py"},
        "status": "success",
        "output": (
            "execution_status: FAILED\n--- stderr ---\n"
            "Traceback (most recent call last):\n"
            f'  File "/workspace/check.py", line {line_no}, in <module>\n'
            f"{exc}\n"
        ),
    }


def _speech(
    sender_key: str,
    content: str,
    round_number: int,
    *,
    stance: str = "neutral",
    tool_calls: Optional[List[Dict[str, Any]]] = None,
    kind: str = turns.KIND_SPEECH,
) -> DebateMessage:
    return DebateMessage(
        sender_key=sender_key,
        sender_name=sender_key.title(),
        sender_role=stance,
        content=content,
        round_number=round_number,
        msg_type="orchestrator" if sender_key == "orchestrator" else "agent",
        tool_calls=list(tool_calls or []),
        turn_meta={"kind": kind, "stance": stance},
    )


# ---------------------------------------------------------------------------
# 1~6. 순수 함수 단위 테스트
# ---------------------------------------------------------------------------


def test_extract_acceptance_criteria_relaxed_and_preserves_first_plan():
    plan_v1 = (
        "## 계획\n구현 후 검증합니다.\n\n"
        "## 완료 기준 (Acceptance Criteria)\n"
        "1. **[AC-1]**: SKU 정규화 및 중복 거부\n"
        "- [AC-2] Decimal ROUND_HALF_UP 계산\n"
        "* AC-3 - 재고 예약 원자성\n"
        "- [AC-2] 중복 기재는 무시\n"
    )
    extracted = completion_gate.extract_acceptance_criteria(plan_v1)
    assert [cid for cid, _ in extracted] == ["AC-1", "AC-2", "AC-3"]

    # 정체 재설계로 Round 2 새 계획이 생겨도 최초(round 0) 계획의 완료 기준을 유지해야 합니다.
    msgs = [
        _speech("orchestrator", plan_v1, 0, kind=turns.KIND_PLAN),
        _speech("orchestrator", "## 재설계 계획\n- [AC-99] 임시 항목", 2, kind=turns.KIND_PLAN),
    ]
    assert [cid for cid, _ in completion_gate.first_plan_criteria(msgs)] == ["AC-1", "AC-2", "AC-3"]


def test_parse_completion_verdict_scopes_to_verdict_heading_and_dedupes():
    body = (
        "본문 요약:\n- [AC-1] PASS — 미리 언급\n- [AC-2] PASS — 미리 언급\n\n"
        "## 완료 판정\n"
        "**VERDICT**: COMPLETE\n"
        "CRITERIA:\n"
        "- [AC-1] PASS — 테스트 통과\n"
        "- [AC-2] PASS — 경계값 확인\n"
        "- [AC-1] PASS — 중복 언급\n"
        "NEXT_FOCUS: 없음\n"
    )
    parsed = completion_gate.parse_completion_verdict(body)
    assert parsed.verdict == "COMPLETE"
    assert parsed.passed == ("AC-1", "AC-2")
    assert parsed.failed == ()


def test_evaluate_round_completion_policy_1a_and_s2_s1_and_combination():
    stances = {"coder": "proponent", "diagnostician": "diagnostician", "judge": "diagnostician"}
    complete_text = "## 완료 판정\nVERDICT: COMPLETE\nCRITERIA:\n- [AC-1] PASS — ok\n"

    # (1) 실행 도구 보유 S2가 실행 없이 COMPLETE → 강제 보류
    m_no_exec = [_speech("diagnostician", complete_text, 1, stance="diagnostician", tool_calls=[])]
    ev_no_exec = completion_gate.evaluate_round_completion(
        m_no_exec, round_num=1, stances_by_key=stances, exec_capable_keys=["diagnostician"],
    )
    assert not ev_no_exec.completed and ev_no_exec.overridden

    # (2) 실행 도구 보유 S2가 실행 실패했는데 COMPLETE → 강제 보류
    m_fail_exec = [_speech("diagnostician", complete_text, 1, stance="diagnostician", tool_calls=[_exec_fail()])]
    ev_fail = completion_gate.evaluate_round_completion(
        m_fail_exec, round_num=1, stances_by_key=stances, exec_capable_keys=["diagnostician"],
    )
    assert not ev_fail.completed and ev_fail.overridden

    # (3) 비실행 세션(Policy 1-A, exec_capable_keys=[])에서는 실행 도구 없이도 COMPLETE 통과
    ev_non_exec = completion_gate.evaluate_round_completion(
        m_no_exec, round_num=1, stances_by_key=stances, exec_capable_keys=[],
    )
    assert ev_non_exec.completed and not ev_non_exec.overridden

    # (4) S2 통과 + S1 미충족 → AND 결합으로 보류!
    m_s2_pass = [_speech("diagnostician", complete_text, 1, stance="diagnostician", tool_calls=[_exec_pass()])]
    s1_fail = completion_gate.System1CompletionResult(
        agent_key="judge", agent_name="Jev", passed=False, threshold=0.5,
        overall_prob=0.14, min_ac_prob=0.10, per_ac={"AC-1": 0.10}, failed_ac=("AC-1",),
    )
    ev_and_blocked = completion_gate.evaluate_round_completion(
        m_s2_pass, round_num=1, stances_by_key=stances, exec_capable_keys=["diagnostician"], s1_results=[s1_fail],
    )
    assert not ev_and_blocked.completed and ev_and_blocked.overridden

    # (5) S2 통과 + S1 통과 → AND 결합 통과!
    s1_pass = completion_gate.System1CompletionResult(
        agent_key="judge", agent_name="Jev", passed=True, threshold=0.5,
        overall_prob=0.88, min_ac_prob=0.82, per_ac={"AC-1": 0.82}, passed_ac=("AC-1",),
    )
    ev_and_pass = completion_gate.evaluate_round_completion(
        m_s2_pass, round_num=1, stances_by_key=stances, exec_capable_keys=["diagnostician"], s1_results=[s1_pass],
    )
    assert ev_and_pass.completed and not ev_and_pass.overridden

    # (6) S1 단독 + 실행 세션에서 구현자 마지막 실행 실패 시 보류
    s1_report = f"### [Jev] {SPECIALIST_REPORT_TITLE} (`JEV · jev-1.13.0`)\n- 통과"
    m_s1_only = [
        _speech("coder", "수정 완료", 1, stance="proponent", tool_calls=[_exec_fail()]),
        _speech("judge", s1_report, 1, stance="diagnostician"),
    ]
    ev_s1_impl_fail = completion_gate.evaluate_round_completion(
        m_s1_only, round_num=1, stances_by_key=stances, exec_capable_keys=["coder"], s1_results=[s1_pass],
    )
    assert not ev_s1_impl_fail.completed and ev_s1_impl_fail.overridden


def test_attempt_history_preserves_newest_rounds_first():
    attempts = [
        diagnostic_loop.RoundAttempt(
            round_number=r,
            modified_files=[f"src/module_{r}.py"],
            writers={f"src/module_{r}.py": "coder"},
            diagnostic_notes=[("diagnostician", True, f"Round {r} 상세 진단 요약 " + ("x" * 180))],
        )
        for r in range(1, 7)
    ]
    rendered = diagnostic_loop.format_attempt_history(attempts, max_chars=900)
    assert "**Round 6**" in rendered
    assert "**Round 5**" in rendered
    assert "생략하고 최신 라운드를 유지했습니다" in rendered
    assert "**Round 1**" not in rendered


def test_non_exec_ac_failure_triggers_stagnation_observer():
    stances = {"architect": "proponent", "diagnostician": "diagnostician"}
    fail_diag = (
        "## 완료 판정\nVERDICT: CONTINUE\nCRITERIA:\n"
        "- [AC-1] PASS — ok\n- [AC-3] FAIL — 누락\n- [AC-4] FAIL — 누락\n"
    )
    msgs = [
        _speech("architect", "초안 1", 1, stance="proponent"),
        _speech("diagnostician", fail_diag, 1, stance="diagnostician"),
        _speech("architect", "초안 2", 2, stance="proponent"),
        _speech("diagnostician", fail_diag, 2, stance="diagnostician"),
    ]
    ac_sigs = completion_gate.ac_failure_signatures_by_round(
        msgs, up_to_round=2, stances_by_key=stances, exec_capable_keys=[],
    )
    report = diagnostic_loop.observe_stagnation(
        msgs, round_num=2, limit=2, stances_by_key=stances, extra_failure_signatures=ac_sigs,
    )
    assert report is not None
    assert "ac_fail:AC-3,AC-4" in report.signatures


def test_fit_ledger_protects_ac_status_section_over_rejected_alternatives():
    ledger = (
        "## 요구사항·제약\n- SPEC 충족\n\n"
        "## 결정 사항\n- 모듈 분리 확정\n\n"
        "## 기각된 대안\n" + "\n".join(f"- 긴 기각 대안 설명 {i} " + ("가" * 90) for i in range(6)) + "\n\n"
        "## 미해결 쟁점\n- [I-1] AC-4 미완료\n\n"
        "## 담당·다음 할 일\n- coder: 수정\n\n"
        "## 완료 기준 상태\n- [AC-1] PASS (Round 1)\n- [AC-2] PASS (Round 2)\n- [AC-4] FAIL\n"
    )
    fitted = memory.fit_ledger(ledger, max_chars=520)
    assert "## 완료 기준 상태" in fitted
    assert "[AC-1] PASS (Round 1)" in fitted
    assert "[AC-2] PASS (Round 2)" in fitted


# ---------------------------------------------------------------------------
# 7. OrchestratorEngine 통합 테스트
# ---------------------------------------------------------------------------


def _make_pool(*, include_s2_diag: bool = True, include_s1_diag: bool = False) -> AgentPool:
    agents: List[Agent] = [
        Agent(key="orchestrator", name="Orchestrator", role="Mod", model="gpt-4o", debate_priority=10),
        Agent(key="coder", name="Coder", role="Impl", model="gpt-4o", debate_priority=20, debate_stance="proponent"),
    ]
    if include_s2_diag:
        agents.append(
            Agent(
                key="diagnostician", name="Diagnostician", role="Diag",
                model="gpt-4o", debate_priority=30, debate_stance="diagnostician",
            )
        )
    if include_s1_diag:
        agents.append(
            Agent(
                key="s1_judge", name="S1 Judge", role="Judge",
                model="gpt-4o", debate_priority=40, debate_stance="diagnostician",
                decision_llm=DecisionLLMConfig(enabled=True, backend="jev", threshold=0.5),
            )
        )
    pool = AgentPool.__new__(AgentPool)
    pool._agents = {a.key: a for a in agents}
    pool.agent_configs = {}
    return pool


class _ScriptedCaller(FakeLLMCaller):
    def __init__(self, handler):
        super().__init__()
        self._handler = handler

    async def call_agent(self, agent, messages, custom_instructions="", **kwargs):
        return self._handler(agent, messages, custom_instructions)


class _FakeDecisionCaller:
    """System 1 완료 평가 스텁."""

    def __init__(self, handler):
        self._handler = handler
        self.calls: List[Dict[str, Any]] = []

    async def evaluate_completion_criteria(self, agent, formatted_messages, criteria, *, has_exec_tools=True):
        idx = len(self.calls) + 1
        self.calls.append({"agent": agent.key, "criteria": list(criteria), "has_exec_tools": has_exec_tools})
        return self._handler(idx, agent, criteria)


def _patch_runtime(monkeypatch, tmp_path: Path):
    @asynccontextmanager
    async def _noop_lease(self, session_id, workspace, on_event, control=None):
        yield

    monkeypatch.setattr(OrchestratorEngine, "_runtime_lease", _noop_lease)
    monkeypatch.setattr(OrchestratorEngine, "_snapshot", staticmethod(lambda *a, **k: asyncio.sleep(0, result=None)))
    monkeypatch.setattr(OrchestratorEngine, "_close_checkpoint", lambda self, *a, **k: asyncio.sleep(0))


async def _create_db_session(
    db_url: str,
    *,
    agents: List[str],
    strategy: str = "sequential_debate",
    round_mode: str = "until_verified",
    safety_max_rounds: int = 6,
    converge_early: bool = True,
    workspace_dir: str = "",
) -> str:
    await init_db(db_url)
    sid = str(uuid.uuid4())
    async with get_session_factory()() as db:
        db.add(SessionModel(
            id=sid,
            title="Completion Mode Test",
            strategy=strategy,
            max_rounds=2,
            round_mode=round_mode,
            safety_max_rounds=safety_max_rounds,
            converge_early=converge_early,
            active_agents=agents,
            known_agents=agents,
            workspace_dir=workspace_dir,
        ))
        await db.commit()
    return sid


def test_engine_requires_diagnostician_for_until_verified(tmp_path, monkeypatch):
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 't1.db').as_posix()}"
    _patch_runtime(monkeypatch, tmp_path)
    pool = _make_pool(include_s2_diag=False, include_s1_diag=False)
    engine = OrchestratorEngine(agent_pool=pool, llm_caller=FakeLLMCaller())

    async def go():
        sid = await _create_db_session(db_url, agents=["orchestrator", "coder"], workspace_dir=str(tmp_path))
        with pytest.raises(ValueError, match="diagnostician"):
            await engine.run_turn(sid, "기능을 구현해 주세요.")

    asyncio.run(go())


def test_engine_until_verified_s2_completes_on_round_2_ignoring_converge_early(tmp_path, monkeypatch):
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 't2.db').as_posix()}"
    _patch_runtime(monkeypatch, tmp_path)
    pool = _make_pool(include_s2_diag=True)

    diag_turns = {"n": 0}
    events: List[Dict[str, Any]] = []

    def reply(agent, messages, _custom):
        last = messages[-1]["content"]
        if "[Update the decision ledger]" in last:
            return LEDGER_REPLY, []
        if "synthesize the debate" in last:
            return SYNTHESIS_REPLY, []
        if agent.key == "orchestrator":
            return (
                "## 계획\nCoder가 구현하고 Diagnostician이 검증합니다.\n\n"
                "## 완료 기준 (Acceptance Criteria)\n"
                "- [AC-1] 핵심 함수 구현\n"
                "- [AC-2] 테스트 전체 통과\n"
            ), []
        if agent.key == "coder":
            return "구현 및 수정 완료했습니다.\n\n## 요지\n수정 완료", []
        if agent.key == "diagnostician":
            diag_turns["n"] += 1
            if diag_turns["n"] == 1:
                return (
                    "1라운드 검토: AC-2 미충족.\n\n"
                    "## 완료 판정\nVERDICT: CONTINUE\nCRITERIA:\n"
                    "- [AC-1] PASS — 구현 확인\n- [AC-2] FAIL — 테스트 부족\nNEXT_FOCUS: 테스트 추가"
                ), []
            return (
                "2라운드 검토: 모두 충족.\n\n"
                "## 완료 판정\nVERDICT: COMPLETE\nCRITERIA:\n"
                "- [AC-1] PASS — 구현 확인\n- [AC-2] PASS — 테스트 통과\n"
            ), []
        return "ok", []

    engine = OrchestratorEngine(agent_pool=pool, llm_caller=_ScriptedCaller(reply))

    async def on_ev(ev):
        events.append(ev)

    async def go():
        sid = await _create_db_session(
            db_url, agents=["orchestrator", "coder", "diagnostician"],
            safety_max_rounds=6, converge_early=True, workspace_dir=str(tmp_path),
        )
        return await engine.run_turn(sid, "구현해 주세요.", on_event=on_ev)

    state = asyncio.run(go())
    assert state.current_round == 2
    assert state.verified_round == 2
    assert state.is_consensus_reached is True
    assert state.stopped_early is False
    assert [cid for cid, _ in state.acceptance_criteria] == ["AC-1", "AC-2"]
    verdict_events = [e for e in events if e.get("type") == EventType.VERDICT_RECORDED]
    assert len(verdict_events) == 2
    assert verdict_events[0]["completed"] is False
    assert verdict_events[1]["completed"] is True


def test_engine_s2_and_s1_combination_blocks_false_positive_in_r1(tmp_path, monkeypatch):
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 't3.db').as_posix()}"
    _patch_runtime(monkeypatch, tmp_path)
    pool = _make_pool(include_s2_diag=True, include_s1_diag=True)

    def reply(agent, messages, _custom):
        last = messages[-1]["content"]
        if "[Update the decision ledger]" in last:
            return LEDGER_REPLY, []
        if "synthesize the debate" in last:
            return SYNTHESIS_REPLY, []
        if agent.key == "orchestrator":
            return "## 완료 기준 (Acceptance Criteria)\n- [AC-1] 명세 충족\n", []
        if agent.key == "s1_judge":
            return f"### [S1 Judge] {SPECIALIST_REPORT_TITLE} (`JEV · jev-1.13.0`)\n- 판정", []
        if agent.key == "diagnostician":
            # S2가 1라운드부터 성급하게 COMPLETE 선언
            return "## 완료 판정\nVERDICT: COMPLETE\nCRITERIA:\n- [AC-1] PASS — 완료\n", []
        return "구현 진행\n\n## 요지\n진행", []

    caller = _ScriptedCaller(reply)
    # R1에는 S1이 미충족(0.20)으로 차단하고, R2에는 통과(0.90)
    caller.decision_caller = _FakeDecisionCaller(
        lambda idx, agent, criteria: {
            "agent_key": agent.key,
            "agent_name": agent.name,
            "passed": idx >= 2,
            "threshold": 0.5,
            "overall_prob": 0.90 if idx >= 2 else 0.20,
            "min_ac_prob": 0.90 if idx >= 2 else 0.20,
            "per_ac": {"AC-1": 0.90 if idx >= 2 else 0.20},
            "passed_ac": ["AC-1"] if idx >= 2 else [],
            "failed_ac": [] if idx >= 2 else ["AC-1"],
            "model": "jev/jev-1.13.0",
        }
    )
    engine = OrchestratorEngine(agent_pool=pool, llm_caller=caller)

    async def go():
        sid = await _create_db_session(
            db_url, agents=["orchestrator", "coder", "diagnostician", "s1_judge"],
            safety_max_rounds=5, workspace_dir=str(tmp_path),
        )
        return await engine.run_turn(sid, "검증해 주세요.")

    state = asyncio.run(go())
    assert state.current_round == 2
    assert state.verified_round == 2
    assert state.is_consensus_reached is True
    assert len(caller.decision_caller.calls) == 2


def test_engine_stagnation_circuit_breaker_policy_2a(tmp_path, monkeypatch):
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 't4.db').as_posix()}"
    _patch_runtime(monkeypatch, tmp_path)
    pool = _make_pool(include_s2_diag=True)

    def reply(agent, messages, _custom):
        last = messages[-1]["content"]
        if "[Update the decision ledger]" in last:
            return LEDGER_REPLY, []
        if "synthesize the debate" in last:
            return SYNTHESIS_REPLY, []
        if agent.key == "orchestrator":
            if diagnostic_loop.REDESIGN_PROMPT_MARKER in last:
                return "## 재설계 계획\n구조를 바꿉니다.", []
            return "## 완료 기준 (Acceptance Criteria)\n- [AC-1] check.py 통과\n", []
        if agent.key == "diagnostician":
            return (
                "실패 지속.\n\n## 완료 판정\nVERDICT: CONTINUE\nCRITERIA:\n- [AC-1] FAIL — KeyError\n"
            ), [_exec_fail()]
        return "수정 시도", []

    engine = OrchestratorEngine(agent_pool=pool, llm_caller=_ScriptedCaller(reply))

    async def go():
        sid = await _create_db_session(
            db_url, agents=["orchestrator", "coder", "diagnostician"],
            safety_max_rounds=10, workspace_dir=str(tmp_path),
        )
        return await engine.run_turn(sid, "check.py 를 고쳐 주세요.")

    state = asyncio.run(go())
    # R2 redesign#1, R4 redesign#2, R6 circuit breaker (safety cap 10 전에 중단!)
    assert state.current_round == 6
    assert state.stagnation_stopped is True
    assert state.stopped_early is True
    assert state.verified_round is None
    assert state.is_consensus_reached is False


def test_engine_safety_cap_reached_without_verification(tmp_path, monkeypatch):
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 't5.db').as_posix()}"
    _patch_runtime(monkeypatch, tmp_path)
    pool = _make_pool(include_s2_diag=True)
    counter = {"n": 0}

    def reply(agent, messages, _custom):
        last = messages[-1]["content"]
        if "[Update the decision ledger]" in last:
            return LEDGER_REPLY, []
        if "synthesize the debate" in last:
            return SYNTHESIS_REPLY, []
        if agent.key == "orchestrator":
            return "## 완료 기준 (Acceptance Criteria)\n- [AC-1] 조건 1\n- [AC-2] 조건 2\n- [AC-3] 조건 3\n", []
        if agent.key == "diagnostician":
            counter["n"] += 1
            # 매 라운드 다른 AC가 실패해 정체가 아닌 상태로 안전 상한에 도달
            return (
                f"## 완료 판정\nVERDICT: CONTINUE\nCRITERIA:\n- [AC-{counter['n']}] FAIL — 미충족\n"
            ), []
        return "작업 중", []

    engine = OrchestratorEngine(agent_pool=pool, llm_caller=_ScriptedCaller(reply))

    async def go():
        sid = await _create_db_session(
            db_url, agents=["orchestrator", "coder", "diagnostician"],
            safety_max_rounds=3, workspace_dir=str(tmp_path),
        )
        return await engine.run_turn(sid, "구현해 주세요.")

    state = asyncio.run(go())
    assert state.current_round == 3
    assert state.cap_reached is True
    assert state.stopped_early is True
    assert state.verified_round is None


def test_engine_orchestrator_led_auto_includes_diagnostician_and_parallel_runs_diag_after_merge(tmp_path, monkeypatch):
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 't6.db').as_posix()}"
    _patch_runtime(monkeypatch, tmp_path)
    pool = _make_pool(include_s2_diag=True)

    def reply(agent, messages, _custom):
        last = messages[-1]["content"]
        if "[Update the decision ledger]" in last:
            return LEDGER_REPLY, []
        if "synthesize the debate" in last:
            return SYNTHESIS_REPLY, []
        if '{"speakers":' in last:
            # 오케스트레이터가 일부러 coder만 지명 (diagnostician 누락)
            return '{"speakers": ["coder"], "reason": "coder only"}', []
        if '"tasks"' in last:
            return '{"tasks": [{"agent": "coder", "task": "implement"}], "reason": "parallel"}', []
        if agent.key == "orchestrator":
            return "## 완료 기준 (Acceptance Criteria)\n- [AC-1] 완료\n", []
        if agent.key == "diagnostician":
            return "## 완료 판정\nVERDICT: COMPLETE\nCRITERIA:\n- [AC-1] PASS — 확인\n", []
        return "작업 완료", []

    engine = OrchestratorEngine(agent_pool=pool, llm_caller=_ScriptedCaller(reply))

    async def go():
        sid_led = await _create_db_session(
            db_url, agents=["orchestrator", "coder", "diagnostician"],
            strategy="orchestrator_led", safety_max_rounds=4, workspace_dir=str(tmp_path),
        )
        st_led = await engine.run_turn(sid_led, "지명 전략 테스트")

        sid_par = await _create_db_session(
            db_url, agents=["orchestrator", "coder", "diagnostician"],
            strategy="parallel_dispatch", safety_max_rounds=4, workspace_dir=str(tmp_path),
        )
        st_par = await engine.run_turn(sid_par, "병렬 전략 테스트")
        return st_led, st_par

    st_led, st_par = asyncio.run(go())
    assert st_led.verified_round == 1
    assert st_par.verified_round == 1
    # 병렬 전략에서 diagnostician은 merge 이후에 발언해야 합니다.
    par_kinds = [(m.sender_key, turns.kind_of(m)) for m in st_par.messages if m.round_number == 1]
    merge_idx = next(i for i, (_, k) in enumerate(par_kinds) if k == turns.KIND_MERGE)
    diag_idx = next(i for i, (s, k) in enumerate(par_kinds) if s == "diagnostician" and k == turns.KIND_SPEECH)
    assert diag_idx > merge_idx
