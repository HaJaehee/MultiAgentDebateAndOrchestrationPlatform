"""그래프 편집 페이지(`/graphs/{id}`)를 실제로 그려 봅니다 (`app/ui/graph_page.py` 의 `GraphEditorPage`).

캔버스는 브라우저의 스크립트라 여기서는 돌지 않습니다. 캔버스에 보내는 명령은 가로채 기록하고,
`getGraph` 에는 지금 그래프를 캔버스 모양으로 돌려줍니다.
"""

from __future__ import annotations

from typing import Any, List, Tuple

import pytest
from nicegui import ui

from app.common import graph_store
from app.orchestration.graphs import graph_files
from app.orchestration.graphs.graph import parse_graph
from app.ui import graph_page as gp
from tests.test_graph_debate import example

pytestmark = pytest.mark.asyncio

GRAPH = {**example(), "id": "review", "name": "검토 줄"}


def _texts(client) -> List[str]:
    return [e.text for e in client.elements.values() if isinstance(e, (ui.label, ui.badge)) and e.text]


def _labels(client, kind) -> List[str]:
    return [e.props.get("label") for e in client.elements.values() if isinstance(e, kind)]


@pytest.fixture
def graphs(tmp_path, monkeypatch):
    monkeypatch.setattr(graph_store, "graphs_dir", lambda: tmp_path)
    graph_files.save_graph(parse_graph(GRAPH))
    return tmp_path


@pytest.fixture
def canvas_calls(monkeypatch) -> List[Tuple[Any, ...]]:
    calls: List[Tuple[Any, ...]] = []

    async def answer(value):
        return value

    def run_method(self, name, *args, **kwargs):
        calls.append((name, *args))
        if name == "getGraph":  # `graph_canvas.js` 의 getGraph() 는 파일과 같은 모양의 노드·선을 돌려줍니다
            return answer({"nodes": GRAPH["nodes"], "edges": GRAPH["edges"]})
        return None

    monkeypatch.setattr(gp.GraphCanvas, "run_method", run_method)
    return calls


async def test_a_missing_graph_only_says_so(ui_page, graphs):
    with ui_page:
        await gp.GraphEditorPage("nope").build()
    assert "그래프 파일이 없습니다: data/graphs/nope.json" in _texts(ui_page)


async def test_the_editor_draws_and_reports_the_graph(ui_page, graphs, canvas_calls):
    with ui_page:
        page = gp.GraphEditorPage("review")
        await page.build()
    texts = _texts(ui_page)
    assert "data/graphs/review.json" in texts and "선택된 요소 없음" in texts
    assert page.name_input.value == "검토 줄"
    assert any(t.startswith("호출 횟수는 상한이 지정되지 않은 노드를") for t in texts), "첫 화면에 검증 결과"
    assert page.dirty is False and page.dirty_badge.visible is False


async def test_the_inspector_shows_the_fields_of_each_node_kind(ui_page, graphs, canvas_calls):
    with ui_page:
        page = gp.GraphEditorPage("review")
        await page.build()

        page.show_node("gate", {"type": "gate", "question": "치명적 결함이 없는가?"})
        assert "판정 질문" in _labels(ui_page, ui.textarea)
        assert "판정 실패 시 기본 분기" in _labels(ui_page, ui.select)

        page.show_node("impl", {"type": "agent", "agent": "ghost"})
        selects = _labels(ui_page, ui.select)
        assert {"에이전트", "참조 맥락", "다중 입력 대기 조건"} <= set(selects)
        agent_select = next(e for e in ui_page.elements.values()
                            if isinstance(e, ui.select) and e.props.get("label") == "에이전트")
        assert agent_select.options["ghost"] == "(없거나 비활성화됨) ghost"

        page.show_node("start", {"type": "start"})
        assert "판정 질문" not in _labels(ui_page, ui.textarea)
        assert any(isinstance(e, ui.switch) and e.text == "오케스트레이터 계획 포함" for e in ui_page.elements.values())

        page.show_edge("e8", {"from": ["gate", "no"], "to": ["impl", "in"], "carry": "digest"})
        assert "gate (아니오) → impl" in _texts(ui_page)
        assert gp.CARRY_HELP["digest"] in _texts(ui_page)


async def test_editing_marks_the_page_dirty_and_saving_cleans_it(ui_page, graphs, canvas_calls):
    with ui_page:
        page = gp.GraphEditorPage("review")
        await page.build()
        page.add_node({"type": "merge"})
        assert page.dirty is True and page.dirty_badge.visible is True
        assert ("addNode", {"type": "merge"}) in canvas_calls

        page.name_input.set_value("고친 이름")
        assert await page.save() is True
    assert page.dirty is False and page.dirty_badge.visible is False
    assert ("markClean",) in canvas_calls
    assert graph_files.load_graph("review").name == "고친 이름"


async def test_save_as_writes_a_new_file_and_leaves_the_current_one(ui_page, graphs, canvas_calls):
    with ui_page:
        page = gp.GraphEditorPage("review")
        await page.build()
        page.mark_dirty()
        assert await page.save(target_id="review-2", name="사본") is True
    assert graph_files.load_graph("review-2").name == "사본"
    assert graph_files.load_graph("review").name == "검토 줄"
    assert page.dirty is True, "다른 이름으로 저장은 지금 편집 상태를 그대로 둡니다"


async def test_validate_reports_on_the_canvas_graph(ui_page, graphs, canvas_calls):
    with ui_page:
        page = gp.GraphEditorPage("review")
        await page.build()
        report = await page.validate()
    assert report is not None
    assert report.summary() in _texts(ui_page)
