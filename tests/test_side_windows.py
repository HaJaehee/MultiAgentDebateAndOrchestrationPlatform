"""읽기 전용 곁창 세 개를 실제로 그려 봅니다: 발언 모아 보기(`/focus`), 파일 변경 내역(`/changes`),
휴대폰 대화 화면(`/mobile/{id}`).

세 창은 같은 골격을 씁니다 (`app/ui/side_window.py`): 대화를 못 찾으면 안내만 그리고, 진행 중인 턴이
없으면 대기 문구를 띄우며, 상태 이벤트를 상단 상태 줄에 옮깁니다. 기록된 발언은 타임라인에 그립니다.
"""

from __future__ import annotations

import uuid
from typing import List

import pytest
import pytest_asyncio
from nicegui import ui

from app.database.models import MessageModel, SessionModel
from app.database.session import get_session_factory, init_db
from app.common.events import EventType
from app.ui.changes.page import ChangesPage
from app.ui.focus.page import FocusPage
from app.ui.mobile.page import MobileSessionPage

pytestmark = pytest.mark.asyncio

NOT_FOUND = "해당 대화를 찾을 수 없습니다. 삭제되었거나 잘못된 주소입니다."


def _cards(page) -> int:
    return len(page.timeline._cards_by_id)  # noqa: SLF001 - 그려진 발언 카드 수


def _texts(client) -> List[str]:
    return [e.text for e in client.elements.values() if isinstance(e, (ui.label, ui.badge)) and e.text]


@pytest_asyncio.fixture
async def session_id() -> str:
    await init_db("sqlite+aiosqlite:///:memory:")
    sid = f"side-{uuid.uuid4().hex[:8]}"
    async with get_session_factory()() as db:
        db.add(SessionModel(id=sid, title="곁창 시험 대화"))
        db.add(MessageModel(
            session_id=sid, sender_key="user", sender_name="사용자", content="정리해 주세요", msg_type="user",
        ))
        db.add(MessageModel(
            session_id=sid, sender_key="coder", sender_name="Coder", content="코더의 첫 발언입니다",
            round_number=1, msg_type="agent",
        ))
        await db.commit()
    return sid


@pytest.mark.parametrize("make", [
    lambda: FocusPage("no-such-session", ["coder"]),
    lambda: ChangesPage("no-such-session", []),
    lambda: MobileSessionPage("no-such-session"),
])
async def test_a_missing_conversation_only_says_so(ui_page, session_id, make):
    with ui_page:
        await make().build()
    assert NOT_FOUND in _texts(ui_page)


async def test_focus_window_draws_the_chosen_speaker_and_follows_status(ui_page, session_id):
    with ui_page:
        page = FocusPage(session_id, ["coder"])
        await page.build()
        texts = _texts(ui_page)
        assert "곁창 시험 대화" in texts
        assert "대기 중 · 메인 화면에서 다음 턴이 시작되면 이어서 표시합니다" in texts
        assert _cards(page) == 2, "요청 함께 보기가 기본으로 켜져 있습니다"

        await page.apply({"type": EventType.STATUS_CHANGED, "speaker": "Critic", "round": 2})
        assert page.status.label.text == "Critic 발언 중" and page.status.badge.text == "Round 2"
        await page.apply({"type": EventType.ROUND_STARTED, "round": 3, "max_rounds": 4})
        assert page.status.label.text == "Round 3/4 토론 진행 중" and page.status.badge.text == "Round 3/4"


async def test_changes_window_waits_with_an_empty_list(ui_page, session_id):
    with ui_page:
        page = ChangesPage(session_id, [])
        await page.build()
        texts = _texts(ui_page)
        assert "대기 중 · 메인 화면에서 다음 턴이 시작되면 이어서 표시합니다" in texts
        assert "쓰기 0건" in texts

        await page.apply({"type": EventType.STATUS_CHANGED, "status": "synthesizing"})
        assert page.status.label.text == "결론 합성 중"


async def test_mobile_page_draws_the_feed_and_follows_status(ui_page, session_id):
    with ui_page:
        page = MobileSessionPage(session_id)
        await page.build()
        texts = _texts(ui_page)
        assert "곁창 시험 대화" in texts
        assert "대기 중 · PC 에서 다음 턴이 시작되면 이어서 보여 줍니다" in texts
        assert _cards(page) == 2

        await page.apply({"type": EventType.ROUND_STARTED, "round": 1, "max_rounds": 3})
        assert page.status.label.text == "Round 1/3 토론 진행 중" and page.status.badge.text == "Round 1/3"
        await page.apply({"type": EventType.MESSAGE_ADDED, "message": {
            "id": "m-new", "sender_key": "critic", "sender_name": "Critic", "content": "비판합니다",
            "msg_type": "agent", "round_number": 1,
        }})
        assert _cards(page) == 3
