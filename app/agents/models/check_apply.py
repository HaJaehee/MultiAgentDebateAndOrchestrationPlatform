"""모델 적합성 점검(ADR-054)의 권장 설정을 conf.json 에 반영합니다. 사용자가 '적용' 을 눌렀을 때만 부릅니다 (ADR-056)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, List, Optional

from app.agents.models.check import uses_of
from app.agents.models.check_profile import SET_DROP_IMAGE, SET_MAX_CONTEXT_WINDOW, SET_MAX_TOKENS, SET_TOOL_LOADING
from app.agents.models.status import collect_targets
from app.config import (
    DEFAULT_CONFIG_PATH,
    RootConfig,
    active_config_path,
    get_config,
    set_agent_allowed_modalities_in_conf_file,
    set_agent_limits_in_conf_file,
    set_tool_loading_enabled_in_conf_file,
)


# ---------------------------------------------------------------- 권고 적용

APPLICABLE_SETTINGS = (SET_MAX_CONTEXT_WINDOW, SET_MAX_TOKENS, SET_TOOL_LOADING, SET_DROP_IMAGE)


def apply_suggestion(
    target_id: str,
    setting: str,
    value: Any,
    config: Optional[RootConfig] = None,
    *,
    config_path: Optional[str | Path] = None,
) -> List[str]:
    """권장 설정 하나를 conf.json에 반영합니다. 변경된 내역을 한 줄씩 반환하며, 바꿀 항목이 없으면 빈 목록을 반환합니다.

    점검 시 자동으로 호출되지 않고, 사용자가 `적용` 버튼을 눌렀을 때만 실행됩니다(ADR-056).

    - `max_context_window`: 이 연결을 사용하는 에이전트 중 설정값이 `value`보다 큰 항목만 `value`로 낮춥니다.
    - `max_tokens`: 이 연결을 사용하는 에이전트 중 설정값이 `value`보다 작은 항목만 `value`로 높입니다.
    - `allowed_modalities.image`: 이 연결을 사용하는 에이전트의 입력 모달리티에서 이미지를 제외합니다.
    - `tool_loading.enabled`: 전역 설정이므로 다른 모델을 쓰는 에이전트에도 함께 적용됩니다.

    에이전트 설정은 새 대화부터 반영됩니다(진행 중인 잠긴 대화는 시작 시점의 설정으로 계속 실행됩니다).
    """
    if setting not in APPLICABLE_SETTINGS:
        raise ValueError(f"적용할 수 없는 설정입니다: {setting}")
    config = config or get_config()
    path = Path(config_path) if config_path is not None else (active_config_path() or Path(DEFAULT_CONFIG_PATH))
    if setting == SET_TOOL_LOADING:
        wanted = bool(value)
        if config.tool_loading.enabled == wanted:
            return []
        set_tool_loading_enabled_in_conf_file(wanted, path)
        return [f"tool_loading.enabled → {'true' if wanted else 'false'} (전역: 모든 에이전트)"]

    target = next((t for t in collect_targets(config) if t.id == target_id), None)
    if target is None:
        raise ValueError("설정에서 해당 연결을 찾을 수 없습니다. 설정이 변경되었다면 다시 점검해 주세요.")
    changed: List[str] = []
    for use in uses_of(target, config):
        if setting == SET_MAX_CONTEXT_WINDOW and use.max_context_window > int(value):
            set_agent_limits_in_conf_file(use.key, max_context_window=int(value), config_path=path)
            changed.append(f"{use.name}: max_context_window {use.max_context_window:,} → {int(value):,}")
        elif setting == SET_MAX_TOKENS and use.max_tokens < int(value):
            set_agent_limits_in_conf_file(use.key, max_tokens=int(value), config_path=path)
            changed.append(f"{use.name}: max_tokens {use.max_tokens:,} → {int(value):,}")
        elif setting == SET_DROP_IMAGE and use.takes_images:
            kept = [m for m in config.agents[use.key].allowed_modalities if m != "image"]
            set_agent_allowed_modalities_in_conf_file(use.key, kept, path)
            changed.append(f"{use.name}: 입력 모달리티에서 image 제외")
    return changed
