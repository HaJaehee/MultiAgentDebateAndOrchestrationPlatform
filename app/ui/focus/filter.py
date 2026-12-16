"""발언 모아 보기 창에 표시할 발언을 선별하는 필터 규칙. UI 없이도 테스트할 수 있도록 화면 코드와 분리합니다.

이 창은 진행 중인 토론의 이벤트를 모두 수신하지만, 그중 선택한 에이전트의 발언만 화면에 그립니다.
스트리밍 청크(`MESSAGE_STREAM_CHUNK`)에는 발언자 정보가 없고 발언 ID만 포함되므로, 스트리밍 시작 이벤트에서
대상 발언의 ID를 기록해 두었다가 후속 청크를 해당 ID로 걸러냅니다.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

from app.common.events import Event, EventType

USER_KEY = "user"

# 선택한 에이전트의 발언에 속한 후속 이벤트. 발언자가 아니라 발언 ID로 선별해야 합니다.
_BY_MESSAGE_ID = (EventType.MESSAGE_STREAM_CHUNK, EventType.LLM_FALLBACK, EventType.TOOL_EXECUTED)


def parse_agent_keys(raw: str) -> List[str]:
    """URL 쿼리의 `agents=coder,critic` 문자열을 순서를 유지한 채 중복 없이 파싱해 목록으로 반환합니다."""
    keys: List[str] = []
    for part in (raw or "").split(","):
        key = part.strip()
        if key and key not in keys:
            keys.append(key)
    return keys


class FocusFilter:
    """선택한 에이전트의 발언(옵션에 따라 사용자 요청 포함)만 통과시키는 필터입니다.

    `with_requests`: 사용자의 요청 및 개입 메시지도 함께 표시합니다. 특정 에이전트의 발언만 이어 읽을 때
    어떤 질문에 답하는지 맥락을 놓치지 않도록 기본값으로 켜 둡니다.
    `latest_turn_only`: 가장 최근 턴의 발언만 표시합니다.
    """

    def __init__(self, agent_keys: Iterable[str], *, with_requests: bool = True, latest_turn_only: bool = False):
        self.agent_keys: List[str] = list(dict.fromkeys(agent_keys))
        self.with_requests = with_requests
        self.latest_turn_only = latest_turn_only
        # 현재 스트리밍 중인 발언 가운데 이 창에 표시할 발언 ID 집합.
        self._tracked: Set[str] = set()

    def shows(self, msg: Dict[str, Any]) -> bool:
        key = msg.get("sender_key") or ""
        if key in self.agent_keys:
            return True
        return self.with_requests and key == USER_KEY

    def select(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """대화 기록에서 이 창에 표시할 발언만 시간 순서대로 추려 반환합니다."""
        chosen = [m for m in messages if self.shows(m)]
        if not self.latest_turn_only:
            return chosen
        last_turn = latest_turn_id(messages)
        if last_turn is None:
            return chosen
        return [m for m in chosen if m.get("turn_id") == last_turn]

    def track(self, streaming_ids: Iterable[str], messages: List[Dict[str, Any]]) -> None:
        """진행 중인 턴에 중간 합류할 때 이미 스트리밍 중인 발언 중 이 창에 표시할 대상을 추적 목록에 등록합니다."""
        shown = {m.get("id") for m in messages if self.shows(m)}
        self._tracked = {i for i in streaming_ids if i in shown}

    def accepts(self, event: Event) -> bool:
        """해당 이벤트를 이 창에 반영해야 하는지 판별합니다. 발언의 시작과 종료 시점에 추적 중인 ID 목록을 갱신합니다."""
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
    """대화 기록에서 가장 최근 턴의 ID를 반환합니다. 턴 정보가 없는 이전 기록뿐이면 None을 반환합니다."""
    for m in reversed(messages):
        if m.get("turn_id"):
            return m["turn_id"]
    return None


def speaker_line(event: Event) -> Optional[str]:
    """`STATUS_CHANGED` 이벤트를 창 상단 상태 줄 문구로 변환합니다. 선택하지 않은 에이전트가 발언 중일 때도 이름을 표시합니다.

    선택한 에이전트의 발언이 올라오지 않는 동안에도 창이 멈춘 것처럼 보이지 않게 하기 위함입니다. 상태 이벤트가 아니면 None을 반환합니다.
    """
    if event.get("type") != EventType.STATUS_CHANGED:
        return None
    speaker = event.get("speaker") or ""
    if speaker:
        return f"{speaker} 발언 중"
    if event.get("status") == "synthesizing":
        return "결론 합성 중"
    return "토론 진행 중"
