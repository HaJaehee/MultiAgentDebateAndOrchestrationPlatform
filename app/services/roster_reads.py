"""로스터가 읽는 것과 잠금 규칙: conf.json·에이전트 풀·MCP 런타임·스킬·라이브러리 조회, 토론 중 잠금 판정.

로스터 화면이 바깥 세계를 만나는 세 창구 중 하나입니다. 쓰기는 `roster_writes.RosterWrites`, 실행 중인 앱에 반영하고
설정을 다시 읽는 일은 `roster_apply.RosterApply` 가 맡습니다. 셋 다 NiceGUI 를 모르므로 화면 없이 시험합니다
(`tests/test_roster_service.py`).

조회는 화면을 멈추지 않는 것이 먼저라, 깨진 conf.json 이나 런타임 오류는 빈 값으로 돌려주고 로그에 남깁니다.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.agents.library import LibraryView, scan_library
from app.agents.pool import AgentPool, get_agent_pool
from app.agents.skills import Skill, scan_skills, skills_root
from app.common.errors import ConfigError, UserInputError
from app.config import (
    DEFAULT_CONFIG_PATH,
    RootConfig,
    ToolSecurityConfig,
    active_config_path,
    get_config,
    read_conf_file,
    read_raw_agent_entry,
)
from app.database.session import get_session_factory
from app.mcp.manager import MCPManager
from app.mcp.pool import get_runtime_pool
from app.orchestration.gates.tool_audit import AUDIT_PAGE_SIZE, BlockedCall, blocked_tool_calls
from app.orchestration.run.runner import get_debate_runner

logger = logging.getLogger(__name__)


def conf_path() -> str:
    """지금 앱이 읽은 설정 파일 경로. 지정된 적이 없으면 기본 경로입니다. 읽기·쓰기·다시 읽기가 모두 이 파일을 봅니다."""
    active = active_config_path()
    return str(active) if active is not None else DEFAULT_CONFIG_PATH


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


class RosterReads:
    """로스터가 읽는 것(설정·풀·런타임·스킬·라이브러리·감사 기록)과 토론 중 잠금 판정."""

    # ------------------------------------------------------------ 설정과 에이전트 풀

    @staticmethod
    def conf_path() -> str:
        return conf_path()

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

    def pool_keys(self) -> List[str]:
        """conf.json의 `agents`에 현재 등록된 키 목록 (비활성화된 에이전트 포함)."""
        return list(self.configured_agents())

    # ------------------------------------------------------------ 도구 보안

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

    # ------------------------------------------------------------ 작업 공간과 MCP 런타임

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

    # ------------------------------------------------------------ 스킬과 라이브러리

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
