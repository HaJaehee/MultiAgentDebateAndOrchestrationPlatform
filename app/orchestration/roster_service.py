"""로스터의 conf.json 구성 변경 및 세션 실행 중 잠금 정책을 처리하는 서비스 계층입니다 (UI 독립적).

UI 컴포넌트에서 비즈니스 로직을 분리하여 conf.json 조작, 런타임 상태 갱신, 세션 진행 상태에 따른 수정 가능 여부 검증을 담당합니다.
작업 결과는 `Notice` 모델로 반환되며 알림 렌더링 방식은 호출자(UI 계층)가 결정합니다.
이를 통해 UI 모킹 없이도 독립적인 단위 테스트가 가능합니다 (`tests/test_roster_service.py`).

DebateRunner, MCP 매니저, AgentPool 및 시스템 설정을 모두 참조할 수 있는 오케스트레이션 계층에 위치합니다.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.agents.library import LibraryAgent, LibraryView, pool_block, scan_library
from app.agents.pool import AgentPool, get_agent_pool, reload_agent_pool
from app.agents.skills import Skill, scan_skills, skills_root
from app.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_TOOL_DENY_RULES,
    DotenvReload,
    RootConfig,
    ToolSecurityConfig,
    active_config_path,
    add_agent_blocks_to_conf_file,
    add_agent_to_conf_file,
    add_mcp_server_to_conf_file,
    add_tool_security_rules_to_conf_file,
    get_config,
    read_conf_file,
    read_raw_agent_entry,
    reload_dotenv,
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
from app.database.session import get_session_factory
from app.common.errors import ConfigError, UserInputError
from app.mcp.manager import MCPManager
from app.mcp.pool import get_runtime_pool
from app.orchestration.run.runner import get_debate_runner
from app.orchestration.gates.tool_audit import AUDIT_PAGE_SIZE, BlockedCall, blocked_tool_calls
from app.common.security import TOKEN_ENV

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Notice:
    """사용자에게 전달할 알림 메시지 모델. `level`은 `positive`·`negative`·`warning`·`info` 중 하나입니다."""

    message: str
    level: str = "positive"
    multi_line: bool = False


@dataclass(frozen=True)
class ReloadResult:
    """설정 재로드 결과. 로드에 실패하면 `pool`이 None이며 기존 런타임 구성이 그대로 유지됩니다."""

    pool: Optional[AgentPool]
    notices: Tuple[Notice, ...]


def env_reload_notice(change: DotenvReload) -> Notice:
    """`.env` 재로드 결과를 요약 알림으로 생성합니다. 보안상 변수 이름만 포함합니다."""
    if not change.found:
        where = change.path or "프로젝트 폴더"
        return Notice(f".env 파일이 없습니다 ({where}). 기존 .env에서 불러왔던 변수를 제거했습니다.", "warning")
    if not change.any_change:
        return Notice(".env를 다시 불러왔습니다 — 변경된 변수 없음", "info")
    parts = []
    if change.added:
        parts.append("새 변수: " + ", ".join(change.added))
    if change.changed:
        parts.append("바뀐 값: " + ", ".join(change.changed))
    if change.removed:
        parts.append("지운 변수: " + ", ".join(change.removed))
    message = ".env를 다시 불러왔습니다 — " + " · ".join(parts)
    if TOKEN_ENV in change.added + change.changed + change.removed:
        # 접근 제어 미들웨어는 기동 시점의 토큰을 별도로 보유하므로 환경 변수 재로드만으로는 갱신되지 않습니다.
        message += f" · 원격 접속 토큰({TOKEN_ENV})은 이 버튼으로 변경되지 않습니다 — 접속 관리 창의 '① .env의 토큰 적용'을 사용하세요"
    return Notice(message, "positive", multi_line=True)


def agent_admin_lock_reason(running_reason: str, personas_locked: bool) -> str:
    """현재 에이전트 구성을 변경할 수 없는 사유를 반환합니다. 변경 가능한 경우 빈 문자열을 반환합니다.

    이 함수가 conf.json을 수정하는 모든 에이전트 관리 조작 — 추가·삭제·비활성화,
    디베이트 진영 배정, 발언 순서(드래그), 도구·스킬·모달리티·모델 설정 — 을 공통으로 제어합니다.
    따라서 안내 문구도 차단되는 조작 범위를 포괄해 안내합니다.

    잠금 조건은 두 가지입니다.

    1. **진행 중인 토론 존재**(`running_reason`): 에이전트 풀은 프로세스 전체가 단일 인스턴스를 공유하므로,
       어느 세션에서든 토론이 진행 중일 때 풀을 갱신하면 실행 중인 턴의 발언자 목록이 도중에 변경됩니다.
    2. **현재 세션의 토론 시작 여부**(`personas_locked`): 첫 발언과 함께 세션의 에이전트 구성이 스냅샷으로
       고정되므로, 전역 설정을 수정해도 현재 세션에는 반영되지 않습니다.
    """
    if running_reason:
        return running_reason
    if personas_locked:
        return (
            "본 세션은 이미 토론이 시작되어 에이전트 구성이 고정되었습니다. "
            "에이전트 추가·삭제, 진영, 발언 순서, 도구를 변경하시려면 새 세션을 "
            "시작하십시오."
        )
    return ""


class RosterService:
    """로스터가 바깥 세계(conf.json, 에이전트 풀, MCP 런타임, 러너)를 만나는 유일한 창구."""

    # ------------------------------------------------------------ 읽기

    @staticmethod
    def conf_path() -> str:
        """현재 애플리케이션에 로드된 설정 파일 경로를 반환합니다. 미지정 시 기본값을 반환합니다."""
        active = active_config_path()
        return str(active) if active is not None else DEFAULT_CONFIG_PATH

    @staticmethod
    def agent_pool() -> AgentPool:
        return get_agent_pool()

    @staticmethod
    def config() -> RootConfig:
        return get_config()

    @staticmethod
    def configured_agents() -> Dict[str, Any]:
        """conf.json에 정의된 전체 에이전트 구성을 조회합니다 (비활성화 에이전트 포함)."""
        try:
            return dict(get_config().agents)
        except ConfigError as e:  # 화면은 깨진 conf.json 으로 죽지 않아야 합니다
            logger.warning(f"Could not read agents from conf.json: {e}")
            return {}

    def raw_agent_entry(self, agent_key: str) -> Dict[str, Any]:
        """conf.json의 `agents.<key>` 원본(환경 변수 치환 전, 주석 키 제외)을 조회합니다."""
        try:
            return read_raw_agent_entry(agent_key, self.conf_path())
        except (ConfigError, UserInputError) as e:  # 깨진 conf.json, 키 형식이 틀린 에이전트
            logger.warning(f"Could not read raw agent entry '{agent_key}' from conf.json: {e}")
            return {}

    def raw_agents(self) -> Dict[str, Any]:
        """conf.json의 `agents` 원본 전체(환경 변수 치환 전)를 조회합니다. 모델 선택기가 기존 연결 후보를 수집할 때 사용합니다."""
        try:
            agents = read_conf_file(self.conf_path()).get("agents")
        except ConfigError as e:
            logger.warning(f"Could not read agents from conf.json: {e}")
            return {}
        return dict(agents) if isinstance(agents, dict) else {}

    @staticmethod
    def default_tool_mode() -> str:
        """현재 설정된 도구 보안 모드를 반환합니다. 오류 발생 시 안전한 기본값을 반환합니다."""
        try:
            return get_config().tool_security.mode
        except ConfigError:
            return "default"

    @staticmethod
    def tool_security() -> Optional[ToolSecurityConfig]:
        """현재 적용 중인 전역 도구 보안 설정을 조회합니다. 조회 실패 시 None을 반환합니다."""
        try:
            return get_config().tool_security
        except ConfigError as e:  # 화면은 깨진 conf.json 으로 죽지 않아야 합니다
            logger.warning(f"Could not read tool_security from conf.json: {e}")
            return None

    @staticmethod
    async def blocked_calls(
        session_id: Optional[str] = None, decision: str = "", limit: int = AUDIT_PAGE_SIZE,
    ) -> Tuple[List[BlockedCall], int]:
        """보안 감사 탭의 목록 (`app.orchestration.gates.tool_audit`)."""
        return await blocked_tool_calls(get_session_factory(), session_id=session_id, decision=decision, limit=limit)

    @staticmethod
    async def project_instructions_status(workspace: Any, session_on: bool) -> Dict[str, Any]:
        """작업 공간 AGENTS.md 의 승인 상태 (ADR-064). 로스터의 작업 공간 줄이 보여 줍니다."""
        from app.orchestration import project_instructions

        async with get_session_factory()() as db:
            return await project_instructions.status_for(db, workspace, session_on)

    @staticmethod
    def runtime(workspace: Any) -> Optional[MCPManager]:
        """현재 대화의 작업 공간에 바인딩된 MCP 런타임을 반환하며, 아직 기동되지 않았으면 None을 반환합니다.

        **이미 실행 중인 런타임만 조회합니다**(`pool.get`). 화면 렌더링만으로 서버 프로세스를 기동하면
        세션을 전환할 때마다 불필요한 프로세스 묶음이 생성되기 때문입니다.

        런타임이 없을 때 기본 런타임으로 대체하지 **않습니다.** 기본 런타임의 상태를 대신 표시하면
        실제로는 아직 기동되지 않은 작업 공간의 서버가 연결된 것처럼 잘못 표시되기 때문입니다.
        """
        return get_runtime_pool().get(workspace)

    def mcp_view(self, workspace: Any) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """`(현재 작업 공간 런타임의 서버별 연결 상태, conf.json의 서버 설정)`을 반환합니다. 조회 실패 시 빈 딕셔너리를 반환합니다."""
        try:
            runtime = self.runtime(workspace)
            status = runtime.connection_status() if runtime is not None else {}
            return status, get_config().mcp_servers
        except Exception as e:  # noqa: BLE001 - 화면은 설정 오류로 중단되지 않아야 합니다
            logger.warning(f"Could not read MCP status: {e}")
            return {}, {}

    def runtime_status(self, workspace: Any) -> Optional[Dict[str, Any]]:
        """현재 작업 공간 런타임의 서버별 상태를 반환하며, 조회 실패 시 None을 반환합니다(주기적 갱신 비교에서 건너뜀)."""
        try:
            runtime = self.runtime(workspace)
            return runtime.connection_status() if runtime is not None else {}
        except Exception as e:  # noqa: BLE001 - 화면 갱신이 설정 오류로 중단되지 않도록 함
            logger.debug(f"Could not read MCP status for the refresh check: {e}")
            return None

    @staticmethod
    def skills_view() -> Tuple[List[Skill], Optional[Path]]:
        """`(스킬 목록, 스킬 루트 경로)`를 반환하며, 조회 실패 시 `([], None)`을 반환합니다."""
        try:
            return scan_skills(), skills_root()
        except Exception as e:  # noqa: BLE001 - 화면은 설정 오류로 중단되지 않아야 합니다
            logger.warning(f"Could not read skills: {e}")
            return [], None

    @staticmethod
    async def library_view() -> LibraryView:
        """에이전트 라이브러리 (`agent_library/*.json`). 파일이 많아도 화면이 멈추지 않도록 별도 스레드에서 읽습니다."""
        return await asyncio.to_thread(scan_library)

    def pool_keys(self) -> List[str]:
        """conf.json의 `agents`에 현재 등록된 키 목록 (비활성화된 에이전트 포함)."""
        return list(self.configured_agents())

    @staticmethod
    def mcp_fingerprint() -> Dict[str, Any]:
        """현재 활성화된 MCP 서버 구성 지문을 반환합니다. 값이 변경되면 서버 프로세스를 재시작해야 합니다."""
        try:
            servers = get_config().enabled_mcp_servers
        except ConfigError:
            return {}
        return {
            name: (cfg.command, tuple(cfg.args), tuple(sorted(cfg.env.items())))
            for name, cfg in servers.items()
        }

    # ------------------------------------------------------------ 잠금

    @staticmethod
    def running_debate_lock_reason() -> str:
        """현재 진행 중인 토론으로 인해 MCP 구성을 변경할 수 없는 사유를 반환합니다. 변경 가능한 경우 빈 문자열을 반환합니다.

        서버 프로세스는 작업 공간마다 분리되지만, **실행 구성 자체는 여전히 `conf.json`
        하나로 결정됩니다.** 서버 설정을 변경하면 실행 중인 런타임 전체를 재시작해야 하며
        (`pool.reload_all`), 진행 중인 토론은 도중에 도구가 끊기거나 변경된 구성의 서버와
        통신하게 됩니다. 따라서 어느 세션이든 토론이 하나라도 진행 중이면 구성을 잠급니다.
        """
        running = get_debate_runner().running_sessions()
        if not running:
            return ""
        return (
            f"토론이 진행 중인 대화가 {len(running)}개 있습니다. MCP 서버 구성은 "
            f"conf.json 파일로 전체 작업 공간을 일괄 설정하므로, 모든 토론이 "
            f"종료되거나 정지되어 최종 산출물이 생성된 후에 변경할 수 있습니다."
        )

    @staticmethod
    def is_running(session_id: str) -> bool:
        return get_debate_runner().is_running(session_id)

    # ------------------------------------------------------------ conf.json 쓰기 (실패는 예외)

    def set_agent_enabled(self, agent_key: str, enabled: bool) -> None:
        set_agent_enabled_in_conf_file(agent_key, enabled, self.conf_path())

    def remove_agent(self, agent_key: str) -> None:
        remove_agent_from_conf_file(agent_key, self.conf_path())

    def add_agent(self, key: str, name: str, role: str, **fields: Any) -> None:
        add_agent_to_conf_file(key, name, role, config_path=self.conf_path(), **fields)

    def copy_from_library(self, items: Sequence[Tuple[LibraryAgent, str]]) -> None:
        """라이브러리에서 선택한 에이전트를 (에이전트, 풀에서 사용할 키) 목록대로 한 번에 추가합니다."""
        keys = [key for _, key in items]
        repeated = sorted({key for key in keys if keys.count(key) > 1})
        if repeated:
            raise ValueError(f"동일한 키가 두 번 이상 포함되어 있습니다: {', '.join(repeated)}")
        add_agent_blocks_to_conf_file({key: pool_block(agent) for agent, key in items}, self.conf_path())

    def save_persona(
        self, agent_key: str, name: str, role: str, system_prompt: str,
        card_color: Optional[str], icon: Optional[str],
    ) -> None:
        """인격(이름·역할·시스템 프롬프트)과 겉모습을 적습니다. 파일에 없는 에이전트이면 블록을 만듭니다.

        인격을 먼저 적어야 이 대화에만 있던 에이전트의 `agents.<키>` 블록이 생기고, 겉모습이 그 위에 얹힙니다.
        """
        update_agent_persona_in_conf_file(agent_key, name, role, system_prompt, self.conf_path())
        update_agent_appearance_in_conf_file(agent_key, card_color, icon, self.conf_path())

    def set_debate_order(self, keys: List[str]) -> None:
        set_agent_debate_order_in_conf_file(keys, self.conf_path())

    def set_debate_stance(self, agent_key: str, stance: str) -> None:
        set_agent_debate_stance_in_conf_file(agent_key, stance, self.conf_path())

    def set_agent_tools(self, agent_key: str, servers: List[str]) -> None:
        set_agent_allowed_mcp_servers_in_conf_file(agent_key, servers, self.conf_path())

    def set_agent_peer_consultation(self, agent_key: str, targets: Optional[List[str]], max_iterations: int) -> None:
        set_agent_peer_consultation_in_conf_file(agent_key, targets, max_iterations, self.conf_path())

    def set_agent_skills(self, agent_key: str, skills: List[str]) -> None:
        set_agent_allowed_skills_in_conf_file(agent_key, skills, self.conf_path())

    def set_agent_modalities(self, agent_key: str, modalities: List[str]) -> None:
        set_agent_allowed_modalities_in_conf_file(agent_key, modalities, self.conf_path())

    def set_agent_model_settings(
        self,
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
            config_path=self.conf_path(),
        )

    def set_mcp_enabled(self, server_name: str, enabled: bool) -> None:
        set_mcp_server_enabled_in_conf_file(server_name, enabled, self.conf_path())

    def add_local_mcp_server(
        self, name: str, command: str, args: List[str], env: Dict[str, str], enabled: bool
    ) -> None:
        add_mcp_server_to_conf_file(name, command, args, env, enabled, self.conf_path())

    def add_remote_mcp_server(
        self, name: str, url: str, headers: Dict[str, str], transport: str, enabled: bool
    ) -> None:
        add_mcp_server_to_conf_file(
            name, enabled=enabled, config_path=self.conf_path(), url=url, headers=headers, transport=transport,
        )

    def remove_mcp_server(self, server_name: str) -> None:
        remove_mcp_server_from_conf_file(server_name, self.conf_path())

    def set_skill_enabled(self, skill_name: str, enabled: bool) -> None:
        set_skill_enabled_in_conf_file(skill_name, enabled, self.conf_path())

    def add_tool_rule(self, effect: str, rule: str) -> bool:
        """전역 도구 보안 규칙을 추가합니다. 이미 존재하는 규칙이면 False를 반환합니다."""
        return bool(add_tool_security_rules_to_conf_file(effect, [rule], self.conf_path()))

    def remove_tool_rule(self, effect: str, rule: str) -> bool:
        return remove_tool_security_rule_from_conf_file(effect, rule, self.conf_path())

    def replace_tool_rule(self, effect: str, old_rule: str, new_rule: str) -> bool:
        return replace_tool_security_rule_in_conf_file(effect, old_rule, new_rule, self.conf_path())

    def restore_default_deny_rules(self) -> List[str]:
        """삭제된 내장 기본 차단(Deny) 규칙들을 복원합니다. 기존 사용자 규칙은 보존되며 복원된 규칙 목록을 반환합니다."""
        return add_tool_security_rules_to_conf_file("deny", list(DEFAULT_TOOL_DENY_RULES), self.conf_path())

    # ------------------------------------------------------------ 실행 중인 애플리케이션에 반영

    @staticmethod
    def write_conf(write: Callable[[], None]) -> Optional[Notice]:
        """conf.json 설정을 수정합니다. 실패 시 오류 알림을 반환하며, 성공 시 None을 반환합니다."""
        try:
            write()
        except UserInputError as e:
            # 사용자 입력 오류(`ConfigEditError` 등)이므로 스택 트레이스를 남기지 않고 경고 알림을 반환합니다.
            logger.info(f"conf.json edit refused: {e}")
            return Notice(f"conf.json을 수정하지 못했습니다: {e}", e.notice_type)
        except Exception as e:  # noqa: BLE001 - 설정 오류는 화면에 그대로 알립니다
            logger.error(f"Could not update MCP servers in conf.json: {e}", exc_info=True)
            return Notice(f"conf.json을 수정하지 못했습니다: {e}", "negative")
        return None

    @staticmethod
    async def apply_to_running_app(done_message: str, restart_servers: bool = True) -> Notice:
        """수정된 conf.json 구성을 실행 중인 애플리케이션 런타임에 동기화합니다.

        파일만 수정하고 런타임에 반영하지 않으면 화면 표시와 실제 실행 중인 서버·에이전트 구성이 불일치하므로
        즉시 동기화합니다. `restart_servers`는 MCP 서버 프로세스 재시작 여부로, 도구 권한 할당처럼 서버 기동
        구성이 바뀌지 않는 변경에서는 불필요한 재시작 지연을 생략합니다.
        """
        try:
            if restart_servers:
                # 활성화된 모든 작업 공간 런타임을 갱신합니다(conf.json은 전체 작업 공간의 단일 정본).
                await get_runtime_pool().reload_all()
            # 설정이 갱신되었으므로 에이전트 풀도 새 구성으로 동기화합니다.
            reload_agent_pool()
        except Exception as e:  # noqa: BLE001
            logger.error(f"Applying the new configuration failed: {e}", exc_info=True)
            return Notice(f"conf.json은 저장했지만 실행 중인 앱에 반영하지 못했습니다: {e}", "negative")
        return Notice(done_message, "positive")

    async def reload_env(self, current_pool: AgentPool) -> ReloadResult:
        """`.env`를 다시 불러온 뒤 conf.json도 함께 다시 읽어 `${VAR}` 참조를 새 값으로 치환합니다.

        애플리케이션은 기동 시 `.env`를 한 번만 읽으므로, 실행 중에 API 키를 추가하거나 변경한 경우
        환경 변수와 치환된 설정을 함께 갱신해야 합니다. 에이전트 풀 갱신과 변경된 MCP 서버 재시작은
        `reload_conf`와 동일하게 수행하며, 보안상 알림에는 **변수 이름만** 표시하고 값은 노출하지 않습니다.
        """
        try:
            change = reload_dotenv()
        except Exception as e:  # noqa: BLE001 - 손상된 .env로 인해 앱이 중단되지 않아야 합니다
            logger.error(f"Could not reload .env: {type(e).__name__}", exc_info=True)
            return ReloadResult(None, (Notice(
                f".env를 읽지 못했습니다. 실행 중인 설정은 그대로입니다: {type(e).__name__}", "negative",
            ),))
        logger.info(
            ".env reloaded from %s: added=%s changed=%s removed=%s",
            change.path or "(none)", list(change.added), list(change.changed), list(change.removed),
        )
        result = await self.reload_conf(current_pool)
        return ReloadResult(result.pool, (env_reload_notice(change),) + result.notices)

    async def reload_conf(self, current_pool: AgentPool) -> ReloadResult:
        """conf.json을 다시 읽어 에이전트 풀 및 MCP 런타임을 최신 구성으로 갱신합니다.

        앱을 재시작하지 않고 외부에서 편집한 에이전트·서버 구성을 반영합니다. 설정 파일에 오류가 있으면
        기존 구성을 그대로 유지합니다 — `get_config()`는 새 설정 파싱과 검증이 모두 성공한 뒤에만 전역 설정을 교체합니다.
        """
        before_agents = {agent.key for agent in current_pool.list_all()}
        before_mcp = self.mcp_fingerprint()

        try:
            get_config(reload=True, config_path=self.conf_path())
        except ConfigError as e:  # 파일을 고칠 사람에게 알릴 일이라 스택은 남기지 않습니다
            logger.warning(f"Could not reload conf.json: {e}")
            return ReloadResult(None, (Notice(
                f"conf.json을 읽지 못했습니다. 실행 중인 설정은 그대로입니다: {e}", "negative", multi_line=True,
            ),))

        pool = reload_agent_pool()
        after_agents = {agent.key for agent in pool.list_all()}
        added = sorted(after_agents - before_agents)
        removed = sorted(before_agents - after_agents)
        notices: List[Notice] = []

        # MCP 구성까지 바뀌었다면 서버도 맞춰야 합니다. 그러지 않으면 화면은
        # 새 설정을, 도구는 옛 서버를 가리키게 됩니다.
        if self.mcp_fingerprint() != before_mcp:
            try:
                await get_runtime_pool().reload_all()
                notices.append(Notice("MCP 서버 구성이 변경되어 함께 재시작하였습니다.", "info"))
            except Exception as e:  # noqa: BLE001
                logger.error(f"MCP reload after conf reload failed: {e}", exc_info=True)
                notices.append(Notice(f"에이전트는 갱신하였으나 MCP 서버를 재시작하지 못했습니다: {e}", "negative"))

        parts = [f"에이전트 {len(after_agents)}개"]
        if added:
            parts.append(f"추가: {', '.join(added)}")
        if removed:
            parts.append(f"제거: {', '.join(removed)}")
        if not added and not removed:
            parts.append("목록 변경 없음 (모델·프롬프트 등 설정 갱신됨)")
        notices.append(Notice("conf.json을 다시 불러왔습니다 — " + " · ".join(parts), "positive", multi_line=True))
        return ReloadResult(pool, tuple(notices))
