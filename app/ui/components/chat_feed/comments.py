"""토론 피드 — 발언 카드에 달린 인라인 코멘트 줄 (ADR-036).

카드와 코멘트 칸은 `CardTimeline` 이 만들고, 여기는 칸 안의 코멘트 한 줄(집은 문장, 의견, 전달 상태)을 그리고,
전달되면 그 줄의 표시만 바꾸고, 지우기를 처리합니다.
"""

from typing import Any, Callable, Coroutine, Dict, Iterable, Optional

from nicegui import ui


class CommentRows:
    """그려 둔 코멘트 줄 (코멘트 id → {row, badge, delete})."""

    def __init__(
        self,
        *,
        on_delete: Optional[Callable[[str], Coroutine[None, None, bool]]] = None,
        alive: Callable[[], bool],
    ):
        # 아직 전달되지 않은 코멘트를 지우는 콜백 (코멘트 ID). 삭제했으면 True. 없으면 지우기 버튼이 없습니다.
        self.on_delete = on_delete
        self._alive = alive
        self.rows: Dict[str, Dict[str, Any]] = {}

    def forget(self) -> None:
        """카드를 모두 지울 때 줄도 잊습니다 (줄 자체는 카드와 함께 지워집니다)."""
        self.rows.clear()

    def render(self, comment: Dict[str, Any]) -> None:
        """코멘트 한 줄을 지금 열린 컨테이너(카드의 코멘트 칸)에 그립니다."""
        comment_id = comment.get("id", "")
        delivered = comment.get("status") == "delivered"
        with ui.row().classes(
            "w-full items-start gap-2 px-2 py-1 rounded bg-amber-950/30 border-l-2 border-amber-600 no-wrap"
        ) as row:
            ui.icon("comment", size="xs").classes("text-amber-300 flex-shrink-0 mt-0.5")
            with ui.column().classes("gap-0 min-w-0 flex-grow"):
                if comment.get("quote"):
                    ui.label(comment["quote"]).classes(
                        "text-[12px] italic text-slate-400 truncate w-full"
                    ).tooltip(comment["quote"])
                ui.label(comment.get("comment", "")).classes("text-xs text-slate-200 whitespace-pre-wrap break-words")
            badge = ui.badge("전달됨" if delivered else "전달 대기", color="teal-8" if delivered else "amber-9").props(
                "dense text-[12px]"
            ).classes("flex-shrink-0")
            badge.tooltip(
                "이 에이전트의 발언에 전달했습니다." if delivered
                else "이 에이전트의 다음 발언에 전달됩니다. 이번 턴에 다시 말하지 않으면 다음 턴까지 기다립니다."
            )
            delete_btn = ui.button(
                icon="close", on_click=lambda: self.delete(comment_id),
            ).props("flat dense round size=10px color=slate-4").classes("flex-shrink-0").tooltip("코멘트 지우기")
            delete_btn.set_visibility(not delivered and self.on_delete is not None)
        self.rows[comment_id] = {"row": row, "badge": badge, "delete": delete_btn}

    def mark_delivered(self, comment_ids: Iterable[str], agent_name: str = "") -> None:
        """코멘트가 에이전트의 발언에 실렸습니다. 그 줄의 표시만 바꿉니다."""
        if not self._alive():
            return
        for comment_id in comment_ids:
            row = self.rows.get(comment_id)
            if row is None or row["row"].is_deleted:
                continue
            row["badge"].set_text("전달됨")
            row["badge"].props("color=teal-8")
            row["badge"].tooltip(f"{agent_name}의 발언에 전달했습니다." if agent_name else "에이전트의 발언에 전달했습니다.")
            row["delete"].set_visibility(False)

    async def delete(self, comment_id: str) -> None:
        if self.on_delete is None or not await self.on_delete(comment_id):
            return
        row = self.rows.pop(comment_id, None)
        if row is not None and not row["row"].is_deleted:
            row["row"].delete()
