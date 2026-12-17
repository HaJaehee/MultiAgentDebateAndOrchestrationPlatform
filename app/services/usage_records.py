"""화면이 토큰·시간 기록을 읽는 입구(컨트롤러) `UsageRecords` (ADR-048).

동작 하나마다 DB 세션을 열고 닫으며, 보고서는 `orchestration.usage_report`, 대화별 합계는 `orchestration.turns`
가 만듭니다. 화면(`ui/components/usage_chart.py`)은 `db` 도 SQLAlchemy 도 모릅니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Sequence, Tuple

from app.agents.llm.usage import Usage
from app.database.session import get_session_factory
from app.orchestration.turns import usage_by_session
from app.orchestration.usage_report import UsageReport, core_tool_candidates, load_usage_report


@dataclass(frozen=True)
class UsageDialogData:
    """크게 보기 창 한 번 그리는 데 드는 값.

    `turn_id` 는 실제로 보여 준 범위입니다. 기록이 없는 턴을 골랐으면 None(대화 전체)으로 물러섭니다.
    `candidates` 는 지연 로딩이 켜져 있을 때만 채웁니다.
    """

    report: UsageReport
    turn_id: Optional[str]
    candidates: List[Tuple[str, int]]


class UsageRecords:
    """`session_factory` 는 시험이 다른 DB 를 줄 때만 넘깁니다. 생략하면 앱의 DB 입니다."""

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        self._factory = session_factory or get_session_factory()

    async def total(self, session_id: str) -> Optional[Usage]:
        """대화 하나의 사용량 합계. 기록이 없으면 None."""
        async with self._factory() as db:
            return (await usage_by_session(db, session_id)).get(session_id)

    async def report(self, session_id: str, turn_id: Optional[str] = None) -> UsageReport:
        async with self._factory() as db:
            return await load_usage_report(db, session_id, turn_id)

    async def dialog(
        self, session_id: str, turn_id: Optional[str], *, core_tools: Sequence[str], loading_enabled: bool,
    ) -> UsageDialogData:
        async with self._factory() as db:
            report = await load_usage_report(db, session_id, turn_id)
            if turn_id and turn_id not in {t.id for t in report.turns}:
                turn_id = None
                report = await load_usage_report(db, session_id)
            # 지연 로딩이 꺼져 있으면 더 불러오는 일이 없으므로 후보도 찾지 않습니다.
            candidates = await core_tool_candidates(db, core_tools) if loading_enabled else []
        return UsageDialogData(report, turn_id, candidates)
