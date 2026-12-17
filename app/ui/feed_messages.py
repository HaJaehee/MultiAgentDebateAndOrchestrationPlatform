"""진행 중인 턴의 스냅샷을 DB 에서 읽은 발언 목록에 얹습니다.

DB 에서 읽는 일은 `app.services.feed_messages.load_feed_messages` 가 합니다.
"""

from __future__ import annotations

from typing import Any, Dict, List, Set, Tuple


def merge_live_messages(
    messages: List[Dict[str, Any]], snapshot: Dict[str, Any]
) -> Tuple[List[Dict[str, Any]], Set[str]]:
    """진행 중인 턴의 스냅샷에서 아직 DB에 저장되지 않은 발언을 반영하고, 현재 스트리밍 중인 발언 ID 집합을 반환합니다.

    종료된 토론은 모든 내용이 DB에 저장되어 있으므로 스냅샷을 참조하지 않습니다(호출하는 쪽에서 실행 중일 때만 호출합니다).
    """
    known = {m["id"] for m in messages if m.get("id")}
    merged = list(messages) + [m for m in snapshot["messages"] if m.get("id") not in known]
    streaming_ids: Set[str] = set(snapshot["streaming_ids"])
    # 재실행 중인 발언은 DB에 이전 내용이 남아 있으므로, 스트리밍 청크가 그 뒤에 이어 붙지 않도록 현재까지 수신된 내용으로 교체합니다.
    streamed = {m["id"]: m for m in snapshot["messages"] if m.get("id") in streaming_ids}
    return [streamed.get(m.get("id"), m) for m in merged], streaming_ids
