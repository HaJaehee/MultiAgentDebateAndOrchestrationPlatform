"""로스터 패널 — 에이전트 관리(conf.json): 추가·삭제·비활성화·활성화, 설정 다시 읽기, 잠긴 세션의 설정 갱신."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Coroutine, Optional

from nicegui import ui

from app.services.roster_apply import ReloadResult, RosterApply
from app.services.roster_reads import RosterReads
from app.services.roster_writes import RosterWrites
from app.ui.components.roster.add_agent_dialog import AddAgentDialog
from app.ui.components.roster.changes import RosterChanges, show_notice
from app.ui.components.roster.state import RosterState

logger = logging.getLogger(__name__)


class AgentAdminComponent:
    """에이전트 구성을 관리하는 상단 버튼·안내 문구·비활성 에이전트 행 및 추가·삭제 대화상자."""

    def __init__(
        self,
        state: RosterState,
        reads: RosterReads,
        writes: RosterWrites,
        apply: RosterApply,
        changes: RosterChanges,
        *,
        alive: Callable[[], bool],
        on_resync_agents: Optional[Callable[[], Coroutine[None, None, None]]] = None,
        on_reloaded: Callable[[], None],
    ):
        self.state = state
        self.reads = reads
        self.writes = writes
        self.apply = apply
        self.changes = changes
        self.alive = alive
        # 잠긴 대화의 구성 스냅샷을 현재 conf.json 값으로 다시 동기화하는 콜백. DB 조작이 포함되므로
        # 상위 페이지(`ExpertPage`)에서 구현해 전달합니다.
        self.on_resync_agents = on_resync_agents
        self.on_reloaded = on_reloaded
        # 에이전트 구성 변경(추가·삭제·진영·발언 순서·도구)은 현재 대화가 아직 시작되지 않았고
        # 실행 중인 토론이 없을 때만 허용됩니다 (`RosterState.admin_lock_reason`).
        self.add_agent_btn: Optional[ui.button] = None
        self.add_agent_tooltip: Optional[ui.tooltip] = None
        self.hint: Optional[ui.label] = None
        self.resync_btn: Optional[ui.button] = None
        self.reload_conf_btn: Optional[ui.button] = None
        self.reload_env_btn: Optional[ui.button] = None
        # conf.json에서 비활성화(`enabled: false`)한 에이전트 행. 풀에 등록되지 않아 일반 카드로는
        # 표시되지 않으므로 화면에서 다시 활성화할 수 있도록 별도 행에 렌더링합니다.
        self.disabled_row: Optional[ui.row] = None

    def build_add_button(self) -> None:
        """'에이전트 추가'. '라이브러리에서 추가' 바로 왼쪽에 놓입니다 (`AgentRosterControl`)."""
        self.add_agent_btn = (
            ui.button("에이전트 추가", icon="person_add",
                      on_click=self.open_add_dialog)
            .props("flat dense no-caps color=indigo-4")
            .classes("text-[11px]")
        )
        # 페르소나 버튼과 동일하게 툴팁 엘리먼트는 초기화 시 한 번만 생성합니다.
        with self.add_agent_btn:
            self.add_agent_tooltip = ui.tooltip("")

    def build_buttons(self) -> None:
        """설정 갱신 · conf.json 다시 읽기 · .env 다시 읽기."""
        # 이미 시작되어 구성이 잠긴 세션에서만 표시됩니다. 게이트웨이 주소나 API 키가 변경된 뒤
        # 기존 대화를 이어 가야 할 때 스냅샷을 최신 conf.json으로 동기화합니다.
        self.resync_btn = (
            ui.button("설정 갱신", icon="sync_alt",
                      on_click=self.on_resync)
            .props("flat dense no-caps color=amber-4")
            .classes("text-[11px]")
        )
        self.resync_btn.tooltip(
            "이 대화가 고정해 둔 모델·엔드포인트·API 키·도구를 현재 conf.json "
            "값으로 동기화합니다 (페르소나는 유지)"
        )
        self.resync_btn.set_visibility(False)
        self.reload_conf_btn = (
            ui.button("conf.json 다시 읽기", icon="sync",
                      on_click=self.on_reload_conf)
            .props("flat dense no-caps color=teal-4")
            .classes("text-[11px]")
        )
        self.reload_conf_btn.tooltip(
            "앱을 재시작하지 않고 conf.json을 다시 불러와 에이전트 목록과 "
            "모델·도구 설정을 갱신합니다"
        )
        self.reload_env_btn = (
            ui.button(".env 다시 읽기", icon="key",
                      on_click=self.on_reload_env)
            .props("flat dense no-caps color=teal-4")
            .classes("text-[11px]")
        )
        self.reload_env_btn.tooltip(
            "앱을 재시작하지 않고 .env와 conf.json을 차례로 다시 불러옵니다. "
            ".env에 추가하거나 변경한 API 키가 에이전트와 모델 선택 창에 즉시 반영됩니다"
        )

    def build_hint(self) -> None:
        self.hint = ui.label("").classes(
            "text-[12px] text-slate-500 w-full leading-snug -mt-1"
        )

    def build_disabled_row(self) -> None:
        self.disabled_row = ui.row().classes("w-full gap-2 flex-wrap items-center")
        self.refresh_disabled()
        self.refresh_controls()

    def apply_lock(self) -> None:
        """잠금 상태 변경 시 버튼 활성화 여부를 갱신합니다."""
        if self.reload_conf_btn and not self.reload_conf_btn.is_deleted:
            # 설정 재로드는 에이전트 풀을 갱신하고 필요 시 MCP 서버를 재시작하므로 토론 실행 중에는 비활성화합니다.
            self.reload_conf_btn.disable() if self.state.mcp_locked else self.reload_conf_btn.enable()
        if self.reload_env_btn and not self.reload_env_btn.is_deleted:
            # `.env 다시 읽기`도 이어서 설정을 재로드하므로 동일한 잠금 규칙을 따릅니다.
            self.reload_env_btn.disable() if self.state.mcp_locked else self.reload_env_btn.enable()

    def refresh_controls(self) -> None:
        """추가·갱신 버튼과 안내 문구를 현재 잠금 상태에 맞춰 갱신합니다."""
        if not self.alive():
            return
        reason = self.state.admin_lock_reason()

        if self.add_agent_btn is not None and not self.add_agent_btn.is_deleted:
            self.add_agent_btn.disable() if reason else self.add_agent_btn.enable()
        if self.add_agent_tooltip is not None and not self.add_agent_tooltip.is_deleted:
            self.add_agent_tooltip.set_text(
                reason
                or "conf.json에 새 에이전트를 추가합니다 (.env 및 llm의 기본값이 미리 적용됩니다)."
            )

        # 설정 갱신 버튼은 이미 시작되어 구성이 잠긴 대화에서만 의미가 있습니다(시작 전 대화는 항상 최신 conf.json을 참조함).
        if self.resync_btn is not None and not self.resync_btn.is_deleted:
            self.resync_btn.set_visibility(bool(self.state.personas_locked))
            if self.state.mcp_locked:
                self.resync_btn.disable()
            else:
                self.resync_btn.enable()

        if self.hint is not None and not self.hint.is_deleted:
            if reason:
                self.hint.set_text(f"🔒 {reason}")
                self.hint.classes(
                    replace="text-[12px] text-amber-400/90 w-full leading-snug -mt-1"
                )
            else:
                self.hint.set_text(
                    "⚠️ 에이전트 추가·삭제와 진영·발언 순서·도구·스킬 할당 변경은 conf.json에 저장되어 "
                    "향후 생성하는 모든 대화에 적용됩니다. 이미 토론이 시작된 대화는 시작 시점에 "
                    "고정된 구성을 그대로 유지합니다."
                )
                self.hint.classes(
                    replace="text-[12px] text-slate-500 w-full leading-snug -mt-1"
                )

    def refresh_disabled(self) -> None:
        """conf.json에서 비활성화한 에이전트를 칩 목록으로 표시합니다.

        비활성 에이전트는 풀에 등록되지 않아 일반 카드로 표시되지 않으므로, UI에서 다시 활성화할 수 있도록 별도 표시합니다.
        """
        if self.disabled_row is None or self.disabled_row.is_deleted:
            return

        configured = self.reads.configured_agents()
        disabled = {k: c for k, c in configured.items() if not getattr(c, "enabled", True)}
        self.disabled_row.clear()
        self.disabled_row.set_visibility(bool(disabled) and not self.state.hide_inactive)
        if not disabled or self.state.hide_inactive:
            return

        reason = self.state.admin_lock_reason()
        with self.disabled_row:
            ui.label("비활성 에이전트:").classes("text-[12px] font-semibold text-slate-500")
            for key, agent_cfg in disabled.items():
                with ui.element("div").classes(
                    "flex items-center gap-1 pl-2 pr-1 py-0.5 rounded-md "
                    "bg-slate-900/70 border border-slate-800"
                ):
                    ui.icon("toggle_off", size="12px").classes("text-slate-500")
                    ui.label(agent_cfg.name or key).classes("text-[12px] text-slate-400")
                    ui.label(f"({key})").classes("text-[11px] text-slate-600")
                    enable_btn = ui.button(
                        icon="play_arrow",
                        on_click=lambda _, k=key: self.enable_agent(k),
                    ).props("flat dense round size=10px color=teal-4")
                    delete_btn = ui.button(
                        icon="delete_outline",
                        on_click=lambda _, k=key: self.open_delete_dialog(k),
                    ).props("flat dense round size=10px color=rose-4")
                    if reason:
                        enable_btn.disable()
                        delete_btn.disable()
                        enable_btn.tooltip(reason)
                        delete_btn.tooltip(reason)
                    else:
                        enable_btn.tooltip("해당 에이전트를 다시 활성화합니다.")
                        delete_btn.tooltip("conf.json에서 해당 에이전트를 삭제합니다.")

    async def on_resync(self) -> None:
        """잠긴 대화의 고정된 스냅샷 구성을 현재 conf.json 값으로 동기화합니다.

        게이트웨이 주소 변경이나 API 키 갱신 이후 기존 대화를 이어 가야 할 때 사용하며,
        페르소나는 변경하지 않으므로 대화 이력의 화자 정체성은 그대로 유지됩니다.
        """
        if not self.state.personas_locked or self.on_resync_agents is None:
            return
        if self.changes.blocked_by_running_debate():
            return
        if self.resync_btn is not None and not self.resync_btn.is_deleted:
            self.resync_btn.disable()
        try:
            await self.on_resync_agents()
        except Exception as e:  # noqa: BLE001 - 화면이 중단되지 않아야 합니다
            logger.error(f"Could not re-sync the frozen agent configuration: {e}", exc_info=True)
            ui.notify(f"설정을 갱신하지 못했습니다: {e}", type="negative", position="bottom-right")
        finally:
            if self.resync_btn is not None and not self.resync_btn.is_deleted:
                self.resync_btn.enable()

    async def disable_agent(self, agent_key: str) -> None:
        """conf.json에서 해당 에이전트를 비활성화합니다(설정과 프롬프트는 보존됨)."""
        if self.changes.blocked_for_agent_admin():
            return
        await self.changes.apply_agent_change(
            lambda: self.writes.set_agent_enabled(agent_key, False),
            f"'{agent_key}' 에이전트를 비활성화하였습니다. '비활성 에이전트' 목록에서 다시 활성화할 수 있습니다.",
        )

    async def enable_agent(self, agent_key: str) -> None:
        if self.changes.blocked_for_agent_admin():
            return
        await self.changes.apply_agent_change(
            lambda: self.writes.set_agent_enabled(agent_key, True),
            f"'{agent_key}' 에이전트를 다시 활성화하였습니다.",
        )

    def open_delete_dialog(self, agent_key: str) -> None:
        if self.changes.blocked_for_agent_admin():
            return
        if agent_key == "orchestrator":
            ui.notify("오케스트레이터는 삭제할 수 없습니다.", type="warning", position="bottom-right")
            return

        agent_cfg = self.reads.configured_agents().get(agent_key)
        display = (agent_cfg.name if agent_cfg else "") or agent_key

        with ui.dialog() as dialog, ui.card().classes(
            "p-4 w-96 bg-slate-900 text-white border border-slate-700"
        ):
            ui.label("에이전트 삭제").classes("text-lg font-bold text-red-400 mb-1")
            ui.label(
                f"conf.json에서 agents.{agent_key} 설정을 삭제합니다. 모델 및 프롬프트 설정이 "
                f"함께 삭제되며 복구할 수 없습니다."
            ).classes("text-xs text-slate-300 leading-snug")
            # 과거에는 여기서 "이어서 진행하면 더 이상 발언하지 않습니다"라는 경고를 표시해야
            # 했으나, 이제는 세션 첫 발언 시 구성을 스냅샷으로 고정하므로 영향을 받지 않습니다.
            ui.label(
                "이미 토론이 시작된 세션은 영향을 받지 않습니다. 해당 세션들은 시작 시점의 "
                "에이전트 구성(모델·엔드포인트·키·도구·프롬프트)이 저장되어 "
                "있으므로 기존 설정 그대로 토론을 진행합니다."
            ).classes("text-[11px] text-slate-400 mt-2 leading-snug")
            ui.label(
                "아직 시작하지 않은 세션과 향후 생성할 세션에 변경 사항이 적용됩니다. "
                "설정을 보존하면서 참여만 제외하시려면 '비활성화'를 선택하십시오."
            ).classes("text-[12px] text-slate-500 mt-2 leading-snug")

            async def do_delete() -> None:
                dialog.close()
                await self.changes.apply_agent_change(
                    lambda: self.writes.remove_agent(agent_key),
                    f"'{display}' 에이전트를 삭제하였습니다.",
                )

            async def do_disable() -> None:
                dialog.close()
                await self.disable_agent(agent_key)

            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                ui.button("취소", on_click=dialog.close).props("flat color=grey")
                ui.button("대신 비활성화", on_click=do_disable).props("flat color=amber-6")
                ui.button("삭제", on_click=do_delete).props("unelevated color=red-6")

        dialog.open()

    def open_add_dialog(self) -> None:
        """새 에이전트 추가 대화상자를 엽니다 (`AddAgentDialog`)."""
        if self.changes.blocked_for_agent_admin():
            return
        try:
            cfg = self.reads.config()
        except Exception as e:  # noqa: BLE001
            ui.notify(f"conf.json을 읽지 못했습니다: {e}", type="negative", position="bottom-right")
            return
        AddAgentDialog(self.reads, self.writes, self.changes, cfg).open()

    async def on_reload_conf(self) -> None:
        """conf.json을 다시 읽어 에이전트 풀(및 필요 시 MCP 서버)을 갱신합니다(`RosterApply.reload_conf`)."""
        await self._reload("conf.json을 다시 불러오는 중입니다...", self.apply.reload_conf)

    async def on_reload_env(self) -> None:
        """.env와 conf.json을 차례로 다시 읽어 설정을 갱신합니다(`RosterApply.reload_env`)."""
        await self._reload(".env를 다시 불러오는 중입니다...", self.apply.reload_env)

    async def _reload(self, message: str, reload: Callable[[Any], Awaitable[ReloadResult]]) -> None:
        if self.changes.blocked_by_running_debate():
            return

        progress = self.changes.progress_toast(message)
        try:
            result = await reload(self.state.agent_pool)
            if result.pool is not None:
                self.state.agent_pool = result.pool
                self.state.sync_with_pool()
            for notice in result.notices:
                show_notice(notice)
        finally:
            self.changes.dismiss_toast(progress)
            self.on_reloaded()
            # 갱신된 로스터를 이 대화의 설정으로 저장합니다 (known_agents 포함).
            self.changes.config_changed_later()
