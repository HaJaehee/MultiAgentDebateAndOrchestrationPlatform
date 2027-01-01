"""토론 프리셋(Debate Preset) 적용·복구용 `conf.json` 단일 트랜잭션 편집기 (ADR-072).

프리셋을 불러올 때 에이전트 배치·도구·스킬·모달리티·보안 강화 규칙을 단일 `_editing`
트랜잭션에서 일괄 전환합니다.

보안 및 비파괴 불변식:
* 에이전트를 절대 삭제하지 않습니다 (`exclusive` 모드에서도 `enabled: false`만 기록).
* `api_key`, `api_base`, `api_version`, `provider`, `extra_headers` 등 비밀·연결 설정은
  절대 덮어쓰지 않습니다.
* `tool_security.allow`는 절대 건드리지 않습니다 (강화 전용 `deny`·`ask`·`untrusted_sources`·
  `agents.<key>`만 허용).
* 변경 직전의 관련 섹션을 백업 스냅샷으로 반환해 1-클릭 원상 복구를 지원합니다.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from pydantic import ValidationError

from app.common.names import ORCHESTRATOR_KEY
from app.config.editors._base import (
    ConfigEditError,
    _editing,
    _require_key,
    _section,
    _text_value,
    _valid_rules,
    _where_and_why,
)
from app.config.editors.pack_tx import (
    TIGHTEN_SECURITY_EFFECTS,
    _apply_security_changes,
    _validate_pack_security_rules,
)
from app.config.env import resolve_env_vars
from app.config.loader import strip_comment_keys
from app.config.paths import DEFAULT_CONFIG_PATH
from app.config.schema.root import RootConfig

_PROTECTED_CONNECTION_FIELDS = frozenset({
    "api_key", "api_base", "api_url", "base_url", "api_version",
    "provider", "custom_llm_provider", "extra_headers",
})


def _validate_whole(data: Dict[str, Any]) -> None:
    try:
        RootConfig.model_validate(resolve_env_vars(strip_comment_keys(data)))
    except ValidationError as exc:
        raise ConfigEditError(f"프리셋 적용 후 전체 설정이 올바르지 않습니다 {_where_and_why(exc)}") from None


def _snapshot_backup(data: Dict[str, Any]) -> Dict[str, Any]:
    """프리셋 적용 직전 상태를 1-클릭 복구용으로 깊은 복사합니다 (비밀키 포함 원문은 로컬 파일에만 저장)."""
    servers = data.get("mcp_servers")
    mcp_enabled = {
        k: bool(v.get("enabled", True))
        for k, v in (servers.items() if isinstance(servers, dict) else ())
        if isinstance(v, dict)
    }
    skills = data.get("skills")
    skills_disabled = list(skills.get("disabled") or []) if isinstance(skills, dict) else None
    return {
        "schema_version": 1,
        "agents": copy.deepcopy(data.get("agents") or {}),
        "mcp_enabled": mcp_enabled,
        "has_skills_section": isinstance(skills, dict),
        "skills_disabled": skills_disabled,
        "tool_security": copy.deepcopy(data.get("tool_security")),
    }


def _apply_agent_update(
    target: Dict[str, Any],
    spec: Mapping[str, Any],
    *,
    overwrite_prompts: bool,
    apply_models: bool,
) -> None:
    target["enabled"] = bool(spec.get("enabled", True))
    if spec.get("debate_priority") is not None:
        target["debate_priority"] = int(spec["debate_priority"])
    if spec.get("debate_stance"):
        target["debate_stance"] = str(spec["debate_stance"])
    if "allowed_mcp_servers" in spec:
        target["allowed_mcp_servers"] = list(spec["allowed_mcp_servers"] or [])
    if "allowed_skills" in spec:
        target["allowed_skills"] = list(spec["allowed_skills"] or [])
    if "allowed_modalities" in spec:
        target["allowed_modalities"] = list(spec["allowed_modalities"] or [])
    if "peer_consultation" in spec:
        if spec["peer_consultation"]:
            target["peer_consultation"] = copy.deepcopy(dict(spec["peer_consultation"]))
        else:
            target.pop("peer_consultation", None)
    if spec.get("temperature") is not None:
        target["temperature"] = float(spec["temperature"])
    if spec.get("max_tokens") is not None:
        target["max_tokens"] = int(spec["max_tokens"])
    if overwrite_prompts and spec.get("system_prompt"):
        target["system_prompt"] = _text_value(spec["system_prompt"])
    if apply_models:
        _apply_safe_model_fields(target, spec)


def _apply_safe_model_fields(target: Dict[str, Any], spec: Mapping[str, Any]) -> None:
    if spec.get("model"):
        target["model"] = str(spec["model"])
    dec = spec.get("decision_llm")
    if isinstance(dec, Mapping):
        existing_dec = target.get("decision_llm")
        merged = copy.deepcopy(dict(existing_dec)) if isinstance(existing_dec, dict) else {}
        for field in ("enabled", "backend", "model", "threshold", "timeout"):
            if field in dec and dec[field] is not None:
                merged[field] = dec[field]
        target["decision_llm"] = merged


def _build_new_agent_block(spec: Mapping[str, Any], *, apply_models: bool) -> Dict[str, Any]:
    block: Dict[str, Any] = {
        "name": str(spec.get("name") or "Agent"),
        "role": str(spec.get("role") or "Specialist"),
        "enabled": bool(spec.get("enabled", True)),
        "debate_priority": int(spec.get("debate_priority") or 100),
        "debate_stance": str(spec.get("debate_stance") or "neutral"),
        "allowed_mcp_servers": list(spec.get("allowed_mcp_servers") or []),
        "allowed_skills": list(spec.get("allowed_skills") or []),
        "allowed_modalities": list(spec.get("allowed_modalities") or []),
    }
    if spec.get("card_color"):
        block["card_color"] = str(spec["card_color"])
    if spec.get("icon"):
        block["icon"] = str(spec["icon"])
    if spec.get("temperature") is not None:
        block["temperature"] = float(spec["temperature"])
    if spec.get("max_tokens") is not None:
        block["max_tokens"] = int(spec["max_tokens"])
    if spec.get("system_prompt"):
        block["system_prompt"] = _text_value(spec["system_prompt"])
    if spec.get("peer_consultation"):
        block["peer_consultation"] = copy.deepcopy(dict(spec["peer_consultation"]))
    if apply_models:
        _apply_safe_model_fields(block, spec)
    for secret_key in _PROTECTED_CONNECTION_FIELDS:
        block.pop(secret_key, None)
    return block


def _apply_agent_tool_security(
    data: Dict[str, Any], agent_sec: Optional[Mapping[str, Mapping[str, Any]]],
) -> List[str]:
    if not agent_sec:
        return []
    sec_section = _section(data, "tool_security")
    agents_sec = sec_section.get("agents")
    if not isinstance(agents_sec, dict):
        agents_sec = {}
        sec_section["agents"] = agents_sec
    applied: List[str] = []
    for key, raw in agent_sec.items():
        clean_key = _require_key(key, "에이전트 키")
        if "allow" in raw:
            raise ConfigEditError("에이전트별 도구 보안에는 allow 규칙을 지정할 수 없습니다.")
        entry: Dict[str, Any] = {}
        if raw.get("mode"):
            entry["mode"] = str(raw["mode"])
        deny = _valid_rules(list(raw.get("deny") or []))
        ask = _valid_rules(list(raw.get("ask") or []))
        if deny:
            entry["deny"] = deny
        if ask:
            entry["ask"] = ask
        if entry:
            agents_sec[clean_key] = entry
            applied.append(clean_key)
    return applied


def _enable_mcp_and_skills(
    data: Dict[str, Any], enable_mcp: Sequence[str], enable_skills: Sequence[str],
) -> Tuple[List[str], List[str]]:
    enabled_mcp: List[str] = []
    servers = data.get("mcp_servers")
    if isinstance(servers, dict):
        for name in enable_mcp:
            entry = servers.get(name)
            if isinstance(entry, dict) and not bool(entry.get("enabled", True)):
                entry["enabled"] = True
                enabled_mcp.append(name)

    enabled_skills: List[str] = []
    skills = data.get("skills")
    if isinstance(skills, dict) and isinstance(skills.get("disabled"), list) and enable_skills:
        want = set(enable_skills)
        before = list(skills["disabled"])
        after = [s for s in before if s not in want]
        if len(after) != len(before):
            skills["disabled"] = after
            enabled_skills = [s for s in before if s in want]
    return enabled_mcp, enabled_skills


def apply_preset_to_conf_file(
    config_path: str | Path = DEFAULT_CONFIG_PATH,
    *,
    agents: Mapping[str, Mapping[str, Any]],
    disable_other_agents: bool = False,
    overwrite_prompts: bool = True,
    apply_models: bool = False,
    enable_mcp: Sequence[str] = (),
    enable_skills: Sequence[str] = (),
    agent_tool_security: Optional[Mapping[str, Mapping[str, Any]]] = None,
    security_tighten: Optional[Mapping[str, Sequence[str]]] = None,
) -> Dict[str, Any]:
    """토론 프리셋을 단일 트랜잭션으로 `conf.json`에 적용하고 변경 직전 백업을 반환합니다."""
    clean_agents = {_require_key(k, "에이전트 키"): dict(v) for k, v in agents.items()}
    sec_rules = _validate_pack_security_rules(security_tighten)

    path = Path(config_path)
    updated: List[str] = []
    created: List[str] = []
    disabled: List[str] = []

    with _editing(path) as edit:
        backup = _snapshot_backup(edit.data)
        conf_agents = _section(edit.data, "agents")

        for key, spec in clean_agents.items():
            if key in conf_agents and isinstance(conf_agents[key], dict):
                _apply_agent_update(
                    conf_agents[key], spec,
                    overwrite_prompts=overwrite_prompts, apply_models=apply_models,
                )
                updated.append(key)
            elif key != ORCHESTRATOR_KEY:
                conf_agents[key] = _build_new_agent_block(spec, apply_models=apply_models)
                created.append(key)

        if disable_other_agents:
            for key, block in conf_agents.items():
                if key == ORCHESTRATOR_KEY or key in clean_agents or not isinstance(block, dict):
                    continue
                if bool(block.get("enabled", True)):
                    block["enabled"] = False
                    disabled.append(key)

        enabled_mcp, enabled_skills = _enable_mcp_and_skills(edit.data, enable_mcp, enable_skills)
        added_security = _apply_security_changes(edit.data, sec_rules, path)
        applied_agent_sec = _apply_agent_tool_security(edit.data, agent_tool_security)
        _validate_whole(edit.data)

    return {
        "backup": backup,
        "updated_agents": updated,
        "created_agents": created,
        "disabled_agents": disabled,
        "enabled_mcp": enabled_mcp,
        "enabled_skills": enabled_skills,
        "added_security": added_security,
        "agent_tool_security": applied_agent_sec,
        "restart_mcp": bool(enabled_mcp),
    }


def restore_preset_backup_to_conf_file(
    config_path: str | Path,
    backup: Mapping[str, Any],
) -> Dict[str, Any]:
    """프리셋 적용 직전에 찍어 둔 백업 스냅샷으로 `conf.json`을 복구합니다."""
    if not isinstance(backup, Mapping) or not isinstance(backup.get("agents"), Mapping):
        raise ConfigEditError("복구할 백업 스냅샷 형식이 올바르지 않습니다.")
    path = Path(config_path)
    mcp_changed = False

    with _editing(path) as edit:
        edit.data["agents"] = copy.deepcopy(dict(backup["agents"]))
        servers = edit.data.get("mcp_servers")
        if isinstance(servers, dict) and isinstance(backup.get("mcp_enabled"), Mapping):
            for name, was_enabled in backup["mcp_enabled"].items():
                entry = servers.get(name)
                if isinstance(entry, dict) and bool(entry.get("enabled", True)) != bool(was_enabled):
                    entry["enabled"] = bool(was_enabled)
                    mcp_changed = True
        if backup.get("has_skills_section") and backup.get("skills_disabled") is not None:
            _section(edit.data, "skills")["disabled"] = list(backup["skills_disabled"])
        if backup.get("tool_security") is None:
            edit.data.pop("tool_security", None)
        else:
            edit.data["tool_security"] = copy.deepcopy(backup["tool_security"])
        _validate_whole(edit.data)

    return {"restored": True, "restart_mcp": mcp_changed}
