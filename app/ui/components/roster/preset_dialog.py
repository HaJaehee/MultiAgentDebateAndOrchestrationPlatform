"""로스터 상단의 토론 프리셋 저장·불러오기·복구·팩 내보내기 다이얼로그 (ADR-072).

* 현재 로스터(또는 이미 시작된 잠긴 대화의 스냅샷)에서 쟁점별 프리셋을 저장합니다.
* 불러오기 시 변경 요약(Diff)을 미리 확인한 뒤 현재 미잠금 대화에 적용하거나 새 대화로 즉시 엽니다.
* 직전 구성을 자동 백업(`_last_before_load.json`)해 1-클릭 원상 복구를 지원합니다.
* 잘 다듬은 프리셋은 ADR-071 표준 워크플로 팩 `.zip`으로 바로 내보낼 수 있습니다.
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Dict, List, Optional

from nicegui import events, ui

from app.common.errors import MadoError
from app.services import preset_service
from app.services.preset_schema import MAX_PRESET_BYTES
from app.services.roster_apply import RosterApply
from app.services.roster_reads import RosterReads
from app.services.session_records import SessionSettings
from app.ui.components.roster.state import RosterState
from app.ui.shared.notices import notify_error


def _notify(message: str, level: str = "positive") -> None:
    ui.notify(message, type=level, position="bottom-right", multi_line=True)


class PresetDialogComponent:
    """로스터 제목 줄의 `프리셋` 버튼과 저장·불러오기·내보내기 대화상자."""

    def __init__(
        self,
        state: RosterState,
        reads: RosterReads,
        apply: RosterApply,
        *,
        viewer_is_local: Callable[[], bool],
        current_settings: Callable[[], SessionSettings],
        current_tool_rules: Callable[[], tuple[List[str], List[str]]],
        on_applied: Callable[[Optional[str], bool], Awaitable[None]],
    ) -> None:
        self.state = state
        self.reads = reads
        self.apply = apply
        self.viewer_is_local = viewer_is_local
        self.current_settings = current_settings
        self.current_tool_rules = current_tool_rules
        self.on_applied = on_applied

        self.dialog: Optional[ui.dialog] = None
        self.tabs_host: Optional[ui.column] = None
        self.active_tab: str = "load"
        self.search_text: str = ""
        self.preview_id: Optional[str] = None

    def build_button(self) -> None:
        ui.button("프리셋", icon="bookmarks", on_click=self.open).props(
            "flat dense no-caps color=amber-4"
        ).classes("text-[11px]").tooltip(
            "현재 에이전트 풀·도구·스킬·모달리티·도구 권한·토론 방식을 프리셋으로 저장하거나 불러옵니다."
        )

    def open(self) -> None:
        if self.dialog is None or self.dialog.is_deleted:
            with ui.dialog() as self.dialog, ui.card().classes(
                "p-5 w-[780px] max-w-[95vw] bg-slate-900 text-slate-100 border border-slate-700 gap-3"
            ):
                self.tabs_host = ui.column().classes("w-full gap-3 max-h-[78vh] overflow-y-auto pr-1")
        self.preview_id = None
        self._render()
        self.dialog.open()

    def _switch_tab(self, tab: str) -> None:
        self.active_tab = tab
        self.preview_id = None
        self._render()

    def _render(self) -> None:
        if self.tabs_host is None or self.tabs_host.is_deleted:
            return
        self.tabs_host.clear()
        with self.tabs_host:
            self._render_header()
            if self.active_tab == "save":
                self._render_save_tab()
            elif self.active_tab == "import":
                self._render_import_tab()
            else:
                self._render_load_tab()

    def _render_header(self) -> None:
        with ui.row().classes("w-full items-center justify-between gap-2 pb-2 border-b border-slate-800 flex-wrap"):
            with ui.row().classes("items-center gap-2"):
                ui.icon("bookmarks", size="sm").classes("text-amber-400")
                ui.label("토론 프리셋 (Debate Presets)").classes("text-base font-bold text-white")
            with ui.row().classes("items-center gap-1"):
                for key, label, icon in (
                    ("load", "불러오기", "folder_open"),
                    ("save", "현재 구성 저장", "save"),
                    ("import", "JSON 가져오기", "upload_file"),
                ):
                    active = self.active_tab == key
                    ui.button(label, icon=icon, on_click=lambda _, k=key: self._switch_tab(k)).props(
                        f"{'unelevated' if active else 'flat'} dense no-caps size=12px "
                        f"color={'indigo-6' if active else 'grey-4'}"
                    )
                ui.button(icon="close", on_click=self.dialog.close).props("flat dense round color=grey-4")

    # ------------------------------------------------------------ 불러오기 탭

    def _render_load_tab(self) -> None:
        summary = preset_service.list_presets_summary()
        presets = summary.get("presets") or []
        issues = summary.get("issues") or []
        local = self.viewer_is_local()

        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            ui.input(
                value=self.search_text,
                placeholder="프리셋 이름·분류·태그 검색...",
                on_change=lambda e: self._on_search(str(e.value or "")),
            ).props("outlined dense dark clearable").classes("w-64 text-xs")
            with ui.row().classes("items-center gap-2"):
                if local and summary.get("has_backup"):
                    ui.button(
                        "직전 구성으로 되돌리기", icon="undo", on_click=self._do_restore_backup,
                    ).props("outline dense no-caps size=12px color=amber-4")
                if not local:
                    ui.badge("원격 열람 전용 · 적용/저장은 서버 PC에서", color="amber-9").props("dense")

        for item in issues:
            ui.label(f"손상된 프리셋 파일({item['file']}): {item['message']}").classes("text-xs text-amber-300")

        if self.preview_id:
            self._render_preview_panel(self.preview_id)
            return

        shown = self._filter_presets(presets)
        if not shown:
            ui.label(
                "저장된 프리셋이 없습니다. '현재 구성 저장' 탭에서 지금 로스터 구성을 저장해 보십시오."
            ).classes("text-xs text-slate-400 py-8 text-center w-full")
            return

        with ui.column().classes("w-full gap-2"):
            for item in shown:
                self._render_preset_row(item, local=local)

    def _on_search(self, text: str) -> None:
        self.search_text = text.strip().lower()
        self._render()

    def _filter_presets(self, presets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not self.search_text:
            return presets
        out: List[Dict[str, Any]] = []
        for p in presets:
            hay = " ".join([p["id"], p["name"], p["category"], p["description"], *p.get("tags", [])]).lower()
            if self.search_text in hay:
                out.append(p)
        return out

    def _render_preset_row(self, item: Dict[str, Any], *, local: bool) -> None:
        with ui.column().classes("w-full p-3 rounded-lg bg-slate-950/70 border border-slate-800 gap-2"):
            with ui.row().classes("w-full items-start justify-between gap-2 no-wrap"):
                with ui.column().classes("gap-0.5 min-w-0 flex-grow"):
                    with ui.row().classes("items-center gap-1.5 flex-wrap"):
                        ui.label(item["name"]).classes("text-sm font-bold text-white")
                        ui.badge(item["category"], color="slate-8").props("dense outline")
                        ui.badge(item["strategy"], color="indigo-9").props("dense")
                        ui.badge(f"도구:{item['tool_mode']}", color="teal-9").props("dense")
                    if item.get("description"):
                        ui.label(item["description"]).classes("text-xs text-slate-300")
                    ui.label("참여: " + (", ".join(item.get("active_agents") or []) or "없음")).classes(
                        "text-[11px] text-slate-400 font-mono"
                    )
                with ui.row().classes("items-center gap-1 flex-shrink-0"):
                    ui.button(
                        "미리보기 · 적용", icon="play_arrow",
                        on_click=lambda _, pid=item["id"]: self._open_preview(pid),
                    ).props("unelevated dense no-caps size=12px color=indigo-6")
                    ui.button(
                        icon="download",
                        on_click=lambda _, pid=item["id"]: self._download_json(pid),
                    ).props("flat dense round size=12px color=slate-3").tooltip("프리셋 JSON 내보내기")
                    ui.button(
                        icon="inventory_2",
                        on_click=lambda _, pid=item["id"]: self._download_pack_zip(pid),
                    ).props("flat dense round size=12px color=amber-3").tooltip("워크플로 팩(.zip)으로 승격 내보내기")
                    if local:
                        ui.button(
                            icon="delete_outline",
                            on_click=lambda _, pid=item["id"]: self._do_delete(pid),
                        ).props("flat dense round size=12px color=red-4").tooltip("프리셋 삭제")

    def _open_preview(self, preset_id: str) -> None:
        self.preview_id = preset_id
        self._render()

    def _render_preview_panel(self, preset_id: str) -> None:
        try:
            pv = preset_service.preview_preset(preset_id)
        except MadoError as exc:
            notify_error(exc)
            self.preview_id = None
            self._render()
            return

        preset = pv["preset"]
        local = self.viewer_is_local()
        locked = bool(self.state.personas_locked)

        with ui.row().classes("w-full items-center gap-2"):
            ui.button("목록으로", icon="arrow_back", on_click=lambda: self._open_preview(None)).props(
                "flat dense no-caps size=12px color=grey-4"
            )
            ui.label(f"적용 미리보기 — {preset['name']}").classes("text-sm font-bold text-white")

        with ui.column().classes("w-full gap-1.5 p-3 rounded-lg bg-slate-950/70 border border-slate-800 text-xs"):
            ui.label(
                f"전략: {preset['debate']['strategy']} · 종료: {preset['debate']['round_mode']} · "
                f"도구 모드: {preset['debate']['tool_mode'] or 'default'}"
            ).classes("text-slate-200 font-semibold")
            if pv["agents_to_update"]:
                ui.label("에이전트 갱신: " + ", ".join(pv["agents_to_update"])).classes("text-slate-300")
            if pv["agents_to_create"]:
                ui.label("없는 에이전트 자동 생성: " + ", ".join(pv["agents_to_create"])).classes("text-emerald-300")
            if pv["mcp_to_enable"]:
                ui.label("MCP 서버 활성화: " + ", ".join(pv["mcp_to_enable"])).classes("text-teal-300")
            if pv["skills_to_enable"]:
                ui.label("스킬 활성화: " + ", ".join(pv["skills_to_enable"])).classes("text-teal-300")
            for warn in pv.get("warnings") or []:
                ui.label(f"⚠ {warn}").classes("text-amber-300")

        overwrite_prompts = ui.checkbox(
            f"시스템 프롬프트까지 프리셋대로 덮어쓰기 (차이 있는 에이전트: {len(pv['prompt_diffs'])}명)",
            value=True,
        ).props("dense dark")
        apply_models = ui.checkbox(
            "모델 바인딩 포함 적용 (엔드포인트·API 키는 유지)",
            value=bool(preset.get("include_models")),
        ).props("dense dark")
        pool_mode = ui.radio(
            {"overlay": "overlay (기존 에이전트 유지, 참여 체크만 전환)", "exclusive": "exclusive (미포함 에이전트 숨김)"},
            value=pv["effective_pool_mode"],
        ).props("inline dense dark")

        with ui.row().classes("w-full justify-end gap-2 pt-2 border-t border-slate-800"):
            if local and self.state.session_id and not locked:
                ui.button(
                    "현재 대화에 적용", icon="check",
                    on_click=lambda: self._do_apply(
                        preset_id,
                        create_session=False,
                        overwrite_prompts=bool(overwrite_prompts.value),
                        apply_models=bool(apply_models.value),
                        pool_mode=str(pool_mode.value),
                    ),
                ).props("outline dense no-caps color=indigo-3")
            if local:
                ui.button(
                    "새 대화로 열기", icon="add_comment",
                    on_click=lambda: self._do_apply(
                        preset_id,
                        create_session=True,
                        overwrite_prompts=bool(overwrite_prompts.value),
                        apply_models=bool(apply_models.value),
                        pool_mode=str(pool_mode.value),
                    ),
                ).props("unelevated dense no-caps color=emerald-7")

    # ------------------------------------------------------------ 현재 구성 저장 탭

    def _render_save_tab(self) -> None:
        if not self.viewer_is_local():
            ui.label("프리셋 저장은 서버 PC 로컬 접속에서만 허용됩니다.").classes("text-xs text-amber-300 py-4")
            return
        if self.state.personas_locked:
            ui.label(
                "현재 대화는 이미 시작되어 잠긴 상태입니다 — 이 대화의 고정된 스냅샷(에이전트·권한·토론방식)에서 프리셋을 추출해 저장합니다."
            ).classes("text-xs text-indigo-300 bg-indigo-500/10 border border-indigo-500/30 rounded-lg p-2.5")

        name_in = ui.input("프리셋 이름 *", placeholder="예: 아키텍처 설계 찬반 검증").props("outlined dense dark").classes("w-full")
        with ui.row().classes("w-full gap-2"):
            cat_in = ui.input("분류", value="일반").props("outlined dense dark").classes("w-40")
            tags_in = ui.input("태그 (쉼표 구분)", placeholder="설계, 찬반, 읽기전용").props("outlined dense dark").classes("flex-grow")
        desc_in = ui.textarea("설명", placeholder="어떤 쟁점에 쓰면 효과적인지 간단히 적어 두세요.").props(
            "outlined dense dark autogrow rows=2"
        ).classes("w-full text-xs")
        starter_in = ui.textarea("권장 시작 프롬프트 (선택)", placeholder="불러올 때 참고할 첫 요청 문구").props(
            "outlined dense dark autogrow rows=2"
        ).classes("w-full text-xs")

        with ui.row().classes("w-full gap-4 flex-wrap text-xs"):
            active_only = ui.checkbox("참여 중인 에이전트만 저장", value=True).props("dense dark")
            inc_prompts = ui.checkbox("시스템 프롬프트 포함", value=True).props("dense dark")
            inc_models = ui.checkbox("모델 바인딩 포함 (API 키·주소는 항상 제외)", value=False).props("dense dark")
        pool_mode = ui.radio(
            {"overlay": "overlay (불러올 때 기존 에이전트 유지)", "exclusive": "exclusive (불러올 때 미포함 에이전트 숨김)"},
            value="overlay",
        ).props("inline dense dark")

        with ui.row().classes("w-full justify-end pt-2 border-t border-slate-800"):
            ui.button(
                "프리셋 저장", icon="save",
                on_click=lambda: self._do_save(
                    name=str(name_in.value or ""),
                    category=str(cat_in.value or "일반"),
                    tags=[t.strip() for t in str(tags_in.value or "").split(",") if t.strip()],
                    description=str(desc_in.value or ""),
                    starter_prompt=str(starter_in.value or ""),
                    active_only=bool(active_only.value),
                    include_prompts=bool(inc_prompts.value),
                    include_models=bool(inc_models.value),
                    pool_mode=str(pool_mode.value),
                ),
            ).props("unelevated dense no-caps color=indigo-6")

    # ------------------------------------------------------------ JSON 가져오기 탭

    def _render_import_tab(self) -> None:
        if not self.viewer_is_local():
            ui.label("프리셋 JSON 가져오기는 서버 PC 로컬 접속에서만 허용됩니다.").classes("text-xs text-amber-300 py-4")
            return
        ui.label(
            "동료에게 전달받은 프리셋 JSON 파일을 검증 후 data/presets/에 등록합니다. "
            "비밀키·엔드포인트·allow 규칙이 포함된 파일은 자동 거부됩니다."
        ).classes("text-xs text-slate-400")
        overwrite = ui.checkbox("같은 ID의 기존 프리셋 덮어쓰기", value=False).props("dense dark")
        ui.upload(
            label="프리셋 JSON 선택 (최대 1MB)",
            auto_upload=True,
            max_file_size=MAX_PRESET_BYTES,
            on_upload=lambda e: self._do_import_json(e, bool(overwrite.value)),
        ).props("accept=.json dark flat bordered").classes("w-full")

    # ------------------------------------------------------------ 액션 핸들러

    async def _do_save(
        self,
        *,
        name: str,
        category: str,
        tags: List[str],
        description: str,
        starter_prompt: str,
        active_only: bool,
        include_prompts: bool,
        include_models: bool,
        pool_mode: str,
    ) -> None:
        if not name.strip():
            _notify("프리셋 이름을 입력하십시오.", "warning")
            return
        try:
            if self.state.personas_locked and self.state.session_id:
                saved = await preset_service.capture_preset_from_session(
                    self.state.session_id,
                    name=name, description=description, category=category, tags=tags,
                    active_only=active_only, pool_mode=pool_mode,
                    include_prompts=include_prompts, include_models=include_models,
                    starter_prompt=starter_prompt,
                )
            else:
                grants, denials = self.current_tool_rules()
                saved = preset_service.capture_preset(
                    name=name, description=description, category=category, tags=tags,
                    settings=self.current_settings(),
                    session_tool_grants=grants, session_tool_denials=denials,
                    active_only=active_only, pool_mode=pool_mode,
                    include_prompts=include_prompts, include_models=include_models,
                    starter_prompt=starter_prompt,
                )
        except (MadoError, OSError, ValueError) as exc:
            notify_error(exc)
            return
        _notify(f"프리셋 '{saved.name}'({saved.id})을(를) 저장했습니다.")
        self._switch_tab("load")

    async def _do_apply(
        self,
        preset_id: str,
        *,
        create_session: bool,
        overwrite_prompts: bool,
        apply_models: bool,
        pool_mode: str,
    ) -> None:
        if not self.viewer_is_local():
            _notify("프리셋 적용은 서버 PC에서만 가능합니다.", "warning")
            return
        running_reason = self.reads.running_debate_lock_reason()
        if running_reason:
            _notify(running_reason, "warning")
            return
        try:
            res = await preset_service.apply_preset(
                preset_id,
                target_session_id=None if create_session else self.state.session_id,
                create_session=create_session,
                overwrite_prompts=overwrite_prompts,
                apply_models=apply_models,
                pool_mode=pool_mode,
                workspace_dir=self.state.workspace_dir,
            )
        except (MadoError, OSError, ValueError) as exc:
            notify_error(exc)
            return
        notice = await self.apply.apply_to_running_app(
            f"프리셋 '{preset_id}'을(를) 적용했습니다.", restart_servers=bool(res.get("restart_mcp")),
        )
        _notify(notice.message, notice.level)
        if self.dialog is not None:
            self.dialog.close()
        await self.on_applied(res.get("session_id"), bool(res.get("created_session")))

    async def _do_restore_backup(self) -> None:
        running_reason = self.reads.running_debate_lock_reason()
        if running_reason:
            _notify(running_reason, "warning")
            return
        try:
            res = preset_service.restore_last_backup()
        except (MadoError, OSError, ValueError) as exc:
            notify_error(exc)
            return
        notice = await self.apply.apply_to_running_app(
            "직전 로스터 구성으로 복구했습니다.", restart_servers=bool(res.get("restart_mcp")),
        )
        _notify(notice.message, notice.level)
        if self.dialog is not None:
            self.dialog.close()
        await self.on_applied(self.state.session_id, False)

    def _do_delete(self, preset_id: str) -> None:
        try:
            preset_service.delete_preset(preset_id)
        except (MadoError, OSError) as exc:
            notify_error(exc)
            return
        _notify(f"프리셋 '{preset_id}'을(를) 삭제했습니다.", "info")
        self._render()

    def _download_json(self, preset_id: str) -> None:
        try:
            pv = preset_service.preview_preset(preset_id)
        except MadoError as exc:
            notify_error(exc)
            return
        raw = (json.dumps(pv["preset"], ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        ui.download(raw, f"{preset_id}.preset.json")

    def _download_pack_zip(self, preset_id: str) -> None:
        try:
            filename, raw_zip = preset_service.export_preset_as_pack_zip(preset_id)
        except (MadoError, OSError, ValueError) as exc:
            notify_error(exc)
            return
        ui.download(raw_zip, filename)
        _notify(f"워크플로 팩 '{filename}'을(를) 생성했습니다 (/packs에서 바로 가져올 수 있습니다).")

    def _do_import_json(self, event: events.UploadEventArguments, overwrite: bool) -> None:
        raw = event.content.read()
        try:
            saved = preset_service.import_preset_json(raw, overwrite=overwrite)
        except (MadoError, OSError, ValueError) as exc:
            notify_error(exc)
            return
        _notify(f"프리셋 '{saved.name}'({saved.id})을(를) 가져왔습니다.")
        self._switch_tab("load")
