"""병렬 지시 라운드: 오케스트레이터가 태스크를 나눠 주고, 맡은 전문가들이 동시에 발언한 뒤 취합합니다."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from app.agents.base import Agent
from app.agents.llm.types import LLMUnavailableError
from app.database.models import order_time
from app.common.events import EventType
from app.orchestration import completion_gate, diagnostic_loop, turns
from app.orchestration.speaking import speech_evidence
from app.orchestration.phases.base import PhaseExecutor
from app.orchestration.prompt_language import REPLY_IN_USER_LANGUAGE
from app.orchestration.phases.routing import parse_assignments
from app.orchestration.state import DebateMessage, DebateState
from app.orchestration.strategies import BaseDebateStrategy, instruction_for_turn, speakers_for_round

if TYPE_CHECKING:
    from app.orchestration.turn_setup import TurnScope

logger = logging.getLogger(__name__)


def _filter_parallel_candidates(candidates: List[Agent], round_mode: str) -> List[Agent]:
    if round_mode != completion_gate.ROUND_MODE_UNTIL_VERIFIED:
        return candidates
    non_diag = [a for a in candidates if a.debate_stance != diagnostic_loop.DIAGNOSTICIAN_STANCE]
    return non_diag or candidates


class ParallelRoundRunner(PhaseExecutor):
    """`parallel_dispatch` 전략의 한 라운드 — 분배, 동시 발언, 취합."""

    async def run_parallel_round(
        self,
        scope: "TurnScope",
        *,
        strategy: BaseDebateStrategy,
        round_num: int,
        resume: Optional[turns.RoundRecord] = None,
        done: Optional[Set[str]] = None,
        redo: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> bool:
        """한 라운드를 병렬로 실행합니다. 정지 요청으로 라운드가 중단되었으면 True를 반환합니다."""
        db, state, control, on_event, orchestrator, active_agents, custom_instructions, parallel_limit = scope.db, scope.state, scope.control, scope.on_event, scope.setup.orchestrator, scope.setup.active_agents, scope.setup.custom_instructions, scope.setup.parallel_limit
        if resume is not None and resume.merged:
            return False
        redo = redo if redo is not None else {}
        done = set(done or ())
        resumed = resume is not None and resume.tasks is not None

        if resumed:
            by_key = {a.key: a for a in active_agents}
            assignments = [(by_key[key], task) for key, task in resume.tasks if key in by_key]
        else:
            candidates, problem = speakers_for_round(strategy, active_agents, round_num, state)
            candidates = _filter_parallel_candidates(candidates, scope.setup.round_mode)
            if not candidates:
                return False

            await self.recorder.apply_interjections(
                db=db, state=state, control=control, round_number=round_num, on_event=on_event
            )
            if control is not None and control.stop_requested:
                return True

            if problem:
                await self.recorder.record_note(
                    db=db,
                    state=state,
                    on_event=on_event,
                    agent=orchestrator,
                    round_number=round_num,
                    msg_type="error",
                    content=f"[발언자 지명 실패] {problem}\n우선순위 순서로 진행합니다: {', '.join(a.name for a in candidates)}",
                )

            assignments = await self.dispatch_parallel_tasks(
                scope,
                strategy=strategy,
                candidates=candidates,
                round_num=round_num,
            )
        if not assignments:
            return False

        board = self.assignment_board(assignments)
        todo = [i for i, (agent, _task) in enumerate(assignments) if agent.key not in done]
        prompt_state = state
        if resumed:
            prompt_state = state.model_copy(update={"messages": [
                m for m in state.messages
                if not (m.round_number == round_num and turns.kind_of(m) in (turns.KIND_SPEECH, turns.KIND_FAILURE))
            ]})
        prompts: Dict[int, List[Dict[str, Any]]] = {}
        for index in todo:
            agent, task = assignments[index]
            instruction = self.parallel_turn_instruction(strategy, agent, task, board)
            if agent.key in redo:
                instruction = f"{turns.resume_notice(redo.pop(agent.key))}\n\n{instruction}"
            prompts[index] = await self.conversation.context_for_speech(
                prompt_state, agent, instruction, orchestrator=orchestrator, on_event=on_event,
            )

        # 배정마다 1ms 칸을 미리 잡습니다 (`order_time`). 뒤에 기록되는 발언은 늘 이 칸들보다 뒤입니다.
        base_time = order_time(len(assignments))
        db_lock = asyncio.Lock()
        semaphore = asyncio.Semaphore(parallel_limit)
        start_index = len(state.messages)
        # 발언 번호는 작업 배정 순서에 따라 사전에 예약합니다 (ADR-052). 병렬로 실행되는 발언들은 실제 시작 시점이 비동기적으로 엇갈릴 수 있기 때문입니다.
        await turns.ensure_speech_counter(db, state)
        numbers = {index: turns.reserve_speech_no(state) for index in todo}

        async def run_one(index: int) -> DebateMessage:
            agent, _task = assignments[index]
            async with semaphore:
                return await self.speech.speak(
                    db=db,
                    state=state,
                    agent=agent,
                    prompt_messages=prompts[index],
                    custom_instructions=custom_instructions,
                    round_number=round_num,
                    msg_type="agent",
                    on_event=on_event,
                    control=control,
                    db_lock=db_lock,
                    created_at=base_time + timedelta(milliseconds=index),
                    speech_no=numbers[index],
                )

        if on_event and todo:
            await on_event({
                "type": EventType.STATUS_CHANGED,
                "status": "debating",
                "speaker": " · ".join(assignments[i][0].name for i in todo),
                "round": round_num,
            })

        results = await asyncio.gather(*(run_one(i) for i in todo), return_exceptions=True)

        spoken = [r for r in results if isinstance(r, DebateMessage)]
        produced = state.messages[start_index:]
        if {m.id for m in spoken} == {m.id for m in produced}:
            state.messages[start_index:] = spoken

        for result in results:
            if isinstance(result, asyncio.CancelledError):
                raise result

        for index, result in zip(todo, results):
            agent = assignments[index][0]
            if isinstance(result, BaseException):
                logger.error(
                    f"Parallel turn for '{agent.key}' failed: {type(result).__name__}: {result}",
                    exc_info=result,
                )
                if agent.key not in state.failed_agent_keys:
                    state.failed_agent_keys.append(agent.key)
                await self.recorder.record_note(
                    db=db,
                    state=state,
                    on_event=on_event,
                    agent=agent,
                    round_number=round_num,
                    msg_type="error",
                    content=(
                        f"> ⚠️ **{agent.name} 의 병렬 발언이 실패했습니다.**\n>\n"
                        f"> - 원인: `{type(result).__name__}: {result}`\n>\n"
                        f"> 이 자리에 들어갈 내용을 대신 지어내지 않았습니다."
                    ),
                    kind=turns.KIND_FAILURE,
                )

        if control is not None and control.stop_requested:
            return True

        await self.merge_parallel_round(scope, assignments=assignments, round_num=round_num)
        return await self._run_post_merge_diagnosticians(
            scope, assignments=assignments, round_num=round_num, done=done, redo=redo,
        )

    async def _run_post_merge_diagnosticians(
        self,
        scope: "TurnScope",
        *,
        assignments: Sequence[Tuple[Agent, str]],
        round_num: int,
        done: Set[str],
        redo: Dict[str, List[Dict[str, Any]]],
    ) -> bool:
        """완료 모드에서 병렬 취합 직후 진단자(S2 → S1)를 순차 실행합니다."""
        if scope.setup.round_mode != completion_gate.ROUND_MODE_UNTIL_VERIFIED:
            return False
        db, state, control, on_event = scope.db, scope.state, scope.control, scope.on_event
        orchestrator, active_agents, custom_instructions = (
            scope.setup.orchestrator, scope.setup.active_agents, scope.setup.custom_instructions,
        )
        assigned_keys = {a.key for a, _ in assignments}
        diags = [
            a for a in active_agents
            if a.key != "orchestrator"
            and a.debate_stance == diagnostic_loop.DIAGNOSTICIAN_STANCE
            and a.key not in assigned_keys
        ]
        ordered = [a for a in diags if not a.speaks_with_system1] + [a for a in diags if a.speaks_with_system1]
        for agent in ordered:
            if agent.key in done:
                continue
            if control is not None and control.stop_requested:
                return True
            state.current_speaker = agent.name
            if on_event:
                await on_event({
                    "type": EventType.STATUS_CHANGED, "status": "debating", "speaker": agent.name, "round": round_num,
                })
            instruction = (
                "[병렬 지시 · 라운드 완료 검증] 이번 라운드의 병렬 작업과 취합 결과를 검토해 "
                "고정 완료 기준(AC)의 충족 여부를 검증하세요."
            )
            if not agent.speaks_with_system1:
                exec_tools, _ = speech_evidence.execution_tools_for(self.ctx, agent, state)
                instruction += "\n\n" + completion_gate.diagnostician_verdict_instruction(
                    state.acceptance_criteria, has_exec_tools=bool(exec_tools),
                )
            if agent.key in redo:
                instruction = f"{turns.resume_notice(redo.pop(agent.key))}\n\n{instruction}".strip()
            await self.speech.speak(
                db=db, state=state, agent=agent,
                prompt_messages=await self.conversation.context_for_speech(
                    state, agent, instruction, orchestrator=orchestrator, on_event=on_event,
                ),
                custom_instructions=custom_instructions, round_number=round_num,
                msg_type="agent", on_event=on_event, control=control,
            )
        return False

    async def dispatch_parallel_tasks(
        self,
        scope: "TurnScope",
        *,
        strategy: BaseDebateStrategy,
        candidates: List[Agent],
        round_num: int,
    ) -> List[Tuple[Agent, str]]:
        """이번 라운드의 에이전트별 태스크 분배 결과를 저장 및 반환합니다."""
        db, state, on_event, orchestrator, custom_instructions, parallel_limit = scope.db, scope.state, scope.on_event, scope.setup.orchestrator, scope.setup.custom_instructions, scope.setup.parallel_limit
        fallback = [(agent, "") for agent in candidates]

        async def _fall_back(why: str) -> List[Tuple[Agent, str]]:
            await self.recorder.record_note(
                db=db,
                state=state,
                on_event=on_event,
                agent=orchestrator,
                round_number=round_num,
                msg_type="error",
                content=(
                    f"[태스크 분배 실패] {why}\n"
                    f"태스크 없이 전원을 동시에 진행합니다: "
                    f"{', '.join(a.name for a in candidates)}"
                ),
                kind=turns.KIND_ASSIGNMENT,
                data={"tasks": [{"agent": a.key, "task": ""} for a in candidates], "fallback": True},
            )
            return fallback

        if len(candidates) <= 1:
            assignments = fallback
            reason = ""
        else:
            try:
                assignments, reason = await self.ask_orchestrator_for_assignments(
                    orchestrator=orchestrator,
                    candidates=candidates,
                    state=state,
                    round_num=round_num,
                    parallel_limit=parallel_limit,
                    custom_instructions=custom_instructions,
                )
            except LLMUnavailableError as exc:
                logger.warning(f"Task dispatch failed; running everyone without tasks: {exc}")
                return await _fall_back(str(exc))

            if not assignments:
                logger.warning("Orchestrator assigned nobody we know; running everyone without tasks.")
                return await _fall_back(
                    "오케스트레이터의 응답에서 태스크를 맡길 에이전트를 찾지 못했습니다."
                )

        named = [agent for agent, _ in assignments]
        lines = [
            f"- **{agent.name}** ({agent.role}): {task or '(태스크 지정 없음 — 전문 영역에서 자유 기여)'}"
            for agent, task in assignments
        ]
        over_limit = len(assignments) > parallel_limit
        summary = (
            f"[Round {round_num} 병렬 지시] {len(assignments)}명에게 태스크를 나눴습니다"
            + (f" (동시 실행 상한 {parallel_limit} — 나머지는 순차적으로 대기 후 실행됩니다)" if over_limit else " (동시 실행)")
            + "\n" + "\n".join(lines)
        )
        skipped = [a.name for a in candidates if a not in named]
        if skipped:
            summary += f"\n\n(이번 라운드 미지명: {', '.join(skipped)})"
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
            kind=turns.KIND_ASSIGNMENT,
            data={"tasks": [{"agent": agent.key, "task": task} for agent, task in assignments]},
        )
        return assignments

    async def ask_orchestrator_for_assignments(
        self,
        *,
        orchestrator: Agent,
        candidates: List[Agent],
        state: DebateState,
        round_num: int,
        parallel_limit: int,
        custom_instructions: str,
    ) -> Tuple[List[Tuple[Agent, str]], str]:
        """오케스트레이터에게 이번 라운드의 에이전트별 태스크 분배를 요청합니다."""
        planner = self.conversation.tool_less(orchestrator)

        roster = self.roster(candidates, state, with_keys=True)

        content = await self.ask_tool_less(planner, (
            f"[Goal]\n{state.user_prompt}\n\n"
            + self.conversation.routing_record(state, planner) +
            f"[Discussion so far]\n{self.recent_record(state)}\n\n"
            f"[Agents you can give tasks to]\n{roster}\n\n"
            f"This is Round {round_num}/{state.max_rounds}. The agents you pick **work on their tasks at the "
            f"same time** and cannot see each other's results this round, so overlapping tasks mean the same "
            f"work is done twice.\n\n"
            f"Split the tasks so they do not overlap. You do not have to call everyone; calling just one is "
            f"fine. Each task must be something the agent can finish alone without waiting for another agent's "
            f"result; state it, including what it produces, in one or two sentences. "
            f"Up to {parallel_limit} agents run at once; any more are queued and run in turn. "
            f"{REPLY_IN_USER_LANGUAGE}\n\n"
            f"Answer only in this JSON format:\n"
            '{"assignments": [{"agent": "agent_key", "task": "the concrete task for this round"}], '
            '"reason": "why you split it this way, in one or two sentences"}'
        ), state, custom_instructions)
        return parse_assignments(content, candidates)

    @staticmethod
    def assignment_board(assignments: List[Tuple[Agent, str]]) -> str:
        """동시에 도는 동료들이 무엇을 맡았는지 적은 판."""
        return "\n".join(
            f"- {agent.name}({agent.role}): {task or '(태스크 지정 없음)'}"
            for agent, task in assignments
        )

    @staticmethod
    def parallel_turn_instruction(
        strategy: BaseDebateStrategy, agent: Agent, task: str, board: str
    ) -> str:
        """병렬 라운드에서 한 에이전트에게 붙는 지침 = 내 태스크 + 동시 실행 현황."""
        if task:
            head = f"[병렬 지시] 오케스트레이터가 이번 라운드에 당신에게 맡긴 태스크입니다:\n{task}"
        else:
            head = instruction_for_turn(
                strategy, agent, [agent], 0, DebateState(session_id="", user_prompt="")
            )

        return (
            f"{head}\n\n"
            f"[동시 진행 중]\n{board}\n\n"
            f"이들은 지금 당신과 **같은 시각에** 답하고 있어 이번 라운드 결과를 볼 수 없습니다. "
            f"남의 태스크를 대신 하지 말고 당신 몫을 끝까지 마치세요. 다른 태스크의 결과가 필요하면 "
            f"추측해 채우지 말고 어떤 가정을 두었는지 명시하세요. 라운드 끝에 오케스트레이터가 "
            f"결과를 합칩니다."
        )

    async def merge_parallel_round(
        self,
        scope: "TurnScope",
        *,
        assignments: List[Tuple[Agent, str]],
        round_num: int,
    ) -> DebateMessage:
        """라운드 끝의 취합 발언."""
        db, state, control, on_event, orchestrator, custom_instructions = scope.db, scope.state, scope.control, scope.on_event, scope.setup.orchestrator, scope.setup.custom_instructions
        state.current_speaker = orchestrator.name
        if on_event:
            await on_event({
                "type": EventType.STATUS_CHANGED,
                "status": "debating",
                "speaker": f"{orchestrator.name} (취합)",
                "round": round_num,
            })

        board = self.assignment_board(assignments)
        instruction = (
            f"[Round {round_num} merge] These agents just worked on their tasks **at the same time**:\n"
            f"{board}\n\n"
            f"They answered without seeing each other's results. As the lead orchestrator, merge this "
            f"round's results into one:\n"
            f"1. The merged current conclusion (what has been decided)\n"
            f"2. Where they disagree, and your verdict (who is right, or why it cannot be judged yet)\n"
            f"3. Assumptions any of them made that are not yet verified\n"
            f"4. Open problems to carry into the next round\n\n"
            f"Do not invent the share of an agent that did not speak or failed. {REPLY_IN_USER_LANGUAGE}"
        )

        return await self.speech.speak(
            db=db,
            state=state,
            agent=orchestrator,
            prompt_messages=await self.conversation.context_for_speech(
                state, orchestrator, instruction, orchestrator=orchestrator, on_event=on_event,
            ),
            custom_instructions=custom_instructions,
            round_number=round_num,
            msg_type="orchestrator",
            on_event=on_event,
            control=control,
            kind=turns.KIND_MERGE,
        )
