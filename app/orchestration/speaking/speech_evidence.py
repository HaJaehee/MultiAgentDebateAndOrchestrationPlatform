"""진단 전문가 발언의 실행 증거 확인: 실행 도구로 검증하지 않았으면 1회 보완 실행하고, 그래도 없으면 미검증 경고를 붙입니다."""

import asyncio
import logging
from typing import Any, Dict, List, Optional, Tuple

from app.agents.base import Agent
from app.agents.llm import fallback as llm_fallback
from app.orchestration import diagnostic_loop, turns
from app.orchestration.context import EngineContext
from app.orchestration.gates.control import TurnControl
from app.orchestration.speaking import speech_asks
from app.orchestration.speaking.speech_live import LiveSpeech
from app.orchestration.state import DebateState

logger = logging.getLogger(__name__)


def execution_tools_for(ctx: EngineContext, agent: Agent, state: DebateState) -> Tuple[List[str], List[str]]:
    """이번 발언에서 호출 가능한 실행 도구 이름 목록과, 먼저 로드해야 하는 지연 로딩 도구 목록 (실행 증거 판정용)."""
    # System 1 결정 LLM으로 응답하는 전문가는 도구 호출 없이 한 번에 응답합니다 (`LLMCaller.call_agent`).
    if agent.speaks_with_system1:
        return [], []
    shelf = ctx.tool_shelf(agent, state)
    if shelf is None:
        return [], []
    names = diagnostic_loop.available_execution_tools(shelf.reachable())
    return names, [name for name in names if name in shelf.waiting]

async def enforce_diagnostic_evidence(
    ctx: EngineContext,
    speech: LiveSpeech,
    prompt_messages: List[Dict[str, Any]],
    custom_instructions: str,
    control: Optional[TurnControl],
    content: str,
    tool_logs: List[Dict[str, Any]],
) -> Tuple[str, List[Dict[str, Any]]]:
    """`diagnostician` 발언에 실제 실행 도구 검증이 있는지 확인하고, 필요 시 1회 보완 실행 또는 미검증 경고를 남깁니다.

    검증 여부는 `turn_meta`에 기록하지 않습니다. 발언을 재실행하면 행의 `turn_meta`는 유지된 채 버전만
    변경되므로(ADR-036), 시도 이력은 매번 해당 버전의 실제 실행 기록에서 다시 집계합니다 (`diagnostic_loop.collect_round_attempts`).
    """
    # System 1 전문가는 도구 없이 고정 세 질문에만 답하므로 실행 증거를 낼 수 없습니다. 미검증 경고는
    # 할 수 없는 일을 하지 않았다고 탓하는 모순이 되므로 붙이지 않습니다.
    if (
        speech.kind != turns.KIND_SPEECH
        or speech.agent.debate_stance != diagnostic_loop.DIAGNOSTICIAN_STANCE
        or speech.agent.speaks_with_system1
    ):
        return content, tool_logs

    combined = list(tool_logs)
    if diagnostic_loop.executed_verification_calls(combined or speech.executed_tools):
        return content, combined

    exec_tools, to_load = execution_tools_for(ctx, speech.agent, speech.state)
    if (
        exec_tools
        and speech.draft_state is None
        and not (control is not None and control.stop_requested)
    ):
        retry_messages = list(prompt_messages) + [
            {"role": "assistant", "content": content or "(발언 없음)"},
            {"role": "user", "content": diagnostic_loop.diagnostic_retry_prompt(exec_tools, to_load=to_load)},
        ]
        try:
            with llm_fallback.listening(speech.on_fallback):
                retry_content, retry_logs = await ctx.llm_caller.call_agent(
                    speech.agent, retry_messages, custom_instructions,
                    on_chunk=None, **speech_asks.call_options(ctx, speech, control),
                )
            combined.extend(retry_logs or [])
            if retry_content and retry_content.strip():
                content = retry_content
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 - 재시도 실패로 초벌 진단 본문을 잃지 않습니다
            logger.warning(
                f"Diagnostic verification retry failed for '{speech.agent.key}': "
                f"{type(exc).__name__}: {exc}"
            )

    if diagnostic_loop.executed_verification_calls(combined or speech.executed_tools):
        return content, combined
    return diagnostic_loop.stamp_unverified_diagnostic(content), combined
