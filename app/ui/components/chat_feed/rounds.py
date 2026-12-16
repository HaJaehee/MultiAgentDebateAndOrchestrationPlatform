"""토론 피드 — 라운드 묶음 (전문가 피드 전용, docs/feature_ui_upgrade.md P3).

한 라운드(그래프 토론이면 한 단계)의 카드를 접히는 칸 하나에 모읍니다. 묶음 키는 (턴 ID, 라운드 번호)입니다.
카드를 그리고 스크롤을 정하는 일은 `CardTimeline` 이 하고, 여기는 카드를 **어느 칸에** 둘지, 칸의 머리글
("Round 2 · 발언 3 · 도구 1회"), 칸을 언제 접고 펼지만 정합니다. 타임라인의 사정(피드를 따라가는 중인지,
어느 카드가 흐르는 중인지)은 생성자로 받은 함수로 묻습니다.
"""

from typing import Any, Callable, Dict, Optional, Tuple

from nicegui import ui

from app.orchestration.turns import kind_of
from app.ui.components.chat_feed.common import JOIN_ONLY_KINDS, counts_as_speech, round_group_header, round_group_key

GroupKey = Tuple[str, int]


class RoundGroups:
    """라운드 묶음. `enabled` 가 거짓이면 모든 카드를 타임라인 끝에 두고 아무것도 기억하지 않습니다."""

    def __init__(
        self,
        *,
        enabled: bool,
        following: Callable[[], bool],
        is_streaming: Callable[[str], bool],
        scroll_to_bottom: Callable[[], None],
        on_user_toggle: Callable[[bool], None],
    ):
        self.enabled = enabled
        # 새 발언을 따라 내려가는 중인지 (`ScrollFollow.following`). 읽는 중이면 지난 묶음을 접지 않습니다.
        self._following = following
        # 이 발언이 지금 흐르는 중인지. 흐르는 카드가 든 묶음은 접지 않습니다.
        self._is_streaming = is_streaming
        self._scroll_to_bottom = scroll_to_bottom
        # 사람이 묶음을 직접 폈거나(True) 접었습니다(False). 타임라인이 따라가기 표시를 고칩니다.
        self._on_user_toggle = on_user_toggle
        self.groups: Dict[GroupKey, Dict[str, Any]] = {}
        self._card_group: Dict[str, GroupKey] = {}
        # 가장 최근에 열린 라운드 묶음 키. 새로운 라운드의 첫 카드가 도착하면 이전 묶음을 자동으로 접습니다.
        self._latest: Optional[GroupKey] = None
        # 사용자가 수동으로 펼친 라운드 묶음 목록. 개별 카드를 펼쳤을 때와 마찬가지로 자동 스크롤 고정을 해제합니다.
        self.user_expanded: Dict[GroupKey, Dict[str, Any]] = {}
        # 라운드별 결정 장부 상태 변화량 (`ledger_history.round_deltas`). 페이지 레벨에서 전달받아 묶음 헤더에 요약 표시합니다.
        self._summaries: Dict[GroupKey, Dict[str, Any]] = {}

    def forget(self) -> None:
        """카드를 모두 지울 때 묶음도 잊습니다 (칸 자체는 타임라인의 컨테이너와 함께 지워집니다)."""
        self.groups.clear()
        self._card_group.clear()
        self.user_expanded.clear()
        self._latest = None

    def set_summaries(self, summaries: Dict[GroupKey, Dict[str, Any]]) -> None:
        self._summaries = dict(summaries or {})
        for key in self.groups:
            self._refresh_header(key)

    # ------------------------------------------------------------ 카드 놓기

    def container_for(self, msg: Dict[str, Any], end: ui.element, *, live: bool) -> ui.element:
        """이 카드를 놓을 자리. 묶지 않는 카드는 타임라인 끝(`end`), 묶는 카드는 그 묶음의 본문입니다.

        묶음은 그 열쇠의 첫 카드(스트리밍 시작이든 완성된 기록이든)가 올 때 타임라인 끝에 만듭니다. 그래서 묶음과 묶지
        않는 카드가 도착 순서대로 놓이고, 지난 묶음에 늦게 온 카드(라운드가 끝난 뒤 적힌 메모 등)는 그 묶음에 들어갑니다.
        """
        key = round_group_key(msg) if self.enabled else None
        if key is None:
            return end
        group = self.groups.get(key)
        if group is None:
            if kind_of(msg) in JOIN_ONLY_KINDS:
                return end
            group = self._open(key, msg, end, live=live)
        return group["body"]

    def join(self, msg: Dict[str, Any], info: Dict[str, Any]) -> None:
        """생성된 카드를 해당 라운드 묶음의 발언 및 도구 집계에 반영합니다. 속한 묶음이 없으면(비대상 카드 또는 묶음을 생성하지 않는 이벤트) 무시합니다."""
        key = round_group_key(msg) if self.enabled else None
        group = self.groups.get(key) if key else None
        msg_id = info.get("id") or ""
        if group is None or not msg_id:
            return
        group["cards"].add(msg_id)
        self._card_group[msg_id] = key
        self.count(msg_id, msg)

    def count(self, msg_id: str, msg: Dict[str, Any]) -> None:
        """끝난 발언의 발언·도구 수를 그 묶음의 머리글에 다시 셉니다."""
        key = self._card_group.get(msg_id)
        group = self.groups.get(key) if key else None
        if group is None:
            return
        group["speeches"][msg_id] = counts_as_speech(msg)
        group["tools"][msg_id] = len(msg.get("tool_calls") or [])
        self._refresh_header(key)

    # ------------------------------------------------------------ 접고 펴기

    def fold_loaded(self, live_turn_id: Optional[str]) -> None:
        """불러온 화면의 접힘 (끝난 턴은 모두 접고, 진행 중인 턴은 마지막 묶음과 흐르는 카드가 든 묶음만 펼칩니다)."""
        live_last = next((key for key in reversed(list(self.groups)) if key[0] == live_turn_id), None)
        for key, group in self.groups.items():
            self._set_open(group, key == live_last or self._streaming(group))

    def open_around(self, message_id: str) -> None:
        """이 카드가 든 묶음을 폅니다 (다시 실행·검색·인용 링크)."""
        group = self.groups.get(self._card_group.get(message_id))
        if group is not None:
            self._set_open(group, True)

    def open_round(self, turn_id: str, round_number: int) -> Optional[ui.expansion]:
        """그 라운드의 묶음을 펴고 칸을 돌려줍니다. 없으면 None."""
        group = self.groups.get((turn_id, round_number))
        expansion = group.get("expansion") if group else None
        if expansion is None or expansion.is_deleted:
            return None
        self._set_open(group, True)
        return expansion

    def fold_user_expanded(self) -> None:
        """사람이 편 묶음을 다시 접습니다 ("카드 모두 접기"). 흐르는 카드가 든 묶음은 열어 둡니다."""
        for group in list(self.user_expanded.values()):
            if not self._streaming(group):
                self._set_open(group, False)
        self.user_expanded.clear()

    # ------------------------------------------------------------ 안쪽

    def _open(self, key: GroupKey, msg: Dict[str, Any], end: ui.element, *, live: bool) -> Dict[str, Any]:
        """새 묶음을 늘 펼친 채로 만듭니다. 방금 시작한 발언이 접힌 칸 안에서 흐르는 일이 없게 하려는 것입니다.

        실시간이면 직전 묶음을 접습니다. 다만 피드를 따라가는 중이고, 사용자가 그 묶음을 직접 펴지 않았고, 그 안에
        생성 중인 카드가 없을 때만입니다. 읽고 있는 글이 위로 사라지지 않게 하려는 것입니다. 접으면 피드 높이가 크게
        줄어 브라우저가 스크롤을 새 바닥으로 당기지만, `scroll_to_bottom`으로 배치가 끝난 뒤 한 번 더 맞춥니다.
        """
        collapsed_previous = False
        previous = self.groups.get(self._latest) if live and self._latest != key else None
        if (
            previous is not None and self._following() and not previous.get("user_expanded")
            and not self._streaming(previous)
        ):
            self._set_open(previous, False)
            collapsed_previous = True

        word = "Step" if msg.get("graph_node_id") else "Round"
        with end:
            # 펼침 애니메이션은 끕니다 (duration=0). 약 300ms 동안 높이가 바뀌는 사이에 스크롤하면 목표 위치가 아직
            # 없고, 카드 수십 장이 든 묶음의 높이를 프레임마다 바꾸면 스트리밍 중에 배치 계산이 계속 일어납니다.
            expansion = ui.expansion(value=True).props("dense").classes(
                "round-group w-full rounded-xl border border-slate-800 bg-slate-950/30"
            )
            # 문자열 "0"이 아닌 숫자 0으로 전달합니다 (Quasar QExpansionItem의 `duration` 속성은 Number 타입입니다).
            expansion.props["duration"] = 0
            with expansion.add_slot("header"):
                with ui.row().classes("items-center gap-2 flex-nowrap min-w-0 w-full"):
                    header = ui.label("").classes("text-xs font-semibold text-slate-300 truncate min-w-0")
            with expansion:
                body = ui.column().classes("w-full gap-3 px-2 pb-2")
        group: Dict[str, Any] = {
            "key": key, "expansion": expansion, "header": header, "body": body, "word": word,
            "cards": set(), "speeches": {}, "tools": {}, "user_expanded": False, "programmatic": False,
        }
        expansion.on_value_change(lambda e, g=group: self._on_toggled(g, bool(e.value)))
        self.groups[key] = group
        self._latest = key
        self._refresh_header(key)
        if collapsed_previous:
            self._scroll_to_bottom()
        return group

    def _refresh_header(self, key: GroupKey) -> None:
        group = self.groups.get(key)
        header = group.get("header") if group else None
        if header is None or header.is_deleted:
            return
        header.set_text(round_group_header(
            group["word"], key[1], sum(group["speeches"].values()), sum(group["tools"].values()),
            self._summaries.get(key),
        ))

    def _streaming(self, group: Dict[str, Any]) -> bool:
        """현재 스트리밍 생성 중인 카드가 포함된 묶음은 자동으로 접히지 않도록 보호합니다 (이전 라운드 발언 재생성 포함)."""
        return any(self._is_streaming(msg_id) for msg_id in group["cards"])

    def _set_open(self, group: Dict[str, Any], value: bool) -> None:
        """프로그래밍 방식으로 라운드 묶음을 열거나 닫습니다. 사용자 인터랙션에 의한 수동 조작으로 기록되지 않습니다 (`_on_toggled`)."""
        expansion = group.get("expansion")
        if expansion is None or expansion.is_deleted or bool(expansion.value) == value:
            return
        group["programmatic"] = True
        try:
            expansion.set_value(value)
        finally:
            group["programmatic"] = False

    def _on_toggled(self, group: Dict[str, Any], opened: bool) -> None:
        """사용자가 수동으로 라운드 묶음을 열거나 닫았을 때의 핸들러입니다."""
        if group.get("programmatic"):
            return
        key = group["key"]
        group["user_expanded"] = opened
        if opened:
            self.user_expanded[key] = group
        else:
            self.user_expanded.pop(key, None)
        self._on_user_toggle(opened)
