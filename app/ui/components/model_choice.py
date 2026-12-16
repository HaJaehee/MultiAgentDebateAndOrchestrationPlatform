"""모델 선택기 두 개(System 2 `ModelPicker` · System 1 `DecisionPicker`)가 함께 쓰는 뼈대 (ADR-060).

두 선택기는 백엔드와 키를 고르는 방식이 다르지만, 그 아래는 같습니다.

- 모델 줄: 서버 목록 드롭다운과 **✎ 모델 직접 입력** 입력란을 오갑니다. 목록에 없는 값(`${VAR}` 참조 포함)은
  직접 입력란으로 보여 주고, 지금 설정된 모델은 목록 응답 전이나 목록에 없어도 고를 수 있게 고정해 둡니다.
- 목록 불러오기: 요청마다 순번을 매겨 늦게 도착한 옛 응답은 버립니다. 실패해도 직접 입력은 됩니다.
- `.env 다시 읽기`: 호출 측이 `set_env_reloader` 로 콜백을 붙였을 때만 버튼이 보입니다.
- 연결 확인: 짧은 요청 하나를 보내 결과를 `STATE_INFO` 문구로 보여 줍니다.

하위 클래스는 `_build` 에서 백엔드·키 줄을 그리고 `_build_model_row`·`_build_status_rows` 를 부릅니다. 목록 요청은
`_list_request`, 목록 출처 문구의 꼬리는 `_listing_tail`, 연결 확인 대상은 `_probe` 에서 정합니다.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Dict, Optional

from nicegui import ui

from app.agents.llm.connection import STATE_INFO
from app.agents.models.catalog import ModelListing
from app.agents.models.status import ModelStatus, ModelTarget, probe

logger = logging.getLogger(__name__)

CUSTOM_MODEL = "__custom_model__"
CUSTOM_MODEL_LABEL = "✎ 모델 직접 입력"

_TONE_CLASS = {
    "good": "text-emerald-400",
    "warn": "text-amber-400",
    "bad": "text-rose-400",
    "idle": "text-slate-400",
}

Lister = Callable[..., Awaitable[ModelListing]]
Prober = Callable[[ModelTarget], Awaitable[ModelStatus]]
# `.env 다시 읽기` 버튼이 호출하는 콜백. 환경 변수 재로드 및 각 선택기의 `rescan_env` 호출은 상위 컴포넌트가 담당합니다.
EnvReloader = Callable[[], Awaitable[None]]


class ListedModelPicker:
    """서버 목록과 직접 입력을 오가는 모델 선택의 공통 동작. 위젯은 하위 클래스의 `_build` 가 만듭니다."""

    # "기본값/전역 모델 유지" 항목의 값. 이 값을 고르면 저장할 모델은 빈 문자열입니다.
    DEFAULT_VALUE = ""
    # 목록에 없는 값을 비울 때 기본값 항목으로 돌릴지(True), 선택을 아예 비울지(False).
    FALLBACK_TO_DEFAULT = False
    # 목록 조회 태스크 이름 (로그·디버깅용).
    LIST_TASK_NAME = "model-list"

    def __init__(self, *, prober: Optional[Prober]) -> None:
        self._prober: Prober = prober or (lambda target: probe(target))
        self._env_reloader: Optional[EnvReloader] = None
        self._listing: Optional[ModelListing] = None
        self._load_serial = 0
        self._task: Optional[asyncio.Task] = None
        self._custom_model = False
        # 코드에서 값을 설정하는 동안 켜서 프로그래밍 방식의 변경 이벤트를 사용자 조작과 구분합니다.
        self._syncing = False
        # 지금 설정된 모델. 목록에 없어도 고를 수 있게 항상 넣습니다 (환경 변수 참조는 직접 입력란으로 보여 줍니다).
        self._pinned = ""
        self.model_select: ui.select
        self.model_input: ui.input
        self.back_button: ui.button
        self.env_button: ui.button
        self.listing_label: ui.label
        self.probe_button: ui.button
        self.hint_label: ui.label
        self.probe_label: ui.label

    # ------------------------------------------------------------------ 하위 클래스가 채우는 것

    def _model_options(self) -> Dict[str, str]:
        raise NotImplementedError

    def _list_request(self, force: bool) -> Optional[Awaitable[ModelListing]]:
        """목록 요청. 요청할 수 없으면 `listing_label` 에 사유를 적고 None 을 돌려줍니다."""
        raise NotImplementedError

    def _listing_tail(self, listing: ModelListing) -> str:
        raise NotImplementedError

    def _refresh_visibility(self) -> None:
        raise NotImplementedError

    def _refresh_hint(self) -> None:
        raise NotImplementedError

    # ------------------------------------------------------------------ 화면 조각

    def _build_model_row(self, *, label: str, input_label: str, placeholder: str, back_color: str) -> None:
        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            self.model_select = ui.select(
                {}, label=label, with_input=True, on_change=lambda _: self._on_model_change(),
            ).props("outlined dense dark options-dense").classes("flex-grow min-w-0 text-xs")
            self.model_input = ui.input(input_label, placeholder=placeholder).props(
                "outlined dense dark"
            ).classes("flex-grow min-w-0 text-xs")
            self.back_button = ui.button(
                "목록에서 선택", on_click=lambda: self._leave_custom_model(),
            ).props(f"flat dense no-caps size=sm color={back_color}")

    def _build_env_button(self, tooltip: str) -> None:
        self.env_button = ui.button(
            ".env 다시 읽기", icon="key", on_click=lambda: self._reload_env(),
        ).props("flat dense no-caps size=sm color=teal-3")
        self.env_button.tooltip(tooltip)
        self.env_button.set_visibility(False)  # set_env_reloader가 연결되면 표시됩니다

    def _build_status_rows(self, *, probe_tooltip: str) -> None:
        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            self.listing_label = ui.label("").classes("text-[11px] text-slate-400 flex-grow leading-snug")
            self.probe_button = ui.button(
                "연결 확인", icon="network_check", on_click=lambda: self._probe(),
            ).props("flat dense no-caps size=sm color=teal-3")
            self.probe_button.tooltip(probe_tooltip)
        self.hint_label = ui.label("").classes("text-[11px] text-slate-500 leading-snug -mt-1")
        self.probe_label = ui.label("").classes("text-[11px] leading-snug")

    # ------------------------------------------------------------------ 모델 줄

    def selected_model(self) -> str:
        """저장할 모델 문자열. 빈 문자열은 기본값(상속)을 뜻합니다."""
        if self._custom_model:
            return (self.model_input.value or "").strip()
        value = self.model_select.value
        if value in (None, self.DEFAULT_VALUE, CUSTOM_MODEL):
            return ""
        return str(value).strip()

    def _on_model_change(self) -> None:
        if self._syncing:
            return
        self.probe_label.set_text("")
        if self.model_select.value == CUSTOM_MODEL:
            self._enter_custom_model("")
        self._refresh_hint()

    def _enter_custom_model(self, text: str) -> None:
        self._custom_model = True
        self._syncing = True
        try:
            self.model_input.value = text
        finally:
            self._syncing = False
        self._refresh_visibility()

    def _resolve_typed(self, typed: str) -> str:
        """직접 입력한 값의 환경 변수 치환값."""
        return typed

    def _leave_custom_model(self) -> None:
        """모델 목록 선택 모드로 전환합니다. 입력한 값(또는 치환값)이 목록에 있으면 선택하고, 없으면 선택을 비웁니다."""
        typed = (self.model_input.value or "").strip()
        resolved = self._resolve_typed(typed) if typed else ""
        options = self._model_options()
        if typed in options:
            choice: Optional[str] = typed
        elif resolved in options:
            choice = resolved
        elif not typed and self.DEFAULT_VALUE in options:
            choice = self.DEFAULT_VALUE
        else:
            choice = None
        self._custom_model = False
        self._syncing = True
        try:
            self.model_select.set_options(options, value=choice)
        finally:
            self._syncing = False
        self._refresh_visibility()

    def _set_model_value(self, value: str, *, unknown_as_custom: bool = True) -> None:
        """모델 선택값을 반영합니다. 목록에 없는 값(`${VAR}` 참조 포함)은 직접 입력 모드로 전환하거나(`unknown_as_custom`), 선택을 비웁니다."""
        options = self._model_options()
        if value and value in options and "${" not in value:
            self._custom_model = False
        elif unknown_as_custom and value and value != self.DEFAULT_VALUE:
            self._custom_model = True
        else:
            self._custom_model = False
            if value not in options:
                value = self.DEFAULT_VALUE if self.FALLBACK_TO_DEFAULT else None
        self._syncing = True
        try:
            self.model_select.set_options(options, value=None if self._custom_model else value)
            if self._custom_model:
                self.model_input.value = "" if value == self.DEFAULT_VALUE else value
        finally:
            self._syncing = False
        self._refresh_visibility()

    # ------------------------------------------------------------------ 목록

    def _reload(self, *, force: bool) -> None:
        self._load_serial += 1
        serial = self._load_serial
        self.listing_label.set_text("모델 목록을 불러오는 중…")
        self._set_tone(self.listing_label, "idle")
        request = self._list_request(force)
        if request is None:
            return
        coro = self._load(serial, request)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # 이벤트 루프 외부(동기 테스트 환경)에서는 목록 조회를 생략합니다
            coro.close()
            close = getattr(request, "close", None)
            if close is not None:
                close()
            return
        self._task = loop.create_task(coro, name=self.LIST_TASK_NAME)

    async def _load(self, serial: int, request: Awaitable[ModelListing]) -> None:
        try:
            listing: Optional[ModelListing] = await request
        except Exception as exc:  # noqa: BLE001 - 목록 조회에 실패해도 직접 입력은 가능합니다
            logger.warning("%s failed: %s", self.LIST_TASK_NAME, type(exc).__name__)
            listing = None
        if serial != self._load_serial or self.model_select.is_deleted:
            return
        self._listing = listing
        if self._custom_model:
            self._syncing = True
            try:
                self.model_select.set_options(self._model_options(), value=None)
            finally:
                self._syncing = False
        else:
            # 백엔드를 바꾸면 이전 모델은 새 목록에 없을 수 있으므로 직접 입력 모드로 전환하지 않고 선택을 비웁니다.
            self._set_model_value(self.model_select.value or "", unknown_as_custom=False)
        if listing is None:
            self.listing_label.set_text("모델 목록을 불러오지 못했습니다 · 직접 입력할 수 있습니다")
            self._set_tone(self.listing_label, "warn")
        else:
            detail = f" ({listing.detail})" if listing.detail else ""
            self.listing_label.set_text(f"목록 출처: {listing.label}{detail}{self._listing_tail(listing)}")
            self._set_tone(self.listing_label, listing.tone)
        self._refresh_hint()

    # ------------------------------------------------------------------ .env 다시 읽기

    async def _reload_env(self) -> None:
        if self._env_reloader is None:
            return
        self.env_button.disable()
        try:
            await self._env_reloader()
        finally:
            if not self.env_button.is_deleted:
                self.env_button.enable()

    def set_env_reloader(self, reloader: Optional[EnvReloader]) -> None:
        """`.env 다시 읽기` 버튼이 호출할 콜백을 설정합니다. 콜백이 전달되면 버튼을 표시합니다."""
        self._env_reloader = reloader
        self.env_button.set_visibility(reloader is not None)

    # ------------------------------------------------------------------ 연결 확인

    async def _probe(self) -> None:
        raise NotImplementedError

    async def _run_probe(self, target: ModelTarget, sending: str) -> None:
        """`target` 에 짧은 요청을 보내고 결과를 `probe_label` 에 적습니다."""
        self.probe_button.disable()
        self.probe_label.set_text(sending)
        self._set_tone(self.probe_label, "idle")
        try:
            status = await self._prober(target)
        finally:
            if not self.probe_button.is_deleted:
                self.probe_button.enable()
        if self.probe_label.is_deleted:
            return
        title, tone, explain = STATE_INFO.get(status.state, (status.state, "idle", ""))
        latency = f" · {status.latency_ms}ms" if status.latency_ms is not None else ""
        detail = f" — {status.detail}" if status.detail else ""
        self.probe_label.set_text(f"{title}{latency}: {explain}{detail}")
        self._set_tone(self.probe_label, tone)

    # ------------------------------------------------------------------ 표시

    @staticmethod
    def _set_tone(label: ui.label, tone: str) -> None:
        for cls in _TONE_CLASS.values():
            label.classes(remove=cls)
        label.classes(add=_TONE_CLASS.get(tone, _TONE_CLASS["idle"]))

