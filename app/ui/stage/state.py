"""3D 토론장에 무엇을 보일지 정하는 규칙. 화면 코드 없이 시험할 수 있게 따로 둡니다.

`StageState` 는 기록과 이벤트를 받아 장면 하나(`view()`)를 만듭니다. 처음 열 때, 토론 중간에 들어올 때, 토론이
진행되는 동안 모두 같은 규칙을 씁니다. 브라우저(`stage.js`)는 받은 장면으로 움직여 가기만 합니다.

장면은 **지금 상태**이지 이벤트의 목록이 아닙니다. 이벤트가 몰려도 브라우저는 마지막 장면만 받으므로, 화면이
토론보다 뒤처지지 않습니다.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from app.agents.base import style_for_agent
from app.common.events import TURN_END_EVENTS, Event, EventType
from app.common.names import ORCHESTRATOR_KEY

# 말풍선에 보내는 글자 수. 화면은 이 가운데 마지막 세 줄만 보여 줍니다 (`canvas.py` 의 `.stage-bubble-text`).
BUBBLE_CHARS = 150

# 옆 사람과의 거리와 반원의 최소 반지름 (장면의 길이 단위, 사람 키가 약 2).
SEAT_GAP = 2.1
MIN_RADIUS = 2.6
# 반원을 옆으로 넓히고 앞뒤로 누른 비율. 가운데 사람이 너무 멀어지지 않게 합니다.
WIDTH_RATIO, DEPTH_RATIO = 1.15, 0.7
# 반원이 차지하는 최대 각도.
MAX_SPREAD = math.radians(160)

# 자리에 앉지 않는 발언자: 사용자와 시스템 안내.
_NO_SEAT = ("", "user", "system")

# 코드 블록. 아직 닫히지 않은(쓰는 중인) 것도 잡습니다.
_FENCE = re.compile(r"^[ \t]*```[ \t]*([\w+-]*).*?(?:^[ \t]*```[ \t]*$|\Z)", re.MULTILINE | re.DOTALL)
# 말풍선에서 걷어 낼 마크다운 기호. 이름에 쓰이는 `_` 하나는 남깁니다.
_MARKUP = re.compile(
    r"^[|:\- \t]*-{3,}[|:\- \t]*$"  # 표 구분선, 가로줄
    r"|^[ \t]*(?:#{1,6}|>|[-*+])[ \t]+"  # 제목, 인용, 목록
    r"|\*\*|`",
    re.MULTILINE,
)


@dataclass(frozen=True)
class Actor:
    """토론장에 앉는 에이전트 하나."""

    key: str
    name: str
    color: str


class _Speech:
    """발언 하나의 본문과 그 말풍선 글. 말풍선 글은 본문이 바뀐 뒤 처음 읽을 때만 다시 만듭니다."""

    def __init__(self, key: str, content: str, failed: bool = False) -> None:
        self.key = key
        self.content = content
        self.failed = failed
        self._bubble: Optional[str] = None

    def append(self, delta: str) -> None:
        self.content += delta
        self._bubble = None

    @property
    def bubble(self) -> str:
        if self._bubble is None:
            self._bubble = bubble_text(self.content)
        return self._bubble


def bubble_text(content: str) -> str:
    """발언의 끝부분을 말풍선에 넣을 한 덩어리 글로 바꿉니다. 코드 블록은 세 줄로 읽을 수 없으므로 표시만 남깁니다."""
    text = _FENCE.sub(lambda m: " [다이어그램] " if m[1] == "mermaid" else " [코드] ", content or "")
    text = " ".join(_MARKUP.sub("", text).split())
    if len(text) <= BUBBLE_CHARS:
        return text
    tail = text[-BUBBLE_CHARS:]
    cut = tail.find(" ")
    # 첫 낱말이 잘렸으면 버립니다. 띄어쓰기가 거의 없는 글은 그대로 둡니다.
    if 0 <= cut < BUBBLE_CHARS // 3:
        tail = tail[cut + 1:]
    return "…" + tail


def seat_order(keys: Sequence[str]) -> List[str]:
    """왼쪽부터의 자리 순서. 오케스트레이터가 가운데 앉고, 나머지는 로스터 순서로 양옆에 앉습니다."""
    others = [k for k in keys if k != ORCHESTRATOR_KEY]
    if len(others) == len(keys):
        return others
    half = len(others) // 2
    return [*others[:half], ORCHESTRATOR_KEY, *others[half:]]


def seat_positions(count: int) -> List[Tuple[float, float]]:
    """카메라(+z 쪽)를 향해 열린 반원 위의 자리 (x, z), 왼쪽부터."""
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


class StageState:
    """토론장의 지금 모습: 누가 앉아 있고, 누가 말하고 있으며, 말풍선에 무엇이 있는가."""

    def __init__(self) -> None:
        self._cast: Dict[str, Actor] = {}
        # 스트리밍 중인 발언 (발언 id → 발언). 병렬 발언이면 여럿입니다.
        self._live: Dict[str, _Speech] = {}
        # 방금 끝난 발언 (에이전트 키 → 발언). 다음 발언이 시작될 때까지 말풍선을 흐리게 남겨 둡니다.
        self._done: Dict[str, _Speech] = {}

    # ------------------------------------------------------------ 채우기

    def load(self, cast: Iterable[Actor], messages: Sequence[Dict[str, Any]], streaming: Set[str]) -> None:
        """기록에서 장면을 새로 만듭니다. `streaming` 은 지금 스트리밍 중인 발언 id 입니다."""
        self._cast = {actor.key: actor for actor in cast}
        self._live.clear()
        self._done.clear()
        last: Optional[Dict[str, Any]] = None
        for msg in messages:
            if not self._seat(msg):
                continue
            if msg.get("id") in streaming:
                self._live[msg["id"]] = _speech(msg)
            else:
                last = msg
        if last is not None and not self._live:
            self._done[last["sender_key"]] = _speech(last)

    def apply(self, event: Event) -> None:
        """이벤트 하나를 장면에 반영합니다. 모르는 이벤트는 지나칩니다."""
        etype = event.get("type")
        if etype == EventType.MESSAGE_STREAM_START:
            self._start(event.get("message") or {})
        elif etype == EventType.MESSAGE_STREAM_CHUNK:
            speech = self._live.get(event.get("message_id", ""))
            if speech is not None:
                speech.append(event.get("delta") or "")
        elif etype == EventType.MESSAGE_ADDED:
            self._finish(event.get("message") or {})
        elif etype in TURN_END_EVENTS:
            # 도중에 취소된 발언은 끝을 알리지 않습니다.
            self._live.clear()

    def _seat(self, msg: Dict[str, Any]) -> bool:
        """발언자의 자리를 확인합니다. 명단에 없던 에이전트면 자리를 더합니다. 사용자와 시스템 안내는 False."""
        key = msg.get("sender_key") or ""
        if key in _NO_SEAT:
            return False
        if key not in self._cast:
            self._cast[key] = Actor(key, msg.get("sender_name") or key, style_for_agent(key)["badge_color"])
        return True

    def _start(self, msg: Dict[str, Any]) -> None:
        if not msg.get("id") or not self._seat(msg):
            return
        if not self._live:
            self._done.clear()
        self._live[msg["id"]] = _speech(msg)

    def _finish(self, msg: Dict[str, Any]) -> None:
        if not self._seat(msg):
            return
        streamed = self._live.pop(msg.get("id") or "", None)
        if streamed is None and not self._live:
            self._done.clear()
        speech = _speech(msg)
        if streamed is not None and not speech.content.strip():
            # 확정본이 비어 있으면 스트리밍 중에 보여 준 글을 남깁니다 (피드의 카드와 같은 규칙).
            speech.append(streamed.content)
        self._done[speech.key] = speech

    # ------------------------------------------------------------ 읽기

    @property
    def cast(self) -> List[Actor]:
        return list(self._cast.values())

    def actor(self, key: str) -> Optional[Actor]:
        return self._cast.get(key)

    def view(self, selected: str = "") -> Dict[str, Any]:
        """브라우저에 보낼 장면. 말풍선 글은 끝부분만 담으므로 발언이 길어져도 크기가 늘지 않습니다."""
        speaking = {speech.key: speech for speech in self._live.values()}
        order = seat_order(list(self._cast))
        actors = []
        for key, (x, z) in zip(order, seat_positions(len(order))):
            actor = self._cast[key]
            speech = speaking.get(key) or self._done.get(key)
            actors.append({
                "key": key, "name": actor.name, "color": actor.color, "x": x, "z": z,
                "speaking": key in speaking,
                "text": speech.bubble if speech is not None else "",
                "failed": bool(speech is not None and speech.failed),
            })
        return {"actors": actors, "selected": selected}


def _speech(msg: Dict[str, Any]) -> _Speech:
    return _Speech(msg["sender_key"], msg.get("content") or "", failed=msg.get("msg_type") == "error")
