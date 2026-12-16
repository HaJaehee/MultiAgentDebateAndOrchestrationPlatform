"""대화 목록이 읽고 쓰는 DB (`app.services.session_records`): 지우기, 이름 바꾸기, 내보낼 기록 읽기."""

import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.database.models import (
    ArtifactModel,
    MessageModel,
    SessionAgentModel,
    SessionModel,
    ToolCallRecordModel,
    TurnModel,
)
from app.database.session import get_session_factory, init_db
from app.services.export import build_session_markdown
from app.services.session_records import (
    delete_session,
    latest_session_id,
    load_session_export,
    rename_session,
    sessions_by_recency,
    unfinished_session_ids,
)

DB_URL = "sqlite+aiosqlite:///:memory:"


async def _seed(title: str = "T", updated: datetime = datetime(2026, 1, 1)) -> str:
    """발언·도구 기록·산출물·턴이 하나씩 있는 대화를 넣고 그 id 를 돌려줍니다."""
    await init_db(DB_URL)
    sid = f"rec-{uuid.uuid4().hex[:8]}"
    mid = str(uuid.uuid4())
    async with get_session_factory(DB_URL)() as db:
        db.add(SessionModel(id=sid, title=title, updated_at=updated, created_at=updated))
        db.add(TurnModel(id=str(uuid.uuid4()), session_id=sid, status="interrupted"))
        db.add(MessageModel(
            id=mid, session_id=sid, sender_key="coder", sender_name="Coder",
            content="파일을 읽었습니다.", msg_type="agent", created_at=updated,
        ))
        db.add(ToolCallRecordModel(
            session_id=sid, message_id=mid, agent_key="coder",
            tool_name="filesystem__read_file", arguments={"path": "a.py"}, output="print(1)",
        ))
        db.add(ArtifactModel(session_id=sid, artifact_type="code", title="a.py", content="print(1)", language="python"))
        db.add(SessionAgentModel(session_id=sid, agent_key="coder", name="Coder"))
        await db.commit()
    return sid


async def _count(db, model, sid) -> int:
    column = model.id if model is SessionModel else model.session_id
    return await db.scalar(select(func.count()).select_from(model).where(column == sid))


@pytest.mark.asyncio
async def test_deleting_a_session_removes_its_records_and_leaves_others():
    gone, kept = await _seed("지울 것"), await _seed("남길 것")
    async with get_session_factory(DB_URL)() as db:
        await delete_session(db, gone)
    async with get_session_factory(DB_URL)() as db:
        for model in (SessionModel, MessageModel, ToolCallRecordModel, ArtifactModel, TurnModel, SessionAgentModel):
            assert await _count(db, model, gone) == 0, model.__tablename__
            assert await _count(db, model, kept) == 1, model.__tablename__


def test_deleting_covers_every_table_that_points_at_a_session():
    """SQLite 는 외래키를 검사하지 않아 `ON DELETE CASCADE` 가 동작하지 않습니다. 세션을 가리키는 코어 표를
    새로 만들면 `delete_session` 에도 지우는 줄을 더해야 합니다 (빠뜨리면 지운 대화의 행이 남습니다)."""
    import inspect

    from app.database import models
    from app.services import session_records

    source = inspect.getsource(session_records.delete_session)
    pointing = sorted(
        cls.__name__ for cls in vars(models).values()
        if isinstance(cls, type) and issubclass(cls, models.Base) and cls is not models.Base
        and "session_id" in getattr(getattr(cls, "__table__", None), "c", {})
        and cls.__module__ == models.__name__
    )
    assert pointing, "세션을 가리키는 표를 찾지 못했습니다"
    # 작업 공간 체크포인트는 턴 표를 거쳐 `forget_checkpoints` 가 지웁니다.
    missing = [name for name in pointing if name not in source]
    assert not missing, f"delete_session 이 지우지 않는 표: {missing}"


@pytest.mark.asyncio
async def test_rename_reports_a_missing_session():
    sid = await _seed("옛 이름")
    async with get_session_factory(DB_URL)() as db:
        assert await rename_session(db, sid, "새 이름") is True
        assert await rename_session(db, "no-such-session", "x") is False
    async with get_session_factory(DB_URL)() as db:
        assert (await db.get(SessionModel, sid)).title == "새 이름"


@pytest.mark.asyncio
async def test_list_order_latest_and_unfinished_turns():
    older = await _seed("앞", datetime(2030, 1, 1))
    newer = await _seed("뒤", datetime(2030, 1, 1) + timedelta(days=1))
    async with get_session_factory(DB_URL)() as db:
        ids = [s.id for s in await sessions_by_recency(db)]
        assert ids.index(newer) < ids.index(older)
        assert await latest_session_id(db) == newer
        assert {older, newer} <= await unfinished_session_ids(db)


@pytest.mark.asyncio
async def test_the_export_record_feeds_the_markdown_document():
    sid = await _seed("내보내기")
    async with get_session_factory(DB_URL)() as db:
        record = await load_session_export(db, sid)
        assert await load_session_export(db, "no-such-session") is None

    assert record.session["title"] == "내보내기"
    assert [m["content"] for m in record.messages] == ["파일을 읽었습니다."]
    assert record.messages[0]["tool_calls"][0]["tool_name"] == "filesystem__read_file"
    assert record.tool_calls[0]["security"] == {"decision": "", "risk": "", "rule": "", "approver": ""}
    assert record.artifacts == [{"artifact_type": "code", "title": "a.py", "content": "print(1)", "language": "python"}]
    document = build_session_markdown(record.session, record.messages, record.artifacts, record.tool_calls)
    assert "# 내보내기" in document and "print(1)" in document
