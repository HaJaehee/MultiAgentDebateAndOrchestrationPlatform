"""LLM 호출기: 개별 에이전트의 발언을 LiteLLM으로 생성합니다.

시스템 프롬프트를 구성하고 도구 루프(도구 호출 → 보안 판정 → 실행 → 관측)를 수행하며, 상한에 도달하면
사용자에게 확인하거나 답변을 마무리합니다. 엔드포인트에 연결할 수 없으면 `LLMUnavailableError`를 발생시키며,
임의의 대체 응답을 만들어 내지 않습니다.

세부 책임은 인접 모듈로 분리되어 있습니다: 도구 루프(`loop`·`loop_state`·`loop_tools`), 요청 조립(`llm_request`), 추론 과정(`reasoning`),
컨텍스트 창 조절(`llm_context`), 예산 한도 안내(`llm_budget`), 도구 이름·파일 작성 지침(`llm_tools`), 요청 지문(`llm_fingerprint`),
응답 복구(`llm_recovery`), 도구 호출 처리(`llm_tool_calls`), 예외·콜백 타입(`llm_types`), 전역 모델 폴백(`llm_fallback`),
서버 전체 동시 요청 제어(`llm_gate`), 토큰·시간 계측(`llm_usage`), 도구 스키마 지연 로딩(`tool_loading`).
"""

import asyncio
import contextvars
import logging
import time
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

import litellm

from app.agents.llm import fallback as llm_fallback, usage as llm_usage
from app.agents.base import Agent
from app.agents.llm.connection import SERVER_ERROR, classify, connection_id
from app.agents.llm.decision import DecisionCaller, system1_view
from app.agents.host_tools import host_tools_for
from app.agents.llm.context import context_budget, fit_context_window, merge_consecutive_roles, place_ledger_last
from app.agents.llm.fingerprint import request_fingerprint
from app.agents.llm.gate import get_connection_gates, get_llm_gate
from app.agents.llm.loop import ToolLoopMixin
from app.agents.llm.loop_tools import ToolRoundMixin
from app.agents.llm.prompt_cache import mark_goal
from app.agents.llm.recovery import AnswerRecoveryMixin
from app.agents.llm.request import RequestBuilderMixin
from app.agents.llm.tool_calls import ToolCallMixin
from app.agents.llm.tools import memory_search_tool
from app.agents.llm.types import (
    BudgetArbiter, ContextArbiter, LLMUnavailableError, SpeechCheckpoint, SpeechOptions,
)
from app.agents.media import (
    fit_attachments, materialize_attachments, note_sent, with_attachments, without_attachments,
)
from app.agents.llm.tool_loading import plan_shelf
from app.mcp.manager import MCPManager
from app.mcp.pool import get_runtime_pool

logger = logging.getLogger(__name__)


def _decision_env_hint(cfg: Any) -> str:
    """결정 LLM 연결 정보가 없을 때 안내할 `.env` 변수 이름."""
    prefix = cfg.env_prefix
    if cfg.backend == "jev":
        return f"{prefix}_API_KEY"
    if cfg.backend == "laya":
        return f"{prefix}_API_KEY / {prefix}_API_BASE"
    return f"{prefix}_API_BASE(주소 필수) / {prefix}_API_KEY"

# Suppress litellm verbose logging
litellm.suppress_debug_info = True


@dataclass
class _SpeechProgress:
    """현재 `call_agent` 호출에서 모델이 생성한 산출 진행 상태.

    전역 기본 모델로의 폴백(`llm.fallback`)은 모델이 **아무 결과도 내놓기 전**에만 수행합니다. 그 판단에
    사용하는 상태이며, 도구 루프 전반에 인자를 추가하지 않기 위해 컨텍스트 변수로 관리합니다(`LLM_HOLDER`와
    동일한 방식). 병렬 발언은 태스크마다 컨텍스트가 분리되므로 서로 간섭하지 않습니다.
    """

    rounds: int = 0            # 완료된 LLM 호출 라운드 수 — 0이 아니면 모델이 만든 도구 호출이 이력에 있습니다
    streamed: bool = False     # 화면으로 스트리밍된 텍스트가 있는지
    llm_failed: bool = False   # 실패 원인이 LLM 호출 자체인지(도구 루프의 다른 예외와 구분)
    can_switch: bool = True    # 실패 시 다른 연결로 폴백할 수 있는 발언인지(중단된 발언 이어 쓰기 중이면 불가)


_SPEECH_PROGRESS: "contextvars.ContextVar[Optional[_SpeechProgress]]" = contextvars.ContextVar(
    "mado_speech_progress", default=None
)


class LLMCaller(RequestBuilderMixin, AnswerRecoveryMixin, ToolCallMixin, ToolLoopMixin, ToolRoundMixin):
    """Executes LLM completions with an MCP tool-calling loop.

    호출에 실패하면 `LLMUnavailableError`를 발생시킵니다. 임의의 대체 응답을 만들어 내지 않습니다.
    `llm.fallback`을 활성화한 환경에서는 개별 모델의 연결 실패에 한해 대체 모델이 대신 응답하고,
    전환 사실을 등록된 리스너에 알립니다(`app/agents/llm/fallback.py`).

    **확장점.** 하위 클래스가 덮어쓸 수 있는 메서드는 `complete_request` 하나입니다. 모델에게 요청 한 번을 보내고
    답을 받는 자리로, 시험 대역·벤치의 드라이런·외부 구동기(MADOWarGame)가 실제 LLM 대신 답을 만들 때 씁니다.
    덮어쓴 메서드가 조각을 화면에 흘려보낼 때는 `emit_chunk` 를 부릅니다. 대기열, 사용량 계측, 도구 루프, 폴백,
    기록은 이 메서드 바깥에서 그대로 돌기 때문에 덮어써도 실제 경로를 탑니다. 그 밖의 메서드와 믹스인
    (`request`·`recovery`·`tool_calls`·`loop`·`loop_tools`)은 내부 구현이라 덮어쓰거나 직접 부르지 않습니다.
    두 이름과 인자는 `tests/test_public_surface.py` 가 지킵니다.
    """

    def __init__(self, mcp_manager: Optional[MCPManager] = None):
        # 기본 런타임입니다. 실제 토론은 발언마다 **해당 대화의 작업 공간에 속한**
        # 런타임을 `call_agent(mcp=...)`로 받아 사용합니다. 이 값은 전달되지
        # 않았을 때 사용하는 기본값입니다.
        self.mcp_manager = mcp_manager or get_runtime_pool().default_runtime()
        self.decision_caller = DecisionCaller()



    async def call_agent(
        self,
        agent: Agent,
        messages: List[Dict[str, Any]],
        custom_instructions: str = "",
        on_tool_call: Optional[Callable[[Dict[str, Any]], Any]] = None,
        on_chunk: Optional[Callable[[str], Any]] = None,
        session_id: Optional[str] = None,
        budget_arbiter: Optional[BudgetArbiter] = None,
        context_arbiter: Optional[ContextArbiter] = None,
        on_context_trim: Optional[Callable[[int], Any]] = None,
        mcp: Optional[MCPManager] = None,
        ledger: str = "",
        tool_gate: Optional[Any] = None,
        checkpoint: Optional[SpeechCheckpoint] = None,
        resume_state: Optional[Dict[str, Any]] = None,
        preload_skills: Sequence[str] = (),
        attachments: Sequence[Dict[str, Any]] = (),
        project_instructions: str = "",
        on_tool_start: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """
        Executes a turn for the given agent.
        Returns (response_text, tool_call_logs).

        `attachments`는 현재 발언에 원문 내용을 직접 포함할 파일 목록입니다 (`media.attachments_for`). 비어 있으면 텍스트 요청만 전달됩니다.
        세션 재개 발언의 경우 이미 메시지에 포함되어 있습니다.

        `preload_skills`는 사용자가 이 에이전트에게 지정한 스킬입니다(입력창의 `@전문가 @스킬`).
        첫 LLM 호출 전에 호스트가 `load_skill`을 대신 호출해 결과를 넣어 둡니다(`_preload_skills`).
        이어 가는 발언에서는 이미 메시지에 포함되어 있으므로 다시 호출하지 않습니다.

        `on_tool_call`은 도구 하나가 끝났을 때 그 기록(`call_log`)을, `on_tool_start`는 도구가 보안 판정을 통과해
        실행에 들어갈 때 `{"tool_name": ...}`을 받습니다. 거부된 호출과 이름을 못 읽은 호출은 실행되지 않으므로
        시작 없이 끝만 옵니다. 한 발언의 도구는 하나씩 차례로 실행되므로, 도중에 취소되지 않으면 시작 다음에는 같은 도구의 끝이 옵니다.

        `checkpoint`는 도구 루프가 한 라운드를 마칠 때마다(도구를 호출한 직후, 도구 결과를 받을 때마다)
        재개 가능한 상태를 전달받는 콜백입니다(ADR-025). `resume_state`는 그렇게 저장한 상태로,
        전달하면 프롬프트를 새로 생성하지 않고 해당 상태의 메시지에서 다음 LLM 호출부터 이어 갑니다.

        `mcp`는 이 발언이 사용할 MCP 런타임입니다. 대화마다 작업 공간이 다를 수
        있고 런타임은 작업 공간마다 따로 실행되므로, 어느 런타임을 쓸지는 턴을 여는
        쪽(`OrchestratorEngine.run_turn`)이 지정해 전달합니다. 지정하지 않으면
        기본 런타임을 사용합니다.

        `session_id`는 MCP 도구 호출의 스코프로 함께 전달됩니다. 이를 빠뜨리면
        서버가 대화를 구분하지 못해 다른 대화의 상태(지식 그래프 등)를 참조하게 됩니다.
        발언자(`agent.key`)도 함께 전달되어, 커널처럼 에이전트 단위로 격리되어야 하는
        상태를 서버가 구분할 수 있습니다(`MCPManager.compose_scope`).

        `budget_arbiter`는 도구 호출 상한에 도달했을 때 사용자에게 확장을 요청하는
        통로입니다. 전달하지 않으면 확장 없이 도구를 제외하고 결론만 받아 마무리합니다
        (`_run_litellm_loop`). 어느 쪽이든 발언 전체가 유실되지는 않습니다.

        `context_arbiter`는 컨텍스트 창이 가득 차 이전 기록을 생략해야 할 때 사용하는 통로이며,
        `on_context_trim`은 실제로 생략이 발생했음을 화면에 알리는 콜백입니다.

        `project_instructions`는 턴에 고정한 작업 공간 AGENTS.md 블록입니다 (ADR-064). 발언만 넘기고, 보조 호출은
        넘기지 않습니다. 시스템 프롬프트에서 세션 지침 바로 앞에 놓입니다 (`build_system_prompt`).

        `ledger`는 이 대화의 결정 장부입니다. 마지막 사용자 메시지 앞에 배치됩니다
        (`place_ledger_last`) — 시스템 프롬프트에 넣으면 갱신될 때마다 프롬프트 캐시가 깨집니다.

        `llm.fallback`이 활성화되어 있으면, 이 에이전트의 연결이 실패했을 때 대체 모델이 대신 응답합니다
        (ADR-030). 폴백은 모델이 아무 결과도 내놓기 전(첫 라운드가 실패했을 때)에만 동작하며, 중단된 발언을
        이어 가는 중(`resume_state`)에는 폴백하지 않습니다. 전환 시 `llm_fallback.listening(...)`에 등록된
        리스너로 `FallbackNotice`를 전달합니다. 대체 모델을 호출하기 **전에** 알리므로, 화면은 스트리밍 출력 위에
        "어떤 모델이 대신 응답 중인지"를 먼저 표시할 수 있습니다.

        `tool_gate`는 도구 보안 게이트입니다(`app/orchestration/gates/tool_gate.py`). 항상 거부될
        도구를 목록에서 제외하고, 호출마다 허용·승인 요청·거부를 판정합니다. 전달하지 않으면 판정 없이
        실행하며, 매니저의 고정 보호 규칙만 적용됩니다.
        """
        options = SpeechOptions(
            on_tool_call=on_tool_call, on_chunk=on_chunk, session_id=session_id,
            budget_arbiter=budget_arbiter, context_arbiter=context_arbiter,
            on_context_trim=on_context_trim, mcp=mcp, ledger=ledger, tool_gate=tool_gate,
            checkpoint=checkpoint, resume_state=resume_state, preload_skills=preload_skills,
            attachments=attachments, project_instructions=project_instructions,
            on_tool_start=on_tool_start,
        )

        async def run(
            target: Agent,
            tool_call_callback: Optional[Callable[[Dict[str, Any]], Any]],
            trim_callback: Optional[Callable[[int], Any]],
            tool_start_callback: Optional[Callable[[Dict[str, Any]], Any]] = on_tool_start,
        ) -> Tuple[str, List[Dict[str, Any]]]:
            return await self._call_agent_once(
                target, messages, custom_instructions,
                options=replace(
                    options, on_tool_call=tool_call_callback, on_context_trim=trim_callback,
                    on_tool_start=tool_start_callback,
                ),
            )

        route = llm_fallback.route_for(agent)
        if route is None:
            return await run(agent, on_tool_call, on_context_trim)

        # 중단된 발언을 이어 가는 중이면 이전 모델이 만든 도구 호출이 메시지에 남아 있습니다. 이를 다른
        # 모델에게 넘기지 않습니다(Provider에 따라 요청이 거절될 수 있습니다).
        can_switch = resume_state is None
        if can_switch:
            known = route.known_failure()
            if known is not None:
                # 직전에 실패한 연결입니다. 발언마다 타임아웃을 다시 겪지 않고 즉시 폴백 연결로 전환합니다.
                return await self._answer_on_fallback(
                    route, run, on_tool_call, on_context_trim, on_tool_start, state=known, skipped=True,
                )

        # 첫 시도가 실패하면 처음부터 다시 호출합니다. 중복 알림을 막기 위해 사전 로드된 지정 스킬 호출 건수를
        # 기록해 두고, 컨텍스트 생략 알림은 해당 시도가 끝까지 성공했을 때만 전달합니다.
        announced = 0
        trims: List[int] = []

        async def counting_tool_call(call_log: Dict[str, Any]) -> None:
            nonlocal announced
            announced += 1
            await self._notify_tool_call(agent, on_tool_call, call_log)

        progress = _SpeechProgress(can_switch=can_switch)
        token = _SPEECH_PROGRESS.set(progress)
        try:
            result = await run(agent, counting_tool_call, trims.append)
        except LLMUnavailableError as exc:
            # LLM 호출이 연결 계층 문제로 실패한 경우만 처리합니다. 도구 루프 내부의 다른 예외나, 반복 상한에
            # 도달해 발생한 `LLMUnavailableError`는 연결 오류가 아닙니다.
            cause = exc.__cause__ if progress.llm_failed else None
            state = classify(cause) if cause is not None else None
            if state not in llm_fallback.FALLBACK_STATES:
                raise
            # 폴백할 수 없는 차례라도 해당 연결이 응답하지 않는다는 상태는 다음 발언을 위해 기록해 둡니다.
            route.trip(state)
            if not can_switch or progress.rounds or progress.streamed:
                raise
            primary_error = exc
        else:
            if on_context_trim:
                for dropped in trims:
                    on_context_trim(dropped)
            return result
        finally:
            _SPEECH_PROGRESS.reset(token)

        return await self._answer_on_fallback(
            route, run, on_tool_call, on_context_trim, on_tool_start,
            state=state, skipped=False, primary_error=primary_error, already_announced=announced,
        )

    async def _answer_on_fallback(
        self,
        route: Any,
        run: Callable[..., Awaitable[Tuple[str, List[Dict[str, Any]]]]],
        on_tool_call: Optional[Callable[[Dict[str, Any]], Any]],
        on_context_trim: Optional[Callable[[int], Any]],
        on_tool_start: Optional[Callable[[Dict[str, Any]], Any]],
        *,
        state: str,
        skipped: bool,
        primary_error: Optional[LLMUnavailableError] = None,
        already_announced: int = 0,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """폴백 연결로 동일한 발언을 처음부터 다시 시도합니다. 모두 실패하면 각 사유를 모아 예외를 발생시킵니다.

        후보가 여러 개이면(`llm.fallback.order`, ADR-056) 지정 순서대로 시도합니다. 다음 후보로 넘어가는 조건은 첫 번째
        전환 시와 동일합니다: 연결 계층 문제이며, 해당 후보가 아직 아무 결과도 내놓기 전일 때입니다. 텍스트가 스트리밍되었거나
        도구를 호출한 뒤 발생한 실패는 넘기지 않습니다(응답이 중복 출력되거나 한 모델의 도구 호출 이력을 다른 모델에 넘기게 됩니다).
        """
        agent = route.primary
        reasons = [primary_error.reason if primary_error is not None else (
            f"{route.notice(state, skipped=skipped).label} (직전에 실패한 연결이므로 다시 호출하지 않고 건너뛰었습니다)"
        )]
        remaining = already_announced

        async def tool_call_once(call_log: Dict[str, Any]) -> None:
            # 앞선 시도가 이미 알린 내역(지정 스킬 사전 로드 기록)은 중복 알림을 보내지 않습니다.
            nonlocal remaining
            if remaining > 0:
                remaining -= 1
                return
            await self._notify_tool_call(agent, on_tool_call, call_log)

        async def tool_start_once(call: Dict[str, Any]) -> None:
            # 끝을 알리지 않을 호출은 시작도 알리지 않습니다. 남은 건수는 그 호출이 끝날 때 줄입니다.
            if remaining <= 0:
                await self._notify_tool_call(agent, on_tool_start, call)

        last_error: Optional[LLMUnavailableError] = None
        for candidate in route.candidates:
            substitute = candidate.agent
            if route.skipping(candidate):
                reasons.append(f"{candidate.title} `{substitute.model}`은 직전에 실패해 건너뛰었습니다")
                continue
            notice = route.notice(state, skipped=skipped, candidate=candidate)
            logger.warning(
                f"Falling back for {agent.name}: {agent.model} is unavailable ({state}"
                f"{', skipped without calling' if skipped else ''}); answering with "
                f"{'the global model' if candidate.is_global else 'the connection of ' + candidate.name} {substitute.model}"
            )
            on_fallback = llm_fallback.current_listener()
            if on_fallback is not None:
                try:
                    outcome = on_fallback(notice)
                    if asyncio.iscoroutine(outcome):
                        await outcome
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:  # noqa: BLE001 - 알림 전달에 실패해도 발언 생성은 계속 진행합니다
                    logger.warning(f"Fallback notification failed for {agent.name}: {type(exc).__name__}: {exc}")

            # 후보마다 산출 여부를 별도로 추적합니다. 다음 후보가 있을 때만 이후 전환 가능(`can_switch`)으로 표시합니다.
            progress = _SpeechProgress(can_switch=not route.is_last(candidate))
            token = _SPEECH_PROGRESS.set(progress)
            try:
                return await run(substitute, tool_call_once, on_context_trim, tool_start_once)
            except LLMUnavailableError as exc:
                last_error = exc
                reasons.append(f"{candidate.title} `{substitute.model}`로도 응답을 받지 못했습니다: {exc.reason}")
                cause = exc.__cause__ if progress.llm_failed else None
                failed = classify(cause) if cause is not None else None
                movable = (
                    not route.is_last(candidate) and failed in llm_fallback.FALLBACK_STATES
                    and not progress.rounds and not progress.streamed
                )
                if not movable:
                    break
                route.trip_candidate(candidate, failed)
            finally:
                _SPEECH_PROGRESS.reset(token)

        raise LLMUnavailableError(agent, " — ".join(reasons)) from last_error

    async def _call_agent_once(
        self,
        agent: Agent,
        messages: List[Dict[str, Any]],
        custom_instructions: str = "",
        *,
        options: SpeechOptions = SpeechOptions(),
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """`agent`의 고유 연결로 단일 발언을 실행합니다 (폴백 전환 여부는 상위 `call_agent`에서 결정합니다)."""
        # System 1 결정 LLM(Jev / Laya 등) 옵션이 켜진 전문가 에이전트는 도구 루프 없이
        # `/v1/systemone` 단일 패스 평가로 구조화된 판정 발언을 생성합니다.
        # (오케스트레이터의 계획·합성·장부 산문 호출은 System 2 생성형 LLM을 유지합니다.)
        if agent.speaks_with_system1:
            return await self._call_decision_specialist_once(
                agent, messages, custom_instructions,
                on_chunk=options.on_chunk, on_context_trim=options.on_context_trim,
                ledger=options.ledger, resume_state=options.resume_state,
                project_instructions=options.project_instructions,
            )

        # Retrieve available tools for this agent
        #
        # 시스템 프롬프트보다 먼저 조회합니다. 파일 쓰기 지침(`file_writing_guidance`)이 이 에이전트가
        # 실제로 보유한 도구 이름을 참조하기 때문입니다.
        #
        # 컨텍스트 절삭보다도 먼저 수행합니다. 생략 안내 문구에 메모리 그래프 조회 도구를 안내하려면
        # 에이전트가 해당 도구를 실제로 보유하고 있는지 먼저 확인해야 합니다(서버가 비활성화되었거나
        # 연결에 실패한 경우 존재하지 않는 도구를 안내하지 않도록 함).
        mcp = options.mcp or self.mcp_manager
        tools = mcp.get_openai_tools_for_servers(self.resolve_tool_servers(agent))
        # 호스트 도구는 발언 턴마다 새로 조회합니다 (스킬 폴더 스캔 및 활성화 상태가 실시간 반영되며, 플러그인 도구는 보안 판정을 거칩니다).
        # MCP 도구는 자주 사용하는 핵심 도구 스키마만 선별 주입하고 나머지는 지연 로딩 목록으로 안내합니다 (`app/agents/llm/tool_loading.py`).
        host_tools = host_tools_for(agent)
        if options.tool_gate is not None:
            tools = options.tool_gate.filter_tools(agent.key, tools, mcp)
            host_tools = options.tool_gate.filter_tools(agent.key, host_tools, mcp)
        shelf = plan_shelf(agent, tools, host_tools, session_id=options.session_id)
        tools = shelf.offered()

        if options.resume_state is not None:
            # 중단된 발언을 재개합니다. 모델이 직전에 보던 메시지 목록을 그대로 사용합니다 — 프롬프트를 새로 조립하면
            # 그사이 변경된 장부나 요약이 섞여 기존 문맥과 달라지기 때문입니다.
            formatted_messages = [dict(m) for m in options.resume_state.get("messages") or []]
            turn_anchor = str(options.resume_state.get("turn_anchor") or "")
        else:
            formatted_messages = [
                {"role": "system",
                 "content": self.build_system_prompt(agent, custom_instructions, tools, options.project_instructions)}
            ]
            prompt = place_ledger_last(messages, options.ledger)
            formatted_messages.extend(with_attachments(
                prompt, fit_attachments(list(options.attachments), context_budget(agent, tools=tools)),
            ))
            # 발언 시작 시점의 마지막 사용자 메시지(결정 장부 + 현재 턴 지시문)입니다. 도구 루프 도중 컨텍스트 초과로
            # 잘려 나가더라도 다시 복원할 수 있도록 보관합니다(`fit_tool_loop_context`의 `keep`).
            turn_anchor = (
                prompt[-1]["content"]
                if prompt and prompt[-1].get("role") == "user" and isinstance(prompt[-1].get("content"), str)
                else ""
            )

            # 순서 주의: 먼저 컨텍스트 한도에 맞춰 절삭한 뒤 연속된 `role`을 병합합니다. 생략 안내가 `user` 역할로
            # 삽입되므로 병합을 나중에 수행해야 역할 교대가 보장됩니다. 목표(Goal) 메시지의 캐시 마커는
            # 병합 전에 주입해야 목표 메시지의 경계를 식별할 수 있습니다.
            formatted_messages, trimmed = fit_context_window(
                agent, formatted_messages, memory_search_tool(tools), tools=tools,
            )
            if trimmed and options.on_context_trim:
                options.on_context_trim(trimmed)
            formatted_messages = merge_consecutive_roles(mark_goal(agent, formatted_messages))

        # Real endpoint if an API URL, an API key, or a keyless local runtime is configured
        if not agent.system2_is_live:
            raise LLMUnavailableError(
                agent,
                "api_base도 api_key도 설정되어 있지 않습니다. conf.json의 llm 또는 "
                f"agents.{agent.key}에 엔드포인트를 지정하세요.",
            )

        try:
            content, logs = await self._run_litellm_loop(
                agent, formatted_messages, tools, replace(options, mcp=mcp),
                turn_anchor=turn_anchor, shelf=shelf,
            )
        except LLMUnavailableError:
            raise
        except Exception as e:
            logger.error(
                f"LLM call failed for {agent.name} "
                f"(model={agent.model}, api_base={agent.api_base or 'provider default'}): {e}"
            )
            raise LLMUnavailableError(agent, f"{type(e).__name__}: {e}") from e

        return self._apply_show_steps(agent, content), logs

    async def _call_decision_specialist_once(
        self,
        agent: Agent,
        messages: List[Dict[str, Any]],
        custom_instructions: str = "",
        *,
        on_chunk: Optional[Callable[[str], Any]] = None,
        on_context_trim: Optional[Callable[[int], Any]] = None,
        ledger: str = "",
        resume_state: Optional[Dict[str, Any]] = None,
        project_instructions: str = "",
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """System 1 결정 LLM(Jev/Laya)을 사용하는 전문가 에이전트의 한 턴 호출."""
        if resume_state is not None:
            formatted_messages = [dict(m) for m in resume_state.get("messages") or []]
        else:
            formatted_messages = [
                {"role": "system", "content": self.build_system_prompt(
                    agent, custom_instructions, [], project_instructions,
                )}
            ]
            # 장부를 맨 끝이 아니라 목표 바로 뒤에, 이전 System 1 판정과 그것을 옮겨 적은 줄은 빼고 싣습니다
            # (`decision.system1_view`).
            formatted_messages.extend(system1_view(messages, ledger, agent.name))
            formatted_messages, trimmed = fit_context_window(
                agent, formatted_messages, None, tools=[],
            )
            if trimmed and on_context_trim:
                on_context_trim(trimmed)
            # 역할을 합치지 않습니다 — 합치기는 채팅 API 의 user/assistant 교대 규칙 때문인데, System 1 은
            # 메시지를 한 글(`state`)로 받습니다. 발언 단위가 남아야 넘칠 때 최근 발언부터 고를 수 있습니다
            # (`decision._compile_messages_to_state`).

        if not agent.decision_llm.is_live:
            cfg = agent.decision_llm
            raise LLMUnavailableError(
                agent,
                f"결정 LLM({cfg.backend.upper()}) 연결 정보가 설정되어 있지 않습니다. "
                f".env의 {_decision_env_hint(cfg)} "
                f"또는 conf.json의 agents.{agent.key}.decision_llm 설정을 확인하세요.",
            )

        progress = _SPEECH_PROGRESS.get()
        if progress is not None:
            progress.llm_failed = False
        try:
            content, logs = await self.decision_caller.evaluate_specialist_turn(
                agent, formatted_messages, on_chunk=on_chunk,
            )
        except LLMUnavailableError:
            if progress is not None:
                progress.llm_failed = True
            raise
        except Exception as e:
            if progress is not None:
                progress.llm_failed = True
            raise LLMUnavailableError(agent, f"{type(e).__name__}: {e}") from e

        if progress is not None:
            progress.rounds += 1
            if on_chunk is not None and content:
                progress.streamed = True
        return content, logs




    # ------------------------------------------------------------ 단일 호출

    @staticmethod
    async def emit_chunk(on_chunk: Callable[[str], Any], text: str) -> None:
        """스트리밍 조각 하나를 발언 화면으로 보냅니다. 콜백이 동기든 비동기든 받습니다 (확장점, 클래스 설명 참고)."""
        if asyncio.iscoroutinefunction(on_chunk):
            await on_chunk(text)
        else:
            on_chunk(text)

    @staticmethod
    def _connection_slot(agent: Any) -> Any:
        """이 에이전트가 사용하는 연결 대기열의 슬롯을 반환합니다(`max_concurrency`, ADR-056).

        연결 정보를 읽을 수 없는 경우(테스트 대역, 외부 호출기가 전달한 비표준 에이전트 등)는 상한 없는 단일 대기열로 처리합니다.
        대기열 관리 때문에 실제 LLM 호출이 막혀서는 안 됩니다.
        """
        try:
            connection, limit = connection_id(agent), int(getattr(agent, "max_concurrency", 0) or 0)
        except Exception:  # noqa: BLE001
            connection, limit = "", 0
        return get_connection_gates().slot(connection, limit)

    async def _complete_once(
        self,
        agent: Agent,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]],
        on_chunk: Optional[Callable[[str], Any]] = None,
        tool_choice: str = "auto",
    ) -> Tuple[Any, str]:
        """LLM 단일 호출을 실행하고 `(message, finish_reason)`을 반환합니다.

        `finish_reason`을 함께 반환하는 이유: `"length"`는 **모델이 응답을
        끝까지 작성하지 못하고 잘렸다**는 뜻입니다. 해당 호출이 도구 호출이었다면 인자 JSON이
        중간에서 끊기고, 도구는 인자를 파싱하지 못해 실패합니다. 그 사실을 모르면
        모델은 같은 호출을 그대로 다시 시도하다 토큰 예산만 소진합니다.

        스트리밍을 지원하지 않는 엔드포인트이면 한 번만 비스트리밍으로 재요청합니다.

        서버 전체의 동시 요청 상한(`app.llm_concurrency`)이나 이 에이전트의 연결 상한(`max_concurrency`)에
        도달하면 여유 슬롯이 생길 때까지 여기서 대기합니다. 스트리밍이 완료될 때까지 슬롯을 점유합니다(`app/agents/llm/gate.py`).
        """
        progress = _SPEECH_PROGRESS.get()
        if progress is not None:
            # 직전 라운드의 호출 오류(첨부 모달리티 거절 등)를 도구 루프 내에서 자체 수습한 경우 오류 플래그를 초기화합니다.
            progress.llm_failed = False
        try:
            # 연결별 대기열에 먼저 진입하고(해당 에이전트의 `max_concurrency`), 슬롯을 확보한 뒤 서버 전체 대기열에 진입합니다.
            # 순서를 반대로 하면 연결 슬롯을 기다리는 동안 서버 전체 슬롯 하나를 점유한 채 유휴 대기하게 됩니다(ADR-056).
            async with self._connection_slot(agent), get_llm_gate().slot():
                # 게이트 대기 시간은 제외하고, 모델 응답 소요 시간만 측정합니다 (`llm_usage`).
                began = time.monotonic()
                try:
                    result = await self.complete_request(agent, messages, tools, on_chunk, tool_choice)
                finally:
                    llm_usage.note_call(time.monotonic() - began)
        except Exception:
            if progress is not None:
                progress.llm_failed = True
            raise
        if progress is not None:
            progress.rounds += 1
        # 모델이 정상 수신한 요청이므로, 포함된 첨부 파일은 해당 발언자에게 정상 전달된 것으로 처리합니다 (발언 기록에 반영).
        note_sent(agent, messages)
        return result

    async def complete_request(
        self,
        agent: Agent,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]],
        on_chunk: Optional[Callable[[str], Any]],
        tool_choice: str,
    ) -> Tuple[Any, str]:
        """모델에게 요청을 한 번 보내고 ``(message, finish_reason)`` 을 돌려줍니다 (확장점, 클래스 설명 참고).

        - ``message``: 모델의 답. ``content`` 와 ``tool_calls`` 를 가진 LiteLLM ``Message`` 모양입니다.
        - ``finish_reason``: ``"stop"``·``"tool_calls"``·``"length"`` 등. ``"length"`` 는 답이 잘렸다는 뜻입니다.
        - ``on_chunk`` 가 있으면 답의 글을 `emit_chunk` 로 흘려보냅니다. 같은 글을 두 번 보내지 않습니다.
        - 연결 실패는 예외로 올립니다. 대체 연결로의 전환은 부른 쪽(`call_agent`)이 정합니다.

        기본 구현은 LiteLLM 으로 스트리밍하고, 엔드포인트가 스트리밍을 받지 않으면 한 번만 비스트리밍으로 다시 요청합니다.
        서버 전체·연결별 대기열과 소요 시간 계측은 이 메서드를 부르는 `_complete_once` 가 맡습니다.
        """
        # 첨부 파일은 API 호출 직전에 실제 내용(Base64/텍스트)으로 구체화되며, 그 외에는 파일 참조 블록 상태를 유지합니다 (`app/agents/media.py`).
        kwargs = self.build_completion_kwargs(
            agent, await materialize_attachments(agent, messages), tools, tool_choice,
        )
        streamed_any = False
        try:
            response = await litellm.acompletion(**kwargs, stream=True)
            chunks = []
            async for chunk in response:
                chunks.append(chunk)
                content_delta = (
                    chunk.choices[0].delta.content
                    if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content
                    else None
                )
                if content_delta and on_chunk:
                    streamed_any = True
                    progress = _SPEECH_PROGRESS.get()
                    if progress is not None:
                        progress.streamed = True
                    await self.emit_chunk(on_chunk, content_delta)
            # 청크 조립은 동기 함수이므로 이벤트 루프에서 실행하면 완료될 때까지 다른 스트림·세션·화면 응답이 멈춥니다.
            # 워커 스레드로 오프로드하면 GIL로 인해 단일 작업 속도가 빨라지지는 않지만 이벤트 루프의 응답성을 유지할 수 있습니다.
            complete_response = await asyncio.to_thread(
                litellm.stream_chunk_builder, chunks, messages=list(without_attachments(messages)[0]),
            )
            llm_usage.note_response(complete_response)
            return complete_response.choices[0].message, self._finish_reason(complete_response)
        except Exception as exc:
            # 이미 화면에 전송한 스트리밍 청크가 있으면 비스트리밍으로 재시도하지 않습니다.
            # 동일한 답변이 중복 출력될 뿐 아니라, 이 오류는 숨기지 않고 호출자에게 그대로
            # 전달되어야 합니다(`LLMUnavailableError`).
            if streamed_any:
                logger.error(request_fingerprint(agent, messages, tools, tool_choice))
                raise
            if self._will_fall_back(exc):
                # 연결 자체가 실패한 상태이므로 동일한 연결로 비스트리밍 재시도를 수행해도 결과는 같고,
                # 대체 연결로의 전환만 지연됩니다(`call_agent`).
                raise
            logger.warning(
                f"Streaming completion failed or not supported for {agent.name} ({exc}); "
                f"retrying without stream"
            )
            try:
                response = await litellm.acompletion(**kwargs)
            except Exception:
                # 스트리밍과 비스트리밍 호출이 모두 실패한 경우 엔드포인트가 요청 자체를 거부한 것이므로,
                # 엔드포인트가 상세 사유를 반환하지 않을 때 원인 파악에 쓸 수 있도록 요청 지문을 기록합니다.
                logger.error(request_fingerprint(agent, messages, tools, tool_choice))
                raise
            llm_usage.note_response(response)
            message = response.choices[0].message
            if message.content and on_chunk:
                await self.emit_chunk(on_chunk, message.content)
            return message, self._finish_reason(response)

    @staticmethod
    def _will_fall_back(exc: BaseException) -> bool:
        """이 실패로 `call_agent`가 즉시 대체 연결로 폴백할지 여부를 판단합니다 (첫 라운드, 연결 실패 시).

        서버 오류는 제외합니다. 스트리밍을 지원하지 않는 엔드포인트가 5xx로 응답하는 경우가 있어,
        그때는 기존처럼 비스트리밍으로 한 번 더 요청한 뒤 판단합니다.
        """
        progress = _SPEECH_PROGRESS.get()
        if progress is None or not progress.can_switch or progress.rounds or progress.streamed:
            return False

        state = classify(exc)
        return state in llm_fallback.FALLBACK_STATES and state != SERVER_ERROR
