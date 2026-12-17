"""시작 화면 — 템플릿이 필요한 것만 묻고 토론을 띄웁니다."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

from fastapi import Request
from fastapi.responses import RedirectResponse
from nicegui import ui

from app.ui.shared.notices import notify_error
from app.agents.pool import get_agent_pool
from app.config import get_config
from app.database.session import get_session_factory
from app.orchestration.run.runner import get_debate_runner
from app.common.routes import TRIAL_LOGIN_PATH
from app.trial.catalog import ResolvedTemplate, resolve_template
from app.trial.pages.common import header
from app.trial.store import create_copy
from app.trial.templates import (
    STRATEGY_CHOICES,
    TemplateError,
    TemplateInput,
    TrialTemplate,
    create_trial_session,
    decode_text_upload,
    input_problems,
    render_prompt,
)
from app.trial.web import Visitor, current_visitor, is_owner
from app.ui.shared.page import (
    avatar,
    disabled_page,
    empty_state,
    footer_notice,
    page_setup,
    participant_color,
)

logger = logging.getLogger(__name__)


def build_start() -> None:
    @ui.page("/trial/start/{ref}")
    async def trial_start(request: Request, ref: str):
        owner = is_owner(request)
        cfg = get_config().trial
        if not cfg.enabled:
            disabled_page(owner)
            return
        visitor = await current_visitor(request)
        if visitor is None:
            return RedirectResponse(f"{TRIAL_LOGIN_PATH}?next=/trial/start/{ref}", status_code=303)

        async with get_session_factory()() as db:
            resolved = await resolve_template(db, visitor.id, ref)

        page_setup("시작")
        header(visitor, owner=owner)
        if resolved is None:
            with ui.column().classes("trial-page px-4"):
                empty_state("search_off", "템플릿을 찾을 수 없습니다", "삭제되었거나 주소가 올바르지 않습니다.")
                ui.link("처음으로", "/trial").classes("self-center text-indigo-300")
            return

        with ui.column().classes("trial-page px-4 gap-4 max-w-3xl"):
            ui.link("← 처음으로", "/trial").classes("text-sm text-slate-400")
            _template_heading(resolved)
            fields, errors = _input_card(resolved.template, cfg.max_upload_kb * 1024)
            _participant_grid(resolved.template)
            _strategy_panel(resolved, visitor)
            _start_row(resolved, visitor, cfg, fields, errors)

        footer_notice()


def _template_heading(resolved: ResolvedTemplate) -> None:
    """제목·설명·예상 산출물, 그리고 지금 시작할 수 없으면 그 까닭."""
    template = resolved.template
    with ui.column().classes("gap-1"):
        with ui.row().classes("items-center gap-2"):
            ui.label(template.title).classes("text-2xl font-semibold")
            if resolved.is_copy:
                ui.label("내 템플릿").classes("trial-chip")
        if template.summary:
            ui.label(template.summary).classes("text-slate-400")
        if template.result_hint:
            with ui.row().classes("items-center gap-1 text-sm text-slate-300"):
                ui.icon("task_alt", size="xs").classes("text-emerald-400")
                ui.label(f"예상 산출물: {template.result_hint}")
    if resolved.problem:
        with ui.row().classes("trial-box-warn p-3 w-full"):
            ui.label(f"해당 템플릿은 현재 시작할 수 없습니다: {resolved.problem}").classes("text-sm text-amber-200")


def _input_card(template: TrialTemplate, max_bytes: int) -> Tuple[Dict[str, ui.element], Dict[str, ui.label]]:
    """템플릿이 묻는 입력 칸들. (칸 id → 입력 요소, 칸 id → 오류 라벨) 을 돌려줍니다."""
    fields: Dict[str, ui.element] = {}
    errors: Dict[str, ui.label] = {}
    with ui.card().classes("trial-card w-full p-4 gap-3"):
        for item in template.inputs:
            fields[item.id], errors[item.id] = _input_field(item, max_bytes)
        if template.example:
            def fill_example() -> None:
                for key, value in template.example.items():
                    if key in fields:
                        fields[key].set_value(value)
            ui.button("예시 입력", icon="auto_awesome", on_click=fill_example).props(
                "flat dense no-caps color=indigo-3"
            ).classes("self-start")
    return fields, errors


def _input_field(item: TemplateInput, max_bytes: int) -> Tuple[ui.element, ui.label]:
    """입력 칸 하나: 이름, 칸(짧은 글·긴 글), 도움말, 파일에서 가져오기, 오류 라벨 (고치면 숨깁니다)."""
    with ui.column().classes("w-full gap-1"):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label(item.label + ("" if item.required else " (선택)")).classes(
                "text-sm font-medium text-slate-200"
            )
        if item.kind == "long_text":
            field = ui.textarea(placeholder=item.placeholder).props(
                "outlined dark rows=8"
            ).classes("w-full")
        else:
            field = ui.input(placeholder=item.placeholder).props("outlined dark dense").classes("w-full")
        if item.help:
            ui.label(item.help).classes("text-xs text-slate-500")
        if item.allow_file:
            _file_loader(field, max_bytes)
        error = ui.label("").classes("text-xs text-red-300")
        error.set_visibility(False)
        field.on_value_change(lambda _e: error.set_visibility(False))
    return field, error


def _participant_grid(template: TrialTemplate) -> None:
    ui.label("참여자").classes("text-sm font-semibold text-slate-300")
    with ui.grid().classes("w-full gap-2 grid-cols-2 sm:grid-cols-4"):
        for p in template.participants:
            with ui.card().classes("trial-card p-3 gap-1"):
                with ui.row().classes("items-center gap-2 flex-nowrap"):
                    avatar(p.name, participant_color(p.key, p.color, p.icon))
                    ui.label(p.name).classes("text-sm font-medium truncate")
                if p.role:
                    ui.label(p.role).classes("text-xs text-slate-400 leading-snug")


def _strategy_panel(resolved: ResolvedTemplate, visitor: Visitor) -> None:
    """토론 방식·횟수·예상 시간과 공통 지침. 내 템플릿이면 고치러 가고, 아니면 복사해서 고칩니다."""
    template = resolved.template
    label, description = STRATEGY_CHOICES[template.strategy]
    with ui.expansion(f"토론 방식: {label} · 토론 {template.max_rounds}회 · 약 {template.estimated_minutes}분").props(
        "dense dark"
    ).classes("w-full text-sm text-slate-300"):
        ui.label(description).classes("text-sm text-slate-400")
        if template.custom_instructions:
            ui.label("모든 참여자 공통 지침").classes("text-xs text-slate-500 mt-2")
            ui.label(template.custom_instructions).classes("text-sm text-slate-300 whitespace-pre-line")
        if resolved.is_copy:
            ui.button("이 템플릿 수정", icon="edit",
                      on_click=lambda: ui.navigate.to(f"/trial/edit/{resolved.copy.id}")).props(
                "flat dense no-caps color=indigo-3")
        else:
            async def make_copy() -> None:
                async with get_session_factory()() as db:
                    copy = await create_copy(db, visitor.id, template, resolved.ref)
                ui.navigate.to(f"/trial/edit/{copy.id}")
            ui.button("내 템플릿으로 복사하여 수정", icon="content_copy", on_click=make_copy).props(
                "flat dense no-caps color=indigo-3")


def _start_row(
    resolved: ResolvedTemplate,
    visitor: Visitor,
    cfg: Any,
    fields: Dict[str, ui.element],
    errors: Dict[str, ui.label],
) -> None:
    """[토론 시작]: 입력을 검사해 틀린 칸에 알리고, 맞으면 토론을 띄워 그 대화로 갑니다."""
    template = resolved.template

    async def start() -> None:
        values = {key: str(field.value or "") for key, field in fields.items()}
        if _show_problems(errors, input_problems(template, values, cfg.max_input_chars)):
            return
        start_button.disable()
        sid = await _launch_debate(resolved, visitor, values)
        if sid is None:
            start_button.enable()
            return
        ui.navigate.to(f"/trial/s/{sid}")

    with ui.row().classes("w-full items-center justify-end gap-3"):
        start_button = ui.button("토론 시작", icon="play_arrow", on_click=start).props(
            "unelevated no-caps color=indigo-6 size=md"
        )
        if resolved.problem:
            start_button.disable()


def _show_problems(errors: Dict[str, ui.label], problems: Dict[str, str]) -> bool:
    """칸마다 오류를 보이거나 숨깁니다. 하나라도 있으면 True."""
    for key, label_el in errors.items():
        label_el.set_text(problems.get(key, ""))
        label_el.set_visibility(key in problems)
    return bool(problems)


async def _launch_debate(resolved: ResolvedTemplate, visitor: Visitor, values: Dict[str, str]) -> Optional[str]:
    """체험 대화를 만들고 토론을 띄웁니다. 대화 id, 실패하면 알리고 None."""
    template = resolved.template
    try:
        async with get_session_factory()() as db:
            sid = await create_trial_session(
                db, user_id=visitor.id, template=template, template_ref=resolved.ref,
                values=values, pool=get_agent_pool(),
            )
        get_debate_runner().start(sid, render_prompt(template, values), announce_waiting=False)
    except TemplateError as exc:
        notify_error(exc)
        return None
    except Exception as exc:  # noqa: BLE001 - 세션 시작 실패 사유는 사용자에게 명확히 피드백
        logger.error("Could not start a trial debate: %s", exc, exc_info=True)
        ui.notify(f"토론을 시작하지 못했습니다: {exc}", type="negative")
        return None
    return sid


def _file_loader(field: ui.element, max_bytes: int) -> None:
    """텍스트 파일을 올려 칸을 채웁니다. 파일은 저장하지 않고 글만 읽습니다."""

    async def handle(event) -> None:
        try:
            content = await event.file.read()
            text = decode_text_upload(event.file.name, content, max_bytes)
        except TemplateError as exc:
            notify_error(exc)
            return
        field.set_value(text)
        ui.notify(f"{event.file.name} 파일의 내용을 불러왔습니다.", type="positive")
        upload.reset()

    # 업로드 상자 자체는 숨기고, 작은 버튼이 파일 고르기 창을 엽니다. 상자를 그대로 두면
    # 입력 칸보다 커서 "파일을 올려야 하는 화면" 처럼 보입니다.
    upload = ui.upload(
        on_upload=handle,
        auto_upload=True,
        max_file_size=max_bytes,
        on_rejected=lambda _: ui.notify(f"파일 용량이 초과되었습니다 (최대 {max_bytes // 1024:,}KB).", type="warning"),
    ).props("accept=.txt,.md,.markdown,.csv,.log").classes("hidden")
    ui.button("텍스트 파일에서 가져오기", icon="upload_file", on_click=lambda: upload.run_method("pickFiles")).props(
        "flat dense no-caps size=12px color=grey-5"
    ).classes("self-start")
