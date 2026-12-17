"""피드에 그릴 발언 목록을 DB 에서 읽습니다.

- `load_feed_messages` — 전문가 화면(`/`)과 발언 모아 보기·파일 변경·휴대폰 창이 같은 카드를 그리도록 한 형식으로
  읽습니다: 도구 기록, 다시 실행한 발언의 지난 버전, 인라인 코멘트까지. 한쪽에만 필드를 더하면 두 창에서 같은 발언이
  다르게 보입니다.
- `load_plain_messages` — 체험·쉬운 화면용. 발언만 싣고 도구 기록은 싣지 않습니다.

진행 중인 턴의 스냅샷을 얹는 일은 화면이 합니다 (`app.ui.feed_messages.merge_live_messages`).
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.message_view import message_fields, tool_security
from app.database.models import MessageModel
from app.orchestration.speaking import speech_comments, speech_retry

# 다시 불러온 대화의 도구 출력은 화면에 이만큼만 싣습니다. 전문은 세션 저장(💾) 파일에 있습니다.
MAX_RELOADED_TOOL_OUTPUT = 4000


def clip_reloaded_output(text: str, limit: int = MAX_RELOADED_TOOL_OUTPUT) -> str:
    """긴 도구 출력을 화면용으로 자릅니다. 자른 사실과 전문의 위치를 함께 알립니다."""
    body = text or ""
    if len(body) <= limit:
        return body
    hidden = len(body) - limit
    return (
        f"{body[:limit]}\n\n"
        f"… {hidden:,}자 생략 — 전문은 세션 저장(💾) 파일에 있습니다."
    )


async def _rows(db: AsyncSession, session_id: str) -> Sequence[MessageModel]:
    return (await db.execute(
        select(MessageModel).where(MessageModel.session_id == session_id).order_by(MessageModel.created_at)
    )).scalars().all()


async def load_feed_messages(db: AsyncSession, session_id: str) -> Tuple[Sequence[MessageModel], List[Dict[str, Any]]]:
    """대화의 발언 DB 행과 카드용 딕셔너리 목록을 기록된 시간 순서대로 반환합니다."""
    rows = await _rows(db, session_id)
    # 다시 실행한 발언의 지난 버전과 인라인 코멘트 (ADR-036).
    revisions = await speech_retry.revisions_with_tools(db, rows)
    for entries in revisions.values():
        for entry in entries:
            for call in entry["tool_calls"]:
                call["output"] = clip_reloaded_output(call["output"])
    comments = await speech_comments.comments_by_message(db, session_id)
    return rows, [_card_message(m, revisions, comments) for m in rows]


async def load_plain_messages(db: AsyncSession, session_id: str) -> List[Dict[str, Any]]:
    """체험·쉬운 화면이 다시 그릴 이 대화의 발언 목록 (기록 순서). 도구 기록은 싣지 않습니다."""
    return [{**message_fields(m), "tool_calls": []} for m in await _rows(db, session_id)]


def _card_message(
    m: MessageModel, revisions: Dict[str, Any], comments: Dict[str, List[Dict[str, Any]]]
) -> Dict[str, Any]:
    return {
        **message_fields(m),
        "revisions": revisions.get(m.id),
        "comments": comments.get(m.id, []),
        "tool_calls": [
            {
                "tool_name": tc.tool_name,
                "arguments": tc.arguments,
                "output": clip_reloaded_output(tc.output),
                "status": tc.status,
                "security": tool_security(tc),
                "file_change": tc.file_change,
            }
            for tc in m.tool_calls
        ] if hasattr(m, "tool_calls") and m.tool_calls else [],
    }
