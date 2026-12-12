"""로스터 패널 — 에이전트 카드 줄: 카드 그리기, 참여 선택, 드래그로 순서 바꾸기, 진영 바꾸기, 발언 순서 미리보기."""

from __future__ import annotations

from typing import Any, Callable, List, Optional

from nicegui import ui

from app.agents.base import Agent
from app.agents.media import MODALITY_LABELS
from app.config import DEBATE_STANCES, ORCHESTRATOR_KEY
from app.orchestration.roster_service import RosterService
from app.orchestration.strategies import STRATEGY_MAP, resolve_strategy_name
from app.ui.components.roster.changes import RosterChanges
from app.ui.components.roster.common import (
    JS_DRAG_END,
    JS_DRAG_LEAVE,
    JS_DRAG_OVER,
    JS_DRAG_START,
    JS_DROP,
    STANCE_COLORS,
    STANCE_LABELS,
    STANCE_PREVIEW_CLASSES,
    dropped_after,
)
from app.ui.components.roster.state import RosterState, order_preview_note


class AgentCardsComponent:
    """카드 줄과 그 위아래의 일괄 선택·발언 순서 미리보기. 카드 메뉴가 여는 창과 관리 조작은 콜백으로 받습니다."""

    def __init__(
        self,
        state: RosterState,
        service: RosterService,
        changes: RosterChanges,
        *,
        open_tools: Callable[[str], None],
        open_skills: Callable[[str], None],
        open_modalities: Callable[[str], None],
        open_delete: Callable[[str], None],
        disable_agent: Callable[[str], Any],
        on_selection_changed: Callable[[], None],
        refresh_disabled: Callable[[], None],
        open_model: Optional[Callable[[str], None]] = None,
    ):
        self.state = state
        self.service = service
        self.changes = changes
        self.open_tools = open_tools
        self.open_skills = open_skills
        self.open_modalities = open_modalities
        self.open_delete = open_delete
        self.disable_agent = disable_agent
        self.on_selection_changed = on_selection_changed
        self.refresh_disabled = refresh_disabled
        self.open_model = open_model
        self.cards_row: Optional[ui.row] = None
        self.order_preview: Optional[ui.row] = None
        # 참여 체크박스를 한꺼번에 켜고 끄는 버튼. 체크박스가 잠길 때 함께 잠깁니다 (`fill`).
        self.select_all_btn: Optional[ui.button] = None
        self.select_none_btn: Optional[ui.button] = None

    def build(self) -> None:
        with ui.row().classes("w-full items-center gap-1 -mt-1"):
            self.select_all_btn = (
                ui.button("모두 선택", icon="done_all", on_click=lambda: self.on_select_all(True))
                .props("flat dense no-caps color=indigo-4")
                .classes("text-[11px]")
            )
            self.select_all_btn.tooltip(
                "이 대화에 참여할 전문가 에이전트를 모두 선택합니다 (오케스트레이터는 항상 참여 · conf.json 설정은 유지)"
            )
            self.select_none_btn = (
                ui.button("모두 선택 해제", icon="remove_done", on_click=lambda: self.on_select_all(False))
                .props("flat dense no-caps color=grey-5")
                .classes("text-[11px]")
            )
            self.select_none_btn.tooltip(
                "이 대화에 참여할 전문가 에이전트를 모두 선택 해제합니다 (오케스트레이터는 항상 참여 · conf.json 설정은 유지)"
            )

        self.cards_row = ui.row().classes("w-full gap-2 flex-wrap")
        self.fill(self.state.roster_agents())

        # 카드가 놓인 순서가 곧 발언 순서인 전략은 순차 토론뿐입니다.
        # 디베이트는 진영끼리 교차시키고, 지명·병렬은 매 라운드
        # 오케스트레이터가 정합니다. 그 차이가 화면에 없으면 사람은
        # 카드 순서대로 돌 것이라 믿게 됩니다.
        self.order_preview = ui.row().classes(
            "w-full items-center gap-1.5 flex-wrap -mt-1"
        )
        self.refresh_order_preview()

    @property
    def built(self) -> bool:
        return self.cards_row is not None and not self.cards_row.is_deleted

    def fill(self, agents: List[Agent]) -> None:
        """카드 줄을 비우고 지금 보기 방식으로 다시 채웁니다."""
        self.cards_row.clear()
        hidden = 0
        with self.cards_row:
            for ag in agents:
                p = self.state.current_personas.get(ag.key) if self.state.current_personas else None
                if not self._build_card(ag, persona=p):
                    hidden += 1
            if hidden:
                ui.label(f"비활성 {hidden}개 숨김").classes(
                    "text-[12px] text-slate-500 self-center"
                )
        # 체크박스와 같은 규칙으로 잠급니다. 잠금이 바뀌는 곳은 모두 카드를 다시 그리므로 여기 한 곳이면 됩니다.
        locked = self.state.selection_locked
        for button in (self.select_all_btn, self.select_none_btn):
            if button is not None and not button.is_deleted:
                button.set_enabled(not locked)
        # 단일 에이전트 채팅은 한 명만 고르므로 '모두 선택' 이 뜻이 없습니다.
        if self.select_all_btn is not None and not self.select_all_btn.is_deleted and self.state.single_agent:
            self.select_all_btn.set_enabled(False)

    def set_view_option(self, name: str, value: bool) -> None:
        """요약 보기 / 비활성 숨기기 옵션을 반영합니다. 화면 표시만 달라지므로 카드와 비활성 에이전트 행만 다시 그립니다."""
        setattr(self.state, name, bool(value))
        if self.cards_row is None or self.cards_row.is_deleted:
            return
        self.fill(self.state.roster_agents())
        self.refresh_disabled()

    def _build_card(self, agent: Agent, persona: Optional[Any] = None) -> bool:
        """카드 하나를 그립니다. 비활성 숨기기로 감췄으면 False."""
        is_orchestrator = (agent.key == "orchestrator")
        graph_keys = self.state.graph_agent_keys
        is_active = (
            agent.key in graph_keys if graph_keys is not None
            else self.state.selected_agents.get(agent.key, True)
        )
        # 단일 에이전트 채팅은 오케스트레이터를 쓰지 않습니다 (ADR-067). 참여에서 빠진 카드처럼 흐리게 둡니다.
        orchestrator_unused = is_orchestrator and self.state.single_agent
        if orchestrator_unused:
            is_active = False

        display_name = persona.name if (persona and getattr(persona, "name", None)) else agent.name
        display_role = persona.role if (persona and getattr(persona, "role", None)) else agent.role
        is_customized = getattr(persona, "is_customized", False) if persona else False

        if self.state.hide_inactive and not is_active and not is_orchestrator:
            return False

        # 이름 행 양쪽으로 드래그 핸들과 (체크박스 + ⋮)가 배치되면서 가운데 영역이
        # 좁아지므로, 카드 폭을 넓혀 이름·역할·배지가 온전히 표시되도록 합니다.
        if self.state.compact_cards:
            card_cls = "px-2 py-1 rounded-lg border max-w-[300px] overflow-hidden transition-all "
        else:
            card_cls = "p-2 rounded-lg border flex-grow max-w-[340px] min-w-[270px] transition-all "
        card_cls += "bg-slate-800/90 border-indigo-500/60" if is_active else "bg-slate-900/60 border-slate-800 opacity-50"

        # 순서를 변경할 수 있을 때만 드래그를 활성화합니다. 오케스트레이터는 라운드
        # 외곽에서 동작하므로 발언 순서 정렬 대상에서 제외합니다.
        reorderable = not is_orchestrator and not self.state.admin_lock_reason()
        if reorderable:
            card_cls += " cursor-grab"

        card = ui.card().classes(card_cls)
        # 색상을 직접 지정한 에이전트는 테두리에도 해당 색상을 적용합니다. 지정하지 않았으면
        # 기본 색상(활성=인디고 / 비활성=회색)을 유지합니다 — 로스터에서는 활성 상태를
        # 식별하는 것이 우선이며, 사용자 지정 색상은 그 위에 보조로 표시합니다.
        if is_active and (agent.card_color or "").strip():
            card.style(f"border-color: {agent.badge_color}")
        if reorderable:
            card.props('draggable="true"')
            # 서버로 전달되는 이벤트는 드래그 1회당 세 번뿐입니다(시작·드롭·종료).
            # 커서를 따라 발생하는 dragover/dragleave는 브라우저 내에서만 처리됩니다.
            card.on("dragstart", lambda _, k=agent.key: self.on_drag_start(k),
                    js_handler=JS_DRAG_START)
            card.on("dragend", lambda _: self.on_drag_end(), js_handler=JS_DRAG_END)
            card.on("dragover", js_handler=JS_DRAG_OVER)
            card.on("dragleave", js_handler=JS_DRAG_LEAVE)
            card.on(
                "drop",
                lambda e, k=agent.key: self.on_drop_on(k, dropped_after(e)),
                js_handler=JS_DROP,
            )

        if self.state.compact_cards:
            # 요약 보기 — 아이콘과 이름만. 참여 여부는 흐림으로, 나머지는 툴팁으로 읽습니다.
            with card:
                with ui.row().classes("w-full items-center gap-1.5 no-wrap min-w-0 overflow-hidden"):
                    ui.avatar(agent.avatar, color=agent.color, text_color="white", size="xs").classes(
                        "flex-shrink-0"
                    )
                    ui.label(display_name).classes("text-[13px] font-bold truncate min-w-0")
                ui.tooltip(
                    f"{display_name} — {display_role}\r\nmodel: {agent.model}"
                    + ("\r\n드래그하여 발언 순서를 변경합니다" if reorderable else "")
                ).classes("whitespace-pre-line text-[11px]")
            return True

        with card:
            with ui.row().classes("w-full items-start justify-between no-wrap"):
                # 아이콘 줄 아래에 이름·역할을 늘 따로 둡니다. 한 줄에 나란히 두면 이름이
                # 길 때만 줄이 꺾여, 카드마다 모양이 달라졌습니다.
                with ui.column().classes("gap-0.5 min-w-0 flex-grow overflow-hidden"):
                    with ui.row().classes("items-center gap-1 no-wrap"):
                        if reorderable:
                            ui.icon("drag_indicator", size="14px").classes(
                                "text-slate-600 flex-shrink-0"
                            ).tooltip("드래그하여 발언 순서를 변경합니다.")
                        ui.avatar(agent.avatar, color=agent.color, text_color="white", size="22px").classes(
                            "flex-shrink-0"
                        )
                    with ui.column().classes("gap-0 min-w-0 w-full"):
                        with ui.row().classes(
                            "items-center gap-1 no-wrap min-w-0 w-full overflow-hidden"
                        ):
                            # 좁아지면 줄어드는 것은 이름입니다. 뱃지는 짧고,
                            # 잘리면 무슨 뱃지인지 알 수 없게 됩니다.
                            ui.label(display_name).classes(
                                "text-[13px] font-bold truncate min-w-0"
                            )
                            if is_customized:
                                ui.badge("수정됨", color="indigo-7").props("dense").classes(
                                    "flex-shrink-0 text-[13px]"
                                )
                            # conf.json에서는 삭제되었으나 이 세션의 스냅샷에는 남아 있는
                            # 에이전트입니다. 계속 발언에 참여하므로 카드에도 표시합니다.
                            if agent.debate_stance != "neutral":
                                ui.badge(
                                    STANCE_LABELS[agent.debate_stance],
                                    color=STANCE_COLORS[agent.debate_stance],
                                    ).props("dense").classes("flex-shrink-0 text-[13px]").tooltip(
                                    "디베이트 전략에서의 진영"
                                )
                            if self.state.personas_locked and self.state.agent_pool.get(agent.key) is None:
                                ui.badge("이 대화 전용", color="amber-8").props(
                                    "dense"
                                ).classes("flex-shrink-0 text-[13px]").tooltip(
                                    "conf.json에서는 삭제되었으나, 본 세션은 시작 시점의 "
                                    "구성을 계속 유지합니다."
                                )
                        ui.label(display_role).classes("text-[12px] text-slate-400 truncate w-full")

                if orchestrator_unused:
                    ui.badge("사용 안 함", color="grey-8").props("dense").classes("text-[13px]").tooltip(
                        "단일 에이전트 채팅은 오케스트레이터 없이 선택한 전문가 한 명과 대화합니다 "
                        "(계획·결정 장부·최종 합성 없음)."
                    )
                elif is_orchestrator:
                    ui.badge("필수", color="indigo-9").props("dense").classes("text-[13px]")
                else:
                    with ui.row().classes("items-center gap-0 no-wrap flex-shrink-0"):
                        cb = ui.checkbox(
                            value=is_active,
                            on_change=lambda e, k=agent.key, c=card: self.on_toggle(k, e.value, c),
                        ).props("dense dark color=indigo-4")
                        if graph_keys is not None:
                            # 그래프 토론의 참여자는 그래프가 정합니다. 여기서 끄고 켜도 반영되지
                            # 않으므로 손잡이를 잠그고 그래프를 따라 보여 줍니다.
                            cb.disable()
                            cb.tooltip("그래프 토론은 그래프에 배치된 에이전트가 참여합니다 — 그래프 편집 화면에서 변경하십시오.")
                        elif self.state.personas_locked:
                            cb.disable()
                            cb.tooltip("본 세션은 이미 토론이 시작되어 에이전트 구성이 고정되었습니다.")
                        else:
                            cb.tooltip("본 세션의 토론 참여 여부를 설정합니다 (conf.json 설정은 유지됩니다).")
                        # 진영·비활성화·삭제는 conf.json을 수정하는 작업이므로, 현재 세션에만
                        # 적용되는 참여 체크박스와 나란히 두면 혼동하기 쉬워 더보기 메뉴에 배치합니다.
                        admin_btn = ui.button(icon="more_vert").props(
                            "flat dense round size=10px color=slate-5"
                        )
                        admin_reason = self.state.admin_lock_reason()
                        if admin_reason:
                            admin_btn.disable()
                            admin_btn.tooltip(admin_reason)
                        else:
                            admin_btn.tooltip(
                                "디베이트 진영 배정 · 모델 설정 · 비활성화 · 삭제 (conf.json에 저장)"
                            )
                            with admin_btn, ui.menu().props("dark").classes("bg-slate-800"):
                                ui.label("디베이트 진영").classes(
                                    "px-4 pt-2 pb-1 text-[11px] font-bold text-slate-500"
                                )
                                for stance in DEBATE_STANCES:
                                    chosen = agent.debate_stance == stance
                                    ui.menu_item(
                                        ("✓ " if chosen else "　") + STANCE_LABELS[stance],
                                        on_click=lambda k=agent.key, s=stance:
                                            self.on_stance_change(k, s),
                                    ).classes(
                                        "text-[13px] " + ("text-indigo-300" if chosen else "")
                                    )
                                ui.separator().classes("bg-slate-700")
                                if self.open_model is not None:
                                    ui.menu_item(
                                        "모델 설정 전환 (S2 ↔ S1)...",
                                        on_click=lambda k=agent.key: self.open_model(k),
                                    ).classes("text-[13px] text-cyan-300")
                                ui.menu_item(
                                    "비활성화 (설정 유지)",
                                    on_click=lambda k=agent.key: self.disable_agent(k),
                                ).classes("text-[13px]")
                                ui.menu_item(
                                    "삭제",
                                    on_click=lambda k=agent.key: self.open_delete(k),
                                ).classes("text-[13px] text-rose-300")

            # Model / endpoint / decision-llm / sequential-thinking summary (from conf.json)
            with ui.row().classes("w-full items-center gap-1 mt-1 no-wrap"):
                model_reason = self.state.admin_lock_reason()
                if self.open_model is not None:
                    model_button = ui.button(
                        "모델",
                        icon="swap_horiz",
                        on_click=lambda _, k=agent.key: self.open_model(k),
                    ).props("flat dense no-caps size=sm color=amber-4").classes(
                        "flex-shrink-0 px-1"
                    ).style("font-size: 11px")
                    if model_reason:
                        model_button.disable()
                        model_button.tooltip(model_reason)
                    else:
                        model_button.tooltip(
                            "System 2 생성형 LLM ↔ System 1 결정 LLM(Jev/Laya) 전환 및 모델 설정 (conf.json에 저장)"
                        )
                else:
                    ui.icon("smart_toy", size="11px").classes("text-slate-500")
                ui.label(agent.display_model).classes("text-[12px] text-slate-400 truncate max-w-[120px]")
                if agent.decision_llm.enabled:
                    ui.badge(
                        f"S1·{agent.decision_llm.backend.upper()}",
                        color={"jev": "cyan-8", "laya": "deep-orange-8"}.get(agent.decision_llm.backend, "purple-8"),
                    ).props("dense").classes("text-[11px] flex-shrink-0").tooltip(
                        f"System 1 결정 LLM ({agent.decision_llm.label})"
                    )
                if agent.sequential_thinking.enabled and (not agent.decision_llm.enabled or is_orchestrator):
                    ui.badge(f"ST·{agent.sequential_thinking.mode}", color="teal-9").props("dense").classes("text-[12px]")
                if not agent.is_live:
                    # 엔드포인트가 없으면 발언 차례에 "연결 끊김"으로 기록됩니다.
                    ui.badge("미설정", color="red-9").props("dense").classes("text-[13px]")

            # 이 에이전트가 호출할 수 있는 MCP 서버 목록입니다. 도구 구성이 발언 품질을
            # 좌우하므로 conf.json을 직접 편집하지 않고도 카드에서 바로 설정할 수 있게 합니다.
            allowed = agent.allowed_mcp_servers or []
            with ui.row().classes("w-full items-center gap-1 mt-1 no-wrap"):
                # 아이콘 아래에 "도구 N" — stack은 아이콘과 텍스트를 세로로 배치합니다.
                tools_button = ui.button(
                    f"도구 {len(allowed)}",
                    icon="handyman",
                    on_click=lambda _, k=agent.key: self.open_tools(k),
                ).props("flat dense no-caps stack size=sm color=teal-4").classes(
                    "flex-shrink-0"
                ).style("font-size: 11px")  # size=sm이 글자 크기를 인라인(10px)으로 지정하므로 스타일로 덮어씁니다
                ui.label(", ".join(allowed) or "없음").classes(
                    "text-[12px] text-slate-500 truncate"
                )
                tools_reason = self.state.admin_lock_reason()
                if tools_reason:
                    tools_button.disable()
                    tools_button.tooltip(tools_reason)
                else:
                    tools_button.tooltip(
                        "해당 에이전트가 호출할 수 있는 MCP 서버와 내장 도구(peers · 동료 자문)를 선택합니다."
                    )

            # 이 에이전트가 불러 사용할 수 있는 스킬입니다. 할당은 도구와 동일한 규칙(구성 잠금)을 따르며,
            # 스킬의 활성화/비활성화는 설정 패널의 스킬 칩에서 수행합니다.
            skills = agent.allowed_skills or []
            with ui.row().classes("w-full items-center gap-1 no-wrap"):
                skills_button = ui.button(
                    f"스킬 {len(skills)}",
                    icon="auto_stories",
                    on_click=lambda _, k=agent.key: self.open_skills(k),
                ).props("flat dense no-caps stack size=sm color=sky-4").classes(
                    "flex-shrink-0"
                ).style("font-size: 11px")  # size=sm이 글자 크기를 인라인(10px)으로 지정하므로 스타일로 덮어씁니다
                ui.label(", ".join(skills) or "없음").classes(
                    "text-[12px] text-slate-500 truncate"
                )
                if tools_reason:
                    skills_button.disable()
                    skills_button.tooltip(tools_reason)
                else:
                    skills_button.tooltip("해당 에이전트가 불러 사용할 수 있는 스킬을 선택합니다.")

            # 입력창에서 @멘션한 파일 중 이 에이전트가 내용을 직접 전달받을 형식입니다. 할당은 도구·스킬과 동일한
            # 규칙(구성 잠금)을 따르며, 비어 있으면 텍스트와 파일 경로만 전달받습니다.
            modalities = agent.allowed_modalities or []
            with ui.row().classes("w-full items-center gap-1 no-wrap"):
                modalities_button = ui.button(
                    f"모달 {len(modalities)}",
                    icon="perm_media",
                    on_click=lambda _, k=agent.key: self.open_modalities(k),
                ).props("flat dense no-caps stack size=sm color=purple-3").classes(
                    "flex-shrink-0"
                ).style("font-size: 11px")  # size=sm이 글자 크기를 인라인(10px)으로 지정하므로 스타일로 덮어씁니다
                ui.label(", ".join(MODALITY_LABELS.get(m, m) for m in modalities) or "없음").classes(
                    "text-[12px] text-slate-500 truncate"
                )
                if tools_reason:
                    modalities_button.disable()
                    modalities_button.tooltip(tools_reason)
                else:
                    modalities_button.tooltip(
                        "@멘션한 파일 중 이 에이전트의 모델에 내용을 Base64로 직접 전달할 형식을 선택합니다."
                    )

            ui.tooltip(
                f"model: {agent.model}\r\n"
                f"decision llm: "
                f"{f'{agent.decision_llm.label} (threshold {agent.decision_llm.threshold:.2f})' if agent.decision_llm.enabled else 'disabled (System 2)'}\r\n"
                f"endpoint: {agent.endpoint_label}\r\n"
                f"temperature: {agent.temperature} / max_tokens: {agent.max_tokens}\r\n"
                f"sequential thinking: "
                f"{f'{agent.sequential_thinking.mode} (max {agent.sequential_thinking.max_steps} steps)' if agent.sequential_thinking.enabled else 'disabled'}\r\n"
                f"mcp: {', '.join(agent.allowed_mcp_servers) or '-'}\r\n"
                f"skills: {', '.join(agent.allowed_skills) or '-'}\r\n"
                f"modalities: {', '.join(agent.allowed_modalities) or '-'}"
            ).classes("whitespace-pre-line text-[11px]")
        return True

    def on_toggle(self, key: str, value: bool, card: Optional[ui.card] = None) -> None:
        if value and self.state.single_agent:
            # 단일 에이전트 채팅은 한 명과 대화합니다. 다른 전문가의 체크는 풀고, 카드 줄을 다시 그려 맞춥니다.
            self.state.select_only(key)
            self.fill(self.state.roster_agents())
            self.on_selection_changed()
            self.refresh_order_preview()
            self.changes.config_changed_later()
            return
        self.state.selected_agents[key] = value
        if self.state.hide_inactive and not value:
            # 참여에서 제외하는 즉시 숨김 대상이 되므로 행을 다시 그려 "N개 숨김" 표시도 갱신합니다.
            self.fill(self.state.roster_agents())
        elif card is not None and not card.is_deleted:
            if value:
                card.classes(
                    remove="bg-slate-900/60 border-slate-800 opacity-50",
                    add="bg-slate-800/90 border-indigo-500/60",
                )
            else:
                card.classes(
                    remove="bg-slate-800/90 border-indigo-500/60",
                    add="bg-slate-900/60 border-slate-800 opacity-50",
                )
        self.on_selection_changed()
        self.refresh_order_preview()
        self.changes.config_changed_later()

    def on_select_all(self, value: bool) -> None:
        """참여 체크박스를 한꺼번에 켜고 끕니다. 오케스트레이터는 늘 참여하므로 건드리지 않습니다.

        체크박스가 잠기는 경우(그래프 토론, 이미 시작된 대화)에는 아무것도 하지 않습니다.
        버튼도 그때 잠기지만, 화면이 낡았을 때를 위한 마지막 확인입니다.
        """
        if self.state.selection_locked or (value and self.state.single_agent):
            return
        self.state.select_all_specialists(value)
        if self.cards_row is not None and not self.cards_row.is_deleted:
            self.fill(self.state.roster_agents())
        self.on_selection_changed()
        self.refresh_order_preview()
        self.changes.config_changed_later()

    def on_drag_start(self, agent_key: str) -> None:
        self.state.dragging_key = agent_key

    def on_drag_end(self) -> None:
        self.state.dragging_key = None

    async def on_drop_on(self, target_key: str, after: bool = False) -> None:
        """드래그한 카드를 대상 카드의 앞(`after=False`) 또는 뒤에 배치합니다.

        `after`는 커서가 대상 카드의 어느 쪽 절반에 위치했는지를 나타냅니다. 이 값이 없으면
        항상 대상 카드 '앞'에만 삽입하게 되어 다음 두 동작이 불가능해집니다.

        * **오른쪽 이웃으로 한 칸 이동.** 기존 위치에서 제거하면 오른쪽 이웃이 원래 자리로 당겨지므로,
          그 앞에 다시 삽입하면 제자리가 되어 순서가 바뀌지 않습니다.
        * **맨 뒤로 이동.** 마지막 카드 앞이 가장 뒤쪽 삽입 위치가 되므로 마지막 자리로 보낼 수 없습니다.

        두 경우 모두 사용자에게는 "드래그가 동작하지 않는다"는 문제로 보였습니다.

        저장 시 `conf.json`의 `debate_priority`를 다시 부여하여, 화면에 표시되는 순서와
        실제 발언 순서가 일치하도록 합니다.
        """
        source_key = self.state.dragging_key
        self.state.dragging_key = None
        if not source_key or source_key == target_key:
            return
        if self.changes.blocked_for_agent_admin():
            return

        keys = [a.key for a in self.state.roster_agents()]
        if source_key not in keys or target_key not in keys:
            return
        keys.remove(source_key)
        keys.insert(keys.index(target_key) + (1 if after else 0), source_key)

        await self.changes.apply_agent_change(
            lambda: self.service.set_debate_order(keys),
            "발언 순서를 저장하였습니다: "
            + " → ".join(
                a.name for a in self.state.roster_agents() if a.key != ORCHESTRATOR_KEY
            ),
        )

    async def on_stance_change(self, agent_key: str, stance: str) -> None:
        """디베이트 전략에서의 진영을 바꿉니다."""
        if self.changes.blocked_for_agent_admin():
            return
        agent = self.state.find_agent(agent_key)
        display = agent.name if agent is not None else agent_key
        await self.changes.apply_agent_change(
            lambda: self.service.set_debate_stance(agent_key, stance),
            f"'{display}' 에이전트의 진영을 {STANCE_LABELS[stance]}(으)로 변경하였습니다.",
        )

    def refresh_order_preview(self) -> None:
        """발언 순서 미리보기를 지금 설정으로 다시 그립니다."""
        if self.order_preview is None or self.order_preview.is_deleted:
            return

        strategy = STRATEGY_MAP.get(resolve_strategy_name(self.state.strategy_name))
        speakers = self.state.speaking_order()
        self.order_preview.clear()

        with self.order_preview:
            ui.icon("format_list_numbered", size="xs").classes("text-slate-500 flex-shrink-0")
            ui.label("발언 순서:").classes(
                "text-[11px] font-semibold text-slate-400 flex-shrink-0"
            )
            if strategy is not None and strategy.runs_graph:
                ui.label(
                    "오케스트레이터가 턴마다 정합니다 — 체크한 전문가로 순서, 병렬 처리, 반복을 그립니다."
                    if strategy.draws_graph else
                    "그래프 설정에 따름 — 참여자, 순서, 병렬 처리, 반복은 선택된 그래프 정의를 따릅니다."
                ).classes("text-[11px] text-slate-400")
                return
            if strategy is None or not speakers:
                ui.label("참여할 전문가 에이전트가 없습니다.").classes(
                    "text-[11px] text-amber-400"
                )
                return

            parallel = strategy.orchestrator_dispatches_parallel
            for index, agent in enumerate(speakers):
                if index:
                    # 병렬은 순서가 없습니다. 화살표를 쓰면 없는 차례를 만듭니다.
                    ui.label("·" if parallel else "→").classes(
                        "text-[11px] text-slate-600 flex-shrink-0"
                    )
                chip = ui.label(
                    agent.name if parallel else f"{index + 1}. {agent.name}"
                ).classes(
                    "text-[11px] px-1.5 py-0.5 rounded flex-shrink-0 "
                    + STANCE_PREVIEW_CLASSES.get(
                        agent.debate_stance
                        if (strategy.name == "adversarial_debate" or agent.debate_stance == "diagnostician")
                        else "neutral",
                        STANCE_PREVIEW_CLASSES["neutral"],
                    )
                )
                chip.tooltip(f"{agent.role} · 우선순위 {agent.debate_priority}")

            ui.label(order_preview_note(strategy, speakers, self.state.parallel_limit)).classes(
                "text-[12px] text-slate-500 w-full leading-snug"
            )
