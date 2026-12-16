"""턴 제어 카드의 답을 토론에 전하는 공용 처리 (전문가·체험·쉬운 화면).

세 화면 모두 도구 승인·계획 승인 카드의 답을 러너에 넘기고, 받아들여지지 않으면 카드를 걷고 안내합니다.
틀린 답(범위 오류, 의견 없는 수정 요청 등)이면 카드를 남겨 고칠 수 있게 합니다. 화면마다 다른 것은
안내 문구와 알림 위치뿐이므로, 그 둘만 인자로 받습니다.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from nicegui import ui

from app.common.security import client_is_local


def is_server_pc_viewer(client: Any) -> bool:
    """이 화면이 서버 PC에서 열렸는지. 알 수 없으면 원격으로 간주합니다.

    "항상 허용"·토큰 교체처럼 conf.json 이나 접속 열쇠를 바꾸는 버튼은 서버 PC 앞의 사용자만 씁니다.
    프록시 너머에서 열린 화면을 로컬로 오인하지 않도록 주소만 보지 않고 `client_is_local` 로 판별합니다.
    """
    try:
        return client_is_local(client)
    except Exception:  # noqa: BLE001 - 판별 실패 시 원격으로 간주합니다
        return False


def approver_of(local: bool) -> str:
    """승인 기록에 남길 승인자 이름."""
    return "local" if local else "remote"


def _notify_kwargs(position: Optional[str]) -> Dict[str, Any]:
    return {"position": position} if position else {}


def answer_tool_approval(
    runner: Any, session_id: str, feed: Any, request_id: str, decision: str,
    scope: List[str], reason: str, *, approver: str, stale_message: str, position: Optional[str] = None,
) -> bool:
    """도구 승인 카드의 답을 토론에 전합니다. 받아들여졌으면 True."""
    try:
        accepted = runner.resolve_tool_approval(
            session_id, request_id, decision, scope=scope, reason=reason, approver=approver,
        )
    except ValueError as exc:
        # 범위가 틀렸거나 지금 호출을 덮지 못합니다. 카드는 남겨 고칠 수 있게 합니다.
        ui.notify(str(exc), type="warning", multi_line=True, **_notify_kwargs(position))
        return False
    if not accepted:
        if feed is not None:
            feed.remove_approval(request_id)
        ui.notify(stale_message, type="warning", **_notify_kwargs(position))
    return accepted


def answer_plan_approval(
    runner: Any, session_id: str, feed: Any, request_id: str, decision: str,
    tasks: List[Dict[str, Any]], comment: str, task_comments: Dict[str, str],
    *, approver: str, stale_message: str, position: Optional[str] = None,
) -> bool:
    """계획 승인 카드의 답을 토론에 전합니다 (ADR-028). 받아들여졌으면 True."""
    try:
        accepted = runner.resolve_plan_approval(
            session_id, request_id, decision,
            tasks=tasks, comment=comment, task_comments=task_comments, approver=approver,
        )
    except ValueError as exc:
        # 의견 없는 수정 요청이거나 의견이 적힌 승인입니다. 카드는 남겨 고칠 수 있게 합니다.
        ui.notify(str(exc), type="warning", multi_line=True, **_notify_kwargs(position))
        return False
    if not accepted:
        if feed is not None:
            feed.clear_plan_approval(request_id)
        ui.notify(stale_message, type="warning", **_notify_kwargs(position))
    return accepted


def interject_or_restore(runner: Any, session_id: str, feed: Any, text: str, *, gone_message: str) -> bool:
    """진행 중인 토론에 끼어들기를 전합니다. 토론이 이미 끝났으면 글을 입력창에 되돌립니다."""
    if runner.interject(session_id, text):
        return True
    ui.notify(gone_message, type="warning")
    if feed is not None:
        feed.restore_input(text)
    return False
