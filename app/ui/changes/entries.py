"""변경 실황 창의 목록: 대화 기록에서 쓰기 도구 호출을 골라 순서대로 세웁니다 (ADR-066).

화면 없이 시험할 수 있게 창 코드와 나눕니다. 발언 모아 보기 창의 `FocusFilter` 와 같은 자리입니다.

항목 하나는 쓰기 도구 호출 하나입니다. 성공한 호출은 도구 기록의 `file_change`(바뀐 곳 ±3줄)를 들고 오고,
거부·실패한 호출도 "적용되지 않음" 으로 목록에 남습니다. 감독하는 사람에게는 무엇이 막혔는지도 필요합니다.
항목의 키는 `<발언 id>:<발언 안의 도구 순번>` 으로, 피드의 도구 카드가 창을 열 때 같은 키를 씁니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

from app.agents.write_probe import WRITE_MODES
from app.mcp.policy import KNOWN_TOOLS
from app.ui.focus.filter import latest_turn_id


def write_tool(tool_name: str) -> Optional[str]:
    """`server__write_file` 같은 이름에서 쓰기 도구의 맨이름. 쓰기 도구가 아니면 None."""
    bare = (tool_name or "").split("__", 1)[-1]
    return bare if bare in WRITE_MODES else None


def call_key(message_id: str, n: int) -> str:
    return f"{message_id}:{n}"


@dataclass
class ChangeEntry:
    key: str
    message_id: str
    n: int
    agent_key: str
    agent_name: str
    turn_id: str
    round_number: int
    tool_name: str
    status: str
    path: str
    # 성공한 호출의 변경 (`app/agents/write_diff.py`). 적용되지 않았거나 이 기능 이전의 기록이면 None.
    change: Optional[Dict[str, Any]]

    @property
    def applied(self) -> bool:
        return self.status == "success"


def entry_for(msg: Dict[str, Any], n: int, call: Dict[str, Any]) -> Optional[ChangeEntry]:
    """발언 하나의 n 번째 도구 호출이 쓰기 도구면 항목으로. 아니면 None."""
    bare = write_tool(str(call.get("tool_name") or ""))
    if bare is None:
        return None
    change = call.get("file_change") if isinstance(call.get("file_change"), dict) else None
    args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
    path = str((change or {}).get("path") or args.get(KNOWN_TOOLS[bare].paths[0][0]) or "")
    message_id = str(msg.get("id") or "")
    return ChangeEntry(
        key=call_key(message_id, n),
        message_id=message_id,
        n=n,
        agent_key=str(msg.get("sender_key") or ""),
        agent_name=str(msg.get("sender_name") or msg.get("sender_key") or ""),
        turn_id=str(msg.get("turn_id") or ""),
        round_number=int(msg.get("round_number") or 0),
        tool_name=str(call.get("tool_name") or ""),
        status=str(call.get("status") or "success"),
        path=path,
        change=change,
    )


class ChangeFilter:
    """창에 보일 쓰기를 고릅니다. `agent_keys` 가 비면 모든 에이전트입니다."""

    def __init__(self, agent_keys: Iterable[str], *, latest_turn_only: bool = True) -> None:
        self.agent_keys: List[str] = list(dict.fromkeys(agent_keys))
        # 실황을 보는 창이라 기본은 이번 턴만입니다. 끄면 대화 전체의 쓰기를 봅니다.
        self.latest_turn_only = latest_turn_only

    def shows_agent(self, agent_key: str) -> bool:
        return not self.agent_keys or agent_key in self.agent_keys

    def collect(self, messages: List[Dict[str, Any]]) -> List[ChangeEntry]:
        """대화 기록에서 이 창의 쓰기 항목을 기록 순서대로."""
        last_turn = latest_turn_id(messages) if self.latest_turn_only else None
        entries: List[ChangeEntry] = []
        for msg in messages:
            if not self.shows_agent(str(msg.get("sender_key") or "")):
                continue
            if last_turn is not None and msg.get("turn_id") != last_turn:
                continue
            for n, call in enumerate(msg.get("tool_calls") or []):
                entry = entry_for(msg, n, call) if isinstance(call, dict) else None
                if entry is not None:
                    entries.append(entry)
        return entries


def status_text(entry: ChangeEntry) -> str:
    """적용되지 않은 호출의 상태 글. 적용된 호출은 빈 글."""
    if entry.applied:
        return ""
    return {"denied": "거부됨", "error": "실패"}.get(entry.status, entry.status)
