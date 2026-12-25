"""도구 루프: 한 발언 안에서 LLM 을 부르고, 도구를 실행하고, 관측을 되돌려 다시 부릅니다.

`ToolLoopMixin` 은 `LLMCaller`(app/agents/llm/caller.py) 의 일부입니다. 한 판 호출(`_complete_once`)과 도구 실행
(`llm_tool_calls`), 응답 되살리기·마무리(`llm_recovery`)는 그쪽 것을 씁니다. 판마다 들고 다니는 상태와 끊긴 발언을
이어 가는 초안의 형식은 `loop_state`, 도구를 부른 판은 `loop_tools.ToolRoundMixin` 입니다.
"""

import asyncio
import logging
from typing import Any, Dict, List, Optional, Tuple

from app.agents.llm import usage as llm_usage
from app.agents.base import Agent
from app.agents.llm.connection import REJECTED, classify
from app.agents.consultation import current_consultation_scope
from app.agents.llm.budget import (
    BUDGET_EXTENDED_INSTRUCTION,
    completion_budget_report,
    message_text,
    tool_budget_notice,
)
from app.agents.llm.context import (
    context_budget,
    context_pressure_notice,
    effective_max_tokens,
    estimate_tokens,
    fit_tool_loop_context,
    max_tokens_label,
)
from app.agents.llm.recovery import (
    LEAKED_TOOL_CALL_FOOTER,
    LEAKED_TOOL_CALL_PLACEHOLDER,
    MAX_LEAKED_TOOL_CALL_RETRIES,
    find_leaked_tool_call,
    leaked_tool_call_notice,
    salvage_leaked_tool_calls,
)
from app.agents.llm.types import BudgetArbiter, ContextArbiter, SpeechOptions
from app.agents.media import has_attachments, replace_attachments
from app.agents.llm.tool_compaction import compact_loop_messages, reclaimable_tokens
from app.agents.llm.loop_state import ToolLoop, close_cut_speech
from app.agents.llm.tool_loading import ToolShelf

logger = logging.getLogger(__name__)


# 모델이 첨부가 든 요청을 거절했을 때 발언 앞에 남기는 글. 화면과 기록과 다음 발언자가 함께 읽습니다.
ATTACHMENTS_REJECTED_NOTICE = (
    "> ⚠️ **첨부 전달 실패** — 모델이 첨부가 든 요청을 받지 않아 내용 없이 진행합니다: {names}\n"
    "> (원인: `{reason}`)"
)


CONTEXT_WIDENED_INSTRUCTION = (
    "[컨텍스트 확장] 유저가 이 발언의 컨텍스트 한도를 {extra:,} 토큰 늘려 "
    "총 {window:,} 토큰이 되었습니다. 앞선 기록이 생략되지 않고 그대로 남았습니다."
)


class _SalvagedMessage:
    """본문에서 되살린 호출을 단 응답. 본문은 표식을 뺀 글이고, 나머지는 원래 응답을 따릅니다.

    `_assistant_turn` 이 이것을 대화에 되돌려 넣습니다. 원래 응답을 그대로 넣으면 호출 표식이
    본문에 남아, 다음 판의 모델이 그것을 보고 또 본문에 표식을 씁니다.
    """

    def __init__(self, message: Any, content: str, tool_calls: List[Dict[str, Any]]) -> None:
        self._message = message
        self.content = content or None
        self.tool_calls = tool_calls

    def __getattr__(self, name: str) -> Any:
        return getattr(self._message, name)

    def model_dump(self) -> Dict[str, Any]:
        original = self._message
        turn = original.model_dump() if hasattr(original, "model_dump") else dict(original or {})
        turn.update({"role": "assistant", "content": self.content, "tool_calls": self.tool_calls})
        return turn


class ToolLoopMixin:
    """도구 루프. `LLMCaller` 의 일부입니다."""

    async def _run_litellm_loop(
        self,
        agent: Agent,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        options: SpeechOptions = SpeechOptions(),
        *,
        max_tool_iterations: Optional[int] = None,
        turn_anchor: str = "",
        shelf: Optional[ToolShelf] = None,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """도구 루프. 상한은 두 겹의 안전장치와 함께 돕니다.

        1. **미리 고지** — 매 판이 시작되기 전에 남은 호출 횟수를 에이전트에게
           알립니다. 한계에 가까워질수록 촘촘해집니다 (`tool_budget_notice`).
           남은 예산을 알아야 모델이 결론을 쓸 자리를 스스로 남겨 둡니다.
        2. **소진해도 버리지 않음** — 다 쓰면 `options.budget_arbiter` 로 사람에게 상한
           확장을 묻고, 확장을 받으면 이어서 돕니다. 못 받으면 도구를 떼고
           "지금까지 얻은 것으로 즉시 결론을 내라" 고 한 판 더 부릅니다. 어느
           쪽이든 그때까지의 발언과 도구 기록은 그대로 살아남습니다.

        컨텍스트 창도 같은 두 겹으로 지킵니다. 매 판 직전에 `fit_tool_loop_context`
        로 창 안에 맞추고(짝 단위로 덜어냅니다 — 고아 `tool` 메시지는 400 입니다),
        사용률이 띠를 넘으면 `context_pressure_notice` 로 알립니다. 기록을 실제로
        컨텍스트 한도 초과 시 절삭에 앞서 오래된 대용량 파일 읽기 결과를 먼저 압축합니다 (`compact_loop_messages`).
        동일한 인자로 재호출 가능한 파일 읽기 관측을 스텁으로 대체하여 불필요한 맥락 손실을 최소화합니다.

        한 판은 이 순서입니다: 창에 맞추기(`_fit_loop_context`) → 한도 안내(`_announce_loop_limits`) →
        LLM 한 판 → 도구 호출이 없으면 답으로 마무리(`_settle_answer`), 있으면 도구 실행
        (`_run_tool_round`). 상한에 닿으면 확장을 묻고(`_extend_tool_budget`), 못 받으면 도구 없이 마무리합니다.
        """
        # 피자문 발언은 자문 요청 발언이 전달한 텍스트를 기반으로 시작됩니다. 해당 텍스트에 외부 내용이 포함되어 있을 수 있으므로
        # 오염 상태를 승계합니다. 이를 차단하지 않으면 오염된 발언이 도구 권한을 가진 동료에게 코드 실행을 위임하여 우회할 수 있습니다.
        consulting = current_consultation_scope()
        loop = ToolLoop(
            agent=agent, tools=tools, on_chunk=options.on_chunk, on_tool_call=options.on_tool_call,
            on_tool_start=options.on_tool_start,
            on_context_trim=options.on_context_trim, session_id=options.session_id, mcp=options.mcp,
            tool_gate=options.tool_gate, checkpoint=options.checkpoint, turn_anchor=turn_anchor, shelf=shelf,
            messages=list(messages), limit=max_tool_iterations or agent.max_tool_iterations,
            window=agent.max_context_window,
            tainted_by=list(consulting.tainted_by) if consulting is not None else [],
        )

        # 끊긴 발언을 이어 가면 판 단위로 남긴 상태에서 시작합니다 (ADR-025). 끊긴 순간 실행 중이던
        # 도구에는 "결과 모름" 을 채우고, 이어진다는 사실을 모델에게 알립니다.
        if options.resume_state is not None:
            loop.restore(options.resume_state)
            self._append_budget_notice(loop.messages, await close_cut_speech(loop, options.resume_state))

        # 유저가 지정한 스킬을 첫 판 전에 불러 둡니다. 이어 가는 발언은 이미 들어 있습니다.
        if options.resume_state is None and options.preload_skills:
            if await self._preload_skills(
                agent, options.preload_skills, loop.messages, loop.tool_logs, tools,
                on_tool_call=options.on_tool_call, on_tool_start=options.on_tool_start,
                session_id=options.session_id, mcp=options.mcp,
            ):
                await self._save_loop_progress(loop)

        while True:
            while loop.used < loop.limit:
                wrapped = await self._fit_loop_context(loop, options.context_arbiter)
                if wrapped is not None:
                    return wrapped
                self._announce_loop_limits(loop)

                try:
                    message, finish_reason = await self._complete_once(
                        agent, loop.messages, loop.tools, options.on_chunk
                    )
                except Exception as exc:
                    if await self._drop_rejected_attachments(loop, exc):
                        continue
                    raise
                loop.used += 1

                segment = self._compose_content(agent, message)
                if segment.strip():
                    loop.segments.append(segment.strip())

                tool_calls = getattr(message, "tool_calls", None)
                if not tool_calls and loop.tools:
                    salvaged = self._salvage_leaked_calls(loop, message, segment)
                    if salvaged is not None:
                        message, tool_calls = salvaged
                if not tool_calls:
                    answer = await self._settle_answer(loop, message, finish_reason, segment)
                    if answer is None:
                        continue                    # 새어 나온 도구 호출 — 다시 부릅니다
                    return answer
                await self._run_tool_round(loop, message, tool_calls, finish_reason)

            if not await self._extend_tool_budget(loop, options.budget_arbiter):
                return await self._wrap_up_without_tools(
                    agent, loop.messages, loop.segments, loop.tool_logs, loop.limit, options.on_chunk, tools=loop.tools
                )

    async def _save_loop_progress(self, loop: ToolLoop) -> None:
        """지금까지를 이어 갈 수 있게 넘깁니다. 넘기다 실패해도 발언은 계속됩니다."""
        if loop.checkpoint is None:
            return
        try:
            await loop.checkpoint(loop.snapshot())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Could not save the progress of {loop.agent.name}'s speech: {exc}")

    async def _drop_rejected_attachments(self, loop: ToolLoop, exc: Exception) -> bool:
        """모델이 첨부가 든 요청을 거절했으면 첨부를 안내 글로 바꿉니다. 다시 부를 수 있게 됐으면 True.

        체크박스는 사람이 고르고 어떤 모델이 무엇을 받는지는 Provider 마다 다릅니다 (Anthropic 은 음성을,
        많은 모델이 동영상을 받지 않습니다). 첫 판이 거절되면 그 발언 전체를 잃고, 대화가 시작되면 모달은
        고정되므로 사람이 바로 고칠 수도 없습니다. 그래서 글로 이어 갑니다. 모델에게는 받지 못했다고 적고,
        사람에게는 발언 앞의 경고로 알립니다.
        """
        if not has_attachments(loop.messages) or classify(exc) != REJECTED:
            return False
        names = replace_attachments(loop.messages, "모델이 이 형식의 첨부를 받지 않습니다.")
        reason = f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}"
        logger.warning(f"{loop.agent.name} ({loop.agent.model}) rejected attachments {names}: {reason}")
        notice = ATTACHMENTS_REJECTED_NOTICE.format(names=", ".join(names), reason=reason[:300])
        loop.segments.append(notice)
        if loop.on_chunk:
            await self.emit_chunk(loop.on_chunk, f"{notice}\n\n")
        await self._save_loop_progress(loop)
        return True

    # ------------------------------------------------------------ 판 앞: 창과 한도

    async def _fit_loop_context(
        self, loop: ToolLoop, context_arbiter: Optional[ContextArbiter]
    ) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
        """컨텍스트: 넘치면 짝 단위로 덜어내고, 버릴 것이 생기면 물어봅니다.

        사람이 "여기서 접으라" 고 답하면 도구 없이 마무리한 결과를 돌려줍니다. 그 밖에는 None.
        """
        agent = loop.agent
        self._compact_loop_outputs(loop)
        over = loop.over_budget()

        if over and context_arbiter is not None and not loop.context_asked:
            loop.context_asked = True
            answer = await self._ask_context(
                context_arbiter, agent, loop.window, loop.messages, len(loop.tool_logs), loop.tools
            )
            granted = int(answer.get("granted") or 0)
            if granted > 0:
                loop.window += granted
                logger.info(
                    f"Context window for {agent.name} widened by {granted} to {loop.window} "
                    f"by the user"
                )
                self._append_budget_notice(
                    loop.messages,
                    CONTEXT_WIDENED_INSTRUCTION.format(extra=granted, window=loop.window),
                )
                over = loop.over_budget()
            elif answer.get("wrap_up"):
                # 넓히지 않고 여기서 접겠다는 뜻입니다. 마무리 호출도 넘친
                # 메시지로 나가면 400 이므로 먼저 창 안에 맞춥니다.
                self._trim_loop_context(loop)
                return await self._wrap_up_without_tools(
                    agent, loop.messages, loop.segments, loop.tool_logs, loop.limit, loop.on_chunk,
                    tools=loop.tools,
                )

        if over:
            self._trim_loop_context(loop)
        return None

    @staticmethod
    def _compact_loop_outputs(loop: ToolLoop) -> None:
        """오래된 대용량 파일 읽기 관측 결과를 압축(Compaction)합니다. 컨텍스트 절삭 전에 선제 압축하여 맥락을 보존합니다."""
        loop.messages, compacted = compact_loop_messages(
            loop.agent.model, loop.messages, context_budget(loop.agent, loop.window, loop.tools),
        )
        if compacted:
            llm_usage.note_tool_context(compacted=compacted)
            logger.info(
                f"{loop.agent.name} compacted {compacted} stale file read(s): "
                f"context now ≈{estimate_tokens(loop.agent.model, loop.messages):,} tok"
            )

    @staticmethod
    def _trim_loop_context(loop: ToolLoop) -> None:
        loop.messages, dropped = fit_tool_loop_context(
            loop.agent, loop.messages, loop.window, loop.memory_search, tools=loop.tools,
            keep=loop.turn_anchor,
        )
        if dropped and loop.on_context_trim:
            loop.on_context_trim(dropped)

    def _announce_loop_limits(self, loop: ToolLoop) -> None:
        """남은 도구 호출 수와 컨텍스트 사용률을 판 앞에 알립니다 (도구가 있는 발언만)."""
        if not loop.tools:
            return
        agent = loop.agent
        notice = tool_budget_notice(
            remaining=loop.limit - loop.used, limit=loop.limit, used=loop.used, tool_calls=len(loop.tool_logs)
        )
        if notice:
            self._append_budget_notice(loop.messages, notice)

        used = estimate_tokens(agent.model, loop.messages)
        pressure = context_pressure_notice(
            used=used,
            budget=context_budget(agent, loop.window, loop.tools),
            announced=loop.announced_bands,
            memory_tool=loop.memory_write,
            tool_calls_left=loop.limit - loop.used,
            # 자리가 모자라면 지난 파일 읽기를 줄입니다 (ADR-040). 고지가 그 몫을 함께 알려야 모델이 일찍 멈추지 않습니다.
            reclaimable=lambda: reclaimable_tokens(agent.model, loop.messages, used),
        )
        if pressure:
            self._append_budget_notice(loop.messages, pressure)

    # ------------------------------------------------------------ 도구를 부르지 않은 판

    async def _settle_answer(
        self, loop: ToolLoop, message: Any, finish_reason: str, segment: str
    ) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
        """도구를 부르지 않고 끝난 판을 답으로 마무리합니다. 새어 나온 호출을 다시 부를 때만 None."""
        agent, tools = loop.agent, loop.tools
        # 도구 호출이 본문 글자로 새어 나왔는지 먼저 봅니다. 그렇다면 이것은
        # 답변이 아니라 **실행되지 못한 호출**입니다. 평범한 답으로 받으면 도구는
        # 돌지 않고, 잘렸을 때는 이어받기가 호출 표식을 산문처럼 이어 씁니다.
        leak_at = find_leaked_tool_call(segment) if tools else None
        if leak_at is not None:
            return self._handle_leaked_tool_call(loop, message, finish_reason, segment, leak_at)

        answer_text = message_text(message).strip()
        reasoning = getattr(message, "reasoning_content", None) or ""

        # 한도에 닿지 않았는데 본문이 없고 사고에만 글이 있으면, 서버가 답까지
        # 사고로 분류한 것입니다. 그대로 두면 빈 카드가 됩니다.
        if finish_reason != "length" and not answer_text and reasoning.strip():
            await self._answer_left_in_reasoning(
                agent, loop.messages, loop.segments, loop.on_chunk, reasoning, tools,
                reasoning_shown=bool(segment.strip()),
            )
            return loop.answer()

        # 도구를 부르지 않고 끝난 판입니다. 여기서 잘렸다면 이의를
        # 제기해 줄 도구 서버가 없으므로 우리가 표시를 남깁니다.
        if finish_reason == "length":
            logger.warning(
                f"Truncated answer from {agent.name}: finish_reason='length', "
                f"max_tokens={effective_max_tokens(agent)}, "
                + completion_budget_report(
                    message, None, None,
                    estimate_tokens(agent.model, loop.messages), loop.window, loop.schema_tokens,
                )
            )
        await self._finish_truncated_answer(
            agent, loop.messages, loop.segments, finish_reason, loop.on_chunk,
            # 합친 글이 아니라 모델이 준 본문으로 판단합니다 (위 마무리와 같은 이유).
            last_text=answer_text,
            reasoning=reasoning,
            tools=tools,
        )
        return loop.answer()

    @staticmethod
    def _salvage_leaked_calls(
        loop: ToolLoop, message: Any, segment: str
    ) -> Optional[Tuple[Any, List[Dict[str, Any]]]]:
        """본문으로 새어 나온 온전한 호출을 되살립니다 (`salvage_leaked_tool_calls`).

        되살렸으면 `(표식을 뺀 발언, tool_calls)` 를 돌려주고, 이 판의 글도 표식 앞까지로 바꿉니다.
        """
        salvaged = salvage_leaked_tool_calls(segment, loop.tools)
        if salvaged is None:
            return None
        kept, tool_calls = salvaged
        if segment.strip():
            loop.segments.pop()          # 방금 넣은 이 판의 글을 표식 뺀 글로 바꿉니다
        if kept:
            loop.segments.append(kept)
        logger.warning(
            f"Tool call(s) leaked into the text of {loop.agent.name}'s response; read them from "
            f"the text and running them: {', '.join(c['function']['name'] for c in tool_calls)}"
        )
        return _SalvagedMessage(message, kept, tool_calls), tool_calls

    def _handle_leaked_tool_call(
        self, loop: ToolLoop, message: Any, finish_reason: str, segment: str, leak_at: int
    ) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
        """본문에 새어 나온 도구 호출. 다시 부를 수 있으면 None, 아니면 표식 앞까지로 마무리한 결과."""
        agent = loop.agent
        kept = segment[:leak_at].strip()
        if segment.strip():
            loop.segments.pop()          # 방금 넣은 이 판의 글을 표식 앞까지로 바꿉니다
        if kept:
            loop.segments.append(kept)
        logger.warning(
            f"Tool call leaked into the text of {agent.name}'s response and was "
            f"not executed: finish_reason={finish_reason!r}, "
            f"max_tokens={effective_max_tokens(agent)}, "
            + completion_budget_report(
                message, None, None,
                estimate_tokens(agent.model, loop.messages), loop.window, loop.schema_tokens,
            )
        )
        if loop.leaked_retries < MAX_LEAKED_TOOL_CALL_RETRIES:
            loop.leaked_retries += 1
            loop.messages.append(
                {"role": "assistant", "content": kept or LEAKED_TOOL_CALL_PLACEHOLDER}
            )
            self._append_budget_notice(
                loop.messages,
                leaked_tool_call_notice(max_tokens_label(agent), finish_reason, loop.tools),
            )
            return None
        loop.segments.append(LEAKED_TOOL_CALL_FOOTER)
        return loop.answer()

    # ------------------------------------------------------------ 상한에 닿았을 때

    async def _extend_tool_budget(self, loop: ToolLoop, budget_arbiter: Optional[BudgetArbiter]) -> bool:
        """예산 소진. 사람에게 한 번 묻고, 늘려 받았으면 True — 아니면 도구 없이 마무리하게 됩니다.

        여기서 예외를 올리면 지금까지의 발언이 통째로 사라집니다. 묻다가 실패해도 늘려 받지 못한 것으로 칩니다.
        """
        agent = loop.agent
        granted = 0
        if budget_arbiter is not None:
            try:
                granted = int(await budget_arbiter({
                    "agent_key": agent.key,
                    "agent_name": agent.name,
                    "limit": loop.limit,
                    "used": loop.used,
                    "tool_calls": len(loop.tool_logs),
                }) or 0)
            except Exception as exc:  # noqa: BLE001 - 묻다가 실패해도 발언은 살립니다
                logger.warning(f"Tool budget arbiter failed for {agent.name}: {exc}")
                granted = 0

        if granted <= 0:
            return False
        loop.limit += granted
        logger.info(
            f"Tool budget for {agent.name} extended by {granted} to {loop.limit} by the user"
        )
        self._append_budget_notice(
            loop.messages,
            BUDGET_EXTENDED_INSTRUCTION.format(
                extra=granted, limit=loop.limit, remaining=loop.limit - loop.used
            ),
        )
        # 사람이 늘려 준 상한도 끊겼다 이어 갈 때 남아 있어야 합니다.
        await self._save_loop_progress(loop)
        return True
