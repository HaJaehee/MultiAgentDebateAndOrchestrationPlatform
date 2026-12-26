"""3D 토론장(`/stage`) 시험.

장면을 만드는 규칙(`app/ui/stage/state.py`, 자리는 `seats.py`)은 브라우저 없이 시험하고, 페이지는 메모리 DB 위에 실제로 그려 봅니다.
three.js 는 NiceGUI 의 묶음을 빌려 쓰므로, NiceGUI 를 올렸을 때 묶음의 위치나 이름이 바뀌면 여기서 드러나야 합니다.
"""

from __future__ import annotations

import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
import pytest_asyncio
from nicegui import ui

import package_source
from app.agents.pool import get_agent_pool
from app.common.events import EventType
from app.common.routes import STAGE_PAGE, focus_url, stage_url
from app.database.models import MessageModel, SessionModel, TurnModel
from app.database.session import get_session_factory, init_db
from app.orchestration.run.turn_run import TurnRun
from app.orchestration.strategies import chat_partner, order_by_priority
from app.services.session_ops import continue_session
from app.services.session_records import LedgerSpan, read_ledger_span, read_session_header
from app.ui.stage import page as stage_page
from app.ui.stage.canvas import THREE_DIST, StageCanvas
from app.ui.stage.page import StagePage, build_stage_list
from app.ui.stage.seats import SEAT_GAP, Actor, arrange, flow_order, seat_order, seat_positions
from app.ui.stage.state import BOARD_ROWS, BUBBLE_CHARS, WAITING_LABELS, Activity, StageState, bubble_text, ledger_board, tool_kind

ROOT = Path(__file__).resolve().parents[1]
STAGE_JS = ROOT / "app" / "ui" / "stage" / "stage.js"

CAST = [Actor("orchestrator", "Master", "#111111"), Actor("architect", "Architect", "#222222"),
        Actor("coder", "Coder", "#333333")]


def _msg(mid: str, key: str, content: str = "", **extra: Any) -> Dict[str, Any]:
    return {"id": mid, "sender_key": key, "sender_name": key.title(), "content": content, "msg_type": "agent", **extra}


def _start(mid: str, key: str, content: str = "") -> Dict[str, Any]:
    return {"type": EventType.MESSAGE_STREAM_START, "message": _msg(mid, key, content)}


def _chunk(mid: str, delta: str) -> Dict[str, Any]:
    return {"type": EventType.MESSAGE_STREAM_CHUNK, "message_id": mid, "delta": delta}


def _added(mid: str, key: str, content: str = "", **extra: Any) -> Dict[str, Any]:
    return {"type": EventType.MESSAGE_ADDED, "message": _msg(mid, key, content, **extra)}


def _stage(messages: List[Dict[str, Any]] = (), streaming=()) -> StageState:
    state = StageState()
    state.load(CAST, [a.key for a in CAST], list(messages), set(streaming))
    return state


def _actors(state: StageState) -> Dict[str, Dict[str, Any]]:
    return {a["key"]: a for a in state.view()["actors"]}


def _speaking(state: StageState) -> List[str]:
    return [a["key"] for a in state.view()["actors"] if a["speaking"]]


# ---------------------------------------------------------------- 자리


def test_the_orchestrator_sits_in_the_middle_and_the_rest_keep_the_roster_order():
    assert seat_order(["orchestrator", "a", "b", "c", "d"]) == ["a", "b", "orchestrator", "c", "d"]
    assert seat_order(["orchestrator"]) == ["orchestrator"]
    assert seat_order(["coder"]) == ["coder"], "단일 에이전트 채팅에는 오케스트레이터가 없습니다"


@pytest.mark.parametrize("count", [2, 3, 5, 9, 16])
def test_seats_form_a_half_circle_that_opens_toward_the_camera(count):
    seats = seat_positions(count)
    xs = [x for x, _z in seats]
    assert xs == sorted(xs) and len(set(seats)) == count
    assert all(z <= 0 for _x, z in seats), "카메라(+z) 쪽으로 넘어와 뒷사람을 가리지 않습니다"
    assert xs[0] == pytest.approx(-xs[-1]), "좌우가 대칭입니다"
    gaps = [math.dist(a, b) for a, b in zip(seats, seats[1:])]
    assert min(gaps) > SEAT_GAP * 0.6, "사람이 늘어도 겹치지 않게 반원이 커집니다"


def test_an_empty_stage_and_a_single_seat():
    assert seat_positions(0) == [] and seat_positions(1) == [(0.0, 0.0)]


# ---------------------------------------------------------------- 말풍선


def test_a_bubble_carries_only_the_end_of_a_long_speech():
    text = bubble_text("앞부분입니다. " * 200 + "마지막 문장입니다.")
    assert text.startswith("…") and text.endswith("마지막 문장입니다.")
    assert len(text) <= BUBBLE_CHARS + 1


def test_a_bubble_drops_markdown_marks_but_keeps_names():
    assert bubble_text("## 제안\n\n- **큐**를 `max_size` 로\n> 인용\n\n|---|---|\n") == "제안 큐를 max_size 로 인용"


def test_code_blocks_in_a_bubble_become_a_mark_even_while_being_written():
    fence = "`" * 3
    assert bubble_text(f"앞\n{fence}python\nx = 1\n{fence}\n뒤") == "앞 [코드] 뒤"
    assert bubble_text(f"그림입니다.\n{fence}mermaid\ngraph TD\n  A-->B") == "그림입니다. [다이어그램]"


# ---------------------------------------------------------------- 이벤트 → 장면


def test_a_speech_lights_up_its_speaker_and_leaves_a_faint_bubble():
    state = _stage()
    assert _speaking(state) == [] and all(not a["text"] for a in _actors(state).values())

    state.apply(_start("m1", "architect"))
    assert _speaking(state) == ["architect"] and _actors(state)["architect"]["text"] == ""
    state.apply(_chunk("m1", "큐를 "))
    state.apply(_chunk("m1", "나눕니다"))
    assert _actors(state)["architect"]["text"] == "큐를 나눕니다"

    state.apply(_added("m1", "architect", "큐를 나눕니다. 끝."))
    assert _speaking(state) == [] and _actors(state)["architect"]["text"] == "큐를 나눕니다. 끝."

    state.apply(_start("m2", "coder"))
    assert _speaking(state) == ["coder"] and _actors(state)["architect"]["text"] == "", "다음 발언이 시작되면 걷습니다"


def test_parallel_speeches_light_up_together():
    state = _stage()
    state.apply(_start("m1", "architect"))
    state.apply(_start("m2", "coder"))
    state.apply(_chunk("m2", "구현"))
    state.apply(_chunk("m1", "설계"))
    assert set(_speaking(state)) == {"architect", "coder"}
    state.apply(_added("m1", "architect", "설계 끝"))
    actors = _actors(state)
    assert _speaking(state) == ["coder"]
    assert (actors["architect"]["text"], actors["coder"]["text"]) == ("설계 끝", "구현"), "먼저 끝난 글도 남습니다"


def test_an_empty_final_speech_keeps_what_was_streamed():
    state = _stage()
    state.apply(_start("m1", "coder"))
    state.apply(_chunk("m1", "흘러온 글"))
    state.apply(_added("m1", "coder", ""))
    assert _actors(state)["coder"]["text"] == "흘러온 글"


def test_a_failed_speech_is_marked():
    state = _stage()
    state.apply(_start("m1", "coder"))
    state.apply(_added("m1", "coder", "응답하지 못했습니다", msg_type="error"))
    assert _actors(state)["coder"]["failed"] is True and _actors(state)["architect"]["failed"] is False


@pytest.mark.parametrize("end", [EventType.TURN_COMPLETED, EventType.RUN_FINISHED])
def test_the_end_of_a_turn_turns_every_light_off(end):
    """취소된 발언은 끝(`message_added`)을 알리지 않습니다."""
    state = _stage()
    state.apply(_start("m1", "coder"))
    state.apply({"type": end})
    assert _speaking(state) == []


def test_the_person_and_system_notes_take_no_seat():
    state = _stage([_msg("u", "user", "요청"), _msg("s", "system", "안내")])
    state.apply(_added("u2", "user", "개입"))
    assert set(_actors(state)) == {"orchestrator", "architect", "coder"}
    assert all(not a["text"] for a in _actors(state).values())


def test_a_speaker_missing_from_the_roster_still_gets_a_seat():
    state = _stage([_msg("m0", "old_expert", "예전 발언")])
    state.apply(_start("m1", "guest_expert"))
    actors = _actors(state)
    assert {"old_expert", "guest_expert"} <= set(actors)
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", actors["guest_expert"]["color"]), "카드와 같은 기본 색을 씁니다"


def test_unknown_events_and_chunks_change_nothing():
    state = _stage()
    before = state.view()
    state.apply({"type": EventType.TOOL_STARTED, "message_id": "m1", "tool_name": "read_file"})
    state.apply(_chunk("no-such-speech", "글"))
    state.apply({"type": "something_new"})
    assert state.view() == before


def test_joining_midway_shows_the_same_scene_as_watching_from_the_start():
    """처음부터 본 창과, 실행기의 스냅샷으로 중간에 들어온 창의 장면이 같아야 합니다."""
    run = TurnRun("s", "요청")
    watching = _stage()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    began: Dict[str, datetime] = {}

    def timed(event: Dict[str, Any], second: int) -> Dict[str, Any]:
        """엔진처럼 발언에 시작·종료 시각을 싣습니다. 겹친 발언은 시각으로 가립니다."""
        msg = event.get("message")
        if msg is not None:
            now = start + timedelta(seconds=second)
            ended = {"finished_at": now} if event["type"] == EventType.MESSAGE_ADDED else {}
            msg.update(started_at=began.setdefault(msg["id"], now), **ended)
        return event

    events = [timed(event, second) for second, event in enumerate([
        _start("m1", "architect"), _chunk("m1", "설계를 "), _chunk("m1", "말합니다"),
        _added("m1", "architect", "설계를 말합니다."),
        _start("m2", "coder"), _start("m3", "orchestrator"), _chunk("m3", "정리"), _chunk("m2", "구현을 "),
        # 나란히 말하던 발언이 하나씩 끝나는 동안에는 먼저 끝난 말풍선도 남아 있습니다.
        _added("m2", "coder", "구현을 말합니다."), _start("m4", "architect"), _added("m3", "orchestrator", "정리했습니다."),
        _added("m4", "architect", "보탭니다."), _added("m5", "orchestrator", "다음은 코더입니다."), _start("m6", "coder"),
    ])]
    for event in events:
        run.apply(event)
        watching.apply(event)
        snapshot = run.snapshot()
        joined = _stage(snapshot["messages"], snapshot["streaming_ids"])
        assert joined.view() == watching.view(), event


def test_a_finished_conversation_shows_who_spoke_last():
    state = _stage([_msg("m1", "coder", "구현"), _msg("m2", "orchestrator", "결론입니다")])
    actors = _actors(state)
    assert _speaking(state) == []
    assert (actors["orchestrator"]["text"], actors["coder"]["text"]) == ("결론입니다", "")


# ---------------------------------------------------------------- 전략별 자리


def _debaters(**stances: str) -> List[Actor]:
    return [Actor("orchestrator", "Master", "#111111", "critic"), *(Actor(k, k, "#222222", s) for k, s in stances.items())]


def test_a_debate_seats_the_two_sides_facing_each_other():
    actors = _debaters(p1="proponent", c1="critic", p2="proponent", c2="critic", n="neutral", d="diagnostician")
    seats = arrange(actors, "adversarial_debate")
    assert [s.actor.key for s in seats] == ["p1", "p2", "d", "orchestrator", "n", "c2", "c1"], "먼저 말하는 둘이 양 끝입니다"
    turned = {s.actor.key: s.look[0] - s.at[0] for s in seats}
    assert turned["p1"] > 0 and turned["p2"] > 0 and turned["c1"] < 0 and turned["c2"] < 0
    assert {s.actor.key: s.side for s in seats} == {
        "p1": "제안자", "p2": "제안자", "c1": "비판자", "c2": "비판자", "d": "진단자", "n": "", "orchestrator": "",
    }


@pytest.mark.parametrize("strategy, stances", [
    ("adversarial_debate", {"a": "proponent", "b": "neutral"}),  # 비판자가 오케스트레이터뿐이면 엔진도 대립시키지 않습니다
    ("sequential_debate", {"a": "proponent", "b": "critic"}),
])
def test_without_two_sides_everyone_faces_the_viewer(strategy, stances):
    seats = arrange(_debaters(**stances), strategy)
    assert [s.actor.key for s in seats] == ["a", "orchestrator", "b"]
    assert all(s.side == "" and s.look[1] > 0 for s in seats)


def test_a_graph_debate_seats_agents_along_the_flow():
    def node(node_id, agent=None, kind="agent"):
        return {"id": node_id, "type": kind, **({"agent": agent} if agent else {})}

    graph = {
        "nodes": [node("n3", "critic"), node("n1", "coder"), node("lost", "late"), node("s", kind="start"),
                  node("n2", "architect"), node("g", kind="gate"), node("n4", "coder")],
        "edges": [{"from": [a, "out"], "to": [b, "in"]} for a, b in
                  [("s", "n1"), ("n1", "n2"), ("n2", "g"), ("g", "n3"), ("g", "n1"), ("n3", "n4"), ("n4", "gone")]],
    }
    assert flow_order(graph) == ["coder", "architect", "critic", "late"], "되돌아가는 선이 있어도 끝납니다"
    actors = [Actor(k, k, "#222222") for k in ("orchestrator", "architect", "critic", "coder", "late")]
    assert [s.actor.key for s in arrange(actors, "graph_debate", graph)] == ["coder", "architect", "orchestrator", "critic", "late"]
    assert [s.actor.key for s in arrange(actors, "graph_debate", None)][0] == "architect", "그래프가 없으면 받은 순서"


# ---------------------------------------------------------------- 도구


@pytest.mark.parametrize("name, kind", [
    ("filesystem__read_text_file", "file"), ("git__git_status", "file"), ("sandbox__write_workspace_file", "file"),
    ("sandbox__run_python_file", "run"), ("sandbox__execute_python_code", "run"), ("fetch__fetch", "web"),
    ("memory__search_nodes", "other"), ("", "other"),
    ("peers__consult_agent", ""), ("ask__ask_user", ""),
])
def test_tools_are_shown_as_one_of_a_few_objects(name, kind):
    assert tool_kind(name) == kind
    assert not kind or f"  {kind}: (g)" in STAGE_JS.read_text(encoding="utf-8"), "그릴 물체가 없으면 화면이 멈춥니다"


def test_a_tool_is_shown_while_it_runs_and_until_the_speech_ends():
    def tool(state, **running):
        return next(a for a in state.view(now=Activity(tools=running))["actors"] if a["key"] == "coder")["tool"]

    state = _stage()
    state.apply(_start("m1", "coder"))
    assert tool(state) is None
    assert tool(state, m1="filesystem__read_file") == {"kind": "file", "text": "실행 중 · 파일 읽기", "running": True}
    assert tool(state, other="filesystem__read_file") is None, "다른 발언의 도구입니다"

    def done(name, status, **arguments):
        call = {"tool_name": name, "status": status, "arguments": arguments}
        state.apply({"type": EventType.TOOL_EXECUTED, "message_id": "m1", "tool_call": call})

    done("filesystem__read_file", "success", path="a.csv")
    assert tool(state) == {"kind": "file", "text": "파일 읽기: a.csv", "running": False}
    done("sandbox__execute_python_code", "error")
    assert tool(state) == {"kind": "run", "text": "파이썬 코드 실행 · 실패 · 도구 2회", "running": False}

    state.apply(_added("m1", "coder", "끝"))
    assert tool(state) is None


# ---------------------------------------------------------------- 자문·인용·대기


def _consultation(event: str, caller: str = "coder", target: str = "architect", depth: int = 1) -> Dict[str, Any]:
    return {"type": event, "caller_key": caller, "target_key": target, "target_name": target.title(), "depth": depth}


def _asked(run: TurnRun) -> List[tuple]:
    return [(c["caller_key"], c["target_key"]) for c in run.snapshot()["consultations"]]


def test_the_run_remembers_consultations_until_they_end():
    started, finished = EventType.PEER_CONSULTATION_STARTED, EventType.PEER_CONSULTATION_FINISHED
    run = TurnRun("s", "요청")
    run.apply(_consultation(started))
    run.apply(_consultation(started, "architect", "critic", depth=2))
    run.apply(_consultation(started, "critic", "coder"))
    run.apply(_consultation(finished, "architect", "critic", depth=2))
    assert _asked(run) == [("coder", "architect"), ("critic", "coder")]
    run.apply(_consultation(finished, "nobody", "coder"))
    assert len(_asked(run)) == 2


def test_a_consultation_cut_short_goes_away_with_the_speech():
    """취소된 자문은 끝을 보내지 않습니다. 그 안에서 다시 물은 자문도 함께 걷고, 남의 자문은 둡니다."""
    run = TurnRun("s", "요청")
    for caller, target, depth in (("coder", "architect", 1), ("architect", "critic", 2), ("architect", "coder", 1)):
        run.apply(_consultation(EventType.PEER_CONSULTATION_STARTED, caller, target, depth))
    run.apply(_added("m1", "coder", "끝"))
    assert _asked(run) == [("architect", "coder")]
    run.apply({"type": EventType.TURN_COMPLETED})
    assert _asked(run) == []


def test_a_consulted_outsider_takes_a_seat_only_while_answering():
    state = StageState()
    state.load([*CAST, Actor("legal", "Legal", "#abcdef")], [a.key for a in CAST], [], set())
    now = Activity(consultations=[("coder", "legal", "Legal"), ("coder", "stranger", "Stranger"), ("ghost", "coder", "Coder")])
    view = state.view(now=now)
    guests = {a["key"]: a for a in view["actors"]}
    assert guests["legal"]["color"] == "#abcdef" and guests["stranger"]["name"] == "Stranger"
    assert view["links"] == [
        {"kind": "consult", "from": "coder", "to": key, "label": "자문"} for key in ("legal", "stranger")
    ], "묻는 쪽의 자리가 없으면 잇지 않습니다"
    assert set(_actors(state)) == {"orchestrator", "architect", "coder"} and state.view()["links"] == []


def test_citations_link_the_speaker_to_whoever_is_cited():
    state = _stage([_msg("m1", "architect", "제안", speech_no=2), _msg("m2", "orchestrator", "정리", speech_no=3)])
    state.apply({"type": EventType.MESSAGE_STREAM_START, "message": _msg("m3", "coder", speech_no=4)})
    state.apply(_chunk("m3", "[S2] 와 [S2], [S3], 제 [S4], 없는 [S9], 쟁점 [I-1], 링크 [S2](https://x)"))
    assert state.view()["links"] == [
        {"kind": "cite", "from": "coder", "to": "architect", "label": "S2"},
        {"kind": "cite", "from": "coder", "to": "orchestrator", "label": "S3"},
    ]
    state.apply(_chunk("m3", " 이어지는 말" * 40))
    assert state.view()["links"] == [], "말풍선에서 지나간 인용은 선도 걷습니다"
    state.apply(_chunk("m3", " [S3]"))
    state.apply(_added("m3", "coder", "끝 [S3]", speech_no=4))
    assert state.view()["links"] == [], "말하는 동안만 잇습니다"


@pytest.mark.parametrize("event, kind", [
    (EventType.TOOL_APPROVAL_REQUESTED, "tool"), (EventType.USER_QUESTION_REQUESTED, "question"),
    (EventType.PLAN_APPROVAL_REQUESTED, "plan"), (EventType.TOOL_BUDGET_EXHAUSTED, "tool_budget"),
    (EventType.CONTEXT_WINDOW_EXHAUSTED, "context_window"),
])
def test_an_agent_waiting_for_a_person_is_marked(event, kind):
    run = TurnRun("s", "요청")
    card = {"id": "c1", "agent_key": "coder", "agent_name": "Coder"}
    if event in (EventType.TOOL_BUDGET_EXHAUSTED, EventType.CONTEXT_WINDOW_EXHAUSTED):
        card["kind"] = kind
    run.apply({"type": event, **card})
    waiting = {a["key"]: a["waiting"] for a in _stage().view(now=Activity.of(run))["actors"]}
    assert waiting == {"orchestrator": "", "architect": "", "coder": WAITING_LABELS[kind]}


def test_a_run_that_is_over_shows_no_activity():
    run = TurnRun("s", "요청")
    run.apply({"type": EventType.TOOL_STARTED, "message_id": "m1", "tool_name": "a"})
    run.apply(_consultation(EventType.PEER_CONSULTATION_STARTED))
    run.apply({"type": EventType.LEDGER_UPDATED, "ledger": "장부"})
    assert Activity.of(run) == Activity({"m1": "a"}, [("coder", "architect", "Architect")], {}, "장부")
    run.status = "cancelled"
    assert Activity.of(run) == Activity.of(None) == Activity()


# ---------------------------------------------------------------- 장부


def _ledger(*open_issues: str, decided: int = 0) -> str:
    items = "\n".join(f"- {text}" for text in open_issues) or "- 없음"
    return "## 결정 사항\n" + "- 결정\n" * decided + f"\n## 미해결 쟁점\n{items}\n"


def test_the_board_marks_issues_opened_and_closed_in_this_turn():
    board = ledger_board(_ledger("[I-1] 하나", "[I-2] 둘", decided=1), _ledger("[I-2] 둘", "[I-3] 셋", decided=2))
    assert board["counts"] == "미해결 2 · 결정 2 (+1) · 기각 0"
    assert [(i["no"], i["text"], i["state"]) for i in board["items"]] == [
        (2, "둘", "open"), (3, "셋", "new"), (1, "하나", "closed"),
    ]
    assert board["more"] == 0
    assert ledger_board("", "") is None and ledger_board(_ledger("[I-1] 하나"), "  ") is None


def test_the_board_keeps_to_its_rows_and_counts_the_rest():
    before = _ledger(*(f"[I-{n}] 쟁점" for n in range(1, 6)))
    after = _ledger(*(f"[I-{n}] 쟁점" for n in range(4, 12)))
    board = ledger_board(before, after)
    assert [i["state"] for i in board["items"]] == ["open", "open", "closed", "closed"] and len(board["items"]) == BOARD_ROWS
    assert board["more"] == 8 + 3 - BOARD_ROWS
    all_closed = ledger_board(before, _ledger())
    assert [i["state"] for i in all_closed["items"]] == ["closed"] * 4 and all_closed["more"] == 1


def test_the_board_follows_the_ledger_of_the_running_turn():
    state = StageState()
    state.load(CAST, [], [], set(), ledger=_ledger("[I-1] 하나"), ledger_before=_ledger("[I-1] 하나"))
    assert [i["state"] for i in state.view()["board"]["items"]] == ["open"]
    now = Activity(ledger=_ledger("[I-2] 둘"))
    assert [i["state"] for i in state.view(now=now)["board"]["items"]] == ["new", "closed"]


# ---------------------------------------------------------------- 페이지


@pytest_asyncio.fixture
async def session_id() -> str:
    await init_db("sqlite+aiosqlite:///:memory:")
    sid = f"stage-{uuid.uuid4().hex[:8]}"
    async with get_session_factory()() as db:
        db.add(SessionModel(id=sid, title="토론장 시험", active_agents=["orchestrator", "coder"]))
        db.add(MessageModel(session_id=sid, sender_key="user", sender_name="사용자", content="요청", msg_type="user"))
        db.add(MessageModel(
            session_id=sid, sender_key="coder", sender_name="Coder", content="코더의 첫 발언입니다",
            round_number=1, msg_type="agent",
        ))
        await db.commit()
    return sid


def _texts(client) -> List[str]:
    return [e.text for e in client.elements.values() if isinstance(e, (ui.label, ui.badge)) and e.text]


@pytest.mark.asyncio
async def test_a_missing_conversation_only_says_so(ui_page, session_id):
    with ui_page:
        await StagePage("no-such-session").build()
    assert "해당 대화를 찾을 수 없습니다. 삭제되었거나 잘못된 주소입니다." in _texts(ui_page)
    assert not [e for e in ui_page.elements.values() if isinstance(e, StageCanvas)]


@pytest.mark.asyncio
async def test_only_the_participants_are_seated(ui_page, session_id):
    """`header().agents` 에는 conf.json 의 에이전트가 모두 있습니다. 켜 두지 않은 에이전트는 앉지 않습니다."""
    with ui_page:
        page = StagePage(session_id)
        await page.build()
    assert page.canvas is not None
    view = page.canvas.props["view"]
    assert {a["key"] for a in view["actors"]} == {"orchestrator", "coder"}
    assert page.canvas.props["fallback"] == focus_url(session_id, ["orchestrator", "coder"])
    assert page.panel is not None and page.panel.visible is False
    assert page.status.label.text.startswith("대기 중")


@pytest.mark.asyncio
async def test_a_single_agent_chat_seats_the_one_who_answers(ui_page, session_id):
    """체크는 여럿인데 답하는 사람은 하나인 대화. 저장된 순서가 아니라 엔진이 고르는 사람이 앉습니다."""
    pool = get_agent_pool()
    partner = chat_partner(pool.list_all())
    checked = [a.key for a in reversed(order_by_priority(pool.list_all()))]
    async with get_session_factory()() as db:
        session = await db.get(SessionModel, session_id)
        session.strategy, session.active_agents = "single_agent_chat", checked
        await db.commit()
        head = await read_session_header(db, session_id, pool)
    assert len(checked) > 2 and head is not None and head.participants == [partner.key]


@pytest.mark.asyncio
async def test_a_finished_turn_still_shows_which_issues_it_closed(ui_page, session_id):
    """마지막 장부는 합성과 함께 저장되고 곧 턴이 끝납니다. 끝난 뒤에도 직전 턴의 장부와 견줍니다."""
    first, last = _ledger("[I-1] 하나", "[I-2] 둘"), _ledger("[I-2] 둘", decided=1)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    async with get_session_factory()() as db:
        for hours, memory in ((0, {"decision_ledger": first}), (1, None), (2, {"decision_ledger": last})):
            db.add(TurnModel(session_id=session_id, memory=memory, started_at=start + timedelta(hours=hours)))
        (await db.get(SessionModel, session_id)).decision_ledger = last
        await db.commit()
    with ui_page:
        page = StagePage(session_id)
        await page.build()
        board = page.canvas.props["view"]["board"]
        assert [(i["no"], i["state"]) for i in board["items"]] == [(2, "open"), (1, "closed")]

        # 다음 턴이 진행 중이면 저장된 장부가 그 턴의 시작점입니다.
        await page.render([], set(), TurnRun(session_id, "다음 요청"))
        assert [(i["no"], i["state"]) for i in page.canvas.props["view"]["board"]["items"]] == [(2, "open")]


@pytest.mark.asyncio
@pytest.mark.parametrize("handed_over, before", [(False, ""), (True, "장부")])
async def test_inherited_issues_are_not_called_new_after_the_first_turn(session_id, handed_over, before):
    async with get_session_factory()() as db:
        (await db.get(SessionModel, session_id)).decision_ledger = "장부"
        await db.commit()
        if handed_over:
            session_id = (await continue_session(db, session_id))["session_id"]
        turn = TurnModel(session_id=session_id, memory={"decision_ledger": "장부"})
        db.add(turn)
        await db.flush()
        db.add(MessageModel(
            session_id=session_id, sender_key="orchestrator", sender_name="Master", content="합성",
            msg_type="orchestrator", turn_id=turn.id,
        ))
        await db.commit()
        assert await read_ledger_span(db, session_id) == LedgerSpan(saved="장부", before_last_turn=before)


@pytest.mark.asyncio
async def test_choosing_an_agent_opens_its_speeches_and_choosing_again_closes_them(ui_page, session_id):
    with ui_page:
        page = StagePage(session_id)
        await page.build()
        await page.select("coder")
        assert page.panel.visible and page.panel_title.text.endswith("발언 전문")
        assert len(page.timeline._cards_by_id) == 1  # noqa: SLF001 - 사용자 요청은 싣지 않습니다
        assert page.canvas.props["view"]["selected"] == "coder"

        await page.apply(_start("m-live", "coder"))
        await page.apply(_chunk("m-live", "이어지는 발언"))
        await page.apply(_start("m-other", "orchestrator"))
        assert set(page.timeline._active_streams) == {"m-live"}  # noqa: SLF001 - 고른 에이전트만

        await page.select("coder")
        assert not page.panel.visible and page.canvas.props["view"]["selected"] == ""


@pytest.mark.asyncio
async def test_the_scene_is_sent_only_when_it_changed(ui_page, session_id, monkeypatch):
    sent: List[Dict[str, Any]] = []
    monkeypatch.setattr(StageCanvas, "run_method", lambda self, name, *args: sent.append(args[0]))
    with ui_page:
        page = StagePage(session_id)
        await page.build()
        sent.clear()
        page.paint()
        assert sent == [], "바뀐 것이 없으면 보내지 않습니다"
        for piece in ("하나 ", "둘 ", "셋"):
            await page.apply(_start("m1", "coder") if piece == "하나 " else _chunk("m1", piece))
        page.paint()
    assert len(sent) == 1, "이벤트마다가 아니라 그릴 때 한 번 보냅니다"


@pytest.mark.asyncio
async def test_the_list_links_to_each_conversation(ui_page, session_id):
    with ui_page:
        await build_stage_list()
    links = [e.props.get("href") for e in ui_page.elements.values() if isinstance(e, ui.link)]
    assert stage_url(session_id) in links


def test_the_pages_are_registered():
    import app.main  # noqa: F401 - 페이지는 앱을 조립할 때 등록됩니다
    from nicegui import app as nicegui_app

    paths = {getattr(route, "path", "") for route in nicegui_app.routes}
    assert {STAGE_PAGE, STAGE_PAGE + "/{session_id}"} <= paths


def test_visitors_cannot_open_the_stage():
    """체험 방문자의 통로에 토론장은 없습니다. 주인의 대화를 모두 볼 수 있는 화면입니다."""
    from app.trial.gate import guest_path_allowed

    assert not guest_path_allowed(STAGE_PAGE) and not guest_path_allowed(stage_url("abc"))


# ---------------------------------------------------------------- 브라우저 쪽 파일


def test_nicegui_still_ships_the_three_js_bundle_the_stage_imports():
    script = STAGE_JS.read_text(encoding="utf-8")
    imported = re.search(r'import \{([^}]+)\} from "nicegui-scene"', script)
    assert imported is not None
    names = {name.strip() for name in imported[1].split(",")}
    bundle = (THREE_DIST / "index.js").read_text(encoding="utf-8")
    exported = bundle[bundle.rindex("export{"):]
    missing = {n for n in names if not re.search(rf"\b{n}\b", exported)}
    assert not missing, f"NiceGUI 의 three.js 묶음에 없습니다: {missing}"


def test_the_stage_loads_nothing_from_the_internet():
    for path in STAGE_JS.parent.glob("*"):
        if path.is_file():
            assert not re.search(r"https?://|//cdn", path.read_text(encoding="utf-8")), path.name


def test_the_script_is_carried_by_the_source_package():
    packed = {rel for _src, rel in package_source.collect_dir(ROOT / "app", "app")}
    assert "app/ui/stage/stage.js" in packed


def test_the_page_never_starts_or_answers_a_turn():
    """읽기 전용 화면입니다. 실행기에 일을 시키는 호출이 들어오면 실패합니다."""
    source = Path(stage_page.__file__).read_text(encoding="utf-8")
    assert not re.search(r"runner\.(start|cancel|request_stop|interject|resolve|answer)", source)
