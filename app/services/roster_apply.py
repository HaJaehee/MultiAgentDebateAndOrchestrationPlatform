"""로스터의 변경을 실행 중인 앱에 반영하고, conf.json·.env 를 다시 읽습니다. 결과는 `Notice` 로 돌려줍니다.

`write_conf` 가 쓰기(`roster_writes.RosterWrites`)의 예외를 알림으로 바꾸고, `apply_to_running_app` 이 MCP 런타임과
에이전트 풀을 새 구성으로 맞춥니다. 알림을 어떻게 띄울지는 화면이 정합니다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.agents.pool import AgentPool, reload_agent_pool
from app.common.errors import ConfigError, UserInputError
from app.common.security import TOKEN_ENV
from app.config import DotenvReload, get_config, reload_dotenv
from app.mcp.pool import get_runtime_pool
from app.services import roster_reads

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


class RosterApply:
    """conf.json 쓰기를 알림으로 감싸고, 실행 중인 앱(에이전트 풀·MCP 런타임)에 반영하고, 설정을 다시 읽습니다."""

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
            get_config(reload=True, config_path=roster_reads.conf_path())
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
