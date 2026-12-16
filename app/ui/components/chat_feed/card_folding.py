"""사용자가 직접 펼친 발언 카드의 장부와 접기 동작: 카드 하나 펴기·접기, 끝에서 접기, 모두 접기.

펼쳐 둔 카드가 하나라도 있으면 피드는 새 발언을 따라 내려가지 않습니다 — 읽는 중에 화면이 밑으로 끌려가면
읽을 수가 없습니다 (`scroll.ScrollFollow`). 그래서 이 장부의 크기가 자동 스크롤의 판단 재료가 됩니다.
"""

from typing import Any, Callable, Dict

from nicegui import ui

from app.ui.components.chat_feed.card_updates import apply_clamp
from app.ui.components.chat_feed.common import is_clampable
from app.ui.components.chat_feed.rounds import RoundGroups
from app.ui.components.chat_feed.scroll import ScrollFollow


class CardFolding:
    """사용자가 펼친 카드 (message id → 카드 상태 딕셔너리).

    카드 상태까지 보관하는 이유는 "카드 모두 접기" 동작 시 해당 카드를 접어야 하기 때문입니다.
    스트리밍 카드는 펼쳐진 채로 그려지지만 여기 들어오지 않습니다. 그건 사용자가 수동으로 펼친 것이 아닌 기본
    렌더링 상태이며, 이를 포함할 경우 토론 실행 중 자동 스크롤 추적이 영구적으로 비활성화됩니다.
    """

    def __init__(self, *, scroll: ScrollFollow, rounds: RoundGroups, streaming: Callable[[], bool]):
        self.scroll = scroll
        self.rounds = rounds
        # 지금 쓰이는 발언이 있는지. 있을 때만 접은 뒤 곧바로 맨 아래로 내려갑니다.
        self._streaming = streaming
        self.user_expanded: Dict[str, Dict[str, Any]] = {}

    def __len__(self) -> int:
        return len(self.user_expanded)

    def forget(self) -> None:
        """카드가 모두 사라질 때. 남겨 두면 다음 대화가 있지도 않은 카드 때문에 자동 스크롤이 꺼진 채로 시작합니다."""
        self.user_expanded.clear()

    def discard(self, message_id: str) -> None:
        """이 카드를 다시 그리기 시작합니다. 사용자가 펼쳐 둔 것으로 세지 않습니다."""
        self.user_expanded.pop(message_id, None)

    def is_user_expanded(self, message_id: str) -> bool:
        return message_id in self.user_expanded

    def _follow_if_streaming(self) -> None:
        if self.scroll.following and self._streaming():
            self.scroll.scroll_to_bottom()

    def toggle(self, info: Dict[str, Any]) -> None:
        """발언 카드의 확장/축소 토글 핸들러. 사용자 수동 조작에 따라 자동 스크롤 추적 상태가 연동됩니다."""
        collapsed = not info.get("collapsed", False)
        apply_clamp(info, collapsed=collapsed)

        msg_id = info.get("id") or ""
        # 접을 것이 없는 짧은 발언은 세지 않습니다. 펼침 버튼도 달리지 않으므로
        # 여기 올 일이 없지만, 온다면 그건 "읽는 중" 이 아니라 빈 토글입니다.
        if not msg_id or not is_clampable(info.get("content", "")):
            return
        if collapsed:
            self.user_expanded.pop(msg_id, None)
        else:
            self.user_expanded[msg_id] = info

        self.scroll.refresh_buttons()
        # 마지막 펼침을 접었다면 다시 흐름을 따라가겠다는 뜻입니다. 생성 중일
        # 때만 곧바로 내려갑니다 — 멈춰 있는 화면을 임의로 움직이지 않습니다.
        self._follow_if_streaming()

    def collapse_all(self) -> None:
        """사용자가 수동으로 확장한 모든 카드를 일괄 축소합니다 (상태 표시줄의 "카드 모두 접기" 액션).

        생성 중인 카드는 건드리지 않습니다. 펼친 채 그려지는 것이 기본 상태이고, 다 쓰면
        스스로 접힙니다. 펼침 때문에 멈췄던 자동 스크롤은 함께 풀리고, 생성 중이면 하나씩
        접을 때와 같이 맨 아래로 내려갑니다. 직접 움직인 스크롤은 그대로 둡니다.
        """
        for info in list(self.user_expanded.values()):
            apply_clamp(info, collapsed=True)
        self.user_expanded.clear()
        # 사용자가 수동으로 펼친 라운드 묶음도 다시 접습니다. 현재 스트리밍 중인 카드가 포함된 묶음은 열린 상태를 유지합니다.
        self.rounds.fold_user_expanded()
        self.scroll.refresh_buttons()
        self._follow_if_streaming()

    def collapse_from_footer(self, info: Dict[str, Any]) -> None:
        """카드 끝의 접기. 접은 뒤 카드 머리가 화면에 보이게 합니다.

        긴 카드를 끝에서 접으면 줄어든 길이만큼 아래 내용이 올라와, 방금 읽던 카드가
        화면 위로 사라집니다. 다만 이것으로 마지막 펼침이 접혀 피드가 흐름을 다시
        따라가게 됐다면(`toggle` 이 이미 맨 아래로 보냈습니다) 그쪽을 따릅니다.
        """
        if info.get("collapsed"):
            return
        self.toggle(info)
        if self.scroll.following and self._streaming():
            return
        card = info.get("card")
        if card is None or card.is_deleted:
            return
        ui.run_javascript(f"getHtmlElement({card.id})?.scrollIntoView({{block: 'nearest'}})")

    def round_toggled(self, opened: bool) -> None:
        """사용자가 라운드 묶음을 직접 폈거나 접었습니다. 편 묶음은 펼친 카드처럼 자동 스크롤을 멈춥니다."""
        self.scroll.refresh_buttons()
        if not opened:
            self._follow_if_streaming()
