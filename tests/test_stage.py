"""3D 토론장(`/stage`) 시험.

장면을 만드는 규칙(`app/ui/stage/state.py`)은 브라우저 없이 시험하고, 페이지는 메모리 DB 위에 실제로 그려 봅니다.
three.js 는 NiceGUI 의 묶음을 빌려 쓰므로, NiceGUI 를 올렸을 때 묶음의 위치나 이름이 바뀌면 여기서 드러나야 합니다.
"""

from __future__ import annotations

import math
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List

import pytest
import pytest_asyncio
from nicegui import ui

import package_source
from app.agents.pool import get_agent_pool
from app.common.events import EventType
from app.common.routes import STAGE_PAGE, focus_url, stage_url
from app.database.models import MessageModel, SessionModel
from app.database.session import get_session_factory, init_db
from app.orchestration.run.turn_run import TurnRun
from app.orchestration.strategies import chat_partner, order_by_priority
from app.services.session_records import read_session_header
from app.ui.stage import page as stage_page
from app.ui.stage.canvas import THREE_DIST, StageCanvas
from app.ui.stage.page import StagePage, build_stage_list
from app.ui.stage.state import BUBBLE_CHARS, SEAT_GAP, Actor, StageState, bubble_text, seat_order, seat_positions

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
    state.load(CAST, list(messages), set(streaming))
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
    events = [
        _start("m1", "architect"), _chunk("m1", "설계를 "), _chunk("m1", "말합니다"),
        _added("m1", "architect", "설계를 말합니다."),
        _start("m2", "coder"), _start("m3", "orchestrator"), _chunk("m3", "정리"), _chunk("m2", "구현을 "),
    ]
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
