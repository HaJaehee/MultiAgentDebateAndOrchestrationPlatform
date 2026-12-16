"""화면에서 변경한 구성을 conf.json에 반영하는 편집기: 에이전트 추가·삭제·활성화·순서·진영·도구·스킬, MCP 서버, 도구 보안 규칙.

디스크에 기록하기 **전에** 입력값과 스키마를 검증하므로 잘못된 입력으로 인해 불완전한 파일이 남지 않습니다.
주석 키(`//`)와 환경 변수 참조(`${VAR}`)는 원형 그대로 보존합니다.
"""

import copy
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

from pydantic import ValidationError

from app.config.env import resolve_env_vars
from app.config.loader import (
    get_config,
    is_comment_key,
    read_conf_file,
    reload_config_if_active,
    strip_comment_keys,
    write_conf_file,
)
from app.config.paths import DEFAULT_CONFIG_PATH
from app.config.schema import (
    BARE_KEY_PATTERN,
    DEBATE_PRIORITY_STEP,
    DEBATE_STANCES,
    check_decision_backend,
    DEFAULT_DECISION_THRESHOLD,
    DEFAULT_DECISION_TIMEOUT,
    INPUT_MODALITIES,
    DEFAULT_PEER_TOOL_ITERATIONS,
    DEFAULT_TOOL_DENY_RULES,
    ORCHESTRATOR_KEY,
    RESERVED_SERVER_NAMES,
    TOOL_ITERATION_CEILING,
    AgentConfig,
    DecisionLLMConfig,
    LLMConfig,
    RootConfig,
    is_blank,
    validate_rule_list,
)
from app.errors import UserInputError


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

def update_agent_persona_in_conf_file(
    agent_key: str,
    name: str,
    role: str,
    system_prompt: str,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`agents.<agent_key>`의 `name` / `role` / `system_prompt`를 갱신합니다.

    파일에 없는 에이전트이면 새 블록을 생성합니다(세션 전용 에이전트를 전역 설정에 저장하는 경로).
    """
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path.resolve()}")

    with _editing(path) as edit:
        data = edit.data
        agents = _section(data, "agents")

        agent = agents.get(agent_key)
        if not isinstance(agent, dict):
            agent = {}
            agents[agent_key] = agent

        agent["name"] = (name or "").strip()
        agent["role"] = (role or "").strip()
        agent["system_prompt"] = _text_value(system_prompt)

def update_agent_appearance_in_conf_file(
    agent_key: str,
    card_color: Optional[str],
    icon: Optional[str],
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`agents.<agent_key>`의 `card_color` / `icon`을 갱신합니다.

    빈 값을 전달하면 해당 필드를 삭제하여 에이전트 키 기반의 기본 외형(`style_for_agent`)으로 되돌립니다.
    파일에 존재하지 않는 에이전트는 새로 생성하지 않습니다(이름과 역할이 없는 빈 항목이 남지 않도록 함).
    """
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path.resolve()}")

    with _editing(path) as edit:
        data = edit.data
        agents = _section(data, "agents")

        agent = agents.get(agent_key)
        if not isinstance(agent, dict):
            raise KeyError(f"{path.name}에 agents.{agent_key} 항목이 없습니다.")

        for field, value in (("card_color", card_color), ("icon", icon)):
            text = (value or "").strip()
            if text:
                agent[field] = text
            else:
                agent.pop(field, None)
                # 이전 별칭 키(`color` / `avatar`)로 저장된 값도 함께 제거하여 기본값 복귀가 정상 적용되게 합니다.
                agent.pop({"card_color": "color", "icon": "avatar"}[field], None)

def set_mcp_server_enabled_in_conf_file(
    server_name: str,
    enabled: bool,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`mcp_servers.<name>.enabled` 값을 변경합니다."""
    name = _require_key(server_name, "MCP 서버 이름")
    path = Path(config_path)

    with _editing(path) as edit:
        data = edit.data
        server = _entry(data, "mcp_servers", name, path)
        server["enabled"] = bool(enabled)

def add_mcp_server_to_conf_file(
    server_name: str,
    command: str = "",
    args: Optional[List[str]] = None,
    env: Optional[Dict[str, str]] = None,
    enabled: bool = True,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
    *,
    url: str = "",
    headers: Optional[Dict[str, str]] = None,
    transport: str = "auto",
) -> None:
    """`mcp_servers`에 새 서버(로컬 프로세스 또는 원격 주소)를 추가합니다.

    `command`와 `url` 중 하나만 허용하며, 스키마 검증과 동일한 규칙을 적용합니다.
    """
    name = _require_key(server_name, "MCP 서버 이름")
    if name in RESERVED_SERVER_NAMES:
        raise ConfigEditError(
            f"'{name}'은(는) {RESERVED_SERVER_NAMES[name]}으로 예약되어 있으므로 "
            f"MCP 서버 이름으로 사용할 수 없습니다."
        )
    path = Path(config_path)

    command = (command or "").strip()
    url = (url or "").strip()
    if command and url:
        raise ConfigEditError("실행 명령(command)과 주소(url)는 함께 지정할 수 없습니다.")
    if not command and not url:
        raise ConfigEditError("실행 명령(command) 또는 주소(url) 중 하나는 있어야 합니다.")
    if url and not url.lower().startswith(("http://", "https://")):
        raise ConfigEditError("원격 서버 주소는 http:// 또는 https://로 시작해야 합니다.")

    args = [a for a in (args or []) if a.strip() != ""]
    env = env or {}
    for key in env:
        if not BARE_KEY_PATTERN.fullmatch(key):
            raise ConfigEditError(f"환경변수 이름 '{key}'은(는) 사용할 수 없습니다.")
    headers = headers or {}
    for key in headers:
        if not key.strip() or any(c in key for c in " \t\r\n:"):
            raise ConfigEditError(f"HTTP 헤더 이름 '{key}'은(는) 사용할 수 없습니다.")

    with _editing(path) as edit:
        data = edit.data
        servers = _section(data, "mcp_servers")
        if name in servers:
            raise ConfigEditError(f"'{name}' 서버가 이미 {path.name}에 있습니다.")

        block: Dict[str, Any] = {}
        if url:
            block["url"] = url
            if headers:
                block["headers"] = dict(headers)
            if transport and transport != "auto":
                block["transport"] = transport
        else:
            block["command"] = command
            block["args"] = list(args)
            if env:
                block["env"] = dict(env)
        block["enabled"] = bool(enabled)
        servers[name] = block

def remove_mcp_server_from_conf_file(
    server_name: str,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`mcp_servers.<name>` 항목을 삭제합니다.

    상단의 `//` 주석 키는 유지합니다. 사용자가 작성한 설명을 보존해야 동일한 서버를 다시 추가할 때
    참고할 수 있기 때문입니다.
    """
    name = _require_key(server_name, "MCP 서버 이름")
    path = Path(config_path)

    with _editing(path) as edit:
        data = edit.data
        _entry(data, "mcp_servers", name, path)   # 없으면 KeyError
        del data["mcp_servers"][name]

def add_tool_security_rules_to_conf_file(
    effect: str,
    rules: List[str],
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> List[str]:
    """`tool_security.<effect>`에 규칙을 추가하고 실제로 추가된 규칙 목록을 반환합니다.

    승인 카드의 '항상 허용'·'항상 거부'에서 호출하며, 이미 등록된 규칙은 중복 기록하지 않습니다.
    `tool_security` 섹션이 없는 경우 해당 항목만 생성하여 나머지 설정은 기본값을 유지합니다.

    단, `deny`는 파일에 명시하는 순간 내장 기본 차단 목록(민감 파일·유출용 수신 서비스)을 **대체**하므로,
    `deny`가 아직 파일에 없을 때는 내장 기본 목록을 먼저 복사한 뒤 새 규칙을 추가합니다.
    """
    wanted = _valid_rules(rules)
    if not wanted:
        return []
    path = Path(config_path)

    with _editing(path) as edit:
        data = edit.data
        current = _tool_rule_list(data, effect, path)
        added = [r for r in wanted if r not in current]
        if not added:
            edit.discard()
            return []
        _section(data, "tool_security")[effect] = current + added
    return added

def _tool_rule_list(data: Dict[str, Any], effect: str, path: Path) -> List[str]:
    """설정 파일에서 `tool_security.<effect>` 규칙 목록을 원형 그대로 조회합니다.

    `deny` 설정이 파일에 명시되지 않은 경우 내장 기본 규칙 목록을 반환합니다 (`ask` 의 고정 규칙은 파일에 적지 않습니다).
    규칙 수정 시 기본 보안 보호 조치가 유실되지 않도록 보장합니다.
    """
    if effect not in ("deny", "ask", "allow"):
        raise ConfigEditError(f"'{effect}'은(는) 유효한 규칙 종류가 아닙니다 (deny · ask · allow).")
    section = data.get("tool_security")
    section = section if isinstance(section, dict) else {}
    if effect not in section:
        return list(DEFAULT_TOOL_DENY_RULES) if effect == "deny" else []
    current = section[effect]
    if current is not None and not isinstance(current, (list, str)):
        raise ConfigEditError(f"{path.name}의 tool_security.{effect} 항목이 목록 형태가 아닙니다.")
    return _valid_rules(current)

def remove_tool_security_rule_from_conf_file(
    effect: str,
    rule: str,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> bool:
    """`tool_security.<effect>` 목록에서 특정 규칙을 단건 삭제합니다. 삭제 성공 시 True를 반환합니다.

    화면 캐시 전체를 덮어쓰지 않고 실제 파일에서 해당 항목만 원자적으로 제거하여 동시 변경 유실을 방지합니다.
    항목이 존재하지 않으면 쓰기 작업을 수행하지 않습니다.
    """
    path = Path(config_path)
    target = str(rule or "").strip()

    with _editing(path) as edit:
        data = edit.data
        current = _tool_rule_list(data, effect, path)
        if target not in current:
            edit.discard()
            return False
        _section(data, "tool_security")[effect] = [r for r in current if r != target]
    return True

def replace_tool_security_rule_in_conf_file(
    effect: str,
    old_rule: str,
    new_rule: str,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> bool:
    """`tool_security.<effect>` 목록의 특정 규칙을 인플레이스(In-place)로 수정합니다. 수정 성공 시 True를 반환합니다.

    새 규칙의 유효성 검증 실패 시 ConfigEditError를 발생시키며 기존 파일은 보존됩니다.
    대상 규칙이 없으면 False를 반환합니다. 신규 규칙이 이미 존재하는 경우 중복을 방지하기 위해 기존 항목만 정리합니다.
    """
    wanted = _valid_rules([new_rule])
    if not wanted:
        raise ConfigEditError("규칙을 비워 둘 수 없습니다. 지우려면 삭제 버튼을 쓰세요.")
    path = Path(config_path)
    target = str(old_rule or "").strip()

    with _editing(path) as edit:
        data = edit.data
        current = _tool_rule_list(data, effect, path)
        if target not in current:
            edit.discard()
            return False
        replaced = [wanted[0] if r == target else r for r in current]
        _section(data, "tool_security")[effect] = list(dict.fromkeys(replaced))
    return True

def set_agent_allowed_mcp_servers_in_conf_file(
    agent_key: str,
    servers: List[str],
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`agents.<key>.allowed_mcp_servers` 목록을 교체합니다.

    도구 권한은 전역 배포 설정이므로 이 파일이 단일 정본이며, **아직 시작하지 않은 대화**에만 적용됩니다.
    이미 시작된 대화는 첫 발언 시점에 도구 권한까지 `session_agents.config_snapshot`으로 고정되므로
    시작 시점의 권한을 그대로 유지합니다.
    """
    names = [_require_key(s, "MCP 서버 이름") for s in servers]
    with _editing_agent(agent_key, config_path) as agent:
        agent["allowed_mcp_servers"] = names

def set_agent_peer_consultation_in_conf_file(
    agent_key: str,
    targets: Optional[List[str]],
    max_tool_iterations: int,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`agents.<key>.peer_consultation` 설정(동료 자문 대상 및 도구 상한)을 갱신합니다.

    `targets`가 None이면 현재 턴에 참여한 다른 전문가 전원이 대상이 되며 해당 필드를 생략합니다.
    두 값 모두 기본값이면 블록 자체를 제거하여 설정 파일을 간결하게 유지합니다. 도구 할당과 동일하게
    **아직 시작하지 않은 대화**에 적용되며, 시작된 대화는 첫 발언 시 고정된 값을 유지합니다.
    """
    key = _require_key(agent_key, "에이전트 키")
    if targets is not None:
        targets = list(dict.fromkeys(_require_key(t, "자문 대상 에이전트 키") for t in targets))
        if key in targets:
            raise ConfigEditError("자기 자신은 자문 대상이 될 수 없습니다.")
    limit = int(_number(max_tool_iterations, "자문 도구 상한"))
    if not 0 <= limit <= TOOL_ITERATION_CEILING:
        raise ConfigEditError(f"자문 도구 상한은 0~{TOOL_ITERATION_CEILING} 사이여야 합니다.")

    with _editing_agent(key, config_path) as agent:
        block: Dict[str, Any] = {}
        if targets is not None:
            block["targets"] = targets
        if limit != DEFAULT_PEER_TOOL_ITERATIONS:
            block["max_tool_iterations"] = limit
        _set_or_drop(agent, "peer_consultation", block)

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

def set_skill_enabled_in_conf_file(
    skill_name: str,
    enabled: bool,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`skills.disabled` 목록에서 해당 스킬을 제거(활성화)하거나 추가(비활성화)합니다.

    진행 중인 대화 세션에도 다음 발언부터 즉시 적용됩니다. 스킬 목록은 매 발언마다 이 설정과 스킬 폴더를
    다시 읽어서 구성하기 때문입니다 (`app/agents/skills.py`).
    """
    name = require_skill_name(skill_name)
    path = Path(config_path)

    with _editing(path) as edit:
        data = edit.data
        section = _section(data, "skills")
        current = section.get("disabled")
        if current is None:
            current = []
        elif not isinstance(current, list):
            raise ConfigEditError(f"{path.name} 파일의 skills.disabled 항목이 목록 형태가 아닙니다.")
        names = [n for n in current if n != name]
        if not enabled:
            names.append(name)
        section["disabled"] = names

def set_agent_allowed_skills_in_conf_file(
    agent_key: str,
    skills: List[str],
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`agents.<key>.allowed_skills` 목록을 새로운 스킬 목록으로 교체합니다.

    `allowed_mcp_servers`와 마찬가지로 **아직 시작되지 않은 새 대화 세션**에만 적용됩니다 (이미 시작된 대화는
    첫 발언 시점에 에이전트 설정 스냅샷으로 고정됩니다). 빈 목록을 전달하면 해당 필드를 삭제합니다.
    """
    names = list(dict.fromkeys(require_skill_name(s) for s in skills))
    with _editing_agent(agent_key, config_path) as agent:
        _set_or_drop(agent, "allowed_skills", names)

def set_agent_allowed_modalities_in_conf_file(
    agent_key: str,
    modalities: List[str],
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`agents.<key>.allowed_modalities` 설정을 갱신합니다. 빈 목록이면 해당 항목을 설정에서 제거합니다.

    `allowed_skills`와 마찬가지로 **신규 대화 세션**부터 적용됩니다.
    `INPUT_MODALITIES` 표준 순서로 정렬하여 일관된 직렬화 형식을 유지합니다.
    """
    unknown = [m for m in modalities if m not in INPUT_MODALITIES]
    if unknown:
        raise ConfigEditError(
            f"지원하지 않는 입력 형식입니다: {', '.join(map(str, unknown))}. "
            f"{' | '.join(INPUT_MODALITIES)} 중에서 선택하세요."
        )
    names = [m for m in INPUT_MODALITIES if m in modalities]
    with _editing_agent(agent_key, config_path) as agent:
        _set_or_drop(agent, "allowed_modalities", names)

def set_agent_limits_in_conf_file(
    agent_key: str,
    *,
    max_tokens: Optional[int] = None,
    max_context_window: Optional[int] = None,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`agents.<key>`의 `max_tokens` · `max_context_window`를 기록합니다. 지정하지 않은 값은 변경하지 않습니다.

    모델 적합성 점검의 권고를 반영할 때 사용합니다(ADR-056). 전역 `llm`에서 상속받던 값이라도 해당 에이전트에만
    기록하므로, 같은 전역 값을 쓰는 다른 연결의 에이전트에는 영향을 주지 않습니다. **새 대화**부터 적용됩니다.
    """
    values = {"max_tokens": max_tokens, "max_context_window": max_context_window}
    for name, value in values.items():
        if value is not None and (isinstance(value, bool) or _number(value, name) <= 0):
            raise ConfigEditError(f"{name}는 양의 정수여야 합니다: {value!r}")

    with _editing_agent(agent_key, config_path) as agent:
        for name, value in values.items():
            if value is not None:
                agent[name] = int(value)


def set_tool_loading_enabled_in_conf_file(
    enabled: bool,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`tool_loading.enabled`를 기록합니다. 전역 설정이므로 모든 에이전트에 적용되며, 진행 중인 대화에도 다음 발언부터 반영됩니다."""
    path = Path(config_path)

    with _editing(path) as edit:
        data = edit.data
        _section(data, "tool_loading")["enabled"] = bool(enabled)


# 화면에서 지정할 수 있고 전역 `llm`에서 상속되는 필드 목록. 선언 순서대로 파일에 기록됩니다.
AGENT_OVERRIDE_FIELDS = (
    "model",
    "api_base",
    "api_key",
    "api_version",
    "provider",
    "temperature",
    "top_p",
    "max_tokens",
    "max_context_window",
    "timeout",
    "num_retries",
    "drop_params",
    "max_tool_iterations",
    "max_continuations",
)

SEQUENTIAL_THINKING_FIELDS = ("enabled", "mode", "max_steps", "show_steps")

DECISION_LLM_FIELDS = (
    "enabled",
    "backend",
    "model",
    "api_base",
    "api_key",
    "model_path",
    "threshold",
    "timeout",
)

SYSTEM2_SWITCHABLE_FIELDS = ("model", "provider", "api_base", "api_version", "api_key")

# 카드 외형은 전역 `llm`에서 상속되지 않으므로 `AGENT_OVERRIDE_FIELDS`와 분리해 관리합니다.
AGENT_APPEARANCE_FIELDS = ("card_color", "icon")

def agent_defaults_from_llm(llm: Optional[LLMConfig] = None) -> Dict[str, Any]:
    """새 에이전트 추가 폼에 미리 채울 기본값을 계산합니다.

    전역 `llm`에 값이 있으면 해당 값을, 없으면 `AgentConfig`의 기본값을 사용합니다(별도 오버라이드가 없는
    에이전트가 실제로 갖게 될 유효 기본값). 이와 동일한 입력값은 `prune_agent_overrides()`에서 제외하여 파일에 기록하지 않습니다.
    """
    source = llm if llm is not None else get_config().llm
    defaults: Dict[str, Any] = {}
    for field in AGENT_OVERRIDE_FIELDS:
        value = getattr(source, field, None)
        if is_blank(value):
            value = AgentConfig.model_fields[field].get_default(call_default_factory=True)
        defaults[field] = value
    return defaults

def _same_value(a: Any, b: Any) -> bool:
    """화면 입력값과 기본값이 동일한지 비교합니다(폼 입력은 숫자도 문자열로 전달될 수 있음)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) is bool(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    return str(a).strip() == str(b).strip()

def prune_agent_overrides(
    values: Dict[str, Any], defaults: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """유효 기본값과 동일하거나 비어 있는 항목을 제외합니다.

    남은 항목만 `agents.<key>`에 기록되며, 제외된 항목은 전역 `llm`에서 상속됩니다.
    """
    defaults = defaults if defaults is not None else agent_defaults_from_llm()
    pruned: Dict[str, Any] = {}
    for field in AGENT_OVERRIDE_FIELDS:
        if field not in values:
            continue
        value = values[field]
        if is_blank(value):
            continue  # 빈 칸은 지정하지 않음(상속)을 뜻합니다
        default = defaults.get(field)
        if not is_blank(default) and _same_value(value, default):
            continue
        pruned[field] = value
    return pruned

def _normalize_decision_llm_dict(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """`decision_llm` 입력 딕셔너리를 검증하고 정규화합니다(빈 문자열 항목 제외)."""
    if not raw:
        return {}
    _reject_unknown(raw, DECISION_LLM_FIELDS, "알 수 없는 결정 LLM 항목입니다")
    cleaned: Dict[str, Any] = {}
    for field in DECISION_LLM_FIELDS:
        if field not in raw:
            continue
        value = raw[field]
        if field == "enabled":
            if value is not None:
                cleaned["enabled"] = bool(value)
        elif field == "backend":
            if not is_blank(value):
                try:
                    cleaned["backend"] = check_decision_backend(str(value))
                except ValueError as exc:
                    raise ConfigEditError(str(exc)) from exc
        elif field == "threshold":
            if not is_blank(value):
                threshold = _number(value, "결정 LLM threshold")
                if not 0.0 <= threshold <= 1.0:
                    raise ConfigEditError("결정 LLM threshold는 0.0~1.0 사이여야 합니다.")
                cleaned["threshold"] = threshold
        elif field == "timeout":
            if not is_blank(value):
                timeout = _number(value, "결정 LLM timeout")
                if timeout <= 0:
                    raise ConfigEditError("결정 LLM timeout은 0보다 커야 합니다.")
                cleaned["timeout"] = int(timeout) if timeout.is_integer() else timeout
        else:
            if not is_blank(value):
                cleaned[field] = str(value).strip()
    return cleaned


def add_agent_to_conf_file(
    agent_key: str,
    name: str,
    role: str,
    system_prompt: str = "",
    allowed_mcp_servers: Optional[List[str]] = None,
    overrides: Optional[Dict[str, Any]] = None,
    sequential_thinking: Optional[Dict[str, Any]] = None,
    debate_stance: str = "neutral",
    card_color: Optional[str] = None,
    icon: Optional[str] = None,
    enabled: bool = True,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
    allowed_skills: Optional[List[str]] = None,
    decision_llm: Optional[Dict[str, Any]] = None,
) -> None:
    """`agents`에 새 에이전트를 추가합니다.

    `overrides`에는 `prune_agent_overrides()`를 거친 값만 전달하십시오. 여기에 포함되지 않은
    항목은 파일에 기록되지 않고 llm 기본 설정에서 상속됩니다. 스킬은 선택한 항목이 있을 때만 기록합니다.
    """
    key, block = _new_agent_block(
        agent_key, name, role, system_prompt=system_prompt, allowed_mcp_servers=allowed_mcp_servers,
        overrides=overrides, sequential_thinking=sequential_thinking, debate_stance=debate_stance,
        card_color=card_color, icon=icon, enabled=enabled, allowed_skills=allowed_skills,
        decision_llm=decision_llm,
    )
    path = Path(config_path)

    with _editing(path) as edit:
        data = edit.data
        agents = _section(data, "agents")
        if key in agents:
            raise ConfigEditError(f"'{key}' 에이전트가 이미 {path.name}에 있습니다.")
        agents[key] = block

def add_agents_to_conf_file(
    entries: Sequence[Mapping[str, Any]],
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> List[str]:
    """`agents` 섹션에 여러 에이전트를 **한 번에** 추가하고, 추가된 키 목록을 반환합니다.

    각 항목은 `add_agent_to_conf_file`과 동일한 인자 명의 값을 담은 딕셔너리입니다 (`agent_key`, `name`, `role` 등).
    모든 항목의 유효성을 먼저 검증한 뒤 파일을 한 번만 씁니다. 유효하지 않은 값이 있거나 이미 존재하는 키가 포함되어 있다면
    아무것도 기록하지 않습니다. 순차적으로 기록하다 중간에 실패하여 불완전한 상태가 남는 문제를 방지합니다
    (대화형 워크플로 생성 기능에서 사용하는 경로입니다).
    """
    blocks = [_new_agent_block(**dict(entry)) for entry in entries]
    keys = [key for key, _ in blocks]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise ConfigEditError(f"동일한 키가 두 번 이상 포함되어 있습니다: {', '.join(repeated)}")
    if not blocks:
        return []
    path = Path(config_path)

    with _editing(path) as edit:
        data = edit.data
        agents = _section(data, "agents")
        taken = [key for key in keys if key in agents]
        if taken:
            raise ConfigEditError(f"이미 {path.name}에 등록되어 있는 에이전트 키입니다: {', '.join(taken)}")
        for key, block in blocks:
            agents[key] = block
    return keys

def add_agent_blocks_to_conf_file(
    blocks: Mapping[str, Mapping[str, Any]],
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> List[str]:
    """`agents`에 **이미 구성된 블록**을 원문 그대로 추가하고, 추가된 키 목록을 반환합니다 (라이브러리 복사).

    `add_agent_to_conf_file`과 달리 필드를 선별하지 않으므로 모든 설정이 그대로 복사됩니다. 따라서 기록하기 전에
    **변경 후의 전체 설정**을 앱 기동 시와 동일한 방식으로 검증합니다. 하나라도 올바르지 않으면 아무것도 기록하지 않습니다 —
    잘못된 블록이 한 번 기록되면 앱이 다시 기동되지 못하기 때문입니다.
    """
    keys = [_require_key(key, "에이전트 키") for key in blocks]
    if not keys:
        return []
    if ORCHESTRATOR_KEY in keys:
        raise ConfigEditError("오케스트레이터는 하나만 존재해야 하므로 추가할 수 없습니다.")
    path = Path(config_path)

    with _editing(path) as edit:
        data = edit.data
        agents = _section(data, "agents")
        taken = [key for key in keys if key in agents]
        if taken:
            raise ConfigEditError(f"이미 {path.name}에 등록되어 있는 에이전트 키입니다: {', '.join(taken)}")
        for key, block in blocks.items():
            agents[key] = copy.deepcopy(dict(block))
        try:
            RootConfig.model_validate(resolve_env_vars(strip_comment_keys(data)))
        except ValidationError as exc:
            raise ConfigEditError(f"추가 후 전체 설정이 올바르지 않습니다 {_where_and_why(exc)}") from None
    return keys

def _new_agent_block(
    agent_key: str,
    name: str,
    role: str,
    system_prompt: str = "",
    allowed_mcp_servers: Optional[List[str]] = None,
    overrides: Optional[Dict[str, Any]] = None,
    sequential_thinking: Optional[Dict[str, Any]] = None,
    debate_stance: str = "neutral",
    card_color: Optional[str] = None,
    icon: Optional[str] = None,
    enabled: bool = True,
    allowed_skills: Optional[List[str]] = None,
    decision_llm: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """새 에이전트의 (키, conf.json 블록) 튜플을 반환합니다. 파일 I/O 없이 입력값 유효성만 검증합니다.

    검사 순서가 곧 화면에 먼저 보이는 오류입니다: 키 → 이름·역할 → MCP 서버 → 스킬 → 모델 설정 →
    단계적 사고 → 결정 LLM → 진영. 값을 파일 모양으로 바꾸다 실패하는 것(`_scalar_value`)은 그 뒤입니다.
    """
    key = _require_key(agent_key, "에이전트 키")
    name = _required_text(name, "에이전트 이름")
    role = _required_text(role, "에이전트 역할")
    servers = [_require_key(s, "MCP 서버 이름") for s in _filled(allowed_mcp_servers)]
    skills = list(dict.fromkeys(require_skill_name(s) for s in _filled(allowed_skills)))
    overrides = dict(overrides or {})
    _reject_unknown(overrides, AGENT_OVERRIDE_FIELDS, "모르는 설정 항목입니다")
    thinking = dict(sequential_thinking or {})
    _reject_unknown(thinking, SEQUENTIAL_THINKING_FIELDS, "모르는 단계적 사고 항목입니다")
    decision = _normalize_decision_llm_dict(decision_llm)
    _require_stance(debate_stance)

    block: Dict[str, Any] = {"name": name, "role": role}
    if not enabled:
        block["enabled"] = False
    block.update(_appearance(card_color=card_color, icon=icon))
    block.update(_known_fields(overrides, AGENT_OVERRIDE_FIELDS, _scalar_value))
    if debate_stance != "neutral":
        block["debate_stance"] = debate_stance
    block["allowed_mcp_servers"] = servers
    if skills:
        block["allowed_skills"] = skills
    if (system_prompt or "").strip():
        block["system_prompt"] = _text_value(system_prompt)
    if thinking:
        block["sequential_thinking"] = _known_fields(thinking, SEQUENTIAL_THINKING_FIELDS, _scalar_value)
    if decision:
        block["decision_llm"] = _known_fields(decision, DECISION_LLM_FIELDS)
    return key, block


def _filled(names: Optional[List[str]]) -> List[str]:
    """목록에서 빈 칸·공백뿐인 항목을 뺍니다 (화면의 빈 줄)."""
    return [s for s in (names or []) if s and s.strip()]


def _required_text(value: Optional[str], what: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ConfigEditError(f"{what}은 비워 둘 수 없습니다.")
    return text


def _reject_unknown(fields: Iterable[str], allowed: Sequence[str], message: str) -> None:
    """`allowed` 에 없는 항목이 있으면 `message: 항목, 항목` (이름순) 으로 거절합니다."""
    unknown = [k for k in fields if k not in allowed]
    if unknown:
        raise ConfigEditError(f"{message}: {', '.join(sorted(unknown))}")


def _require_stance(stance: str) -> None:
    if stance not in DEBATE_STANCES:
        raise ConfigEditError(
            f"'{stance}'은(는) 사용할 수 없는 진영입니다. "
            f"{' | '.join(DEBATE_STANCES)} 중에서 선택하세요."
        )


def _appearance(**values: Optional[str]) -> Dict[str, str]:
    """카드 외형 값 중 비어 있지 않은 것 (앞뒤 공백 제거)."""
    return {field: text for field, text in ((f, (v or "").strip()) for f, v in values.items()) if text}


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

def set_agent_enabled_in_conf_file(
    agent_key: str,
    enabled: bool,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`agents.<key>.enabled` 값을 변경합니다.

    비활성화한 에이전트는 풀에 등록되지 않아 어떤 대화에도 참여하지 않습니다. 영구 삭제와 달리
    설정과 시스템 프롬프트가 파일에 그대로 보존되어 언제든 다시 활성화할 수 있습니다.
    """
    if agent_key == ORCHESTRATOR_KEY and not enabled:
        raise ConfigEditError(
            "오케스트레이터는 비활성화할 수 없습니다. 토론 진행과 최종 합성을 담당합니다."
        )
    with _editing_agent(agent_key, config_path) as agent:
        agent["enabled"] = bool(enabled)

def remove_agent_from_conf_file(
    agent_key: str,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`agents.<key>` 블록 전체를 삭제합니다(하위 `sequential_thinking` 등 포함).

    상단의 `//` 주석 키는 보존합니다(MCP 서버 삭제와 동일한 규칙).
    """
    if agent_key == ORCHESTRATOR_KEY:
        raise ConfigEditError(
            "오케스트레이터는 삭제할 수 없습니다. 토론 진행과 최종 합성을 담당합니다."
        )
    key = _require_key(agent_key, "에이전트 키")
    path = Path(config_path)

    with _editing(path) as edit:
        data = edit.data
        _entry(data, "agents", key, path)   # 없으면 KeyError
        del data["agents"][key]

def set_agent_debate_order_in_conf_file(
    order: List[str],
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """화면에서 지정한 발언 순서를 각 `agents.<key>.debate_priority`에 기록합니다.

    `order` 순서대로 10, 20, 30... 단위로 번호를 부여하여 향후 두 에이전트 사이에 새 에이전트를
    삽입할 때 전체 항목을 다시 기록하지 않도록 여백을 둡니다. `order`에 포함되지 않은 에이전트는 변경하지 않습니다.
    """
    keys = [_require_key(key, "에이전트 키") for key in order]
    path = Path(config_path)

    with _editing(path) as edit:
        data = edit.data
        agents = data.get("agents")
        agents = agents if isinstance(agents, dict) else {}
        missing = [key for key in keys if not isinstance(agents.get(key), dict)]
        if missing:
            raise KeyError(f"{path.name}에 없는 에이전트입니다: {', '.join(missing)}")

        for position, key in enumerate(keys):
            agents[key]["debate_priority"] = (position + 1) * DEBATE_PRIORITY_STEP

def set_agent_debate_stance_in_conf_file(
    agent_key: str,
    stance: str,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`agents.<key>.debate_stance` 값을 변경합니다(디베이트 전략의 진영 설정)."""
    if stance not in DEBATE_STANCES:
        raise ConfigEditError(
            f"'{stance}'은(는) 사용할 수 없는 진영입니다. {' | '.join(DEBATE_STANCES)} 중에서 선택하세요."
        )
    with _editing_agent(agent_key, config_path) as agent:
        agent["debate_stance"] = stance


def read_raw_agent_entry(
    agent_key: str,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> Dict[str, Any]:
    """`conf.json` 원문에서 `agents.<key>` 블록을 환경 변수 치환 없이 읽습니다(`//` 주석 키 제외).

    UI가 `.env`에서 치환된 평문 비밀키를 다시 파일에 기록하지 않고, `conf.json`에 적힌 원문(`${VAR}` 참조 또는
    오버라이드 유무)만 판단할 수 있게 합니다.
    """
    key = _require_key(agent_key, "에이전트 키")
    path = Path(config_path)
    if not path.exists():
        return {}
    data = read_conf_file(path)
    agents = data.get("agents")
    raw = agents.get(key) if isinstance(agents, dict) else None
    if not isinstance(raw, dict):
        return {}
    return strip_comment_keys(raw)


def _global_decision_enabled(data: Dict[str, Any]) -> bool:
    llm_raw = data.get("llm")
    dl_raw = llm_raw.get("decision_llm") if isinstance(llm_raw, dict) else None
    if not isinstance(dl_raw, dict):
        return False
    try:
        resolved = resolve_env_vars(strip_comment_keys(dl_raw))
        return DecisionLLMConfig.model_validate(resolved).enabled
    except Exception:  # noqa: BLE001
        return bool(dl_raw.get("enabled"))


def _decision_block(comments: Dict[str, Any], enabled: bool, values: Dict[str, Any]) -> Dict[str, Any]:
    """`decision_llm` 블록을 주석 키, `enabled`, 나머지 필드(`DECISION_LLM_FIELDS` 순서) 차례로 씁니다."""
    ordered = dict(comments)
    ordered["enabled"] = enabled
    for field in DECISION_LLM_FIELDS:
        if field != "enabled" and field in values:
            ordered[field] = values[field]
    return ordered

def _require_known(fields: Iterable[str], what: str) -> None:
    _reject_unknown(fields, SYSTEM2_SWITCHABLE_FIELDS, f"알 수 없는 LLM {what} 항목입니다")


def _apply_system2(agent: Dict[str, Any], overrides: Dict[str, Any], clears: List[str]) -> None:
    """System 2 연결 항목을 지우고(`clears`, 옛 별칭 포함) 새 값을 씁니다. 빈 값은 쓰지 않습니다."""
    for field in clears:
        agent.pop(field, None)
        if field == "api_base":
            agent.pop("api_url", None)
            agent.pop("base_url", None)
        elif field == "provider":
            agent.pop("custom_llm_provider", None)
    for field in SYSTEM2_SWITCHABLE_FIELDS:
        if field in overrides and not is_blank(overrides[field]):
            agent[field] = str(overrides[field]).strip()


def _merged_decision_values(
    existing: Dict[str, Any],
    raw_input: Optional[Dict[str, Any]],
    normalized: Dict[str, Any],
    clear_api_key: bool,
) -> Dict[str, Any]:
    """파일의 `decision_llm` 값(주석 키 제외)에 화면 입력을 합칩니다. 비운 칸은 지웁니다."""
    values = {k: v for k, v in existing.items() if not is_comment_key(k)}
    if clear_api_key:
        values.pop("api_key", None)
    if raw_input is not None:
        for clearable in ("model", "api_base", "model_path"):
            if clearable in raw_input and is_blank(raw_input[clearable]):
                values.pop(clearable, None)
        values.update(normalized)
    return values


def _drop_new_default_numbers(values: Dict[str, Any], current_raw: Any) -> None:
    """기본값과 같은 보조 수치는, 파일에 원래 없던 것이면 덜어내어 설정 파일을 간결하게 유지합니다."""
    for field, default in (("threshold", DEFAULT_DECISION_THRESHOLD), ("timeout", DEFAULT_DECISION_TIMEOUT)):
        if field in values and _same_value(values[field], default) and field not in (current_raw or {}):
            values.pop(field, None)


def _has_custom_decision(values: Dict[str, Any]) -> bool:
    """켜기 말고 사용자가 정한 것(모델·주소·키·기본이 아닌 백엔드나 수치)이 있는지."""
    return any(
        k != "enabled"
        and not (k == "backend" and str(v).strip().lower() == "jev")
        and not (k == "threshold" and _same_value(v, DEFAULT_DECISION_THRESHOLD))
        and not (k == "timeout" and _same_value(v, DEFAULT_DECISION_TIMEOUT))
        for k, v in values.items()
    )


def _apply_decision_llm(
    agent: Dict[str, Any],
    data: Dict[str, Any],
    raw_input: Optional[Dict[str, Any]],
    normalized: Dict[str, Any],
    clear_api_key: bool,
) -> None:
    """에이전트의 `decision_llm` 블록을 고치거나, 아무것도 남지 않으면 지웁니다."""
    current_raw = agent.get("decision_llm")
    existing: Dict[str, Any] = dict(current_raw) if isinstance(current_raw, dict) else {}
    comments = {k: v for k, v in existing.items() if is_comment_key(k)}
    values = _merged_decision_values(existing, raw_input, normalized, clear_api_key)
    enabled = bool(values.get("enabled", False))
    _drop_new_default_numbers(values, current_raw)
    if enabled or _global_decision_enabled(data):
        if enabled:
            values.setdefault("backend", "jev")
        agent["decision_llm"] = _decision_block(comments, enabled, values)
    elif _has_custom_decision(values) or comments:
        # 전역도 이 에이전트도 꺼져 있지만, 사용자가 정한 값이나 주석이 있으면 블록을 남깁니다.
        agent["decision_llm"] = _decision_block(comments, False, values)
    else:
        # 정한 것이 하나도 없으면 블록 자체를 지워 처음 상태로 되돌립니다.
        agent.pop("decision_llm", None)


def set_agent_model_settings_in_conf_file(
    agent_key: str,
    *,
    decision_llm: Optional[Dict[str, Any]] = None,
    clear_decision_api_key: bool = False,
    system2_overrides: Optional[Dict[str, Any]] = None,
    clear_system2_fields: Optional[List[str]] = None,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`agents.<key>`의 System 2 모델/연결 오버라이드와 System 1 `decision_llm` 설정을 갱신합니다.

    - 변경하지 않은 `${VAR}` 참조와 `//` 주석 키는 원형 그대로 보존합니다.
    - API 키는 사용자가 새 오버라이드 값을 명시적으로 지정했을 때만 기록하며, `.env`에서 치환된 키가
      평문으로 저장되는 일을 원천 방지합니다(`clear_decision_api_key` 또는 `clear_system2_fields`로
      기존 `conf.json` 오버라이드만 제거하여 `.env` 상속 상태로 되돌릴 수 있습니다).
    """
    key = _require_key(agent_key, "에이전트 키")
    path = Path(config_path)
    overrides = dict(system2_overrides or {})
    _require_known(overrides, "설정")
    clears = list(clear_system2_fields or [])
    _require_known(clears, "초기화")
    raw_dl_input = dict(decision_llm) if decision_llm is not None else None
    normalized_dl = _normalize_decision_llm_dict(raw_dl_input)

    with _editing(path) as edit:
        agent = _entry(edit.data, "agents", key, path)
        _apply_system2(agent, overrides, clears)
        if raw_dl_input is not None or clear_decision_api_key:
            _apply_decision_llm(agent, edit.data, raw_dl_input, normalized_dl, clear_decision_api_key)
        # 디스크에 쓰기 전에 이 에이전트 블록이 스키마 검증을 통과하는지 확인합니다.
        probe = resolve_env_vars(strip_comment_keys(agent))
        probe.setdefault("name", key)
        probe.setdefault("role", key)
        try:
            AgentConfig.model_validate(probe)
        except ValidationError as exc:
            raise ConfigEditError(f"에이전트 '{key}' 의 설정이 올바르지 않습니다 {_where_and_why(exc)}") from None
