"""도구 시작 이벤트(`TOOL_STARTED`)의 약속.

끝(`TOOL_EXECUTED`)만 알리면 30초 걸리는 도구가 도는 동안 화면은 무엇을 하는지 보여 줄 수 없습니다. 시작을 알리고
그 시각을 도구 기록에 남기되, 도구 실행·이어 가기에는 아무 영향이 없어야 합니다.

1. 도구 루프: 보안 판정을 통과한 뒤, 실행 직전에 한 번. 실행하지 않은 호출은 시작 없이 끝만 옵니다.
2. 알림이 실패해도 도구는 실행되고, 취소는 그대로 올라가며, 초안의 모양은 그대로입니다.
3. 발언: 자기 발언 id 로 알리고, 끝난 도구의 기록에 시작 시각을 적습니다. 실행되지 않은 호출은 비워 둡니다. 자문받는
   동료의 도구는 알리지 않습니다.
4. 스냅샷: 도는 도구가 발언마다 하나 보이고, 끝·발언 확정·턴의 끝·취소에서 걷힙니다.
5. 이 이벤트를 모르는 화면은 아무것도 바꾸지 않습니다.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from app.agents.consultation import CONSULT_AGENT_TOOL, consultation_scope, run_consultation_tool
from app.agents.llm.caller import LLMCaller
from app.common.events import TURN_END_EVENTS, WAITING_EVENTS, EventType
from app.common.timestamps import as_utc
from app.easy.loop import LoopTimeline
from app.orchestration.graphs.graph_run import GraphRunTracker
from app.orchestration.run.runner import DebateRunner
from app.orchestration.run.turn_run import TurnRun
from app.ui.components.chat_feed.common import apply_speech_event
from app.ui.components.sidebar import event_changes_session_list
from app.ui.focus.filter import FocusFilter
from tests.fake_llm import FakeLLMCaller
from tests.test_agent_consultation import DummyLLMCaller, _agent
from tests.test_resilience import _engine, _make_session
from tests.test_speech_edges import LOG, _speak
from tests.test_turn_restore import _coder, _DiskMCP, _install

# =============================================================== 1·2. 도구 루프

WRITE = ("write_file", {"path": "a.py", "content": "print('둘')\n"})
DENIED = ("write_file", {"path": "deny.py", "content": "x"})
BROKEN = ("write_file", {"path": "boom.py", "content": "x"})
UNNAMED = ("", {})


class _Timeline(_DiskMCP):
    """게이트·시작·실행·끝이 일어난 순서를 적는 런타임 겸 문지기."""

    def __init__(self, workspace):
        super().__init__(workspace)
        self.seen: List[tuple] = []

    async def execute_tool(self, name, args, scope=None, actor=None):
        self.seen.append(("run", args["path"]))
        if args["path"] == "boom.py":
            raise RuntimeError("서버가 죽었습니다")
        return await super().execute_tool(name, args, scope, actor)

    async def check(self, agent, name, args, mcp, tainted_by=()):
        self.seen.append(("gate", args["path"]))
        allowed = args["path"] != "deny.py"
        return SimpleNamespace(allowed=allowed, output="거부", status="denied", audit={})

    def filter_tools(self, key, tools, mcp):
        return tools

    async def on_tool_start(self, call):
        self.seen.append(("start", call["tool_name"]))

    async def on_tool_call(self, call_log):
        self.seen.append(("end", call_log["status"]))


async def _loop(monkeypatch, workspace, calls, **options):
    sent = _install(monkeypatch, [{"content": "고칩니다", "calls": calls}, {"content": "완료"}])
    mcp = _Timeline(workspace)
    options.setdefault("on_tool_start", mcp.on_tool_start)
    content, logs = await LLMCaller(mcp_manager=mcp).call_agent(
        _coder(), [{"role": "user", "content": "구현"}], on_tool_call=mcp.on_tool_call, tool_gate=mcp, **options,
    )
    return mcp, content, logs, sent


@pytest.mark.asyncio
async def test_a_start_comes_after_the_gate_and_right_before_the_run(monkeypatch, tmp_path):
    mcp, _, _, _ = await _loop(monkeypatch, tmp_path, [WRITE, BROKEN])
    assert mcp.seen == [
        ("gate", "a.py"), ("start", "write_file"), ("run", "a.py"), ("end", "success"),
        ("gate", "boom.py"), ("start", "write_file"), ("run", "boom.py"), ("end", "error"),
    ]


@pytest.mark.asyncio
async def test_a_call_that_never_ran_has_an_end_but_no_start(monkeypatch, tmp_path):
    mcp, _, _, _ = await _loop(monkeypatch, tmp_path, [DENIED, UNNAMED])
    assert mcp.seen == [("gate", "deny.py"), ("end", "denied"), ("end", "error")]


@pytest.mark.asyncio
async def test_a_failing_start_notice_does_not_stop_the_tool(monkeypatch, tmp_path):
    async def dead_screen(call):
        raise RuntimeError("The parent element this slot belongs to has been deleted.")

    mcp, content, logs, _ = await _loop(monkeypatch, tmp_path, [WRITE], on_tool_start=dead_screen)
    assert content.endswith("완료") and logs[0]["status"] == "success"
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == WRITE[1]["content"]


@pytest.mark.asyncio
async def test_a_cancel_during_the_start_notice_goes_up_and_nothing_runs(monkeypatch, tmp_path):
    async def cancelled(call):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await _loop(monkeypatch, tmp_path, [WRITE], on_tool_start=cancelled)
    assert not (tmp_path / "a.py").exists()


@pytest.mark.asyncio
async def test_listening_to_starts_changes_neither_the_requests_nor_the_drafts(monkeypatch, tmp_path):
    async def record(**options) -> tuple:
        (tmp_path / "a.py").unlink(missing_ok=True)
        drafts: List[str] = []

        async def checkpoint(state):
            drafts.append(json.dumps(state, ensure_ascii=False, sort_keys=True))

        _, content, logs, sent = await _loop(
            monkeypatch, tmp_path, [WRITE, DENIED, BROKEN], checkpoint=checkpoint, **options,
        )
        return content, logs, sent, drafts

    silent = await record(on_tool_start=None)
    assert silent[3], "비교할 초안이 있어야 합니다"
    assert await record() == silent


# =============================================================== 3. 발언


@pytest.mark.asyncio
async def test_a_speech_announces_the_start_under_its_own_id():
    async def call_agent(agent, messages, instructions, *, on_tool_start, on_tool_call, **_):
        await on_tool_start({"tool_name": LOG["tool_name"]})
        await on_tool_call(dict(LOG))
        await on_tool_start({"tool_name": "filesystem__list_directory"})
        return "끝", [dict(LOG)]

    message, events, _, rows = await _speak(call_agent)

    about_tools = [e for e in events if e["type"] in (EventType.TOOL_STARTED, EventType.TOOL_EXECUTED)]
    assert [str(e["type"]) for e in about_tools] == ["tool_started", "tool_executed", "tool_started"]
    assert about_tools[0] == {
        "type": EventType.TOOL_STARTED, "message_id": message.id, "agent_key": "coder", "agent_name": "Coder",
        "tool_name": LOG["tool_name"],
    }
    json.dumps(about_tools[0])
    assert [t.tool_name for t in rows["tools"]] == [LOG["tool_name"]], "끝난 도구만 기록합니다"


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [(), (1,)], ids=["recorded at once", "recorded with the speech"])
async def test_the_record_keeps_when_the_tool_started(fail):
    """도구 기록을 곧바로 남기지 못해 발언과 함께 저장할 때도 시작 시각은 같습니다."""
    moments: List[datetime] = []

    async def call_agent(agent, messages, instructions, *, on_tool_start, on_tool_call, **_):
        logs = [{**LOG, "tool_name": name} for name in ("first", "denied", "second")]
        for log in logs:
            if log["tool_name"] != "denied":
                await on_tool_start({"tool_name": log["tool_name"]})
                moments.append(datetime.now(timezone.utc))
                await asyncio.sleep(0.05)
            await on_tool_call(log)
        assert all("started_at" not in log for log in logs), "모델·초안·화면으로 가는 호출 기록은 그대로입니다"
        return "끝", logs

    _, _, _, rows = await _speak(call_agent, fail=fail)

    tools = {t.tool_name: t for t in rows["tools"]}
    assert set(tools) == {"first", "denied", "second"} and tools["denied"].started_at is None
    for name, moment in zip(("first", "second"), moments):
        started, ended = as_utc(tools[name].started_at), as_utc(tools[name].created_at)
        assert abs((started - moment).total_seconds()) < 0.04 and started < ended


@pytest.mark.asyncio
async def test_a_consulted_peer_does_not_report_its_tools():
    """동료의 도구를 알리면, 자문을 청한 발언이 그 도구를 돌리는 것처럼 보입니다. 끝(`TOOL_EXECUTED`)도 알리지 않습니다."""
    passed: Dict[str, Any] = {}

    class Peer(DummyLLMCaller):
        async def call_agent(self, agent, messages, custom_instructions="", **kwargs):
            passed.update(kwargs)
            return await super().call_agent(agent, messages, custom_instructions)

    asker = _agent("architect", "Architect", "System Architect", allow_consult=True)
    peers = [asker, _agent("security", "Security", "Security Specialist")]
    with consultation_scope(peers, llm_caller=Peer(), session_id="s", max_depth=1):
        _, status = await run_consultation_tool(
            asker, CONSULT_AGENT_TOOL, {"agent_key": "security", "question": "안전한가요?"},
        )
    assert status == "success" and passed
    assert not {"on_tool_start", "on_tool_call"} & set(passed)


# =============================================================== 4. 스냅샷


def _started(message_id: str, tool: str = "filesystem__read_file") -> Dict[str, Any]:
    return {"type": EventType.TOOL_STARTED, "message_id": message_id, "agent_key": "coder", "agent_name": "Coder",
            "tool_name": tool}


def _running(run: TurnRun) -> List[tuple]:
    return [(t["message_id"], t["tool_name"]) for t in run.snapshot()["running_tools"]]


def test_the_snapshot_shows_one_running_tool_per_speech_until_it_ends():
    run = TurnRun("s", "요청", turn_id="t")
    assert run.snapshot()["running_tools"] == []
    for mid in ("m1", "m2"):
        run.apply({"type": EventType.MESSAGE_STREAM_START, "message": {"id": mid, "content": ""}})
    before = run.snapshot()
    run.apply(_started("m1", "a"))
    run.apply(_started("m2", "b"))
    assert _running(run) == [("m1", "a"), ("m2", "b")]
    now = run.snapshot()
    assert {k for k in now if now[k] != before[k]} == {"running_tools"}, "상태 문구나 발언은 건드리지 않습니다"

    # 조각은 0.1초씩 묶여 나가므로 시작보다 늦게 올 수 있습니다. 그것으로 도구가 끝났다고 보지 않습니다.
    run.apply({"type": EventType.MESSAGE_STREAM_CHUNK, "message_id": "m1", "delta": "확인합니다"})
    assert _running(run) == [("m1", "a"), ("m2", "b")]
    run.apply({"type": EventType.TOOL_EXECUTED, "message_id": "m1", "tool_call": {"tool_name": "a"}})
    assert _running(run) == [("m2", "b")]


@pytest.mark.parametrize("end", [
    {"type": EventType.TOOL_EXECUTED, "message_id": "m1", "tool_call": {"tool_name": "a"}},
    {"type": EventType.MESSAGE_ADDED, "message": {"id": "m1", "content": "", "msg_type": "error"}},
    {"type": EventType.TURN_COMPLETED},
])
def test_a_running_tool_is_cleared_by(end):
    run = TurnRun("s", "요청", turn_id="t")
    run.apply(_started("m1", "a"))
    run.apply(end)
    assert _running(run) == []


def test_an_end_without_a_start_is_harmless():
    run = TurnRun("s", "요청", turn_id="t")
    run.apply({"type": EventType.TOOL_EXECUTED, "message_id": "m1", "tool_call": {"status": "denied"}})
    run.apply({"type": EventType.TOOL_EXECUTED, "tool_call": {}})
    run.apply({"type": EventType.TOOL_STARTED, "tool_name": "a"})
    assert _running(run) == []


@pytest.mark.asyncio
async def test_a_cancelled_turn_leaves_no_running_tool():
    """취소된 발언은 도구의 끝도 발언의 확정도 보내지 않습니다. 실행이 끝날 때 걷습니다."""
    inside = asyncio.Event()

    class Stuck(FakeLLMCaller):
        async def call_agent(self, agent, messages, custom_instructions="", *args, on_tool_start=None, **kwargs):
            if on_tool_start is None:
                return await super().call_agent(agent, messages, custom_instructions, *args, **kwargs)
            await on_tool_start({"tool_name": "sandbox__run"})
            inside.set()
            await asyncio.sleep(3600)

    runner = DebateRunner(_engine(llm_caller=Stuck()))
    run = runner.start(await _make_session(), "오래 걸리는 도구")
    await asyncio.wait_for(inside.wait(), 30)
    assert [t["tool_name"] for t in run.snapshot()["running_tools"]] == ["sandbox__run"]
    await runner.cancel(run.session_id)
    assert run.status == "cancelled" and run.snapshot()["running_tools"] == []


# =============================================================== 5. 이 이벤트를 모르는 화면


def test_existing_screens_ignore_the_event():
    event = _started("m1")
    start = {"type": EventType.MESSAGE_STREAM_START, "message": {"id": "m1", "sender_key": "coder", "content": ""}}

    # 피드(전문가·체험·쉬운·모바일·옆 창)는 카드를 만들지도 고치지도 않습니다 — 대상의 메서드를 부르면 AttributeError.
    assert apply_speech_event(object(), event) is False
    focus = FocusFilter({"coder"})
    assert focus.accepts(start) and focus.accepts(event) is False and focus.tracked == {"m1"}

    easy = LoopTimeline()
    easy.apply(start)
    counts, steps = easy.counts(), list(easy.speeches[0].steps)
    assert easy.apply(event) is None and easy.counts() == counts and easy.speeches[0].steps == steps

    assert not GraphRunTracker().observe(event)
    assert event_changes_session_list(event) is False
    # 이 묶음에 들면 입력창이 다시 열리거나, 다른 대화 화면이 사람의 답을 기다린다고 알립니다.
    assert EventType.TOOL_STARTED not in TURN_END_EVENTS | WAITING_EVENTS
