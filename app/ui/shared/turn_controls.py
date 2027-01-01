"""턴 제어의 공용 처리 (전문가·체험·쉬운 화면).

세 화면 모두 같은 순서로 턴을 시작·재개·정지하고, 한도 결정과 승인 카드의 답을 러너에 넘깁니다.
받아들여지지 않은 답은 카드를 걷고 안내하며, 틀린 답(범위 오류, 의견 없는 수정 요청 등)이면 카드를 남겨
고칠 수 있게 합니다. 시작·재개하지 못했으면 피드의 입력 잠금을 풀고 끊긴 턴 안내를 되살립니다.
화면마다 다른 것은 안내 문구와 알림 위치뿐이므로, 그 둘만 인자(`TurnTexts`, `position`)로 받습니다.
시작·재개에 성공한 뒤 화면을 실행에 붙이고(`RunBinding.attach`) 제 상태를 고치는 일은 화면이 합니다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

from nicegui import ui

from app.common.errors import UserInputError
from app.ui.shared.notices import notify_error
from app.common.security import client_is_local
from app.orchestration.turns import UnfinishedTurn
from app.services.turn_records import TurnRecords

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TurnTexts:
    """턴 제어 안내 문구. 화면마다 독자가 달라 문구만 다릅니다."""

    running: str
    """이 대화의 토론이 아직 진행 중이라 새로 시작·재개할 수 없을 때의 알림."""
    start_failed: str
    """시작하지 못했을 때 알림과 상태 줄의 머리말 (뒤에 ``: 사유`` 가 붙습니다)."""
    resume_failed: str
    """끊긴 턴을 다시 시작하지 못했을 때의 머리말."""
    resume_stale: str
    """끊긴 턴이 이미 처리되었을 때의 알림."""
    decision_stale: str
    """한도 결정이 늦어 이미 처리되었을 때의 알림."""
    stop_requested: Optional[str]
    """정지 요청이 받아들여졌을 때의 알림. None 이면 알리지 않습니다 (상태 줄이 대신 보여 줍니다)."""
    no_run: str
    """정지할 토론이 없을 때 상태 줄에 남기는 글."""
    error_badge: str = "오류"
    idle_badge: str = "대기"
    position: Optional[str] = None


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
    except UserInputError as exc:
        # 규칙 범위가 유효하지 않거나 현재 호출을 포괄하지 못하는 경우, 사용자가 수정할 수 있도록 카드를 유지합니다.
        notify_error(exc, position=position, multi_line=True)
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
    except UserInputError as exc:
        # 의견 없는 수정 요청이거나 의견이 포함된 승인인 경우, 사용자가 수정할 수 있도록 카드를 유지합니다.
        notify_error(exc, position=position, multi_line=True)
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


def refuse_while_running(runner: Any, session_id: str, feed: Any, *, texts: TurnTexts) -> bool:
    """이 대화의 토론이 아직 돌고 있으면 알리고 피드의 입력 잠금을 풀고 True 를 돌려줍니다.

    새 턴을 시작하기 전에 화면 쪽 준비(설정 저장 등)를 하는 화면은 그 준비보다 먼저 부릅니다.
    """
    if not runner.is_running(session_id):
        return False
    ui.notify(texts.running, type="warning", **_notify_kwargs(texts.position))
    feed.set_busy(False, texts.running, texts.idle_badge)
    return True


def start_turn(runner: Any, session_id: str, feed: Any, prompt: str, *, texts: TurnTexts, **start_kwargs: Any) -> Any:
    """새 턴을 시작해 그 실행을 돌려줍니다. 시작하지 못했으면 None.

    피드는 보내기를 누를 때 입력을 잠그고 들어옵니다 (`ChatFeed._handle_send`). 그래서 시작하지 못하고
    돌아갈 때는 반드시 잠금을 풉니다. 끊긴 턴이 있었다면 새 턴이 그것을 "버려짐" 으로 적으므로 안내를 걷습니다.
    """
    if refuse_while_running(runner, session_id, feed, texts=texts):
        return None
    feed.set_unfinished_turn(None)
    try:
        return runner.start(session_id, prompt, **start_kwargs)
    except Exception as exc:  # noqa: BLE001 - 입력이 잠긴 채로 남으면 안 됩니다
        logger.error("Could not start a turn in session %s: %s", session_id, exc, exc_info=True)
        feed.set_busy(False, f"{texts.start_failed}: {exc}", texts.error_badge)
        ui.notify(f"{texts.start_failed}: {exc}", type="negative", **_notify_kwargs(texts.position))
        return None


async def resume_turn(
    runner: Any, turns: TurnRecords, session_id: str, feed: Any, turn_id: str, mode: str,
    *, texts: TurnTexts, workspace: Optional[str] = None,
    on_stale: Optional[Callable[[], Awaitable[None]]] = None, **resume_kwargs: Any,
) -> Optional[tuple]:
    """끊긴 턴을 이어 가거나(`continue`) 지금까지의 발언으로 정리합니다(`finish`).

    성공하면 ``(실행, 끊긴 턴 정보)`` 를, 아니면 None 을 돌려줍니다. 턴의 작업 공간이 기록에 없으면
    `workspace` 로 물러섭니다. 이미 처리된 턴이면 `on_stale` 을 부르고(없으면 지금의 끊긴 턴으로 안내 줄을
    고칩니다), 다시 시작하지 못했으면 피드의 잠금을 풀고 안내 줄을 되살립니다.
    """
    pos = _notify_kwargs(texts.position)
    if runner.is_running(session_id):
        ui.notify(texts.running, type="warning", **pos)
        return None
    info: Optional[UnfinishedTurn] = await turns.unfinished(session_id)
    if info is None or info.turn_id != turn_id:
        ui.notify(texts.resume_stale, type="warning", **pos)
        if on_stale is not None:
            await on_stale()
        else:
            feed.set_unfinished_turn(info.to_dict() if info else None)
        return None
    try:
        run = runner.resume(
            session_id, turn_id, mode,
            user_prompt=info.prompt, workspace=info.workspace_dir or workspace, **resume_kwargs,
        )
    except Exception as exc:  # noqa: BLE001 - 시작하지 못한 사유를 그대로 보여 줍니다
        logger.error("Could not resume turn %s: %s", turn_id, exc, exc_info=True)
        feed.set_busy(False, f"{texts.resume_failed}: {exc}", texts.error_badge)
        ui.notify(f"{texts.resume_failed}: {exc}", type="negative", **pos)
        feed.set_unfinished_turn(info.to_dict())
        return None
    return run, info


def request_stop(runner: Any, session_id: Optional[str], feed: Any, *, texts: TurnTexts) -> bool:
    """남은 라운드를 접고 지금까지의 토론으로 마무리하도록 요청합니다. 받아들여졌으면 True.

    정지할 토론이 없으면 피드의 "정지 중" 잠금을 풀어 둡니다.
    """
    if session_id and runner.request_stop(session_id):
        if texts.stop_requested:
            ui.notify(texts.stop_requested, **_notify_kwargs(texts.position))
        return True
    feed.set_busy(False, texts.no_run, texts.idle_badge)
    return False


def answer_user_question(
    runner: Any, session_id: str, request_id: str, answer: str,
    *, approver: str, stale_message: str, position: Optional[str] = None,
) -> bool:
    """에이전트의 확인 질문에 답변을 전합니다. 이미 처리된 경우 안내하고 True(카드 닫기)를 반환합니다."""
    if runner.resolve_user_question(session_id, request_id, answer, approver=approver):
        return True
    ui.notify(stale_message, type="info", **_notify_kwargs(position))
    return True


def answer_decision(
    runner: Any, session_id: Optional[str], feed: Any, extra: int, request_id: str, *, texts: TurnTexts,
) -> bool:
    """한도에 닿은 에이전트에게 확장 여부를 알려 줍니다 (도구 상한·컨텍스트 공통). 받아들여졌으면 True.

    답이 늦어 이미 자동 처리로 넘어갔을 수 있습니다. 그때는 조용히 지나가지 않고 안내 줄을 걷고 알립니다.
    """
    if session_id and runner.resolve_decision(session_id, extra, request_id or None):
        return True
    feed.clear_budget_request(request_id or None)
    ui.notify(texts.decision_stale, type="warning", **_notify_kwargs(texts.position))
    return False
