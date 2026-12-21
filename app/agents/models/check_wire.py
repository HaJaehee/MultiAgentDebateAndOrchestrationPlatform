"""모델 적합성 점검(ADR-054)의 요청 보내기와 응답 읽기. 요청은 LLM 게이트 슬롯을 지키며 하나씩 보냅니다."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Mapping, Optional, Tuple

from app.agents.llm import caller as llm_module
from app.agents.llm.connection import STATE_INFO, classify
from app.agents.llm.gate import get_llm_gate
from app.agents.models.status import ModelTarget, probe_kwargs


CHECK_TIMEOUT_SECONDS = 60.0
MODELS_TIMEOUT_SECONDS = 10.0
# 짧은 응답을 확인하는 요청의 출력 한도입니다. 추론 모델은 숨겨진 추론 토큰도 이 한도를 함께 소비하므로 너무 작게 잡지 않습니다.
ANSWER_TOKENS = 512
# 잘림(length) 종료 사유를 반환하는지 확인하는 요청의 출력 한도입니다.
LENGTH_PROBE_TOKENS = 16

GATE_HOLDER = "model-check"


# ---------------------------------------------------------------- 응답 파싱


def field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def first_choice(response: Any) -> Any:
    choices = field(response, "choices") or []
    return choices[0] if choices else None


def text_of(message: Any) -> str:
    content = field(message, "content") or ""
    if isinstance(content, list):  # 콘텐츠 블록 목록으로 반환하는 Provider
        content = "\n".join(
            str(block.get("text") or "") if isinstance(block, Mapping) else str(block) for block in content
        )
    return str(content)


def reasoning_of(message: Any) -> str:
    return str(field(message, "reasoning_content") or "")


def tool_calls_of(message: Any) -> List[Tuple[str, str]]:
    """`(이름, 인자 문자열)` 목록."""
    calls = []
    for call in field(message, "tool_calls") or []:
        function = field(call, "function")
        calls.append((str(field(function, "name") or ""), str(field(function, "arguments") or "")))
    return calls


def usage_tokens(usage: Any) -> int:
    try:
        return int(field(usage, "prompt_tokens") or 0)
    except (TypeError, ValueError):
        return 0


def state_label(exc: BaseException) -> str:
    return STATE_INFO[classify(exc)][0]


# ---------------------------------------------------------------- 요청 보내기


def gate_slot():
    """점검 요청 하나가 쓸 LLM 게이트 슬롯. 서버 전체의 동시 요청 상한(`app.llm_concurrency`)을 지킵니다."""
    return get_llm_gate().slot(GATE_HOLDER)


class Asker:
    """단일 연결에 점검 요청을 보냅니다. 연결 정보는 연결 상태 확인(`probe_kwargs`)과 같으며, LLM 게이트 슬롯 제한을 준수합니다."""

    def __init__(self, target: ModelTarget, timeout_seconds: float) -> None:
        self.target = target
        self.timeout_seconds = timeout_seconds
        self.requests = 0

    def _kwargs(self, messages: List[Dict[str, Any]], max_tokens: int, tools: Optional[List[Dict[str, Any]]],
                tool_choice: str) -> Dict[str, Any]:
        kwargs = probe_kwargs(self.target, self.timeout_seconds)
        kwargs["messages"] = messages
        kwargs["max_tokens"] = max_tokens
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice
        return kwargs

    async def ask(self, messages: List[Dict[str, Any]], *, max_tokens: int = ANSWER_TOKENS,
                  tools: Optional[List[Dict[str, Any]]] = None, tool_choice: str = "auto") -> Any:
        """스트리밍 없이 단건 요청을 보냅니다. 응답 객체를 반환하며, 예외가 발생하면 그대로 전파합니다."""
        kwargs = self._kwargs(messages, max_tokens, tools, tool_choice)
        self.requests += 1
        async with gate_slot():
            return await asyncio.wait_for(llm_module.litellm.acompletion(**kwargs), self.timeout_seconds + 2.0)

    async def stream(self, messages: List[Dict[str, Any]], *, max_tokens: int = ANSWER_TOKENS) -> Tuple[int, int]:
        """실제 발언과 동일한 방식(`stream=True`, 추가 옵션 없음)으로 스트리밍 요청을 보냅니다. `(본문 청크 수, 추론 청크 수)`를 반환합니다.

        스트림 응답의 토큰 사용량은 여기서 확인하지 않습니다. LiteLLM은 서버가 보고하지 않더라도 마지막 청크에 토크나이저로 계산한
        값을 채워 넣으므로, 청크만으로는 서버 보고 여부를 구분할 수 없습니다(1.98 · 1.105에서 확인).
        """
        kwargs = self._kwargs(messages, max_tokens, None, "auto")
        self.requests += 1

        async def consume() -> Tuple[int, int]:
            text_chunks = reasoning_chunks = 0
            response = await llm_module.litellm.acompletion(**kwargs, stream=True)
            async for chunk in response:
                choice = first_choice(chunk)
                delta = field(choice, "delta") if choice is not None else None
                if delta is None:
                    continue
                if field(delta, "content"):
                    text_chunks += 1
                if field(delta, "reasoning_content"):
                    reasoning_chunks += 1
            return text_chunks, reasoning_chunks

        async with gate_slot():
            return await asyncio.wait_for(consume(), self.timeout_seconds + 2.0)
