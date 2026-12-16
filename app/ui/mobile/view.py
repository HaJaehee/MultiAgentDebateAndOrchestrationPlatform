"""휴대폰 화면이 보여 줄 것을 고르는 규칙. 화면 코드 없이 시험할 수 있게 따로 둡니다."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.orchestration.strategies import get_strategy
from app.common.timestamps import to_local

# 대화를 열 때 그리는 최근 턴 수. 폰은 카드가 많으면 버티지 못하고, 잠들었다 깨면 화면을
# 처음부터 다시 그리므로 적게 시작합니다. "이전 턴 더 보기" 한 번에 이만큼 더 그립니다.
DEFAULT_TURNS = 2
MORE_TURNS = 3


def recent_turns(messages: Sequence[Dict[str, Any]], keep: int) -> Tuple[List[Dict[str, Any]], int]:
    """최근 `keep` 개 턴의 발언과, 그리지 않은 이전 턴 수를 돌려줍니다.

    턴 ID 가 없는 발언(턴 기록이 생기기 전의 대화)은 바로 앞 발언의 턴에 붙입니다. 맨 앞부터
    없으면 그것끼리 한 턴으로 봅니다.
    """
    keys: List[str] = []
    owner: List[str] = []
    current = ""
    for m in messages:
        turn = m.get("turn_id") or ""
        if turn:
            current = turn
        if current not in keys:
            keys.append(current)
        owner.append(current)
    keep = max(1, keep)
    shown_keys = set(keys[-keep:])
    hidden = max(0, len(keys) - keep)
    return [m for m, k in zip(messages, owner) if k in shown_keys], hidden


def strategy_label(name: Optional[str]) -> str:
    """전략의 짧은 이름. `순차 토론 (Sequential Debate)` → `순차 토론`."""
    try:
        display = get_strategy(name).display_name
    except Exception:  # noqa: BLE001 - 지워진 전략이어도 목록은 그려야 합니다
        return name or ""
    return display.split(" (", 1)[0].strip() or display


def short_time(value: Any, now: Optional[datetime] = None) -> str:
    """목록에 쓰는 시각. 오늘이면 `14:05`, 아니면 `12-03 14:05`."""
    if not value:
        return ""
    try:
        local = to_local(value)
    except (TypeError, ValueError):
        return ""
    today = (now or datetime.now().astimezone()).date()
    return local.strftime("%H:%M") if local.date() == today else local.strftime("%m-%d %H:%M")
