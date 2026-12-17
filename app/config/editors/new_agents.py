"""새 에이전트를 `agents` 에 더하는 편집기: 화면 입력으로 만든 블록(하나·여럿), 라이브러리 블록 복사,
그리고 전역 `llm` 에서 상속되는 값을 빼는 기본값 계산."""

import copy
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from pydantic import ValidationError

from app.config.env import resolve_env_vars
from app.config.loader import get_config, strip_comment_keys
from app.config.paths import DEFAULT_CONFIG_PATH
from app.config.schema.agent import DEBATE_STANCES, AgentConfig
from app.config.schema.llm import LLMConfig, is_blank
from app.config.schema.root import RootConfig
from app.common.names import ORCHESTRATOR_KEY
from app.config.editors._base import (
    ConfigEditError,
    _editing,
    _known_fields,
    _reject_unknown,
    _require_key,
    _same_value,
    _scalar_value,
    _section,
    _text_value,
    _where_and_why,
    require_skill_name,
)
from app.config.editors.model_settings import DECISION_LLM_FIELDS, _normalize_decision_llm_dict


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


def _require_stance(stance: str) -> None:
    if stance not in DEBATE_STANCES:
        raise ConfigEditError(
            f"'{stance}'은(는) 사용할 수 없는 진영입니다. "
            f"{' | '.join(DEBATE_STANCES)} 중에서 선택하세요."
        )


def _appearance(**values: Optional[str]) -> Dict[str, str]:
    """카드 외형 값 중 비어 있지 않은 것 (앞뒤 공백 제거)."""
    return {field: text for field, text in ((f, (v or "").strip()) for f, v in values.items()) if text}
