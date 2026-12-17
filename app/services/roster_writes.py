"""로스터의 conf.json 쓰기: 화면의 조작 하나가 이름 있는 쓰기 하나입니다.

실패는 예외로 올라갑니다. 예외를 알림으로 바꾸고 실행 중인 앱에 반영하는 일은 `roster_apply.RosterApply` 가,
쓰기 전 잠금 판정은 `roster_reads` 가 맡습니다. 모든 쓰기는 지금 앱이 읽은 설정 파일(`roster_reads.conf_path`, 시험은 이 이름 하나를 바꿔 끼웁니다)에 합니다.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.agents.library import LibraryAgent, pool_block
from app.config import (
    DEFAULT_TOOL_DENY_RULES,
    add_agent_blocks_to_conf_file,
    add_agent_to_conf_file,
    add_mcp_server_to_conf_file,
    add_tool_security_rules_to_conf_file,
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
    set_agent_model_settings_in_conf_file,
    set_agent_peer_consultation_in_conf_file,
    set_mcp_server_enabled_in_conf_file,
    set_skill_enabled_in_conf_file,
    update_agent_appearance_in_conf_file,
    update_agent_persona_in_conf_file,
)
from app.services import roster_reads


class RosterWrites:
    """conf.json 의 이름 있는 쓰기. 에이전트, MCP 서버, 스킬, 도구 보안 규칙."""

    # ------------------------------------------------------------ 에이전트

    @staticmethod
    def set_agent_enabled(agent_key: str, enabled: bool) -> None:
        set_agent_enabled_in_conf_file(agent_key, enabled, roster_reads.conf_path())

    @staticmethod
    def remove_agent(agent_key: str) -> None:
        remove_agent_from_conf_file(agent_key, roster_reads.conf_path())

    @staticmethod
    def add_agent(key: str, name: str, role: str, **fields: Any) -> None:
        add_agent_to_conf_file(key, name, role, config_path=roster_reads.conf_path(), **fields)

    @staticmethod
    def copy_from_library(items: Sequence[Tuple[LibraryAgent, str]]) -> None:
        """라이브러리에서 선택한 에이전트를 (에이전트, 풀에서 사용할 키) 목록대로 한 번에 추가합니다."""
        keys = [key for _, key in items]
        repeated = sorted({key for key in keys if keys.count(key) > 1})
        if repeated:
            raise ValueError(f"동일한 키가 두 번 이상 포함되어 있습니다: {', '.join(repeated)}")
        add_agent_blocks_to_conf_file({key: pool_block(agent) for agent, key in items}, roster_reads.conf_path())

    @staticmethod
    def save_persona(
        agent_key: str, name: str, role: str, system_prompt: str,
        card_color: Optional[str], icon: Optional[str],
    ) -> None:
        """인격(이름·역할·시스템 프롬프트)과 겉모습을 적습니다. 파일에 없는 에이전트이면 블록을 만듭니다.

        인격을 먼저 적어야 이 대화에만 있던 에이전트의 `agents.<키>` 블록이 생기고, 겉모습이 그 위에 얹힙니다.
        """
        path = roster_reads.conf_path()
        update_agent_persona_in_conf_file(agent_key, name, role, system_prompt, path)
        update_agent_appearance_in_conf_file(agent_key, card_color, icon, path)

    @staticmethod
    def set_debate_order(keys: List[str]) -> None:
        set_agent_debate_order_in_conf_file(keys, roster_reads.conf_path())

    @staticmethod
    def set_debate_stance(agent_key: str, stance: str) -> None:
        set_agent_debate_stance_in_conf_file(agent_key, stance, roster_reads.conf_path())

    @staticmethod
    def set_agent_tools(agent_key: str, servers: List[str]) -> None:
        set_agent_allowed_mcp_servers_in_conf_file(agent_key, servers, roster_reads.conf_path())

    @staticmethod
    def set_agent_peer_consultation(agent_key: str, targets: Optional[List[str]], max_iterations: int) -> None:
        set_agent_peer_consultation_in_conf_file(agent_key, targets, max_iterations, roster_reads.conf_path())

    @staticmethod
    def set_agent_skills(agent_key: str, skills: List[str]) -> None:
        set_agent_allowed_skills_in_conf_file(agent_key, skills, roster_reads.conf_path())

    @staticmethod
    def set_agent_modalities(agent_key: str, modalities: List[str]) -> None:
        set_agent_allowed_modalities_in_conf_file(agent_key, modalities, roster_reads.conf_path())

    @staticmethod
    def set_agent_model_settings(
        agent_key: str,
        decision_llm: Optional[Dict[str, Any]] = None,
        *,
        clear_decision_api_key: bool = False,
        system2_overrides: Optional[Dict[str, Any]] = None,
        clear_system2_fields: Optional[List[str]] = None,
    ) -> None:
        set_agent_model_settings_in_conf_file(
            agent_key,
            decision_llm=decision_llm,
            clear_decision_api_key=clear_decision_api_key,
            system2_overrides=system2_overrides,
            clear_system2_fields=clear_system2_fields,
            config_path=roster_reads.conf_path(),
        )

    # ------------------------------------------------------------ MCP 서버와 스킬

    @staticmethod
    def set_mcp_enabled(server_name: str, enabled: bool) -> None:
        set_mcp_server_enabled_in_conf_file(server_name, enabled, roster_reads.conf_path())

    @staticmethod
    def add_local_mcp_server(name: str, command: str, args: List[str], env: Dict[str, str], enabled: bool) -> None:
        add_mcp_server_to_conf_file(name, command, args, env, enabled, roster_reads.conf_path())

    @staticmethod
    def add_remote_mcp_server(name: str, url: str, headers: Dict[str, str], transport: str, enabled: bool) -> None:
        add_mcp_server_to_conf_file(
            name, enabled=enabled, config_path=roster_reads.conf_path(), url=url, headers=headers, transport=transport,
        )

    @staticmethod
    def remove_mcp_server(server_name: str) -> None:
        remove_mcp_server_from_conf_file(server_name, roster_reads.conf_path())

    @staticmethod
    def set_skill_enabled(skill_name: str, enabled: bool) -> None:
        set_skill_enabled_in_conf_file(skill_name, enabled, roster_reads.conf_path())

    # ------------------------------------------------------------ 도구 보안 규칙

    @staticmethod
    def add_tool_rule(effect: str, rule: str) -> bool:
        """전역 도구 보안 규칙을 추가합니다. 이미 존재하는 규칙이면 False를 반환합니다."""
        return bool(add_tool_security_rules_to_conf_file(effect, [rule], roster_reads.conf_path()))

    @staticmethod
    def remove_tool_rule(effect: str, rule: str) -> bool:
        return remove_tool_security_rule_from_conf_file(effect, rule, roster_reads.conf_path())

    @staticmethod
    def replace_tool_rule(effect: str, old_rule: str, new_rule: str) -> bool:
        return replace_tool_security_rule_in_conf_file(effect, old_rule, new_rule, roster_reads.conf_path())

    @staticmethod
    def restore_default_deny_rules() -> List[str]:
        """삭제된 내장 기본 차단(Deny) 규칙들을 복원합니다. 기존 사용자 규칙은 보존되며 복원된 규칙 목록을 반환합니다."""
        return add_tool_security_rules_to_conf_file("deny", list(DEFAULT_TOOL_DENY_RULES), roster_reads.conf_path())
