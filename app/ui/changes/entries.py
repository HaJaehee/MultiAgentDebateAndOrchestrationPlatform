"""파일 변경 내역 창에 표시할 항목 필터 및 모델 (ADR-066).

UI 없이도 테스트할 수 있도록 화면 코드와 분리합니다 (발언 모아 보기 창의 `FocusFilter`와 같은 역할).

각 항목은 개별 쓰기 도구 호출 하나에 대응합니다. 성공한 호출은 도구 기록의 `file_change`(변경 구간 ±3줄)를
담고, 거부되거나 실패한 호출도 어떤 쓰기 시도가 차단되거나 실패했는지 확인할 수 있도록 미적용 상태로 목록에 함께 남깁니다.
항목 식별 키는 `<발언 ID>:<발언 내 도구 순번>` 형식이며, 메인 피드의 도구 카드에서 이 창을 열 때도 동일한 키를 사용합니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

from app.agents.llm.write_probe import WRITE_MODES
from app.mcp.policy import KNOWN_TOOLS
from app.ui.focus.filter import latest_turn_id


def write_tool(tool_name: str) -> Optional[str]:
    """`server__write_file` 형태에서 서버 접두사를 뗀 순수 도구 이름을 추출합니다. 추적 대상 쓰기 도구가 아니면 None을 반환합니다."""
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
    # 성공한 호출의 파일 변경 정보 (`app/agents/llm/write_diff.py`). 미적용 호출이거나 저장된 변경 내역이 없으면(이전 기록·비교 비대상 호출 등) None.
    change: Optional[Dict[str, Any]]

    @property
    def applied(self) -> bool:
        return self.status == "success"


def entry_for(msg: Dict[str, Any], n: int, call: Dict[str, Any]) -> Optional[ChangeEntry]:
    """단일 발언의 `n`번째 도구 호출이 쓰기 도구이면 `ChangeEntry`로 변환하고, 아니면 None을 반환합니다."""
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
    """파일 변경 내역 창에 표시할 쓰기 호출을 선별하는 필터입니다. `agent_keys`가 비어 있으면 전체 에이전트를 대상으로 합니다."""

    def __init__(self, agent_keys: Iterable[str], *, latest_turn_only: bool = True) -> None:
        self.agent_keys: List[str] = list(dict.fromkeys(agent_keys))
        # 현재 작업 흐름을 따라가는 용도이므로 기본으로 최근 턴만 표시하며, 해제하면 대화 전체의 쓰기 내역을 보여 줍니다.
        self.latest_turn_only = latest_turn_only

    def shows_agent(self, agent_key: str) -> bool:
        return not self.agent_keys or agent_key in self.agent_keys

    def collect(self, messages: List[Dict[str, Any]]) -> List[ChangeEntry]:
        """대화 기록에서 조건에 맞는 쓰기 호출 항목을 시간 순서대로 추려 반환합니다."""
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
    """미적용 호출의 상태 배지 문구를 반환합니다. 정상 적용된 호출이면 빈 문자열을 반환합니다."""
    if entry.applied:
        return ""
    return {"denied": "거부됨", "error": "실패"}.get(entry.status, entry.status)
