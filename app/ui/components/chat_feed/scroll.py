"""토론 피드 — 스크롤 따라가기: 새 발언을 따라 맨 아래로 내려갈지, 언제 멈추고 어떻게 되돌아갈지.

카드를 그리는 일은 `CardTimeline` 이 하고, 여기는 스크롤 영역과 상태 줄의 두 버튼("카드 모두 접기", "맨 아래로")만
다룹니다. 사람이 펼쳐 둔 카드·묶음이 몇 개인지는 타임라인이 알므로 생성자로 받은 함수로 묻습니다.
"""

from typing import Callable, Optional

from nicegui import ui

from app.ui.components.chat_feed.common import SCROLL_TO_BOTTOM_PX


class ScrollFollow:
    """자동 스크롤 상태. 펼친 카드가 있거나 사람이 스크롤을 움직였으면 따라가지 않습니다."""

    def __init__(self, *, expanded_count: Callable[[], int], alive: Callable[[], bool]):
        # 사람이 직접 펼쳐 둔 카드와 라운드 묶음의 수 (`CardTimeline` 의 두 장부).
        self._expanded_count = expanded_count
        self._alive = alive
        self.area: Optional[ui.scroll_area] = None
        self.collapse_all_button: Optional[ui.button] = None
        self.follow_button: Optional[ui.button] = None
        # 사용자가 뷰포트 스크롤을 수동 조작했는지 여부. 카드를 축소한 후에도 실시간 출력을
        # 거슬러 탐색할 수 있도록 보장합니다 — 카드 상태와 관계없이 휠 스크롤 조작은
        # 사용자의 수동 탐색 의도로 취급합니다.
        self.detached: bool = False
        # 최하단 스크롤 재조정 작업의 예약 여부 및 사용자 명시적 조작에 의한 트리거 여부
        # (`scroll_to_bottom` docstring 참조).
        self.settle_pending: bool = False
        self._settle_forced: bool = False

    @property
    def following(self) -> bool:
        """새 발언을 따라 아래로 내려갈지. 둘 중 하나라도 걸리면 따라가지 않습니다.

        **펼쳐 둔 카드** — 카드를 편 이유는 그것을 읽기 위해서인데, 그동안에도 다른
        에이전트의 글자는 계속 도착합니다. 매 청크마다 맨 아래로 끌려가면 읽던
        자리를 잃습니다.

        **직접 움직인 스크롤** — 카드를 다 접은 뒤에도 지나간 발언을 거슬러 올라가
        볼 수 있어야 합니다. 펼침만 보던 때는 카드를 접는 순간 스크롤이 다시
        묶여서, 출력이 쏟아지는 동안에는 위로 올라갈 방법이 아예 없었습니다.

        둘 다 아니면 볼 것이 흐름뿐이므로 따라갑니다.
        """
        return not self._expanded_count() and not self.detached

    def watch(self, area: ui.scroll_area) -> None:
        """타임라인의 스크롤 영역을 맡습니다. 사용자가 스크롤을 직접 조작하는 즉시 자동 추적을 해제합니다.

        스크롤 위치 변화가 아닌 실제 **마우스 휠 및 터치 제스처 이벤트**를 감지합니다. 위치만으로
        판단할 경우 시스템에 의한 자동 스크롤과 사용자 입력을 분별할 수 없어
        스트리밍 청크마다 추적 상태가 불안정해지는 것을 방지합니다.

        throttle 은 이벤트 수를 줄이려는 것입니다 (휠 한 번에 수십 개가
        옵니다). `leading_events` 가 기본값이라 첫 틱은 그대로 도착하므로
        반응이 늦지 않습니다.
        """
        self.area = area
        for event in ("wheel", "touchmove"):
            area.on(event, self.detach, throttle=0.3)

    def detach(self, _event=None) -> None:
        """휠이나 터치로 스크롤을 움직였거나, 화면이 다른 카드로 옮겨 갔습니다. 방향은 보지 않습니다.

        아래로 굴린 것도 "내가 볼 곳은 내가 정한다" 입니다. 여기서 방향을 따져
        아래쪽만 다시 붙이면, 맨 아래 근처에서 조금씩 굴릴 때마다 붙었다 떨어졌다
        합니다.
        """
        if self.detached:
            return
        self.detached = True
        self.refresh_buttons()

    def reattach(self) -> None:
        """직접 움직인 스크롤을 놓아 줍니다 (펼쳐 둔 카드는 그대로 둡니다). 스크롤은 움직이지 않습니다."""
        self.detached = False
        self.refresh_buttons()

    def follow(self) -> None:
        """맨 아래로 내려가고, 풀 수 있는 만큼 따라가기를 되살립니다 ("맨 아래로" 버튼).

        수동 스크롤 조작 상태를 해제하고 최하단으로 이동합니다. 사용자가 수동으로
        확장한 카드는 상태를 보존합니다. 열람 중이던 내용이 임의 축소되는 사용성 저하를
        방지하기 위함입니다.
        """
        self.reattach()
        self.scroll_to_bottom(force=True)

    def scroll_to_bottom(self, force: bool = False) -> None:
        """스크롤을 최하단으로 이동합니다. `force`는 사용자의 명시적 요청 또는 뷰 강제 리렌더링 시 설정됩니다.

        두 번 부릅니다. 브라우저는 이번 갱신에서 늘어난 내용을 **아직 배치하기
        전에** 스크롤 명령을 실행하므로, 한 번만 부르면 늘 방금 도착한 만큼 뒤에
        섭니다. 청크가 계속 오는 동안에는 그 차이가 카드 하나 높이까지 벌어지고,
        마지막 발언이 끝난 뒤에도 그대로 남아 새 카드가 화면 밖에 있습니다.
        """
        if not force and not self.following:
            return
        if self.area is None or self.area.is_deleted:
            return
        self.area.scroll_to(pixels=SCROLL_TO_BOTTOM_PX)
        # 배치가 끝난 뒤 한 번 더 — 실행은 화면을 만들 때 등록한 타이머(`settle`)가 처리합니다.
        # 여기서 `ui.timer(..., once=True)`를 만들면 **동작하지 않습니다**: 이 코드는
        # 스트리밍 이벤트를 처리하는 백그라운드 태스크에서 호출되고, 거기서 만든
        # 타이머는 조용히 사라집니다. 따라서 예약은 플래그로 남기는 편이 안전합니다.
        self.settle_pending = True
        self._settle_forced = self._settle_forced or force

    def settle(self) -> None:
        """늘어난 내용까지 반영해 스크롤 최하단을 다시 맞춥니다 (UI 타이머가 호출합니다)."""
        if not self.settle_pending:
            return
        forced = self._settle_forced
        self.cancel_settle()
        if not self._alive() or self.area is None or self.area.is_deleted:
            return
        # 지연 타이머 대기 중 사용자가 스크롤을 수동 조작하거나 카드를 조작한 경우 사용자 상태를 보존합니다.
        if not forced and not self.following:
            return
        self.area.scroll_to(pixels=SCROLL_TO_BOTTOM_PX)

    def cancel_settle(self) -> None:
        """예약해 둔 최하단 재조정을 거둡니다."""
        self.settle_pending = False
        self._settle_forced = False

    def show_top(self) -> None:
        """맨 위를 보여 주고 자동 스크롤을 멈춥니다. 예약해 둔 최하단 재조정도 거둡니다."""
        self.cancel_settle()
        self.detach()
        if self.area is not None and not self.area.is_deleted:
            self.area.scroll_to(percent=0)

    def refresh_buttons(self) -> None:
        """자동 스크롤이 멈춰 있다는 사실과 되돌아갈 방법을 함께 보여줍니다.

        말없이 멈추면 "스크롤이 고장 났다"고 오해할 수 있습니다. 멈춘 이유를 문구에
        적는 것도 그래서입니다 — 펼친 카드 때문이라면 접으면 풀리고, 스크롤을
        움직여서라면 이 버튼이 풀어 줍니다. 곁의 "카드 모두 접기"도 같은 수를 보므로
        여기서 함께 맞춥니다.
        """
        expanded = self._expanded_count()
        collapse_all = self.collapse_all_button
        if collapse_all is not None and not collapse_all.is_deleted:
            collapse_all.set_visibility(expanded > 0)
        if self.follow_button is None or self.follow_button.is_deleted:
            return
        self.follow_button.set_visibility(not self.following)
        if expanded:
            self.follow_button.set_text(f"맨 아래로 ({expanded}개 펼침)")
        elif self.detached:
            self.follow_button.set_text("맨 아래로 · 따라가기 재개")
