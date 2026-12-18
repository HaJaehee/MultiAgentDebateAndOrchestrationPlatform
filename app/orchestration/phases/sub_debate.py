"""서브 토론 (Sub-debate) 실행 단계: 특정 쟁점을 두 전문가 에이전트가 집중 토론하고 결론만 본 토론에 합류시킵니다 (ADR-034).

단일 질의응답 형태인 동료 자문(`peers__consult_agent`)과 달리, 상충하는 두 전문 분야 간의 심층 조율이 필요할 때 독립된 서브 세션을 동적으로 생성합니다.

* **트리거 시점**: 라운드(그래프 전략에서는 스텝) 경계에서 결정 장부에 미해결 쟁점이 감지된 경우에만 오케스트레이터가 개시합니다.
  세션 설정(`sessions.sub_debates`)에 의해 활성화되며, 턴당 최대 `MAX_SUB_DEBATES_PER_TURN` 회로 제한됩니다.
* **진행 방식**: 두 전문가가 지정된 라운드(`sessions.sub_debate_rounds`) 동안 교차 발언 후 오케스트레이터가 최종 결론을 도출합니다.
  무한 확장을 방지하기 위해 중첩 서브 토론 및 동료 자문 호출은 제한됩니다.
* **결론 합류**: 중간 발언들은 맥락 오염 방지를 위해 본 토론 프롬프트에서 격리되며, 오케스트레이터의 최종 결론만 본 토론 프롬프트와 결정 장부에 즉시 반영됩니다.
* **상태 복원**: 세션 중단 시에도 기록된 진행 스냅샷을 기반으로 중단 지점부터 투명하게 재개(Resume)됩니다.

사용자 정지 요청 시 결론을 생성하지 않고 안전하게 중단하며, 미해결 쟁점은 장부에 보존됩니다.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from app.agents.base import Agent
from app.agents.llm.types import LLMUnavailableError
from app.agents.llm.reasoning import strip_reasoning_trace
from app.config import DEFAULT_PEER_TOOL_ITERATIONS
from app.common.names import PEERS_TOOL_PREFIX
from app.common.events import EventType
from app.orchestration.memory import context_memory as memory
from app.orchestration.memory import ledger_history
from app.orchestration import observed, turns
from app.orchestration.phases.base import PhaseExecutor
from app.orchestration.prompt_language import REPLY_IN_USER_LANGUAGE
from app.orchestration.phases.routing import parse_sub_debate
from app.orchestration.state import DebateMessage, DebateState
from app.orchestration.strategies import specialists_of

if TYPE_CHECKING:
    from app.orchestration.turn_setup import TurnScope, TurnSetup

logger = logging.getLogger(__name__)

# 서브 토론 한 라운드는 두 전문가가 한 번씩 말하는 것입니다. 라운드 수는 본 토론의 `max_rounds` 와 별개인 대화
# 설정이고(`sessions.sub_debate_rounds`), 서브 토론이 몇 라운드를 돌든 본 토론의 라운드를 쓰지 않습니다.
SPEECHES_PER_ROUND = 2
MAX_SUB_DEBATES_PER_TURN = 2
SUB_DEBATE_TOOL_ITERATIONS = DEFAULT_PEER_TOOL_ITERATIONS
SUB_DEBATE_PROMPT_MARKER = "[Sub-debate decision]"
SUB_DEBATE_CONCLUSION_MARKER = "[Write the sub-debate conclusion]"
# 쟁점이 나온 직전 논의로 함께 주는 발언 수와 한 발언의 길이.
RECENT_SPEECHES = 6
RECENT_CHARS = 600


def issue_heading(issue: str, issue_no: Optional[int]) -> str:
    """서브 토론 안내 및 결론 헤더에 표시할 쟁점 텍스트를 반환합니다. 고정 번호가 있으면 `I-3 · 쟁점` 형식입니다 (ADR-051)."""
    return f"{ledger_history.issue_label(issue_no)} · {issue}" if issue_no else issue


class SubDebateRunner(PhaseExecutor):
    """라운드·단계 경계에서 서브 토론을 열지 정하고, 열었으면 결론까지 돌립니다."""

    async def run_if_needed(
        self,
        scope: "TurnScope",
        boundary: int,
        *,
        redo: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> None:
        """`boundary` 경계의 서브 토론. 이미 닫혔으면 아무것도 하지 않고, 끊겼으면 이어 갑니다."""
        state, setup = scope.state, scope.setup
        if not setup.sub_debates:
            return
        record = turns.sub_debate_at(state.messages[state.turn_message_start:], boundary)
        if record is None:
            record = await self.open_if_needed(scope, boundary)
        if record is None or record.concluded:
            return
        await self.run(scope, boundary, record, redo=redo)

    async def open_if_needed(
        self,
        scope: "TurnScope",
        boundary: int,
    ) -> Optional[turns.SubDebateRecord]:
        """열 이유가 있으면 오케스트레이터에게 묻고, 연다고 하면 기록합니다. 안 열면 None."""
        db, state, setup, control, on_event = scope.db, scope.state, scope.setup, scope.control, scope.on_event
        if control is not None and control.stop_requested:
            return None
        candidates = specialists_of(setup.active_agents)
        turn_messages = state.messages[state.turn_message_start:]
        if (
            len(candidates) < 2
            or turns.count_kind(turn_messages, turns.KIND_SUBDEBATE_OPEN) >= MAX_SUB_DEBATES_PER_TURN
            or not memory.open_issue_count(state.decision_ledger)
            or self.budget_spent(state, setup)
        ):
            return None

        decision_caller = getattr(self.ctx.llm_caller, "decision_caller", None)
        try:
            if setup.orchestrator.decision_llm.enabled and decision_caller is not None:
                selector = self.conversation.tool_less(setup.orchestrator)
                issues = memory.ledger_items(state.decision_ledger, "미해결 쟁점") or []
                state_parts = [
                    f"[Goal]\n{state.user_prompt}",
                    self.conversation.routing_record(state, selector).strip(),
                    "[Open issues]\n" + "\n".join(f"- {item}" for item in issues),
                    f"[Discussion so far]\n{self.recent_record(state, numbered=True)}",
                ]
                if state.decision_ledger:
                    state_parts.append(f"[Decision ledger]\n{state.decision_ledger}")
                decision = await decision_caller.evaluate_sub_debate(
                    setup.orchestrator,
                    "\n\n".join(part for part in state_parts if part),
                    issues,
                    candidates,
                )
            else:
                content = await self.ask_orchestrator(state, setup, candidates)
                decision = parse_sub_debate(
                    content, candidates, open_issues=dict(ledger_history.tagged_open_issues(state.decision_ledger)),
                )
        except LLMUnavailableError as exc:
            # 묻지 못하면 그냥 다음 라운드로 갑니다. 토론의 필수 단계가 아닙니다.
            logger.warning(f"Could not ask whether to open a sub-debate: {exc}")
            return None
        if decision is None:
            return None
        pair, issue, reason, issue_no = decision

        await self.recorder.record_note(
            db=db,
            state=state,
            on_event=on_event,
            agent=setup.orchestrator,
            round_number=boundary,
            msg_type="orchestrator",
            content=(
                f"[서브 토론] **쟁점:** {issue_heading(issue, issue_no)}\n\n"
                f"{pair[0].name} ↔ {pair[1].name} · 최대 {setup.sub_debate_rounds}라운드 주고받은 뒤 "
                f"오케스트레이터가 결론을 씁니다."
                + (f"\n\n{reason}" if reason else "")
            ),
            kind=turns.KIND_SUBDEBATE_OPEN,
            data={"issue": issue, "issue_no": issue_no, "agents": [a.key for a in pair]},
        )
        return turns.SubDebateRecord(issue=issue, agents=[a.key for a in pair], issue_no=issue_no)

    async def ask_orchestrator(
        self, state: DebateState, setup: "TurnSetup", candidates: List[Agent],
    ) -> str:
        """도구 없는 오케스트레이터에게 서브 토론을 열지 묻습니다."""
        selector = self.conversation.tool_less(setup.orchestrator)
        issues = memory.ledger_items(state.decision_ledger, "미해결 쟁점") or []
        return await self.ask_tool_less(selector, (
            f"{SUB_DEBATE_PROMPT_MARKER} The decision ledger has open issues. Decide whether to move on to the "
            f"next turn as is, or to pair two specialists separately to settle one issue.\n\n"
            f"[Goal]\n{state.user_prompt}\n\n"
            + self.conversation.routing_record(state, selector) +
            "[Open issues]\n" + "\n".join(f"- {item}" for item in issues) + "\n\n"
            f"[Discussion so far]\n{self.recent_record(state, numbered=True)}\n\n"
            f"[Specialists you can call]\n{self.roster(candidates, state, with_keys=True)}\n\n"
            "Open one only when there is **one concrete issue** on which two specialists really clash, or which "
            "needs two fields looked at together. Do not open one for something the next turn will cover anyway, "
            "something one person can answer alone, or something only the user can settle. If unsure, do not "
            f"open one. {REPLY_IN_USER_LANGUAGE}\n\n"
            "Answer only in this JSON format. `issue_id` is the issue's number above (shaped like `I-3`); leave it "
            "out if the issue has no number:\n"
            '{"open": true, "issue_id": "I-3", "issue": "the issue in one sentence", "agents": ["agent_key", "agent_key"], '
            '"reason": "why you opened it, in one or two sentences"} or {"open": false}'
        ), state, setup.custom_instructions)

    async def run(
        self,
        scope: "TurnScope",
        boundary: int,
        record: turns.SubDebateRecord,
        *,
        redo: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> None:
        """남은 발언을 돌리고 결론을 씁니다. 한 사람이 응답하지 못하거나 예산을 다 쓰면 거기까지로 결론을 냅니다."""
        db, state, setup, control, on_event = scope.db, scope.state, scope.setup, scope.control, scope.on_event
        redo = redo if redo is not None else {}
        by_key = {a.key: a for a in setup.active_agents}
        pair = [by_key[key] for key in record.agents if key in by_key]
        exchange: List[DebateMessage] = list(record.speeches)
        failed = any(m.msg_type == "error" for m in exchange)

        if len(pair) == 2 and not failed:
            total = setup.sub_debate_rounds * SPEECHES_PER_ROUND
            for index in range(len(exchange), total):
                # 라운드 수를 늘릴 수 있으니 열 때 한 번 보는 것으로는 모자랍니다.
                if index % SPEECHES_PER_ROUND == 0 and self.budget_spent(state, setup):
                    break
                await self.recorder.apply_interjections(
                    db=db, state=state, control=control, round_number=boundary, on_event=on_event,
                )
                if control is not None and control.stop_requested:
                    return
                speaker, other = pair[index % 2], pair[(index + 1) % 2]
                state.current_speaker = speaker.name
                if on_event:
                    await on_event({
                        "type": EventType.STATUS_CHANGED,
                        "status": "debating",
                        "speaker": f"{speaker.name} (서브 토론)",
                        "round": boundary,
                    })
                instruction = self.speech_instruction(
                    speaker, other, issue_heading(record.issue, record.issue_no), index, total,
                )
                if speaker.key in redo:
                    instruction = f"{turns.resume_notice(redo.pop(speaker.key))}\n\n{instruction}"
                message = await self.speech.speak(
                    db=db,
                    state=state,
                    agent=self.narrowed(speaker),
                    prompt_messages=self.speech_prompt(state, speaker, exchange, instruction),
                    custom_instructions=setup.custom_instructions,
                    round_number=boundary,
                    msg_type="agent",
                    on_event=on_event,
                    control=control,
                    kind=turns.KIND_SUBDEBATE_SPEECH,
                )
                exchange.append(message)
                if message.msg_type == "error":
                    break

        if control is not None and control.stop_requested:
            return
        await self.conclude(scope, boundary, record.issue, exchange, issue_no=record.issue_no)

    @staticmethod
    def budget_spent(state: DebateState, setup: "TurnSetup") -> bool:
        return bool(setup.token_budget and state.usage.total_tokens >= setup.token_budget)

    @staticmethod
    def narrowed(agent: Agent) -> Agent:
        """서브 토론에서 쓸 사본. 도구 상한을 줄이고 자문을 뺍니다 — 여기서 다시 가지를 치지 않습니다."""
        return agent.model_copy(update={
            "max_tool_iterations": min(agent.max_tool_iterations, SUB_DEBATE_TOOL_ITERATIONS),
            "allowed_mcp_servers": [s for s in (agent.allowed_mcp_servers or []) if s != PEERS_TOOL_PREFIX],
            "allow_peer_consultation": False,
        })

    @staticmethod
    def speech_instruction(speaker: Agent, other: Agent, issue: str, index: int, total: int) -> str:
        head = (
            f"[서브 토론 {index + 1}/{total}] 오케스트레이터가 이 쟁점을 따로 떼어 당신과 "
            f"{other.name}({other.role}) 두 사람에게 맡겼습니다. 다른 전문가는 이 대화를 읽지 않고 "
            f"오케스트레이터의 결론만 읽습니다.\n쟁점: {issue}\n\n"
        )
        if index == 0:
            body = "쟁점에 대한 당신의 입장과 근거를 먼저 밝히세요."
        elif index == total - 1:
            body = "직전 발언에 답하고, 합의된 것과 남은 이견을 구분해 마무리하세요."
        else:
            body = (
                "직전 발언의 근거를 당신의 전문 영역에서 검증하세요. 동의하면 어디까지인지, 반대하면 막연한 "
                "우려 대신 재현 가능한 반례나 근거를 대세요. 이미 합의한 것은 되풀이하지 마세요."
            )
        return (
            head + body + " 쟁점 밖의 일은 다루지 말고, 도구는 쟁점을 검증하는 데 꼭 필요할 때만 쓰세요.\n\n"
            + memory.CITE_INSTRUCTION
        )

    def speech_prompt(
        self, state: DebateState, speaker: Agent, exchange: List[DebateMessage], instruction: str,
    ) -> List[Dict[str, Any]]:
        """서브 토론 발언의 맥락: 목표, 직전 논의의 요지, 이 서브 토론에서 오간 말, 이번 지시."""
        budget = self.conversation.speech_budget(speaker, state)
        record = memory.build_user_record(
            state, model=speaker.model, token_cap=int(budget * memory.USER_RECORD_SHARE)
        )
        plan_pin = memory.build_plan_pin(
            state, model=speaker.model, token_cap=int(budget * memory.PLAN_PIN_SHARE)
        )
        head = [f"[User Goal / Current Request]:\n{state.user_prompt}"]
        head += [part for part in (record.text, plan_pin) if part]
        context: List[Dict[str, Any]] = [{"role": "user", "content": "\n\n".join(head)}]

        recent = [
            f"{m.speaker_label}: {self.conversation.snippet(m, RECENT_CHARS)}"
            for m in state.messages[state.turn_message_start:]
            if m.msg_type != "error" and m.sender_key != "user" and turns.in_main_record(m)
            and turns.kind_of(m) != turns.KIND_PLAN
        ][-RECENT_SPEECHES:]
        if recent:
            context.append({"role": "user", "content": "[직전 논의]\n" + "\n\n".join(recent)})

        for message in exchange:
            if message.msg_type == "error":
                continue
            own = message.sender_key == speaker.key
            body = strip_reasoning_trace(message.content)
            context.append({
                "role": "assistant" if own else "user",
                # 상대 발언자가 실행한 도구 및 직접 수신한 첨부 파일 정보를 함께 전달합니다 (`observed`).
                "content": f"[{message.speaker_label}]:\n{body if own else observed.peer_view(message, body)}",
            })
        context.append({"role": "user", "content": instruction})
        return context

    async def conclude(
        self,
        scope: "TurnScope",
        boundary: int,
        issue: str,
        exchange: List[DebateMessage],
        *,
        issue_no: Optional[int] = None,
    ) -> None:
        """오케스트레이터가 서브 토론 결론을 작성하고 결정 장부에 반영합니다. 전문가 응답이 없으면 결론 없이 종료합니다."""
        db, state, setup, control, on_event = scope.db, scope.state, scope.setup, scope.control, scope.on_event
        heading = issue_heading(issue, issue_no)
        spoken = [m for m in exchange if m.msg_type != "error"]
        if not spoken:
            await self.recorder.record_note(
                db=db,
                state=state,
                on_event=on_event,
                agent=setup.orchestrator,
                round_number=boundary,
                msg_type="error",
                content=f"[서브 토론] 두 전문가의 응답을 받지 못해 결론 없이 닫습니다. 쟁점은 그대로 남습니다: {heading}",
                kind=turns.KIND_SUBDEBATE_CONCLUSION,
            )
            return

        judge = self.conversation.tool_less(setup.orchestrator)
        state.current_speaker = judge.name
        if on_event:
            await on_event({
                "type": EventType.STATUS_CHANGED,
                "status": "debating",
                "speaker": f"{judge.name} (서브 토론 결론)",
                "round": boundary,
            })
        record = memory.build_user_record(
            state, model=judge.model, token_cap=int(self.conversation.speech_budget(judge, state) * memory.ROUTING_RECORD_SHARE)
        )
        body = "\n\n".join(
            f"[{m.speaker_label}]:\n"
            f"{observed.peer_view(m, memory.reference_code_blocks(strip_reasoning_trace(m.content), m.tool_calls))}"
            for m in spoken
        )
        prompt = [{"role": "user", "content": (
            f"{SUB_DEBATE_CONCLUSION_MARKER} Two specialists handled one issue separately. The other "
            f"specialists will not read this exchange, only the conclusion you write now.\n\n"
            f"[Goal]\n{state.user_prompt}\n\n"
            + (f"{record.text}\n\n" if record.text else "")
            + f"[Issue]\n{heading}\n\n[What the two specialists said]\n{body}\n\n"
            "As the lead orchestrator, close this issue:\n"
            "1. What was agreed\n"
            "2. Remaining disagreements and your verdict (or why it cannot be judged yet)\n"
            "3. What the other specialists must take into account\n\n"
            "Keep it within 10 lines. Do not invent the share of a side that did not speak or failed. "
            f"{REPLY_IN_USER_LANGUAGE}"
        )}]

        async def _label(text: str) -> str:
            return f"[서브 토론 결론 · {heading}]\n\n{text.strip()}"

        message = await self.speech.speak(
            db=db,
            state=state,
            agent=judge,
            prompt_messages=prompt,
            custom_instructions=setup.custom_instructions,
            round_number=boundary,
            msg_type="orchestrator",
            on_event=on_event,
            control=control,
            post_process=_label,
            kind=turns.KIND_SUBDEBATE_CONCLUSION,
        )
        if message.msg_type != "error":
            await self.conversation.update_ledger(
                db=db, state=state, orchestrator=setup.orchestrator, on_event=on_event,
                reason=f"서브 토론 {boundary}", kind=ledger_history.KIND_SUBDEBATE,
            )
