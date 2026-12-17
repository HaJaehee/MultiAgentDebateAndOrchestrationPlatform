"""로스터 패널 — 새 에이전트 추가 대화상자 (conf.json 에 기록).

LLM 세부 항목은 전역 `llm`(및 `.env`)의 유효 기본값으로 미리 채워지며, 수정하지 않은 항목은
conf.json에 기록하지 않아 전역 `llm` 설정을 계속 상속합니다. 단계적 사고와 결정 LLM 하위 블록도
같은 규칙이며, 그 계산은 화면과 떼어 `thinking_overrides` · `decision_overrides` 가 맡습니다.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from nicegui import ui

from app.ui.shared.notices import notify_error
from app.agents.catalog import server_options, skill_options
from app.agents.draft import AgentDraft, agent_key_for
from app.agents.host_tools import assignable_plugin_tools
from app.config import BARE_KEY_PATTERN, DEBATE_STANCES, agent_defaults_from_llm, prune_agent_overrides
from app.common.errors import UserInputError
from app.services.roster_reads import RosterReads
from app.services.roster_writes import RosterWrites
from app.ui.components.agent_appearance import AgentAppearanceEditor
from app.ui.components.decision_picker import DecisionChoice, DecisionPicker
from app.ui.components.model_picker import ModelPicker
from app.ui.components.roster.builder_dialog import FormBuilderChat
from app.ui.components.roster.changes import RosterChanges
from app.ui.components.roster.common import INT_AGENT_FIELDS, STANCE_LABELS
from app.ui.components.roster.widgets import peers_choice, plugin_tool_choice, skill_state_badge

_EXPANSION_CLASSES = "w-full bg-slate-800/40 rounded-lg border border-slate-800"
_SECTION_LABEL_CLASSES = "text-[11px] font-semibold text-slate-400 mt-1"


def thinking_overrides(default: Any, *, enabled: bool, mode: str, max_steps: int, show_steps: bool) -> Dict[str, Any]:
    """기본값과 다른 단계적 사고 항목만. 모두 같으면 빈 dict 라 `[llm.sequential_thinking]` 을 그대로 상속합니다."""
    thinking: Dict[str, Any] = {}
    if enabled != bool(default.enabled):
        thinking["enabled"] = enabled
    if mode != default.mode:
        thinking["mode"] = mode
    if max_steps != default.max_steps:
        thinking["max_steps"] = max_steps
    if show_steps != bool(default.show_steps):
        thinking["show_steps"] = show_steps
    if thinking and enabled:
        # 하위 블록을 생성할 때는 설정 파일만으로도 동작 구성을 파악할 수 있도록
        # 핵심 세 항목을 함께 기록합니다.
        thinking.setdefault("enabled", True)
        thinking.setdefault("mode", mode)
        thinking.setdefault("max_steps", max_steps)
    return thinking


def decision_overrides(default: Any, *, enabled: bool, choice: DecisionChoice, threshold: float) -> Dict[str, Any]:
    """기본값과 다른 결정 LLM 항목만. 새 에이전트에는 적힌 것이 없으니 빈 값(기본값 사용)은 적지 않습니다."""
    decision: Dict[str, Any] = {}
    if enabled != bool(default.enabled):
        decision["enabled"] = enabled
    if choice.backend != default.backend:
        decision["backend"] = choice.backend
    if abs(threshold - float(default.threshold)) > 1e-6:
        decision["threshold"] = threshold
    decision.update({k: v for k, v in choice.fields.items() if v})
    if decision and enabled:
        decision.setdefault("enabled", True)
        decision.setdefault("backend", choice.backend)
    return decision


class AddAgentDialog:
    """에이전트 추가 대화상자 하나. `open()` 이 그리고 열며, [추가] 가 `RosterWrites.add_agent` 로 기록합니다."""

    def __init__(self, reads: RosterReads, writes: RosterWrites, changes: RosterChanges, cfg: Any) -> None:
        self.reads = reads
        self.writes = writes
        self.changes = changes
        self.cfg = cfg
        self.defaults = agent_defaults_from_llm(cfg.llm)
        self.st_default = cfg.llm.sequential_thinking
        self.dl_default = cfg.llm.decision_llm
        self.existing_keys = set(cfg.agents.keys())
        self.text_fields: Dict[str, ui.input] = {}
        self.number_fields: Dict[str, ui.number] = {}
        self.boxes: Dict[str, ui.checkbox] = {}
        self.skill_boxes: Dict[str, ui.checkbox] = {}
        self._chat: Optional[FormBuilderChat] = None

    def open(self) -> None:
        with ui.dialog() as self.dialog, ui.card().classes(
            "p-4 w-[660px] max-w-full bg-slate-900 text-white border border-slate-700"
        ):
            with ui.row().classes("w-full items-center justify-between gap-2"):
                ui.label("에이전트 추가").classes("text-lg font-bold")
                ui.button("에이전트 만들기", icon="chat", on_click=lambda: self.open_chat()).props(
                    "flat dense no-caps color=teal-3"
                ).classes("mado-flash-once").tooltip("도우미와 대화하여 아래 양식을 채웁니다 (쉬운 화면의 '나만의 에이전트 만들기')")
            ui.label(
                "conf.json에 저장되어 향후 생성되는 모든 세션에 적용됩니다. "
                "이미 토론이 시작된 세션은 시작 시점의 구성을 그대로 유지합니다."
            ).classes("text-[11px] text-amber-400 mb-1 leading-snug")

            with ui.column().classes("w-full gap-2 max-h-[62vh] overflow-y-auto pr-1"):
                self._build_identity()
                self._build_persona()
                self._build_llm_section()
                self._build_thinking_section()
                self._build_decision_section()
                self._build_tool_choices()
                self._build_skill_choices()

            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                ui.button("취소", on_click=self.dialog.close).props("flat color=grey")
                ui.button("추가", on_click=self.do_add).props("unelevated color=indigo-6")

        self.changes.link_env_reload(self.picker, self.dl_picker)
        self.changes.refresh_when_closed(self.dialog)
        self.dialog.open()

    # ------------------------------------------------------------ 양식

    def _build_identity(self) -> None:
        with ui.row().classes("w-full gap-2 no-wrap"):
            self.key_in = ui.input("에이전트 키", placeholder="data_analyst").props(
                "outlined dense dark"
            ).classes("w-44 text-xs")
            self.key_in.tooltip("conf.json의 agents.<키>. 영문/숫자/밑줄/하이픈만 사용할 수 있습니다.")
            self.name_in = ui.input("이름", placeholder="Data Analyst").props(
                "outlined dense dark"
            ).classes("flex-grow text-xs")
        with ui.row().classes("w-full gap-2 no-wrap"):
            self.role_in = ui.input(
                "역할", placeholder="Data & Metrics Analysis"
            ).props("outlined dense dark").classes("flex-grow text-xs")
            self.stance_in = ui.select(
                {s: STANCE_LABELS[s] for s in DEBATE_STANCES},
                value="neutral", label="디베이트 진영",
            ).props("outlined dense dark options-dense").classes("w-36 text-xs")
            self.stance_in.tooltip(
                "디베이트 전략에서 제안(proponent) 또는 비판(critic) 등 담당할 진영입니다. "
                "다른 전략에서는 사용되지 않습니다"
            )
        ui.label(
            "발언 순서는 목록 맨 뒤에 추가됩니다. 추가 후 카드를 드래그하여 순서를 변경하십시오."
        ).classes("text-[12px] text-slate-500 -mt-1 leading-snug")

    def _build_persona(self) -> None:
        ui.label("카드 색 & 아이콘").classes(_SECTION_LABEL_CLASSES)
        # 아이콘 이미지 업로드 시 현재 입력 중인 에이전트 키를 파일명에 반영할 수 있도록 콜백으로 전달합니다.
        self.appearance = AgentAppearanceEditor(lambda: (self.key_in.value or "").strip())

        ui.label("페르소나 (시스템 프롬프트)").classes(_SECTION_LABEL_CLASSES)
        self.prompt_in = ui.textarea(
            placeholder=(
                "해당 에이전트가 토론에서 담당할 관점과 역할, 준수해야 할 원칙을 입력하십시오.\r\n"
                "예: 당신은 데이터 분석가입니다. 주장의 근거가 되는 지표를 요구하고, "
                "표본과 측정 방식의 한계를 지적합니다."
            ),
        ).props("outlined dense dark rows=5").classes("w-full text-xs")
        ui.label(
            "페르소나는 세션별로 개별 수정할 수 있습니다 (로스터의 '페르소나 편집'). "
            "여기서 입력한 값은 기본값으로 적용됩니다."
        ).classes("text-[12px] text-slate-500 -mt-1 leading-snug")

    def _text(self, field: str, label: str, hint: str = "") -> None:
        default = self.defaults.get(field)
        self.text_fields[field] = ui.input(
            label, value="" if default is None else str(default), placeholder=hint
        ).props("outlined dense dark").classes("flex-grow min-w-[180px] text-xs")

    def _number(self, field: str, label: str, step: float = 1, fmt: Optional[str] = None) -> None:
        self.number_fields[field] = ui.number(
            label, value=self.defaults.get(field), step=step, format=fmt,
        ).props("outlined dense dark").classes("w-40 text-xs")

    def _build_llm_section(self) -> None:
        with ui.expansion("LLM 설정", icon="smart_toy", value=False).classes(_EXPANSION_CLASSES):
            ui.label(
                "아래 값은 .env와 conf.json의 llm에서 가져온 현재 기본값입니다. "
                "그대로 두면 파일에 기록하지 않고 llm 설정을 상속하므로 .env를 변경하면 이 "
                "에이전트에도 함께 반영됩니다. 수정한 항목만 기록되며, "
                "API 키는 실제 값이 아니라 .env의 ${변수} 참조로 저장됩니다."
            ).classes("text-[12px] text-slate-500 leading-snug px-2 pb-1")
            with ui.column().classes("w-full gap-2 p-2 pt-0"):
                self.picker = ModelPicker(llm=self.cfg.llm, raw_agents=self.reads.raw_agents())
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    self._text("api_version", "api_version", "Azure 전용")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    self._number("temperature", "온도", step=0.05)
                    self._number("top_p", "top_p", step=0.05)
                    self._number("max_tokens", "응답 토큰", step=256, fmt="%.0f")
                    self._number("max_context_window", "컨텍스트 창", step=1024, fmt="%.0f")
                with ui.row().classes("w-full gap-2 flex-wrap items-center"):
                    self._number("timeout", "타임아웃(초)", step=10)
                    self._number("num_retries", "재시도", step=1, fmt="%.0f")
                    self._number("max_tool_iterations", "도구 루프 한도", step=1, fmt="%.0f")
                    self.drop_in = ui.checkbox(
                        "미지원 파라미터 자동 제거",
                        value=bool(self.defaults.get("drop_params", True)),
                    ).props("dense dark color=indigo-4").classes("text-xs")

    def _build_thinking_section(self) -> None:
        st = self.st_default
        with ui.expansion("단계적 사고 (Sequential Thinking)", icon="psychology", value=False).classes(
            _EXPANSION_CLASSES
        ):
            with ui.column().classes("w-full gap-2 p-2"):
                self.st_enabled = ui.checkbox(
                    "단계적 사고 사용", value=bool(st.enabled)
                ).props("dense dark color=teal-4").classes("text-xs")
                with ui.row().classes("w-full gap-2 items-center flex-wrap"):
                    self.st_mode = ui.select(
                        {"prompt": "prompt (프롬프트 주입)",
                         "native": "native (모델 추론 파라미터)",
                         "mcp": "mcp (sequential-thinking 서버)"},
                        value=st.mode, label="모드",
                    ).props("outlined dense dark options-dense").classes("w-56 text-xs")
                    self.st_steps = ui.number(
                        "최대 단계", value=st.max_steps, min=1, max=50, step=1, format="%.0f",
                    ).props("outlined dense dark").classes("w-32 text-xs")
                    self.st_show = ui.checkbox(
                        "사고 과정 노출", value=bool(st.show_steps)
                    ).props("dense dark color=teal-4").classes("text-xs")

    def _build_decision_section(self) -> None:
        dl = self.dl_default
        with ui.expansion("결정 LLM (System 1: Jev / Laya)", icon="bolt", value=False).classes(
            _EXPANSION_CLASSES
        ):
            with ui.column().classes("w-full gap-2 p-2"):
                ui.label(
                    "활성화하면 이 에이전트는 발언 차례에 System 1 결정 모델(Jev / Laya 등) 단일 패스 평가를 사용합니다. "
                    "API 키는 .env에 설정하고 conf.json에는 ${변수} 참조만 저장합니다."
                ).classes("text-[11px] text-slate-400 leading-snug")
                self.dl_enabled = ui.checkbox(
                    "System 1 결정 LLM 사용 (기본값은 System 2 생성형 LLM)",
                    value=bool(dl.enabled),
                ).props("dense dark color=cyan-4").classes("text-xs")
                self.dl_picker = DecisionPicker(raw_dl={}, global_dl=dl, backend=dl.backend)
                self.dl_threshold = ui.number(
                    "임계치", value=float(dl.threshold), min=0.0, max=1.0, step=0.05, format="%.2f",
                ).props("outlined dense dark").classes("w-28 text-xs")

    def _build_tool_choices(self) -> None:
        servers = self.cfg.mcp_servers
        ui.label("사용할 MCP 서버").classes(_SECTION_LABEL_CLASSES)
        if not servers:
            ui.label("conf.json에 등록된 MCP 서버가 없습니다.").classes("text-xs text-slate-500")
        with ui.row().classes("w-full gap-x-4 gap-y-1 flex-wrap"):
            for server_name, server_cfg in servers.items():
                with ui.row().classes("items-center gap-1 no-wrap"):
                    self.boxes[server_name] = ui.checkbox(value=False).props("dense dark color=indigo-4")
                    ui.label(server_name).classes("text-xs text-slate-200")
                    if not server_cfg.enabled:
                        ui.badge("꺼짐", color="grey-8").props("dense text-[11px]")
            peers_choice(self.boxes, checked=False, compact=True)
            for provider in assignable_plugin_tools():
                plugin_tool_choice(self.boxes, provider, checked=False, compact=True)

    def _build_skill_choices(self) -> None:
        skills, root = self.reads.skills_view()
        ui.label("사용할 스킬").classes(_SECTION_LABEL_CLASSES)
        if not skills:
            ui.label(f"스킬 폴더({root})에 등록된 스킬이 없습니다.").classes("text-xs text-slate-500")
        with ui.row().classes("w-full gap-x-4 gap-y-1 flex-wrap"):
            for skill in skills:
                with ui.row().classes("items-center gap-1 no-wrap"):
                    self.skill_boxes[skill.name] = ui.checkbox(value=False).props("dense dark color=sky-4")
                    ui.label(skill.name).classes("text-xs text-slate-200")
                    skill_state_badge(skill)
                    if skill.description:
                        ui.tooltip(skill.description).classes("text-[12px] max-w-[320px]")

    def _chosen(self, boxes: Dict[str, ui.checkbox]) -> List[str]:
        return [n for n, box in boxes.items() if box.value]

    # ------------------------------------------------------------ '에이전트 만들기' 도우미 대화

    def form_draft(self) -> AgentDraft:
        return AgentDraft(
            key=self.key_in.value, name=self.name_in.value, role=self.role_in.value,
            system_prompt=self.prompt_in.value,
            allowed_mcp_servers=self._chosen(self.boxes), allowed_skills=self._chosen(self.skill_boxes),
            card_color=self.appearance.card_color, icon=self.appearance.icon,
        )

    def apply_draft(self, draft: AgentDraft) -> None:
        """도우미 대화로 만든 설계도를 양식에 옮깁니다. 저장은 [추가] 그대로입니다."""
        # 빈 값으로는 덮어쓰지 않습니다. 체크 항목은 도우미에 노출된 목록만 반영하므로, 비활성 서버나
        # 오류 스킬처럼 목록 밖에서 직접 선택한 항목은 유지됩니다. 업로드한 이미지 아이콘은 sanitize_draft가
        # 비우므로 값이 비어 있으면 현재 값을 그대로 유지합니다.
        screen = self._chat
        if not (self.key_in.value or "").strip():
            self.key_in.set_value(agent_key_for(draft, self.existing_keys))
        for element, value in (
            (self.name_in, draft.name), (self.role_in, draft.role), (self.prompt_in, draft.system_prompt),
        ):
            if value:
                element.set_value(value)
        for name in (o.id for o in screen.servers if o.id in self.boxes):
            self.boxes[name].set_value(name in draft.allowed_mcp_servers)
        for name in (o.id for o in screen.skills if o.id in self.skill_boxes):
            self.skill_boxes[name].set_value(name in draft.allowed_skills)
        self.appearance.set_values(
            draft.card_color or self.appearance.card_color, draft.icon or self.appearance.icon,
        )

    def open_chat(self) -> None:
        if self._chat is None:
            self._chat = FormBuilderChat(server_options(self.cfg, guest=False), skill_options(), self.apply_draft)
        self._chat.open(self.form_draft())

    # ------------------------------------------------------------ [추가]

    def _identity_problem(self, key: str, name: str, role: str) -> str:
        if not key or not name or not role:
            return "키, 이름, 역할은 필수 입력 항목입니다."
        if not BARE_KEY_PATTERN.fullmatch(key):
            return "키는 영문, 숫자, 밑줄, 하이픈만 사용할 수 있으며, 숫자나 하이픈으로 시작할 수 없습니다."
        if key in self.existing_keys:
            return f"'{key}' 키를 가진 에이전트가 이미 존재합니다. 다른 키를 입력해 주십시오."
        return ""

    def _llm_overrides(self) -> Dict[str, Any]:
        """입력값 중 기본값과 다른 LLM 항목만. 모델 선택기가 거절하면 UserInputError."""
        raw: Dict[str, Any] = {"drop_params": bool(self.drop_in.value)}
        for field, element in self.text_fields.items():
            raw[field] = (element.value or "").strip()
        for field, element in self.number_fields.items():
            if element.value is None or element.value == "":
                continue
            raw[field] = int(element.value) if field in INT_AGENT_FIELDS else float(element.value)
        overrides = prune_agent_overrides(raw, self.defaults)
        # 새 에이전트에는 제거할 기존 설정이 없으므로, 선택한 연결과 모델 중 비어 있지 않은 항목만 추가합니다.
        overrides.update({f: v for f, v in (self.picker.result() or {}).items() if v})
        return overrides

    async def do_add(self) -> None:
        key = (self.key_in.value or "").strip()
        name = (self.name_in.value or "").strip()
        role = (self.role_in.value or "").strip()
        problem = self._identity_problem(key, name, role)
        if problem:
            ui.notify(problem, type="warning", position="bottom-right")
            return

        try:
            overrides = self._llm_overrides()
            dl_choice = self.dl_picker.result()
        except UserInputError as e:
            notify_error(e, position="bottom-right")
            return
        thinking = thinking_overrides(
            self.st_default,
            enabled=bool(self.st_enabled.value), mode=self.st_mode.value,
            max_steps=int(self.st_steps.value or self.st_default.max_steps),
            show_steps=bool(self.st_show.value),
        )
        threshold = self.dl_threshold.value
        decision = decision_overrides(
            self.dl_default, enabled=bool(self.dl_enabled.value), choice=dl_choice,
            threshold=float(threshold if threshold is not None else self.dl_default.threshold),
        )

        chosen = self._chosen(self.boxes)
        chosen_skills = self._chosen(self.skill_boxes)
        extra_kwargs = {"decision_llm": decision} if decision else {}

        self.dialog.close()
        await self.changes.apply_agent_change(
            lambda: self.writes.add_agent(
                key,
                name,
                role,
                system_prompt=self.prompt_in.value or "",
                allowed_mcp_servers=chosen,
                overrides=overrides,
                sequential_thinking=thinking,
                debate_stance=self.stance_in.value or "neutral",
                card_color=self.appearance.card_color,
                icon=self.appearance.icon,
                allowed_skills=chosen_skills,
                **extra_kwargs,
            ),
            f"'{name}' 에이전트를 추가하였습니다."
            + (f" (도구 {len(chosen)}개" if chosen else " (도구 없음")
            + (f", 스킬 {len(chosen_skills)}개)" if chosen_skills else ")"),
        )
