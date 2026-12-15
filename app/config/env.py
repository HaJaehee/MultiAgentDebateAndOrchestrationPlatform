"""환경 변수 관리: `.env` 로드·재로드, `${VAR}` · `${VAR:-기본값}` · 중첩 치환, 여러 줄 텍스트 결합.

이 모듈을 임포트하는 시점에 `.env`를 읽고 `PYTHON_BIN` 기본값을 설정하며 `WORKSPACE_DIR`을 절대 경로로 고정합니다
(`app.config` 임포트 시 가장 먼저 실행됩니다).
실행 중에 `.env`를 수정한 경우 `reload_dotenv()`로 다시 불러올 수 있습니다 (화면의 `.env 다시 읽기`).
"""

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, MutableMapping, Optional, Set, Tuple, TypeVar

from dotenv import dotenv_values, find_dotenv

from .paths import resolve_workspace_dir

Number = TypeVar("Number", int, float)

WORKSPACE_VAR = "WORKSPACE_DIR"


def _apply_python_bin_default(environ: MutableMapping[str, str]) -> None:
    """Python으로 구동되는 MCP 서버는 기본적으로 **메인 앱과 동일한 인터프리터**로 실행합니다.

    conf.json의 `${PYTHON_BIN:-python}`이 PATH 상의 python으로 해석되면, 앱이 가상환경에서
    실행 중일 때 필수 패키지가 없는 다른 인터프리터를 가리켜 서버 기동에 실패할 수 있습니다.
    사용자가 `PYTHON_BIN`을 직접 지정한 경우에는 그 값을 우선합니다.
    """
    if not environ.get("PYTHON_BIN"):
        environ["PYTHON_BIN"] = sys.executable


def _apply_workspace_default(environ: MutableMapping[str, str]) -> None:
    """작업 공간은 **절대 경로**로 고정합니다 (비어 있으면 `<프로젝트 루트>/workspace`).

    conf.json이 `${WORKSPACE_DIR:-./workspace}`로 상대 경로를 넘기면 받는 쪽이 각자의 cwd로 풉니다.
    filesystem MCP(node)와 sandbox MCP(python)는 서로 다른 프로세스라서, 같은 `./workspace`를 받아도 서로 다른
    폴더를 볼 수 있습니다. 여기서 한 번 절대 경로로 만들어 두면 argv로 가든 env로 가든 같은 곳을 가리킵니다.
    """
    environ[WORKSPACE_VAR] = _workspace_value(environ.get(WORKSPACE_VAR))


def _workspace_value(raw: Optional[str]) -> str:
    return str(resolve_workspace_dir(raw))


def _apply_defaults(environ: MutableMapping[str, str]) -> None:
    _apply_python_bin_default(environ)
    _apply_workspace_default(environ)


@dataclass
class DotenvState:
    """`.env`에서 불러온 변수 목록을 추적하여, 재로드 시 삭제할 변수와 보존할 변수를 구분합니다.

    - `os_owned`: `.env`를 처음 읽기 **전부터** 존재하던 환경 변수입니다. 초기 기동 시와 마찬가지로
      재로드 시에도 덮어쓰지 않습니다 (운영체제·실행 스크립트에서 지정한 값이 `.env`보다 우선합니다).
    - `loaded`: 현재 `.env`를 통해 설정된 변수입니다. `.env`에서 항목을 삭제하면 환경 변수에서도 함께 제거합니다.
    """

    path: str = ""
    os_owned: Set[str] = field(default_factory=set)
    loaded: Set[str] = field(default_factory=set)


@dataclass(frozen=True)
class DotenvReload:
    """`.env` 재로드 결과. 보안상 **변수 이름만** 담으며 실제 값은 화면이나 로그에 노출하지 않습니다."""

    path: str
    found: bool
    added: Tuple[str, ...] = ()
    changed: Tuple[str, ...] = ()
    removed: Tuple[str, ...] = ()

    @property
    def any_change(self) -> bool:
        return bool(self.added or self.changed or self.removed)


def _read_values(path: str) -> Dict[str, str]:
    if not path or not Path(path).is_file():
        return {}
    # 값이 없는 줄(`NAME`만 적힌 줄)은 None으로 파싱됩니다. `load_dotenv`와 동일하게 이러한 항목은 제외합니다.
    values = {k: v for k, v in dotenv_values(path).items() if v is not None}
    # 환경 변수에는 절대 경로로 고정해 두므로, 다시 읽을 때도 같은 모양으로 비교해야 매번 '변경됨'으로 나오지 않습니다.
    if WORKSPACE_VAR in values:
        values[WORKSPACE_VAR] = _workspace_value(values[WORKSPACE_VAR])
    return values


def load_dotenv_into(
    environ: MutableMapping[str, str], path: str, state: Optional[DotenvState] = None,
) -> DotenvState:
    """기동 시 `.env`를 읽어 환경 변수에 반영합니다 (`load_dotenv()`와 동일하게 기존 환경 변수는 덮어쓰지 않음)."""
    state = state if state is not None else DotenvState()
    state.path = path
    state.os_owned = set(environ)
    values = {k: v for k, v in _read_values(path).items() if k not in state.os_owned}
    for name, value in values.items():
        environ[name] = value
    state.loaded = set(values)
    return state


def reload_dotenv(
    environ: Optional[MutableMapping[str, str]] = None, state: Optional[DotenvState] = None,
) -> DotenvReload:
    """실행 중에 수정한 `.env`를 다시 읽어 환경 변수에 반영합니다.

    - 새로 추가된 항목은 등록하고, 변경된 값은 갱신하며, `.env`에서 삭제된 항목은 환경 변수에서도 제거합니다.
    - 앱 기동 전부터 존재하던 변수(운영체제·실행 스크립트 설정값)는 기동 시와 동일하게 보존합니다.
    - `.env` 파일이 삭제된 경우 `.env`에서 불러왔던 변수를 모두 제거합니다.

    conf.json의 `${VAR}` 참조는 설정 로드 시점에 치환되므로, 이 함수만으로는 에이전트 구성에 반영되지 않습니다.
    호출 측에서 이어서 설정을 다시 불러와야 합니다 (`RosterService.reload_env`).
    """
    environ = os.environ if environ is None else environ
    state = _STATE if state is None else state
    path = state.path or find_dotenv(usecwd=True)
    state.path = path
    found = bool(path) and Path(path).is_file()
    values = {k: v for k, v in _read_values(path).items() if k not in state.os_owned}

    added, changed, removed = [], [], []
    for name in sorted(state.loaded - set(values)):
        if name in environ:
            del environ[name]
            removed.append(name)
    for name in sorted(values):
        old = environ.get(name)
        if old is None:
            added.append(name)
        elif old != values[name]:
            changed.append(name)
        environ[name] = values[name]
    state.loaded = set(values)
    _apply_defaults(environ)
    return DotenvReload(path=path or "", found=found,
                        added=tuple(added), changed=tuple(changed), removed=tuple(removed))


# 기동 시 .env 파일이 있으면 불러옵니다. 기존 `load_dotenv()`와 동일하게 상위 디렉터리를 탐색해 경로를 찾고,
# 이후 재로드 시에도 동일한 파일을 읽도록 경로를 기록해 둡니다.
_STATE: DotenvState = load_dotenv_into(os.environ, find_dotenv())
_apply_defaults(os.environ)

ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z0-9_]+)(?::-(.*?))?\}")

VAR_NAME_PATTERN = re.compile(r"[A-Za-z0-9_]+")

def env_number(
    name: str, default: Number, *, parse: Callable[[Any], Number] = float, allow_zero: bool = False,
) -> Number:
    """환경 변수를 수로 읽습니다. 비었거나, 수가 아니거나, 양수(`allow_zero` 면 0 이상)가 아니면 기본값.

    도구 시간 한도·런타임 수 같은 운영 손잡이용입니다. 잘못 적은 값 하나로 앱이 뜨지 않으면 안 되므로
    오류를 내지 않고 기본값으로 돌아갑니다.
    """
    try:
        value = parse(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default
    return value if (value >= 0 if allow_zero else value > 0) else default


def _substitute_env(text: str, overrides: Optional[Mapping[str, str]] = None) -> str:
    """Expands ${VAR} / ${VAR:-default}, where the default may itself contain ${...}.

    `overrides`가 전달되면 `os.environ`보다 우선 참조합니다. 작업 공간 경로처럼
    **런타임마다 달라야 하는** 값을 전역 환경 변수를 변경하지 않고 전달하기 위한
    경로입니다. 전역 환경 변수를 직접 수정하면 마지막에 호출한 런타임이 다른 런타임의 경로를 덮어쓰게 됩니다.
    """
    out: List[str] = []
    i, n = 0, len(text)

    while i < n:
        if text[i] == "$" and i + 1 < n and text[i + 1] == "{":
            depth, j = 1, i + 2
            while j < n and depth:
                if text[j] == "{":
                    depth += 1
                elif text[j] == "}":
                    depth -= 1
                j += 1
            if depth:  # unbalanced braces: emit the remainder verbatim
                out.append(text[i:])
                return "".join(out)

            expr = text[i + 2 : j - 1]
            var_name, sep, default_expr = expr.partition(":-")
            var_name = var_name.strip()
            if VAR_NAME_PATTERN.fullmatch(var_name):
                if overrides is not None and var_name in overrides:
                    resolved = overrides[var_name]
                else:
                    resolved = os.environ.get(var_name, "")
                if not resolved and sep:
                    resolved = _substitute_env(default_expr, overrides)
                out.append(resolved)
            else:
                out.append(text[i:j])
            i = j
        else:
            out.append(text[i])
            i += 1

    return "".join(out)

def join_text_lines(value: Any) -> Any:
    """여러 줄 텍스트를 문자열 배열 형태로도 입력받아 줄바꿈으로 결합합니다.

    JSON 문자열 내부의 줄바꿈 이스케이프(`\\n`)는 가독성이 떨어지므로, 설정 파일에서는
    한 줄씩 배열 항목으로 나누어 작성할 수 있게 하고 파싱 시 하나의 문자열로 합칩니다.

        "system_prompt": ["당신은 오케스트레이터입니다.", "요구사항을 분해하세요."]
    """
    if isinstance(value, (list, tuple)):
        return "\n".join("" if item is None else str(item) for item in value)
    return value

def resolve_env_vars(value: Any, overrides: Optional[Mapping[str, str]] = None) -> Any:
    """Recursively resolves ${VAR_NAME} or ${VAR_NAME:-default} strings using os.environ.

    `overrides`는 `os.environ`보다 우선 적용됩니다 (`_substitute_env` 참고).
    """
    if isinstance(value, str):
        return _substitute_env(value, overrides)
    elif isinstance(value, dict):
        return {k: resolve_env_vars(v, overrides) for k, v in value.items()}
    elif isinstance(value, list):
        return [resolve_env_vars(item, overrides) for item in value]
    return value
