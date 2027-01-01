"""워크플로 팩 설치·제거용 `conf.json` 단일 트랜잭션 편집기 (ADR-071).

MCP 서버 추가·활성화, 도구 보안 강화 규칙(`deny`/`ask`/`untrusted_sources` — `allow` 금지),
에이전트 블록 추가를 단일 `_editing` 트랜잭션 안에서 적용하고, 전체 설정 스키마 검증 통과 시에만
디스크에 1회 기록합니다.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from pydantic import ValidationError

from app.common.names import ORCHESTRATOR_KEY, RESERVED_SERVER_NAMES
from app.config.editors._base import (
    ConfigEditError,
    _editing,
    _require_key,
    _section,
    _valid_rules,
    _where_and_why,
)
from app.config.env import resolve_env_vars
from app.config.loader import strip_comment_keys
from app.config.paths import DEFAULT_CONFIG_PATH
from app.config.schema.root import RootConfig
from app.config.schema.tool_security import DEFAULT_TOOL_DENY_RULES, DEFAULT_UNTRUSTED_SOURCES

TIGHTEN_SECURITY_EFFECTS = ("deny", "ask", "untrusted_sources")


def _default_security_list(effect: str) -> List[str]:
    if effect == "deny":
        return list(DEFAULT_TOOL_DENY_RULES)
    if effect == "untrusted_sources":
        return list(DEFAULT_UNTRUSTED_SOURCES)
    return []


def _read_security_list(data: Dict[str, Any], effect: str, path: Path) -> List[str]:
    section = data.get("tool_security")
    section = section if isinstance(section, dict) else {}
    if effect not in section:
        return _default_security_list(effect)
    raw = section[effect]
    if raw is not None and not isinstance(raw, (list, str)):
        raise ConfigEditError(f"{path.name}의 tool_security.{effect} 항목이 목록 형태가 아닙니다.")
    return _valid_rules(raw)


def _validate_pack_mcp_block(name: str, block: Mapping[str, Any]) -> Dict[str, Any]:
    clean_name = _require_key(name, "MCP 서버 이름")
    if clean_name in RESERVED_SERVER_NAMES:
        raise ConfigEditError(f"'{clean_name}'은(는) 예약된 서버 이름이라 MCP 서버로 등록할 수 없습니다.")
    command = str(block.get("command") or "").strip()
    url = str(block.get("url") or "").strip()
    if bool(command) == bool(url):
        raise ConfigEditError(f"MCP 서버 '{clean_name}'는 command 또는 url 중 정확히 하나만 지정해야 합니다.")
    if url and not url.lower().startswith(("http://", "https://")):
        raise ConfigEditError(f"MCP 서버 '{clean_name}'의 원격 URL은 http:// 또는 https://로 시작해야 합니다.")
    out = copy.deepcopy(dict(block))
    out.pop("note", None)
    return out


def _validate_pack_security_rules(raw: Optional[Mapping[str, Sequence[str]]]) -> Dict[str, List[str]]:
    if not raw:
        return {}
    cleaned: Dict[str, List[str]] = {}
    for effect, rules in raw.items():
        if effect not in TIGHTEN_SECURITY_EFFECTS:
            raise ConfigEditError(
                f"워크플로 팩은 보안 강화 규칙({', '.join(TIGHTEN_SECURITY_EFFECTS)})만 추가할 수 있습니다: {effect}"
            )
        valid = _valid_rules(list(rules or []))
        if valid:
            cleaned[effect] = valid
    return cleaned


def _validate_whole_config(data: Dict[str, Any]) -> None:
    try:
        RootConfig.model_validate(resolve_env_vars(strip_comment_keys(data)))
    except ValidationError as exc:
        raise ConfigEditError(f"팩 적용 후 전체 설정이 올바르지 않습니다 {_where_and_why(exc)}") from None


def _apply_mcp_changes(
    data: Dict[str, Any],
    mcp_blocks: Dict[str, Dict[str, Any]],
    enable_names: Sequence[str],
    path: Path,
) -> tuple[List[str], List[str]]:
    servers = _section(data, "mcp_servers")
    added: List[str] = []
    enabled: List[str] = []
    for name, block in mcp_blocks.items():
        if name in servers:
            raise ConfigEditError(f"'{name}' MCP 서버가 이미 {path.name}에 있습니다.")
        servers[name] = block
        added.append(name)
    for name in enable_names:
        entry = servers.get(name)
        if isinstance(entry, dict) and not bool(entry.get("enabled", True)):
            entry["enabled"] = True
            enabled.append(name)
    return added, enabled


def _apply_security_changes(
    data: Dict[str, Any], sec_rules: Dict[str, List[str]], path: Path,
) -> Dict[str, List[str]]:
    added_security: Dict[str, List[str]] = {}
    for effect, wanted in sec_rules.items():
        current = _read_security_list(data, effect, path)
        new_rules = [r for r in wanted if r not in current]
        if new_rules:
            _section(data, "tool_security")[effect] = current + new_rules
            added_security[effect] = new_rules
    return added_security


def _apply_agent_changes(
    data: Dict[str, Any], agent_blocks: Dict[str, Dict[str, Any]], path: Path,
) -> List[str]:
    agents = _section(data, "agents")
    taken = [k for k in agent_blocks if k in agents]
    if taken:
        raise ConfigEditError(f"이미 {path.name}에 등록된 에이전트 키입니다: {', '.join(taken)}")
    for key, block in agent_blocks.items():
        agents[key] = block
    return list(agent_blocks.keys())


def apply_pack_to_conf_file(
    config_path: str | Path = DEFAULT_CONFIG_PATH,
    *,
    add_agents: Optional[Mapping[str, Mapping[str, Any]]] = None,
    add_mcp_servers: Optional[Mapping[str, Mapping[str, Any]]] = None,
    enable_mcp_servers: Sequence[str] = (),
    add_security_rules: Optional[Mapping[str, Sequence[str]]] = None,
) -> Dict[str, Any]:
    """워크플로 팩의 MCP·보안 강화 규칙·에이전트를 단일 트랜잭션으로 `conf.json`에 적용합니다."""
    agent_blocks = {_require_key(k, "에이전트 키"): copy.deepcopy(dict(v)) for k, v in (add_agents or {}).items()}
    if ORCHESTRATOR_KEY in agent_blocks:
        raise ConfigEditError("오케스트레이터는 하나만 존재해야 하므로 워크플로 팩에서 추가할 수 없습니다.")
    mcp_blocks = {
        _require_key(k, "MCP 서버 이름"): _validate_pack_mcp_block(k, v)
        for k, v in (add_mcp_servers or {}).items()
    }
    enable_names = [_require_key(k, "MCP 서버 이름") for k in enable_mcp_servers]
    sec_rules = _validate_pack_security_rules(add_security_rules)

    path = Path(config_path)
    with _editing(path) as edit:
        added_mcp, enabled_mcp = _apply_mcp_changes(edit.data, mcp_blocks, enable_names, path)
        added_security = _apply_security_changes(edit.data, sec_rules, path)
        added_agents = _apply_agent_changes(edit.data, agent_blocks, path)
        if not (added_agents or added_mcp or enabled_mcp or added_security):
            edit.discard()
        else:
            _validate_whole_config(edit.data)

    return {
        "agents": added_agents,
        "mcp_servers": added_mcp,
        "enabled_mcp_servers": enabled_mcp,
        "security_rules": added_security,
    }


def _drop_security_rules(
    data: Dict[str, Any], remove_security_rules: Optional[Mapping[str, Sequence[str]]], path: Path,
) -> Dict[str, List[str]]:
    sec = data.get("tool_security")
    if not isinstance(sec, dict) or not remove_security_rules:
        return {}
    removed: Dict[str, List[str]] = {}
    for effect, targets in remove_security_rules.items():
        if effect not in TIGHTEN_SECURITY_EFFECTS or effect not in sec:
            continue
        drop = set(targets or [])
        current = _read_security_list(data, effect, path)
        gone = [r for r in current if r in drop]
        if gone:
            sec[effect] = [r for r in current if r not in drop]
            removed[effect] = gone
    return removed


def remove_pack_from_conf_file(
    config_path: str | Path = DEFAULT_CONFIG_PATH,
    *,
    remove_agents: Sequence[str] = (),
    remove_mcp_servers: Sequence[str] = (),
    remove_security_rules: Optional[Mapping[str, Sequence[str]]] = None,
) -> Dict[str, Any]:
    """워크플로 팩 제거 시 영수증에 기록된 비중복 항목만 `conf.json`에서 안전하게 삭제합니다."""
    path = Path(config_path)
    removed_agents: List[str] = []
    removed_mcp: List[str] = []

    with _editing(path) as edit:
        agents = edit.data.get("agents")
        if isinstance(agents, dict):
            for key in remove_agents:
                if key != ORCHESTRATOR_KEY and key in agents:
                    del agents[key]
                    removed_agents.append(key)

        servers = edit.data.get("mcp_servers")
        if isinstance(servers, dict):
            for name in remove_mcp_servers:
                if name in servers:
                    del servers[name]
                    removed_mcp.append(name)

        removed_security = _drop_security_rules(edit.data, remove_security_rules, path)
        if not (removed_agents or removed_mcp or removed_security):
            edit.discard()
        else:
            _validate_whole_config(edit.data)

    return {
        "agents": removed_agents,
        "mcp_servers": removed_mcp,
        "security_rules": removed_security,
    }
