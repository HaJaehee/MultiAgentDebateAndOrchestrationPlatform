"""환경 변수: `.env` 읽기·다시 읽기, `${VAR}` · `${VAR:-기본값}` · 중첩 치환, 여러 줄 글 잇기.

이 모듈을 불러오는 순간 `.env` 를 읽고 `PYTHON_BIN` 기본값을 정합니다 (`app.config` 를 부르면 가장 먼저 불립니다).
실행 중에 `.env` 를 고쳤다면 `reload_dotenv()` 로 다시 읽습니다 (화면의 `.env 다시 읽기`).
"""

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, MutableMapping, Optional, Set, Tuple

from dotenv import dotenv_values, find_dotenv


def _apply_python_bin_default(environ: MutableMapping[str, str]) -> None:
    """Python 으로 구동되는 MCP 서버는 기본적으로 **앱과 같은 인터프리터**로 띄웁니다.

    conf.json 의 `${PYTHON_BIN:-python}` 이 PATH 의 python 으로 풀리면, 앱이 가상환경
    에서 돌 때 의존성이 없는 다른 인터프리터를 가리켜 서버가 기동에 실패합니다.
    사용자가 PYTHON_BIN 을 직접 지정했다면 그 값을 존중합니다.
    """
    if not environ.get("PYTHON_BIN"):
        environ["PYTHON_BIN"] = sys.executable


@dataclass
class DotenvState:
    """`.env` 에서 온 변수가 무엇인지 기억합니다. 다시 읽을 때 지울 것과 건드리지 말 것을 가립니다.

    - `os_owned`: `.env` 를 읽기 **전에** 이미 있던 변수. 시작할 때처럼 다시 읽을 때도 덮지 않습니다
      (운영체제·실행 스크립트가 정한 값이 `.env` 보다 우선합니다).
    - `loaded`: 지금 `.env` 에서 온 변수. `.env` 에서 줄을 지우면 환경 변수에서도 지웁니다.
    """

    path: str = ""
    os_owned: Set[str] = field(default_factory=set)
    loaded: Set[str] = field(default_factory=set)


@dataclass(frozen=True)
class DotenvReload:
    """다시 읽은 결과. **변수 이름만** 담습니다 — 값은 화면에도 로그에도 내지 않습니다."""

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
    # 값이 없는 줄(`NAME` 만 적힌 줄)은 None 으로 옵니다. load_dotenv 도 이런 줄은 넣지 않습니다.
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def load_dotenv_into(
    environ: MutableMapping[str, str], path: str, state: Optional[DotenvState] = None,
) -> DotenvState:
    """시작할 때 한 번 `.env` 를 환경 변수에 넣습니다 (`load_dotenv()` 와 같은 규칙: 이미 있는 값은 덮지 않음)."""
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
    """실행 중에 고친 `.env` 를 다시 읽어 환경 변수에 반영합니다.

    - 새로 생긴 줄은 넣고, 바뀐 값은 고치고, `.env` 에서 지운 줄은 환경 변수에서도 지웁니다.
    - 앱을 켜기 전부터 있던 변수(운영체제·실행 스크립트)는 시작할 때처럼 건드리지 않습니다.
    - 파일이 없어졌으면 `.env` 에서 왔던 변수를 모두 지웁니다.

    conf.json 의 `${VAR}` 은 설정을 읽을 때 풀리므로, 이것만으로는 에이전트에 닿지 않습니다.
    부르는 쪽이 이어서 설정을 다시 읽습니다 (`RosterService.reload_env`).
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
    _apply_python_bin_default(environ)
    return DotenvReload(path=path or "", found=found,
                        added=tuple(added), changed=tuple(changed), removed=tuple(removed))


# .env 가 있으면 읽습니다. 경로는 예전 `load_dotenv()` 처럼 이 파일에서 위로 올라가며 찾고,
# 다시 읽을 때 같은 파일을 보도록 기억해 둡니다.
_STATE: DotenvState = load_dotenv_into(os.environ, find_dotenv())
_apply_python_bin_default(os.environ)

ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z0-9_]+)(?::-(.*?))?\}")

VAR_NAME_PATTERN = re.compile(r"[A-Za-z0-9_]+")

def _substitute_env(text: str, overrides: Optional[Mapping[str, str]] = None) -> str:
    """Expands ${VAR} / ${VAR:-default}, where the default may itself contain ${...}.

    `overrides` 가 있으면 `os.environ` 보다 먼저 봅니다. 작업 공간처럼
    **런타임마다 달라야 하는** 값을 전역 환경변수를 건드리지 않고 넘기는
    통로입니다. 전역을 바꾸면 마지막에 부른 쪽이 나머지 전부의 경로를 덮습니다.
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
    """여러 줄 글을 문자열 배열로도 받습니다.

    JSON 문자열 안의 줄바꿈 이스케이프는 사람이 읽기 어렵습니다. 설정 파일에서는
    한 줄을 한 항목으로 적을 수 있게 하고, 여기서 다시 이어 붙입니다.

        "system_prompt": ["당신은 오케스트레이터입니다.", "요구사항을 분해하세요."]
    """
    if isinstance(value, (list, tuple)):
        return "\n".join("" if item is None else str(item) for item in value)
    return value

def resolve_env_vars(value: Any, overrides: Optional[Mapping[str, str]] = None) -> Any:
    """Recursively resolves ${VAR_NAME} or ${VAR_NAME:-default} strings using os.environ.

    `overrides` 는 `os.environ` 보다 우선합니다 (`_substitute_env` 참고).
    """
    if isinstance(value, str):
        return _substitute_env(value, overrides)
    elif isinstance(value, dict):
        return {k: resolve_env_vars(v, overrides) for k, v in value.items()}
    elif isinstance(value, list):
        return [resolve_env_vars(item, overrides) for item in value]
    return value
