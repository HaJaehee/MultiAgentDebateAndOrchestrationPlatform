"""이미 있는 `agents.<key>` 블록을 고치는 편집기: 페르소나·외형, 켜기·삭제·발언 순서·진영,
허용 도구·스킬·모달, 동료 자문, 토큰 한도. 원문 읽기(`read_raw_agent_entry`)도 여기 있습니다."""

from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config.loader import read_conf_file, strip_comment_keys
from app.config.paths import DEFAULT_CONFIG_PATH
from app.config.schema.agent import (
    DEBATE_PRIORITY_STEP,
    DEBATE_STANCES,
    DEFAULT_PEER_TOOL_ITERATIONS,
    INPUT_MODALITIES,
)
from app.config.schema.llm import TOOL_ITERATION_CEILING
from app.common.names import ORCHESTRATOR_KEY
from app.config.editors._base import (
    ConfigEditError,
    _editing,
    _editing_agent,
    _entry,
    _number,
    _require_key,
    _section,
    _set_or_drop,
    _text_value,
    require_skill_name,
)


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
