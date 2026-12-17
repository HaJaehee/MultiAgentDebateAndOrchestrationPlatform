"""에이전트의 모델 설정 편집기: System 2 연결 항목과 System 1 결정 LLM(`decision_llm`).

새 에이전트 블록도 `decision_llm` 입력을 여기 `_normalize_decision_llm_dict` 로 검사합니다."""

from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from pydantic import ValidationError

from app.config.env import resolve_env_vars
from app.config.loader import is_comment_key, strip_comment_keys
from app.config.paths import DEFAULT_CONFIG_PATH
from app.config.schema.agent import AgentConfig
from app.config.schema.decision import (
    DEFAULT_DECISION_THRESHOLD,
    DEFAULT_DECISION_TIMEOUT,
    DecisionLLMConfig,
    check_decision_backend,
)
from app.config.schema.llm import is_blank
from app.config.editors._base import (
    ConfigEditError,
    _editing,
    _entry,
    _number,
    _reject_unknown,
    _require_key,
    _same_value,
    _where_and_why,
)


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
