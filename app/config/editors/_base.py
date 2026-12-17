"""편집기들이 함께 쓰는 틀: conf.json 을 읽고 고쳐 다시 쓰는 `_editing`, 입력 오류, 이름·값 규칙."""

import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence

from pydantic import ValidationError

from app.config.loader import read_conf_file, reload_config_if_active, write_conf_file
from app.config.schema.root import BARE_KEY_PATTERN
from app.config.schema.tool_security import validate_rule_list
from app.common.errors import UserInputError


# `ui.number`는 입력값과 관계없이 `float`를 반환하므로, 아래 필드들은 정수로 변환하여
# `"max_tokens": 4096.0` 같은 부동소수점 표기가 파일에 남지 않게 합니다.
INT_VALUE_FIELDS = frozenset(
    {
        "max_tokens",
        "max_context_window",
        "num_retries",
        "max_tool_iterations",
        "max_continuations",
        "max_steps",
        "thinking_budget_tokens",
        "debate_priority",
        "port",
    }
)


@dataclass
class _ConfEdit:
    """conf.json 을 고치는 한 번. `data` 는 주석 키까지 그대로인 원문입니다 (`read_conf_file`)."""

    path: Path
    data: Dict[str, Any]
    keep: bool = True

    def discard(self) -> None:
        """바꿀 것이 없었습니다 — 파일을 다시 쓰지 않습니다."""
        self.keep = False


@contextmanager
def _editing(path: Path) -> Iterator[_ConfEdit]:
    """원문을 읽어 블록에 넘기고, 블록이 끝나면 통째로 다시 쓴 뒤(`write_conf_file`) 앱 설정을 다시 읽습니다.

    블록에서 예외가 나거나 `discard()` 를 부르면 파일은 그대로입니다.
    """
    edit = _ConfEdit(path, read_conf_file(path))
    yield edit
    if edit.keep:
        write_conf_file(path, edit.data)
        reload_config_if_active(path)


class ConfigEditError(UserInputError):
    """conf.json 에 쓰지 않았습니다: 고치려는 값이 규칙에 맞지 않습니다. 문구는 화면에 그대로 나갑니다.

    파일에 없는 항목을 고치려 할 때는 `KeyError` 입니다 (`_entry`).
    """


def _require_key(value: str, label: str) -> str:
    name = (value or "").strip()
    if not BARE_KEY_PATTERN.fullmatch(name):
        raise ConfigEditError(
            f"{label} '{value}'은(는) 사용할 수 없습니다. "
            f"영문/숫자/밑줄/하이픈만 사용하고 숫자나 하이픈으로 시작하지 마세요."
        )
    return name


# 스킬 이름 규칙입니다 (스킬 폴더 이름과 일치). 에이전트 설정과 도구 인자에 그대로 전달되므로 간결해야 합니다.
SKILL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def require_skill_name(value: str) -> str:
    name = (value or "").strip()
    if not SKILL_NAME_PATTERN.fullmatch(name):
        raise ConfigEditError(
            f"스킬 이름 '{value}'은 사용할 수 없습니다. 영문, 숫자, 밑줄(_), 하이픈(-)으로 64자 이내로 구성해야 하며 "
            f"영문이나 숫자로 시작해야 합니다."
        )
    return name


def _valid_rules(rules: Sequence[str]) -> List[str]:
    """도구 규칙 목록을 검증합니다. 문법이 틀린 규칙은 사람이 고칠 입력이므로 `ConfigEditError` 로 알립니다.

    `validate_rule_list` 는 스키마 검증기도 쓰므로 Pydantic 이 요구하는 `ValueError` 를 올립니다. 여기서 바꿉니다.
    """
    try:
        return validate_rule_list(rules)
    except ValueError as exc:
        raise ConfigEditError(str(exc)) from exc


def _section(data: Dict[str, Any], name: str) -> Dict[str, Any]:
    """최상위 설정 섹션을 조회하며, 없으면 빈 딕셔너리를 생성해 반환합니다."""
    node = data.get(name)
    if not isinstance(node, dict):
        node = {}
        data[name] = node
    return node


def _entry(data: Dict[str, Any], section: str, key: str, path: Path) -> Dict[str, Any]:
    """`section.key` 설정 블록을 반환하며, 존재하지 않으면 `KeyError`를 발생시킵니다."""
    node = data.get(section)
    entry = node.get(key) if isinstance(node, dict) else None
    if not isinstance(entry, dict):
        raise KeyError(f"{path.name}에 {section}.{key} 항목이 없습니다.")
    return entry


@contextmanager
def _editing_agent(agent_key: str, config_path: str | Path) -> Iterator[Dict[str, Any]]:
    """`agents.<key>` 블록 하나를 고칩니다. 키 모양이 틀리면 ConfigEditError, 파일에 없으면 KeyError.

    블록이 끝나면 파일을 다시 씁니다 (`_editing`).
    """
    key = _require_key(agent_key, "에이전트 키")
    path = Path(config_path)
    with _editing(path) as edit:
        yield _entry(edit.data, "agents", key, path)


def _set_or_drop(block: Dict[str, Any], field: str, value: Any) -> None:
    """값이 있으면 적고, 비었으면 필드를 지워 상속·기본값으로 되돌립니다."""
    if value:
        block[field] = value
    else:
        block.pop(field, None)


def _number(value: Any, what: str) -> float:
    """화면에서 온 숫자 입력. 숫자가 아니면 `ConfigEditError` (`float()` 의 `ValueError` 는 버그와 구분되지 않습니다)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ConfigEditError(f"{what}는 숫자여야 합니다: {value!r}") from None


def _where_and_why(exc: ValidationError) -> str:
    """`(위치): 이유` — 첫 검증 오류만. 전체 오류에는 환경변수가 풀린 입력값(API 키 등)이 들어갈 수 있어 빼고 전합니다."""
    error = exc.errors(include_input=False)[0]
    where = ".".join(str(part) for part in error.get("loc", ()))
    return f"({where}): {error.get('msg')}"


def _text_value(value: Any) -> Any:
    """여러 줄 텍스트는 문자열 배열로 직렬화합니다.

    JSON 문자열 내의 개행 이스케이프(`\\n`)는 가독성이 떨어지므로 줄 단위 배열로 저장하여
    편집기에서 읽기 쉽게 하고, 로드 시 `join_text_lines`로 다시 결합합니다.
    """
    text = str(value if value is not None else "").strip()
    return text.split("\n") if "\n" in text else text


def _scalar_value(field: str, value: Any) -> Any:
    """설정 파일에 기록할 값으로 정규화합니다."""
    # `bool`은 `int`의 하위 타입이므로 먼저 검사합니다.
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return int(value) if field in INT_VALUE_FIELDS else value
    if isinstance(value, str):
        return _text_value(value)
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    raise ConfigEditError(f"설정 파일에 기록할 수 없는 값입니다: {value!r}")


def _same_value(a: Any, b: Any) -> bool:
    """화면 입력값과 기본값이 동일한지 비교합니다(폼 입력은 숫자도 문자열로 전달될 수 있음)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) is bool(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    return str(a).strip() == str(b).strip()


def _reject_unknown(fields: Iterable[str], allowed: Sequence[str], message: str) -> None:
    """`allowed` 에 없는 항목이 있으면 `message: 항목, 항목` (이름순) 으로 거절합니다."""
    unknown = [k for k in fields if k not in allowed]
    if unknown:
        raise ConfigEditError(f"{message}: {', '.join(sorted(unknown))}")


def _known_fields(
    values: Mapping[str, Any],
    order: Sequence[str],
    convert: Optional[Callable[[str, Any], Any]] = None,
) -> Dict[str, Any]:
    """`order` 순서대로, `values` 에 있는 항목만 (`convert` 가 있으면 파일에 쓸 값으로 바꿔서)."""
    return {
        field: convert(field, values[field]) if convert else values[field]
        for field in order
        if field in values
    }
