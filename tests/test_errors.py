"""도메인 예외 분류 체계 및 응답 매핑 검증 (`app/common/errors.py`, wiki/architecture/module-boundaries.md §6.10).

호출부는 구체 예외 대신 상위 분류(`UserInputError` 등)를 포착하므로, 각 예외 클래스가 어느 분류에 속하는지에 따라
UI와 API의 응답 방식이 결정됩니다. 이 테스트에서는 다음 불변식을 검증합니다:
- 각 도메인 예외의 상위 분류 계층과 분류별 응답 속성(알림 유형, HTTP 상태 코드) 매핑
- UI(`notify_error`), REST API(`api._error`), MCP 서버(`mcp_server._error`)의 응답 변환 일관성
- 모든 도메인 예외가 `ValueError`·`RuntimeError`를 다중 상속하지 않음 (`except ValueError`가 코드 버그와 사용자 입력 오류를 함께 포착하는 문제 방지)
"""

import pytest

from app.agents.llm.decision import DecisionHTTPStatusError
from app.agents.draft import SaveRefused
from app.agents.library import LibraryError
from app.agents.llm.types import LLMUnavailableError
from app.agents.personas import PersonasLockedError
from app.agents.skills import SkillError
from app.config import ConfigEditError
from app.common.errors import (
    ConfigError, ExternalServiceError, MadoError, NotFoundError, StateConflictError, UserInputError,
)
from app.mcp.client import MCPToolError
from app.mcp.pool import RuntimeCapacityError, RuntimeWaitAborted
from app.orchestration.graphs.graph import GraphTurnError
from app.orchestration.memory.ledger_edit import LedgerEditError
from app.orchestration.gates.plan_gate import PlanApprovalExpired
from app.orchestration.speaking.speech_comments import SpeechCommentError
from app.orchestration.speaking.speech_retry import SpeechRetryError
from app.services.session_fork import ForkError
from app.trial.templates import TemplateError
from app.workdir.files import WorkspaceDownloadError, WorkspacePathError

CLASSIFIED = [
    (ConfigEditError, UserInputError),
    (LibraryError, UserInputError),
    (SkillError, UserInputError),
    (TemplateError, UserInputError),
    (SaveRefused, UserInputError),
    (LedgerEditError, UserInputError),
    (SpeechCommentError, UserInputError),
    (SpeechRetryError, UserInputError),
    (ForkError, UserInputError),
    (WorkspacePathError, UserInputError),
    (WorkspaceDownloadError, UserInputError),
    (GraphTurnError, UserInputError),
    (NotFoundError, UserInputError),
    (PersonasLockedError, StateConflictError),
    (RuntimeCapacityError, StateConflictError),
    (RuntimeWaitAborted, StateConflictError),
    (LLMUnavailableError, ExternalServiceError),
    (DecisionHTTPStatusError, ExternalServiceError),
    # 시스템 오류가 아니라 LLM에 전달할 도구 실행 관측 결과입니다.
    (MCPToolError, MadoError),
]


@pytest.mark.parametrize("cls, category", CLASSIFIED, ids=[c.__name__ for c, _ in CLASSIFIED])
def test_each_error_sits_in_its_category(cls, category):
    assert issubclass(cls, category)


@pytest.mark.parametrize("cls", [c for c, _ in CLASSIFIED], ids=[c.__name__ for c, _ in CLASSIFIED])
def test_no_error_is_also_a_builtin_value_or_runtime_error(cls):
    assert not issubclass(cls, (ValueError, RuntimeError))


def test_the_categories_do_not_overlap():
    categories = [UserInputError, StateConflictError, ConfigError, ExternalServiceError]
    for a in categories:
        for b in categories:
            assert a is b or not issubclass(a, b)


def test_waiting_ran_out_is_not_an_error():
    """승인 대기 만료는 오류가 아닌 흐름 제어 신호입니다. MadoError로 분류되면 중단된 턴으로 보존되지 않고 실패로 기록됩니다."""
    assert not issubclass(PlanApprovalExpired, MadoError)


def test_the_message_is_what_the_screen_shows():
    assert UserInputError("이름을 적어 주십시오.").user_message == "이름을 적어 주십시오."


# 예외 분류 → (UI 알림 유형, HTTP 상태 코드). 세부 분류에 속하지 않는 MadoError는 서버 측 오류(500)로 처리합니다.
ANSWERS = [
    (UserInputError, "warning", 400),
    (NotFoundError, "warning", 404),
    (StateConflictError, "warning", 409),
    (ConfigError, "negative", 500),
    (ExternalServiceError, "negative", 502),
    (MadoError, "negative", 500),
]


@pytest.mark.parametrize("cls, notice, status", ANSWERS, ids=[c.__name__ for c, _, _ in ANSWERS])
def test_the_category_decides_the_notice_and_the_status(cls, notice, status):
    assert (cls.notice_type, cls.http_status) == (notice, status)


def test_a_class_answers_like_its_category():
    """하위 예외 클래스는 응답 속성을 개별 재정의하지 않으며 상위 분류의 응답 매핑을 그대로 상속합니다."""
    for cls, category in CLASSIFIED:
        if cls is NotFoundError:
            continue
        assert (cls.notice_type, cls.http_status) == (category.notice_type, category.http_status), cls.__name__


def test_the_screen_notice_takes_its_colour_from_the_category(monkeypatch):
    from app.ui.shared import notices

    seen = []
    monkeypatch.setattr(notices.ui, "notify", lambda message, **kw: seen.append((message, kw)))
    notices.notify_error(UserInputError("이름을 적어 주십시오."), position="bottom-right")
    notices.notify_error(ExternalServiceError("모델이 응답하지 않습니다."), prefix="실패: ", multi_line=True)
    notices.notify_error(StateConflictError("잠겼습니다."), message="토론이 이미 시작되었습니다.")
    assert seen == [
        ("이름을 적어 주십시오.", {"type": "warning", "position": "bottom-right"}),
        ("실패: 모델이 응답하지 않습니다.", {"type": "negative", "multi_line": True}),
        ("토론이 이미 시작되었습니다.", {"type": "warning"}),
    ]


def test_the_api_answers_with_the_category_status():
    import json

    from app.services.api import _error

    for cls, _, status in ANSWERS:
        response = _error(cls("오류 메시지"))
        assert response.status_code == status, cls.__name__
        assert json.loads(response.body) == {"error": "오류 메시지"}


def test_the_mcp_tools_answer_with_the_message_and_the_status():
    from app.services.mcp_server import _error

    assert _error(NotFoundError("세션을 찾을 수 없습니다.")) == {"error": "세션을 찾을 수 없습니다.", "http_status": 404}
    assert _error(UserInputError("잘못된 요청입니다."), strategies=["a"]) == {"error": "잘못된 요청입니다.", "http_status": 400, "strategies": ["a"]}
