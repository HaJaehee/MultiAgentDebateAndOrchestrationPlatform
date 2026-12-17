"""전문가 화면에서 끝난 턴의 결론 카드가 여는 도구: 그 시점으로 분기, 스킬 초안, 바꾼 파일 보기, 코드 버전 비교.

창 자체(`SkillDraftDialog`, `TurnChangesDialog`)는 `ExpertPage.build` 가 만들고, 여기서는 지금 대화와 이어 줍니다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, List

from nicegui import ui

from app.services.code_versions import CodeVersion
from app.services.session_fork import ForkError
from app.ui.shared.notices import notify_error

if TYPE_CHECKING:
    from app.ui.expert.page import ExpertPage


class TurnTools:
    def __init__(self, page: "ExpertPage") -> None:
        self.page = page

    async def on_draft_skill(self, turn_id: str) -> None:
        await self.page.skill_draft.open(self.page.current_session_id, turn_id)

    async def open_turn_changes(self, turn_id: str) -> None:
        await self.page.turn_changes.open(self.page.current_session_id, turn_id)

    async def load_code_versions(self) -> List[CodeVersion]:
        """산출물 뷰어의 버전 간 Diff 비교 시 참조할 현재 세션의 코드 버전 목록을 비동기 조회합니다."""
        if not self.page.current_session_id:
            return []
        return await self.page.turns.code_versions(self.page.current_session_id)

    async def on_fork_turn(self, turn_id: str) -> None:
        """현재 턴 시점으로 대화 세션을 분기(Fork)하여 생성하고 이동합니다 (`app/services/session_fork.py`)."""
        page = self.page
        source = page.current_session_id
        if not source:
            return
        if page.runner.is_running(source):
            ui.notify("토론이 진행 중입니다. 턴이 완료된 후에 세션을 분기해 주세요.", type="warning", position="bottom-right")
            return
        try:
            result = await page.turns.fork(source, turn_id)
        except ForkError as exc:
            notify_error(exc, position="bottom-right")
            return
        where = (
            "해당 턴 완료 시점의 스냅샷으로 새 작업 공간 디렉터리를 생성했습니다"
            if result.from_snapshot else
            "해당 턴의 스냅샷이 없어 현재 작업 공간 디렉터리를 복사했습니다"
        )
        ui.notify(
            f"'{result.title}' 세션을 분기 생성했습니다 (발언 {result.messages}건). {where}: {result.workspace}. "
            "전략·참여자·모델을 조정한 후 새 요청을 시작할 수 있으며, 사이드바의 비교 버튼을 통해 원본 세션과 나란히 비교할 수 있습니다.",
            type="positive", position="bottom-right", multi_line=True, timeout=10000,
        )
        page.sidebar.current_session_id = result.session_id
        await page.on_session_selected(result.session_id)
        await page.sidebar.refresh_list()
