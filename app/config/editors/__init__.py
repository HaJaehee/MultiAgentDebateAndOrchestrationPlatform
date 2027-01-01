"""화면에서 고친 구성을 conf.json 에 되쓰는 편집기.

디스크에 쓰기 **전에** 입력값과 스키마를 검증하므로, 잘못된 입력 때문에 불완전한 파일이 남지 않습니다.
주석 키(`//`)와 환경 변수 참조(`${VAR}`)는 원형 그대로 보존합니다. 주제별로 나뉩니다.

- `_base` — 공통 틀(`_editing`: 읽기 → 고치기 → 쓰기 → 다시 읽기), `ConfigEditError`, 이름·값 규칙
- `sections` — 에이전트 밖의 전역 섹션: MCP 서버, 도구 보안 규칙, 도구 지연 로딩, 스킬 켜기·끄기
- `agent_entries` — 이미 있는 에이전트 블록 고치기·지우기·순서·진영·허용 도구
- `new_agents` — 새 에이전트 블록 만들기와 추가, 라이브러리 블록 복사, 상속 기본값
- `model_settings` — System 2 연결 항목과 System 1 결정 LLM
"""

from app.config.editors._base import (
    ConfigEditError,
    SKILL_NAME_PATTERN,
)
from app.config.editors.sections import (
    add_mcp_server_to_conf_file,
    add_tool_security_rules_to_conf_file,
    remove_mcp_server_from_conf_file,
    remove_tool_security_rule_from_conf_file,
    replace_tool_security_rule_in_conf_file,
    set_mcp_server_enabled_in_conf_file,
    set_skill_enabled_in_conf_file,
    set_tool_loading_enabled_in_conf_file,
)
from app.config.editors.agent_entries import (
    read_raw_agent_entry,
    remove_agent_from_conf_file,
    set_agent_allowed_mcp_servers_in_conf_file,
    set_agent_allowed_modalities_in_conf_file,
    set_agent_allowed_skills_in_conf_file,
    set_agent_debate_order_in_conf_file,
    set_agent_debate_stance_in_conf_file,
    set_agent_enabled_in_conf_file,
    set_agent_limits_in_conf_file,
    set_agent_peer_consultation_in_conf_file,
    update_agent_appearance_in_conf_file,
    update_agent_persona_in_conf_file,
)
from app.config.editors.new_agents import (
    add_agent_blocks_to_conf_file,
    add_agent_to_conf_file,
    add_agents_to_conf_file,
    agent_defaults_from_llm,
    prune_agent_overrides,
)
from app.config.editors.model_settings import (
    DECISION_LLM_FIELDS,
    SYSTEM2_SWITCHABLE_FIELDS,
    set_agent_model_settings_in_conf_file,
)
from app.config.editors.pack_tx import (
    TIGHTEN_SECURITY_EFFECTS,
    apply_pack_to_conf_file,
    remove_pack_from_conf_file,
)
from app.config.editors.preset_tx import (
    apply_preset_to_conf_file,
    restore_preset_backup_to_conf_file,
)

__all__ = [
    "ConfigEditError",
    "DECISION_LLM_FIELDS",
    "SKILL_NAME_PATTERN",
    "SYSTEM2_SWITCHABLE_FIELDS",
    "TIGHTEN_SECURITY_EFFECTS",
    "add_agent_blocks_to_conf_file",
    "add_agent_to_conf_file",
    "add_agents_to_conf_file",
    "add_mcp_server_to_conf_file",
    "add_tool_security_rules_to_conf_file",
    "agent_defaults_from_llm",
    "apply_pack_to_conf_file",
    "apply_preset_to_conf_file",
    "prune_agent_overrides",
    "read_raw_agent_entry",
    "remove_agent_from_conf_file",
    "remove_mcp_server_from_conf_file",
    "remove_pack_from_conf_file",
    "remove_tool_security_rule_from_conf_file",
    "replace_tool_security_rule_in_conf_file",
    "restore_preset_backup_to_conf_file",
    "set_agent_allowed_mcp_servers_in_conf_file",
    "set_agent_allowed_modalities_in_conf_file",
    "set_agent_allowed_skills_in_conf_file",
    "set_agent_debate_order_in_conf_file",
    "set_agent_debate_stance_in_conf_file",
    "set_agent_enabled_in_conf_file",
    "set_agent_limits_in_conf_file",
    "set_agent_model_settings_in_conf_file",
    "set_agent_peer_consultation_in_conf_file",
    "set_mcp_server_enabled_in_conf_file",
    "set_skill_enabled_in_conf_file",
    "set_tool_loading_enabled_in_conf_file",
    "update_agent_appearance_in_conf_file",
    "update_agent_persona_in_conf_file",
]
