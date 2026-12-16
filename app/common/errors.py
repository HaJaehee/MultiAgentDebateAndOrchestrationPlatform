"""MADO 의 예외 분류.

예외를 모듈별이 아니라 **누가 고치고, 화면·API 가 어떻게 응답하는지**로 나눕니다. 잡는 쪽은 `ValueError` 처럼
버그와 섞이는 내장 예외 대신 이 분류를 잡습니다 — 그래야 코드 버그(`int("x")` 의 `ValueError` 등)가 사람이 고칠
입력 오류처럼 노란 알림으로 묻히지 않습니다.

    MadoError
    ├── UserInputError       사람이 입력·요청을 고치면 됩니다. 화면: 경고 알림 / API: 400
    ├── StateConflictError   지금 상태에서는 할 수 없습니다 (잠김, 실행 중, 자리 없음). 화면: 알림 / API: 409
    ├── ConfigError          conf.json·.env 를 읽거나 검증하지 못했습니다. 화면은 죽지 않고 설정을 고치라고 안내합니다.
    └── ExternalServiceError 밖의 시스템(LLM 엔드포인트, 판정 모델)이 실패했습니다.

메시지(`str(e)`)는 화면에 그대로 나가는 한국어 문장입니다. 비밀값을 넣지 않습니다.

이 모듈은 다른 `app` 모듈을 import 하지 않습니다 (가장 아래 계층, `tests/test_layering.py` 의 `ROOT_LEAVES`).
설계와 이행 단계: wiki/architecture/module-boundaries.md §6.10.
"""

from __future__ import annotations


class MadoError(Exception):
    """MADO 가 뜻을 가지고 올리는 예외의 뿌리. 이것이 아닌 예외는 버그이거나 바깥 라이브러리의 것입니다."""

    @property
    def user_message(self) -> str:
        """화면·API 응답에 그대로 내보낼 문장."""
        return str(self)


class UserInputError(MadoError):
    """사람이 입력이나 요청을 고치면 되는 오류 (잘못된 값, 없는 대상, 받아들일 수 없는 파일 등)."""


class StateConflictError(MadoError):
    """요청 자체는 맞지만 지금 상태에서는 할 수 없습니다 (대화가 잠김, 토론 실행 중, 런타임 자리 없음)."""


class ConfigError(MadoError):
    """conf.json·.env 를 읽거나 검증하지 못했습니다. 원래 예외는 `__cause__` 에 있습니다."""


class ExternalServiceError(MadoError):
    """밖의 시스템이 실패했습니다 (LLM 엔드포인트, 판정 모델). 사람이 할 일은 `agents.connection.classify` 가 나눕니다."""
