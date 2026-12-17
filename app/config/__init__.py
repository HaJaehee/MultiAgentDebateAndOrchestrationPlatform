"""설정 패키지: conf.json을 읽고 검증하며, 화면에서 수정한 값을 다시 저장합니다.

conf.json은 표준 라이브러리 `json`만으로 읽고 쓸 수 있는 JSON 파일입니다. 표준 JSON에 없는 두 가지는
자체 규칙으로 처리합니다 — `//`로 시작하는 키는 주석으로 간주해 파싱 시 제거하고, `system_prompt` 같은
여러 줄 텍스트는 문자열 배열로 작성하면 줄바꿈으로 결합합니다. `${VAR}` 및 `${VAR:-기본값}` 구문은
환경 변수 값으로 치환합니다.

- `env` — `.env` 로드·재로드와 환경 변수 치환 (패키지 임포트 시 가장 먼저 실행됨)
- `paths` — 프로젝트 루트, 데이터 폴더, 작업 공간, 에이전트 아이콘 경로
- `schema` — 설정 스키마 모델 (Pydantic). 최상위 섹션마다 모듈 하나 (`schema/__init__.py` 에 목록)
- `loader` — 설정 파일 입출력과 싱글턴 `get_config`
- `editors` — 에이전트·MCP 서버·스킬·도구 보안 규칙을 conf.json에 반영

이 모듈에서 내보내는 심볼이 설정 패키지의 공개 API이며, 애플리케이션 내부 모듈은 이를 통해 참조합니다.
"""

from app.config.env import DotenvReload, env_number, join_text_lines, reload_dotenv, resolve_env_vars
from app.config.paths import (
    DEFAULT_CONFIG_PATH,
    ICON_EXTENSIONS,
    MAX_ICON_BYTES,
    resolve_agent_icon,
    resolve_workspace_dir,
    store_agent_icon,
    strip_extended_path_prefix,
)
from app.config.schema.agent import (
    DEBATE_STANCES,
    DEFAULT_DEBATE_PRIORITY,
    DEFAULT_PEER_TOOL_ITERATIONS,
    DEFAULT_SUB_DEBATE_ROUNDS,
    INPUT_MODALITIES,
    MAX_SUB_DEBATE_ROUNDS,
    AgentConfig,
    PeerConsultationConfig,
    clamp_sub_debate_rounds,
    system2_endpoint_known,
)
from app.config.schema.decision import (
    DECISION_BACKENDS,
    check_decision_backend,
    decision_env_prefix,
    DEFAULT_DECISION_THRESHOLD,
    DEFAULT_DECISION_TIMEOUT,
    DEFAULT_JEV_API_BASE,
    DEFAULT_JEV_MODEL,
    DEFAULT_LAYA_MODEL,
    DecisionLLMConfig,
)
from app.config.schema.features import (
    PlanApprovalConfig,
    ProjectInstructionsConfig,
    PluginsConfig,
    ToolLoadingConfig,
    ToolOutputCompactionConfig,
    TrialConfig,
)
from app.config.schema.llm import TOOL_ITERATION_CEILING, LLMConfig, SequentialThinkingConfig
from app.config.schema.mcp import MCPServerConfig
from app.config.schema.root import BARE_KEY_PATTERN, RootConfig
from app.config.schema.server import AppConfig
from app.config.schema.tool_security import DEFAULT_TOOL_DENY_RULES, FIXED_TOOL_ASK_RULES, ToolSecurityConfig
from app.config.loader import (
    active_config_path,
    get_config,
    load_config,
    read_conf_file,
    strip_comment_keys,
    write_conf_file,
)
from app.config.editors import (
    DECISION_LLM_FIELDS,
    ConfigEditError,
    SKILL_NAME_PATTERN,
    SYSTEM2_SWITCHABLE_FIELDS,
    add_agent_blocks_to_conf_file,
    add_agent_to_conf_file,
    add_agents_to_conf_file,
    add_mcp_server_to_conf_file,
    add_tool_security_rules_to_conf_file,
    agent_defaults_from_llm,
    prune_agent_overrides,
    read_raw_agent_entry,
    remove_agent_from_conf_file,
    remove_mcp_server_from_conf_file,
    remove_tool_security_rule_from_conf_file,
    replace_tool_security_rule_in_conf_file,
    set_agent_allowed_mcp_servers_in_conf_file,
    set_agent_allowed_modalities_in_conf_file,
    set_agent_allowed_skills_in_conf_file,
    set_agent_debate_order_in_conf_file,
    set_agent_debate_stance_in_conf_file,
    set_agent_enabled_in_conf_file,
    set_agent_limits_in_conf_file,
    set_agent_model_settings_in_conf_file,
    set_agent_peer_consultation_in_conf_file,
    set_mcp_server_enabled_in_conf_file,
    set_skill_enabled_in_conf_file,
    set_tool_loading_enabled_in_conf_file,
    update_agent_appearance_in_conf_file,
    update_agent_persona_in_conf_file,
)

__all__ = [
    "BARE_KEY_PATTERN",
    "ConfigEditError",
    "DEBATE_STANCES",
    "DECISION_BACKENDS",
    "DECISION_LLM_FIELDS",
    "check_decision_backend",
    "decision_env_prefix",
    "INPUT_MODALITIES",
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_DEBATE_PRIORITY",
    "DEFAULT_DECISION_THRESHOLD",
    "DEFAULT_DECISION_TIMEOUT",
    "DEFAULT_JEV_API_BASE",
    "DEFAULT_JEV_MODEL",
    "DEFAULT_LAYA_MODEL",
    "DEFAULT_PEER_TOOL_ITERATIONS",
    "DEFAULT_SUB_DEBATE_ROUNDS",
    "DEFAULT_TOOL_DENY_RULES",
    "FIXED_TOOL_ASK_RULES",
    "ICON_EXTENSIONS",
    "MAX_ICON_BYTES",
    "MAX_SUB_DEBATE_ROUNDS",
    "SYSTEM2_SWITCHABLE_FIELDS",
    "clamp_sub_debate_rounds",
    "SKILL_NAME_PATTERN",
    "TOOL_ITERATION_CEILING",
    "AgentConfig",
    "system2_endpoint_known",
    "AppConfig",
    "DecisionLLMConfig",
    "DotenvReload",
    "LLMConfig",
    "MCPServerConfig",
    "PeerConsultationConfig",
    "PlanApprovalConfig",
    "ProjectInstructionsConfig",
    "PluginsConfig",
    "RootConfig",
    "SequentialThinkingConfig",
    "ToolLoadingConfig",
    "ToolOutputCompactionConfig",
    "ToolSecurityConfig",
    "TrialConfig",
    "active_config_path",
    "add_agent_blocks_to_conf_file",
    "add_agent_to_conf_file",
    "add_agents_to_conf_file",
    "add_mcp_server_to_conf_file",
    "add_tool_security_rules_to_conf_file",
    "agent_defaults_from_llm",
    "get_config",
    "join_text_lines",
    "load_config",
    "prune_agent_overrides",
    "read_conf_file",
    "read_raw_agent_entry",
    "reload_dotenv",
    "env_number",
    "remove_agent_from_conf_file",
    "remove_mcp_server_from_conf_file",
    "remove_tool_security_rule_from_conf_file",
    "replace_tool_security_rule_in_conf_file",
    "resolve_agent_icon",
    "resolve_env_vars",
    "resolve_workspace_dir",
    "set_agent_allowed_mcp_servers_in_conf_file",
    "set_agent_allowed_modalities_in_conf_file",
    "set_agent_limits_in_conf_file",
    "set_tool_loading_enabled_in_conf_file",
    "set_agent_allowed_skills_in_conf_file",
    "set_agent_debate_order_in_conf_file",
    "set_agent_debate_stance_in_conf_file",
    "set_agent_enabled_in_conf_file",
    "set_agent_model_settings_in_conf_file",
    "set_agent_peer_consultation_in_conf_file",
    "set_mcp_server_enabled_in_conf_file",
    "set_skill_enabled_in_conf_file",
    "store_agent_icon",
    "strip_comment_keys",
    "strip_extended_path_prefix",
    "update_agent_appearance_in_conf_file",
    "update_agent_persona_in_conf_file",
    "write_conf_file",
]
