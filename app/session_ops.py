"""대화를 되돌리고, 이어받는 작업.

토론은 한번 시작하면 끝까지 가는 것이 원래 설계였습니다. 정지(`TurnControl`)조차
"남은 라운드를 건너뛰고 지금까지의 것으로 합성하라" 는 뜻이라, 요청 자체가 틀렸을
때 — 오타, 잘못 붙여넣은 글, 다른 대화에 보낼 뻔한 요청 — 할 수 있는 것이 없었습니다.
합성이 끝날 때까지 기다렸다가, 틀린 요청과 그에 답한 발언들을 기록에 남긴 채 다시
쓰는 것뿐이었습니다. 그 기록은 다음 턴의 맥락으로 계속 따라다닙니다.

여기서는 그 턴이 남긴 것을 지웁니다. 지우는 범위는 **그 턴이 만든 것**뿐입니다.
앞선 턴의 발언은 그대로 둡니다 — 사람이 고치려는 것은 방금 보낸 요청이지 대화
전체가 아닙니다.

반대 방향의 문제도 있습니다. 라운드가 쌓여 컨텍스트가 가득 차면 에이전트들이
헛돌기 시작하는데, 그때 할 수 있는 것은 새 대화를 여는 것뿐이었습니다. 그러면
작업 공간은 다시 지정해야 하고, 지식 그래프는 대화 단위로 나뉘어 있어 통째로
사라졌습니다 (`memory` 서버는 `_meta.conversationId` 로 그래프를 가르고, 모델이
`graph_id` 를 적어도 메타가 이깁니다 — 남의 그래프를 열지 못하게 하려는 것이라
"이전 대화를 읽어라" 는 지시도 닿지 않습니다).

`continue_session()` 이 그 자리를 메웁니다. **새로 만드는 것은 컨텍스트뿐**이고
작업 공간·지식 그래프·에이전트 구성·이전 결론은 따라옵니다.
"""

import asyncio
import logging
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import (
    ArtifactModel,
    LedgerRevisionModel,
    MessageModel,
    SessionAgentModel,
    SessionModel,
    SpeechCommentModel,
    SpeechDraftModel,
    ToolCallRecordModel,
    TurnModel,
    utc_now,
)
from app import workspace_checkpoint
from app.code_versions import CodeVersion, speech_code_versions
from app.config import ORCHESTRATOR_KEY, resolve_workspace_dir
from app.mcp.manager import carry_over_memory_graph
from app.orchestration.session_title import DEFAULT_SESSION_TITLE, title_from_speech

logger = logging.getLogger(__name__)

# 세션 인수인계 메모에 포함할 이전 최종 결론의 최대 글자 수.
#
# 새 대화를 여는 이유가 컨텍스트 포화인데, 그 첫 발언이 이전 대화를 통째로
# 들고 오면 시작하자마자 같은 자리로 돌아갑니다. 결론만, 그것도 잘라서 옮기고
# 나머지는 작업 공간의 파일과 이어받은 지식 그래프에 맡깁니다.
HANDOFF_SYNTHESIS_LIMIT = 8000

# 새 대화 제목에 붙는 꼬리표. 목록에서 원본과 이어받은 것을 구분합니다.
HANDOFF_TITLE_SUFFIX = " (이어서)"


def _clean(ids: Iterable[str]) -> List[str]:
    """빈 값과 중복을 걷어냅니다 (스트리밍 중 기록은 id 가 비어 있을 수 있습니다)."""
    seen: List[str] = []
    for value in ids or ():
        if value and value not in seen:
            seen.append(value)
    return seen


async def forget_checkpoints(db, session_id: str, turn_ids: Optional[Sequence[str]] = None) -> None:
    """턴들의 작업 공간 체크포인트 이름을 지웁니다 (`app/workspace_checkpoint.py`). 주지 않으면 대화 전체.

    턴을 버리거나 대화를 지울 때 부릅니다. 기록이 사라진 턴은 화면에서 되돌릴 수 없으므로, 저장소에 이름만
    남겨 둘 이유가 없습니다. 못 지워도 기록 삭제는 계속됩니다.
    """
    stmt = select(TurnModel.id, TurnModel.config).where(
        TurnModel.session_id == session_id, TurnModel.checkpoint.is_not(None),
    )
    if turn_ids is not None:
        stmt = stmt.where(TurnModel.id.in_(list(turn_ids)))
    by_workspace: Dict[Path, List[str]] = defaultdict(list)
    for turn_id, config in (await db.execute(stmt)).all():
        by_workspace[resolve_workspace_dir((config or {}).get("workspace_dir") or None)].append(turn_id)
    for workspace, ids in by_workspace.items():
        try:
            await asyncio.to_thread(workspace_checkpoint.forget, workspace, ids)
        except Exception as exc:  # noqa: BLE001 - 이름이 남아도 기록 삭제는 계속됩니다
            logger.warning(f"Could not forget workspace checkpoints in {workspace}: {exc}")


def reviewable_changes(checkpoint: Optional[Dict[str, Any]]) -> Optional[int]:
    """턴 변경 내역 다이얼로그 조회가 가능한 경우 변경 파일 수를 반환합니다. 보존 만료로 스냅샷이 정리된 턴은 None을 반환합니다."""
    checkpoint = checkpoint or {}
    return checkpoint.get("changed") if checkpoint.get("end") else None


async def expire_checkpoints(db, turn_ids: Sequence[str]) -> None:
    """보존 정책이 만료된 턴의 레코드에서 start/end 스냅샷 해시를 제거합니다. 변경 파일 수 통계는 유지됩니다.

    DB 메타데이터가 선행 갱신되어야 UI에서 유효하지 않은 롤백 버튼이 노출되는 불일치를 방지할 수 있습니다.
    """
    rows = (await db.execute(select(TurnModel).where(TurnModel.id.in_(list(turn_ids))))).scalars().all()
    for turn in rows:
        if isinstance(turn.checkpoint, dict):
            turn.checkpoint = {k: v for k, v in turn.checkpoint.items() if k not in ("start", "end")}
    await db.commit()


async def maintain_workspace(session_factory: Any, workspace: Path) -> None:
    """유휴 작업 공간의 체크포인트를 정리하고 Git 가비지 컬렉션을 수행합니다 (ADR-044, `MCPRuntimePool.idle_hook`).

    DB 메타데이터를 선행 갱신한 후 Git ref를 삭제합니다. 작업 중 오류가 발생하더라도 ref만 잔존하여 차기 주기에 재정리되며, 반대로 실행 시 스냅샷이 소실된 턴에 롤백 UI가 잔존하는 결함을 방지합니다.
    """
    expired = await asyncio.to_thread(workspace_checkpoint.expired_turns, workspace)
    if expired:
        async with session_factory() as db:
            await expire_checkpoints(db, expired)
        await asyncio.to_thread(workspace_checkpoint.forget, workspace, expired)
        logger.info(f"Dropped the checkpoints of {len(expired)} old turn(s) in {workspace}")
    try:
        await asyncio.to_thread(workspace_checkpoint.collect_garbage, workspace)
    except asyncio.CancelledError:
        workspace_checkpoint.stop_collecting()
        raise


@dataclass
class TurnChanges:
    """해당 턴 실행 중 작업 공간에서 변경된 파일 내역 (`app/workspace_checkpoint.py`)."""

    turn_id: str
    workspace: Path
    start: str
    end: str
    files: List[workspace_checkpoint.FileChange]
    started_at: Any = None
    reverted_at: Optional[str] = None
    # 라운드(적응형 그래프는 단계)별 구간 목록. 경계 스냅샷이 없는 과거 턴은 빈 목록입니다.
    segments: List[workspace_checkpoint.Segment] = field(default_factory=list)


async def turn_changes(db, session_id: str, turn_id: str) -> Optional[TurnChanges]:
    """해당 턴의 체크포인트 정보 및 변경 파일 목록을 조회합니다. 체크포인트가 없거나(git 미지원 또는 이전 턴) 조회 실패 시 None을 반환합니다."""
    turn = await db.get(TurnModel, turn_id)
    if turn is None or turn.session_id != session_id or not isinstance(turn.checkpoint, dict):
        return None
    start, end = turn.checkpoint.get("start"), turn.checkpoint.get("end")
    if not start or not end:
        return None
    workspace = resolve_workspace_dir((turn.config or {}).get("workspace_dir") or None)
    files = await asyncio.to_thread(workspace_checkpoint.changes, workspace, start, end)
    if files is None:
        return None
    segments = await asyncio.to_thread(workspace_checkpoint.turn_segments, workspace, turn_id, start, end)
    return TurnChanges(
        turn_id=turn_id, workspace=workspace, start=start, end=end, files=files,
        started_at=turn.started_at, reverted_at=turn.checkpoint.get("reverted_at"), segments=segments,
    )


async def turn_file_diff(
    changes: TurnChanges, path: str, segment: Optional[workspace_checkpoint.Segment] = None,
) -> str:
    """단일 파일의 Diff를 반환합니다. segment가 지정되면 해당 라운드 구간의 Diff를, 생략 시 턴 전체 Diff를 반환합니다."""
    start, end = (segment.start, segment.end) if segment is not None else (changes.start, changes.end)
    return await asyncio.to_thread(workspace_checkpoint.file_diff, changes.workspace, start, end, path)


async def session_code_versions(db, session_id: str) -> List[CodeVersion]:
    """대화 세션 내 발언에서 코드 블록들을 시간순으로 추출합니다 (산출물 뷰어 비교 추천용, `app/code_versions.py`)."""
    turn_ids = (await db.execute(
        select(TurnModel.id).where(TurnModel.session_id == session_id).order_by(TurnModel.started_at)
    )).scalars().all()
    speeches = (await db.execute(
        select(
            MessageModel.sender_name, MessageModel.round_number, MessageModel.content, MessageModel.turn_id,
            MessageModel.graph_node_id, MessageModel.turn_meta, MessageModel.created_at,
        ).where(
            MessageModel.session_id == session_id,
            MessageModel.sender_key.not_in(("user", "system", ORCHESTRATOR_KEY)),
            MessageModel.msg_type != "error",
        ).order_by(MessageModel.created_at)
    )).all()
    numbers = {turn_id: number for number, turn_id in enumerate(turn_ids, start=1)}
    return await asyncio.to_thread(speech_code_versions, speeches, numbers)


async def revert_turn_files(db, session_id: str, turn_id: str) -> workspace_checkpoint.RevertResult:
    """해당 턴에서 변경된 파일들을 턴 시작 전 상태로 되돌리고(revert), 복원 내역을 시스템 메시지로 기록합니다.

    시스템 메시지(`system`)로 기록하여 다음 턴의 에이전트가 파일이 이전 상태로 복구되었음을 인지하고
    정상적으로 작업을 이어갈 수 있도록 합니다.
    """
    changes = await turn_changes(db, session_id, turn_id)
    if changes is None:
        return workspace_checkpoint.RevertResult(ok=False, error="해당 턴에는 되돌릴 체크포인트가 없습니다.")
    result = await asyncio.to_thread(workspace_checkpoint.revert, changes.workspace, changes.start, changes.end)
    if not result.ok or not result.reverted:
        return result

    listed = ", ".join(f"`{c.path}`({c.label})" for c in result.reverted[:20])
    more = f" 외 {len(result.reverted) - 20}개" if len(result.reverted) > 20 else ""
    now = utc_now()
    db.add(MessageModel(
        session_id=session_id, sender_key="system", sender_name="MADO", sender_role="",
        msg_type="system", round_number=0, started_at=now, finished_at=now,
        turn_meta={"kind": "note", "reverted_turn": turn_id},
        content=(
            f"[작업 공간 되돌리기] 사용자가 해당 턴의 파일 변경 {len(result.reverted)}건을 턴 시작 전 "
            f"상태로 되돌렸습니다: {listed}{more}. 해당 파일들은 턴 이전 상태로 복구되었습니다."
        ),
    ))
    turn = await db.get(TurnModel, turn_id)
    if turn is not None:
        turn.checkpoint = {**(turn.checkpoint or {}), "reverted_at": now.isoformat()}
    await db.commit()
    return result


def _official_speeches(session_id: str) -> Any:
    """세션 내 오케스트레이터의 유효 공식 발언 필터링 조건. 시스템 오류 안내는 제외합니다."""
    return (
        MessageModel.session_id == session_id,
        MessageModel.sender_key == ORCHESTRATOR_KEY,
        MessageModel.msg_type != "error",
    )


async def _titles_from_speeches(db, session_id: str, ids: Sequence[str], turn_id: Optional[str]) -> Set[str]:
    """삭제 대상 발언으로부터 파생되었을 수 있는 후보 세션 제목 목록을 생성합니다."""
    scope = [MessageModel.id.in_(list(ids))]
    if turn_id:
        scope.append(MessageModel.turn_id == turn_id)
    rows = await db.execute(select(MessageModel.content).where(*_official_speeches(session_id), or_(*scope)))
    return {title_from_speech(content) for content in rows.scalars().all()} - {""}


async def discard_turn(
    db,
    session_id: str,
    message_ids: Sequence[str],
    artifact_ids: Sequence[str] = (),
    turn_id: Optional[str] = None,
) -> bool:
    """한 턴이 남긴 발언·도구 기록·산출물을 지웁니다.

    `turn_id` 를 주면 그 턴의 기록(`TurnModel`)과 그 턴에 딸린 발언·도구 기록을 **전부**
    지웁니다. 끊긴 턴을 버릴 때는 지울 발언을 화면의 스냅샷이 아니라 기록이 압니다 — 끝나지
    못한 발언이 남긴 도구 기록(발언 id 가 빈 것)도 여기서 함께 사라집니다.

    돌려주는 값은 **이 대화가 시작 전 상태로 돌아갔는지**입니다. 남은 발언이
    하나도 없으면 페르소나 잠금을 풀어 줍니다 — 첫 요청을 지웠다면 이 대화는
    아직 시작하지 않은 것이고, 그렇다면 에이전트 구성도 다시 만질 수 있어야
    말이 맞습니다. 고정해 둔 구성 스냅샷(`session_agents`)은 지우지 않습니다.
    다음 턴이 시작될 때 그 시점의 `conf.json` 으로 다시 고정되고 다시 잠깁니다.

    도구 기록을 먼저 지웁니다. `messages.id` 를 가리키는 행이라, 발언을 먼저
    지우면 아무도 가리키지 않는 기록이 남습니다 (SQLite 가 외래키를 검사하지
    않아 조용히 남을 뿐입니다).

    제목이 지워진 발언에서 따온 것이고 공식 발언이 하나도 남지 않으면 제목도 되돌립니다. 계획 카드의 거부가 이
    길로 오는데, 고쳐 보낸 요청의 대화가 거부한 계획의 이름을 달고 있으면 안 됩니다. 사람이 고친 제목은 그대로입니다.
    """
    discarded_titles = await _titles_from_speeches(db, session_id, _clean(message_ids), turn_id)

    if turn_id:
        await forget_checkpoints(db, session_id, [turn_id])
        await db.execute(delete(SpeechDraftModel).where(
            SpeechDraftModel.turn_id == turn_id,
            SpeechDraftModel.session_id == session_id,
        ))
        # 해당 턴의 결정 장부 개정 이력도 함께 삭제합니다 (ADR-051). 장부 본문은 턴 종료 시에만 세션에 저장되므로
        # 삭제된 쟁점 번호를 참조하는 본문이 남지 않으며, 해당 번호는 향후 재사용될 수 있습니다.
        await db.execute(delete(LedgerRevisionModel).where(
            LedgerRevisionModel.turn_id == turn_id,
            LedgerRevisionModel.session_id == session_id,
        ))
        await db.execute(delete(ToolCallRecordModel).where(
            ToolCallRecordModel.turn_id == turn_id,
            ToolCallRecordModel.session_id == session_id,
        ))
        await db.execute(delete(SpeechCommentModel).where(SpeechCommentModel.message_id.in_(
            select(MessageModel.id).where(MessageModel.turn_id == turn_id, MessageModel.session_id == session_id)
        )))
        await db.execute(delete(MessageModel).where(
            MessageModel.turn_id == turn_id,
            MessageModel.session_id == session_id,
        ))
        await db.execute(delete(TurnModel).where(
            TurnModel.id == turn_id,
            TurnModel.session_id == session_id,
        ))

    ids = _clean(message_ids)
    if ids:
        await db.execute(
            delete(ToolCallRecordModel).where(ToolCallRecordModel.message_id.in_(ids))
        )
        await db.execute(delete(SpeechCommentModel).where(SpeechCommentModel.message_id.in_(ids)))
        await db.execute(
            delete(MessageModel).where(
                MessageModel.id.in_(ids),
                MessageModel.session_id == session_id,
            )
        )

    art_ids = _clean(artifact_ids)
    if art_ids:
        await db.execute(
            delete(ArtifactModel).where(
                ArtifactModel.id.in_(art_ids),
                ArtifactModel.session_id == session_id,
            )
        )

    remaining = await db.scalar(
        select(func.count())
        .select_from(MessageModel)
        .where(MessageModel.session_id == session_id)
    )
    started_over = not remaining

    if started_over:
        session = await db.get(SessionModel, session_id)
        if session is not None and session.personas_locked:
            session.personas_locked = False

    if discarded_titles:
        speeches_left = await db.scalar(
            select(func.count()).select_from(MessageModel).where(*_official_speeches(session_id))
        )
        session = await db.get(SessionModel, session_id)
        if not speeches_left and session is not None and session.title in discarded_titles:
            session.title = DEFAULT_SESSION_TITLE

    await db.commit()
    logger.info(
        f"Discarded a turn from session {session_id}: "
        f"{len(ids)} message(s), {len(art_ids)} artifact(s)"
        + (" — the conversation is back to 'not started'" if started_over else "")
    )
    return started_over


# ---------------------------------------------------------------------------
# 세션 이어받기
# ---------------------------------------------------------------------------


def _trim(text: str, limit: int = HANDOFF_SYNTHESIS_LIMIT) -> str:
    """앞부분만 남깁니다. 최종 합성은 결론이 앞에, 부록이 뒤에 옵니다."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n\n... (이전 결론이 길어 {len(text) - limit:,}자를 줄였습니다. 전문은 원본 대화에 있습니다.)"


def build_handoff_note(
    *,
    source_title: str,
    synthesis: str,
    artifact_titles: Sequence[str],
    workspace: str,
    memory_carried: bool,
    message_count: int,
) -> str:
    """새 대화 세션의 첫 발언으로 주입될 세션 인수인계 메모를 생성합니다.

    이전 세션으로부터 전달된 자산과 누락된 항목을 정확히 명시합니다.
    전달 상태를 명확히 고지하지 않으면 에이전트가 존재하지 않는 지식 그래프를 조회하여
    환각(Hallucination)을 생성할 위험이 있습니다.
    """
    lines = [
        "## 이전 세션 인수인계",
        "",
        f"- 원본 대화: **{source_title or '제목 없음'}** (발언 {message_count}건)",
        f"- 작업 공간: `{workspace or '기본값'}` — 이전 세션이 만든 파일과 git 기록이 그대로 있습니다.",
    ]
    if memory_carried:
        lines.append(
            "- 지식 그래프: **이어받았습니다.** `memory` 도구로 이전 세션이 기록한 "
            "사실을 그대로 조회할 수 있습니다."
        )
    else:
        lines.append(
            "- 지식 그래프: 이어받지 못했습니다 (이전 세션이 아무것도 기록하지 않았거나 "
            "memory 서버가 꺼져 있습니다). 없는 기억을 있다고 가정하지 마세요."
        )
    if artifact_titles:
        lines.append("- 이전 산출물: " + ", ".join(f"`{t}`" for t in artifact_titles))

    lines += ["", "### 이전 세션의 최종 결론", ""]
    lines.append(_trim(synthesis) if synthesis.strip() else "(최종 합성까지 가지 못한 대화입니다.)")
    lines += [
        "",
        "---",
        "",
        "위 결론은 **이미 합의된 것**입니다. 처음부터 다시 논쟁하지 말고 그 위에서 이어가세요. "
        "확인이 필요한 것은 기억에 의존하지 말고 `filesystem`·`git` 도구로 작업 공간을 직접 보고, "
        "`memory` 도구로 이어받은 지식 그래프를 조회하세요. 본 인수인계 요약에 포함되지 않은 세부 사항은 해당 저장소에 기록되어 있습니다.",
    ]
    return "\n".join(lines)


# 발언 번호 인용 태그 (`[S14]`, ADR-052). 새 세션으로 대화를 이어갈 때는 발언 번호가 1부터 다시 시작하므로 인계되는 장부 본문에서 발언 인용 태그를 제거합니다.
# 쟁점 식별 번호(`[I-3]`)는 유지합니다. 새 세션의 쟁점 색인이 인계된 장부 본문으로부터 번호 체계를 연속하여 계승하기 때문입니다 (ADR-051).
_SPEECH_REF = re.compile(r"\s?\[S\d{1,5}\]")


def strip_speech_refs(text: str) -> str:
    """텍스트 내의 `[S14]` 발언 인용 태그를 모두 제거합니다."""
    return _SPEECH_REF.sub("", text or "")


async def continue_session(
    db,
    source_session_id: str,
    *,
    orchestrator_name: str = "Master Orchestrator",
    orchestrator_role: str = "Moderator & Synthesizer",
) -> Optional[Dict[str, Any]]:
    """이전 대화를 이어받는 새 대화를 만듭니다. 원본을 찾지 못하면 None.

    컨텍스트가 가득 차 에이전트들이 헛돌기 시작할 때 쓰는 길입니다. 새로 만드는
    것은 **컨텍스트뿐**이고, 쌓아 온 것은 전부 따라옵니다.

    물려받는 것:

    * 작업 공간 — 같은 폴더. 파일과 git 기록이 그대로입니다.
    * 지식 그래프 — memory 서버의 대화별 파일을 복사합니다 (`carry_over_memory_graph`).
      경계는 호스트가 정하므로 옮기는 것도 호스트가 합니다.
    * 에이전트 구성 — 참여자, 페르소나 초안, 고정해 둔 `config_snapshot` 까지.
      conf.json 에서 사라진 에이전트도 스냅샷으로 계속 발언합니다.
    * 전략·라운드 수·동시 실행 상한·커스텀 지침·결정 장부.
    * 이전 세션의 최종 결론 — 오케스트레이터의 첫 발언(인수인계 메모)으로 주입됩니다.

    물려받지 않는 것:

    * 발언 기록. 그게 비우려던 것입니다.
    * `personas_locked`. 새 대화는 아직 시작하지 않았으므로 에이전트를 다시
      만질 수 있어야 합니다 — 컨텍스트가 터진 원인이 모델 선택일 수도 있습니다.
    """
    source = await db.get(SessionModel, source_session_id)
    if source is None:
        logger.warning(f"Cannot continue a session that does not exist: {source_session_id}")
        return None

    new_id = str(uuid.uuid4())
    title = (source.title or "Untitled Debate")
    if not title.endswith(HANDOFF_TITLE_SUFFIX):
        title += HANDOFF_TITLE_SUFFIX

    db.add(SessionModel(
        id=new_id,
        title=title,
        strategy=source.strategy,
        max_rounds=source.max_rounds,
        parallel_limit=source.parallel_limit,
        converge_early=source.converge_early,
        token_budget=source.token_budget,
        ask_user=source.ask_user,
        project_instructions=source.project_instructions,
        sub_debates=source.sub_debates,
        sub_debate_rounds=source.sub_debate_rounds,
        active_agents=list(source.active_agents or []),
        known_agents=list(source.known_agents or []),
        custom_instructions=source.custom_instructions or "",
        # 결정 장부는 따라옵니다 — 비우려던 것은 발언 기록이지 합의된 상태가 아닙니다.
        # 반영 지점은 비워 둡니다 (새 대화에는 그 발언이 없습니다). 요약은 옛 발언을
        # 덮는 것이라 따라오지 않습니다.
        decision_ledger=strip_speech_refs(source.decision_ledger or ""),
        workspace_dir=source.workspace_dir or "",
        # 도구 보안 모드는 따라오고, "이 대화에서 허용" 은 따라오지 않습니다. 허락은
        # 그 대화에서 사람이 본 호출에 대한 것이라, 새 대화에서 다시 묻는 편이 맞습니다.
        tool_mode=source.tool_mode or "",
        # 아직 시작하지 않은 대화입니다. 첫 요청이 들어올 때 그 시점의 구성으로
        # 다시 고정되고 다시 잠깁니다.
        personas_locked=False,
    ))

    # 페르소나와 고정해 둔 구성을 초안으로 옮깁니다. 살아 있는 에이전트는 다음
    # 잠금 때 conf.json 의 현재 값으로 다시 고정되고, conf.json 에서 사라진
    # 에이전트만 이 스냅샷으로 계속 발언합니다.
    rows = (await db.execute(
        select(SessionAgentModel).where(SessionAgentModel.session_id == source_session_id)
    )).scalars().all()
    for row in rows:
        db.add(SessionAgentModel(
            id=str(uuid.uuid4()),
            session_id=new_id,
            agent_key=row.agent_key,
            name=row.name,
            role=row.role,
            system_prompt=row.system_prompt,
            config_snapshot=row.config_snapshot,
        ))

    # 이전 세션의 최종 결론 = 마지막 오케스트레이터 발언 (실패로 끝난 것은 제외).
    synthesis = (await db.execute(
        select(MessageModel.content)
        .where(
            MessageModel.session_id == source_session_id,
            MessageModel.msg_type == "orchestrator",
        )
        .order_by(MessageModel.created_at.desc())
        .limit(1)
    )).scalar_one_or_none() or ""

    if not synthesis.strip():
        # 합성 발언이 없는 대화도 있습니다 — 합성 호출이 실패했지만 아티팩트는
        # 뽑힌 경우, 또는 밖에서 가져다 넣은 기록. 최종 보고서는 마크다운
        # 아티팩트로도 남으므로 그쪽을 봅니다. 결론을 못 넘기면 이어받기의
        # 값어치가 절반으로 줄어듭니다.
        synthesis = (await db.execute(
            select(ArtifactModel.content)
            .where(
                ArtifactModel.session_id == source_session_id,
                ArtifactModel.artifact_type == "markdown",
            )
            .order_by(ArtifactModel.created_at.desc())
            .limit(1)
        )).scalar_one_or_none() or ""

    message_count = await db.scalar(
        select(func.count()).select_from(MessageModel)
        .where(MessageModel.session_id == source_session_id)
    ) or 0

    artifact_titles = list((await db.execute(
        select(ArtifactModel.title)
        .where(ArtifactModel.session_id == source_session_id)
        .order_by(ArtifactModel.created_at)
    )).scalars().all())

    # 지식 그래프 마이그레이션 실패 시에도 세션 생성은 지속되어야 합니다. 대신 **이관 실패
    # 사실이 인수인계 메모에 명시**되어야 합니다 — 안내 없이 빈 지식 그래프로 시작할 경우
    # 에이전트가 부재한 컨텍스트를 조회하다 환각(Hallucination)을 생성할 위험이 있습니다.
    try:
        memory_carried = carry_over_memory_graph(
            source_session_id, new_id, source.workspace_dir or ""
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Carrying the knowledge graph over failed: {type(e).__name__}: {e}")
        memory_carried = False

    note = build_handoff_note(
        source_title=source.title or "",
        synthesis=synthesis,
        artifact_titles=artifact_titles,
        workspace=source.workspace_dir or "",
        memory_carried=memory_carried,
        message_count=int(message_count),
    )

    # 오케스트레이터 발언으로 삽입합니다. 사용자 발언이 아니므로 user 역할로
    # 등록할 수 없으며(사이드바 시작 시각 메타데이터 연동), 중재자가 토론의
    # 출발 컨텍스트를 정리하는 것이 인수인계 메모의 목적에 부합합니다.
    # 시스템이 자동 생성하는 정적 메모이므로 소요 시간은 0입니다 (시작 = 종료).
    noted_at = utc_now()
    db.add(MessageModel(
        id=str(uuid.uuid4()),
        session_id=new_id,
        sender_key="orchestrator",
        sender_name=orchestrator_name,
        sender_role=orchestrator_role,
        content=note,
        round_number=0,
        msg_type="orchestrator",
        started_at=noted_at,
        finished_at=noted_at,
    ))

    await db.commit()
    logger.info(
        f"Continued session {source_session_id} as {new_id} "
        f"(workspace={source.workspace_dir or 'default'}, "
        f"memory_graph={'carried' if memory_carried else 'not carried'}, "
        f"{len(rows)} persona row(s))"
    )
    return {
        "session_id": new_id,
        "title": title,
        "memory_carried": memory_carried,
        "workspace": source.workspace_dir or "",
        "source_session_id": source_session_id,
    }


async def load_feed_messages(db: AsyncSession, session_id: str) -> List[Dict[str, Any]]:
    """체험·쉬운 화면이 다시 그릴 이 대화의 발언 목록 (기록 순서). 도구 기록은 싣지 않습니다."""
    rows = (await db.execute(
        select(MessageModel).where(MessageModel.session_id == session_id).order_by(MessageModel.created_at)
    )).scalars().all()
    return [
        {
            "id": m.id, "sender_key": m.sender_key, "sender_name": m.sender_name,
            "sender_role": m.sender_role, "content": m.content, "round_number": m.round_number,
            "msg_type": m.msg_type, "created_at": m.created_at, "started_at": m.started_at,
            "finished_at": m.finished_at, "turn_started_at": m.turn_started_at,
            "graph_node_id": m.graph_node_id, "graph_port": m.graph_port, "turn_meta": m.turn_meta,
            "llm_meta": m.llm_meta,
            "tool_calls": [],
        }
        for m in rows
    ]
