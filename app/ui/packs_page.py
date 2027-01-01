"""워크플로 팩 카탈로그·사전 점검·원클릭 설치·실행 페이지 — `/packs` (ADR-071).

`workflow_packs/<pack_id>/` 번들을 탐색하고, 환경변수·충돌·보안 규칙 diff를 사전 점검(Preflight)한 뒤
원자적으로 설치하거나 설치된 팩으로 바로 대화를 시작합니다.

* 보안 경계(ADR-068): 팩 설치·제거·`.zip` 가져오기·`.env` 다시 읽기는 `conf.json`·`skills/`·`data/graphs/`를
  변경하므로 서버 PC 로컬 접속(`is_server_pc_viewer`) 전용입니다.
* 실행 중인 토론이 있으면 로스터 전역 잠금 규칙에 따라 설치·제거를 차단합니다.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from nicegui import events, ui

from app.agents.pool import get_agent_pool
from app.common.errors import MadoError
from app.common.routes import PACKS_PAGE
from app.config import TIGHTEN_SECURITY_EFFECTS
from app.orchestration.run.runner import get_debate_runner
from app.services import pack_service
from app.services.pack_schema import MAX_ZIP_BYTES
from app.services.roster_apply import RosterApply
from app.ui.math_markdown import MathMarkdown
from app.ui.shared.notices import notify_error
from app.ui.shared.turn_controls import is_server_pc_viewer
from app.ui.theme import CUSTOM_CSS, FAVICON_SVG

logger = logging.getLogger(__name__)

_VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")

_STATE_BADGES = {
    "installed": ("설치됨", "emerald-8"),
    "partial": ("부분 설치", "amber-8"),
    "not_installed": ("미설치", "slate-7"),
}


def render_starter_prompt(template: str, values: Dict[str, str]) -> str:
    """`{{var}}` 자리표시자를 사용자 입력값으로 치환합니다."""
    def _sub(match: re.Match) -> str:
        key = match.group(1)
        val = (values.get(key) or "").strip()
        return val if val else match.group(0)

    return _VAR_RE.sub(_sub, template or "")


def _notify(message: str, level: str = "positive") -> None:
    ui.notify(message, type=level, position="bottom-right", multi_line=True)


def create_packs_page() -> None:
    """`/packs` 경로를 등록합니다."""

    @ui.page(PACKS_PAGE, title="워크플로 팩 · MADO", favicon=FAVICON_SVG)
    async def packs_page():
        PacksPage().build()


class PacksPage:
    """워크플로 팩 카탈로그, Preflight 설치/제거 모달, 원클릭 실행 모달."""

    def __init__(self) -> None:
        self.client = ui.context.client
        self.runner = get_debate_runner()
        self.apply = RosterApply()
        self.search_text = ""
        self.selected_category = "전체"
        self._summary: Dict[str, Any] = {"packs": [], "issues": []}

        self.issues_box: Optional[ui.column] = None
        self.category_row: Optional[ui.row] = None
        self.grid: Optional[ui.element] = None

        self.detail_dialog: Optional[ui.dialog] = None
        self.detail_body: Optional[ui.column] = None
        self.launch_dialog: Optional[ui.dialog] = None
        self.launch_body: Optional[ui.column] = None
        self.upload_dialog: Optional[ui.dialog] = None

    def _is_local(self) -> bool:
        return is_server_pc_viewer(self.client)

    def build(self) -> None:
        ui.dark_mode(True)
        ui.add_head_html(f"<style>{CUSTOM_CSS}</style>")
        ui.query("body").classes("bg-slate-950 text-slate-100")

        with ui.column().classes("w-full max-w-6xl mx-auto p-4 gap-4"):
            self._build_header()
            self._build_filters()
            self.issues_box = ui.column().classes("w-full gap-1")
            self.grid = ui.element("div").classes("w-full grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3")

        self._build_dialogs()
        self.refresh()

    def _build_header(self) -> None:
        with ui.row().classes("w-full items-center justify-between gap-2 pb-3 border-b border-slate-800 flex-wrap"):
            with ui.row().classes("items-center gap-2"):
                ui.button(icon="arrow_back", on_click=lambda: ui.navigate.to("/")).props(
                    "flat dense round color=grey-4"
                ).tooltip("메인 화면으로 돌아가기")
                ui.icon("extension", size="sm").classes("text-indigo-400")
                with ui.column().classes("gap-0"):
                    ui.label("워크플로 팩 (Workflow Packs)").classes("text-lg font-bold text-white")
                    ui.label("에이전트 · 스킬 · 그래프 · MCP · 보안 규칙을 한 번에 점검하고 설치·실행합니다.").classes(
                        "text-xs text-slate-400"
                    )
            with ui.row().classes("items-center gap-2"):
                if self._is_local():
                    ui.button(".env 다시 읽기", icon="refresh", on_click=self._reload_env).props(
                        "flat dense no-caps color=teal-3"
                    ).tooltip(".env를 다시 불러와 누락된 환경변수 상태를 갱신합니다.")
                    ui.button(".zip 가져오기", icon="upload_file", on_click=self._open_upload).props(
                        "outline dense no-caps color=indigo-3"
                    ).tooltip("폐쇄망·외부에서 전달받은 워크플로 팩 .zip을 검증 후 등록합니다.")
                else:
                    ui.badge("원격 열람 전용 · 설치는 서버 PC에서", color="amber-9").props("dense")

    def _build_filters(self) -> None:
        with ui.row().classes("w-full items-center gap-3 flex-wrap"):
            ui.input(
                placeholder="팩 이름, 설명, 태그 검색...",
                on_change=lambda e: self._on_search(str(e.value or "")),
            ).props("outlined dense dark clearable").classes("w-72 text-xs")
            self.category_row = ui.row().classes("items-center gap-1 flex-wrap")

    def _build_dialogs(self) -> None:
        with ui.dialog() as self.detail_dialog, ui.card().classes(
            "p-5 w-[760px] max-w-[95vw] bg-slate-900 text-slate-100 border border-slate-700 gap-3"
        ):
            self.detail_body = ui.column().classes("w-full gap-3 max-h-[78vh] overflow-y-auto pr-1")

        with ui.dialog() as self.launch_dialog, ui.card().classes(
            "p-5 w-[640px] max-w-[95vw] bg-slate-900 text-slate-100 border border-slate-700 gap-3"
        ):
            self.launch_body = ui.column().classes("w-full gap-3 max-h-[78vh] overflow-y-auto pr-1")

        with ui.dialog() as self.upload_dialog, ui.card().classes(
            "p-5 w-[480px] max-w-[95vw] bg-slate-900 text-slate-100 border border-slate-700 gap-3"
        ):
            ui.label("워크플로 팩 .zip 가져오기").classes("text-base font-bold text-white")
            ui.label(
                "pack.json 스키마·경로 탈출·보안 규칙(allow 금지)을 사전 검증한 뒤 workflow_packs/에 배치합니다. "
                "가져오기 후 사전 점검(Preflight) 창에서 설치 여부를 확인하실 수 있습니다."
            ).classes("text-xs text-slate-400 leading-relaxed")
            overwrite_cb = ui.checkbox("같은 ID의 기존 팩이 있으면 덮어쓰기", value=False).props("dense dark")
            ui.upload(
                label="ZIP 파일 선택 (최대 10MB)",
                auto_upload=True,
                max_file_size=MAX_ZIP_BYTES,
                on_upload=lambda e: self._on_zip_upload(e, bool(overwrite_cb.value)),
            ).props("accept=.zip dark flat bordered").classes("w-full")
            with ui.row().classes("w-full justify-end"):
                ui.button("닫기", on_click=self.upload_dialog.close).props("flat dense no-caps color=grey-4")

    # ---------------------------------------------------------------- 목록·필터

    def refresh(self) -> None:
        self._summary = pack_service.list_packs_summary()
        self._render_issues()
        self._render_categories()
        self._render_grid()

    def _on_search(self, text: str) -> None:
        self.search_text = text.strip().lower()
        self._render_grid()

    def _select_category(self, category: str) -> None:
        self.selected_category = category
        self._render_categories()
        self._render_grid()

    def _render_issues(self) -> None:
        if self.issues_box is None:
            return
        self.issues_box.clear()
        issues = self._summary.get("issues") or []
        if not issues:
            return
        with self.issues_box:
            for item in issues:
                with ui.row().classes("w-full items-center gap-2 px-3 py-2 rounded-lg bg-amber-500/10 border border-amber-500/40"):
                    ui.icon("warning", size="xs").classes("text-amber-300")
                    ui.label(f"팩 '{item['pack_id']}'을(를) 읽지 못했습니다: {item['message']}").classes("text-xs text-amber-200")

    def _render_categories(self) -> None:
        if self.category_row is None:
            return
        self.category_row.clear()
        cats = ["전체"] + sorted({p["category"] for p in self._summary.get("packs") or []})
        if self.selected_category not in cats:
            self.selected_category = "전체"
        with self.category_row:
            for cat in cats:
                active = cat == self.selected_category
                ui.button(cat, on_click=lambda _, c=cat: self._select_category(c)).props(
                    f"{'unelevated' if active else 'flat'} dense no-caps size=12px color={'indigo-6' if active else 'grey-5'}"
                )

    def _filtered_packs(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for p in self._summary.get("packs") or []:
            if self.selected_category != "전체" and p["category"] != self.selected_category:
                continue
            if self.search_text:
                hay = " ".join([p["id"], p["name"], p["summary"], *p.get("tags", [])]).lower()
                if self.search_text not in hay:
                    continue
            out.append(p)
        return out

    def _render_grid(self) -> None:
        if self.grid is None:
            return
        self.grid.clear()
        packs = self._filtered_packs()
        with self.grid:
            if not packs:
                ui.label("조건에 맞는 워크플로 팩이 없습니다.").classes("text-sm text-slate-500 col-span-full py-12 text-center")
                return
            for p in packs:
                self._render_pack_card(p)

    def _render_pack_card(self, pack: Dict[str, Any]) -> None:
        state_text, state_color = _STATE_BADGES.get(pack["install_state"], ("미설치", "slate-7"))
        missing_env = pack.get("missing_required_env") or []
        counts = pack.get("counts") or {}
        with ui.card().classes("bg-slate-900 border border-slate-800 rounded-xl p-4 gap-2.5 flex flex-col justify-between"):
            with ui.column().classes("w-full gap-2"):
                with ui.row().classes("w-full items-start justify-between gap-2 no-wrap"):
                    with ui.row().classes("items-center gap-2 min-w-0"):
                        ui.icon(pack.get("icon") or "extension", size="sm").style(f"color: {pack.get('color') or '#6366f1'}")
                        with ui.column().classes("gap-0 min-w-0"):
                            ui.label(pack["name"]).classes("text-sm font-bold text-white leading-snug")
                            ui.label(f"{pack['id']} · v{pack['version']} · {pack['category']}").classes(
                                "text-[11px] font-mono text-slate-400"
                            )
                    ui.badge(state_text, color=state_color).props("dense")

                ui.label(pack.get("summary") or "").classes("text-xs text-slate-300 leading-relaxed")

                with ui.row().classes("w-full gap-1 flex-wrap"):
                    for label, n in (
                        ("에이전트", counts.get("agents", 0)),
                        ("스킬", counts.get("skills", 0)),
                        ("그래프", counts.get("graphs", 0)),
                        ("MCP", counts.get("mcp_servers", 0)),
                        ("보안규칙", counts.get("security_rules", 0)),
                    ):
                        if n:
                            ui.badge(f"{label} {n}", color="slate-8").props("dense outline")
                    if missing_env:
                        ui.badge(f"필수 .env {len(missing_env)}건 누락", color="amber-9").props("dense")

            with ui.row().classes("w-full justify-end gap-2 pt-2 border-t border-slate-800/80"):
                ui.button(
                    "상세 · 점검",
                    icon="fact_check",
                    on_click=lambda _, pid=pack["id"]: self._open_detail(pid),
                ).props("flat dense no-caps size=12px color=indigo-3")
                if pack["install_state"] == "installed":
                    ui.button(
                        "새 대화 시작",
                        icon="play_arrow",
                        on_click=lambda _, pid=pack["id"]: self._open_launch(pid),
                    ).props("unelevated dense no-caps size=12px color=emerald-7")

    # ---------------------------------------------------------------- 사전 점검·설치·제거

    def _open_detail(self, pack_id: str) -> None:
        try:
            pf = pack_service.preflight_pack(pack_id)
        except MadoError as exc:
            notify_error(exc)
            return
        if self.detail_body is None or self.detail_dialog is None:
            return
        self.detail_body.clear()
        with self.detail_body:
            self._render_preflight_modal(pf)
        self.detail_dialog.open()

    def _render_preflight_modal(self, pf: Dict[str, Any]) -> None:
        state_text, state_color = _STATE_BADGES.get(pf["install_state"], ("미설치", "slate-7"))
        with ui.row().classes("w-full items-center justify-between gap-2"):
            with ui.row().classes("items-center gap-2"):
                ui.icon(pf.get("icon") or "extension", size="md").style(f"color: {pf.get('color') or '#6366f1'}")
                with ui.column().classes("gap-0"):
                    ui.label(pf["name"]).classes("text-base font-bold text-white")
                    ui.label(f"{pf['id']} · v{pf['version']}").classes("text-xs font-mono text-slate-400")
            ui.badge(state_text, color=state_color).props("dense")

        if pf.get("readme"):
            with ui.expansion("팩 안내 (README)", icon="article", value=False).classes("w-full bg-slate-950/60 rounded-lg"):
                MathMarkdown(pf["readme"]).classes("text-xs text-slate-200 p-2")

        self._render_env_section(pf.get("env_status") or [])
        mcp_toggles = self._render_diff_sections(pf)
        policy_select = self._render_conflict_picker(pf)
        self._render_preflight_actions(pf, policy_select, mcp_toggles)

    def _render_conflict_picker(self, pf: Dict[str, Any]) -> Optional[ui.radio]:
        has_conflicts = any(a["status"] == "conflict" for a in pf["agents"]) or any(
            g["status"] == "conflict" for g in pf["graphs"]
        )
        if not (has_conflicts and self._is_local()):
            return None
        ui.label("이름 충돌 처리 방식").classes("text-xs font-semibold text-slate-300")
        return ui.radio(
            {"reuse": "기존 항목 유지(재사용)", "rename": "새 이름으로 추가(사본 생성)"},
            value="reuse",
        ).props("inline dense dark")

    def _render_preflight_actions(
        self, pf: Dict[str, Any], policy_select: Optional[ui.radio], mcp_toggles: Dict[str, ui.checkbox],
    ) -> None:
        with ui.row().classes("w-full justify-between items-center pt-3 border-t border-slate-800"):
            ui.button("닫기", on_click=self.detail_dialog.close).props("flat dense no-caps color=grey-4")
            with ui.row().classes("items-center gap-2"):
                if self._is_local() and pf.get("has_receipt"):
                    ui.button(
                        "안전 제거",
                        icon="delete_outline",
                        on_click=lambda _, pid=pf["id"]: self._do_uninstall(pid),
                    ).props("flat dense no-caps color=red-4")
                if self._is_local():
                    already = pf["install_state"] == "installed"
                    ui.button(
                        "구성 다시 적용" if already else "설치 및 적용",
                        icon="download_done",
                        on_click=lambda _, pid=pf["id"]: self._do_install(
                            pid,
                            str(policy_select.value) if policy_select is not None else "reuse",
                            {k: bool(cb.value) for k, cb in mcp_toggles.items()},
                        ),
                    ).props(
                        f"{'outline' if already else 'unelevated'} dense no-caps color=indigo-{'3' if already else '6'}"
                    ).tooltip(
                        "팩의 에이전트·스킬·그래프·MCP·보안 설정을 현재 환경에 다시 반영합니다."
                        if already else "사전 점검 결과대로 이 워크플로 팩을 설치하고 바로 적용합니다."
                    )
                if pf["install_state"] == "installed":
                    ui.button(
                        "이 워크플로로 새 대화",
                        icon="play_arrow",
                        on_click=lambda _, pid=pf["id"]: self._switch_to_launch(pid),
                    ).props("unelevated dense no-caps color=emerald-7")

    def _render_env_section(self, env_status: List[Dict[str, Any]]) -> None:
        if not env_status:
            return
        ui.label("환경변수 사전 점검 (.env — 값 비노출)").classes("text-xs font-bold text-slate-200")
        with ui.column().classes("w-full gap-1 bg-slate-950/60 p-2.5 rounded-lg border border-slate-800"):
            for item in env_status:
                icon = "check_circle" if item["present"] else ("error" if item["required"] else "info")
                color = "text-emerald-400" if item["present"] else ("text-amber-400" if item["required"] else "text-slate-400")
                tag = "필수" if item["required"] else "선택"
                with ui.row().classes("w-full items-center gap-2 no-wrap"):
                    ui.icon(icon, size="xs").classes(color)
                    ui.label(f"{item['name']} ({tag})").classes("text-xs font-mono text-slate-100")
                    ui.label(item.get("description") or "").classes("text-xs text-slate-400 truncate min-w-0 flex-grow")

    def _security_diff_lines(self, pf: Dict[str, Any]) -> List[str]:
        lines: List[str] = []
        for eff in TIGHTEN_SECURITY_EFFECTS:
            added = pf["tool_security"][eff]["add"]
            existing = pf["tool_security"][eff]["existing"]
            if added:
                lines.append(f"{eff} +{', '.join(added)}")
            elif existing:
                lines.append(f"{eff} (이미 적용: {', '.join(existing)})")
        return lines

    def _render_mcp_diff(self, servers: List[Dict[str, Any]]) -> Dict[str, ui.checkbox]:
        toggles: Dict[str, ui.checkbox] = {}
        for m in servers:
            cb = ui.checkbox(f"MCP '{m['name']}' ({m['status']})", value=bool(m["enabled_default"])).props("dense dark")
            if not self._is_local() or m["status"] == "reuse":
                cb.disable()
            toggles[m["name"]] = cb
            if m.get("note"):
                ui.label(f"  ↳ {m['note']}").classes("text-[11px] text-slate-400")
        return toggles

    def _render_diff_sections(self, pf: Dict[str, Any]) -> Dict[str, ui.checkbox]:
        ui.label("설치 변경 미리보기 (Diff)").classes("text-xs font-bold text-slate-200")
        sec_lines = self._security_diff_lines(pf)
        with ui.column().classes("w-full gap-2 bg-slate-950/60 p-3 rounded-lg border border-slate-800 text-xs"):
            if pf["agents"]:
                lines = [
                    f"{a['key']} ({a['name']}) — {'추가' if a['status'] == 'add' else '충돌 · 기존 존재'}"
                    for a in pf["agents"]
                ]
                ui.label("에이전트: " + " / ".join(lines)).classes("text-slate-200")
            if pf["skills"]:
                lines = [f"{s['name']} ({'복사' if s['status'] == 'add' else '기존 유지'})" for s in pf["skills"]]
                ui.label("스킬: " + " / ".join(lines)).classes("text-slate-200")
            if pf["graphs"]:
                lines = [f"{g['id']} ({'등록' if g['status'] == 'add' else '충돌 · 기존 존재'})" for g in pf["graphs"]]
                ui.label("실행 그래프: " + " / ".join(lines)).classes("text-slate-200")
            mcp_toggles = self._render_mcp_diff(pf["mcp_servers"])
            if sec_lines:
                ui.label("도구 보안(강화 전용): " + " · ".join(sec_lines)).classes("text-amber-200")
            if not (pf["agents"] or pf["skills"] or pf["graphs"] or pf["mcp_servers"] or sec_lines):
                ui.label("추가 파일·설정 변경 없이 기존 기본 구성으로 바로 실행되는 팩입니다.").classes("text-emerald-300")
        return mcp_toggles

    async def _do_install(self, pack_id: str, conflict_policy: str, enable_mcp: Dict[str, bool]) -> None:
        if not self._is_local():
            _notify("워크플로 팩 설치는 서버 PC에서만 가능합니다.", "warning")
            return
        if self.runner.running_sessions():
            _notify("진행 중인 토론이 있어 설치할 수 없습니다. 토론 종료 후 시도하십시오.", "warning")
            return
        try:
            res = pack_service.install_pack(
                pack_id, conflict_policy=conflict_policy, enable_mcp=enable_mcp,
            )
        except MadoError as exc:
            notify_error(exc)
            return
        notice = await self.apply.apply_to_running_app(
            f"워크플로 팩 '{pack_id}'을(를) 설치했습니다.", restart_servers=bool(res.get("restart_mcp")),
        )
        _notify(notice.message, notice.level)
        self.refresh()
        self._open_detail(pack_id)

    async def _do_uninstall(self, pack_id: str) -> None:
        if not self._is_local():
            _notify("워크플로 팩 제거는 서버 PC에서만 가능합니다.", "warning")
            return
        if self.runner.running_sessions():
            _notify("진행 중인 토론이 있어 제거할 수 없습니다. 토론 종료 후 시도하십시오.", "warning")
            return
        try:
            res = pack_service.uninstall_pack(pack_id)
        except MadoError as exc:
            notify_error(exc)
            return
        preserved = res.get("preserved") or []
        suffix = f" (수정/공유 항목 보존: {', '.join(preserved)})" if preserved else ""
        notice = await self.apply.apply_to_running_app(
            f"워크플로 팩 '{pack_id}'을(를) 제거했습니다.{suffix}",
            restart_servers=bool(res.get("restart_mcp")),
        )
        _notify(notice.message, notice.level)
        if self.detail_dialog is not None:
            self.detail_dialog.close()
        self.refresh()

    # ---------------------------------------------------------------- 원클릭 실행

    def _switch_to_launch(self, pack_id: str) -> None:
        if self.detail_dialog is not None:
            self.detail_dialog.close()
        self._open_launch(pack_id)

    def _open_launch(self, pack_id: str) -> None:
        try:
            pf = pack_service.preflight_pack(pack_id)
        except MadoError as exc:
            notify_error(exc)
            return
        if self.launch_body is None or self.launch_dialog is None:
            return
        self.launch_body.clear()
        with self.launch_body:
            self._render_launch_modal(pf)
        self.launch_dialog.open()

    def _render_launch_modal(self, pf: Dict[str, Any]) -> None:
        ui.label(f"새 대화 시작 — {pf['name']}").classes("text-base font-bold text-white")
        preset = pf.get("session_preset") or {}
        title_in = ui.input("대화 제목", value=preset.get("title") or pf["name"]).props("outlined dense dark").classes("w-full")
        ws_in = ui.input("작업 공간 경로 (비우면 기본 작업 공간)", value="").props("outlined dense dark").classes("w-full")

        starters = pf.get("starter_prompts") or []
        prompt_in = ui.textarea(
            "첫 요청 프롬프트 (비워 두면 세션만 생성하고 메인 화면으로 이동)",
            value=starters[0]["prompt"] if starters else "",
        ).props("outlined dense dark autogrow rows=3").classes("w-full text-xs")

        vars_box = ui.column().classes("w-full gap-1.5")

        def _render_vars(index: int) -> None:
            vars_box.clear()
            if not starters or not (0 <= index < len(starters)):
                return
            sp = starters[index]
            var_inputs: Dict[str, ui.input] = {}

            def _apply_vars() -> None:
                prompt_in.value = render_starter_prompt(sp["prompt"], {k: str(inp.value or "") for k, inp in var_inputs.items()})

            with vars_box:
                for var in sp.get("variables") or []:
                    inp = ui.input(
                        var.get("label") or var["name"],
                        value=var.get("default") or "",
                        placeholder=var.get("placeholder") or "",
                        on_change=lambda _e: _apply_vars(),
                    ).props("outlined dense dark").classes("w-full text-xs")
                    var_inputs[var["name"]] = inp
            _apply_vars()

        if starters:
            options = {i: sp["label"] for i, sp in enumerate(starters)}
            ui.select(
                options, value=0, label="시작 프롬프트 템플릿",
                on_change=lambda e: _render_vars(int(e.value)),
            ).props("outlined dense dark options-dense").classes("w-full text-xs")
            _render_vars(0)

        with ui.row().classes("w-full justify-end gap-2 pt-3 border-t border-slate-800"):
            ui.button("취소", on_click=self.launch_dialog.close).props("flat dense no-caps color=grey-4")
            ui.button(
                "대화 생성 및 이동",
                icon="rocket_launch",
                on_click=lambda: self._do_launch(
                    pf["id"], str(title_in.value or ""), str(ws_in.value or ""), str(prompt_in.value or ""),
                ),
            ).props("unelevated dense no-caps color=emerald-7")

    async def _do_launch(self, pack_id: str, title: str, workspace_dir: str, prompt: str) -> None:
        try:
            await pack_service.launch_pack_session(
                pack_id,
                title=title.strip(),
                workspace_dir=workspace_dir.strip(),
                prompt=prompt.strip(),
                attended=True,
            )
        except MadoError as exc:
            notify_error(exc)
            return
        if self.launch_dialog is not None:
            self.launch_dialog.close()
        ui.navigate.to("/")

    # ---------------------------------------------------------------- .env 리로드 & .zip 업로드

    async def _reload_env(self) -> None:
        result = await self.apply.reload_env(get_agent_pool())
        for notice in result.notices:
            _notify(notice.message, notice.level)
        self.refresh()

    def _open_upload(self) -> None:
        if self.upload_dialog is not None:
            self.upload_dialog.open()

    async def _on_zip_upload(self, event: events.UploadEventArguments, overwrite: bool) -> None:
        if not self._is_local():
            _notify(".zip 가져오기는 서버 PC에서만 허용됩니다.", "warning")
            return
        raw = event.content.read()
        try:
            pf = pack_service.import_pack_zip(raw, overwrite=overwrite)
        except (MadoError, OSError, ValueError) as exc:
            notify_error(exc)
            return
        if self.upload_dialog is not None:
            self.upload_dialog.close()
        _notify(f"워크플로 팩 '{pf['id']}'을(를) 가져왔습니다. 사전 점검 결과를 확인하십시오.")
        self.refresh()
        self._open_detail(pf["id"])
