"""도메인 예외를 UI 알림으로 변환하는 공용 헬퍼 (wiki/architecture/module-boundaries.md §6.10).

알림 유형(색상)은 예외 분류(`MadoError.notice_type`, `app/common/errors.py`)에 따라 자동으로 결정됩니다.
사용자 입력 오류와 상태 충돌은 경고(`warning`), 설정 오류와 외부 시스템 실패는 오류(`negative`) 알림으로 표시되며,
각 화면에서는 표시 위치, 다중 행 여부, 접두 문구만 지정합니다.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from nicegui import ui

from app.common.errors import MadoError


def notify_error(
    exc: MadoError,
    *,
    prefix: str = "",
    message: Optional[str] = None,
    position: Optional[str] = None,
    multi_line: bool = False,
) -> None:
    """도메인 예외를 화면 알림으로 표시합니다. `message`를 지정하면 기본 예외 메시지 대신 사용하며, 알림 유형은 예외 분류를 따릅니다."""
    options: Dict[str, Any] = {"type": exc.notice_type}
    if position:
        options["position"] = position
    if multi_line:
        options["multi_line"] = True
    ui.notify(f"{prefix}{exc.user_message if message is None else message}", **options)
