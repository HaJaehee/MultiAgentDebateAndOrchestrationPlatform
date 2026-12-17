"""로스터 패널 — 카드별 대화상자: 도구 할당, 동료 자문(peers) 대상, 스킬 할당, 입력 모달리티, 모델 설정."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from nicegui import ui

from app.ui.shared.notices import notify_error
from app.agents.base import Agent
from app.agents.host_tools import assignable_plugin_tools
from app.agents.media import MAX_ATTACHMENT_BYTES, MODALITY_LABELS, extensions_of
from app.config import (
    DEFAULT_DECISION_THRESHOLD,
    DEFAULT_DECISION_TIMEOUT,
    DEFAULT_PEER_TOOL_ITERATIONS,
    INPUT_MODALITIES,
    DecisionLLMConfig,
    LLMConfig,
    TOOL_ITERATION_CEILING,
)
from app.common.names import ORCHESTRATOR_KEY, PEERS_TOOL_PREFIX
from app.common.errors import UserInputError
from app.services.roster_reads import RosterReads
from app.services.roster_writes import RosterWrites
from app.ui.components.decision_picker import DecisionPicker
from app.ui.components.model_picker import ModelPicker
from app.ui.components.roster.changes import RosterChanges
from app.ui.components.roster.common import peer_candidates, peer_selection_summary, unknown_tool_servers
from app.ui.components.roster.state import RosterState
from app.ui.components.roster.widgets import peers_choice, plugin_tool_choice, skill_state_badge
from app.workdir.files import format_size


class AgentDialogs:
    """카드별 설정 대화상자: 도구 할당, 동료 자문(peers) 대상, 스킬 할당, 입력 모달리티, 모델 전환."""

    def __init__(self, state: RosterState, reads: RosterReads, writes: RosterWrites, changes: RosterChanges):
        self.state = state
        self.reads = reads
        self.writes = writes
        self.changes = changes

    def open_tools(self, agent_key: str) -> None:
        """이 에이전트가 호출할 수 있는 MCP 서버 및 내장 도구(`peers`)를 선택합니다.

        `peers`는 conf.json의 `mcp_servers`에 등록되어 있지 않아도 항상 목록에 표시됩니다(`allowed_mcp_servers`에
        `"peers"`를 포함하여 활성화). 도구 할당은 conf.json에 저장되어 **아직 시작하지 않은 대화**에 적용되며,
        이미 시작된 대화는 첫 발언 시 고정된 권한을 유지하므로 다른 구성 변경과 동일한 잠금 규칙을 따릅니다.
        """
        if self.changes.blocked_for_agent_admin():
            return

        agent = self.state.find_agent(agent_key)
        if agent is None:
            ui.notify(f"'{agent_key}' 에이전트를 찾을 수 없습니다.", type="warning", position="bottom-right")
            return

        status, configured = self.reads.mcp_view(self.state.workspace_dir)

        allowed = list(agent.allowed_mcp_servers or [])
        # conf.json에서 삭제된 서버가 기존 권한 목록에 남아 있을 수 있으므로 임의로 삭제하지 않고 화면에 표시해 정리할 수 있게 합니다.
        orphans = unknown_tool_servers(allowed, configured)
        boxes: Dict[str, ui.checkbox] = {}

        with ui.dialog() as dialog, ui.card().classes(
            "p-4 w-[520px] max-w-full bg-slate-900 text-white border border-slate-700"
        ):
            ui.label(f"{agent.name} · 도구 할당").classes("text-lg font-bold")
            ui.label(
                "이 에이전트가 발언 중 호출할 수 있는 MCP 서버입니다. conf.json에 저장되어 "
                "아직 시작하지 않은 세션과 향후 생성할 세션에 적용됩니다. 이미 시작된 "
                "세션은 시작 시점에 고정한 도구 권한을 그대로 유지합니다."
            ).classes("text-[12px] text-amber-400 mb-2 leading-snug")

            if not configured and not orphans:
                ui.label("conf.json에 등록된 MCP 서버가 없습니다.").classes("text-[13px] text-slate-400")

            with ui.column().classes("w-full gap-1 max-h-[46vh] overflow-y-auto"):
                for name, server_cfg in configured.items():
                    info = status.get(name)
                    with ui.row().classes("w-full items-center gap-2 no-wrap"):
                        boxes[name] = ui.checkbox(value=name in allowed).props("dense dark color=indigo-4")
                        ui.label(name).classes("text-[13px] font-semibold text-slate-200")
                        if not server_cfg.enabled:
                            ui.badge("꺼짐", color="grey-8").props("dense").classes("text-[13px]")
                            ui.label("서버가 꺼져 있어 지금은 도구가 제공되지 않습니다").classes(
                                "text-[11px] text-slate-500 truncate"
                            )
                        elif info and info["connected"]:
                            ui.badge(f"도구 {info['tool_count']}", color="green-8").props("dense").classes("text-[13px]")
                        else:
                            ui.badge("연결 안 됨", color="red-9").props("dense").classes("text-[13px]")

                # peers 자문 대상 및 도구 상한. '에이전트 선택' 다이얼로그에서 설정하고 '저장' 시 함께 영속화.
                peer_state: Dict[str, Any] = {
                    "targets": agent.peer_consultation.targets,
                    "max": agent.peer_consultation.max_tool_iterations,
                }
                peer_original = dict(peer_state)
                summary_holder: Dict[str, Any] = {}

                def refresh_peer_summary() -> None:
                    label = summary_holder.get("label")
                    if label is not None and not label.is_deleted:
                        label.set_text(peer_selection_summary(peer_state["targets"], peer_state["max"]))

                summary_holder["label"] = peers_choice(
                    boxes,
                    checked=PEERS_TOOL_PREFIX in allowed,
                    agent_key=agent.key,
                    on_select=lambda: self.open_peer_targets(agent, peer_state, refresh_peer_summary),
                    summary=peer_selection_summary(peer_state["targets"], peer_state["max"]),
                )

                for provider in assignable_plugin_tools():
                    plugin_tool_choice(boxes, provider, checked=provider.prefix in allowed)

                for name in orphans:
                    with ui.row().classes("w-full items-center gap-2 no-wrap"):
                        boxes[name] = ui.checkbox(value=True).props("dense dark color=amber-6")
                        ui.label(name).classes("text-[13px] font-semibold text-amber-300")
                        ui.badge("설정에 없음", color="amber-9").props("dense").classes("text-[13px]")

            st = agent.sequential_thinking
            if st.enabled and st.mode == "mcp":
                ui.label(
                    f"참고: 이 에이전트는 sequential_thinking을 mcp 모드로 사용하므로 "
                    f"'{st.mcp_server}' 서버가 선택 여부와 무관하게 자동으로 포함됩니다."
                ).classes("text-[11px] text-slate-500 mt-2 leading-snug")

            async def do_save() -> None:
                servers = [name for name, box in boxes.items() if box.value]
                peers_changed = peer_state != peer_original
                dialog.close()

                def write() -> None:
                    self.writes.set_agent_tools(agent_key, servers)
                    if peers_changed:
                        self.writes.set_agent_peer_consultation(agent_key, peer_state["targets"], peer_state["max"])

                await self.changes.apply_conf_change(
                    write,
                    f"'{agent.name}' 에이전트의 도구를 {len(servers)}개로 저장하였습니다."
                    if servers else f"'{agent.name}' 에이전트에 도구를 할당하지 않았습니다.",
                    # MCP 서버 구성 자체는 변경되지 않으므로 서버를 재시작하지 않습니다.
                    restart_servers=False,
                )

            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                ui.button("취소", on_click=dialog.close).props("flat color=grey")
                ui.button("저장", on_click=do_save).props("unelevated color=indigo-6")

        dialog.open()

    def open_peer_targets(
        self, agent: Agent, state: Dict[str, Any], on_done: Callable[[], None]
    ) -> None:
        """`peers` 질의 대상 에이전트와 피자문 전문가의 도구 호출 상한을 설정합니다.

        선택한 값은 도구 할당 창의 `state`에만 반영하며, 도구 할당 창에서 '저장'을 누를 때
        conf.json에 함께 기록됩니다. 저장된 값은 아직 시작하지 않은 세션에 적용되며, 세션 시작 시
        다른 에이전트 설정과 함께 스냅샷(DB)에 고정됩니다.
        """
        candidates = peer_candidates(self.state.roster_agents(), agent.key)
        candidate_keys = {a.key for a in candidates}
        chosen = set(state["targets"] or [])
        stale = sorted(chosen - candidate_keys)
        boxes: Dict[str, ui.checkbox] = {}

        with ui.dialog() as dialog, ui.card().classes(
            "p-4 w-[580px] max-w-full bg-slate-900 text-white border border-slate-700"
        ):
            ui.label(f"{agent.name} · peers 자문 상대").classes("text-lg font-bold")
            ui.label(
                "이 에이전트가 토론 중 peers로 질문할 수 있는 대상을 선택합니다. conf.json에 저장되어 아직 "
                "시작하지 않은 세션과 향후 생성할 세션에 적용되며, 토론이 시작되면 해당 세션에 고정됩니다."
            ).classes("text-[12px] text-amber-400 mb-1 leading-snug")

            mode = ui.radio(
                {
                    "all": "이번 턴에 참여한 다른 전문가 전원 (기본)",
                    "pick": "아래에서 선택한 전문가만 — 토론에 불참 중인 전문가도 선택할 수 있습니다",
                },
                value="all" if state["targets"] is None else "pick",
            ).props("dense dark color=indigo-4").classes("text-[13px]")

            with ui.column().classes("w-full gap-1 max-h-[40vh] overflow-y-auto pl-6 mt-1"):
                if not candidates:
                    ui.label("선택할 수 있는 다른 전문가가 없습니다.").classes("text-[12px] text-slate-400")
                for peer in candidates:
                    participating = self.state.participates(peer.key)
                    with ui.row().classes("w-full items-center gap-2 no-wrap"):
                        box = ui.checkbox(value=peer.key in chosen).props("dense dark color=indigo-4")
                        box.bind_enabled_from(mode, "value", backward=lambda v: v == "pick")
                        boxes[peer.key] = box
                        ui.avatar(peer.avatar, color=peer.color, text_color="white", size="22px").classes(
                            "flex-shrink-0"
                        )
                        with ui.column().classes("gap-0 min-w-0 flex-grow"):
                            ui.label(peer.name).classes("text-[13px] font-semibold text-slate-200 truncate")
                            ui.label(peer.role).classes("text-[11px] text-slate-400 truncate")
                        ui.badge(
                            "토론 참여" if participating else "토론 불참",
                            color="teal-8" if participating else "grey-8",
                        ).props("dense").classes("text-[11px] flex-shrink-0")
            if stale:
                ui.label(
                    f"현재 로스터에 없는 대상({', '.join(stale)})은 확인 시 목록에서 제외됩니다."
                ).classes("text-[11px] text-amber-300 mt-1")

            with ui.row().classes("w-full items-center gap-2 mt-3 no-wrap"):
                limit_in = ui.number(
                    "피자문 도구 호출 상한", value=state["max"], min=0,
                    max=TOOL_ITERATION_CEILING, step=1, format="%.0f",
                ).props("outlined dense dark").classes("w-56 text-xs")
                ui.label(
                    "자문 1회당 상대 에이전트가 사용할 수 있는 최대 도구 호출 수입니다. 0이면 도구 없이 답변합니다 "
                    "(상대 에이전트 고유의 상한을 초과하지 않습니다)."
                ).classes("text-[11px] text-slate-500 leading-snug")

            def confirm() -> None:
                try:
                    limit = int(limit_in.value if limit_in.value is not None else DEFAULT_PEER_TOOL_ITERATIONS)
                except (TypeError, ValueError):
                    limit = DEFAULT_PEER_TOOL_ITERATIONS
                state["max"] = max(0, min(TOOL_ITERATION_CEILING, limit))
                state["targets"] = (
                    None if mode.value == "all"
                    else [key for key, box in boxes.items() if box.value]
                )
                dialog.close()
                on_done()

            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                ui.button("취소", on_click=dialog.close).props("flat color=grey")
                ui.button("확인", on_click=confirm).props("unelevated color=indigo-6")

        dialog.open()

    def open_skills(self, agent_key: str) -> None:
        """이 에이전트가 불러 사용할 수 있는 스킬을 선택합니다.

        도구 할당과 동일하게 `conf.json`에 저장되어 **아직 시작하지 않은 대화**에 적용되며,
        이미 시작된 대화는 첫 발언 시 고정된 할당 구성을 그대로 유지하므로 동일한 잠금 규칙을 따릅니다.
        반면 스킬의 본문 내용과 활성화·비활성화 상태는 모든 대화에 즉시 반영됩니다.
        """
        if self.changes.blocked_for_agent_admin():
            return

        agent = self.state.find_agent(agent_key)
        if agent is None:
            ui.notify(f"'{agent_key}' 에이전트를 찾을 수 없습니다.", type="warning", position="bottom-right")
            return

        skills, root = self.reads.skills_view()

        allowed = list(agent.allowed_skills or [])
        # 폴더에서 삭제된 스킬이 설정에 남아 있을 수 있으므로 임의로 제거하지 않고
        # 화면에 표시하여 사용자가 직접 선택 해제해 정리할 수 있게 합니다.
        known = {s.name for s in skills}
        orphans = [name for name in allowed if name not in known]
        boxes: Dict[str, ui.checkbox] = {}

        with ui.dialog() as dialog, ui.card().classes(
            "p-4 w-[560px] max-w-full bg-slate-900 text-white border border-slate-700"
        ):
            ui.label(f"{agent.name} · 스킬 할당").classes("text-lg font-bold")
            ui.label(
                "이 에이전트가 발언 중 불러 사용할 수 있는 스킬입니다. conf.json에 저장되어 아직 "
                "시작되지 않은 세션과 향후 생성할 세션에 적용됩니다. 이미 시작된 세션은 시작 시점의 "
                "할당 구성을 그대로 유지합니다. 스킬의 본문 내용과 활성화/비활성화 상태는 모든 세션에 즉시 적용됩니다."
            ).classes("text-[12px] text-amber-400 mb-2 leading-snug")

            if not skills and not orphans:
                ui.label(
                    f"스킬 폴더({root})에 등록된 스킬이 없습니다. `<이름>/SKILL.md` 폴더를 추가하면 목록에 표시됩니다."
                ).classes("text-[13px] text-slate-400")

            with ui.column().classes("w-full gap-1 max-h-[46vh] overflow-y-auto"):
                for skill in skills:
                    with ui.row().classes("w-full items-start gap-2 no-wrap"):
                        boxes[skill.name] = ui.checkbox(value=skill.name in allowed).props(
                            "dense dark color=sky-4"
                        )
                        with ui.column().classes("gap-0 min-w-0"):
                            with ui.row().classes("items-center gap-1 no-wrap"):
                                ui.label(skill.name).classes("text-[13px] font-semibold text-slate-200")
                                skill_state_badge(skill, size="text-[13px]")
                            ui.label(skill.problem or skill.description).classes(
                                "text-[11px] leading-snug "
                                + ("text-rose-300" if skill.problem else "text-slate-400")
                            )

                for name in orphans:
                    with ui.row().classes("w-full items-center gap-2 no-wrap"):
                        boxes[name] = ui.checkbox(value=True).props("dense dark color=amber-6")
                        ui.label(name).classes("text-[13px] font-semibold text-amber-300")
                        ui.badge("폴더에 없음", color="amber-9").props("dense").classes("text-[13px]")

            async def do_save() -> None:
                chosen = [name for name, box in boxes.items() if box.value]
                dialog.close()
                await self.changes.apply_conf_change(
                    lambda: self.writes.set_agent_skills(agent_key, chosen),
                    f"'{agent.name}' 에이전트의 스킬을 {len(chosen)}개로 저장하였습니다."
                    if chosen else f"'{agent.name}' 에이전트에 스킬을 할당하지 않았습니다.",
                    # MCP 서버 구성 자체는 변경되지 않으므로 서버를 재시작하지 않습니다.
                    restart_servers=False,
                )

            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                ui.button("취소", on_click=dialog.close).props("flat color=grey")
                ui.button("저장", on_click=do_save).props("unelevated color=indigo-6")

        dialog.open()

    def open_modalities(self, agent_key: str) -> None:
        """@멘션한 파일 중 이 에이전트의 모델에 내용을 직접 전달할 입력 형식을 선택합니다.

        도구·스킬 할당과 동일하게 conf.json에 저장되어 **아직 시작하지 않은 대화**에 적용되며, 이미 시작된
        대화는 첫 발언 시 고정된 구성을 유지합니다. 모두 비워 두면 텍스트와 파일 경로만 전달받습니다.
        """
        if self.changes.blocked_for_agent_admin():
            return

        agent = self.state.find_agent(agent_key)
        if agent is None:
            ui.notify(f"'{agent_key}' 에이전트를 찾을 수 없습니다.", type="warning", position="bottom-right")
            return

        allowed = set(agent.allowed_modalities or [])
        boxes: Dict[str, ui.checkbox] = {}

        with ui.dialog() as dialog, ui.card().classes(
            "p-4 w-[520px] max-w-full bg-slate-900 text-white border border-slate-700"
        ):
            ui.label(f"{agent.name} · 입력 모달").classes("text-lg font-bold")
            ui.label(
                "입력창에서 @멘션한 파일 중 선택한 형식은 파일 경로와 함께 내용을 Base64로 인코딩하여 이 에이전트의 모델에 직접 "
                "전달합니다. 모두 비워 두면 기본 동작대로 텍스트와 파일 경로만 전달합니다. conf.json에 저장되어 아직 "
                "시작되지 않은 세션과 향후 생성할 세션에 적용되며, 이미 시작된 세션은 시작 시점의 구성을 유지합니다."
            ).classes("text-[12px] text-amber-400 mb-2 leading-snug")

            with ui.column().classes("w-full gap-1"):
                for kind in INPUT_MODALITIES:
                    with ui.row().classes("w-full items-start gap-2 no-wrap"):
                        boxes[kind] = ui.checkbox(value=kind in allowed).props("dense dark color=purple-3")
                        with ui.column().classes("gap-0 min-w-0"):
                            ui.label(MODALITY_LABELS[kind]).classes("text-[13px] font-semibold text-slate-200")
                            ui.label(", ".join(extensions_of(kind))).classes(
                                "text-[11px] leading-snug text-slate-400"
                            )

            ui.label(
                f"파일당 최대 {format_size(MAX_ATTACHMENT_BYTES)}이며, 멘션한 턴의 발언에만 첨부됩니다. 도구가 반환한 "
                f"이미지·파일도 동일한 설정을 따릅니다. 모델이 지원하지 않는 형식이면 요청이 거부될 수 있으며, 그 경우 첨부 내용 없이 "
                f"발언을 이어 가고 발언 상단에 안내 문구를 표시합니다."
            ).classes("text-[11px] text-slate-500 mt-2 leading-snug")

            async def do_save() -> None:
                chosen = [kind for kind, box in boxes.items() if box.value]
                dialog.close()
                labels = ", ".join(MODALITY_LABELS[kind] for kind in chosen)
                await self.changes.apply_conf_change(
                    lambda: self.writes.set_agent_modalities(agent_key, chosen),
                    f"'{agent.name}' 에이전트가 {labels} 파일을 직접 받도록 저장하였습니다."
                    if chosen else f"'{agent.name}' 에이전트는 글과 파일 경로만 받도록 저장하였습니다.",
                    # MCP 서버 구성 자체는 변경되지 않으므로 서버를 재시작하지 않습니다.
                    restart_servers=False,
                )

            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                ui.button("취소", on_click=dialog.close).props("flat color=grey")
                ui.button("저장", on_click=do_save).props("unelevated color=indigo-6")

        dialog.open()

    def open_model_settings(self, agent_key: str) -> None:
        """에이전트 풀에서 System 2 생성형 LLM ↔ System 1 결정 LLM(Jev/Laya)을 전환하고 모델 설정을 저장합니다."""
        if self.changes.blocked_for_agent_admin():
            return

        agent = self.state.find_agent(agent_key)
        if agent is None:
            ui.notify(f"'{agent_key}' 에이전트를 찾을 수 없습니다.", type="warning", position="bottom-right")
            return

        sources = self._model_sources(agent_key)
        dcfg = agent.decision_llm
        with ui.dialog() as dialog, ui.card().classes(
            "p-4 w-[620px] max-w-full bg-slate-900 text-white border border-slate-700"
        ):
            _model_dialog_title(agent)
            with ui.column().classes("w-full gap-2.5 max-h-[64vh] overflow-y-auto pr-1"):
                mode_radio = _model_mode_radio(dcfg.enabled, is_orchestrator=agent.key == ORCHESTRATOR_KEY)
                s1 = _system1_box(sources, dcfg)
                with ui.column().classes(
                    "w-full gap-2 p-2.5 rounded-lg bg-slate-800/40 border border-slate-700/80"
                ):
                    ui.label("🤖 System 2 생성형 LLM").classes("text-xs font-bold text-indigo-300")
                    picker = ModelPicker(
                        llm=sources.global_llm if sources.global_llm is not None else LLMConfig(),
                        raw_agents=sources.raw_agents,
                        raw_entry=sources.raw_entry,
                    )
                _emphasise_system1(mode_radio, s1.box)

            async def do_save() -> None:
                await self._save_model_settings(agent_key, agent, dialog, mode_radio, s1, picker)

            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                ui.button("취소", on_click=dialog.close).props("flat color=grey")
                ui.button("저장", on_click=do_save).props("unelevated color=indigo-6")

        self.changes.link_env_reload(picker, s1.picker)
        self.changes.refresh_when_closed(dialog)
        dialog.open()

    def _model_sources(self, agent_key: str) -> "_ModelSources":
        """대화상자가 읽는 원본: 이 에이전트의 conf.json 블록과 decision_llm, 전역 llm, 모든 에이전트 블록."""
        raw_entry = self.reads.raw_agent_entry(agent_key) or {}
        raw_dl = raw_entry.get("decision_llm")
        try:
            cfg = self.reads.config()
        except Exception:  # noqa: BLE001
            cfg = None
        return _ModelSources(
            raw_entry=raw_entry,
            raw_dl=dict(raw_dl) if isinstance(raw_dl, dict) else {},
            global_llm=getattr(cfg, "llm", None),
            raw_agents=self.reads.raw_agents(),
        )

    async def _save_model_settings(
        self,
        agent_key: str,
        agent: Agent,
        dialog: ui.dialog,
        mode_radio: ui.radio,
        s1: "_System1Inputs",
        picker: ModelPicker,
    ) -> None:
        """두 선택기의 값을 읽어 저장합니다. 어느 쪽이든 입력이 틀리면 알리고 창을 그대로 둡니다."""
        enable_s1 = mode_radio.value == "system1"
        try:
            dl_choice = s1.picker.result()
        except UserInputError as e:
            notify_error(e, position="bottom-right")
            return
        dl_payload: Dict[str, Any] = {
            "enabled": enable_s1,
            "backend": dl_choice.backend,
            "threshold": _clamped(s1.threshold.value, DEFAULT_DECISION_THRESHOLD, 0.0, 1.0),
            "timeout": _clamped(s1.timeout.value, DEFAULT_DECISION_TIMEOUT, 1.0, 300.0),
        }
        dl_payload.update(dl_choice.fields)

        try:
            picked = picker.result()
        except UserInputError as e:
            notify_error(e, position="bottom-right")
            return
        s2_overrides, s2_clears = _split_system2(picked)

        dialog.close()
        summary_mode = (
            f"System 1 결정 LLM ({dl_choice.backend.upper()})"
            if enable_s1
            else f"System 2 생성형 LLM ({s2_overrides.get('model') or agent.model})"
        )
        await self.changes.apply_agent_change(
            lambda: self.writes.set_agent_model_settings(
                agent_key,
                dl_payload,
                clear_decision_api_key=dl_choice.clear_api_key,
                system2_overrides=s2_overrides or None,
                clear_system2_fields=s2_clears or None,
            ),
            f"'{agent.name}' 에이전트의 모델 모드를 {summary_mode}(으)로 저장하였습니다.",
        )


# ------------------------------------------------- 모델 설정 대화상자 조각


@dataclass
class _ModelSources:
    raw_entry: Dict[str, Any]
    raw_dl: Dict[str, Any]
    global_llm: Optional[LLMConfig]
    raw_agents: Dict[str, Any]


@dataclass
class _System1Inputs:
    box: ui.column
    picker: DecisionPicker
    threshold: ui.number
    timeout: ui.number


def _model_dialog_title(agent: Agent) -> None:
    dcfg = agent.decision_llm
    with ui.row().classes("w-full items-center justify-between gap-2"):
        ui.label(f"{agent.name} · 모델 전환 및 설정").classes("text-lg font-bold")
        ui.badge(
            f"현재: System 1 ({dcfg.backend.upper()})" if dcfg.enabled else "현재: System 2 (기본)",
            color="cyan-8" if dcfg.enabled else "indigo-8",
        ).props("dense").classes("text-xs")
    ui.label(
        "conf.json에 저장되어 아직 시작하지 않은 세션과 향후 생성할 세션에 적용됩니다. "
        "API 키는 .env에 설정하고 conf.json에는 ${변수} 참조만 저장합니다."
    ).classes("text-[12px] text-amber-400 mb-1 leading-snug")


def _model_mode_radio(system1_enabled: bool, *, is_orchestrator: bool) -> ui.radio:
    """System 2 / System 1 고르기와, 이 에이전트에서 System 1 이 맡는 일의 설명."""
    mode_radio = ui.radio(
        {
            "system2": "System 2 — 생성형 LLM (기본값 · 산문 추론 및 도구 루프)",
            "system1": "System 1 — 결정 LLM (Jev / Laya · 단일 패스 확률·척도·선택 판정)",
        },
        value="system1" if system1_enabled else "system2",
    ).props("dense dark color=cyan-4").classes("text-[13px] font-semibold")
    ui.label(
        (
            "오케스트레이터에서 System 1을 켜면 그래프 게이트 분기·발언자 지명·서브 토론 개시 판단을 "
            "Jev/Laya 단일 패스로 수행하고, 계획 수립·결정 장부·최종 결론 합성은 아래 System 2 모델을 유지합니다."
        )
        if is_orchestrator
        else (
            "전문가 에이전트에서 System 1을 켜면 발언 차례에 도구 루프 대신 Jev/Laya(/v1/systemone) "
            "단일 패스로 타당성 확률(noul)·품질 척도(score)·권고 조치(choice)를 평가합니다."
        )
    ).classes("text-[11px] text-slate-400 -mt-1 leading-snug")
    return mode_radio


def _system1_box(sources: _ModelSources, dcfg: DecisionLLMConfig) -> _System1Inputs:
    """System 1 결정 LLM 칸: 키가 어디서 오는지, 백엔드·모델 선택기, 임계치·타임아웃."""
    with ui.column().classes(
        "w-full gap-2 p-2.5 rounded-lg bg-slate-800/60 border border-cyan-900/60"
    ) as box:
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("⚡ System 1 결정 LLM 설정 (Jev / Laya)").classes(
                "text-xs font-bold text-cyan-300"
            )
            text, color = _decision_key_badge(str(sources.raw_dl.get("api_key") or "").strip(), dcfg)
            ui.badge(text, color=color).props("dense").classes("text-[11px]")

        picker = DecisionPicker(
            raw_dl=sources.raw_dl,
            global_dl=sources.global_llm.decision_llm if sources.global_llm is not None else DecisionLLMConfig(),
            backend=dcfg.backend,
        )

        with ui.row().classes("w-full gap-2 items-center flex-wrap"):
            threshold = ui.number(
                "판정 임계치 (threshold)",
                value=float(dcfg.threshold),
                min=0.0,
                max=1.0,
                step=0.05,
                format="%.2f",
            ).props("outlined dense dark").classes("w-44 text-xs")
            timeout = ui.number(
                "타임아웃(초)",
                value=float(dcfg.timeout),
                min=1.0,
                max=300.0,
                step=1.0,
                format="%.0f",
            ).props("outlined dense dark").classes("w-36 text-xs")
    return _System1Inputs(box=box, picker=picker, threshold=threshold, timeout=timeout)


def _decision_key_badge(raw_key: str, dcfg: DecisionLLMConfig) -> Tuple[str, str]:
    """(배지 글, 색): 결정 LLM 키가 conf.json 평문인지, 참조인지, .env 기본 키인지, 없는지."""
    if raw_key and "${" not in raw_key:
        return "conf.json 평문 키", "amber-8"
    if raw_key:
        return "키: conf.json 참조", "teal-8"
    if dcfg.has_env_api_key:
        return ".env 기본 키 연결됨", "teal-8"
    return "API 키 없음 (.env 권장)", "grey-8"


def _emphasise_system1(mode_radio: ui.radio, box: ui.column) -> None:
    """System 1 을 고르면 그 칸을 또렷하게, 아니면 흐리게."""

    def sync() -> None:
        if box.is_deleted:
            return
        if mode_radio.value == "system1":
            box.classes(remove="opacity-70", add="border-cyan-500/70")
        else:
            box.classes(remove="border-cyan-500/70", add="opacity-70")

    mode_radio.on_value_change(lambda _: sync())
    sync()


def _clamped(value: Any, default: float, low: float, high: float) -> float:
    """숫자 칸의 값. 비었거나 숫자가 아니면 기본값, 범위를 넘으면 끝값."""
    try:
        number = float(value if value is not None else default)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _split_system2(picked: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], List[str]]:
    """모델 선택기 결과 → (적을 값, 지울 필드). 빈 값은 지워서 전역 llm 을 따르게 합니다."""
    overrides: Dict[str, Any] = {}
    clears: List[str] = []
    for field_name, value in (picked or {}).items():
        if value:
            overrides[field_name] = value
        else:
            clears.append(field_name)
    return overrides, clears
