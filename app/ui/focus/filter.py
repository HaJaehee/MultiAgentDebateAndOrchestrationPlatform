"""발언 모아 보기 창이 무엇을 보일지 고르는 규칙. 화면 없이 시험할 수 있게 UI 와 떼어 둡니다.

창은 진행 중인 토론의 이벤트를 모두 받습니다. 그중 고른 에이전트의 발언만 그립니다. 흘러나오는
조각(`MESSAGE_STREAM_CHUNK`)에는 발언자가 없고 발언 id 만 있으므로, 시작 이벤트에서 고른 발언의 id 를
적어 두었다가 조각을 그 id 로 가립니다.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

from app.events import Event, EventType

USER_KEY = "user"

# 고른 에이전트의 발언에 딸린 이벤트. 발언자가 아니라 발언 id 로 가려야 합니다.
_BY_MESSAGE_ID = (EventType.MESSAGE_STREAM_CHUNK, EventType.LLM_FALLBACK)


def parse_agent_keys(raw: str) -> List[str]:
    """주소의 `agents=coder,critic` 을 순서를 지킨 중복 없는 목록으로."""
    keys: List[str] = []
    for part in (raw or "").split(","):
        key = part.strip()
        if key and key not in keys:
            keys.append(key)
    return keys


class FocusFilter:
    """고른 에이전트(와 원하면 사람의 요청)만 통과시킵니다.

    `with_requests`: 사람의 요청·개입도 보입니다. 한 에이전트의 말만 이어 읽으면 무엇에 답하는지
    놓치기 쉬워 기본으로 켭니다.
    `latest_turn_only`: 가장 최근 턴의 것만 보입니다.
    """

    def __init__(self, agent_keys: Iterable[str], *, with_requests: bool = True, latest_turn_only: bool = False):
        self.agent_keys: List[str] = list(dict.fromkeys(agent_keys))
        self.with_requests = with_requests
        self.latest_turn_only = latest_turn_only
        # 지금 흐르고 있는, 이 창이 그리는 발언 id.
        self._tracked: Set[str] = set()

    def shows(self, msg: Dict[str, Any]) -> bool:
        key = msg.get("sender_key") or ""
        if key in self.agent_keys:
            return True
        return self.with_requests and key == USER_KEY

    def select(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """기록에서 이 창에 보일 것만, 기록 순서대로."""
        chosen = [m for m in messages if self.shows(m)]
        if not self.latest_turn_only:
            return chosen
        last_turn = latest_turn_id(messages)
        if last_turn is None:
            return chosen
        return [m for m in chosen if m.get("turn_id") == last_turn]

    def track(self, streaming_ids: Iterable[str], messages: List[Dict[str, Any]]) -> None:
        """도중에 붙을 때: 이미 흐르고 있는 발언 중 이 창이 그리는 것을 적어 둡니다."""
        shown = {m.get("id") for m in messages if self.shows(m)}
        self._tracked = {i for i in streaming_ids if i in shown}

    def accepts(self, event: Event) -> bool:
        """이 이벤트를 창에 그려야 하는지. 발언의 시작과 끝에서 추적하는 id 를 고칩니다."""
        etype = event.get("type")
        if etype == EventType.MESSAGE_STREAM_START:
            msg = event.get("message") or {}
            if not self.shows(msg):
                return False
            if msg.get("id"):
                self._tracked.add(msg["id"])
            return True
        if etype in _BY_MESSAGE_ID:
            return event.get("message_id", "") in self._tracked
        if etype == EventType.MESSAGE_ADDED:
            msg = event.get("message") or {}
            msg_id = msg.get("id") or ""
            tracked = msg_id in self._tracked
            self._tracked.discard(msg_id)
            return tracked or self.shows(msg)
        return False

    @property
    def tracked(self) -> Set[str]:
        return set(self._tracked)


def latest_turn_id(messages: List[Dict[str, Any]]) -> Optional[str]:
    """기록에서 가장 나중 턴의 id. 턴이 없는 옛 기록뿐이면 None."""
    for m in reversed(messages):
        if m.get("turn_id"):
            return m["turn_id"]
    return None


def speaker_line(event: Event) -> Optional[str]:
    """`STATUS_CHANGED` 를 창 위 상태 줄 문구로. 고르지 않은 에이전트가 말하는 중이어도 그 이름을 밝힙니다.

    창에 아무것도 흐르지 않는 동안 멈춘 것처럼 보이지 않게 하려는 것입니다. 상태 이벤트가 아니면 None.
    """
    if event.get("type") != EventType.STATUS_CHANGED:
        return None
    speaker = event.get("speaker") or ""
    if speaker:
        return f"{speaker} 발언 중"
    if event.get("status") == "synthesizing":
        return "결론 합성 중"
    return "토론 진행 중"
