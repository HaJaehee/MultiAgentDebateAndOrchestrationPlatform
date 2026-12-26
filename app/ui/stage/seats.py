"""3D 토론장의 자리. 누가 어디에 앉아 어디를 보는지 정합니다.

모두 카메라(+z 쪽)를 향해 열린 반원에 앉습니다. 전략마다 다른 것은 **앉는 순서와 보는 방향**입니다.

* 디베이트: 제안자가 왼쪽, 비판자가 오른쪽에 앉아 서로를 봅니다. 한쪽 진영이 비면 엔진도 대립시키지 않으므로
  다른 전략처럼 앉습니다.
* 그래프 토론: 그래프의 흐름 순서로 왼쪽부터 앉습니다.
* 그 밖: 카드 순서로 앉습니다.

오케스트레이터는 언제나 가운데입니다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.common.names import ORCHESTRATOR_KEY
from app.orchestration.strategies import AdversarialDebateStrategy, get_strategy
from app.ui.components.roster.common import STANCE_LABELS

# 옆 사람과의 거리와 반원의 최소 반지름 (장면의 길이 단위, 사람 키가 약 2).
SEAT_GAP = 2.1
MIN_RADIUS = 2.6
# 반원을 옆으로 넓히고 앞뒤로 누른 비율. 가운데 사람이 너무 멀어지지 않게 합니다.
WIDTH_RATIO, DEPTH_RATIO = 1.15, 0.7
# 반원이 차지하는 최대 각도.
MAX_SPREAD = math.radians(160)

Point = Tuple[float, float]


@dataclass(frozen=True)
class Actor:
    """토론장에 앉는 에이전트 하나."""

    key: str
    name: str
    color: str
    stance: str = "neutral"


@dataclass(frozen=True)
class Seat:
    """에이전트의 자리 (x, z), 바라보는 곳, 이름표에 붙일 진영."""

    actor: Actor
    at: Point
    look: Point
    side: str = ""


def arrange(actors: Sequence[Actor], strategy: str = "", graph: Optional[Mapping[str, Any]] = None) -> List[Seat]:
    """왼쪽부터의 자리."""
    by_key = {actor.key: actor for actor in actors}
    facing = is_facing_debate(actors, strategy)
    if facing:
        order = _debate_order(actors)
    elif graph and get_strategy(strategy).uses_graph_file:
        flow = {key: i for i, key in enumerate(flow_order(graph))}
        order = seat_order(sorted(by_key, key=lambda k: flow.get(k, len(flow))))
    else:
        order = seat_order(list(by_key))
    places = seat_positions(len(order))
    ahead = max([2.5, *(abs(x) for x, _z in places)]) + 4
    seats = [Seat(by_key[key], at, (round(at[0] * 0.35, 3), ahead)) for key, at in zip(order, places)]
    return _face_each_other(seats) if facing else seats


def is_facing_debate(actors: Sequence[Actor], strategy: str) -> bool:
    """제안과 비판이 마주 앉는 토론인지. 엔진이 두 진영을 번갈아 세우는 조건과 같습니다."""
    stances = {actor.stance for actor in actors if actor.key != ORCHESTRATOR_KEY}
    return strategy == AdversarialDebateStrategy.name and {"proponent", "critic"} <= stances


def seat_order(keys: Sequence[str]) -> List[str]:
    """왼쪽부터의 자리 순서. 오케스트레이터가 가운데 앉고, 나머지는 받은 순서로 양옆에 앉습니다."""
    others = [k for k in keys if k != ORCHESTRATOR_KEY]
    if len(others) == len(keys):
        return others
    half = len(others) // 2
    return [*others[:half], ORCHESTRATOR_KEY, *others[half:]]


def seat_positions(count: int) -> List[Point]:
    """카메라를 향해 열린 반원 위의 자리 (x, z), 왼쪽부터."""
    if count <= 1:
        return [(0.0, 0.0)] * count
    radius = max(MIN_RADIUS, SEAT_GAP * (count - 1) / MAX_SPREAD)
    spread = min(MAX_SPREAD, SEAT_GAP * (count - 1) / radius)
    seats = []
    for i in range(count):
        angle = spread * (i / (count - 1) - 0.5)
        seats.append((
            round(radius * WIDTH_RATIO * math.sin(angle), 3),
            round(-radius * DEPTH_RATIO * math.cos(angle), 3),
        ))
    return seats


def flow_order(graph: Mapping[str, Any]) -> List[str]:
    """그래프에 놓인 에이전트를 시작 노드에서 가까운 순서로. 여러 노드를 맡은 에이전트는 처음 나오는 곳을 씁니다."""
    nodes: Dict[str, Mapping[str, Any]] = {n["id"]: n for n in graph.get("nodes") or [] if n.get("id")}
    following: Dict[str, List[str]] = {}
    for edge in graph.get("edges") or []:
        following.setdefault(edge["from"][0], []).append(edge["to"][0])
    seen = [node_id for node_id, node in nodes.items() if node.get("type") == "start"]
    for node_id in seen:  # 도는 동안 뒤에 붙는 노드까지 이어서 봅니다 (너비 우선).
        seen.extend([n for n in dict.fromkeys(following.get(node_id, [])) if n in nodes and n not in seen])
    # 시작에서 닿지 않는 노드도 빠뜨리지 않습니다.
    seen.extend([node_id for node_id in nodes if node_id not in seen])
    return list(dict.fromkeys(nodes[n]["agent"] for n in seen if nodes[n].get("agent")))


def _debate_order(actors: Sequence[Actor]) -> List[str]:
    """제안자 · 진단자 · 오케스트레이터 · 중립 · 비판자. 먼저 발언하는 제안자와 비판자가 양 끝에서 마주 봅니다."""
    def of(stance: str) -> List[str]:
        return [a.key for a in actors if a.stance == stance and a.key != ORCHESTRATOR_KEY]

    middle = [a.key for a in actors if a.key == ORCHESTRATOR_KEY]
    return [*of("proponent"), *of("diagnostician"), *middle, *of("neutral"), *reversed(of("critic"))]


def _face_each_other(seats: Sequence[Seat]) -> List[Seat]:
    def center(stance: str) -> Point:
        group = [s.at for s in seats if s.actor.stance == stance and s.actor.key != ORCHESTRATOR_KEY]
        return sum(x for x, _z in group) / len(group), sum(z for _x, z in group) / len(group)

    opposite = {"proponent": center("critic"), "critic": center("proponent")}
    out = []
    for seat in seats:
        stance = "neutral" if seat.actor.key == ORCHESTRATOR_KEY else seat.actor.stance
        look = seat.look
        if stance in opposite:
            x, z = opposite[stance]
            # 완전히 돌아서면 얼굴이 보이지 않아, 상대보다 조금 카메라 쪽을 보게 합니다.
            look = (round(x, 3), round(z + abs(x - seat.at[0]) * 0.6, 3))
        out.append(Seat(seat.actor, seat.at, look, "" if stance == "neutral" else STANCE_LABELS[stance]))
    return out
