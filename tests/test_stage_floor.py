"""3D 토론장의 그래프 무대 시험 (`app/ui/stage/floor.py`).

발판의 배치, 선이 지나가는 길, 누가 어느 발판에 서는지를 브라우저 없이 시험합니다. 진행 중인 토론과 다시 보기가 같은
무대를 보여 주는지는 `test_stage_replay.py` 가 실제 엔진으로 견줍니다.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest

from app.agents.pool import get_agent_pool
from app.common.events import EventType
from app.database.models import MessageModel, SessionModel, TurnModel
from app.database.session import get_session_factory, init_db
from app.orchestration import turns
from app.orchestration.graphs.graph_run import GraphRunTracker
from app.orchestration.run.turn_run import TurnRun
from app.services.turn_recording import latest_turn_graph, read_turn_recording
from app.ui.stage.floor import CLEARANCE, COLUMN, ROW, STAGGER, curve, floor_of, graph_progress
from app.ui.stage.page import StagePage
from app.ui.stage.seats import Actor
from app.ui.stage.state import Activity, StageState
from tests.test_graph_debate import example

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
CAST = [Actor("orchestrator", "Master", "#111111"), Actor("architect", "Architect", "#222222"),
        Actor("coder", "Coder", "#333333"), Actor("critic", "Critic", "#444444")]


def _graph(nodes: Dict[str, Any], edges: List[tuple]) -> Dict[str, Any]:
    """`{노드 id: (종류, 에이전트, 좌표)}` 와 `(에서, 핀, 으로)` 로 만든 그래프."""
    return {
        "id": "g", "name": "g",
        "nodes": [
            {"id": key, "type": kind, "pos": pos, **({"agent": agent} if agent else {}),
             **({"question": "?"} if kind == "gate" else {})}
            for key, (kind, agent, pos) in nodes.items()
        ],
        "edges": [{"id": f"e{i}", "from": [a, port], "to": [b, "in"]} for i, (a, port, b) in enumerate(edges, start=1)],
    }


def _said(node: str, port: str = "out", mid: str = "", **extra: Any) -> Dict[str, Any]:
    return {"id": mid or f"{node}-{port}", "graph_node_id": node, "graph_port": port, "round_number": 1, **extra}


def _show(spec: Dict[str, Any], records: List[Dict[str, Any]] = (), running=(), speaking=(), actors=CAST):
    seats, floor = floor_of(spec).show(actors, graph_progress(spec, records, running), speaking)
    places = {tuple(pad[k] for k in "xz"): pad["id"] for pad in floor["pads"]}
    return {s.actor.key: places.get(s.at, "") for s in seats}, {pad["id"]: pad for pad in floor["pads"]}, floor


# ---------------------------------------------------------------- 배치


def test_pads_keep_the_order_of_the_editor_with_even_steps():
    spec = _graph({
        "s": ("start", None, [0, 300]), "a": ("agent", "architect", [900, 0]), "b": ("agent", "coder", [930, 620]),
        "g": ("gate", None, [1000, 310]), "e": ("end", None, [5000, 290]),
    }, [("s", "out", "a"), ("a", "out", "g"), ("b", "out", "g"), ("g", "yes", "e")])
    at = floor_of(spec).at
    assert at["a"][0] == at["b"][0], "조금 어긋나게 놓은 노드는 같은 열입니다"
    assert [at[k][0] - at["s"][0] for k in ("a", "g", "e")] == pytest.approx([COLUMN, 2 * COLUMN, 3 * COLUMN])
    assert at["s"][1] == at["g"][1] == at["e"][1] and at["a"][1] == at["g"][1] - ROW and at["b"][1] == at["g"][1] + ROW
    assert max(z for _x, z in at.values()) == 0 and at["s"][0] == -at["e"][0], "맨 앞줄이 0 이고 좌우의 가운데가 0 입니다"


def test_pads_right_behind_each_other_are_staggered():
    """곧게 놓으면 앞사람의 머리와 이름표가 뒷사람을 가립니다. 옆 열과는 그대로 떨어져 있어야 합니다."""
    rows = {f"a{i}": ("agent", f"a{i}", [200, 100 * i]) for i in range(4)}
    spec = _graph({"s": ("start", None, [0, 100]), **rows, "b": ("agent", "coder", [400, 100]), "e": ("end", None, [600, 100])},
                  [("s", "out", k) for k in rows] + [(k, "out", "b") for k in rows] + [("b", "out", "e")])
    at = floor_of(spec).at
    assert [round(at[f"a{i + 1}"][0] - at[f"a{i}"][0], 3) for i in range(3)] == [STAGGER, -STAGGER, STAGGER]
    pads = list(at.values())
    assert min(math.dist(a, b) for i, a in enumerate(pads) for b in pads[:i]) >= COLUMN - 1e-6


def test_nodes_drawn_on_top_of_each_other_get_separate_pads():
    spec = _graph({"s": ("start", None, [0, 0]), "a": ("agent", "architect", [10, 5]), "e": ("end", None, [20, 0])},
                  [("s", "out", "a"), ("a", "out", "e")])
    assert len(set(floor_of(spec).at.values())) == 3


def test_a_graph_without_coordinates_is_laid_out_along_the_flow():
    at = floor_of(example()).at
    assert [k for k, _p in sorted(at.items(), key=lambda item: item[1][0]) if k != "sec"] == [
        "start", "design", "impl", "merge", "gate", "end",
    ]
    assert round(abs(at["impl"][0] - at["sec"][0]), 3) == STAGGER and at["sec"][1] - at["impl"][1] == ROW, "동시에 실행되는 노드는 앞뒤로 놓입니다"


def test_edges_go_around_other_pads_and_each_other():
    spec = _graph({
        "s": ("start", None, [0, 0]), "a": ("agent", "architect", [200, 0]), "b": ("agent", "coder", [400, 0]),
        "g": ("gate", None, [600, 0]), "e": ("end", None, [800, 0]),
    }, [("s", "out", "a"), ("a", "out", "b"), ("b", "out", "g"), ("g", "yes", "e"), ("g", "no", "b"), ("g", "no", "a"), ("s", "out", "g")])
    floor = floor_of(spec)
    _where, _pads, view = _show(spec)
    middles = []
    for edge in view["edges"]:
        path = curve(tuple(edge["from"]), tuple(edge["to"]), edge["bend"])
        others = [p for p in floor.at.values() if list(p) not in (edge["from"], edge["to"])]
        assert all(math.dist(pad, point) >= CLEARANCE - 1e-6 for pad in others for point in path), edge["id"]
        middles.append(path[len(path) // 2])
    assert all(math.dist(a, b) > 0.4 for i, a in enumerate(middles) for b in middles[:i]), "오가는 선이 겹치지 않습니다"
    assert [e["bend"] for e in view["edges"][:4]] == [0, 0, 0, 0], "막는 것이 없으면 곧게 긋습니다"


# ---------------------------------------------------------------- 서는 자리


def test_everyone_starts_where_they_will_first_be_needed():
    where, pads, _floor = _show(example())
    assert where == {"orchestrator": "start", "architect": "design", "coder": "impl", "critic": "sec"}
    assert {pad["state"] for pad in pads.values()} == {"idle"}
    _where, pads, _floor = _show(example(), speaking={"orchestrator"})
    assert pads["start"]["state"] == "running", "계획을 세우는 동안에는 시작 발판이 켜집니다"


def test_the_orchestrator_walks_from_merge_to_gate_to_the_end():
    done = [_said("design"), _said("impl"), _said("sec")]
    assert _show(example(), done)[0]["orchestrator"] == "start"
    assert _show(example(), done, running=["merge"])[0]["orchestrator"] == "merge"
    done.append(_said("merge"))
    where, pads, _floor = _show(example(), done, running=["gate"])
    assert where["orchestrator"] == "gate" and pads["gate"]["note"] == "진행 중"

    refused = [*done, _said("gate", "no")]
    where, pads, floor = _show(example(), refused, running=["impl"])
    assert where["orchestrator"] == "gate" and pads["gate"]["note"] == "아니오"
    assert {e["label"]: e["state"] for e in floor["edges"] if e["label"]} == {"예": "idle", "아니오": "active"}
    assert _show(example(), [*refused, _said("impl", mid="again")])[1]["impl"]["note"] == "2회차"

    passed = [*refused, _said("gate", "yes")]
    where, pads, _floor = _show(example(), passed)
    assert where["orchestrator"] == "end" and pads["gate"]["note"] == "예 · 2회차" and pads["end"]["state"] == "done"
    assert _show(example(), passed, speaking={"orchestrator"})[1]["end"]["state"] == "running"


def test_the_latest_verdict_is_told_to_the_browser():
    def verdict(*gates):
        return _show(example(), [_said("gate", port, round_number=step, mid=f"g{step}") for step, port in gates])[2]["verdict"]

    assert verdict() is None
    assert verdict((4, "no")) == {"by": "orchestrator", "step": 4, "port": "no"}
    assert verdict((4, "no"), (7, "yes")) == {"by": "orchestrator", "step": 7, "port": "yes"}


def test_only_the_edge_that_was_followed_lights_up_when_a_node_runs_again():
    def into_impl(records, running) -> Dict[str, str]:
        floor = _show(example(), records, running)[2]
        return {e["id"]: e["state"] for e in floor["edges"] if e["id"] in ("e2", "e8")}

    records = [_said("design", round_number=1)]
    assert into_impl(records, ["impl", "sec"]) == {"e2": "active", "e8": "idle"}
    records += [_said(n, p, round_number=i) for n, p, i in (("impl", "out", 2), ("sec", "out", 2), ("merge", "out", 3), ("gate", "no", 4))]
    assert into_impl(records, ["impl"]) == {"e2": "taken", "e8": "active"}, "설계에서 다시 흐른 것은 아닙니다"
    streaming = [*records, _said("impl", mid="again", round_number=5)]
    assert into_impl(streaming, ["impl"]) == {"e2": "taken", "e8": "active"}


def test_a_turn_stopped_early_still_ends_with_the_synthesis():
    where, pads, _floor = _show(example(), [_said("design"), {"id": "syn", "turn_started_at": T0}])
    assert where["orchestrator"] == "end" and pads["end"]["state"] == "idle", "거기까지 이어진 길은 없습니다"


def test_an_agent_with_several_nodes_stands_at_the_running_or_the_last_one():
    spec = _graph({
        "s": ("start", None, [0, 0]), "one": ("agent", "coder", [200, 0]), "two": ("agent", "coder", [400, 0]),
        "three": ("agent", "coder", [400, 200]), "e": ("end", None, [600, 0]),
    }, [("s", "out", "one"), ("one", "out", "two"), ("one", "out", "three"), ("two", "out", "e"), ("three", "out", "e")])
    assert _show(spec)[0]["coder"] == "one"
    where, pads, _floor = _show(spec, [_said("one")], running=["two", "three"])
    assert where["coder"] == "two" and pads["two"]["state"] == pads["three"]["state"] == "running", "사람은 하나입니다"
    assert _show(spec, [_said("one"), _said("two"), _said("three")])[0]["coder"] == "three"


def test_agents_outside_the_graph_wait_in_a_row_behind():
    guests = [Actor("legal", "Legal", "#555555"), Actor("old", "Old", "#666666")]
    seats, floor = floor_of(example()).show([*CAST, *guests], graph_progress(example(), []))
    behind = [s for s in seats if s.actor in guests]
    assert {s.at[1] for s in behind} == {min(pad["z"] for pad in floor["pads"]) - ROW} and behind[0].at != behind[1].at
    assert all(s.look[1] > 0 for s in seats)


def test_failures_and_visit_caps_are_written_on_the_pad():
    records = [_said("design", msg_type="error"), {"id": "cap", "graph_node_id": "impl", "graph_port": None, "round_number": 2}]
    where, pads, _floor = _show(example(), records)
    assert (pads["design"]["state"], pads["design"]["note"]) == ("error", "실패") and pads["impl"]["note"] == "방문 상한"
    assert where["coder"] == "impl"
    assert pads["design"]["label"] == "설계" and pads["design"]["color"] == "#222222"
    assert pads["start"]["label"] == "시작" and pads["end"]["label"] == "최종 합성"


def test_a_pad_without_a_label_carries_the_name_of_its_agent():
    spec = _graph({"s": ("start", None, [0, 0]), "a": ("agent", "coder", [200, 0]), "b": ("agent", "gone", [400, 0]),
                   "e": ("end", None, [600, 0])}, [("s", "out", "a"), ("a", "out", "b"), ("b", "out", "e")])
    pads = _show(spec)[1]
    assert pads["a"]["label"] == "Coder" and (pads["b"]["label"], pads["b"]["color"]) == ("gone", "")


# ---------------------------------------------------------------- 장면


def test_the_scene_follows_the_run_and_keeps_it_until_the_records_are_read():
    run = TurnRun("s", "요청")
    state = StageState()
    state.load(CAST, [a.key for a in CAST], [], set(), strategy="graph_debate")
    assert state.view(now=Activity.of(run))["floor"] is None, "그래프를 모르면 반원에 앉습니다"
    run.apply({"type": EventType.GRAPH_STARTED, "spec": example(), "max_steps": 9})
    run.apply({"type": EventType.GRAPH_STEP_STARTED, "step": 1, "nodes": [{"id": "design"}]})

    def running() -> List[str]:
        return [p["id"] for p in state.view(now=Activity.of(run))["floor"]["pads"] if p["state"] == "running"]

    assert running() == ["design"]
    run.status = "finished"
    run.apply({"type": EventType.TURN_COMPLETED})
    assert running() == [], "턴이 끝나도 반원으로 돌아가지 않습니다"


def test_the_tracker_lists_outputs_in_the_order_they_were_recorded():
    tracker = GraphRunTracker.from_history(example(), [_said("design"), _said("impl"), _said("sec", None), _said("design", mid="x")])
    assert tracker.outputs() == [("design", 1, "out"), ("impl", 1, "out"), ("design", 1, "out")], "방문 상한 안내는 출력이 아닙니다"


# ---------------------------------------------------------------- 기록


async def _turn(db, sid: str, start: int, strategy: str, graph: Any, **note: Any) -> str:
    turn = TurnModel(session_id=sid, status="completed", started_at=T0 + timedelta(minutes=start),
                     finished_at=T0 + timedelta(minutes=start + 1),
                     config={"strategy": strategy, "graph": graph, "active_agents": ["orchestrator"]})
    db.add(turn)
    await db.flush()
    at = T0 + timedelta(minutes=start, seconds=5)
    for i, (key, extra) in enumerate((("orchestrator", note), ("coder", {"graph_node_id": "impl", "graph_port": "out"}))):
        db.add(MessageModel(
            id=f"{sid}-{start}-{key}", session_id=sid, turn_id=turn.id, sender_key=key, sender_name=key, content="발언",
            msg_type="agent", created_at=at + timedelta(seconds=i), started_at=at + timedelta(seconds=i),
            finished_at=at + timedelta(seconds=i + 1), **extra,
        ))
    await db.commit()
    return turn.id


@pytest.mark.asyncio
async def test_each_turn_keeps_its_own_graph(ui_page):
    """대화에는 마지막 그래프만 남습니다. 그래프를 바꾼 뒤에도 앞선 턴은 그때의 그래프로 보여야 합니다."""
    await init_db("sqlite+aiosqlite:///:memory:")
    first, second = example(name="처음"), example(name="바꾼 뒤")
    note = {"turn_meta": turns.meta(turns.KIND_GRAPH_DRAFT, spec=second)}
    async with get_session_factory()() as db:
        db.add(SessionModel(id="floor", title="그래프", strategy="graph_debate", graph_snapshot=second,
                            active_agents=["orchestrator", "coder"]))
        await db.commit()
        old = await _turn(db, "floor", 0, "graph_debate", first)
        plain = await _turn(db, "floor", 10, "sequential_debate", None)
        before_records = await _turn(db, "floor", 20, "graph_debate", None)
        drawn = await _turn(db, "floor", 30, "adaptive_graph", None, **note)
        recordings = [await read_turn_recording(db, "floor", t, get_agent_pool()) for t in (old, plain, before_records, drawn)]
        assert [r.graph_spec and r.graph_spec["name"] for r in recordings] == ["처음", None, None, "바꾼 뒤"]
        assert set(recordings[0].participants) == {"orchestrator", "architect", "coder", "critic"}, "그 턴의 그래프에서 셉니다"
        assert await latest_turn_graph(db, "floor") == (drawn, second)
        assert await latest_turn_graph(db, "no-such-session") is None

    with ui_page:
        page = StagePage("floor")
        await page.build()
        floor = page.canvas.props["view"]["floor"]
        assert [p["id"] for p in floor["pads"] if p["state"] == "done"] == ["start", "impl"]
        # 창이 턴보다 먼저 붙었습니다. 턴이 열리면 그 턴의 그래프로 바꿉니다.
        async with get_session_factory()() as db:
            await _turn(db, "floor", 40, "sequential_debate", None)
        await page.apply({"type": EventType.TURN_OPENED, "turn_id": "t"})
        page.paint()
        assert page.canvas.props["view"]["floor"] is None
