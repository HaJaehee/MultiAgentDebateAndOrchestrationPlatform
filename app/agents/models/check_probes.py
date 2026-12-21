"""모델 적합성 점검(ADR-054)의 점검 항목들. 각 항목은 응답 구조만 보고 결정적으로 판정합니다 (`check.check_target`)."""

from __future__ import annotations

import asyncio
import base64
import logging
import struct
import zlib
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import httpx

from app.agents.llm import caller as llm_module
from app.agents.llm.decision import DecisionCaller, DecisionQuestion
from app.agents.llm.recovery import find_leaked_tool_call
from app.agents.llm.tool_calls import ToolCallMixin
from app.agents.llm.tool_loading import catalog_tool, is_load_tool, tool_loading_guidance
from app.agents.models.check_profile import (
    AgentUse,
    CheckResult,
    FAIL,
    INFO,
    OK,
    RECOMMENDED_REASONING_MAX_TOKENS,
    SET_DROP_IMAGE,
    SET_MAX_CONTEXT_WINDOW,
    SET_MAX_TOKENS,
    SET_TOOL_LOADING,
    SKIP,
    Suggestion,
    WARN,
)
from app.agents.models.check_wire import (
    ANSWER_TOKENS,
    LENGTH_PROBE_TOKENS,
    MODELS_TIMEOUT_SECONDS,
    Asker,
    field,
    first_choice,
    gate_slot,
    reasoning_of,
    state_label,
    text_of,
    tool_calls_of,
    usage_tokens,
)
from app.agents.models.status import ModelTarget, safe_detail

logger = logging.getLogger(__name__)


PROBE_TOOL_NAME = "probe__lookup_code"
PROBE_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": PROBE_TOOL_NAME,
        "description": "[probe] Looks up the meaning of a short code. Use it whenever a code must be resolved.",
        "parameters": {
            "type": "object",
            "properties": {"code": {"type": "string", "description": "The code to look up, e.g. A7"}},
            "required": ["code"],
        },
    },
}
PROBE_CODE = "A7"
PROBE_MEANING = "청록 등대"


# ---------------------------------------------------------------- 검사 (생성형 연결)


def judge_answer(response: Any) -> Tuple[CheckResult, CheckResult]:
    """첫 응답 하나로 '기본 응답'과 '추론과 본문'을 함께 점검합니다."""
    choice = first_choice(response)
    message = field(choice, "message")
    finish = str(field(choice, "finish_reason") or "")
    text, reasoning = text_of(message).strip(), reasoning_of(message).strip()
    usage_note = "사용량 보고됨" if usage_tokens(field(response, "usage")) else "사용량 보고 없음(토큰은 추정치로 기록)"

    if text:
        right = "42" in text
        answer = CheckResult(
            "answer", "기본 응답", OK if right else INFO,
            f"응답했습니다 · {usage_note}" if right
            else f"응답은 왔지만 기대한 답(42)이 없습니다 · {usage_note}",
        )
    else:
        answer = CheckResult("answer", "기본 응답", WARN, f"본문이 비어 있습니다 (finish_reason={finish or '없음'}) · {usage_note}")

    if not text and reasoning:
        if finish == "length":
            reason = CheckResult(
                "reasoning", "추론과 본문", WARN,
                f"추론이 응답 한도({ANSWER_TOKENS} 토큰)를 모두 소진해 본문이 비어 있습니다(추론 {len(reasoning):,}자).",
                (Suggestion(
                    f"이 모델은 숨겨진 추론 토큰도 max_tokens 한도를 함께 사용합니다. max_tokens를 {RECOMMENDED_REASONING_MAX_TOKENS:,} 이상으로 설정하세요.",
                    SET_MAX_TOKENS, RECOMMENDED_REASONING_MAX_TOKENS,
                ),),
            )
        else:
            reason = CheckResult(
                "reasoning", "추론과 본문", WARN,
                f"답변이 추론 필드(reasoning_content {len(reasoning):,}자)에만 있고 본문은 비어 있습니다.",
                (Suggestion(
                    "서버의 reasoning parser가 사고 종료 마커를 찾지 못하는 것으로 보입니다. 서버의 파서 설정을 확인하세요"
                    "(vLLM: --reasoning-parser). MADO는 결론 마커가 있으면 추론에서 답을 추출하지만, 그만큼 재질의가 발생할 수 있습니다."
                ),),
            )
    elif "<think>" in text or "</think>" in text:
        reason = CheckResult(
            "reasoning", "추론과 본문", WARN,
            "추론 내용이 본문에 섞여 반환됩니다(<think> 태그). 사고 과정이 발언과 다음 발언자의 프롬프트에 그대로 포함됩니다.",
            (Suggestion("서버가 추론을 reasoning_content로 분리해 반환하도록 reasoning parser를 활성화하세요(vLLM: --reasoning-parser)."),),
        )
    elif reasoning:
        reason = CheckResult("reasoning", "추론과 본문", OK, f"추론이 본문과 분리되어 반환됩니다(추론 {len(reasoning):,}자).")
    else:
        reason = CheckResult("reasoning", "추론과 본문", OK, "추론을 별도 필드로 반환하지 않는 모델입니다.")
    return answer, reason


async def check_stream(asker: Asker) -> CheckResult:
    title = "스트리밍"
    try:
        text_chunks, reasoning_chunks = await asker.stream(
            [{"role": "user", "content": "하나부터 다섯까지 한글로 세어 주세요."}]
        )
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            "stream", title, WARN,
            f"스트리밍 요청이 실패했습니다({state_label(exc)}). MADO가 발언마다 비스트리밍으로 재요청하게 되어 "
            "답변이 한꺼번에 표시되고 매 발언마다 실패 요청이 한 건씩 추가됩니다.",
            detail=safe_detail(exc, asker.target),
        )
    if not text_chunks and not reasoning_chunks:
        return CheckResult("stream", title, WARN, "스트림은 열렸지만 텍스트 청크가 수신되지 않았습니다.")
    return CheckResult(
        "stream", title, OK,
        f"스트리밍 청크가 정상 수신됩니다(본문 {text_chunks}개"
        + (f", 추론 {reasoning_chunks}개" if reasoning_chunks else "") + ").",
    )


async def check_length(asker: Asker) -> CheckResult:
    title = "잘림 알림"
    try:
        response = await asker.ask(
            [{"role": "user", "content": "1부터 200까지의 수를 한 줄에 하나씩 모두 쓰세요."}],
            max_tokens=LENGTH_PROBE_TOKENS,
        )
    except Exception as exc:  # noqa: BLE001
        return CheckResult("length", title, SKIP, f"요청이 실패했습니다({state_label(exc)}).",
                           detail=safe_detail(exc, asker.target))
    finish = str(field(first_choice(response), "finish_reason") or "")
    if finish == "length":
        return CheckResult("length", title, OK, "출력 한도에서 잘리면 finish_reason='length'로 알려 줍니다.")
    return CheckResult(
        "length", title, WARN,
        f"출력 한도 {LENGTH_PROBE_TOKENS} 토큰에서 종료되었지만 finish_reason='{finish or '없음'}'입니다. "
        "잘린 응답 이어 쓰기와 '여기서 잘렸습니다' 안내가 동작하지 않아, 중단된 발언이 정상 완료된 것처럼 기록됩니다.",
        (Suggestion("max_tokens를 넉넉하게 설정해 잘림 발생을 줄이세요. 서버나 게이트웨이가 finish_reason을 변경하는지도 확인하세요."),),
    )


async def check_roles(asker: Asker) -> CheckResult:
    title = "연속된 user 메시지"
    try:
        await asker.ask([
            {"role": "user", "content": "기억할 낱말: 바다"},
            {"role": "user", "content": "방금 낱말을 한 번만 그대로 쓰세요."},
        ])
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            "roles", title, INFO,
            f"동일한 역할(role)의 메시지가 연속되면 거절합니다({state_label(exc)}). MADO는 연속 메시지를 병합해 전송하므로 실제 토론에는 영향이 없습니다.",
            detail=safe_detail(exc, asker.target),
        )
    return CheckResult("roles", title, OK, "동일한 역할의 메시지가 연속되어도 정상 처리합니다.")


def _tool_prompt() -> List[Dict[str, Any]]:
    return [{
        "role": "user",
        "content": (
            f"도구 {PROBE_TOOL_NAME}를 code=\"{PROBE_CODE}\"로 호출하세요. "
            "결과를 받으면 그 뜻을 그대로 한 줄로 답하세요."
        ),
    }]


async def check_tools(asker: Asker) -> Tuple[CheckResult, Optional[Dict[str, Any]]]:
    """도구 호출이 `tool_calls`로 반환되는지 점검합니다. 정상 반환 시 해당 어시스턴트 턴을 실제 루프 형식으로 함께 반환합니다."""
    title = "도구 호출"
    parser_hint = Suggestion(
        "서버의 도구 호출 옵션과 파서가 이 모델의 형식과 맞는지 확인하세요"
        "(vLLM: --enable-auto-tool-choice --tool-call-parser <모델 형식>)."
    )
    try:
        response = await asker.ask(_tool_prompt(), tools=[PROBE_TOOL])
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            "tools", title, FAIL,
            f"도구 정의가 포함된 요청을 받지 못합니다({state_label(exc)}). 이 연결을 사용하는 에이전트는 MCP 도구를 쓸 수 없습니다.",
            (parser_hint,), detail=safe_detail(exc, asker.target),
        ), None
    message = field(first_choice(response), "message")
    raw_calls = field(message, "tool_calls") or []
    if raw_calls:
        # 실제 루프와 동일한 파서(`_parse_tool_call`)를 사용합니다. 여기서 파싱되면 실제 토론에서도 파싱됩니다.
        parsed = [ToolCallMixin._parse_tool_call(call) for call in raw_calls]  # noqa: SLF001
        name, arguments, _call_id, readable = parsed[0]
        if not readable:
            size = len(str(arguments.get("raw", "")))
            return CheckResult("tools", title, WARN,
                               f"tool_calls로 반환되었으나 인자가 JSON 형식이 아닙니다(인자 {size}자).", (parser_hint,)), None
        if name == PROBE_TOOL_NAME and arguments.get("code") == PROBE_CODE:
            turn = ToolCallMixin._assistant_turn(message, parsed)  # noqa: SLF001
            return CheckResult("tools", title, OK, "도구 호출이 tool_calls로 반환되고 인자도 정상적으로 파싱됩니다."), turn
        return CheckResult("tools", title, WARN, "tool_calls로 반환되었으나 도구 이름 또는 인자가 요청과 일치하지 않습니다."), None
    if find_leaked_tool_call(text_of(message)) is not None:
        return CheckResult(
            "tools", title, FAIL,
            "도구 호출이 본문 텍스트로 새어 나옵니다. 서버가 tool_call로 파싱하지 못해 도구가 실행되지 않습니다.",
            (parser_hint,),
        ), None
    return CheckResult(
        "tools", title, WARN, "도구를 호출하지 않고 일반 텍스트로 응답했습니다. 도구가 필요한 작업에서도 도구를 부르지 않을 수 있습니다.",
    ), None


async def check_tool_result(asker: Asker, assistant_turn: Dict[str, Any]) -> CheckResult:
    """도구 결과가 포함된 대화를 `tool_choice="none"`으로 마무리합니다(`_wrap_up_without_tools`와 동일한 형식).

    assistant 턴은 임의로 만들지 않고 **방금 모델이 반환한 응답**을 실제 루프 방식(`_assistant_turn`)으로 되돌려 넣습니다.
    일부 추론 모델(예: DeepSeek thinking mode)은 도구 호출 턴의 `reasoning_content`를 다음 요청에 그대로 전달받아야 하므로,
    수동으로 구성한 턴을 넣으면 정상 모델에서도 요청이 거절될 수 있습니다.
    """
    title = "도구 결과 뒤 마무리"
    messages = [*_tool_prompt(), assistant_turn]
    for call in assistant_turn.get("tool_calls") or []:
        messages.append({
            "role": "tool", "tool_call_id": call["id"], "name": call["function"]["name"],
            "content": f"{PROBE_CODE} = {PROBE_MEANING}",
        })
    try:
        response = await asker.ask(messages, tools=[PROBE_TOOL], tool_choice="none")
    except Exception as exc:  # noqa: BLE001
        first = safe_detail(exc, asker.target)
        try:
            await asker.ask(messages, tools=[PROBE_TOOL], tool_choice="auto")
        except Exception as again:  # noqa: BLE001
            return CheckResult(
                "tool_result", title, FAIL,
                f"도구 결과가 포함된 대화를 처리하지 못합니다({state_label(again)}). 도구를 한 번 호출한 뒤의 후속 발언이 모두 실패합니다.",
                detail=safe_detail(again, asker.target),
            )
        return CheckResult(
            "tool_result", title, WARN,
            f"tool_choice='none'을 지원하지 않습니다({state_label(exc)}). 도구 한도에 도달한 발언의 마무리와 "
            "잘린 응답 이어 쓰기가 실패합니다.",
            detail=first,
        )
    message = field(first_choice(response), "message")
    if tool_calls_of(message):
        return CheckResult("tool_result", title, WARN,
                           "tool_choice='none'인데도 도구를 다시 호출했습니다. 마무리 단계에서 호출된 도구는 실행되지 않고 무시됩니다.")
    if PROBE_MEANING.split()[0] in text_of(message):
        return CheckResult("tool_result", title, OK, "도구 결과를 읽고 응답하며, tool_choice='none'을 준수합니다.")
    return CheckResult("tool_result", title, INFO, "요청은 수락했지만 응답에 도구 결과가 반영되지 않았습니다.")


async def check_catalog(asker: Asker) -> CheckResult:
    """지연 로딩 목록(ADR-039)을 읽고 도구를 불러오는지 확인합니다. 실제 발언과 동일한 목록 도구 및 시스템 안내를 사용합니다."""
    title = "도구 목록에서 불러오기"
    tools = [catalog_tool([PROBE_TOOL])]
    messages = [
        {"role": "system", "content": tool_loading_guidance(tools) or ""},
        {"role": "user", "content": f"코드 {PROBE_CODE}의 뜻을 도구로 조회해 주세요."},
    ]
    try:
        response = await asker.ask(messages, tools=tools)
    except Exception as exc:  # noqa: BLE001
        return CheckResult("catalog", title, SKIP, f"요청이 실패했습니다({state_label(exc)}).",
                           detail=safe_detail(exc, asker.target))
    names = [name for name, _ in tool_calls_of(field(first_choice(response), "message"))]
    if any(is_load_tool(name) for name in names):
        return CheckResult("catalog", title, OK, "도구 목록을 읽고 필요한 도구를 불러옵니다.")
    if PROBE_TOOL_NAME in names:
        return CheckResult("catalog", title, OK, "목록의 도구를 곧바로 호출했습니다. MADO는 이 호출도 실행하고 도구 정의를 함께 로드합니다.")
    return CheckResult(
        "catalog", title, WARN,
        "목록에 있는 도구를 불러오지 않았습니다. 지연 로딩이 켜져 있으면 이 모델은 목록 내 도구를 없는 것으로 인식할 수 있습니다.",
        (Suggestion(
            "이 모델을 주로 사용한다면 tool_loading.enabled를 false로 설정해 모든 도구 정의를 처음부터 포함하거나, "
            "자주 쓰는 도구를 tool_loading.core_tools에 추가하세요.",
            SET_TOOL_LOADING, False,
        ),),
    )


def _red_png(size: int = 32) -> bytes:
    """단색(빨강) PNG 이미지를 생성합니다. 표준 라이브러리만 사용합니다."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    row = b"\x00" + b"\xff\x00\x00" * size
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(row * size))
        + chunk(b"IEND", b"")
    )


async def check_image(asker: Asker, uses: Sequence[AgentUse]) -> CheckResult:
    title = "이미지 입력"
    takers = [use.name for use in uses if use.takes_images]
    drop = (Suggestion(
        f"이 연결을 사용하는 {', '.join(takers)}의 입력 모달리티(allowed_modalities)에서 이미지를 비활성화하세요. 켜 두면 첨부 이미지가 전달되지 않거나 발언 요청이 거절될 수 있습니다.",
        SET_DROP_IMAGE, False,
    ),) if takers else ()
    data = base64.b64encode(_red_png()).decode("ascii")
    try:
        response = await asker.ask([{"role": "user", "content": [
            {"type": "text", "text": "이 이미지는 한 가지 색으로만 칠해져 있습니다. 그 색 이름을 영어 한 단어로 답하세요."},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}},
        ]}])
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            "image", title, WARN if takers else INFO,
            f"이미지가 포함된 요청을 처리하지 못합니다({state_label(exc)}).",
            drop, detail=safe_detail(exc, asker.target),
        )
    if "red" in text_of(field(first_choice(response), "message")).lower():
        return CheckResult("image", title, OK, "이미지를 입력받아 내용을 인식합니다.")
    return CheckResult(
        "image", title, WARN if takers else INFO,
        "요청은 수락되었지만 이미지 내용을 인식하지 못했습니다. 중간 경로(게이트웨이·LiteLLM)에서 이미지가 누락되었을 수 있습니다.",
        drop,
    )


def _bare_model(model: str) -> str:
    return model.split("/", 1)[1] if "/" in model else model


async def _server_window(target: ModelTarget, transport: Optional[httpx.AsyncBaseTransport]) -> Optional[int]:
    """서버가 알려 주는 컨텍스트 창 크기입니다. OpenAI 호환 `/models` 응답의 `max_model_len`(vLLM 등)을 우선 읽고, 없으면 LiteLLM 모델 정보를 조회합니다."""
    if target.api_base:
        headers = {"Authorization": f"Bearer {target.api_key}"} if (target.api_key or "").strip() else {}
        headers.update(dict(target.extra_headers))
        try:
            async with httpx.AsyncClient(timeout=MODELS_TIMEOUT_SECONDS, transport=transport) as client:
                reply = await client.get(target.api_base.rstrip("/") + "/models", headers=headers)
            entries = reply.json().get("data") if reply.status_code == 200 else None
        except Exception:  # noqa: BLE001 - 창 크기를 조회하지 못하더라도 점검 실패로 처리하지 않습니다
            entries = None
        wanted = {target.model, _bare_model(target.model)}
        for entry in entries or []:
            if not isinstance(entry, Mapping) or entry.get("id") not in wanted:
                continue
            for name in ("max_model_len", "context_length", "context_window", "max_context_length"):
                try:
                    value = int(entry.get(name) or 0)
                except (TypeError, ValueError):
                    value = 0
                if value > 0:
                    return value
        return None
    try:
        info = llm_module.litellm.get_model_info(target.model)
        value = int(info.get("max_input_tokens") or 0)
        return value or None
    except Exception:  # noqa: BLE001
        return None


async def check_window(
    target: ModelTarget, uses: Sequence[AgentUse], transport: Optional[httpx.AsyncBaseTransport],
) -> CheckResult:
    title = "컨텍스트 창"
    window = await _server_window(target, transport)
    if window is None:
        return CheckResult(
            "window", title, SKIP,
            "서버가 컨텍스트 창 크기를 제공하지 않습니다. 모델 카드의 값을 max_context_window에 직접 맞춰 주세요 — "
            "설정값이 실제 한도보다 크면 MADO가 컨텍스트를 줄이기 전에 서버가 먼저 요청을 거절합니다.",
        )
    over = [use for use in uses if use.max_context_window > window]
    if over:
        names = ", ".join(f"{use.name}({use.max_context_window:,})" for use in over)
        return CheckResult(
            "window", title, FAIL,
            f"서버의 컨텍스트 창은 {window:,} 토큰인데 에이전트 설정이 더 큽니다: {names}. 긴 토론에서 MADO가 컨텍스트를 축소하기 전에 서버가 요청을 거절합니다.",
            (Suggestion(f"max_context_window를 {window:,} 이하로 낮추세요.", SET_MAX_CONTEXT_WINDOW, window),),
        )
    if not uses:
        return CheckResult("window", title, INFO, f"서버의 컨텍스트 창은 {window:,} 토큰입니다. 이 연결을 사용하는 에이전트가 없어 비교할 설정이 없습니다.")
    return CheckResult("window", title, OK, f"서버의 컨텍스트 창({window:,} 토큰) 범위 내에 에이전트 설정이 들어 있습니다.")


# ---------------------------------------------------------------- 검사 (결정 LLM)

_S1_QUESTIONS: Dict[str, DecisionQuestion] = {
    "noul": DecisionQuestion(type="noul", instructions="이 보고는 좋은 소식인가?"),
    "choice": DecisionQuestion(type="choice", instructions="다음에 할 일을 고르시오.", criteria=("go", "stop"),
                               choice_notes=("계속 진행한다", "멈춘다")),
    "score": DecisionQuestion(type="score", instructions="이 보고의 확실함은 어느 정도인가?", criteria=("낮음", "보통", "높음")),
}
_S1_STATE = "테스트 12건이 모두 통과했고 남은 결함은 없다."


async def check_system1(
    target: ModelTarget, timeout_seconds: float, transport: Optional[httpx.AsyncBaseTransport],
) -> List[CheckResult]:
    titles = {"noul": "예/아니오 확률 (noul)", "choice": "선택지 (choice)", "score": "점수 (score)"}
    cfg = target.decision_cfg.model_copy(update={"timeout": timeout_seconds})
    try:
        async with gate_slot():
            response = await asyncio.wait_for(
                DecisionCaller(transport)._evaluate_unthrottled(cfg, _S1_STATE, _S1_QUESTIONS),  # noqa: SLF001
                timeout_seconds + 2.0,
            )
    except Exception as exc:  # noqa: BLE001
        failed = CheckResult("systemone", "결정 LLM 응답", FAIL, f"요청이 실패했습니다({state_label(exc)}).",
                             detail=safe_detail(exc, target))
        return [failed, *(CheckResult(f"s1_{key}", title, SKIP, "응답이 없어 확인하지 못했습니다.") for key, title in titles.items())]

    results = [CheckResult("systemone", "결정 LLM 응답", OK, f"단일 요청으로 질문 {len(_S1_QUESTIONS)}건에 응답했습니다.")]
    noul = response.answers.get("noul")
    results.append(
        CheckResult("s1_noul", titles["noul"], OK, "0과 1 사이의 확률을 반환합니다.")
        if noul is not None and noul.noul is not None and 0.0 <= noul.noul <= 1.0
        else CheckResult("s1_noul", titles["noul"], FAIL,
                         "확률을 읽지 못했습니다. 발언자 선정·gate 분기·서브 토론 판정이 모두 '아니오' 쪽으로 치우칩니다.")
    )
    choice = response.answers.get("choice")
    criteria = _S1_QUESTIONS["choice"].criteria or ()
    if choice is None or choice.choice not in criteria:
        results.append(CheckResult("s1_choice", titles["choice"], FAIL, "선택지 이름으로 응답하지 않았습니다."))
    elif not choice.probabilities or not set(choice.probabilities) <= set(criteria):
        results.append(CheckResult("s1_choice", titles["choice"], WARN, "선택지는 반환했으나 선택지별 확률이 없거나 이름이 일치하지 않습니다."))
    else:
        results.append(CheckResult("s1_choice", titles["choice"], OK, "선택지와 선택지별 확률을 모두 반환합니다."))
    score = response.answers.get("score")
    results.append(
        CheckResult("s1_score", titles["score"], OK, "점수를 반환합니다.")
        if score is not None and score.score is not None
        else CheckResult("s1_score", titles["score"], FAIL, "점수를 읽지 못했습니다.")
    )
    return results
