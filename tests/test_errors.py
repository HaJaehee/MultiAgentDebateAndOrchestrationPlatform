"""예외 분류 (`app/common/errors.py`, wiki/architecture/module-boundaries.md §6.10).

잡는 쪽은 분류(`UserInputError` 등)를 잡습니다. 그래서 각 예외가 어느 분류에 속하는지가 곧 화면·API 의 응답을
정합니다 — 여기서 고정합니다. 그리고 `ValueError`·`RuntimeError` 를 상속하지 않는다는 것도 고정합니다. 다시
상속하면 `except ValueError` 가 버그와 사람이 고칠 오류를 한데 잡는 예전 상태로 돌아갑니다.
"""

import pytest

from app.agents.llm.decision import DecisionHTTPStatusError
from app.agents.draft import SaveRefused
from app.agents.library import LibraryError
from app.agents.llm.types import LLMUnavailableError
from app.agents.personas import PersonasLockedError
from app.agents.skills import SkillError
from app.config import ConfigEditError
from app.common.errors import ConfigError, ExternalServiceError, MadoError, StateConflictError, UserInputError
from app.services.headless import HeadlessError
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
    (PersonasLockedError, StateConflictError),
    (RuntimeCapacityError, StateConflictError),
    (RuntimeWaitAborted, StateConflictError),
    (LLMUnavailableError, ExternalServiceError),
    (DecisionHTTPStatusError, ExternalServiceError),
    # 상태 코드(400·404·409)를 직접 들고 있어 한 분류에 넣지 않습니다.
    (HeadlessError, MadoError),
    # 실패가 아니라 LLM 에게 돌려줄 관찰 결과입니다.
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
    """승인 대기의 끝은 흐름 제어입니다. 오류로 잡히면 끊긴 턴처럼 남지 않고 실패로 기록됩니다."""
    assert not issubclass(PlanApprovalExpired, MadoError)


def test_the_message_is_what_the_screen_shows():
    assert UserInputError("이름을 적어 주십시오.").user_message == "이름을 적어 주십시오."
