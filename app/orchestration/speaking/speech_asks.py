"""발언 중에 사람에게 묻는 통로(도구 호출 상한·컨텍스트 창·확인 질문)와, 발언의 LLM 호출 설정."""

from contextlib import nullcontext
from typing import Any, Callable, Coroutine, Dict, List, Optional

from app.agents.ask_user import QUESTION_WAIT_SECONDS, Asker, asking
from app.agents.base import Agent
from app.common.events import EventCallback, EventType
from app.config import TOOL_ITERATION_CEILING
from app.orchestration.context import EngineContext
from app.orchestration.gates.control import TurnControl, asks_human
from app.orchestration.speaking.speech_live import LiveSpeech
from app.orchestration.state import DebateState


def budget_arbiter(
    control: Optional[TurnControl],
    on_event: Optional[EventCallback],
) -> Optional[Callable[[Dict[str, Any]], Coroutine[Any, Any, int]]]:
    """도구 호출 상한에 닿았을 때 사람에게 물어보는 통로를 만듭니다.

    `control` 이 없으면 (배치 실행, 테스트) None 을 돌려줍니다. 그러면
    LLM 쪽은 아무도 묻지 않고 곧장 "도구 없이 마무리" 로 갑니다 — 물어볼
    사람이 없는데 3분을 기다릴 이유가 없습니다.

    상한은 `TOOL_ITERATION_CEILING` 을 넘길 수 없습니다. 확장은 폭주를
    늦추는 것이지 푸는 것이 아닙니다.
    """
    if not asks_human(control):
        return None

    async def arbiter(info: Dict[str, Any]) -> int:
        limit = int(info.get("limit", 0))
        headroom = max(0, TOOL_ITERATION_CEILING - limit)

        async def _open(request) -> None:
            if on_event:
                await on_event({"type": EventType.TOOL_BUDGET_EXHAUSTED, **request.describe()})

        request = await control.ask_tool_budget(
            agent_key=str(info.get("agent_key", "")),
            agent_name=str(info.get("agent_name", "")),
            limit=limit,
            used=int(info.get("used", 0)),
            tool_calls=int(info.get("tool_calls", 0)),
            max_extension=headroom,
            on_open=_open,
        )
        if on_event:
            await on_event({
                "type": EventType.TOOL_BUDGET_RESOLVED,
                "id": request.id,
                "agent_name": request.agent_name,
                "outcome": request.outcome,
                "granted": request.granted,
                "limit": limit + request.granted,
            })
        return request.granted

    return arbiter

def context_arbiter(
    state: DebateState,
    agent: Agent,
    control: Optional[TurnControl],
    on_event: Optional[EventCallback],
) -> Optional[Callable[[Dict[str, Any]], Coroutine[Any, Any, Dict[str, Any]]]]:
    """컨텍스트 창이 넘쳤을 때 사람에게 물어보는 통로를 만듭니다.

    도구 예산 쪽과 두 가지가 다릅니다.

    1. **턴에 한 번만 묻습니다.** 컨텍스트는 라운드가 쌓이면 거의 모든 발언이
       같은 벽에 부딪힙니다. 발언마다 물으면 토론을 진행할 수 없으므로, 첫
       답(`state.context_grant`)을 그 턴의 나머지에 그대로 씁니다.
    2. **모델의 실제 한도를 넘겨 늘리지 않습니다.** `context_headroom()` 이
       조회한 여유가 상한입니다. 넘겨 올리면 깔끔한 트림이 400 으로 바뀝니다.
    """
    if not asks_human(control):
        return None

    async def arbiter(info: Dict[str, Any]) -> Dict[str, Any]:
        # 이미 이번 턴에 답을 받았으면 다시 묻지 않습니다.
        if state.context_grant is not None:
            return {"granted": state.context_grant, "wrap_up": False}

        async def _open(request) -> None:
            if on_event:
                await on_event({"type": EventType.CONTEXT_WINDOW_EXHAUSTED, **request.describe()})

        request = await control.ask_context_window(
            agent_key=str(info.get("agent_key", "")),
            agent_name=str(info.get("agent_name", "")),
            window=int(info.get("window", 0)),
            used=int(info.get("used", 0)),
            headroom=info.get("headroom"),
            tool_calls=int(info.get("tool_calls", 0)),
            on_open=_open,
        )
        state.context_grant = request.granted
        if on_event:
            await on_event({
                "type": EventType.CONTEXT_WINDOW_RESOLVED,
                "id": request.id,
                "agent_name": request.agent_name,
                "outcome": request.outcome,
                "granted": request.granted,
                "window": int(info.get("window", 0)) + request.granted,
            })
        # 시간이 지나 답을 못 받았으면 접지 않고 생략하며 진행합니다. 사람이
        # 자리에 없다고 해서 토론을 접을 이유는 없습니다.
        return {
            "granted": request.granted,
            "wrap_up": request.outcome == "wrap_up",
        }

    return arbiter


def asking_for(state: DebateState, control: Optional[TurnControl], on_event: Optional[EventCallback]):
    """해당 발언에 `ask__ask_user` 도구를 제공할지 결정합니다. 세션 설정에서 활성화되어 있고 대화형 모드(attended)일 때만 주입합니다 (`app/agents/ask_user.py`)."""
    if not state.ask_user or not asks_human(control):
        return nullcontext()
    return asking(make_asker(control, on_event), state.questions_left)

def make_asker(control: TurnControl, on_event: Optional[EventCallback]) -> Asker:
    """에이전트의 확인 질문 카드를 피드에 띄우고 사용자 답변을 대기하는 핸들러를 생성합니다.

    답변은 도구 실행 결과로 해당 에이전트에 반환되며, 동일한 내용이 개입 메모로 등록되어 후속 발언자들에게도
    고정 기록으로 공유됩니다.
    """
    async def ask(agent: Agent, question: str, options: List[str]) -> Optional[str]:
        async def _open(request) -> None:
            if on_event:
                await on_event({"type": EventType.USER_QUESTION_REQUESTED, **request.describe()})

        request = await control.ask_user_question(
            agent_key=agent.key, agent_name=agent.name, question=question, options=options,
            timeout=QUESTION_WAIT_SECONDS, on_open=_open,
        )
        if on_event:
            await on_event({
                "type": EventType.USER_QUESTION_RESOLVED, "id": request.id, "agent_name": agent.name,
                "outcome": request.outcome, "answer": request.answer,
            })
        if request.answer:
            control.add_note(f"[{agent.name} 의 질문에 대한 답]\n질문: {question}\n답: {request.answer}")
        return request.answer or None

    return ask


def call_options(ctx: EngineContext, speech: LiveSpeech, control: Optional[TurnControl]) -> Dict[str, Any]:
    """발언 하나의 LLM 호출이 함께 쓰는 설정: 도구·한도 질문 통로·컨텍스트 생략 알림·장부.

    본 발언(`SpeechRunner._receive_speech`)과 진단 보완 실행(`speech_evidence`)이 같은 값을 쓰도록 한 곳에서 만듭니다.
    스트리밍·초안·스킬·첨부처럼 본 발언에만 있는 것은 넣지 않습니다.
    """
    state, on_event = speech.state, speech.on_event
    return {
        "project_instructions": state.project_instructions,
        "on_tool_call": speech.on_tool_call,
        "on_tool_start": speech.on_tool_start,
        "session_id": state.session_id,
        "budget_arbiter": budget_arbiter(control, on_event),
        "context_arbiter": context_arbiter(state, speech.agent, control, on_event),
        "on_context_trim": speech.on_context_trim,
        "mcp": ctx.mcp_for(state),
        "tool_gate": ctx.gate_for(state),
        "ledger": state.prompt_ledger,
    }
