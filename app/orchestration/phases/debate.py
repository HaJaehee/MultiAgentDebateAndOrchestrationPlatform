"""2단계: 전문가 토론.

라운드를 돌리며 전략에 따라 발언 순서를 정하고(오케스트레이터 지명 포함), 라운드 사이에 결정 장부를
갱신합니다. 병렬 지시 라운드는 `phases/parallel.py`, 그래프 토론은 `phases/graph.py`, 오케스트레이터가 그리는
그래프는 `phases/graph_drafting.py`, 라운드·단계 사이의 서브 토론은 `phases/sub_debate.py` 가 맡습니다.

각 라운드 종료 시점(`_close_round`)에 조기 종료 조건을 평가합니다 (v1.5): 결정 장부가 수렴했거나
(`context_memory.ledger_converged`), 턴 토큰 예산이 소진되었으면 이를 세션에 기록하고 조기 결론 합성으로 진행합니다.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from app.agents.base import Agent
from app.agents.llm.context import context_budget
from app.agents.llm.decision import system1_view
from app.agents.llm.types import LLMUnavailableError
from app.agents.llm.reasoning import strip_reasoning_trace
from app.common.names import ORCHESTRATOR_KEY
from app.common.events import EventType
from app.orchestration.memory import context_memory as memory, ledger_history
from app.orchestration import completion_gate, diagnostic_loop, turns
from app.orchestration.speaking import speech_evidence
from app.orchestration.phases.base import PhaseExecutor
from app.orchestration.prompt_language import REPLY_IN_USER_LANGUAGE
from app.orchestration.phases.graph import GraphRunner
from app.orchestration.phases.graph_drafting import GraphDrafter
from app.orchestration.phases.parallel import ParallelRoundRunner
from app.orchestration.phases.routing import parse_speaker_selection
from app.orchestration.phases.sub_debate import SubDebateRunner
from app.orchestration.state import DebateState
from app.orchestration.strategies import (
    BaseDebateStrategy,
    get_strategy,
    instruction_for_turn,
    speakers_for_round,
)

if TYPE_CHECKING:
    from app.orchestration.turn_setup import TurnScope

logger = logging.getLogger(__name__)


def _should_close_round(round_num: int, max_rounds: int, round_mode: str) -> bool:
    return round_num < max_rounds or round_mode == completion_gate.ROUND_MODE_UNTIL_VERIFIED


class DebatePhaseExecutor(PhaseExecutor):
    """전문가 토론 라운드(순차·대립·오케스트레이터 지명·병렬 지시·그래프 토론) 실행을 전담합니다."""

    def __init__(self, *services) -> None:
        super().__init__(*services)
        # 라운드를 병렬로 도는 전략과 그래프로 도는 전략은 각자의 실행기가 맡습니다.
        self.parallel = ParallelRoundRunner(*services)
        self.graph = GraphRunner(*services)
        self.drafter = GraphDrafter(*services)
        self.sub_debates = SubDebateRunner(*services)

    async def debate(
        self,
        scope: "TurnScope",
        *,
        start_value: List[str],
        resume: bool = False,
        redo: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        mark_boundary: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> bool:
        """전문가 토론 라운드를 진행합니다. 사용자가 중단 요청을 한 경우 True를 반환합니다.

        `mark_boundary(name)` 콜백은 라운드/단계 개시 시점에 호출됩니다 (작업 공간 경계 스냅샷 기록 및 슬롯 양보, ADR-043/044).
        """
        db, state, setup, control, on_event = scope.db, scope.state, scope.setup, scope.control, scope.on_event
        redo = dict(redo or {})
        strategy = get_strategy(setup.strategy_name)
        max_rounds = setup.max_rounds
        state.status = "debating"

        await self.recorder.apply_interjections(
            db=db, state=state, control=control, round_number=0, on_event=on_event
        )

        async def _sub_debate(boundary: int) -> None:
            if boundary < max_rounds:
                await self.sub_debates.run_if_needed(scope, boundary, redo=redo)

        # 오케스트레이터가 그리는 전략은 여기서 그래프가 정해집니다. 이어 가는 턴은 기록된 그래프를 씁니다.
        if strategy.draws_graph and setup.graph_spec is None:
            if control is not None and control.stop_requested:
                return True
            setup.graph_spec = await self.drafter.graph_for_turn(scope)

        stopped_early = False
        if setup.graph_spec is not None:
            replay = None
            if resume:
                replay = turns.replay_graph(
                    setup.graph_spec,
                    max_rounds,
                    start_value,
                    state.messages[state.turn_message_start:],
                )
            return await self.graph.run_graph(
                scope,
                start_value=start_value,
                replay=replay,
                redo=redo,
                between_steps=_sub_debate,
                mark_boundary=mark_boundary,
            )

        start_round, spoken, record = 1, set(), turns.RoundRecord()
        if resume:
            turn_messages = state.messages[state.turn_message_start:]
            # 끊기기 전에 이미 남은 라운드를 건너뛰기로 했으면 토론은 끝난 것입니다.
            early = turns.early_end(turn_messages)
            if early is not None:
                return turns.is_incomplete_early_end(early[0])
            last_round, spoken_keys = turns.round_progress(turn_messages)
            if last_round:
                start_round, spoken = last_round, spoken_keys
                record = turns.round_record(turn_messages, last_round)

        # 직전 라운드 종료 시 갱신된 결정 장부. 수렴 판정은 두 라운드의 장부를 비교합니다.
        round_ledger: Optional[str] = None
        round_ledgers: Dict[int, str] = (
            diagnostic_loop.round_ledgers_from_messages(
                state.messages[state.turn_message_start:],
                fallback_round=start_round - 1,
                fallback_ledger=state.decision_ledger,
            )
            if resume
            else {}
        )

        for round_num in range(start_round, max_rounds + 1):
            resuming_round = resume and round_num == start_round
            if control is not None and control.stop_requested:
                stopped_early = True
                break

            state.current_round = round_num
            if mark_boundary is not None:
                await mark_boundary(f"round-{round_num}")
            if on_event:
                await on_event({
                    "type": EventType.ROUND_STARTED,
                    "round": round_num,
                    "max_rounds": max_rounds,
                    "round_mode": setup.round_mode,
                })

            if strategy.orchestrator_dispatches_parallel:
                stopped_early = await self.parallel.run_parallel_round(
                    scope,
                    strategy=strategy,
                    round_num=round_num,
                    resume=record if resuming_round else None,
                    done=spoken if resuming_round else None,
                    redo=redo,
                )
            else:
                stopped_early = await self._run_sequential_round(
                    scope,
                    strategy,
                    round_num,
                    nominated=record.nominated if resuming_round else None,
                    skip=spoken if resuming_round else set(),
                    redo=redo,
                )

            if stopped_early:
                break

            if _should_close_round(round_num, max_rounds, setup.round_mode) and not (control is not None and control.stop_requested):
                ending, round_ledger = await self._close_round(
                    scope,
                    round_num,
                    previous=round_ledger,
                    round_ledgers=round_ledgers,
                )
                if ending is not None:
                    stopped_early = turns.is_incomplete_early_end(ending)
                    break
                await _sub_debate(round_num)
        return stopped_early

    async def _run_sequential_round(
        self,
        scope: "TurnScope",
        strategy: BaseDebateStrategy,
        round_num: int,
        *,
        nominated: Optional[List[str]],
        skip: Set[str],
        redo: Dict[str, List[Dict[str, Any]]],
    ) -> bool:
        """순서대로 발언하는 라운드 하나. 사용자가 멈추면 True 를 돌려줍니다.

        `nominated` 는 이어 가는 라운드에서 이미 정해 둔 발언자 키 목록이고, 없으면 새로 고릅니다.
        `skip` 은 이어 가는 라운드에서 이미 발언을 마친 에이전트 키입니다.
        """
        db, state, setup, control, on_event = scope.db, scope.state, scope.setup, scope.control, scope.on_event
        orchestrator_agent = setup.orchestrator
        if nominated is not None:
            by_key = {a.key: a for a in setup.active_agents}
            speakers = [by_key[key] for key in nominated if key in by_key]
        else:
            speakers = await self.select_speakers(scope, strategy=strategy, round_num=round_num)

        for speaker_index, agent in enumerate(speakers):
            if agent.key in skip:
                continue
            await self.recorder.apply_interjections(
                db=db,
                state=state,
                control=control,
                round_number=round_num,
                on_event=on_event,
            )
            if control is not None and control.stop_requested:
                return True

            state.current_speaker = agent.name
            if on_event:
                await on_event({
                    "type": EventType.STATUS_CHANGED,
                    "status": "debating",
                    "speaker": agent.name,
                    "round": round_num,
                })

            instruction = instruction_for_turn(strategy, agent, speakers, speaker_index, state)
            if (
                setup.round_mode == completion_gate.ROUND_MODE_UNTIL_VERIFIED
                and agent.debate_stance == diagnostic_loop.DIAGNOSTICIAN_STANCE
                and not agent.speaks_with_system1
            ):
                exec_tools, _ = speech_evidence.execution_tools_for(self.ctx, agent, state)
                verdict_rule = completion_gate.diagnostician_verdict_instruction(
                    state.acceptance_criteria, has_exec_tools=bool(exec_tools),
                )
                instruction = f"{instruction}\n\n{verdict_rule}".strip()
            if agent.key in redo:
                instruction = f"{turns.resume_notice(redo.pop(agent.key))}\n\n{instruction}".strip()
            await self.speech.speak(
                db=db,
                state=state,
                agent=agent,
                prompt_messages=await self.conversation.context_for_speech(
                    state,
                    agent,
                    instruction,
                    # 넘치는 기록을 요약으로 접는 쪽. 오케스트레이터가 없는 턴은 발언자 자신이 접습니다.
                    orchestrator=orchestrator_agent if state.orchestrated else agent,
                    on_event=on_event,
                ),
                custom_instructions=setup.custom_instructions,
                round_number=round_num,
                msg_type="agent",
                on_event=on_event,
                control=control,
            )
        return False

    async def _close_round(
        self,
        scope: "TurnScope",
        round_num: int,
        *,
        previous: Optional[str],
        round_ledgers: Optional[Dict[int, str]] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """라운드를 종료하고 결정 장부를 갱신한 뒤, 조기 종료 조건을 검사합니다.

        반환값: (조기 종료 사유, 현재 라운드 결정 장부). 사유는 `turns.EARLY_END_*` 상수 또는 None입니다. 장부
        갱신에 실패하면 현재 장부는 None이 되며, 다음 라운드에서 수렴 판정을 건너뜁니다.

        * 예산 초과(budget): 턴 토큰 예산(`token_budget`) 한도에 도달하여 조기 종료합니다 (미완료/불완전 논의 처리).
        * 합의 수렴(converged): 직전 라운드와 현재 라운드의 결정 장부 모두 미해결 쟁점이 없고 추가 결정 사항이
          발생하지 않아 조기 종료합니다 (합의 완료로 정상 처리).
        """
        db, state, setup, control, on_event = scope.db, scope.state, scope.setup, scope.control, scope.on_event
        updated = await self.conversation.update_ledger(
            db=db, state=state, orchestrator=setup.orchestrator, on_event=on_event, reason=f"Round {round_num}",
            kind=ledger_history.KIND_ROUND,
        )
        current = state.decision_ledger if updated else None
        if current is not None and round_ledgers is not None:
            round_ledgers[round_num] = current

        if setup.round_mode == completion_gate.ROUND_MODE_UNTIL_VERIFIED:
            reason, content = await self._close_until_verified_round(
                scope, round_num, current_ledger=current, round_ledgers=round_ledgers,
            )
            if reason is None:
                return None, current
            return await self._emit_early_end(scope, round_num, reason, content, current)

        remaining = setup.max_rounds - round_num
        used = state.usage.total_tokens
        if setup.token_budget and used >= setup.token_budget:
            reason = turns.EARLY_END_BUDGET
            state.budget_stopped = True
            content = (
                f"[토큰 예산] 이번 턴에서 소모한 토큰이 {used:,}개로 설정 예산 {setup.token_budget:,}개에 도달했습니다. "
                f"남은 {remaining}라운드를 건너뛰고 지금까지의 토론 내용을 바탕으로 결론을 합성합니다."
            )
        elif (
            setup.converge_early and current is not None and previous is not None
            and memory.ledger_converged(previous, current)
        ):
            reason = turns.EARLY_END_CONVERGED
            state.converged_round = round_num
            content = (
                f"[합의 판정] Round {round_num - 1}·{round_num}의 결정 장부에 미해결 쟁점이 없고 새로운 결정 사항도 "
                f"추가되지 않았습니다. 남은 {remaining}라운드를 건너뛰고 결론 합성으로 진행합니다."
            )
        else:
            if not (control is not None and control.stop_requested):
                await self._check_stagnation(
                    scope, round_num, remaining=remaining, current_ledger=current, round_ledgers=round_ledgers,
                )
            return None, current

        return await self._emit_early_end(scope, round_num, reason, content, current)

    async def _emit_early_end(
        self,
        scope: "TurnScope",
        round_num: int,
        reason: str,
        content: str,
        current: Optional[str],
    ) -> Tuple[str, Optional[str]]:
        db, state, setup, on_event = scope.db, scope.state, scope.setup, scope.on_event
        logger.info(f"Session {state.session_id}: ending the debate after round {round_num} ({reason})")
        await self.recorder.record_note(
            db=db,
            state=state,
            on_event=on_event,
            agent=setup.orchestrator,
            round_number=round_num,
            msg_type="orchestrator",
            content=content,
            kind=turns.KIND_EARLY_END,
            data={"reason": reason, "round": round_num, "round_mode": setup.round_mode},
        )
        if on_event:
            await on_event({
                "type": EventType.DEBATE_ENDED_EARLY,
                "reason": reason,
                "round": round_num,
                "max_rounds": setup.max_rounds,
                "round_mode": setup.round_mode,
            })
        return reason, current

    async def _check_stagnation(
        self,
        scope: "TurnScope",
        round_num: int,
        *,
        remaining: int,
        current_ledger: Optional[str],
        round_ledgers: Optional[Dict[int, str]],
        extra_failure_signatures: Optional[Dict[int, List[str]]] = None,
        circuit_breaker_limit: Optional[int] = None,
    ) -> Optional[diagnostic_loop.StagnationReport]:
        """외부 정체 관찰자를 실행해 재설계 또는 회로 차단 대상 보고서를 처리합니다."""
        state, setup = scope.state, scope.setup
        stances = {a.key: a.debate_stance for a in setup.active_agents}
        turn_messages = state.messages[state.turn_message_start:]
        # 재설계 계획 작성 중 중단된 턴을 재개하는 경우, 정체 안내는 이미 기록되었으므로 계획만 다시 작성합니다.
        report = diagnostic_loop.pending_redesign(turn_messages, round_num)
        if report is None:
            report = diagnostic_loop.observe_stagnation(
                turn_messages,
                round_num=round_num,
                ledger_by_round=round_ledgers,
                stances_by_key=stances,
                extra_failure_signatures=extra_failure_signatures,
            )
            if report is None:
                return None
            if (
                circuit_breaker_limit is not None
                and completion_gate.stagnation_count(turn_messages) >= circuit_breaker_limit
            ):
                return report
            await self._record_stagnation(
                scope, report, remaining_rounds=remaining, current_ledger=current_ledger,
            )
        await self._redesign_plan(
            scope, report, remaining_rounds=remaining, current_ledger=current_ledger, stances=stances,
        )
        return None

    async def _evaluate_s1_diagnosticians(
        self,
        scope: "TurnScope",
        round_num: int,
        *,
        has_exec_tools: bool,
    ) -> List[completion_gate.System1CompletionResult]:
        """이번 라운드에 참여한 System 1 진단자(Jev/Laya)를 AC별 완료 기준으로 단일 패스 평가합니다."""
        state, setup = scope.state, scope.setup
        decision_caller = getattr(self.ctx.llm_caller, "decision_caller", None)
        if decision_caller is None or not hasattr(decision_caller, "evaluate_completion_criteria"):
            return []

        turn_messages = state.messages[state.turn_message_start:]
        spoken_keys = {
            m.sender_key for m in turn_messages
            if m.round_number == round_num and m.msg_type != "error" and turns.kind_of(m) == turns.KIND_SPEECH
        }
        results: List[completion_gate.System1CompletionResult] = []
        for agent in setup.active_agents:
            if (
                agent.key == ORCHESTRATOR_KEY
                or agent.debate_stance != diagnostic_loop.DIAGNOSTICIAN_STANCE
                or not agent.speaks_with_system1
                or agent.key not in spoken_keys
            ):
                continue
            raw_ctx = self.conversation.build_context_for_agent(state, agent, "")
            formatted = [
                {"role": "system", "content": agent.system_prompt or "You are a completion verification judge."},
                *system1_view(raw_ctx, state.prompt_ledger, agent.name),
            ]
            try:
                data = await decision_caller.evaluate_completion_criteria(
                    agent,
                    formatted,
                    state.acceptance_criteria,
                    has_exec_tools=has_exec_tools,
                )
            except LLMUnavailableError as exc:
                logger.warning(f"System 1 completion check failed for '{agent.key}': {exc}")
                continue
            parsed = completion_gate.System1CompletionResult.from_meta(data)
            if parsed is not None:
                results.append(parsed)
        return results

    async def _close_until_verified_round(
        self,
        scope: "TurnScope",
        round_num: int,
        *,
        current_ledger: Optional[str],
        round_ledgers: Optional[Dict[int, str]],
    ) -> Tuple[Optional[str], str]:
        """`until_verified` 모드의 라운드 종료 판정: 완료 검증 → 토큰 예산 → 안전 상한 → 정체 회로 차단/재설계."""
        db, state, setup, control, on_event = scope.db, scope.state, scope.setup, scope.control, scope.on_event
        stances = {a.key: a.debate_stance for a in setup.active_agents}
        exec_capable_keys = [
            a.key for a in setup.active_agents
            if a.key != ORCHESTRATOR_KEY and speech_evidence.execution_tools_for(self.ctx, a, state)[0]
        ]
        s1_results = await self._evaluate_s1_diagnosticians(
            scope, round_num, has_exec_tools=bool(exec_capable_keys),
        )
        turn_messages = state.messages[state.turn_message_start:]
        ev = completion_gate.evaluate_round_completion(
            turn_messages,
            round_num=round_num,
            stances_by_key=stances,
            exec_capable_keys=exec_capable_keys,
            s1_results=s1_results,
            expected_ac_ids=[cid for cid, _ in state.acceptance_criteria],
        )
        if on_event:
            await on_event({
                "type": EventType.VERDICT_RECORDED,
                **ev.as_event_fields(),
                "max_rounds": setup.max_rounds,
                "round_mode": setup.round_mode,
            })

        if ev.completed:
            state.verified_round = round_num
            content = (
                f"[진단 완료 검증] Round {round_num}에서 진단 에이전트가 요청의 완료 기준 충족을 "
                f"확인했습니다 ({ev.detail}). 결론 합성으로 진행합니다."
            )
            return turns.EARLY_END_VERIFIED, content

        if ev.overridden and round_num < setup.max_rounds:
            await self.recorder.record_note(
                db=db,
                state=state,
                on_event=on_event,
                agent=setup.orchestrator,
                round_number=round_num,
                msg_type="orchestrator",
                content=completion_gate.format_override_note(ev),
                kind=turns.KIND_NOTE,
            )

        used = state.usage.total_tokens
        if setup.token_budget and used >= setup.token_budget:
            state.budget_stopped = True
            content = (
                f"[토큰 예산] 이번 턴에서 소모한 토큰이 {used:,}개로 설정 예산 {setup.token_budget:,}개에 도달했습니다. "
                f"Round {round_num}까지의 토론 내용을 바탕으로 결론을 합성합니다."
            )
            return turns.EARLY_END_BUDGET, content

        if round_num >= setup.max_rounds:
            state.cap_reached = True
            content = (
                f"[안전 상한 도달] 진단 완료 검증을 통과하지 못한 채 안전 상한({setup.max_rounds}라운드)에 도달했습니다 "
                f"({ev.detail}). 미충족 항목을 명시해 현재 상태로 결론을 합성합니다."
            )
            return turns.EARLY_END_ROUND_CAP, content

        if not (control is not None and control.stop_requested):
            ac_sigs = completion_gate.ac_failure_signatures_by_round(
                turn_messages,
                up_to_round=round_num,
                stances_by_key=stances,
                exec_capable_keys=exec_capable_keys,
            )
            if ev.ac_failure_signature:
                ac_sigs[round_num] = [ev.ac_failure_signature]
            breaker_report = await self._check_stagnation(
                scope,
                round_num,
                remaining=setup.max_rounds - round_num,
                current_ledger=current_ledger,
                round_ledgers=round_ledgers,
                extra_failure_signatures=ac_sigs,
                circuit_breaker_limit=setup.max_redesigns,
            )
            if breaker_report is not None:
                state.stagnation_stopped = True
                redesigns = completion_gate.stagnation_count(turn_messages)
                return (
                    turns.EARLY_END_STAGNATION,
                    completion_gate.format_circuit_breaker_note(breaker_report, redesigns),
                )
        return None, ""

    async def _record_stagnation(
        self,
        scope: "TurnScope",
        report: diagnostic_loop.StagnationReport,
        *,
        remaining_rounds: int,
        current_ledger: Optional[str],
    ) -> None:
        """외부 관찰자가 감지한 정체 상황을 안내 메시지로 기록하고 알립니다 (ADR-049). 이 안내 메시지가 동일 라운드의 중복 판정을 방지합니다."""
        db, state, setup, on_event = scope.db, scope.state, scope.setup, scope.on_event
        logger.info(
            f"Session {state.session_id}: escalating to redesign after round {report.round_number} "
            f"(streak={report.streak}, signatures={list(report.signatures)})"
        )
        meta = report.as_meta()
        if current_ledger:
            meta["ledger"] = current_ledger
        await self.recorder.record_note(
            db=db,
            state=state,
            on_event=on_event,
            agent=setup.orchestrator,
            round_number=report.round_number,
            msg_type="orchestrator",
            content=diagnostic_loop.format_stagnation_note(report, remaining_rounds),
            kind=turns.KIND_STAGNATION,
            data=meta,
        )
        if on_event:
            await on_event({
                "type": EventType.STAGNATION_DETECTED,
                **report.as_meta(),
                "max_rounds": setup.max_rounds,
            })

    async def _redesign_plan(
        self,
        scope: "TurnScope",
        report: diagnostic_loop.StagnationReport,
        *,
        remaining_rounds: int,
        current_ledger: Optional[str],
        stances: Dict[str, str],
    ) -> None:
        """오케스트레이터가 정체 상태를 타개할 재설계 계획을 수립하여 기존 계획을 대체합니다 (ADR-049).

        참여 에이전트들의 설득형 발언 원문은 프롬프트에서 격리하고, 원래 요구사항·실행 실패 증거·시도 이력만
        넘깁니다. 계획 승인(ADR-028)은 토론 시작 전의 진입 관문이므로 여기서는 다시 승인을 요구하지 않습니다. 기존 승인은 그것이 가리키던
        원본 계획에만 유효하므로 승인된 분담도 함께 초기화합니다 (`turn_setup.restore_turn_state`와 동일한 기준).
        """
        db, state, setup, control, on_event = scope.db, scope.state, scope.setup, scope.control, scope.on_event
        planner = self.conversation.tool_less(setup.orchestrator)
        state.status = "planning"
        state.current_speaker = planner.name
        if on_event:
            await on_event({
                "type": EventType.STATUS_CHANGED,
                "status": "planning",
                "speaker": planner.name,
                "round": report.round_number,
            })

        user_record = memory.build_user_record(
            state,
            model=planner.model,
            token_cap=int(context_budget(planner) * memory.USER_RECORD_SHARE),
        ).text
        previous_plan = (
            strip_reasoning_trace(state.messages[state.plan_index].content).strip()
            if state.plan_index is not None and 0 <= state.plan_index < len(state.messages)
            else ""
        )
        turn_messages = state.messages[state.turn_message_start:]
        ledgers = diagnostic_loop.round_ledgers_from_messages(
            turn_messages,
            fallback_round=report.round_number,
            fallback_ledger=current_ledger or state.decision_ledger,
        )
        attempts = diagnostic_loop.collect_round_attempts(
            turn_messages,
            up_to_round=report.round_number,
            ledger_by_round=ledgers,
            stances_by_key=stances,
        )
        attempt_cap = memory.memory_cap(
            diagnostic_loop.ATTEMPT_HISTORY_SHARE,
            diagnostic_loop.ATTEMPT_HISTORY_MAX_CHARS,
            state.memory_budget or context_budget(planner),
        )
        attempt_history = diagnostic_loop.format_attempt_history(attempts, max_chars=attempt_cap)
        specialists = [a for a in setup.active_agents if a.key != ORCHESTRATOR_KEY]
        roster_block = self.roster(specialists, state) if specialists else "(no specialists)"

        redesigned = await self.speech.speak(
            db=db,
            state=state,
            agent=planner,
            prompt_messages=diagnostic_loop.redesign_prompt(
                user_prompt=state.user_prompt,
                user_record=user_record,
                previous_plan=previous_plan,
                report=report,
                attempt_history=attempt_history,
                ledger=current_ledger or state.decision_ledger,
                roster_block=roster_block,
                remaining_rounds=remaining_rounds,
            ),
            custom_instructions=setup.custom_instructions,
            round_number=report.round_number,
            msg_type="orchestrator",
            on_event=on_event,
            control=control,
            kind=turns.KIND_PLAN,
        )
        state.status = "debating"
        if redesigned.msg_type != "error":
            state.plan_index = len(state.messages) - 1
            state.plan_tasks = []
            state.approval_index = None

    async def select_speakers(
        self,
        scope: "TurnScope",
        *,
        strategy: BaseDebateStrategy,
        round_num: int,
    ) -> List[Agent]:
        """이번 라운드의 발언 대상자와 발언 순서를 결정합니다."""
        db, state, on_event, orchestrator, active_agents, custom_instructions = scope.db, scope.state, scope.on_event, scope.setup.orchestrator, scope.setup.active_agents, scope.setup.custom_instructions
        fallback, problem = speakers_for_round(strategy, active_agents, round_num, state)

        async def _fall_back(why: str) -> List[Agent]:
            await self.recorder.record_note(
                db=db,
                state=state,
                on_event=on_event,
                agent=orchestrator,
                round_number=round_num,
                msg_type="error",
                content=(
                    f"[발언자 지명 실패] {why}\n"
                    f"우선순위 순서로 진행합니다: {', '.join(a.name for a in fallback)}"
                ),
                kind=turns.KIND_NOMINATION,
                data={"speakers": [a.key for a in fallback], "fallback": True},
            )
            return fallback

        if problem:
            return await _fall_back(problem)
        if not strategy.orchestrator_selects_speakers or len(fallback) <= 1:
            return fallback

        try:
            picked, reason = await self.ask_orchestrator_for_speakers(
                orchestrator=orchestrator,
                candidates=fallback,
                state=state,
                round_num=round_num,
                custom_instructions=custom_instructions,
            )
        except LLMUnavailableError as exc:
            logger.warning(f"Speaker selection failed; using the deterministic order: {exc}")
            return await _fall_back(str(exc))

        if not picked:
            logger.warning("Orchestrator named no known agent; using the deterministic order.")
            return await _fall_back(
                "오케스트레이터의 응답에서 이번 라운드에 부를 에이전트를 찾지 못했습니다."
            )

        if scope.setup.round_mode == completion_gate.ROUND_MODE_UNTIL_VERIFIED:
            # 완료 모드에서는 오케스트레이터가 진단자를 생략했더라도 라운드 말미에 자동 포함합니다 (S2 → S1 순).
            diags = [
                a for a in fallback
                if a.debate_stance == diagnostic_loop.DIAGNOSTICIAN_STANCE
            ]
            non_diag = [a for a in picked if a.debate_stance != diagnostic_loop.DIAGNOSTICIAN_STANCE]
            ordered_diags = (
                [a for a in diags if not a.speaks_with_system1]
                + [a for a in diags if a.speaks_with_system1]
            )
            picked = non_diag + ordered_diags

        skipped = [a.name for a in fallback if a not in picked]
        summary = f"[Round {round_num} 발언권] {' → '.join(a.name for a in picked)}"
        if skipped:
            summary += f"\n(이번 라운드 미지명: {', '.join(skipped)})"
        if reason:
            summary += f"\n\n{reason}"
        await self.recorder.record_note(
            db=db,
            state=state,
            on_event=on_event,
            agent=orchestrator,
            round_number=round_num,
            msg_type="orchestrator",
            content=summary,
            kind=turns.KIND_NOMINATION,
            data={"speakers": [a.key for a in picked]},
        )
        return picked

    async def ask_orchestrator_for_speakers(
        self,
        *,
        orchestrator: Agent,
        candidates: List[Agent],
        state: DebateState,
        round_num: int,
        custom_instructions: str,
    ) -> Tuple[List[Agent], str]:
        """오케스트레이터에게 이번 라운드의 발언 대상자 지명 및 순서 결정을 요청합니다."""
        selector = self.conversation.tool_less(orchestrator)

        roster = self.roster(candidates, state, with_keys=True)
        recent = self.recent_record(state)

        decision_caller = getattr(self.ctx.llm_caller, "decision_caller", None)
        if orchestrator.decision_llm.enabled and decision_caller is not None:
            state_parts = [
                f"[Goal]\n{state.user_prompt}",
                self.conversation.routing_record(state, selector).strip(),
                f"[Discussion so far]\n{recent}",
            ]
            if state.decision_ledger:
                state_parts.append(f"[Decision ledger]\n{state.decision_ledger}")
            if custom_instructions and custom_instructions.strip():
                state_parts.append(f"[Additional instructions]\n{custom_instructions.strip()}")
            return await decision_caller.select_speakers(
                orchestrator,
                "\n\n".join(part for part in state_parts if part),
                candidates,
                round_num,
                state.max_rounds,
            )

        content = await self.ask_tool_less(selector, (
            f"[Goal]\n{state.user_prompt}\n\n"
            + self.conversation.routing_record(state, selector) +
            f"[Discussion so far]\n{recent}\n\n"
            f"[Agents you can call this round]\n{roster}\n\n"
            f"This is Round {round_num}/{state.max_rounds}. To move the discussion forward, pick "
            f"**only the agents this round really needs** and set their speaking order. You do not have "
            f"to call everyone; calling just one is fine. {REPLY_IN_USER_LANGUAGE}\n\n"
            f"Answer only in this JSON format:\n"
            f'{{"speakers": ["agent_key", ...], "reason": "why you picked them, in one or two sentences"}}'
        ), state, custom_instructions)
        return parse_speaker_selection(content, candidates)

