"""3D 토론장의 다시 보기 시험.

어느 시각의 장면은 그 시각에 들어온 창이 보았을 장면이어야 합니다. 계산(`app/ui/stage/replay.py`)은 손으로 만든 기록으로,
기록 읽기(`app/services/turn_recording.py`)는 메모리 DB 로 시험하고, 마지막으로 실제 엔진으로 돌린 토론의 장면과 견줍니다.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pytest
import pytest_asyncio
from nicegui import ui
from sqlalchemy import select

from app.agents.ask_user import ASK_USER_TOOL
from app.agents.consultation import CONSULT_AGENT_TOOL
from app.agents.pool import get_agent_pool
from app.common.events import EventType
from app.database.models import (
    TURN_ABANDONED,
    TURN_COMPLETED,
    TURN_RUNNING,
    LedgerRevisionModel,
    MessageModel,
    SessionModel,
    ToolCallRecordModel,
    TurnModel,
)
from app.database.session import get_session_factory, init_db
from app.orchestration import turns
from app.orchestration.graphs import graph_draft, graph_files
from app.orchestration.graphs.graph import parse_graph
from app.orchestration.run.runner import DebateRunner
from app.orchestration.strategies import get_strategy
from app.services.session_fork import fork_session
from app.services.turn_recording import ToolRun, TurnRecording, read_turn_recording, replayable_turns
from app.services.turn_records import TurnRecords
from app.ui.feed_messages import merge_live_messages
from app.ui.stage.page import StagePage
from app.ui.stage.replay import HOLD, IDLE_SHOWN, PlaybackAxis, Player, Replay, clock_text
from app.ui.stage.replay_bar import strip_html
from app.ui.stage.seats import Actor
from app.ui.stage.state import WAITING_LABELS, Activity, StageState
from tests.fake_llm import FakeLLMCaller
from tests.test_adaptive_graph import drawn
from tests.test_graph_debate import example, graphs  # noqa: F401
from tests.test_resilience import _engine, _make_session

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
CAST = [Actor("orchestrator", "Master", "#111111"), Actor("architect", "Architect", "#222222"),
        Actor("coder", "Coder", "#333333")]


def _at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _said(mid: str, key: str, start: float, end: float, content: str = "발언", **extra: Any) -> Dict[str, Any]:
    return {"id": mid, "sender_key": key, "sender_name": key.title(), "content": content, "msg_type": "agent",
            "started_at": _at(start), "finished_at": _at(end), **extra}


def _ran(name: str, start: Optional[float], end: float, status: str = "success", **arguments: Any) -> ToolRun:
    return ToolRun(name, arguments, status, None if start is None else _at(start), _at(end))


def _replay(messages: List[Dict[str, Any]], **fields: Any) -> Replay:
    fields.setdefault("ended", max(m["finished_at"] for m in messages))
    return Replay(TurnRecording(
        started=T0, strategy="", participants=[a.key for a in CAST], graph_spec=None, earlier=[], messages=messages, **fields,
    ), CAST)


def _scene(replay: Replay, real: float) -> Dict[str, Any]:
    """턴이 시작되고 실제로 `real` 초가 지났을 때의 장면. 에이전트는 키로 찾게 바꿉니다."""
    view = replay.view(replay._axis.position(real))  # noqa: SLF001 - 재생 위치가 아니라 시각으로 고릅니다
    return {**view, "actors": {a["key"]: a for a in view["actors"]}}


# ---------------------------------------------------------------- 재생 축과 재생기


def test_idle_time_is_shortened_and_the_rest_keeps_its_length():
    axis = PlaybackAxis(1000, [(2, 100), (50, 200), (60, 70), (800, 990)])
    assert axis.length == 2 + 198 + IDLE_SHOWN + 190 + IDLE_SHOWN
    assert axis.position(150) - axis.position(50) == 100
    assert axis.position(800) - axis.position(200) == IDLE_SHOWN
    for real in (0, 1, 2, 77, 200, 500, 800, 995, 1000):
        assert axis.real(axis.position(real)) == pytest.approx(real)
    assert axis.position(-5) == 0 and axis.position(2000) == axis.length


def test_an_empty_turn_has_no_length():
    assert PlaybackAxis(0, []).length == 0 and _replay([_said("m1", "coder", 0, 0)]).view(0)["actors"]


def _player(length: float, stops: List[float], speed: float = 10) -> tuple:
    now = [0.0]
    player = Player(length, stops, clock=lambda: now[0])
    player.speed = speed

    def wait(seconds: float) -> float:
        now[0] += seconds
        player.tick()
        return player.position

    return player, wait


def test_playback_rests_at_every_stop():
    player, wait = _player(100, [15, 16])
    assert wait(1) == 0, "재생을 누르기 전에는 나아가지 않습니다"
    player.play()
    assert wait(1) == 10 and wait(1) == 15
    assert wait(HOLD / 2) == 15
    assert wait(HOLD) == 16, "쉬고 남은 시간만큼 나아가다 다음 자리에서 다시 쉽니다"
    assert wait(HOLD + 1) == 26
    player.speed = 1000
    assert wait(1) == 100 and not player.playing
    player.play()
    assert player.position == 0, "끝에서 누르면 처음부터 다시 봅니다"


def test_seeking_ends_the_rest_and_dragging_holds_the_clock():
    player, wait = _player(100, [15])
    player.play()
    wait(2)
    player.seek(40)
    assert wait(1) == 50
    player.dragging = True
    assert wait(5) == 50
    player.dragging = False
    assert wait(1) == 60, "끄는 동안 흐른 시간은 세지 않습니다"
    player.seek(999)
    assert player.position == 100
    player.pause()
    player.seek(-1)
    assert wait(3) == 0


def test_moving_between_speeches():
    replay = _replay([_said("m1", "coder", 1, 10), _said("n", "orchestrator", 11, 11), _said("m2", "architect", 12, 30)])
    assert [s.start for s in replay.segments] == [1, 12], "한순간에 남은 기록은 막대에 띠로 그리지 않습니다"
    assert replay.next_speech(0) == 1 and replay.next_speech(1) == 12 and replay.next_speech(12) == replay.length
    assert replay.previous_speech(20) == 12 and replay.previous_speech(12) == 1 and replay.previous_speech(0.5) == 0
    assert replay.previous_speech(14, margin=5) == 1
    assert [a["key"] for a in replay.view(12)["actors"] if a["speaking"]] == ["architect"], "시작으로 가면 바로 말합니다"


def test_the_clock_text():
    assert [clock_text(s) for s in (0, 59.9, 760, 3760)] == ["0:00", "0:59", "12:40", "1:02:40"]


# ---------------------------------------------------------------- 장면


def test_a_speech_grows_while_spoken_and_stays_faint_until_the_next():
    replay = _replay([_said("m1", "coder", 0, 10, "가나다라마바사아자차"), _said("m2", "architect", 12, 20)])
    seen = [(_scene(replay, t)["actors"]["coder"]["speaking"], _scene(replay, t)["actors"]["coder"]["text"])
            for t in (0, 5, 9.999, 11, 13)]
    assert seen == [(True, ""), (True, "가나다라마"), (True, "가나다라마바사아자차"),
                    (False, "가나다라마바사아자차"), (False, "")]


def test_parallel_speeches_keep_the_bubble_of_whoever_finished_first():
    replay = _replay([_said("m1", "coder", 0, 5, "먼저"), _said("m2", "architect", 1, 9, "나중")])
    actors = _scene(replay, 7)["actors"]
    assert (actors["coder"]["speaking"], actors["coder"]["text"]) == (False, "먼저") and actors["architect"]["speaking"]
    assert [s.lane for s in replay.segments] == [0, 1]
    assert {k: a["text"] for k, a in _scene(replay, 9)["actors"].items()} == {
        "orchestrator": "", "coder": "먼저", "architect": "나중",
    }


def test_tools_run_and_end_at_their_recorded_times():
    calls = [_ran("filesystem__read_file", 2, 4, path="a.py"), _ran("sandbox__execute_python_code", None, 6, "denied")]
    replay = _replay([_said("m1", "coder", 0, 10)], tools={"m1": calls})
    tools = [_scene(replay, t)["actors"]["coder"]["tool"] for t in (1, 3, 5, 7)]
    assert tools[0] is None
    assert tools[1]["running"] and tools[1]["text"].startswith("실행 중")
    assert not tools[2]["running"] and tools[2]["kind"] == "file" and "a.py" in tools[2]["text"]
    assert "거부됨" in tools[3]["text"] and "도구 2회" in tools[3]["text"]


def test_a_consultation_is_drawn_only_with_a_start_and_a_known_answerer():
    def links(**call: Any) -> List[tuple]:
        run = _ran(CONSULT_AGENT_TOOL, call.pop("start", 2), 6, **call)
        view = _scene(_replay([_said("m1", "coder", 0, 10)], tools={"m1": [run]}), 4)
        return [(link["from"], link["to"]) for link in view["links"]]

    assert links(agent_key="architect") == links(agent="architect") == [("coder", "architect")]
    assert links(agent_key="coder") == links(agent_key="nobody") == links() == links(agent_key="architect", start=None) == []


def test_waiting_for_a_person_is_shown_and_shortened():
    replay = _replay([
        _said("p1", "orchestrator", 0, 10, turn_meta={"kind": turns.KIND_PLAN}),
        _said("r1", "user", 310, 310, turn_meta={"kind": turns.KIND_PLAN_REVISION}),
        _said("p2", "orchestrator", 311, 320, turn_meta={"kind": turns.KIND_PLAN}),
        _said("a1", "orchestrator", 620, 620, turn_meta={"kind": turns.KIND_APPROVAL, "plan_id": "p2"}),
        _said("m1", "coder", 621, 1000),
    ], tools={"m1": [_ran(ASK_USER_TOOL, 630, 930)]})

    def waiting(t: float) -> List[tuple]:
        return [(k, a["waiting"]) for k, a in _scene(replay, t)["actors"].items() if a["waiting"]]

    assert waiting(5) == waiting(315) == waiting(625) == waiting(940) == []
    assert waiting(100) == waiting(500) == [("orchestrator", WAITING_LABELS["plan"])]
    assert waiting(700) == [("coder", WAITING_LABELS["question"])]
    assert replay.length == pytest.approx(10 + 5 + 9 + 5 + 9 + 5 + 70)
    # 배속에서는 5초도 금방 지나가므로, 기다림이 끝나기 직전에 한 번 쉽니다.
    assert any(replay.view(stop)["actors"] and waiting(replay.elapsed(stop)) for stop in replay.stops)


def test_the_time_a_server_was_down_is_cut_out_of_a_resumed_speech():
    resumed = {"resumed_at": _at(5000).isoformat()}
    replay = _replay([_said("m1", "coder", 0, 5060, "가" * 100, llm_meta=resumed)],
                     tools={"m1": [_ran("a", 20, 40), _ran("a", 5010, 5020)]})
    assert replay.length == pytest.approx(40 + IDLE_SHOWN + 60)
    assert replay.elapsed(replay.length) == pytest.approx(5060, abs=0.01), "지난 시간은 실제 시간으로 적습니다"
    assert len(_scene(replay, 5000)["actors"]["coder"]["text"]) < 50


def test_a_failure_shows_only_when_the_speech_ends():
    replay = _replay([_said("m1", "coder", 0, 10, "연결하지 못했습니다", msg_type="error"), _said("m2", "architect", 12, 20)])
    during, after = (_scene(replay, t)["actors"]["coder"] for t in (9, 11))
    assert (during["failed"], during["text"], during["speaking"]) == (False, "", True)
    assert after["failed"] and after["text"] == "연결하지 못했습니다"


def test_the_board_follows_the_ledger_of_that_moment():
    def ledger(*issues: str) -> str:
        return "## 미해결 쟁점\n" + "\n".join(f"- {i}" for i in issues)

    first, second = ledger("[I-1] 하나", "[I-2] 둘"), ledger("[I-2] 둘")
    replay = _replay([_said("m1", "coder", 0, 10)], ledger=ledger("[I-1] 하나"), ledger_before=ledger("[I-1] 하나"),
                     ledgers=[(_at(4), first), (_at(8), second)])
    boards = [[(i["no"], i["state"]) for i in _scene(replay, t)["board"]["items"]] for t in (1, 5, 9)]
    assert boards == [[(1, "open")], [(1, "open"), (2, "new")], [(2, "new"), (1, "closed")]]
    assert replay.marks == [4, 8]


def test_the_strip_escapes_what_it_draws():
    replay = _replay([_said("m1", "coder", 0, 10)])
    html = strip_html([replay.segments[0].__class__(0, 10, "x", "x", '"><script>', 0)], [5], 10)
    assert "<script>" not in html and "--at:50.000%" in html
    assert strip_html([], [], 0) == ""


# ---------------------------------------------------------------- 기록 읽기


@pytest_asyncio.fixture
async def sid() -> str:
    await init_db("sqlite+aiosqlite:///:memory:")
    session_id = f"replay-{uuid.uuid4().hex[:8]}"
    async with get_session_factory()() as db:
        db.add(SessionModel(id=session_id, title="다시 보기 시험", active_agents=["orchestrator", "coder"]))
        await db.commit()
    return session_id


async def _turn(sid: str, start: float, end: float, status: str = TURN_COMPLETED, *, times: bool = True, **fields: Any) -> str:
    """요청 하나와 코더의 발언 하나로 된 턴."""
    async with get_session_factory()() as db:
        turn = TurnModel(session_id=sid, status=status, started_at=_at(start), finished_at=_at(end), **fields)
        db.add(turn)
        await db.flush()
        for offset, key, kind, text in ((0, "user", "user", f"요청\n{start}"), (1, "coder", "agent", f"발언 {start}")):
            db.add(MessageModel(
                id=f"{sid}-{key}-{start}", session_id=sid, turn_id=turn.id, sender_key=key, sender_name=key.title(),
                content=text, msg_type=kind, created_at=_at(start + offset),
                started_at=_at(start + offset) if times else None,
                finished_at=_at(end if offset else start) if times else None,
            ))
        await db.commit()
        return turn.id


async def _read(sid: str, turn_id: str) -> Optional[TurnRecording]:
    async with get_session_factory()() as db:
        return await read_turn_recording(db, sid, turn_id, get_agent_pool())


@pytest.mark.asyncio
async def test_only_finished_turns_with_times_can_be_replayed(sid):
    old = await _turn(sid, 0, 10, times=False)
    done = await _turn(sid, 100, 110)
    abandoned = await _turn(sid, 200, 210, TURN_ABANDONED)
    running = await _turn(sid, 300, 310, TURN_RUNNING)
    async with get_session_factory()() as db:
        listed = await replayable_turns(db, sid)
        assert await replayable_turns(db, "no-such-session") == []
    assert [(t.id, t.number, t.request) for t in listed] == [(done, 2, "요청 100"), (abandoned, 3, "요청 200")]
    assert [await _read(sid, t) for t in (old, running, "no-such-turn")] == [None] * 3
    assert await _read("other-session", done) is None


@pytest.mark.asyncio
async def test_a_recording_holds_the_turn_and_what_came_before_it(sid):
    await _turn(sid, 0, 10)
    turn = await _turn(sid, 100, 110, config={"active_agents": ["orchestrator", "critic"], "strategy": "adversarial_debate"})
    await _turn(sid, 200, 210)
    recording = await _read(sid, turn)
    assert [m["content"] for m in recording.earlier] == ["요청\n0", "발언 0"]
    assert [m["content"] for m in recording.messages] == ["요청\n100", "발언 100"]
    assert set(recording.participants) == {"orchestrator", "critic"}, "대화가 아니라 그 턴의 구성을 따릅니다"
    assert recording.strategy == "adversarial_debate" and (recording.ended - recording.started).total_seconds() == 10


@pytest.mark.asyncio
async def test_a_speech_run_again_later_appears_as_it_was(sid):
    turn = await _turn(sid, 0, 10)
    later = await _turn(sid, 100, 110)
    mid = f"{sid}-coder-0"
    async with get_session_factory()() as db:
        first = ToolCallRecordModel(session_id=sid, turn_id=turn, agent_key="coder", tool_name="a", output="",
                                    started_at=_at(2), created_at=_at(4))
        again = ToolCallRecordModel(session_id=sid, turn_id=turn, message_id=mid, agent_key="coder", tool_name="b", output="",
                                    created_at=_at(505))
        db.add_all([first, again])
        await db.flush()
        row = await db.get(MessageModel, mid)
        row.revisions = [{"n": 1, "content": "처음 발언", "msg_type": "agent", "llm_meta": None,
                          "started_at": _at(1).isoformat(), "finished_at": _at(10).isoformat(), "tool_record_ids": [first.id]}]
        row.content, row.started_at, row.finished_at = "다시 쓴 발언", _at(500), _at(510)
        await db.commit()
    recording = await _read(sid, turn)
    assert recording.messages[-1]["content"] == "처음 발언" and recording.ended == _at(10)
    assert [(c.name, c.started, c.ended) for c in recording.tools[mid]] == [("a", _at(2), _at(4))]
    assert (await _read(sid, later)).earlier[-1]["content"] == "처음 발언", "다음 턴도 그 버전을 보고 진행되었습니다"


@pytest.mark.asyncio
async def test_the_ledger_is_read_with_its_times(sid):
    await _turn(sid, 0, 10)
    turn = await _turn(sid, 100, 110)
    async with get_session_factory()() as db:
        first_turn = await db.scalar(select(TurnModel.id).where(TurnModel.session_id == sid).order_by(TurnModel.started_at))
        rows = [(first_turn, "final", "처음", 11), (None, "edit", "고침", 50), (turn, "round", "중간", 105),
                (turn, "final", "끝", 118), (turn, "retry", "나중에 다시 씀", 900)]
        for seq, (owner, kind, text, at) in enumerate(rows, start=1):
            db.add(LedgerRevisionModel(session_id=sid, turn_id=owner, seq=seq, kind=kind, ledger=text, created_at=_at(at)))
        await db.commit()
    recording = await _read(sid, turn)
    assert (recording.ledger, recording.ledger_before) == ("고침", "고침")
    assert recording.ledgers == [(_at(105), "중간"), (_at(118), "끝")] and recording.ended == _at(118)


@pytest.mark.asyncio
async def test_a_forked_conversation_can_be_replayed_too(sid, tmp_path):
    turn = await _turn(sid, 0, 10)
    (tmp_path / "ws").mkdir()
    async with get_session_factory()() as db:
        # 분기는 작업 공간을 옆에 복사합니다. 정하지 않으면 실제 작업 공간이 복사됩니다.
        (await db.get(SessionModel, sid)).workspace_dir = str(tmp_path / "ws")
        db.add(ToolCallRecordModel(session_id=sid, turn_id=turn, message_id=f"{sid}-coder-0", agent_key="coder",
                                   tool_name="a", output="", started_at=_at(2), created_at=_at(4)))
        await db.commit()
        copy = (await fork_session(db, sid, turn)).session_id
        copied = await replayable_turns(db, copy)
    recording = await _read(copy, copied[0].id)
    (calls,) = [c for c in recording.tools.values() if c]
    assert [(c.started, c.ended) for c in calls] == [(_at(2), _at(4))]


# ---------------------------------------------------------------- 실제로 돌린 토론과 견주기


@pytest.mark.asyncio
@pytest.mark.parametrize("strategy", ["sequential_debate", "adversarial_debate", "graph_debate", "adaptive_graph"])
async def test_the_replay_shows_what_was_seen_live(strategy, graphs):  # noqa: F811
    """발언 도중 여러 때에 그때 들어온 창의 장면을 적어 두고, 끝난 뒤 같은 시각의 다시 보기와 견줍니다."""
    on_graph = get_strategy(strategy).runs_graph
    if strategy == "graph_debate":
        graph_files.save_graph(parse_graph(example()))
    sid = await _make_session(strategy=strategy, max_rounds=3 if on_graph else 1)
    async with get_session_factory()() as db:
        (await db.get(SessionModel, sid)).graph_id = "review-loop" if strategy == "graph_debate" else ""
        await db.commit()
    gates = ['{"decision": "no", "reason": "인증 누락"}', '{"decision": "yes", "reason": "해결됨"}']
    seen: List[tuple] = []
    runner: DebateRunner

    def without_live_text(view: Dict[str, Any]) -> Dict[str, Any]:
        # 말하는 중인 글은 추정이고, 그 글에 든 인용도 함께 달라집니다.
        actors = [{**a, "text": None if a["speaking"] else a["text"]} for a in view["actors"]]
        return {**view, "actors": actors, "links": [link for link in view["links"] if link["kind"] != "cite"]}

    async def look() -> None:
        # Windows 의 시계는 약 16ms 마다 움직입니다. 앞뒤의 일과 시각이 겹치지 않게 사이를 둡니다.
        await asyncio.sleep(0.05)
        run, now = runner.get(sid), datetime.now(timezone.utc)
        page = StagePage.__new__(StagePage)
        page.agents = agents
        messages, streaming = merge_live_messages([], run.snapshot())
        page.turn_graph = await TurnRecords().latest_graph(sid)
        state = StageState()
        state.load(
            StagePage._actors(page), participants, messages, streaming, strategy=strategy,  # noqa: SLF001
            graph=StagePage._progress(page, messages),  # noqa: SLF001
        )
        seen.append((now, without_live_text(state.view(now=Activity.of(run)))))
        await asyncio.sleep(0.05)

    class Acting(FakeLLMCaller):
        def _reply_for(self, agent, messages):
            last = messages[-1]["content"]
            if graph_draft.DRAFT_PROMPT_MARKER in last:
                return json.dumps(drawn(), ensure_ascii=False)
            return gates.pop(0) if last.startswith("[Gate]") else super()._reply_for(agent, messages)

        async def call_agent(self, agent, messages, *args, on_tool_start=None, on_tool_call=None, on_chunk=None, **kw):
            if messages[-1]["content"].startswith("[Gate]"):
                await look()
            text, logs = await super().call_agent(agent, messages, *args, on_chunk=on_chunk, **kw)
            if on_tool_start is None:
                return text, logs
            await look()
            for name, status, started in (("filesystem__read_file", "success", True), ("sandbox__run", "denied", False)):
                if started:
                    await on_tool_start({"tool_name": name})
                    await look()
                log = {"tool_name": name, "arguments": {"path": "a.py"}, "output": "", "status": status}
                logs.append(log)
                await on_tool_call(log)
                await look()
            return text, logs

    engine = _engine(llm_caller=Acting())
    agents = engine.agent_pool.list_all()
    participants = ["orchestrator", "architect", "coder", "critic"]
    runner = DebateRunner(engine)
    run = runner.start(sid, "분산 캐시 설계")
    await asyncio.wait_for(run.task, 60)

    async with get_session_factory()() as db:
        (turn,) = await replayable_turns(db, sid)
        recording = await read_turn_recording(db, sid, turn.id, engine.agent_pool)
    replay = Replay(recording, [Actor(a.key, a.name, a.badge_color, a.debate_stance) for a in agents])
    assert len(seen) >= 12 and any(a["tool"] and a["tool"]["running"] for _, view in seen for a in view["actors"])
    judged = {(p["note"], p["state"]) for _, view in seen for p in (view["floor"] or {"pads": []})["pads"] if p["id"] == "gate"}
    assert {("진행 중", "running"), ("아니오", "done"), ("진행 중 · 2회차", "running")} <= judged or not on_graph
    for now, view in seen:
        position = replay._axis.position((now - recording.started).total_seconds())  # noqa: SLF001
        assert without_live_text(replay.view(position)) == view, now


# ---------------------------------------------------------------- 페이지


@pytest.mark.asyncio
async def test_replaying_a_turn_on_the_page(ui_page, sid, monkeypatch):
    turn = await _turn(sid, 0, 10)
    await _turn(sid, 100, 110)
    with ui_page:
        page = StagePage(sid)
        await page.build()
        assert not page.bar.root.visible
        await page._choose_turn()  # noqa: SLF001
        items = [e for e in page.turn_menu.descendants() if isinstance(e, ui.menu_item)]
        assert len(items) == 2
        async with get_session_factory()() as db:
            first = (await replayable_turns(db, sid))[0]
        assert first.id == turn
        await page.start_replay(first)
        assert page.bar.root.visible and page.bar.player.playing and page.status.badge.text == "1번째 턴"

        page.bar.next()
        actors = {a["key"]: a for a in page.canvas.props["view"]["actors"]}
        assert actors["coder"]["speaking"] and page.status.label.text.endswith("발언 중")

        # 에이전트를 누르면 멈추고, 말하는 중인 발언도 전문이 열립니다. 이 턴보다 뒤의 발언은 보이지 않습니다.
        await page.select("coder")
        assert page.panel.visible and not page.bar.player.playing
        assert list(page.timeline._cards_by_id) == [f"{sid}-coder-0"]  # noqa: SLF001
        drawn = []
        monkeypatch.setattr(page.timeline, "render_all", lambda *a, **k: drawn.append(a))
        page.paint()
        assert drawn == [], "발언이 늘지 않으면 다시 그리지 않습니다"
        monkeypatch.undo()

        # 새 토론이 시작되어도 다시 보기는 그대로이고 단추만 바뀝니다.
        before = page.canvas.props["view"]
        monkeypatch.setattr(page.runner, "is_running", lambda _sid: True)
        assert await page.watch_run() is False and page.bar.leave_text.text == "진행 중인 토론 보기"
        await page.apply({"type": EventType.MESSAGE_STREAM_START, "message": {"id": "x", "sender_key": "coder"}})
        page.paint()
        assert page.canvas.props["view"] == before
        monkeypatch.undo()

        await page.leave_replay()
        assert not page.bar.root.visible and page.status.label.text.startswith("대기 중")
        assert len(page.timeline._cards_by_id) == 2  # noqa: SLF001 - 패널은 열린 채 전체 발언으로 돌아갑니다


@pytest.mark.asyncio
async def test_the_end_of_a_replay_is_the_scene_of_the_finished_conversation(ui_page, sid):
    await _turn(sid, 0, 10)
    with ui_page:
        page = StagePage(sid)
        await page.build()
        finished = page.canvas.props["view"]
        async with get_session_factory()() as db:
            (turn,) = await replayable_turns(db, sid)
        await page.start_replay(turn)
        page.bar._seek(page.bar.player.length)  # noqa: SLF001
        assert page.canvas.props["view"] == finished


@pytest.mark.asyncio
async def test_a_conversation_without_records_says_so(ui_page, sid):
    with ui_page:
        page = StagePage(sid)
        await page.build()
        await page._choose_turn()  # noqa: SLF001
        texts = [e.text for e in page.turn_menu.descendants() if isinstance(e, ui.label)]
    assert texts == ["다시 볼 수 있는 끝난 턴이 없습니다."]
