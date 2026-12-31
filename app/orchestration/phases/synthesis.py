"""3단계: 합성.

오케스트레이터가 토론을 종합해 최종 보고서를 쓰고(`conclude`), 다이어그램 문법을 스스로 고치게
한 뒤(`repair_mermaid_blocks`), 이번 턴의 산출물을 뽑아 기록합니다(`extract_artifacts_from_synthesis`).
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from app.agents.base import Agent
from app.agents.llm.types import LLMUnavailableError
from app.agents.llm.context import context_budget, context_trim_notice, estimate_tokens
from app.agents.llm.reasoning import strip_reasoning_trace
from app.database.models import TURN_COMPLETED, ArtifactModel, utc_now
from app.common.events import EventCallback, EventType
from app.mermaid.lint import format_issues, lint_mermaid
from app.orchestration.memory import context_memory as memory
from app.orchestration.memory import ledger_history
from app.orchestration import completion_gate, observed, turns
from app.orchestration.gates import plan_gate
from app.orchestration.artifacts import (
    CODE_LANGUAGES,
    MAX_DEBATE_CODE_ARTIFACTS,
    MERMAID_REPAIR_ATTEMPTS,
    extract_code_blocks,
    find_mermaid_blocks,
    normalize_mermaid,
    synthesis_has_content,
)
from app.orchestration.phases.base import PhaseExecutor
from app.orchestration.prompt_language import REPLY_IN_USER_LANGUAGE
from app.orchestration.state import ArtifactItem, DebateMessage, DebateState
from app.common.timestamps import report_completed_line, to_local

if TYPE_CHECKING:
    from app.orchestration.turn_setup import TurnScope

logger = logging.getLogger(__name__)



class SynthesisPhaseExecutor(PhaseExecutor):
    """최종 합의 보고서 작성, Mermaid 다이어그램 자가 수선, 산출물 추출 및 턴 마무리를 전담합니다."""

    async def conclude(
        self,
        scope: "TurnScope",
        *,
        stopped_early: bool,
        turn_started_at: Optional[datetime],
    ) -> None:
        """최종 합성 보고서 작성, 산출물 추출, 결정 장부 갱신 및 턴 완료 처리를 수행합니다.

        차례: 합성 단계로 들어가기(`_enter_synthesis`) → 보고서 쓰기(`_write_synthesis`) → 산출물 기록
        (`_record_artifacts`) → 장부·개입·기억을 정리하고 턴 닫기(`_finish_turn`).
        오케스트레이터가 없는 턴(단일 에이전트 채팅, ADR-067)은 합성·산출물·장부 없이 닫습니다 (`close_without_synthesis`).
        """
        db, state, on_event = scope.db, scope.state, scope.on_event
        if not state.orchestrated:
            await self.close_without_synthesis(scope, stopped_early=stopped_early)
            return
        await self._enter_synthesis(scope, stopped_early=stopped_early)
        synth_message, failure_reason = await self._write_synthesis(scope, turn_started_at=turn_started_at)
        synthesis_failed = bool(failure_reason)
        await self._record_artifacts(
            db, state, synth_message, failure_reason, turn_started_at=turn_started_at, on_event=on_event,
        )
        await self._finish_turn(scope, synthesis_failed)

    async def _enter_synthesis(
        self,
        scope: "TurnScope",
        *,
        stopped_early: bool,
    ) -> None:
        """남은 개입을 반영하고, 턴을 '합성 중' 으로 적고 알립니다."""
        db, state, setup, control, on_event = scope.db, scope.state, scope.setup, scope.control, scope.on_event
        await self.recorder.apply_interjections(
            db=db,
            state=state,
            control=control,
            round_number=state.current_round,
            on_event=on_event,
        )
        state.stopped_early = stopped_early
        if stopped_early:
            logger.info(
                f"Debate for session {state.session_id} "
                + ("was interrupted by a restart" if state.interrupted else "stopped early by the user")
                + f" at round {state.current_round}/{setup.max_rounds}; synthesizing what we have."
            )

        state.status = "synthesizing"
        state.current_speaker = setup.orchestrator.name
        await self.recorder.set_turn(db, state, phase="synthesizing", stopped_early=stopped_early)
        if on_event:
            await on_event({
                "type": EventType.STATUS_CHANGED,
                "status": "synthesizing",
                "speaker": setup.orchestrator.name,
            })

    async def _write_synthesis(
        self,
        scope: "TurnScope",
        *,
        turn_started_at: Optional[datetime],
    ) -> Tuple[DebateMessage, str]:
        """오케스트레이터가 최종 보고서를 씁니다. `(발언, 실패 이유)` — 성공이면 이유는 빈 문자열입니다."""
        db, state, setup, on_event = scope.db, scope.state, scope.setup, scope.on_event
        orchestrator_agent = setup.orchestrator
        custom_instructions = setup.custom_instructions

        async def _fix_diagrams(text: str) -> str:
            return await self.repair_mermaid_blocks(
                text,
                agent=orchestrator_agent,
                custom_instructions=custom_instructions,
                state=state,
                on_event=on_event,
            )

        synth_message = await self.speech.speak(
            db=db,
            state=state,
            agent=orchestrator_agent,
            prompt_messages=await self.synthesis_prompt_with_notice(
                state, orchestrator_agent, on_event
            ),
            custom_instructions=custom_instructions,
            round_number=state.current_round + 1,
            msg_type="orchestrator",
            on_event=on_event,
            post_process=_fix_diagrams,
            turn_started_at=turn_started_at,
            kind=turns.KIND_SYNTHESIS,
        )
        if synth_message.msg_type == "error":
            return synth_message, "LLM 연결 끊김"
        if not synthesis_has_content(synth_message.content):
            logger.error(
                f"Synthesis for session {state.session_id} came back empty; "
                f"keeping each specialist's latest speech as the report instead"
            )
            return synth_message, "빈 응답"
        return synth_message, ""

    async def _record_artifacts(
        self,
        db: Any,
        state: DebateState,
        synth_message: DebateMessage,
        failure_reason: str,
        *,
        turn_started_at: Optional[datetime],
        on_event: Optional[EventCallback],
    ) -> None:
        """보고서에서 산출물을 뽑아 상태와 DB 에 기록하고 알립니다. 결론이 실패했으면 전문가별 마지막 발언이 산출물입니다."""
        session_id = state.session_id
        artifacts = self.extract_artifacts_from_synthesis(
            session_id,
            synth_message.content,
            state,
            synthesis_failed=bool(failure_reason),
            failure_reason=failure_reason,
            completed_at=synth_message.finished_at,
            turn_started_at=turn_started_at,
        )
        for art in artifacts:
            art.id = str(uuid.uuid4())
            state.artifacts.append(art)

        if artifacts:
            fence = "`" * 3
            await self.recorder.persist(
                db,
                lambda: [
                    ArtifactModel(
                        id=art.id,
                        session_id=session_id,
                        artifact_type=art.artifact_type,
                        title=art.title,
                        content=art.content,
                        language=art.language,
                    )
                    for art in artifacts
                ],
                what=f"{len(artifacts)} artifact(s)",
                label=f"산출물 {len(artifacts)}건",
                kind="artifacts",
                session_id=session_id,
                fallback_title="산출물",
                fallback_body="\n\n".join(
                    f"## {art.title} ({art.artifact_type})\n\n"
                    f"{fence}{art.language or ''}\n{art.content}\n{fence}"
                    for art in artifacts
                ),
                on_event=on_event,
            )

        if on_event:
            await on_event({
                "type": EventType.ARTIFACTS_SYNTHESIZED,
                "artifacts": [a.model_dump() for a in state.artifacts],
            })

    async def _finish_turn(
        self,
        scope: "TurnScope",
        synthesis_failed: bool,
    ) -> None:
        """장부를 마지막으로 고치고, 늦게 온 개입은 다음 턴으로 넘기고, 기억을 저장한 뒤 턴을 완료로 닫습니다."""
        db, state, setup, control, on_event = scope.db, scope.state, scope.setup, scope.control, scope.on_event
        await self.conversation.update_ledger(
            db=db,
            state=state,
            orchestrator=setup.orchestrator,
            on_event=on_event,
            reason="최종 합성",
            kind=ledger_history.KIND_FINAL,
        )

        deferred = await self.recorder.apply_interjections(
            db=db,
            state=state,
            control=control,
            round_number=state.current_round + 1,
            on_event=on_event,
        )
        if deferred and on_event:
            await on_event({"type": EventType.INTERJECTIONS_DEFERRED, "count": deferred})

        await self.conversation.persist_memory(db, state, on_event)

        state.status = "completed"
        await self.recorder.settle_drafts(db, state, setup, on_event=on_event)
        await self.recorder.set_turn(
            db, state, status=TURN_COMPLETED, phase="completed", finished_at=utc_now(),
        )
        self._judge_outcome(state, synthesis_failed)
        if on_event:
            await on_event(self._turn_completed_event(state))

    @staticmethod
    def _judge_outcome(state: DebateState, synthesis_failed: bool) -> None:
        """합의 여부와 오류 문구를 정합니다.

        합의 판정: 모든 에이전트가 정상 발언했고, 중단되지 않았으며, 결론이 도출되었고, 마지막 결정 장부에 미해결 쟁점이
        없는 경우. 장부 형식이 올바르지 않아 파싱에 실패하면 합의로 판정하지 않습니다.
        """
        state.is_consensus_reached = (
            not state.failed_agent_keys and not state.stopped_early and not synthesis_failed
            and (
                state.verified_round is not None
                or memory.open_issue_count(state.decision_ledger) == 0
            )
        )
        if state.failed_agent_keys:
            state.error_message = (
                "다음 에이전트가 LLM 엔드포인트에 닿지 못했습니다: "
                + ", ".join(state.failed_agent_keys)
            )
        elif synthesis_failed:
            state.error_message = (
                "오케스트레이터의 최종 결론이 비어 있었습니다. 전문가별 마지막 발언을 "
                "산출물로 남겼습니다."
            )

    @staticmethod
    def _turn_completed_event(state: DebateState) -> Dict[str, Any]:
        return {
            "type": EventType.TURN_COMPLETED,
            "status": "completed",
            "turn_id": state.turn_id,
            "failed_agents": list(state.failed_agent_keys),
            "fallback_agents": list(state.fallback_agent_keys),
            "error_message": state.error_message,
            "stopped_early": state.stopped_early,
            "interrupted": state.interrupted,
            "rounds_completed": state.current_round,
            "max_rounds": state.max_rounds,
            "round_mode": state.round_mode,
            "usage": state.usage.as_meta(),
            "converged_round": state.converged_round,
            "verified_round": state.verified_round,
            "stagnation_stopped": state.stagnation_stopped,
            "cap_reached": state.cap_reached,
            "synthesis_id": next(
                (m.id for m in reversed(state.messages) if turns.kind_of(m) == turns.KIND_SYNTHESIS), None
            ),
            "budget_stopped": state.budget_stopped,
            "consensus": state.is_consensus_reached,
        }

    async def close_without_synthesis(
        self,
        scope: "TurnScope",
        *,
        stopped_early: bool,
    ) -> None:
        """오케스트레이터가 없는 턴을 닫습니다 (ADR-067). 전문가의 답이 곧 이 턴의 답입니다.

        합성 보고서도, 산출물도, 결정 장부 갱신도 없습니다. 대화 기억(넘친 기록의 요약)은 저장합니다 — 다음 턴의
        맥락이 이어져야 합니다. 답이 끝난 뒤 도착한 개입은 받아 줄 차례가 없으므로 기록만 하고 다음 턴으로 넘깁니다.
        """
        db, state, setup, control, on_event = scope.db, scope.state, scope.setup, scope.control, scope.on_event
        state.stopped_early = stopped_early
        deferred = await self.recorder.apply_interjections(
            db=db,
            state=state,
            control=control,
            round_number=state.current_round + 1,
            on_event=on_event,
        )
        if deferred and on_event:
            await on_event({"type": EventType.INTERJECTIONS_DEFERRED, "count": deferred, "chat": True})

        await self.conversation.persist_memory(db, state, on_event)

        state.status = "completed"
        await self.recorder.settle_drafts(db, state, setup, on_event=on_event)
        await self.recorder.set_turn(
            db, state, status=TURN_COMPLETED, phase="completed", finished_at=utc_now(),
        )
        # 합의를 판정할 오케스트레이터와 장부가 없습니다.
        state.is_consensus_reached = False
        if state.failed_agent_keys:
            state.error_message = (
                "다음 에이전트가 LLM 엔드포인트에 닿지 못했습니다: "
                + ", ".join(state.failed_agent_keys)
            )

        if on_event:
            reply = turns.closing_message(state.messages[state.turn_message_start:], orchestrated=False)
            await on_event({
                "type": EventType.TURN_COMPLETED,
                "status": "completed",
                "turn_id": state.turn_id,
                "failed_agents": list(state.failed_agent_keys),
                "fallback_agents": list(state.fallback_agent_keys),
                "error_message": state.error_message,
                "stopped_early": state.stopped_early,
                "interrupted": state.interrupted,
                "rounds_completed": state.current_round,
                "max_rounds": state.max_rounds,
                "usage": state.usage.as_meta(),
                "converged_round": None,
                # 턴의 액션을 붙일 카드. 합성이 없으므로 전문가의 답입니다.
                "synthesis_id": reply.id if reply is not None else None,
                "budget_stopped": state.budget_stopped,
                "consensus": False,
                "chat": True,
            })

    async def synthesis_prompt_with_notice(
        self,
        state: DebateState,
        agent: Optional[Agent],
        on_event: Optional[EventCallback],
    ) -> List[Dict[str, Any]]:
        """합성 프롬프트를 만들고, 전사가 잘렸으면 화면에 알립니다."""
        if agent is not None:
            await self.ensure_synthesis_room(state, agent, on_event)
        before = state.context_dropped
        prompt = self.build_synthesis_prompt(state, agent)
        dropped = state.context_dropped - before
        if dropped and on_event:
            await on_event({
                "type": EventType.CONTEXT_TRIMMED,
                "agent_key": agent.key if agent else "orchestrator",
                "agent_name": agent.name if agent else "Orchestrator",
                "dropped": dropped,
                "total_dropped": state.context_dropped,
                "where": "synthesis",
            })
        return prompt

    async def ensure_synthesis_room(
        self, state: DebateState, agent: Agent, on_event: Optional[EventCallback]
    ) -> None:
        """합성 대화 기록이 컨텍스트 창 한도를 초과하면 이전 라운드 기록을 요약본으로 압축합니다."""
        budget = context_budget(agent, tools=self.conversation.tools_for(agent, state)) - 512
        record = memory.build_user_record(
            state, model=agent.model, token_cap=int(budget * memory.USER_RECORD_SHARE)
        )
        summary = memory.summary_block(state)
        start = state.summary_through if summary else 0
        total = (
            memory.text_tokens(agent.model, record.text)
            + memory.text_tokens(agent.model, summary)
            + sum(
                memory.text_tokens(agent.model, memory.render_message(m))
                for m in state.messages[start:] if m.msg_type != "error" and turns.in_main_record(m)
            )
        )
        await self.conversation.ensure_room(
            state,
            model=agent.model,
            total=total,
            budget=budget,
            orchestrator=agent,
            on_event=on_event,
            agent_name=agent.name,
        )

    def build_synthesis_prompt(
        self, state: DebateState, agent: Optional[Agent] = None
    ) -> List[Dict[str, Any]]:
        """Constructs prompt for orchestrator final consensus & artifact generation.

        `agent` 가 없으면(테스트·미리보기) 전사를 자르지 않고, 요약도 싣지 않습니다.
        """
        model = agent.model if agent is not None else "gpt-4o"
        budget = (
            context_budget(agent, tools=self.conversation.tools_for(agent, state)) - 512
            if agent is not None else 0
        )
        record = memory.build_user_record(
            state,
            model=model,
            token_cap=int(budget * memory.USER_RECORD_SHARE) if agent is not None else 10 ** 9,
        )
        render = _speech_renderer(memory.placeholders_for(state, record, plan_pinned=False))

        summary, start = "", 0
        if agent is not None:
            summary, start = _summary_and_start(state, model, record.text, budget, render)
        usable = [(i, m) for i, m in enumerate(state.messages) if i >= start and _in_transcript(m)]

        if agent is None:
            kept, dropped = [render(i, m) for i, m in usable], 0
        else:
            room = budget - memory.text_tokens(model, record.text) - memory.text_tokens(model, summary)
            kept, dropped = _newest_that_fit(usable, render, agent.model, room)
        if dropped:
            kept.insert(0, self._trim_notice(state, agent, dropped, len(usable)) + "\n")

        prompt = _synthesis_request(state, record.text, summary, "\n".join(kept))
        return [{"role": "user", "content": prompt}]

    def _trim_notice(self, state: DebateState, agent: Agent, dropped: int, total: int) -> str:
        """잘라 낸 발언 수를 기록하고, 합성 모델에게 생략 사실(과 찾아볼 도구)을 알리는 문장."""
        logger.warning(
            f"Synthesis transcript trimmed: dropped {dropped} of {total} message(s) "
            f"(max_context_window={agent.max_context_window})"
        )
        state.context_dropped += dropped
        memory_tool = self.conversation.memory_search_tool_for(agent, state)
        notice = context_trim_notice(dropped, memory_tool)
        if memory_tool:
            notice += (
                f"\n[If the conclusion needs the early rounds that were left out, search this "
                f"conversation's graph with `{memory_tool}` — the agents may have left the key points "
                f"there during the debate.]"
            )
        return notice

    # ------------------------------------------------- 다이어그램 문법 자가 수선

    async def repair_mermaid_blocks(
        self,
        text: str,
        *,
        agent: Agent,
        custom_instructions: str,
        state: DebateState,
        on_event: Optional[EventCallback],
    ) -> str:
        """합성 본문의 Mermaid 다이어그램 문법을 검증하고, 오류가 발견되면 오케스트레이터에게 수정을 요청합니다."""
        max_attempts = MERMAID_REPAIR_ATTEMPTS
        blocks = find_mermaid_blocks(text)
        if not blocks:
            return text

        broken = [
            (i, b, issues)
            for i, b in enumerate(blocks)
            if (issues := lint_mermaid(normalize_mermaid(b["code"])))
        ]
        if not broken:
            return text

        logger.warning(
            f"{len(broken)} of {len(blocks)} mermaid diagram(s) in {agent.name}'s synthesis "
            f"failed the syntax check: "
            + "; ".join(f"#{i + 1} {[x.rule for x in issues]}" for i, _b, issues in broken)
        )

        fixer = agent.model_copy(update={
            "allowed_mcp_servers": [],
            "allowed_skills": [],
            "sequential_thinking": agent.sequential_thinking.model_copy(update={"enabled": False}),
        })

        current = text
        for attempt in range(1, max_attempts + 1):
            if on_event:
                await on_event({
                    "type": EventType.MERMAID_REPAIR_STARTED,
                    "agent_name": agent.name,
                    "broken": len(broken),
                    "total": len(blocks),
                    "attempt": attempt,
                    "max_attempts": max_attempts,
                })

            try:
                fixed = await self.ask_for_fixed_diagrams(
                    fixer, broken, state, custom_instructions, attempt
                )
            except LLMUnavailableError as exc:
                logger.warning(f"Mermaid repair call failed: {exc}")
                break

            if not fixed:
                logger.warning("The repair answer contained no mermaid block; giving up on this pass.")
                break

            current = self.splice_blocks(current, broken, fixed)

            blocks = find_mermaid_blocks(current)
            broken = [
                (i, b, issues)
                for i, b in enumerate(blocks)
                if (issues := lint_mermaid(normalize_mermaid(b["code"])))
            ]
            if not broken:
                logger.info(f"Mermaid diagrams fixed on attempt {attempt}.")
                if on_event:
                    await on_event({
                        "type": EventType.MERMAID_REPAIR_FINISHED,
                        "agent_name": agent.name,
                        "resolved": True,
                        "attempts": attempt,
                        "remaining": 0,
                    })
                return current

        if on_event:
            await on_event({
                "type": EventType.MERMAID_REPAIR_FINISHED,
                "agent_name": agent.name,
                "resolved": False,
                "attempts": max_attempts,
                "remaining": len(broken),
            })
        logger.warning(
            f"{len(broken)} mermaid diagram(s) still fail the syntax check after "
            f"{max_attempts} attempt(s); keeping the original."
        )
        return current

    async def ask_for_fixed_diagrams(
        self,
        fixer: Agent,
        broken: List[Tuple[int, Dict[str, Any], List[Any]]],
        state: DebateState,
        custom_instructions: str,
        attempt: int,
    ) -> List[str]:
        """문법 오류가 발생한 다이어그램만 취합하여 수정을 요청하고, 보정된 다이어그램 블록을 순서대로 반환합니다."""
        parts = [
            "The Mermaid diagrams in the report you just wrote do not render because of syntax errors.",
            "",
            f"Fix the {len(broken)} below and send them again. Send **only the diagrams** — "
            "do not rewrite the report body.",
            "",
        ]
        for order, (_index, block, issues) in enumerate(broken, start=1):
            parts += [
                f"### Diagram {order}",
                "",
                "What the renderer reported:",
                format_issues(issues),
                "",
                "Original:",
                "```mermaid",
                block["code"],
                "```",
                "",
            ]
        parts += [
            "---",
            "",
            f"Output the {len(broken)} fixed diagrams **in the same order**, each as its own ```mermaid code "
            "block. Add no other explanation.",
            "",
            "Rules:",
            '- Wrap a label in double quotes if it has parentheses, quotes or special characters: `A["Payment (PG)"]`',
            "- `end` is a reserved word. Do not use it as a node name (`END` is fine).",
            "- Always close a `subgraph` with `end`.",
            "- The first line must declare the diagram type, such as `graph TD`.",
            "- **Do not change the meaning.** Keep the nodes and relations; fix only the syntax.",
            "- Keep the label text in its original language.",
        ]
        if attempt > 1:
            parts.append(
                f"- This is attempt {attempt}. Earlier fixes failed for the same reason, so wrap every "
                f"doubtful label in double quotes."
            )

        content, _ = await self.ctx.llm_caller.call_agent(
            fixer,
            [{"role": "user", "content": "\n".join(parts)}],
            custom_instructions,
            session_id=state.session_id,
            mcp=self.ctx.mcp_for(state),
            tool_gate=self.ctx.gate_for(state),
        )
        return [b["code"] for b in find_mermaid_blocks(content or "")]

    @staticmethod
    def splice_blocks(
        text: str,
        broken: List[Tuple[int, Dict[str, Any], List[Any]]],
        replacements: List[str],
    ) -> str:
        """수정된 다이어그램을 원문의 본래 위치에 치환하여 삽입합니다."""
        pairs = list(zip(broken, replacements))
        for (_index, block, _issues), fixed in sorted(pairs, key=lambda x: -x[0][1]["start"]):
            text = text[:block["start"]] + fixed + text[block["end"]:]
        return text

    @staticmethod
    def turn_speeches(state: DebateState) -> List[DebateMessage]:
        """이번 턴의 전문가 발언 목록을 반환합니다. 사용자 입력, 오케스트레이터 메시지, 실패 안내 등은 제외합니다."""
        return [
            m for m in state.messages[state.turn_message_start:]
            if m.sender_key not in ("user", "orchestrator") and m.msg_type != "error" and turns.in_main_record(m)
        ]

    def debate_code_artifacts(self, state: DebateState, stamp: str) -> List[ArtifactItem]:
        """이번 턴의 전문가 발언에서 코드 블록 산출물을 추출합니다."""
        latest: Dict[str, Tuple[DebateMessage, List[Dict[str, str]]]] = {}
        for msg in self.turn_speeches(state):
            blocks = [
                b for b in extract_code_blocks(strip_reasoning_trace(msg.content))
                if b["language"] in CODE_LANGUAGES
            ]
            if blocks:
                latest[msg.sender_key] = (msg, blocks)

        artifacts: List[ArtifactItem] = []
        seen = set()
        for msg, blocks in latest.values():
            for block in blocks:
                key = block["code"].strip()
                if not key or key in seen:
                    continue
                seen.add(key)
                lang = "python" if block["language"] == "py" else block["language"]
                artifacts.append(ArtifactItem(
                    artifact_type="code",
                    title=f"{stamp} {lang} · {msg.sender_name} R{msg.round_number}".strip(),
                    content=block["code"],
                    language=lang,
                ))
                if len(artifacts) >= MAX_DEBATE_CODE_ARTIFACTS:
                    return artifacts
        return artifacts

    def synthesis_fallback_report(
        self, state: DebateState, failure_reason: str, synth_text: str
    ) -> str:
        """합성 응답이 비어 있거나 실패했을 때 대체 보고서를 생성합니다 (전문가별 최종 발언 취합)."""
        latest: Dict[str, DebateMessage] = {}
        for msg in self.turn_speeches(state):
            latest[msg.sender_key] = msg

        what = (
            "만들지 못했습니다 (LLM 연결 끊김)" if failure_reason == "LLM 연결 끊김"
            else f"비워 두었습니다 ({failure_reason})"
        )
        parts = [
            f"> ⚠️ **오케스트레이터가 이번 턴의 최종 결론을 {what}.**\n"
            f">\n"
            f"> 토론 기록은 그대로 남아 있습니다. 아래는 LLM 없이 모은 **전문가별 마지막 "
            f"발언**입니다. 이전 턴의 결론은 산출물 탭에 그대로 있습니다. 결론이 필요하면 "
            f"같은 대화에서 \"결론만 다시 정리해 줘\" 처럼 요청하세요."
        ]
        notice = (synth_text or "").strip()
        if notice and failure_reason == "LLM 연결 끊김":
            parts.append(notice)
        if latest:
            parts.append("## 전문가별 마지막 발언")
            for msg in latest.values():
                body = strip_reasoning_trace(msg.content).strip() or "(내용 없음)"
                parts.append(
                    f"### {msg.speaker_label} — Round {msg.round_number}\n\n{body}"
                )
        else:
            parts.append("_이번 턴에는 기록된 전문가 발언이 없습니다._")
        return "\n\n".join(parts) + "\n"

    def extract_artifacts_from_synthesis(
        self,
        session_id: str,
        synth_text: str,
        state: DebateState,
        synthesis_failed: bool = False,
        completed_at: Optional[datetime] = None,
        turn_started_at: Optional[datetime] = None,
        failure_reason: str = "LLM 연결 끊김",
    ) -> List[ArtifactItem]:
        """이 턴의 산출물: 최종 결론, 종합 다이어그램, 전문가 코드, 요약 JSON."""
        stamp = to_local(completed_at).strftime("%m-%d %H:%M") if completed_at else ""
        artifacts: List[ArtifactItem] = []

        if synthesis_failed:
            artifacts.append(ArtifactItem(
                artifact_type="markdown",
                title=f"{stamp} 합성 실패 ({failure_reason or 'LLM 연결 끊김'})".strip(),
                content=self.synthesis_fallback_report(state, failure_reason, synth_text),
                language="markdown",
            ))
        else:
            completed_line = report_completed_line(
                completed_at,
                turn_started_at,
                paused_seconds=state.paused_seconds,
                resumed_count=state.resumed_count,
            )
            report = (
                f"{synth_text.rstrip()}\n\n---\n\n{completed_line}\n" if completed_line else synth_text
            )
            artifacts.append(ArtifactItem(
                artifact_type="markdown",
                title=f"{stamp} 최종 결론".strip(),
                content=report,
                language="markdown",
            ))

        def diagram_item(title: str, raw_code: str, source: str) -> ArtifactItem:
            code = normalize_mermaid(raw_code)
            issues = lint_mermaid(code)
            if issues:
                logger.warning(
                    f"Diagram '{title}' from {source} still fails the syntax check: "
                    f"{[i.rule for i in issues]}"
                )
                title = f"⚠ {title}"
            return ArtifactItem(artifact_type="mermaid", title=title, content=code, language="mermaid")

        mermaid_idx = 1
        if not synthesis_failed:
            for block in extract_code_blocks(synth_text):
                if block["language"] != "mermaid":
                    continue
                artifacts.append(diagram_item(
                    f"{stamp} 종합 다이어그램" + (f" #{mermaid_idx}" if mermaid_idx > 1 else ""),
                    block["code"],
                    "the synthesis",
                ))
                mermaid_idx += 1

        if mermaid_idx == 1:
            for msg in reversed(state.messages[state.turn_message_start:]):
                if msg.msg_type == "error" or msg.sender_key == "user":
                    continue
                found = [b for b in extract_code_blocks(msg.content) if b["language"] == "mermaid"]
                if not found:
                    continue
                for block in found:
                    artifacts.append(diagram_item(
                        f"{stamp} 다이어그램 #{mermaid_idx} ({msg.sender_name} 제안)".strip(),
                        block["code"],
                        msg.sender_name,
                    ))
                    mermaid_idx += 1
                break

        artifacts.extend(self.debate_code_artifacts(state, stamp))

        # 4. 요약 JSON
        json_summary = {
            "session_id": session_id,
            "goal": state.user_prompt,
            "strategy": state.strategy,
            "total_rounds": state.current_round,
            "participating_agents": state.active_agent_keys,
            "failed_agents": list(state.failed_agent_keys),
            "fallback_agents": list(state.fallback_agent_keys),
            "synthesis_failed": synthesis_failed,
            "total_messages": len(state.messages),
            # 모든 에이전트가 정상 발언하고 조기 중단 없이 결론 합성에 도달했는지 여부. 결정 장부 기반의
            # 합의 판정(`turn_completed` 의 `consensus`)은 요약 생성 이후 최종 장부로 평가됩니다.
            "completed_cleanly": (
                not state.failed_agent_keys and not synthesis_failed and not state.stopped_early
            ),
        }
        if state.converged_round is not None:
            json_summary["converged_round"] = state.converged_round
        if state.budget_stopped:
            json_summary["budget_stopped"] = True
        if state.resumed_count:
            json_summary["resumed_count"] = state.resumed_count
            json_summary["paused_seconds"] = state.paused_seconds
            json_summary["interrupted"] = state.interrupted
        artifacts.append(ArtifactItem(
            artifact_type="json",
            title=f"{stamp} 토론 요약 (JSON)".strip(),
            content=json.dumps(json_summary, indent=2, ensure_ascii=False),
            language="json",
        ))

        return artifacts


# ------------------------------------------------- 합성 프롬프트 조각


def _in_transcript(msg: DebateMessage) -> bool:
    """합성 전사에 싣는 메시지: 오류가 아니고 본 토론의 기록 (서브 토론 안의 발언은 뺍니다)."""
    return msg.msg_type != "error" and turns.in_main_record(msg)


def _speech_renderer(placeholders: Dict[int, str]) -> Callable[[int, DebateMessage], str]:
    """전사의 메시지 하나를 `### 발언자:` 블록으로. 고정된 자리(`placeholders`)는 그 글로 바꿉니다."""

    def render(index: int, msg: DebateMessage) -> str:
        prefix = "### [User]" if msg.sender_key == "user" else f"### {msg.speaker_label}"
        pinned = placeholders.get(index)
        if pinned:
            return f"{prefix}:\n{pinned}\n"
        if msg.sender_key == "user":
            return f"{prefix}:\n{msg.content}\n"
        # 발언자가 실행한 도구 및 직접 수신한 첨부 파일 정보 — 최종 결론 도출 시 발언자의 주장만으로 판단하지 않도록 보강합니다 (`observed`).
        return f"{prefix}:\n{observed.peer_view(msg, strip_reasoning_trace(msg.content))}\n"

    return render


def _summary_and_start(
    state: DebateState,
    model: str,
    record_text: str,
    budget: int,
    render: Callable[[int, DebateMessage], str],
) -> Tuple[str, int]:
    """(실을 요약, 전사를 시작할 메시지 번호). 전사 전체가 예산에 들면 요약 없이 처음부터 싣습니다."""
    summary = memory.summary_block(state)
    if not summary:
        return "", 0
    full_cost = sum(
        memory.text_tokens(model, render(i, m))
        for i, m in enumerate(state.messages) if _in_transcript(m)
    )
    if full_cost + memory.text_tokens(model, record_text) > budget:
        return summary, state.summary_through
    return "", 0


def _newest_that_fit(
    usable: List[Tuple[int, DebateMessage]],
    render: Callable[[int, DebateMessage], str],
    model: str,
    budget: int,
) -> Tuple[List[str], int]:
    """최근 발언부터 거꾸로 예산에 드는 만큼 담습니다. (담은 블록, 버린 수). 최소 하나는 담습니다."""
    kept_rev: List[str] = []
    for index, msg in reversed(usable):
        block = render(index, msg)
        probe = [{"role": "user", "content": "\n".join([block] + kept_rev)}]
        if kept_rev and budget > 0 and estimate_tokens(model, probe) > budget:
            return kept_rev, len(usable) - len(kept_rev)
        kept_rev.insert(0, block)
    return kept_rev, 0


def _early_stop_note(state: DebateState) -> str:
    """예정보다 일찍 끝난 까닭(끊김·예산·정지·완료 검증·정체 차단·안전 상한) 또는 수렴해 건너뛴 라운드."""
    completion_note = completion_gate.synthesis_completion_note(state)
    if completion_note:
        return completion_note
    if state.stopped_early:
        if state.interrupted:
            why = (
                "The server restarted and cut the debate short, and the user chose to conclude from the "
                "discussion so far"
            )
        elif state.budget_stopped:
            why = "This turn's token budget ran out, so the debate ended before the planned rounds"
        else:
            why = "The user stopped the debate before the planned rounds"
        return (
            f"\n[Caution] {why} "
            f"(progress: round {state.current_round}/{state.max_rounds}). Do not guess what the remaining "
            f"rounds would have said. Conclude from the discussion so far only, and state in the report "
            f"which issues were not yet reviewed.\n"
        )
    if state.converged_round is not None:
        return (
            f"\n[Note] The decision ledger converged in Round {state.converged_round} (no open issues, no new "
            f"decisions), so the remaining rounds were skipped (progress: round "
            f"{state.current_round}/{state.max_rounds}). This is mutual agreement, not an unfinished stop; "
            f"write the final conclusion accordingly.\n"
        )
    return ""


def _missing_note(state: DebateState) -> str:
    """LLM 연결 실패로 발언하지 못한 에이전트. 없으면 빈 문자열."""
    if not state.failed_agent_keys:
        return ""
    return (
        f"\n[Caution] These agents could not speak in this debate because their LLM connection failed: "
        f"{', '.join(state.failed_agent_keys)}. Do not guess their views; state in the report that they are "
        f"missing.\n"
    )


def _completion_note(state: DebateState) -> str:
    """승인된 계획의 태스크별 기록 (이번 턴에 누가 몇 번 말했는지). 계획 태스크가 없으면 빈 문자열."""
    if not state.plan_tasks:
        return ""
    speeches: Dict[str, int] = {}
    for m in state.messages[state.turn_message_start:]:
        if turns.kind_of(m) == turns.KIND_SPEECH and m.msg_type != "error":
            speeches[m.sender_key] = speeches.get(m.sender_key, 0) + 1
    return "\n" + plan_gate.completion_block(
        state.plan_tasks, speeches, state.failed_agent_keys
    ) + "\n"


def _synthesis_request(state: DebateState, record_text: str, summary: str, transcript: str) -> str:
    """합성 프롬프트 본문: 목표 → 고정 기록·요약 → 전사 → 주의 문구 → 쓸 것과 하지 말 것."""
    completion = _completion_note(state)
    pinned = "".join(f"{part}\n\n" for part in (record_text, summary) if part)
    return (
        f"[User Goal]: {state.user_prompt}\n\n"
        f"{pinned}"
        f"[Full Multi-Agent Debate Transcript]:\n{transcript}\n"
        f"{_early_stop_note(state)}"
        f"{_missing_note(state)}"
        f"{completion}\n"
        f"As the lead orchestrator, synthesize the debate into the final consensus report. "
        f"This report covers **the conclusion and the overall diagram only**.\n"
        f"Write only these {'three' if completion else 'two'} things:\n"
        f"1. **Final consensus conclusion** — the decisions and their grounds, the alternatives not adopted "
        f"and why, and the remaining issues and risks\n"
        f"2. **One overall Mermaid diagram** (a ```mermaid block. When a node label has parentheses, always "
        f'wrap it in double quotes, like A["Payment service (Payment)"])\n'
        + (f"3. {plan_gate.COMPLETION_INSTRUCTION}\n" if completion else "") +
        "\n"
        "[Do not] Do not rewrite or paste source code. The code is already in the specialists' speeches and "
        "the workspace files, and the artifacts tab collects it from the speeches separately. Where code is "
        "needed, point to it only by file path, module or function name.\n\n"
        f"{REPLY_IN_USER_LANGUAGE}\n\n"
        f"{memory.CITE_INSTRUCTION}"
    )
