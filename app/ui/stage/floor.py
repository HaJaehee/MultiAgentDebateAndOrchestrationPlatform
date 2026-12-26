"""그래프 토론의 무대. 노드마다 바닥에 발판을 놓고, 누가 어느 발판에 서는지 정합니다.

반원과 달리 에이전트가 움직입니다. 맡은 노드가 실행되면 그 발판으로 걸어가고, 끝나면 다음에 맡은 노드가 실행될
때까지 거기 서 있습니다. 오케스트레이터는 시작(계획) → 취합·판정 → 최종 합성 발판을 오갑니다.

* 발판의 순서는 그래프 편집기에서 놓은 좌표를 따르고, 간격은 고르게 맞춥니다. 좌표를 그대로 줄이면 노드를 넓게 벌려
  놓은 그래프에서 사람이 너무 작아집니다.
* 어디까지 실행됐는지는 메인 화면의 그래프와 같은 `GraphRunTracker` 에서 읽습니다.
* 한 에이전트가 두 노드를 동시에 맡으면 발판은 둘 다 켜지지만, 사람은 하나라 먼저 적힌 쪽에 섭니다.
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from typing import Any, Collection, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from app.common.names import ORCHESTRATOR_KEY
from app.orchestration.graphs.graph import NODE_TYPE_LABELS, GraphEdge, GraphNode, GraphSpec, back_edges, parse_graph
from app.orchestration.graphs.graph_run import DECISION_LABELS, GraphRunTracker, is_turn_closer
from app.ui.components.graph_canvas import auto_layout
from app.ui.stage.seats import SEAT_GAP, Actor, Point, Seat, facing_viewer

# 옆 발판과 앞뒤 발판의 거리. 같은 열에서 앞뒤로 붙은 발판은 이만큼 엇갈리게 놓습니다. 곧게 놓으면 앞사람의 머리와
# 이름표가 뒷사람과 뒤쪽 발판의 이름을 가립니다.
COLUMN, ROW = 2.6, 2.5
STAGGER = 1.3
# 편집기 좌표에서 이만큼(px) 안에 있으면 같은 열, 같은 줄로 봅니다.
SAME_COLUMN, SAME_ROW = 60, 40
# 선이 다른 발판에서 떨어져야 하는 거리와, 피해 가려고 휘어 보는 폭. 양수면 왼쪽에서 오른쪽으로 갈 때 카메라 쪽입니다.
CLEARANCE = 0.95
BENDS = (0.0, 0.95, -0.95, 1.4, -1.4, 2.0, -2.0, 2.8, -2.8)


def graph_progress(
    spec: Mapping[str, Any], messages: Sequence[Mapping[str, Any]], running: Iterable[str] = (),
) -> GraphRunTracker:
    """한 턴의 기록에서 그래프가 어디까지 실행됐는지. 합성이 시작됐으면 그래프는 끝난 것입니다."""
    finished = "end" if any(is_turn_closer(msg) for msg in messages) else None
    return GraphRunTracker.from_history(dict(spec), messages, state={"running": list(running), "finished": finished})


def floor_of(spec: Mapping[str, Any]) -> "GraphFloor":
    """그래프의 무대. 장면을 만들 때마다 부르므로 같은 그래프는 다시 계산하지 않습니다."""
    return _floor(json.dumps(spec, sort_keys=True))


@lru_cache(maxsize=8)
def _floor(spec: str) -> "GraphFloor":
    return GraphFloor(parse_graph(json.loads(spec)))


class GraphFloor:
    """그래프 하나의 발판과 선."""

    def __init__(self, graph: GraphSpec) -> None:
        self.nodes: Dict[str, GraphNode] = {node.id: node for node in graph.nodes}
        self.at = _places(graph)
        self._flow = [self.nodes[node_id] for node_id in _flow_order(graph)]
        self._edges = [edge for edge in graph.edges if edge.source[0] != edge.target[0]]
        self.bends = self._bend_edges(back_edges(graph))

    def show(
        self, actors: Sequence[Actor], progress: GraphRunTracker, speaking: Collection[str] = (),
    ) -> Tuple[List[Seat], Dict[str, Any]]:
        """(에이전트의 자리, 브라우저에 보낼 발판과 선)."""
        run = progress.view()
        standing = {actor.key: self._standing(actor.key, progress, run) for actor in actors}
        moderating = standing.get(ORCHESTRATOR_KEY) if ORCHESTRATOR_KEY in speaking else None
        return self._seats(actors, standing), {
            "pads": [self._pad(node, run, actors, node is moderating) for node in self.nodes.values()],
            "edges": [
                {
                    "id": edge.id, "from": list(self.at[edge.source[0]]), "to": list(self.at[edge.target[0]]),
                    "bend": self.bends[edge.id], "state": self._flow_state(edge, progress, run),
                    "label": DECISION_LABELS.get(edge.source[1], ""),
                }
                for edge in self._edges
            ],
            "verdict": self._verdict(progress),
        }

    # ------------------------------------------------------------ 누가 어디에 서나

    def _standing(self, key: str, progress: GraphRunTracker, run: Mapping[str, Any]) -> Optional[GraphNode]:
        """이 에이전트가 설 발판. 그래프에서 맡은 노드가 없으면 None."""
        done = [node_id for node_id, _step, _port in reversed(progress.outputs())]
        recent = [self.nodes[node_id] for node_id in [*progress.running, *done] if node_id in self.nodes]
        if key != ORCHESTRATOR_KEY:
            return next((node for node in [*recent, *self._flow] if node.agent == key), None)
        ends = [node for node in self._flow if node.type == "end"]
        reached = [node for node in ends if run["nodes"][node.id]["state"] == "done"]
        if not run["running"] and (reached or progress.finished):
            return (reached or ends)[0]
        return next((n for n in recent if n.type in ("merge", "gate")), None) or self._flow[0]

    def _seats(self, actors: Sequence[Actor], standing: Mapping[str, Optional[GraphNode]]) -> List[Seat]:
        placed = [(actor, self.at[node.id]) for actor in actors if (node := standing[actor.key]) is not None]
        # 그래프에 없는 에이전트(이전 턴의 발언자, 자문에 답하는 에이전트)는 맨 뒤에 한 줄로 섭니다.
        others = [actor for actor in actors if standing[actor.key] is None]
        behind = min(z for _x, z in self.at.values()) - ROW
        for i, actor in enumerate(others):
            placed.append((actor, (round((i - (len(others) - 1) / 2) * SEAT_GAP, 3), behind)))
        return facing_viewer(placed)

    # ------------------------------------------------------------ 발판과 선

    def _pad(self, node: GraphNode, run: Mapping[str, Any], actors: Sequence[Actor], moderating: bool) -> Dict[str, Any]:
        at, now = self.at[node.id], run["nodes"][node.id]
        # 시작과 최종 합성은 엔진이 실행하는 노드가 아니라서, 거기 선 오케스트레이터가 말하는 동안을 실행 중으로 봅니다.
        planning = node.type == "start" and not run["has_run"]
        state = "running" if moderating and (planning or node.type == "end") else now["state"]
        actor = next((a for a in actors if a.key == node.agent), None)
        return {
            "id": node.id, "x": at[0], "z": at[1], "state": state, "color": actor.color if actor else "",
            "label": node.label.strip() or (actor.name if actor else node.agent or NODE_TYPE_LABELS[node.type]),
            "note": _pad_note(node, now),
        }

    def _verdict(self, progress: GraphRunTracker) -> Optional[Dict[str, Any]]:
        """가장 최근의 판정 {누가, 몇 단계에서, yes/no}. 판정한 사람이 고개를 끄덕이거나 젓는 데 씁니다."""
        gates = [(step, port) for node_id, step, port in progress.outputs()
                 if node_id in self.nodes and self.nodes[node_id].type == "gate"]
        return {"by": ORCHESTRATOR_KEY, "step": gates[-1][0], "port": gates[-1][1]} if gates else None

    @staticmethod
    def _flow_state(edge: GraphEdge, progress: GraphRunTracker, run: Mapping[str, Any]) -> str:
        """선의 상태. 되돌아온 노드가 다시 실행될 때는 이번에 흘러든 선만 켭니다 — 지난번 뒤로 출력을 낸 노드에서 온 선입니다."""
        state = run["edges"][edge.id]
        if state != "active":
            return state
        source, target = edge.source[0], edge.target[0]
        before = max((s for node_id, s, _port in progress.outputs() if node_id == target and s < progress.step), default=0)
        latest = max((s for node_id, s, _port in progress.outputs() if node_id == source), default=0)
        return "active" if latest >= before else "taken"

    def _bend_edges(self, backward: Collection[str]) -> Dict[str, float]:
        """선마다 휘는 폭. 다른 발판 위를 지나거나 먼저 그은 선과 겹치지 않는 가장 작은 폭을 고릅니다."""
        bends: Dict[str, float] = {}
        drawn: List[Point] = []
        for edge in sorted(self._edges, key=lambda e: e.id in backward):
            start, end = self.at[edge.source[0]], self.at[edge.target[0]]
            others = [at for node_id, at in self.at.items() if node_id not in (edge.source[0], edge.target[0])]

            def trouble(bend: float) -> float:
                path = curve(start, end, bend)
                crossed = sum(max(0.0, CLEARANCE - min(math.dist(pad, p) for p in path)) for pad in others)
                return crossed + sum(math.dist(path[len(path) // 2], middle) < 0.4 for middle in drawn)

            bends[edge.id] = min(BENDS, key=trouble)
            path = curve(start, end, bends[edge.id])
            drawn.append(path[len(path) // 2])
        return bends


def curve(start: Point, end: Point, bend: float, steps: int = 16) -> List[Point]:
    """바닥에 긋는 선 위의 점. 가운데가 직선에서 `bend` 만큼 벗어납니다 (`stage.js` 의 `floorCurve` 와 같은 식)."""
    (x1, z1), (x2, z2) = start, end
    length = math.dist(start, end)
    # 이차 베지에의 가운데는 조절점이 벗어난 만큼의 절반만 벗어납니다.
    cx = (x1 + x2) / 2 - (z2 - z1) / length * bend * 2
    cz = (z1 + z2) / 2 + (x2 - x1) / length * bend * 2
    points = []
    for i in range(steps + 1):
        t = i / steps
        a, b, c = (1 - t) ** 2, 2 * t * (1 - t), t ** 2
        points.append((a * x1 + b * cx + c * x2, a * z1 + b * cz + c * z2))
    return points


def _places(graph: GraphSpec) -> Dict[str, Point]:
    """노드의 자리 (x, z). 편집기의 위쪽이 카메라에서 먼 쪽입니다."""
    layout = auto_layout(graph)
    drawn = {node.id: node.pos or layout[node.id] for node in graph.nodes}
    columns = _ranks((x for x, _y in drawn.values()), SAME_COLUMN)
    rows = _ranks((y for _x, y in drawn.values()), SAME_ROW)
    cells: Dict[Tuple[int, int], str] = {}
    for node_id, (x, y) in sorted(drawn.items(), key=lambda item: (item[1][1], item[1][0])):
        column, row = columns[x], rows[y]
        while (column, row) in cells:  # 아주 가까이 놓인 두 노드는 앞뒤로 떼어 놓습니다.
            row += 1
        cells[column, row] = node_id
    last_row = max(row for _column, row in cells)
    shifts = _staggered(cells)
    # 엇갈린 열은 그만큼 넓게 잡아, 옆 열의 같은 줄과 가까워지지 않게 합니다.
    wide = {column: any(shifts[c, r] for c, r in cells if c == column) for column, _row in cells}
    along = {0: 0.0}
    for column in range(1, max(wide) + 1):
        along[column] = along[column - 1] + COLUMN + STAGGER / 2 * (wide[column - 1] + wide[column])
    middle = along[max(wide)] / 2
    return {
        node_id: (round(along[cell[0]] - middle + shifts[cell], 3), round((cell[1] - last_row) * ROW, 3))
        for cell, node_id in cells.items()
    }


def _staggered(cells: Collection[Tuple[int, int]]) -> Dict[Tuple[int, int], float]:
    """칸마다 옆으로 옮길 거리. 같은 열에서 앞뒤로 붙은 칸만 번갈아 좌우로 옮깁니다."""
    shifts: Dict[Tuple[int, int], float] = {}
    for column, row in sorted(cells):
        before = shifts.get((column, row - 1))
        alone = before is None and (column, row + 1) not in cells
        shifts[column, row] = 0.0 if alone else STAGGER / 2 * (1 if before is not None and before < 0 else -1)
    return shifts


def _ranks(values: Iterable[float], same: float) -> Dict[float, int]:
    """좌표 → 몇 번째 줄인지. 줄의 첫 좌표에서 `same` 안에 있으면 같은 줄입니다."""
    ranks: Dict[float, int] = {}
    first, rank = -math.inf, -1
    for value in sorted(set(values)):
        if value - first > same:
            first, rank = value, rank + 1
        ranks[value] = rank
    return ranks


def _flow_order(graph: GraphSpec) -> List[str]:
    """시작 노드에서 가까운 순서. 시작에서 닿지 않는 노드는 뒤에 붙입니다."""
    seen = [node.id for node in graph.nodes if node.type == "start"]
    for node_id in seen:  # 도는 동안 뒤에 붙는 노드까지 이어서 봅니다 (너비 우선).
        following = [edge.target[0] for edge in graph.edges if edge.source[0] == node_id]
        seen.extend(n for n in dict.fromkeys(following) if n not in seen)
    return [*seen, *(node.id for node in graph.nodes if node.id not in seen)]


def _pad_note(node: GraphNode, now: Mapping[str, Any]) -> str:
    """발판 이름 옆의 짧은 상태: 판정 결과, 몇 번째 실행인지, 실패, 방문 상한."""
    judging = node.type == "gate" and now["state"] == "running"
    # 판정은 끝나야 기록이 남으므로, 판정하는 동안에는 지금 것을 더해 셉니다.
    visits = now["visits"] + (1 if judging else 0)
    parts = [
        "진행 중" if judging else DECISION_LABELS.get(now["decision"] or "", ""),
        f"{visits}회차" if visits > 1 else "",
        "실패" if now["state"] == "error" else "",
        "방문 상한" if now["capped"] else "",
    ]
    return " · ".join(part for part in parts if part)
