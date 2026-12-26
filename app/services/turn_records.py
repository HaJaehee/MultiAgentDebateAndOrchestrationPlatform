"""화면이 턴 하나를 다루는 입구(컨트롤러) `TurnRecords` — 끊긴 턴, 버리기, 분기, 결정 장부 편집, 코드 버전,
파일 변경 내역·되돌리기, 평가, 스킬 초안, 발언 고치기와 코멘트, 다시 보기.

동작 하나마다 DB 세션을 열고 닫으며, 실제 일은 `db` 를 받는 저장소 함수(`orchestration.turns`,
`services.session_ops`, `services.session_fork`, `orchestration.memory.ledger_edit`, `orchestration.skill_draft`,
`orchestration.speaking`)가 합니다. 화면은 `db` 도
SQLAlchemy 도 모릅니다. 대화 단위의 일은 `app.services.session_records.SessionRecords` 가 맡습니다.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.database.session import get_session_factory
from app.orchestration.memory import ledger_edit
from app.orchestration.skill_draft import SkillDraft, draft_skill
from app.orchestration.speaking import speech_comments, speech_retry
from app.orchestration.turns import UnfinishedTurn, unfinished_turn
from app.services.code_versions import CodeVersion
from app.services.session_fork import ForkResult, fork_session, rate_turn
from app.services.session_ops import TurnChanges, discard_turn, revert_turn_files, session_code_versions, turn_changes
from app.services.turn_recording import (
    ReplayTurn,
    TurnRecording,
    latest_turn_graph,
    read_turn_recording,
    replayable_turns,
)
from app.workdir.checkpoint import RevertResult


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

    # ------------------------------------------------------------ 파일 변경 내역

    async def changes(self, session_id: str, turn_id: str) -> Optional[TurnChanges]:
        """그 턴에 바뀐 파일 (`session_ops.turn_changes`). 체크포인트가 없으면 None."""
        async with self._factory() as db:
            return await turn_changes(db, session_id, turn_id)

    async def revert_files(self, session_id: str, turn_id: str) -> RevertResult:
        """그 턴에 바뀐 파일을 턴 시작 전으로 되돌립니다 (`session_ops.revert_turn_files`)."""
        async with self._factory() as db:
            return await revert_turn_files(db, session_id, turn_id)

    # ------------------------------------------------------------ 평가·스킬 초안

    async def rate(self, turn_id: str, score: int, note: str = "") -> bool:
        """턴의 결론에 대한 평가(1·-1·0)와 메모 (`session_fork.rate_turn`)."""
        async with self._factory() as db:
            return await rate_turn(db, turn_id, score, note)

    async def draft_skill(self, session_id: str, turn_id: str, *, llm_caller: Any) -> SkillDraft:
        """그 턴의 결론과 결정 장부로 스킬 초안을 씁니다 (`skill_draft.draft_skill`)."""
        async with self._factory() as db:
            return await draft_skill(db, session_id, turn_id, llm_caller=llm_caller)

    # ------------------------------------------------------------ 다시 보기

    async def replayable(self, session_id: str) -> List[ReplayTurn]:
        """3D 토론장에서 다시 볼 수 있는 끝난 턴, 오래된 순서대로."""
        async with self._factory() as db:
            return await replayable_turns(db, session_id)

    async def recording(self, session_id: str, turn_id: str, pool: Any) -> Optional[TurnRecording]:
        """끝난 턴 하나의 기록 (`turn_recording.read_turn_recording`). 다시 볼 수 없으면 None."""
        async with self._factory() as db:
            return await read_turn_recording(db, session_id, turn_id, pool)

    async def latest_graph(self, session_id: str) -> Optional[Tuple[str, Dict[str, Any]]]:
        """마지막 턴이 따라간 그래프: (턴 id, 그래프). 없으면 None (`turn_recording.latest_turn_graph`)."""
        async with self._factory() as db:
            return await latest_turn_graph(db, session_id)

    # ------------------------------------------------------------ 발언 고치기·코멘트

    async def retry_target(self, session_id: str, message_id: str) -> Tuple[Any, List[Dict[str, Any]]]:
        """다시 쓸 발언과 그 발언에 달린, 아직 전달되지 않은 코멘트. 다시 쓸 수 없으면 `SpeechRetryError`."""
        async with self._factory() as db:
            row, _turn = await speech_retry.load_target(db, session_id, message_id)
            pending = await speech_comments.pending_for(db, session_id, row.sender_key, message_id=message_id)
        return row, pending

    async def add_comment(self, session_id: str, message_id: str, quote: str, comment: str) -> Dict[str, Any]:
        """발언에 코멘트를 답니다. 달 수 없으면 `SpeechCommentError`."""
        async with self._factory() as db:
            return await speech_comments.add_comment(db, session_id, message_id, quote, comment)

    async def delete_comment(self, session_id: str, comment_id: str) -> bool:
        """아직 전달되지 않은 코멘트를 지웁니다. 이미 전달됐거나 없으면 False."""
        async with self._factory() as db:
            return await speech_comments.delete_pending(db, session_id, comment_id)
