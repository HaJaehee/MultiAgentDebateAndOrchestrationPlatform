"""응답 한도에 걸려 잘린 도구 호출.

실제로 겪은 일입니다. System Architect 가 `filesystem__write_file` 로 파일을
통째로 쓰려다 `max_tokens=4096` 에 걸려 인자 JSON 이 `... if path:` 에서 끊겼고,

* `_parse_tool_call` 이 못 읽어 `{"raw": <잘린 원문>}` 으로 넘겼고,
* 도구 서버는 `MCP error -32602: Input validation error` 로 거절했고,
* 그런데 우리는 **그 읽지 못한 JSON 을 그대로 다음 요청에 다시 실어** 보냈습니다.

vLLM 은 그것을 채팅 템플릿에 렌더링하다 400 으로 거절했고, 앞의 게이트웨이가 그
400 을 자기 500 으로 감싸는 바람에 이유는 로그에도 남지 않았습니다.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.agents.base import Agent
from app.agents.llm.caller import LLMCaller
from app.agents.llm.budget import (
    completion_budget_report,
    limit_reached_notice,
    reasoning_heavy_note,
    reasoning_share,
    truncation_advice,
)
from app.agents.llm.tools import file_editing_guidance, file_writing_guidance

# 실제로 끊긴 자리를 그대로 옮긴 인자입니다. 닫히지 않은 문자열이라 파싱되지 않습니다.
TRUNCATED = '{"path": "app/util.py", "content": "def load(path):\n    if path:'

GOOD = '{"path": "a.py", "content": "print(1)"}'


def _agent(**kwargs) -> Agent:
    base = dict(key="architect", name="System Architect", role="Architecture",
                model="fake/model", api_key="k", max_tokens=4096, max_tool_iterations=3)
    base.update(kwargs)
    return Agent(**base)


def _caller() -> LLMCaller:
    caller = LLMCaller()
    caller.mcp_manager = SimpleNamespace(
        get_openai_tools_for_servers=lambda servers: [
            {"type": "function", "function": {"name": "filesystem__write_file", "parameters": {}}}
        ],
        # 인자를 읽지 못한 호출에 도구 서버가 실제로 돌려준 답입니다.
        execute_tool=AsyncMock(return_value=("MCP error -32602: Input validation error", "error")),
    )
    return caller


def _tool_call(arguments: str, call_id: str = "call_1"):
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name="filesystem__write_file", arguments=arguments),
    )


async def _one_tool_turn(arguments: str, finish_reason: str, call_id: str = "call_1"):
    """도구를 한 번 부르고 다음 판에서 끝내는 발언. 나간 요청들을 돌려줍니다.

    두 번째 요청이 관심사입니다 — 거기에 우리가 되돌려 보낸 발언이 들어 있고,
    실제 400 은 그 요청에서 났습니다.
    """
    sent = []

    async def fake_acompletion(**kwargs):
        if kwargs.get("stream"):
            raise RuntimeError("streaming unsupported")   # 비스트리밍 경로로 떨어뜨립니다
        sent.append(kwargs)
        first = len(sent) == 1
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(
                content="파일을 쓰겠습니다." if first else "다시 정리하겠습니다.",
                tool_calls=[_tool_call(arguments, call_id)] if first else None,
                # 프로바이더가 돌려주는 원본. 예전에는 이것이 그대로 다시 나갔습니다.
                model_dump=lambda: {
                    "role": "assistant", "content": "",
                    "tool_calls": [{"id": call_id, "type": "function",
                                    "function": {"name": "filesystem__write_file",
                                                 "arguments": arguments}}],
                },
            ),
            finish_reason=finish_reason if first else "stop",
        )])

    with patch("litellm.acompletion", side_effect=fake_acompletion):
        await _caller().call_agent(_agent(), [{"role": "user", "content": "파일 만들어줘"}])
    return sent


def _assistant_tool_calls(messages):
    return [c for m in messages if m.get("tool_calls") for c in m["tool_calls"]]


# ------------------------------------------------------------------ 되돌려 보내는 모양


@pytest.mark.asyncio
async def test_unreadable_arguments_are_never_sent_back():
    """이것이 400 의 직접 원인이었습니다 — 우리가 못 읽은 JSON 을 상대에게 떠넘겼습니다."""
    sent = await _one_tool_turn(TRUNCATED, "length")

    calls = _assistant_tool_calls(sent[-1]["messages"])
    assert calls, "도구를 부른 발언은 맥락에 남아야 합니다"
    for call in calls:
        arguments = call["function"]["arguments"]
        json.loads(arguments)          # 나가는 인자는 언제나 온전한 JSON
        assert "if path:" not in arguments, "잘린 원문을 되돌려 보내면 안 됩니다"
        assert "_unreadable" in arguments


@pytest.mark.asyncio
async def test_readable_arguments_survive_the_round_trip():
    """정상 호출까지 뭉개면 모델이 자기가 무엇을 했는지 잃습니다."""
    sent = await _one_tool_turn(GOOD, "tool_calls")

    call = _assistant_tool_calls(sent[-1]["messages"])[0]
    assert json.loads(call["function"]["arguments"]) == {"path": "a.py", "content": "print(1)"}
    assert call["function"]["name"] == "filesystem__write_file"


@pytest.mark.asyncio
async def test_the_tool_result_id_matches_the_assistant_turn():
    """id 가 어긋난 tool 결과는 그 자체로 400 입니다.

    `_parse_tool_call` 은 id 가 비면 하나 지어냅니다. 예전에는 `tool` 결과만 그
    지어낸 id 를 쓰고 assistant 쪽은 빈 id 그대로여서 짝이 어긋났습니다.
    """
    sent = await _one_tool_turn(GOOD, "tool_calls", call_id="")

    messages = sent[-1]["messages"]
    offered = {c["id"] for c in _assistant_tool_calls(messages)}
    answered = {m["tool_call_id"] for m in messages if m.get("role") == "tool"}
    assert answered, "도구 결과가 있어야 합니다"
    assert answered <= offered, f"고아 tool 결과: {answered - offered}"
    assert "" not in offered, "빈 id 를 그대로 내보내면 안 됩니다"


# ------------------------------------------------------------------ 모델에게 알리기


@pytest.mark.asyncio
async def test_the_agent_is_told_that_it_was_cut_off():
    """도구 서버의 -32602 만으로는 원인을 알 수 없어 같은 호출을 되풀이합니다."""
    sent = await _one_tool_turn(TRUNCATED, "length")

    told = "\n".join(str(m.get("content")) for m in sent[-1]["messages"])
    assert "출력 잘림" in told
    assert "실행되지 않았습니다" in told, "인자를 못 읽은 호출은 정말로 실행되지 않았습니다"
    assert "4,096" in told, "어느 한도에 걸렸는지 알려야 사람이 조정할 수 있습니다"
    assert "나누어" in told, "다음에 무엇을 하라는 말이 있어야 합니다"


@pytest.mark.asyncio
async def test_unreadable_arguments_are_cut_even_without_length():
    """`finish_reason` 이 `tool_calls` 여도 인자를 못 읽었으면 잘린 것입니다."""
    sent = await _one_tool_turn(TRUNCATED, "tool_calls")

    told = "\n".join(str(m.get("content")) for m in sent[-1]["messages"])
    assert "출력 잘림" in told


@pytest.mark.asyncio
async def test_finish_reason_length_alone_is_enough_to_warn():
    """인자가 닫혀 있어도 한도에 닿았으면 알립니다 — 다만 **사실대로**.

    일부 프로바이더는 잘린 JSON 을 닫아 읽을 수 있게 고쳐 줍니다. 그러면 인자는
    파싱되지만 파일 내용은 중간에서 끝납니다. 그래서 경고는 남깁니다.

    그러나 그 호출은 실제로 실행됐습니다. 예전처럼 "실행되지 않았습니다, 다시
    보내지 마세요" 라고 하면, 모델은 결과를 받아 놓고 정반대의 말을 듣습니다.
    """
    sent = await _one_tool_turn(GOOD, "length")

    told = "\n".join(str(m.get("content")) for m in sent[-1]["messages"])
    assert "응답 한도 도달" in told
    assert "실행되었고" in told
    assert "실행되지 않았습니다" not in told
    assert "출력 잘림" not in told
    # 마지막 호출이 쓰기였으니 끝이 들어갔는지 확인하라는 말은 있어야 합니다.
    assert "filesystem__write_file" in told
    assert "끝까지 들어갔는지" in told


@pytest.mark.asyncio
async def test_a_clean_tool_call_gets_no_truncation_notice():
    sent = await _one_tool_turn(GOOD, "tool_calls")

    told = "\n".join(str(m.get("content")) for m in sent[-1]["messages"])
    assert "출력 잘림" not in told


# ------------------------------------------------------------------ 무엇을 하라고 할지


def _tools(*names):
    return [{"type": "function", "function": {"name": n, "parameters": {}}} for n in names]


def test_with_an_append_tool_it_says_to_append_by_name():
    """`edit_file` 이 있으면 그것을 이름으로 짚어 줍니다."""
    advice = truncation_advice(_tools(
        "filesystem__read_text_file", "filesystem__write_file", "filesystem__edit_file"))
    assert "`filesystem__edit_file` 로 **뒤에 덧붙이세요**" in advice
    # 쓰지 말아야 할 쪽도 이름으로 짚습니다 — 모델이 손에 잡히는 것을 다시 잡습니다.
    assert "`filesystem__write_file` 로 이어쓰려 하면" in advice


def test_with_only_an_overwriting_tool_it_does_not_say_to_split_the_write():
    """이것이 이번 구체화의 핵심입니다.

    공식 filesystem 서버의 `write_file` 은 덮어쓰기입니다. 그걸로 "나누어 쓰라"
    고 하면 앞부분을 매번 다시 써야 해서 호출이 제곱으로 커지고, 나눈 보람도
    없이 같은 한도에 다시 걸립니다.
    """
    advice = truncation_advice(_tools("filesystem__write_file"))
    assert "덮어쓰기" in advice
    assert "여러 파일로 쪼개" in advice
    assert "덧붙이세요" not in advice, "덧붙일 도구가 없는데 덧붙이라고 하면 안 됩니다"


def test_without_file_tools_it_just_says_to_shorten():
    advice = truncation_advice(_tools("memory__search_nodes"))
    assert "짧게" in advice
    assert "파일" not in advice, "가지지도 않은 도구 이야기를 할 이유가 없습니다"


def test_no_tools_at_all_is_not_an_error():
    assert truncation_advice(None)
    assert truncation_advice([])


def test_the_tool_is_found_by_its_name_tail_not_the_server_key():
    """서버 키를 바꿔도 찾아야 합니다 (`memory_write_tool` 과 같은 규칙)."""
    advice = truncation_advice(_tools("myfs__edit_file"))
    assert "`myfs__edit_file`" in advice


@pytest.mark.asyncio
async def test_the_notice_carries_the_advice_for_the_agents_own_tools():
    """고지문에 붙는 조언은 그 발언이 실제로 가진 도구에서 나와야 합니다."""
    sent = []

    async def fake_acompletion(**kwargs):
        if kwargs.get("stream"):
            raise RuntimeError("streaming unsupported")
        sent.append(kwargs)
        first = len(sent) == 1
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(
                content="", tool_calls=[_tool_call(TRUNCATED)] if first else None,
                model_dump=lambda: {"role": "assistant", "content": "", "tool_calls": []},
            ),
            finish_reason="length" if first else "stop",
        )])

    caller = _caller()
    caller.mcp_manager.get_openai_tools_for_servers = lambda servers: _tools(
        "filesystem__write_file", "filesystem__edit_file")

    with patch("litellm.acompletion", side_effect=fake_acompletion):
        await caller.call_agent(_agent(), [{"role": "user", "content": "써줘"}])

    told = "\n".join(str(m.get("content")) for m in sent[-1]["messages"])
    assert "filesystem__edit_file" in told


# ------------------------------------------------------------------ 사람에게 알리기


async def _plain_turn(finish_reason: str, tools=None, max_continuations: int = 0):
    """도구를 부르지 않는 발언 한 번. 돌아온 본문을 돌려줍니다.

    이어받기는 기본으로 끕니다 — 여기서 보려는 것은 "사람에게 남는 표시" 입니다.
    """
    async def fake_acompletion(**kwargs):
        if kwargs.get("stream"):
            raise RuntimeError("streaming unsupported")
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(
                content="## 아키텍처 제안\n\n세 계층으로 나눕니다. 첫째로 게이트웨이가",
                tool_calls=None,
                model_dump=lambda: {"role": "assistant", "content": ""},
            ),
            finish_reason=finish_reason,
        )])

    caller = _caller()
    caller.mcp_manager.get_openai_tools_for_servers = lambda servers: tools or []
    agent = _agent(max_continuations=max_continuations)
    with patch("litellm.acompletion", side_effect=fake_acompletion):
        content, _logs = await caller.call_agent(
            agent, [{"role": "user", "content": "설계해줘"}])
    return content


@pytest.mark.asyncio
async def test_a_truncated_answer_is_marked_for_the_reader():
    """도구 호출이 잘리면 도구 서버가 거절해 주지만, 그냥 긴 글은 아무도 이의를
    제기하지 않습니다. 문장 중간에서 끝난 발언이 그대로 저장되고, 읽는 사람은
    그것이 잘린 것인지 원래 그렇게 끝난 것인지 알 수 없습니다."""
    content = await _plain_turn("length")

    assert "첫째로 게이트웨이가" in content, "받은 만큼은 그대로 남아야 합니다"
    assert "응답 한도" in content and "4,096" in content
    assert "max_tokens" in content, "어느 손잡이를 올려야 하는지 적혀 있어야 합니다"


@pytest.mark.asyncio
async def test_a_complete_answer_gets_no_footer():
    content = await _plain_turn("stop")
    assert "응답 한도" not in content


@pytest.mark.asyncio
async def test_the_footer_does_not_need_tools_to_appear():
    """도구가 아예 없는 에이전트(critic 처럼)도 잘립니다."""
    assert "응답 한도" in await _plain_turn("length", tools=[])


# ------------------------------------------------------------------ 파서


def test_parse_tool_call_reports_whether_it_could_read_the_arguments():
    name, args, call_id, ok = LLMCaller._parse_tool_call(_tool_call(GOOD))
    assert (name, ok) == ("filesystem__write_file", True)
    assert args == {"path": "a.py", "content": "print(1)"}
    assert call_id == "call_1"

    _name, args, _id, ok = LLMCaller._parse_tool_call(_tool_call(TRUNCATED))
    assert ok is False
    assert args == {"raw": TRUNCATED}, "원문은 도구 실행 쪽에 그대로 넘깁니다"


def test_a_missing_id_is_replaced_not_left_empty():
    _name, _args, call_id, ok = LLMCaller._parse_tool_call(_tool_call(GOOD, call_id=""))
    assert ok is True and call_id.startswith("call_")


# ------------------------------------------------------------------ 이어받기


async def _continuing_turn(pieces, finish_reasons, max_continuations=2):
    """조각을 차례로 돌려주는 엔드포인트. `(본문, 나간 요청들)`."""
    sent = []
    turns = list(zip(pieces, finish_reasons))

    async def fake_acompletion(**kwargs):
        if kwargs.get("stream"):
            raise RuntimeError("streaming unsupported")
        sent.append(kwargs)
        piece, finish = turns[min(len(sent) - 1, len(turns) - 1)]
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(
                content=piece, tool_calls=None,
                model_dump=lambda: {"role": "assistant", "content": piece},
            ),
            finish_reason=finish,
        )])

    caller = _caller()
    caller.mcp_manager.get_openai_tools_for_servers = lambda servers: []
    with patch("litellm.acompletion", side_effect=fake_acompletion):
        content, _logs = await caller.call_agent(
            _agent(max_continuations=max_continuations),
            [{"role": "user", "content": "보고서 써줘"}])
    return content, sent


@pytest.mark.asyncio
async def test_a_truncated_report_is_continued_and_joined_without_a_seam():
    """최종 보고서가 문장 중간에서 끊기면 표시만으로는 부족합니다 — 그것이 산출물입니다."""
    content, sent = await _continuing_turn(
        ["세 계층으로 나눕니다. 첫째로 게이트", "웨이가 요청을 받습니다. 끝."],
        ["length", "stop"],
    )

    assert len(sent) == 2, "잘렸으니 한 판 더 불러야 합니다"
    # 빈 줄이 끼면 한 문장이 두 문단으로 갈립니다.
    assert "첫째로 게이트웨이가 요청을 받습니다. 끝." in content
    assert "응답 한도" not in content, "끝까지 받았으면 표시를 붙일 이유가 없습니다"


@pytest.mark.asyncio
async def test_the_continuation_request_shows_the_model_its_own_partial_text():
    content, sent = await _continuing_turn(["앞부분", "뒷부분"], ["length", "stop"])

    second = sent[1]["messages"]
    assert second[-2]["role"] == "assistant" and second[-2]["content"] == "앞부분"
    assert second[-1]["role"] == "user" and "이어쓰기" in second[-1]["content"]
    assert "tools" not in sent[1], "마저 쓰는 자리이지 새로 확인할 자리가 아닙니다"


@pytest.mark.asyncio
async def test_running_out_of_continuations_says_how_many_were_used():
    """`max_tokens` 를 올릴지 `max_continuations` 를 올릴지 사람이 판단해야 합니다."""
    content, sent = await _continuing_turn(
        ["1", "2", "3"], ["length", "length", "length"], max_continuations=2)

    assert len(sent) == 3, "원본 + 이어받기 2회"
    assert "이어받기 2회" in content
    assert "123" in content, "받은 것은 전부 남습니다"


@pytest.mark.asyncio
async def test_continuation_can_be_turned_off():
    content, sent = await _continuing_turn(["앞부분"], ["length"], max_continuations=0)

    assert len(sent) == 1
    assert "응답 한도" in content and "이어받기" not in content


@pytest.mark.asyncio
async def test_a_failed_continuation_keeps_what_was_already_written():
    """이어받기는 발언을 낫게 하려는 것이지, 실패하면 앞의 것까지 버리라는 것이 아닙니다."""
    sent = []

    async def fake_acompletion(**kwargs):
        if kwargs.get("stream"):
            raise RuntimeError("streaming unsupported")
        sent.append(kwargs)
        if len(sent) > 1:
            raise RuntimeError("client error: 400, message='Bad Request'")
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(
                content="여기까지 썼습니다", tool_calls=None,
                model_dump=lambda: {"role": "assistant", "content": ""},
            ),
            finish_reason="length",
        )])

    caller = _caller()
    caller.mcp_manager.get_openai_tools_for_servers = lambda servers: []
    with patch("litellm.acompletion", side_effect=fake_acompletion):
        content, _logs = await caller.call_agent(
            _agent(max_continuations=2), [{"role": "user", "content": "써줘"}])

    assert "여기까지 썼습니다" in content
    assert "응답 한도" in content


@pytest.mark.asyncio
async def test_an_empty_continuation_stops_instead_of_looping():
    content, sent = await _continuing_turn(["앞부분", "   "], ["length", "length"])

    assert len(sent) == 2, "빈 답을 받으면 더 조르지 않습니다"
    assert "앞부분" in content


@pytest.mark.asyncio
async def test_a_debate_turn_that_used_tools_is_continued_too():
    """이어받기는 최종 보고서 전용이 아닙니다.

    `_finish_truncated_answer` 는 **도구 없이 끝나는 판** — 즉 모든 발언의 평범한
    종료점 — 에 걸려 있습니다. 그래서 도구를 쓴 토론 발언도 같은 길로 이어받습니다.

    여기서 확인하는 것은 **어느 조각에 이어 붙는가** 입니다. `segments` 에는 도구를
    부르던 판의 글("파일을 확인합니다.")이 먼저 들어 있고, 잘린 것은 그 다음
    조각입니다. 앞의 것에 붙이면 문단이 뒤섞입니다.
    """
    sent = []

    async def fake_acompletion(**kwargs):
        if kwargs.get("stream"):
            raise RuntimeError("streaming unsupported")
        sent.append(kwargs)
        n = len(sent)
        if n == 1:      # 도구를 부르는 판
            return SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(
                    content="파일을 확인합니다.",
                    tool_calls=[_tool_call(GOOD)],
                    model_dump=lambda: {"role": "assistant", "content": ""},
                ),
                finish_reason="tool_calls")])
        piece = "관측 결과 이 모듈은 세 갈래로 나뉘어" if n == 2 else " 있습니다. 이상입니다."
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(
                content=piece, tool_calls=None,
                model_dump=lambda: {"role": "assistant", "content": piece}),
            finish_reason="length" if n == 2 else "stop")])

    caller = _caller()
    caller.mcp_manager.execute_tool = AsyncMock(return_value=("파일 내용", "success"))
    with patch("litellm.acompletion", side_effect=fake_acompletion):
        content, logs = await caller.call_agent(
            _agent(max_continuations=2), [{"role": "user", "content": "검토해줘"}])

    assert len(sent) == 3, "도구 판 + 잘린 판 + 이어받기 한 판"
    assert len(logs) == 1, "도구 기록은 그대로 남습니다"
    # 잘린 조각에 이어 붙어야 합니다. 도구 판의 글에 붙으면 문단이 뒤섞입니다.
    assert "세 갈래로 나뉘어 있습니다. 이상입니다." in content
    assert "파일을 확인합니다.\n\n관측 결과" in content, "도구 판의 글과는 빈 줄로 갈립니다"
    assert "응답 한도" not in content


# ------------------------------------------------------------------ 잘리기 전에


def test_an_agent_with_file_tools_is_told_the_rule_up_front():
    """사후 수습(`truncation_advice`)만으로는 부족합니다.

    잘린 호출 한 번은 실패한 도구 실행, 낭비된 도구 예산, 되돌려 보낼 수 없는
    인자, 그리고 다시 쓰는 한 판을 뜻합니다. 요즘 코딩 에이전트들이 전체 쓰기
    대신 편집 도구를 주력으로 두는 것과 같은 방향으로, 규칙을 미리 알립니다.
    """
    text = file_writing_guidance(_tools("filesystem__write_file", "filesystem__edit_file"))
    assert text is not None
    assert "`filesystem__edit_file` 로 **뒤에 덧붙이세요.**" in text
    assert "절이나 챕터 단위" in text
    # 크기가 아니라 전략입니다 — 모델은 자기 출력 토큰을 셀 수 없습니다.
    assert "자 이상" not in text and "토큰 이하" not in text


def test_an_overwriting_only_agent_is_told_to_split_into_files():
    text = file_writing_guidance(_tools("filesystem__write_file"))
    assert "덮어쓰기라 이어붙일 수 없습니다" in text
    assert "파일을 여러 개로 나누어" in text
    assert "덧붙이세요" not in text


FS_AND_SANDBOX = (
    "filesystem__write_file", "filesystem__edit_file",
    "sandbox__write_workspace_file", "sandbox__append_workspace_file",
)


def test_a_true_append_tool_wins_over_edit_file_and_pairs_with_its_own_server():
    """`edit_file` 은 찾아 바꾸기라 덧붙이기로 쓰면 첫 일치 위치나 파일 맨 앞에 들어갑니다.

    진짜 덧붙이기(샌드박스 v0.8.0)가 있으면 그것을 짚고, 첫 부분도 **같은 서버**의 쓰기
    도구로 쓰게 합니다 — 서버마다 경로를 읽는 방식이 달라 섞으면 다른 파일이 될 수 있습니다.
    """
    text = file_writing_guidance(_tools(*FS_AND_SANDBOX))
    assert "`sandbox__append_workspace_file` 로 **뒤에 덧붙이세요.**" in text
    assert "먼저 `sandbox__write_workspace_file` 로 첫 부분" in text
    assert "filesystem__edit_file" not in text and "filesystem__write_file" not in text
    assert "파일 끝 몇 줄" in text, "결과의 꼬리 줄을 보고 이어 쓰라고 합니다"

    advice = truncation_advice(_tools(*FS_AND_SANDBOX))
    assert "`sandbox__append_workspace_file` 로 **뒤에 덧붙이세요**" in advice
    assert "`sandbox__write_workspace_file` 로 이어쓰려 하면" in advice


def test_edit_file_is_still_the_fallback_and_gets_no_tail_line():
    text = file_writing_guidance(_tools("filesystem__write_file", "filesystem__edit_file"))
    assert "`filesystem__edit_file` 로 **뒤에 덧붙이세요.**" in text
    assert "파일 끝 몇 줄" not in text, "edit_file 의 결과에는 파일 끝 줄이 나오지 않습니다"
    # 찾아 바꾸기로 덧붙이는 법을 알려 줍니다. 안 그러면 v1.1.2 의 고장이 이 갈래에 그대로 남습니다.
    assert "마지막 여러 줄을 `oldText` 에" in text


def test_a_sandbox_only_agent_writes_and_appends_with_the_sandbox():
    text = file_writing_guidance(_tools("sandbox__write_workspace_file", "sandbox__append_workspace_file"))
    assert "`sandbox__write_workspace_file`" in text and "`sandbox__append_workspace_file`" in text
    assert "여러 개로" not in text, "덧붙일 수 있는데 파일을 쪼개라고 하면 안 됩니다"


def test_an_agent_without_file_tools_gets_nothing():
    """비평가처럼 파일을 만지지 않는 에이전트의 프롬프트는 한 글자도 늘면 안 됩니다."""
    assert file_writing_guidance(_tools("memory__search_nodes")) is None
    assert file_writing_guidance([]) is None
    assert file_writing_guidance(None) is None


def test_the_rule_lands_in_the_system_prompt_only_when_it_applies():
    caller = LLMCaller()
    agent = _agent()

    with_tools = caller.build_system_prompt(
        agent, tools=_tools("filesystem__write_file", "filesystem__edit_file"))
    assert "[파일 쓰기]" in with_tools

    assert "[파일 쓰기]" not in caller.build_system_prompt(agent, tools=_tools("memory__search_nodes"))
    assert "[파일 쓰기]" not in caller.build_system_prompt(agent)


def test_session_instructions_stay_last():
    """세션 지침이 가장 구체적인 지시이므로, 다르게 시키면 그쪽이 뒤에 와야 합니다."""
    prompt = LLMCaller().build_system_prompt(
        _agent(), custom_instructions="파일은 한 번에 쓰세요.",
        tools=_tools("filesystem__write_file", "filesystem__edit_file"))
    assert prompt.index("[파일 쓰기]") < prompt.index("[Session Custom Instructions]")
    assert prompt.index("[기존 파일 고치기]") < prompt.index("[Session Custom Instructions]")


# ------------------------------------------------------------------ 기존 파일 고치기
#
# 큰 파일의 몇 줄을 고치려고 전체를 다시 출력하면 그 시간을 고스란히 기다립니다. 조심시키는 내용이
# 실제 서버의 동작과 맞는지는 `tests/test_edit_file_contract.py` 가 봅니다.


def test_an_agent_with_edit_file_is_told_to_send_only_what_changes():
    text = file_editing_guidance(_tools(
        "filesystem__read_text_file", "filesystem__write_file", "filesystem__edit_file"))
    assert "다시 쓰지 말고 `filesystem__edit_file` 로 **바꿀 부분만**" in text
    assert "먼저 `filesystem__read_text_file` 로 파일을 읽고" in text
    assert "들여쓰기까지 그대로" in text
    assert "처음 일치하는 한 곳만" in text, "되풀이되는 줄의 첫 일치에 끼어든 것이 v1.1.2 의 고장입니다"
    assert "비우면 파일 맨 앞에" in text
    assert "하나도 적용되지 않은" in text, "실패했을 때 무엇을 할지도 알려 줍니다"
    assert "`./workspace/` 는 붙이지 마세요" in text
    # 크기가 아니라 전략입니다 — 모델은 자기 출력 토큰을 셀 수 없습니다.
    assert "자 이상" not in text and "토큰 이하" not in text


@pytest.mark.parametrize("names", [
    (),
    ("memory__search_nodes",),
    ("filesystem__read_text_file",),
    ("filesystem__write_file",),
    ("sandbox__write_workspace_file", "sandbox__append_workspace_file"),
    ("myfs__patch_file",),
])
def test_the_edit_rule_goes_only_to_agents_holding_edit_file(names):
    """없는 도구를 부르라고 시키지 않습니다. 샌드박스만 가진 에이전트의 프롬프트도 늘지 않습니다."""
    assert file_editing_guidance(_tools(*names)) is None
    assert "[기존 파일 고치기]" not in LLMCaller().build_system_prompt(_agent(), tools=_tools(*names))
    assert "edit_file" not in LLMCaller().build_system_prompt(_agent(), tools=_tools(*names))


def test_no_tools_at_all_gets_no_edit_rule():
    assert file_editing_guidance(None) is None


def test_an_agent_with_both_servers_appends_with_the_sandbox_and_edits_with_filesystem():
    """가장 흔한 구성입니다 (coder·critic). 두 지침이 각자의 도구를 짚어야 합니다."""
    prompt = LLMCaller().build_system_prompt(_agent(), tools=_tools(*FS_AND_SANDBOX))
    assert "`sandbox__append_workspace_file` 로 **뒤에 덧붙이세요.**" in prompt
    assert "`filesystem__edit_file` 로 **바꿀 부분만**" in prompt
    assert prompt.index("[파일 쓰기]") < prompt.index("[기존 파일 고치기]")


def test_the_edit_rule_finds_the_tool_by_its_name_tail_and_names_only_held_tools():
    text = file_editing_guidance(_tools("myfs__edit_file", "myfs__read_file"))
    assert "`myfs__edit_file`" in text and "`myfs__read_file`" in text

    text = file_editing_guidance(_tools(
        "filesystem__read_file", "filesystem__read_text_file", "filesystem__edit_file"))
    assert "`filesystem__read_text_file`" in text and "`filesystem__read_file`" not in text

    alone = file_editing_guidance(_tools("filesystem__edit_file", "other__read_text_file"))
    assert "read_text_file" not in alone, "다른 서버의 읽기 도구는 경로 기준이 다를 수 있습니다"
    assert "먼저 파일의 실제 내용을 확인하고" in alone


def test_the_advice_after_a_cut_names_the_edit_tool_only_when_held():
    advice = truncation_advice(_tools(*FS_AND_SANDBOX))
    assert "전체를 다시 보내지 말고 `filesystem__edit_file` 로" in advice

    advice = truncation_advice(_tools("sandbox__write_workspace_file", "sandbox__append_workspace_file"))
    assert "edit_file" not in advice and "일부를 고치던" not in advice
    assert "일부를 고치던" not in truncation_advice(_tools("filesystem__write_file"))


@pytest.mark.asyncio
async def test_the_real_turn_carries_the_rule():
    """`call_agent` 가 도구를 먼저 구해 프롬프트에 넣는지 (순서가 뒤집히면 조용히 빠집니다)."""
    sent = []

    async def fake_acompletion(**kwargs):
        if kwargs.get("stream"):
            raise RuntimeError("streaming unsupported")
        sent.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="알겠습니다.", tool_calls=None,
                                    model_dump=lambda: {"role": "assistant", "content": ""}),
            finish_reason="stop")])

    caller = _caller()
    caller.mcp_manager.get_openai_tools_for_servers = lambda servers: _tools(
        "filesystem__write_file", "filesystem__edit_file")
    with patch("litellm.acompletion", side_effect=fake_acompletion):
        await caller.call_agent(_agent(), [{"role": "user", "content": "문서 써줘"}])

    system = sent[0]["messages"][0]
    assert system["role"] == "system"
    assert "[파일 쓰기]" in system["content"]
    assert "[기존 파일 고치기]" in system["content"]
    assert "filesystem__edit_file" in system["content"]


# ------------------------------------------------------------------ 한도에 닿았지만 인자는 읽힌 호출
#
# 실제로 겪은 일입니다. 로그에 `Truncated tool call ... finish_reason='length',
# tools=['filesystem__read_file']` 가 찍혔습니다. 20토큰짜리 파일 읽기 호출이
# 4,096토큰 한도에 걸릴 리가 없는데 말입니다.
#
# `finish_reason` 은 도구가 아니라 **응답 한 번**의 끝난 이유입니다. 그 응답의 출력
# 예산은 호출 앞의 긴 사고, 추론 모델의 숨은 reasoning, 같은 응답의 다른 호출이
# 먹었고, 파일 읽기 호출은 그 끝에 겨우 들어갔을 뿐입니다. 그런데 우리는
#
# * 멀쩡히 실행된 호출에 "잘려서 실행되지 않았다, 다시 보내지 마라" 고 알렸고,
# * 파일을 읽은 모델에게 "파일을 여러 개로 쪼개 쓰라" 는 조언까지 붙였고,
# * 로그에는 도구 이름만 남겨, 무엇이 예산을 먹었는지 알 방법이 없었습니다.


def _read_turn_caller(tools=None):
    caller = LLMCaller()
    caller.mcp_manager = SimpleNamespace(
        get_openai_tools_for_servers=lambda servers: tools or [
            {"type": "function", "function": {"name": "filesystem__read_file", "parameters": {}}},
            {"type": "function", "function": {"name": "filesystem__write_file", "parameters": {}}},
        ],
        execute_tool=AsyncMock(return_value=("DEBUG = True", "success")),
    )
    return caller


async def _read_turn(finish_reason: str, content: str, reasoning: str = ""):
    sent = []
    read_call = SimpleNamespace(
        id="call_r",
        function=SimpleNamespace(name="filesystem__read_file",
                                 arguments=READ_ARGS),
    )

    async def fake_acompletion(**kwargs):
        if kwargs.get("stream"):
            raise RuntimeError("streaming unsupported")
        sent.append(kwargs)
        first = len(sent) == 1
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(
                content=content if first else "정리했습니다.",
                reasoning_content=reasoning if first else None,
                tool_calls=[read_call] if first else None,
                model_dump=lambda: {"role": "assistant", "content": ""},
            ),
            finish_reason=finish_reason if first else "stop",
        )])

    caller = _read_turn_caller()
    with patch("litellm.acompletion", side_effect=fake_acompletion):
        await caller.call_agent(_agent(), [{"role": "user", "content": "설정 봐줘"}])
    return sent, caller.mcp_manager.execute_tool


READ_ARGS = '{"path": "workspace/app/config.py"}'
LONG_THOUGHT = "Thought 1: 설정 구조를 먼저 본다.\n" * 200


@pytest.mark.asyncio
async def test_a_read_at_the_limit_runs_and_is_not_told_it_did_not():
    sent, execute = await _read_turn("length", LONG_THOUGHT)

    execute.assert_awaited_once()
    told = "\n".join(str(m.get("content")) for m in sent[-1]["messages"])
    assert "DEBUG = True" in told, "읽은 결과는 그대로 전달돼야 합니다"
    assert "응답 한도 도달" in told and "filesystem__read_file" in told
    assert "실행되지 않았습니다" not in told
    assert "출력 잘림" not in told


@pytest.mark.asyncio
async def test_a_read_at_the_limit_gets_no_file_writing_advice():
    """파일을 읽은 모델에게 쪼개 쓰라고 하면, 하지도 않은 일을 고치라는 말이 됩니다."""
    sent, _ = await _read_turn("length", LONG_THOUGHT)

    notice = next(str(m.get("content")) for m in sent[-1]["messages"]
                  if "응답 한도 도달" in str(m.get("content")))
    for advice in ("쪼개", "나누어", "덮어쓰기", "끝까지 들어갔는지"):
        assert advice not in notice, advice
    assert "짧게" in notice, "무엇이 한도를 먹었는지에 대한 대처는 알려야 합니다"


@pytest.mark.asyncio
async def test_a_read_at_the_limit_logs_what_used_the_budget(caplog):
    caplog.set_level("WARNING", logger="app.agents.llm.caller")
    await _read_turn("length", LONG_THOUGHT, reasoning="r" * 5000)

    lines = [r.getMessage() for r in caplog.records if "max_tokens" in r.getMessage()]
    assert len(lines) == 1
    line = lines[0]
    assert "reached max_tokens after readable tool call(s)" in line
    assert "Truncated tool call" not in line, "읽힌 호출을 잘린 호출이라고 적으면 안 됩니다"
    assert f"text={len(LONG_THOUGHT):,} chars" in line
    assert "reasoning=5,000 chars" in line
    assert "prompt≈" in line and "window" in line
    assert f"filesystem__read_file(args {len(READ_ARGS):,} chars)" in line
    # 크기만 적습니다. 사람의 코드·문서·사고가 로그로 새면 안 됩니다.
    assert "Thought" not in line
    assert "workspace/app/config.py" not in line


@pytest.mark.asyncio
async def test_a_cut_call_logs_that_it_was_unreadable(caplog):
    caplog.set_level("WARNING", logger="app.agents.llm.caller")
    await _one_tool_turn(TRUNCATED, "length")

    line = next(r.getMessage() for r in caplog.records if "max_tokens" in r.getMessage())
    assert line.startswith("Truncated tool call from")
    assert f"filesystem__write_file(args {len(TRUNCATED):,} chars, unreadable)" in line
    assert "if path:" not in line


@pytest.mark.asyncio
async def test_a_truncated_answer_logs_its_size_too(caplog):
    caplog.set_level("WARNING", logger="app.agents.llm.caller")
    await _plain_turn("length")

    line = next(r.getMessage() for r in caplog.records if "Truncated answer" in r.getMessage())
    assert "text=" in line and "reasoning=" in line and "prompt≈" in line


def test_the_limit_notice_names_the_last_call_and_only_advises_writes_for_writes():
    tools = _tools("filesystem__write_file", "filesystem__edit_file")

    read = limit_reached_notice(4096, "filesystem__read_file", tools)
    assert "`filesystem__read_file`" in read
    assert "filesystem__edit_file" not in read

    write = limit_reached_notice(4096, "filesystem__write_file", tools)
    assert "끝까지 들어갔는지" in write
    assert "`filesystem__edit_file`" in write, "덧붙이는 도구가 있으면 그 이름을 짚어 줍니다"

    edit = limit_reached_notice(4096, "myfs__edit_file", tools)
    assert "끝까지 들어갔는지" in edit


def test_the_budget_report_reads_every_shape_and_counts_only_sizes():
    message = SimpleNamespace(
        content=[{"type": "text", "text": "가나다"}, {"type": "text", "text": "라"}],
        reasoning_content="생각" * 10,
    )
    raw = [
        {"id": "a", "function": {"name": "fs__read_file", "arguments": '{"path": "x"}'}},
        SimpleNamespace(id="b", function=SimpleNamespace(name="fs__write_file",
                                                         arguments={"path": "y", "content": "z"})),
    ]
    parsed = [("fs__read_file", {"path": "x"}, "a", True),
              ("fs__write_file", {"path": "y", "content": "z"}, "b", True)]

    report = completion_budget_report(message, raw, parsed, prompt_tokens=31200, window=32768)

    assert f"text={len('가나다') + 1 + len('라')} chars" in report   # 블록 두 개를 줄바꿈 하나로 이은 길이
    assert "reasoning=20 chars" in report
    assert "prompt≈31,200 tok (window 32,768)" in report
    assert "fs__read_file(args 13 chars)" in report
    assert "fs__write_file(args 29 chars)" in report   # 딕셔너리 인자는 JSON 으로 잰 길이
    assert "unreadable" not in report


# ------------------------------------------------------------------ 사고가 한도를 먹었을 때


def _msg(reasoning: str = "", text: str = ""):
    return SimpleNamespace(content=text, reasoning_content=reasoning)


def _raw_call(arguments: str):
    return SimpleNamespace(function=SimpleNamespace(name="filesystem__write_file", arguments=arguments))


def test_reasoning_share_on_the_numbers_that_actually_happened():
    """사고 8,605자 + 쓰기 인자 17,672자로 8,192 토큰에 닿았습니다. 사고가 3분의 1."""
    share = reasoning_share(_msg("r" * 8605), [_raw_call("x" * 17672)])
    assert 0.32 < share < 0.34
    assert "약 33%" in reasoning_heavy_note(_msg("r" * 8605), [_raw_call("x" * 17672)])


def test_light_reasoning_adds_nothing():
    """사고가 조금뿐인 모델에게 "생각을 줄이라" 는 소음입니다."""
    assert reasoning_heavy_note(_msg("r" * 800), [_raw_call("x" * 17672)]) == ""


def test_no_reasoning_at_all_adds_nothing():
    assert reasoning_share(_msg(text="본문"), [_raw_call("{}")]) == 0.0
    assert reasoning_heavy_note(_msg(), None) == ""


def test_the_note_is_a_strategy_not_a_size():
    """모델은 자기 출력 토큰을 셀 수 없으므로 크기가 아니라 할 일을 말합니다."""
    note = reasoning_heavy_note(_msg("r" * 9000), [_raw_call("x" * 9000)])
    assert "사고를 짧게" in note
    assert "사고 안에서 미리 써 보지 마세요" in note
    assert "토큰 이하" not in note and "자 이하" not in note


async def _reasoning_tool_turn(arguments: str, finish_reason: str, reasoning: str):
    """사고를 한 뒤 도구를 한 번 부르고 다음 판에서 끝내는 발언. 나간 요청들을 돌려줍니다."""
    sent = []

    async def fake_acompletion(**kwargs):
        if kwargs.get("stream"):
            raise RuntimeError("streaming unsupported")
        sent.append(kwargs)
        first = len(sent) == 1
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(
                content="" if first else "정리했습니다.",
                reasoning_content=reasoning if first else None,
                tool_calls=[_tool_call(arguments)] if first else None,
                model_dump=lambda: {"role": "assistant", "content": ""},
            ),
            finish_reason=finish_reason if first else "stop",
        )])

    caller = _caller()
    caller.mcp_manager.get_openai_tools_for_servers = lambda servers: _tools(
        "filesystem__write_file", "filesystem__edit_file")
    with patch("litellm.acompletion", side_effect=fake_acompletion):
        await caller.call_agent(_agent(), [{"role": "user", "content": "문서 써줘"}])
    return sent


def _told(sent):
    return "\n".join(str(m.get("content")) for m in sent[1]["messages"])


@pytest.mark.asyncio
async def test_a_cut_call_after_heavy_reasoning_is_told_to_think_less():
    """로그 그대로: finish_reason='tool_calls' 인데 인자를 못 읽었고, 사고가 컸습니다."""
    cut = '{"path": "a.md", "content": "' + "x" * 17600
    sent = await _reasoning_tool_turn(cut, "tool_calls", "r" * 8605)

    told = _told(sent)
    assert "출력 잘림" in told
    assert "사고(reasoning)에 썼습니다" in told
    assert "filesystem__edit_file" in told, "나누어 쓰라는 조언도 그대로 있어야 합니다"


@pytest.mark.asyncio
async def test_a_cut_call_after_light_reasoning_is_not_lectured():
    cut = '{"path": "a.md", "content": "' + "x" * 17600
    sent = await _reasoning_tool_turn(cut, "tool_calls", "r" * 500)

    told = _told(sent)
    assert "출력 잘림" in told
    assert "사고(reasoning)에 썼습니다" not in told


@pytest.mark.asyncio
async def test_a_readable_call_at_the_limit_after_heavy_reasoning_gets_the_note_too():
    """인자는 읽혔지만 한도에 닿은 경우도 뿌리가 같습니다."""
    readable = json.dumps({"path": "a.md", "content": "x" * 9000})
    sent = await _reasoning_tool_turn(readable, "length", "r" * 9000)

    told = _told(sent)
    assert "응답 한도 도달" in told
    assert "사고(reasoning)에 썼습니다" in told
