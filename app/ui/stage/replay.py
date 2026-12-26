"""끝난 턴 다시 보기의 계산. 화면 코드 없이 시험할 수 있게 따로 둡니다.

어느 시각의 장면은 **그 시각에 들어온 창이 보았을 장면**입니다. 그때까지의 기록만 골라 진행 중인 토론과 같은
`StageState.load` 에 넘깁니다. 그래서 재생, 되감기, 건너뛰기가 모두 같은 계산이고, 앞 장면에 기대지 않습니다.

기록에 없는 것이 하나 있습니다. 발언이 언제 몇 글자까지 쓰였는지는 남지 않으므로, 말하는 동안의 말풍선 글은 발언 시간에
고르게 나누어 보여 줍니다. 도구의 시작 시각이 없는 이전 기록에서는 실행 중인 도구, 자문, 질문을 보여 주지 않습니다.
"""

from __future__ import annotations

import time
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from app.agents.ask_user import is_ask_tool
from app.agents.consultation import is_consultation_tool
from app.common.timestamps import as_utc
from app.orchestration import turns
from app.orchestration.graphs.graph_run import OUTPUT_PORTS, GraphRunTracker
from app.services.turn_recording import ToolRun, TurnRecording
from app.ui.stage.floor import graph_progress
from app.ui.stage.seats import Actor
from app.ui.stage.state import Activity, StageState

# 아무도 말하지 않는 시간(승인 대기, 서버가 꺼져 있던 시간)은 재생할 때 이만큼으로 줄입니다(초).
IDLE_SHOWN = 5.0
# 발언이나 대기가 끝날 때 멈춰 있는 실제 시간(초). 1초도 안 되는 발언은 배속에서 한 번도 보이지 않기 때문입니다.
HOLD = 1.5
SPEEDS = (1, 4, 8, 16, 32)
DEFAULT_SPEED = 16
# 끝나기 직전이라고 보는 시간(초). 아직 말하는 모습이면서 글은 모두 나온 때입니다.
_JUST_BEFORE = 0.001
# 재생 위치를 시각으로 되돌릴 때의 계산 오차를 덮습니다. 발언의 시작으로 옮겼는데 시작 전으로 보이면 안 됩니다.
_ROUNDING = 1e-6

Span = Tuple[float, float]


@dataclass(frozen=True)
class Segment:
    """시간 막대에 그릴 발언 하나. 시각은 재생 축의 초이고, 겹치는 발언은 `lane` 이 다릅니다."""

    start: float
    end: float
    key: str
    name: str
    color: str
    lane: int


class PlaybackAxis:
    """실제 시각(턴 시작부터의 초)과 재생 위치 사이의 환산. 쉬는 구간만 줄고 나머지는 그대로입니다."""

    def __init__(self, total: float, busy: Iterable[Span]) -> None:
        self._real, self._pos = [0.0], [0.0]
        at = 0.0
        for start, end in [*sorted(busy), (total, total)]:
            start, end = min(max(start, at), total), min(end, total)
            self._extend(start, min(start - at, IDLE_SHOWN))
            if end > start:
                self._extend(end, end - start)
                at = end
            else:
                at = start
        self.length = self._pos[-1]

    def _extend(self, real: float, shown: float) -> None:
        if real > self._real[-1]:
            self._real.append(real)
            self._pos.append(self._pos[-1] + shown)

    def position(self, real: float) -> float:
        return _interpolate(self._real, self._pos, real)

    def real(self, position: float) -> float:
        return _interpolate(self._pos, self._real, position)


def _interpolate(xs: Sequence[float], ys: Sequence[float], x: float) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect_right(xs, x)
    return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / (xs[i] - xs[i - 1])


@dataclass(frozen=True)
class _Speech:
    """이 턴의 발언 하나와 그 시각(턴 시작부터의 초). 시작과 끝이 같으면 안내처럼 한순간에 남은 기록입니다."""

    msg: Dict[str, Any]
    start: float
    end: float
    tools: Tuple[Tuple[Optional[float], float, ToolRun], ...]

    @property
    def key(self) -> str:
        return self.msg.get("sender_key") or ""

    @property
    def spoken(self) -> bool:
        return self.end > self.start and self.key not in ("", "user", "system")


class Replay:
    """끝난 턴 하나. 재생 위치를 주면 그때의 장면과 발언을 돌려줍니다."""

    def __init__(self, recording: TurnRecording, agents: Iterable[Actor]) -> None:
        self._recording = recording
        self._agents = {actor.key: actor for actor in agents}
        self._speeches = [
            _Speech(
                msg, self._since(msg["started_at"]), self._since(msg["finished_at"]),
                tuple(
                    (None if call.started is None else self._since(call.started), self._since(call.ended), call)
                    for call in recording.tools.get(msg["id"], ())
                ),
            )
            for msg in recording.messages
        ]
        self._ledgers = [(self._since(at), text) for at, text in recording.ledgers]
        self._waits = self._plan_waits()
        # 오케스트레이터가 그리는 그래프는 그린 뒤부터 보입니다.
        self._graph_since = max((s.start for s in self._speeches if turns.kind_of(s.msg) == turns.KIND_GRAPH_DRAFT), default=0.0)
        self.total = max(0.0, self._since(recording.ended))
        self._axis = PlaybackAxis(self.total, self._busy())
        self.length = self._axis.length
        self.segments = self._segments()
        self.marks = [self._axis.position(at) for at, _text in self._ledgers]
        self._starts = sorted({segment.start for segment in self.segments})
        self.stops = self._stops()

    def _since(self, at: datetime) -> float:
        return (as_utc(at) - self._recording.started).total_seconds()

    # ------------------------------------------------------------ 시간 막대

    def _plan_waits(self) -> List[Tuple[float, float, str]]:
        """계획을 내놓고 사람의 승인이나 수정 요청을 기다린 시간: (시작, 끝, 기다린 에이전트)."""
        waits = []
        plan: Optional[_Speech] = None
        for speech in self._speeches:
            kind = turns.kind_of(speech.msg)
            if kind == turns.KIND_PLAN:
                plan = speech
            elif kind in (turns.KIND_APPROVAL, turns.KIND_PLAN_REVISION) and plan is not None:
                waits.append((plan.end, speech.start, plan.key))
                plan = None
        return waits

    def _busy(self) -> List[Span]:
        """누군가 말하고 있던 시간. 발언 도중이라도 답을 기다리거나 서버가 꺼져 있던 동안은 뺍니다."""
        spans: List[Span] = []
        for speech in self._speeches:
            if not speech.spoken:
                continue
            holes = [(start, end) for start, end, call in speech.tools if start is not None and is_ask_tool(call.name)]
            resumed = (speech.msg.get("llm_meta") or {}).get("resumed_at")
            if resumed:
                back = self._since(as_utc(datetime.fromisoformat(resumed)))
                holes.append((self._last_record_before(back, speech.start), back))
            at = speech.start
            for start, end in sorted(holes):
                if start > at:
                    spans.append((at, start))
                at = max(at, end)
            if speech.end > at:
                spans.append((at, speech.end))
        return spans

    def _last_record_before(self, at: float, floor: float) -> float:
        """서버가 꺼지기 전에 마지막으로 남은 기록의 시각. 그 뒤로 쓰던 글은 이어 갈 때 버려졌습니다."""
        ends = [speech.end for speech in self._speeches] + [end for s in self._speeches for _start, end, _call in s.tools]
        return max([floor, *(end for end in ends if end < at)])

    def _segments(self) -> List[Segment]:
        last = self._state(self.total)
        lanes: List[float] = []
        segments = []
        for speech in sorted((s for s in self._speeches if s.spoken), key=lambda s: (s.start, s.end)):
            lane = next((i for i, end in enumerate(lanes) if end <= speech.start), len(lanes))
            lanes[lane:lane + 1] = [speech.end]
            actor = last.actor(speech.key)
            segments.append(Segment(
                self._axis.position(speech.start), self._axis.position(speech.end), speech.key,
                actor.name if actor else speech.key, actor.color if actor else "#64748b", lane,
            ))
        return segments

    def _stops(self) -> List[float]:
        """잠시 멈출 위치: 발언이 끝나기 직전, 한순간에 남은 기록, 사람을 기다린 시간이 끝나기 직전."""
        ends = [(s.start, s.end) for s in self._speeches if s.key not in ("", "user", "system")]
        ends += [(start, end) for start, end, _key in self._waits if end > start]
        ends += [
            (start, end) for s in self._speeches for start, end, call in s.tools
            if start is not None and is_ask_tool(call.name)
        ]
        return sorted({self._axis.position(max(start, end - _JUST_BEFORE)) for start, end in ends})

    def next_speech(self, position: float) -> float:
        """다음 발언의 시작. 없으면 끝."""
        i = bisect_right(self._starts, position + _JUST_BEFORE)
        return self._starts[i] if i < len(self._starts) else self.length

    def previous_speech(self, position: float, margin: float = 0.0) -> float:
        """지금 발언의 처음. 시작한 지 `margin` 이 안 됐으면 그 앞 발언의 처음."""
        i = bisect_left(self._starts, position - margin - _JUST_BEFORE)
        return self._starts[i - 1] if i > 0 else 0.0

    def elapsed(self, position: float) -> float:
        """그 위치에서 실제로 지난 시간(초). 줄인 시간도 셉니다."""
        return self._axis.real(position) + _ROUNDING

    # ------------------------------------------------------------ 장면

    def actor(self, key: str, position: float) -> Optional[Actor]:
        return self._state(self.elapsed(position)).actor(key)

    def view(self, position: float, selected: str = "") -> Dict[str, Any]:
        """그 위치의 장면 (`StageState.view` 와 같은 모양)."""
        at = self.elapsed(position)
        return self._state(at).view(selected, self._activity(at))

    def messages(self, position: float) -> List[Dict[str, Any]]:
        """그 위치까지 시작된 발언. 말하는 중인 발언도 전문을 담습니다."""
        at = self.elapsed(position)
        return [*self._recording.earlier, *(s.msg for s in self._speeches if s.start <= at)]

    def _state(self, at: float) -> StageState:
        shown: List[Dict[str, Any]] = []
        live: Set[str] = set()
        for speech in self._speeches:
            if speech.start > at:
                continue
            if speech.end <= at:
                shown.append(speech.msg)
                continue
            live.add(speech.msg["id"])
            shown.append(self._unfinished(speech, at))
        state = StageState()
        state.load(
            self._agents.values(), self._recording.participants, [*self._recording.earlier, *shown], live,
            strategy=self._recording.strategy, graph=self._graph(at, shown), ledger=self._recording.ledger,
            ledger_before=self._recording.ledger_before,
        )
        return state

    def _graph(self, at: float, shown: List[Dict[str, Any]]) -> Optional[GraphRunTracker]:
        """그때까지의 그래프 실행. 기록의 `created_at` 은 노드가 실행된 단계의 시작 시각입니다."""
        if self._recording.graph_spec is None or at < self._graph_since:
            return None
        running = [
            s.msg["graph_node_id"] for s in self._speeches
            if s.msg.get("graph_port") in OUTPUT_PORTS and self._since(s.msg["created_at"]) <= at < s.end
        ]
        return graph_progress(self._recording.graph_spec, shown, running)

    def _unfinished(self, speech: _Speech, at: float) -> Dict[str, Any]:
        """말하는 중인 발언. 실패는 끝나야 알 수 있고, 실패한 발언에 남은 글은 오류 안내라 보여 주지 않습니다."""
        failed = speech.msg.get("msg_type") == "error"
        content = "" if failed else speech.msg.get("content") or ""
        start, end = self._axis.position(speech.start), self._axis.position(speech.end)
        share = (self._axis.position(at) - start) / (end - start) if end > start else 1.0
        return {
            **speech.msg, "finished_at": None, "content": content[:round(len(content) * share)],
            "msg_type": "agent" if failed else speech.msg.get("msg_type"),
            "tool_calls": [
                {"tool_name": call.name, "arguments": call.arguments, "status": call.status}
                for _start, ended, call in speech.tools if ended <= at
            ],
        }

    def _activity(self, at: float) -> Activity:
        tools: Dict[str, str] = {}
        consultations: List[Tuple[str, str, str]] = []
        waiting = {key: "plan" for start, end, key in self._waits if start <= at < end}
        for speech in self._speeches:
            if not speech.start <= at < speech.end:
                continue
            for start, end, call in speech.tools:
                if start is None or not start <= at < end:
                    continue
                tools[speech.msg["id"]] = call.name
                if is_ask_tool(call.name):
                    waiting[speech.key] = "question"
                elif is_consultation_tool(call.name):
                    target = self._agents.get(_consulted(call.arguments))
                    if target is not None and target.key != speech.key:
                        consultations.append((speech.key, target.key, target.name))
        ledger = next((text for since, text in reversed(self._ledgers) if since <= at), None)
        return Activity(tools=tools, consultations=consultations, waiting=waiting, ledger=ledger)


def _consulted(arguments: Any) -> str:
    """자문 도구의 인자에서 답하는 쪽의 키 (`run_consultation_tool` 이 읽는 것과 같은 자리)."""
    args: Mapping[str, Any] = arguments if isinstance(arguments, Mapping) else {}
    return str(args.get("agent_key") or args.get("agent") or "").strip()


class Player:
    """재생 위치와 배속. `stops` 를 지날 때마다 `HOLD` 초 동안 멈춥니다."""

    def __init__(self, length: float, stops: Sequence[float], *, clock: Callable[[], float] = time.monotonic) -> None:
        self.length = length
        self.position = 0.0
        self.speed: float = DEFAULT_SPEED
        self.playing = False
        # 막대를 끌고 있는 동안에는 나아가지 않습니다.
        self.dragging = False
        self._stops = list(stops)
        self._clock = clock
        self._last = clock()
        self._hold = 0.0

    def play(self) -> None:
        if self.position >= self.length:
            self.position = 0.0
        self._last = self._clock()
        self.playing = True

    def pause(self) -> None:
        self.playing = False

    def seek(self, position: float) -> None:
        self.position = min(max(position, 0.0), self.length)
        self._hold = 0.0

    def tick(self) -> None:
        """지난번에 부른 뒤로 흐른 시간만큼 나아갑니다."""
        now = self._clock()
        passed, self._last = now - self._last, now
        if not self.playing or self.dragging:
            return
        held = min(self._hold, passed)
        self._hold -= held
        if self._hold > 0:
            return
        target = min(self.position + (passed - held) * self.speed, self.length)
        i = bisect_right(self._stops, self.position)
        if i < len(self._stops) and self._stops[i] <= target:
            self.position, self._hold = self._stops[i], HOLD
        else:
            self.position = target
            if target >= self.length:
                self.playing = False


def clock_text(seconds: float) -> str:
    """`12:40`, 한 시간이 넘으면 `1:02:40`."""
    whole = int(seconds)
    hours, minutes, rest = whole // 3600, whole // 60 % 60, whole % 60
    return f"{hours}:{minutes:02}:{rest:02}" if hours else f"{minutes}:{rest:02}"
