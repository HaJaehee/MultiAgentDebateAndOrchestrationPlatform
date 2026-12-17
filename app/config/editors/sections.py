"""에이전트 밖의 전역 섹션 편집기: MCP 서버(`mcp_servers`), 도구 보안 규칙(`tool_security`),
도구 지연 로딩(`tool_loading`), 스킬 켜기·끄기(`skills`)."""

from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config.paths import DEFAULT_CONFIG_PATH
from app.config.schema.root import BARE_KEY_PATTERN
from app.config.schema.tool_security import DEFAULT_TOOL_DENY_RULES
from app.common.names import RESERVED_SERVER_NAMES
from app.config.editors._base import (
    ConfigEditError,
    _editing,
    _entry,
    _require_key,
    _section,
    _valid_rules,
    require_skill_name,
)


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


def set_tool_loading_enabled_in_conf_file(
    enabled: bool,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> None:
    """`tool_loading.enabled`를 기록합니다. 전역 설정이므로 모든 에이전트에 적용되며, 진행 중인 대화에도 다음 발언부터 반영됩니다."""
    path = Path(config_path)

    with _editing(path) as edit:
        data = edit.data
        _section(data, "tool_loading")["enabled"] = bool(enabled)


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
