"""3D 토론장에 무엇을 보일지 정하는 규칙. 화면 코드 없이 시험할 수 있게 따로 둡니다.

`StageState` 는 기록과 이벤트를 받아 장면 하나(`view()`)를 만듭니다. 처음 열 때, 토론 중간에 들어올 때, 토론이
진행되는 동안 모두 같은 규칙을 씁니다. 브라우저(`stage.js`)는 받은 장면으로 움직여 가기만 합니다.

장면은 **지금 상태**이지 이벤트의 목록이 아닙니다. 이벤트가 몰려도 브라우저는 마지막 장면만 받으므로, 화면이
토론보다 뒤처지지 않습니다.

발언은 이벤트로 따라가고, 발언 밖의 일(실행 중인 도구, 동료 자문, 사람을 기다리는 물음, 결정 장부)은 실행기가 이미
정리해 둔 값을 `Activity` 로 읽습니다. 같은 이벤트를 두 곳에서 따로 세지 않기 위해서입니다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from app.agents.ask_user import ASK_USER_TOOL
from app.agents.base import style_for_agent
from app.agents.catalog import tool_label
from app.agents.consultation import CONSULT_AGENT_TOOL
from app.common.events import TURN_END_EVENTS, Event, EventType
from app.common.timestamps import speech_timing
from app.orchestration.graphs.graph_run import GraphRunTracker
from app.orchestration.memory.ledger_history import summarize
from app.orchestration.run.turn_run import TurnRun
from app.ui.math_markdown import REF_LINK
from app.ui.stage.floor import floor_of
from app.ui.stage.seats import Actor, arrange

# 말풍선에 보내는 글자 수. 화면은 이 가운데 마지막 세 줄만 보여 줍니다 (`canvas.py` 의 `.stage-bubble-text`).
BUBBLE_CHARS = 150
# 장부 판에 적는 쟁점 수.
BOARD_ROWS = 4

# 말하는 중인 발언의 끝.
_NOT_YET = datetime.max.replace(tzinfo=timezone.utc)

# 자리에 앉지 않는 발언자: 사용자와 시스템 안내.
_NO_SEAT = ("", "user", "system")

# 사람을 기다리는 종류(`WaitingRequest.kind`) → 이름표에 붙이는 말.
WAITING_LABELS = {
    "plan": "계획 승인 대기",
    "tool": "도구 승인 대기",
    "question": "답변 대기",
    "tool_budget": "도구 상한 확인 대기",
    "context_window": "컨텍스트 확인 대기",
}

# 도구 이름에 든 낱말 → 옆에 띄울 물체. 앞의 것부터 봅니다 (`run_python_file` 은 실행입니다).
_TOOL_WORDS = (
    ("run", {"execute", "run", "shell", "bash", "terminal", "command", "install", "kernel"}),
    ("file", {"file", "files", "filesystem", "directory", "directories", "folder", "workspace", "git", "diff"}),
    ("web", {"fetch", "web", "browser", "url", "http", "brave"}),
)
# 물체 대신 다른 것으로 보이는 도구: 자문은 두 사람을 잇는 선, 질문은 든 손.
_TOOLS_WITHOUT_PROP = {CONSULT_AGENT_TOOL: "동료 자문", ASK_USER_TOOL: "사용자에게 질문"}
_TOOL_TROUBLE = {"error": "실패", "denied": "거부됨"}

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
class Activity:
    """발언 밖에서 지금 일어나는 일. 진행 중인 턴이 없으면 비어 있습니다."""

    # 발언 id → 실행 중인 도구 이름.
    tools: Mapping[str, str] = field(default_factory=dict)
    # 진행 중인 자문: (묻는 쪽, 답하는 쪽, 답하는 쪽 이름).
    consultations: Sequence[Tuple[str, str, str]] = ()
    # 사람을 기다리는 에이전트 → 물음의 종류.
    waiting: Mapping[str, str] = field(default_factory=dict)
    # 이번 턴에 갱신된 결정 장부. None 이면 아직 갱신되지 않았습니다.
    ledger: Optional[str] = None
    # 그래프로 진행하는 턴이 어디까지 왔는지. None 이면 기록에서 읽은 것(`StageState.load`)을 씁니다.
    graph: Optional[GraphRunTracker] = None

    @classmethod
    def of(cls, run: Optional[TurnRun]) -> "Activity":
        graph = run.graph if run is not None and run.graph is not None and run.graph.spec else None
        if run is None or run.status != "running":
            # 턴이 끝나고 기록을 다시 읽기까지, 사람들이 턴을 시작할 때의 자리로 돌아가지 않게 합니다.
            return cls(graph=graph)
        waiting: Dict[str, str] = {}
        for request in run.waiting_requests():
            waiting.setdefault(request.agent_key, request.kind)
        return cls(
            tools={mid: str(tool.get("tool_name") or "") for mid, tool in run.running_tools.items()},
            consultations=[
                (c.get("caller_key", ""), c.get("target_key", ""), c.get("target_name", "")) for c in run.consultations
            ],
            waiting=waiting,
            ledger=run.decision_ledger,
            graph=graph,
        )


class _Speech:
    """발언 하나의 본문과 그 말풍선 글. 말풍선 글은 본문이 바뀐 뒤 처음 읽을 때만 다시 만듭니다."""

    def __init__(self, msg: Mapping[str, Any]) -> None:
        self.key: str = msg["sender_key"]
        self.content: str = msg.get("content") or ""
        self.failed = msg.get("msg_type") == "error"
        # 이 발언에서 끝난 도구 호출.
        self.calls: List[Mapping[str, Any]] = list(msg.get("tool_calls") or [])
        self._bubble: Optional[str] = None

    def append(self, delta: str) -> None:
        self.content += delta
        self._bubble = None

    @property
    def bubble(self) -> str:
        if self._bubble is None:
            self._bubble = bubble_text(self.content)
        return self._bubble

    def tool(self, running: str = "") -> Optional[Dict[str, Any]]:
        """옆에 띄울 도구: 실행 중인 것, 없으면 마지막으로 끝난 것."""
        if running:
            return {"kind": tool_kind(running), "text": f"실행 중 · {_tool_text(running)}", "running": True}
        if not self.calls:
            return None
        last = self.calls[-1]
        name = str(last.get("tool_name") or "")
        parts = [_tool_text(name, last.get("arguments")), _TOOL_TROUBLE.get(str(last.get("status")), "")]
        if len(self.calls) > 1:
            parts.append(f"도구 {len(self.calls)}회")
        return {"kind": tool_kind(name), "text": " · ".join(p for p in parts if p), "running": False}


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


def _span(msg: Dict[str, Any]) -> Optional[Tuple[datetime, datetime]]:
    """발언의 시작과 끝. 말하는 중이면 끝을 가장 먼 시각으로 봅니다. 시각이 없는 기록은 None."""
    times = speech_timing(msg)
    if times["started"] is None or times["legacy"]:
        return None
    return times["started"], times["finished"] or _NOT_YET


def still_shown(finished: Sequence[Dict[str, Any]], live: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """끝났지만 말풍선이 아직 남아 있을 발언, 끝난 순서대로.

    따라온 창은 모두 말을 마친 뒤 새 발언이 시작될 때 앞의 말풍선을 걷습니다 (`StageState._start`). 그래서 지금 말하는
    발언과(모두 끝났으면 마지막 발언과) 시간이 겹치는 것, 다시 그것과 겹치는 것만 남아 있습니다.
    """
    last = list(live or finished[-1:])
    spans = [_span(msg) for msg in last]
    if not spans or None in spans:
        return [] if live else last  # 시각이 없는 기록은 무엇과 겹쳤는지 알 수 없습니다.
    timed = [(span, msg) for msg in finished if (span := _span(msg)) is not None]
    since, until = min(start for start, _end in spans), max(end for _start, end in spans)
    before = None
    while before != (since, until):
        before = since, until
        shown = [(end, msg) for (start, end), msg in timed if msg is last[0] or (end > since and start < until)]
        spans = [span for span, msg in timed if any(msg is other for _end, other in shown)]
        since, until = min([since, *(s for s, _e in spans)]), max([until, *(e for _s, e in spans)])
    return [msg for _end, msg in sorted(shown, key=lambda pair: pair[0])]


def tool_kind(name: str) -> str:
    """도구 옆에 띄울 물체의 종류: run · file · web · other. 물체 없이 보이는 도구는 빈 글."""
    if name in _TOOLS_WITHOUT_PROP:
        return ""
    words = set(re.split(r"[^a-z0-9]+", name.lower()))
    return next((kind for kind, known in _TOOL_WORDS if words & known), "other")


def _tool_text(name: str, arguments: Any = None) -> str:
    return _TOOLS_WITHOUT_PROP.get(name) or tool_label(name, arguments)


def ledger_board(before: str, now: str) -> Optional[Dict[str, Any]]:
    """장부 판. 턴을 시작할 때의 장부(`before`)와 견주어 새로 열리고 닫힌 쟁점을 표시합니다. 장부가 없으면 None."""
    if not now.strip():
        return None
    old, new = summarize(before), summarize(now)
    known = {item["no"] for item in old["open"]}
    still_open = {item["no"] for item in new["open"]}
    opened = [
        {**item, "state": "new" if item["no"] is not None and item["no"] not in known else "open"}
        for item in new["open"]
    ]
    closed = [{**item, "state": "closed"} for item in old["open"] if item["no"] is not None and item["no"] not in still_open]
    # 닫힌 쟁점은 많아도 두 줄까지만 두고 남은 쟁점에 자리를 내줍니다.
    shown_closed = closed[-max(2, BOARD_ROWS - len(opened)):]
    shown_open = opened[:BOARD_ROWS - len(shown_closed)]
    more_decided = new["decided"] - old["decided"]
    decided = f"결정 {new['decided']}" + (f" (+{more_decided})" if more_decided > 0 else "")
    return {
        "counts": f"미해결 {len(opened)} · {decided} · 기각 {new['rejected']}",
        "items": shown_open + shown_closed,
        "more": len(opened) + len(closed) - len(shown_open) - len(shown_closed),
    }


class StageState:
    """토론장의 지금 모습: 누가 앉아 있고, 누가 말하고 있으며, 무엇을 하고 있는가."""

    def __init__(self) -> None:
        # 이 대화가 아는 에이전트 모두와, 그중 자리에 앉은 에이전트.
        self._known: Dict[str, Actor] = {}
        self._cast: Dict[str, Actor] = {}
        self._strategy = ""
        self._graph: Optional[GraphRunTracker] = None
        self._ledger_before = self._ledger = ""
        # 스트리밍 중인 발언 (발언 id → 발언). 병렬 발언이면 여럿입니다.
        self._live: Dict[str, _Speech] = {}
        # 방금 끝난 발언 (에이전트 키 → 발언). 다음 발언이 시작될 때까지 말풍선을 흐리게 남겨 둡니다.
        self._done: Dict[str, _Speech] = {}
        # 발언 번호 → 발언자. 본문의 `[S14]` 가 누구를 가리키는지 찾습니다.
        self._speakers: Dict[int, str] = {}

    # ------------------------------------------------------------ 채우기

    def load(
        self,
        agents: Iterable[Actor],
        participants: Iterable[str],
        messages: Sequence[Dict[str, Any]],
        streaming: Set[str],
        *,
        strategy: str = "",
        graph: Optional[GraphRunTracker] = None,
        ledger: str = "",
        ledger_before: str = "",
    ) -> None:
        """기록에서 장면을 새로 만듭니다.

        `streaming` 은 지금 스트리밍 중인 발언 id, `graph` 는 보여 줄 턴이 그래프로 진행했으면 그 진행 상황, `ledger` 는
        대화에 저장된 장부, `ledger_before` 는 보여 줄 턴을 시작할 때의 장부입니다.
        """
        self._known = {actor.key: actor for actor in agents}
        self._cast = {key: self._known[key] for key in participants if key in self._known}
        self._strategy, self._graph = strategy, graph
        self._ledger_before, self._ledger = ledger_before, ledger
        self._live.clear()
        self._done.clear()
        self._speakers.clear()
        live: List[Dict[str, Any]] = []
        finished: List[Dict[str, Any]] = []
        for msg in messages:
            if not self._seat(msg):
                continue
            if msg.get("id") in streaming:
                self._live[msg["id"]] = _Speech(msg)
                live.append(msg)
            else:
                finished.append(msg)
        for msg in still_shown(finished, live):
            self._done[msg["sender_key"]] = _Speech(msg)

    def follow_graph(self, graph: Optional[GraphRunTracker]) -> None:
        """보여 줄 턴이 바뀌어 그래프만 새로 정합니다."""
        self._graph = graph

    def apply(self, event: Event) -> None:
        """이벤트 하나를 장면에 반영합니다. 모르는 이벤트는 지나칩니다."""
        etype = event.get("type")
        if etype == EventType.MESSAGE_STREAM_START:
            self._start(event.get("message") or {})
        elif etype == EventType.MESSAGE_STREAM_CHUNK:
            speech = self._live.get(event.get("message_id", ""))
            if speech is not None:
                speech.append(event.get("delta") or "")
        elif etype == EventType.TOOL_EXECUTED:
            speech = self._live.get(event.get("message_id", ""))
            if speech is not None and isinstance(event.get("tool_call"), dict):
                speech.calls.append(event["tool_call"])
        elif etype == EventType.MESSAGE_ADDED:
            self._finish(event.get("message") or {})
        elif etype in TURN_END_EVENTS:
            # 도중에 취소된 발언은 끝을 알리지 않습니다.
            self._live.clear()

    def _seat(self, msg: Dict[str, Any]) -> bool:
        """발언자의 자리와 발언 번호를 확인합니다. 명단에 없던 에이전트면 자리를 더합니다. 사용자와 시스템 안내는 False."""
        key = msg.get("sender_key") or ""
        if key in _NO_SEAT:
            return False
        if key not in self._cast:
            self._cast[key] = self._actor_for(key, msg.get("sender_name") or "")
        if msg.get("speech_no"):
            self._speakers[int(msg["speech_no"])] = key
        return True

    def _actor_for(self, key: str, name: str) -> Actor:
        return self._known.get(key) or Actor(key, name or key, style_for_agent(key)["badge_color"])

    def _start(self, msg: Dict[str, Any]) -> None:
        if not msg.get("id") or not self._seat(msg):
            return
        if not self._live:
            self._done.clear()
        self._live[msg["id"]] = _Speech(msg)

    def _finish(self, msg: Dict[str, Any]) -> None:
        if not self._seat(msg):
            return
        streamed = self._live.pop(msg.get("id") or "", None)
        if streamed is None and not self._live:
            self._done.clear()
        speech = _Speech(msg)
        if streamed is not None and not speech.content.strip():
            # 확정본이 비어 있으면 스트리밍 중에 보여 준 글을 남깁니다 (피드의 카드와 같은 규칙).
            speech.append(streamed.content)
        self._done[speech.key] = speech

    # ------------------------------------------------------------ 읽기

    def actor(self, key: str) -> Optional[Actor]:
        return self._cast.get(key) or self._known.get(key)

    def view(self, selected: str = "", now: Activity = Activity()) -> Dict[str, Any]:
        """브라우저에 보낼 장면. 말풍선 글은 끝부분만 담으므로 발언이 길어져도 크기가 늘지 않습니다."""
        speaking = {speech.key: (mid, speech) for mid, speech in self._live.items()}
        # 토론에 참여하지 않는 에이전트도 자문에는 답할 수 있습니다. 자문하는 동안만 자리를 냅니다.
        cast = dict(self._cast)
        for _caller, target, name in now.consultations:
            if target and target not in cast:
                cast[target] = self._actor_for(target, name)
        graph, floor = now.graph or self._graph, None
        if graph is not None and graph.spec:
            seats, floor = floor_of(graph.spec).show(list(cast.values()), graph, speaking)
        else:
            seats = arrange(list(cast.values()), self._strategy)
        actors = []
        for seat in seats:
            key = seat.actor.key
            mid, speech = speaking.get(key) or ("", self._done.get(key))
            actors.append({
                "key": key, "name": seat.actor.name, "color": seat.actor.color, "side": seat.side,
                "x": seat.at[0], "z": seat.at[1], "look": list(seat.look),
                "speaking": key in speaking,
                "text": speech.bubble if speech is not None else "",
                "failed": bool(speech is not None and speech.failed),
                "tool": speech.tool(now.tools.get(mid, "")) if speech is not None and mid else None,
                "waiting": WAITING_LABELS.get(now.waiting.get(key, ""), ""),
            })
        return {
            "actors": actors,
            "floor": floor,
            "links": self._links(cast, now),
            "board": ledger_board(self._ledger_before, self._ledger if now.ledger is None else now.ledger),
            "selected": selected,
        }

    def _links(self, cast: Mapping[str, Actor], now: Activity) -> List[Dict[str, str]]:
        """두 사람을 잇는 선: 진행 중인 자문과, 지금 말풍선에 보이는 인용(`[S14]`)."""
        links: Dict[Tuple[str, str, str], List[str]] = {}
        for caller, target, _name in now.consultations:
            if caller in cast and target in cast:
                links[("consult", caller, target)] = ["자문"]
        for speech in self._live.values():
            for ref in dict.fromkeys(REF_LINK.findall(speech.bubble)):
                cited = self._speakers.get(int(ref[1:])) if ref.startswith("S") else None
                if cited and cited != speech.key:
                    links.setdefault(("cite", speech.key, cited), []).append(ref)
        return [
            {"kind": kind, "from": source, "to": target, "label": " ".join(dict.fromkeys(labels))}
            for (kind, source, target), labels in links.items()
        ]
