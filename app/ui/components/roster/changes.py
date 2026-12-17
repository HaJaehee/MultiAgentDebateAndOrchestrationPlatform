"""conf.json 변경 조작의 UI 실행 절차: 잠금 확인 → 파일 기록 → 런타임 반영 → 알림 표시 → 화면 갱신.

잠금 판정은 `RosterReads`, 쓰기 실패를 알림으로 바꾸고 런타임에 반영하는 일은 `RosterApply` 가 담당하며, 이 모듈은 그 전후의 UI 처리만 맡습니다.
하위 로스터 컴포넌트들이 단일 `RosterChanges` 인스턴스를 공유하며, 화면 갱신 대상은 생성자 콜백으로 주입받습니다(`control.py`에서 일괄 조립).
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Coroutine, Optional

from nicegui import ui

from app.config import LLMConfig
from app.services.roster_apply import Notice, RosterApply
from app.services.roster_reads import RosterReads
from app.ui.components.roster.common import PROGRESS_TOAST_TIMEOUT
from app.ui.components.roster.state import RosterState

logger = logging.getLogger(__name__)


def show_notice(notice: Notice) -> None:
    """서비스 계층이 반환한 알림을 화면에 표시합니다."""
    extra = {"multi_line": True} if notice.multi_line else {}
    ui.notify(notice.message, type=notice.level, position="bottom-right", **extra)


class RosterChanges:
    """잠금 검증과 conf.json 변경 절차를 관리하며 하위 컴포넌트들이 공유합니다."""

    def __init__(
        self,
        state: RosterState,
        reads: RosterReads,
        apply: RosterApply,
        *,
        alive: Callable[[], bool],
        toast_host: Callable[[], Optional[ui.element]],
        on_lock_changed: Callable[[], None],
        on_applied: Callable[[], None],
        on_write_failed: Callable[[], None],
        on_config_changed: Optional[Callable[[], Coroutine[None, None, None]]] = None,
    ):
        self.state = state
        self.reads = reads
        self.apply = apply
        self.alive = alive
        self.toast_host = toast_host
        self.on_lock_changed = on_lock_changed
        self.on_applied = on_applied
        self.on_write_failed = on_write_failed
        self.on_config_changed = on_config_changed
        # 대화상자가 열린 상태에서 `.env`를 재로드했는지 여부. 창을 닫을 때 에이전트 카드를 다시 그릴지 결정합니다.
        self._reloaded_in_dialog = False

    # ------------------------------------------------------------ 대화 설정 저장

    def config_changed_later(self) -> None:
        """현재 이벤트 핸들러가 종료된 직후 대화 설정 변경 콜백을 비동기로 실행합니다.

        타이머는 로스터 패널(`toast_host`) 안에 만듭니다. 핸들러가 카드 줄을 다시 그리면 방금 누른
        체크박스가 지워지는데, 그 안에 만들면 NiceGUI 가 "parent element ... has been deleted" 로 거부하고
        설정도 저장되지 않습니다.
        """
        if not self.on_config_changed:
            return
        host = self.toast_host()
        if host is not None and not host.is_deleted:
            with host:
                ui.timer(0.01, self.on_config_changed, once=True)
            return
        ui.timer(0.01, self.on_config_changed, once=True)

    async def config_changed_now(self) -> None:
        if self.on_config_changed:
            await self.on_config_changed()

    # ------------------------------------------------------------ 잠금

    def sync_lock(self) -> None:
        """진행 중인 토론 여부에 맞춰 잠금 상태를 갱신합니다(상태가 변경된 경우에만 화면을 다시 그림)."""
        if not self.alive():
            return
        reason = self.reads.running_debate_lock_reason()
        if bool(reason) == self.state.mcp_locked and reason == self.state.mcp_lock_reason:
            return
        self.state.mcp_locked = bool(reason)
        self.state.mcp_lock_reason = reason
        self.on_lock_changed()

    def blocked_by_running_debate(self) -> bool:
        """토론 진행으로 인해 잠겨 있으면 경고를 띄우고 True를 반환합니다(오래된 화면 상태에 대비한 최종 검증)."""
        self.sync_lock()
        if self.state.mcp_locked:
            ui.notify(self.state.mcp_lock_reason, type="warning", position="bottom-right")
            return True
        return False

    def blocked_for_agent_admin(self) -> bool:
        """에이전트 관리가 잠겨 있으면 경고를 띄우고 True를 반환합니다(오래된 화면 상태에 대비한 최종 검증)."""
        self.sync_lock()
        reason = self.state.admin_lock_reason()
        if reason:
            ui.notify(reason, type="warning", position="bottom-right")
            return True
        return False

    # ------------------------------------------------------------ conf.json 변경

    async def apply_conf_change(
        self, write: Callable[[], None], done_message: str, restart_servers: bool = True
    ) -> None:
        """conf.json을 수정하고 변경된 구성을 실행 중인 런타임과 화면에 반영합니다.

        `restart_servers`는 `RosterApply.apply_to_running_app`과 동일한 의미를 갖습니다.
        """
        failure = self.apply.write_conf(write)
        if failure is not None:
            show_notice(failure)
            self.on_write_failed()
            return

        # `type="ongoing"` 프리셋은 타임아웃이 없어 작업 완료 전 화면이 닫히면 토스트가 영구히 남을 수 있으므로,
        # 참조를 보관해 작업 종료 시 직접 닫고 제한 시간도 함께 부여합니다.
        progress = self.progress_toast("MCP 서버를 재시작하는 중입니다...") if restart_servers else None
        try:
            show_notice(await self.apply.apply_to_running_app(done_message, restart_servers))
        finally:
            self.dismiss_toast(progress)
            self.on_applied()

    async def apply_agent_change(self, write: Callable[[], None], done_message: str) -> None:
        """에이전트 구성을 변경하고 현재 세션의 로스터 상태(`active_agents` / `known_agents`)까지 동기화합니다.

        파일 기록과 에이전트 풀 갱신 후 세션 상태를 즉시 저장하지 않으면, 다음에 이 세션을 열었을 때
        방금 추가한 에이전트가 신규 에이전트로 오인되어 선택 상태가 어긋날 수 있습니다.
        MCP 서버 기동 구성은 바뀌지 않으므로 서버 프로세스는 재시작하지 않습니다.
        """
        await self.apply_conf_change(write, done_message, restart_servers=False)
        await self.config_changed_now()

    # ------------------------------------------------------------ .env 다시 읽기 (모델 창)

    def link_env_reload(self, *pickers: Any) -> None:
        """대화상자 내의 선택기들에 `.env 다시 읽기` 콜백을 연결합니다. 어느 버튼을 눌러도 모든 선택기의 후보 목록이 함께 갱신됩니다."""

        async def reload() -> None:
            llm = await self.reload_env_for_dialog()
            if llm is None:
                return
            for picker in pickers:
                picker.rescan_env(llm)

        for picker in pickers:
            picker.set_env_reloader(reload)

    async def reload_env_for_dialog(self) -> Optional[LLMConfig]:
        """모델 설정 대화상자에서의 `.env 다시 읽기`: `.env`와 conf.json을 다시 읽고 갱신된 전역 `llm` 설정을 반환합니다.

        패널의 `AgentAdminComponent.on_reload_env`와 동일하게 동작하되, 대화상자가 열려 있는 동안에는 에이전트 카드를
        다시 그리지 않습니다(대화상자가 카드 슬롯 하위에 마운트되어 있어 카드를 지우면 창까지 함께 닫히기 때문).
        대신 창을 닫는 시점에 `refresh_when_closed`가 카드를 갱신합니다.
        """
        if self.blocked_by_running_debate():
            return None
        progress = self.progress_toast(".env를 다시 불러오는 중입니다...")
        try:
            result = await self.apply.reload_env(self.state.agent_pool)
        finally:
            self.dismiss_toast(progress)
        for notice in result.notices:
            show_notice(notice)
        if result.pool is None:
            return None
        self.state.agent_pool = result.pool
        self.state.sync_with_pool()
        self._reloaded_in_dialog = True
        try:
            return self.reads.config().llm
        except Exception:  # noqa: BLE001 - 직전에 재로드했으므로 드물지만 실패 시 기존 후보를 유지합니다
            return None

    def refresh_when_closed(self, dialog: ui.dialog) -> None:
        """대화상자가 열려 있는 동안 `.env`를 다시 불러온 경우, 창이 닫힐 때 에이전트 카드를 다시 그립니다."""
        self._reloaded_in_dialog = False

        def _closed(event: Any) -> None:
            if not event.value and self._reloaded_in_dialog:
                self._reloaded_in_dialog = False
                self.on_applied()
                self.config_changed_later()

        dialog.on_value_change(_closed)

    # ------------------------------------------------------------ 진행 토스트

    def progress_toast(self, message: str) -> Any:
        """일정 시간이 지나거나 작업 완료 시 자동으로 닫히는 진행 알림 토스트를 표시합니다.

        과거에는 `type="ongoing"`을 사용해 제한 시간이 없었으므로, 백그라운드 작업이 끝나기 전에
        화면이 갱신되거나 이벤트가 누락되면 토스트가 영구히 남는 문제가 있었습니다.

        이제는 제한 시간을 지정해 자동 종료를 보장하며, 작업이 먼저 끝나면 `dismiss_toast()`가
        즉시 닫습니다. 사용자가 직접 닫을 수도 있습니다.

        토스트 엘리먼트는 **재렌더링되지 않는 슬롯**(로스터 루트)에 마운트합니다. MCP 칩 행 내부에서
        생성하면 작업 완료 후 해당 행을 다시 그릴 때 엘리먼트가 삭제되어 `dismiss()`가 전달되지 않고,
        화면의 Quasar 토스트가 포털에 그대로 남게 됩니다.
        """
        try:
            # `type="ongoing"`은 사용하지 않습니다. Quasar의 해당 프리셋이 timeout을 0으로 고정하므로
            # 제한 시간을 전달해도 버전에 따라 무시될 수 있습니다. 스피너만 직접 활성화하면
            # 동일한 외형을 유지하면서 제한 시간 동작을 보장할 수 있습니다.
            def _make():
                return ui.notification(
                    message, spinner=True, timeout=PROGRESS_TOAST_TIMEOUT,
                    close_button=True, position="bottom-right",
                )

            host = self.toast_host()
            if host is not None and not host.is_deleted:
                with host:
                    return _make()
            return _make()
        except Exception as e:  # noqa: BLE001 - 알림을 못 띄운다고 작업을 막지 않습니다
            logger.debug(f"Could not show a progress toast: {e}")
            return None

    @staticmethod
    def dismiss_toast(toast: Any) -> None:
        if toast is None:
            return
        try:
            toast.dismiss()
        except Exception as e:  # noqa: BLE001 - 이미 사라진 토스트일 수 있습니다
            logger.debug(f"Could not dismiss a progress toast: {e}")
