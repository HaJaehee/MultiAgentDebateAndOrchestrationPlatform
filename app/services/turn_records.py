"""화면이 턴 하나를 다루는 입구(컨트롤러) `TurnRecords` — 끊긴 턴, 버리기, 분기, 결정 장부 편집, 코드 버전.

동작 하나마다 DB 세션을 열고 닫으며, 실제 일은 `db` 를 받는 저장소 함수(`orchestration.turns`,
`services.session_ops`, `services.session_fork`, `orchestration.memory.ledger_edit`)가 합니다. 화면은 `db` 도
SQLAlchemy 도 모릅니다. 대화 단위의 일은 `app.services.session_records.SessionRecords` 가 맡습니다.
"""

from __future__ import annotations

from typing import Any, Callable, List, Optional, Sequence, Tuple

from app.database.session import get_session_factory
from app.orchestration.memory import ledger_edit
from app.orchestration.turns import UnfinishedTurn, unfinished_turn
from app.services.code_versions import CodeVersion
from app.services.session_fork import ForkResult, fork_session
from app.services.session_ops import discard_turn, session_code_versions


class TurnRecords:
    """`session_factory` 는 시험이 다른 DB 를 줄 때만 넘깁니다. 생략하면 앱의 DB 입니다."""

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        self._factory = session_factory or get_session_factory()

    async def unfinished(self, session_id: str) -> Optional[UnfinishedTurn]:
        """이 대화의 끊긴 턴. 없으면 None."""
        async with self._factory() as db:
            return await unfinished_turn(db, session_id)

    async def discard(
        self, session_id: str, message_ids: Sequence[str], artifact_ids: Sequence[str] = (),
        turn_id: Optional[str] = None,
    ) -> bool:
        """한 턴이 남긴 기록을 지웁니다 (`session_ops.discard_turn`). 대화가 시작 전으로 돌아갔으면 True."""
        async with self._factory() as db:
            return await discard_turn(db, session_id, message_ids, artifact_ids, turn_id=turn_id)

    async def discard_unfinished(self, session_id: str, turn_id: str) -> Optional[Tuple[UnfinishedTurn, bool]]:
        """끊긴 턴을 버립니다. 그 턴이 이미 처리되어 끊긴 턴이 아니면 None, 버렸으면 (그 턴, 시작 전으로 돌아갔는지)."""
        async with self._factory() as db:
            info = await unfinished_turn(db, session_id)
            if info is None or info.turn_id != turn_id:
                return None
            return info, await discard_turn(db, session_id, [], [], turn_id=turn_id)

    async def save_ledger_edit(self, session_id: str, expected: str, ledger: str) -> Optional[ledger_edit.SavedEdit]:
        """사람이 고친 결정 장부를 저장합니다 (`ledger_edit.save_edit`). 바뀐 것이 없으면 None."""
        async with self._factory() as db:
            return await ledger_edit.save_edit(db, session_id, expected, ledger)

    async def fork(self, session_id: str, turn_id: str) -> ForkResult:
        """그 턴 시점으로 대화를 분기합니다 (`session_fork.fork_session`, 실패하면 `ForkError`)."""
        async with self._factory() as db:
            return await fork_session(db, session_id, turn_id)

    async def code_versions(self, session_id: str) -> List[CodeVersion]:
        """산출물 뷰어의 버전 비교에 쓸 이 대화의 코드 버전."""
        async with self._factory() as db:
            return await session_code_versions(db, session_id)
