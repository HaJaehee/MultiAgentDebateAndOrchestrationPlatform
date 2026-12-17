"""MADO 도메인 예외 분류 체계.

예외를 발생 모듈이 아니라 **해결 주체와 인터페이스(UI·API)의 응답 방식**을 기준으로 분류합니다. 호출부는 `ValueError`처럼
코드 버그와 혼재되는 내장 예외 대신 이 분류 계층을 포착합니다. 이를 통해 내부 버그(`int("x")`의 `ValueError` 등)가
사용자 입력 오류처럼 경고 알림으로 가려지지 않도록 합니다.

    MadoError                                                                       화면 알림   API
    ├── UserInputError       사용자가 입력이나 요청을 수정하면 해결됩니다.          warning     400
    │   └── NotFoundError    요청한 대상(대화 세션 등)을 찾을 수 없습니다.          warning     404
    ├── StateConflictError   현재 상태에서는 수행할 수 없습니다 (잠김, 실행 중 등). warning     409
    ├── ConfigError          conf.json·.env 설정을 읽거나 검증하지 못했습니다.      negative    500
    └── ExternalServiceError 외부 시스템(LLM 엔드포인트, 판정 모델)이 실패했습니다. negative    502

세부 분류에 속하지 않고 `MadoError`를 직접 상속한 예외는 기본값(`negative` · `500`)을 따릅니다.

응답 형식은 예외 분류에 따라 결정됩니다. UI 화면은 `app/ui/shared/notices.notify_error`, REST API는 `app/services/api._error`,
MCP 서버는 `app/services/mcp_server._error`에서 예외의 `notice_type`과 `http_status`를 그대로 사용하며, 호출부에서
상태 코드나 알림 유형을 별도로 지정하지 않습니다.

예외 메시지(`str(e)`)는 화면과 API 응답에 그대로 노출되는 한국어 안내 문장이므로 민감 정보를 포함하지 않습니다.

이 모듈은 다른 `app` 내부 모듈을 import하지 않는 최하위 리프 모듈입니다 (`tests/test_layering.py`의 `ROOT_LEAVES`).
규칙: wiki/architecture/module-boundaries.md §5.4. 전환 단계: lectures/05-adr/ADR-069.
"""

from __future__ import annotations

from typing import ClassVar


class MadoError(Exception):
    """MADO가 의도적으로 발생시키는 모든 도메인 예외의 최상위 기반 클래스. 이외의 예외는 코드 버그이거나 외부 라이브러리 예외입니다."""

    #: REST API 및 MCP 응답에 사용할 HTTP 상태 코드.
    http_status: ClassVar[int] = 500
    #: UI 알림 유형 (NiceGUI `ui.notify`의 `type` 값).
    notice_type: ClassVar[str] = "negative"

    @property
    def user_message(self) -> str:
        """UI 알림 및 API 응답에 그대로 노출할 사용자 안내 메시지."""
        return str(self)


class UserInputError(MadoError):
    """사용자가 입력값이나 요청을 수정하여 해결할 수 있는 오류 (유효하지 않은 값, 존재하지 않는 대상, 허용되지 않는 파일 등)."""

    http_status = 400
    notice_type = "warning"


class NotFoundError(UserInputError):
    """요청한 대상을 찾을 수 없는 오류 (대화 세션 등). UI에서는 입력 오류와 동일하게 경고로 알리고, API는 404 상태 코드로 응답합니다."""

    http_status = 404


class StateConflictError(MadoError):
    """요청 형식은 유효하나 현재 시스템·세션 상태와 충돌하여 수행할 수 없는 오류 (세션 잠김, 토론 진행 중, 런타임 슬롯 부족 등)."""

    http_status = 409
    notice_type = "warning"


class ConfigError(MadoError):
    """`conf.json` 또는 `.env` 설정을 읽거나 검증하지 못한 오류. 원인 예외는 `__cause__`에 보존됩니다."""

    http_status = 500
    notice_type = "negative"


class ExternalServiceError(MadoError):
    """외부 시스템 호출에 실패한 오류 (LLM 엔드포인트, 판정 모델 등). 세부 원인 분류와 조치 안내는 `agents.connection.classify`에서 처리합니다."""

    http_status = 502
    notice_type = "negative"
