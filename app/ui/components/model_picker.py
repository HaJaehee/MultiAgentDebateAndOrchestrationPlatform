"""모델 선택기 — 모델 백엔드(연결)를 선택하고, 해당 백엔드의 모델을 선택합니다.

에이전트 추가 창과 모델 설정 창에서 공통으로 사용하며, 연결 후보와 모델 목록은 `app/agents/model_catalog.py`에서 조회합니다.

- 모델 백엔드 드롭다운: **✎ 백엔드 직접 입력**(항상 최상단, System 1과 동일 위치) · 전역 기본 연결 · `.env`에
  키가 설정된 Provider · 기존 설정의 OpenAI 호환 서버 · 아직 키가 없는 주요 상용 Provider.
  화면 표시 용어는 System 1과 통일하여 `모델 백엔드`를 사용하며, 코드 내부에서는 `ModelConnection`으로 다룹니다.
- 모델 드롭다운: **✎ 모델 직접 입력**(항상 최상단) · 서버 실시간 목록(실패 시 내장 목록).
- 직접 입력한 모델명은 목록 포함 여부와 무관하게 입력한 그대로 저장하며 `${VAR}` 환경 변수 참조도 허용합니다.

실제 API 키 값은 화면으로 전송하지 않습니다. 화면에는 환경 변수 이름만 표시하고 저장 시에도 `${GEMINI_API_KEY}` 같은 참조로 기록합니다.
창을 열어 둔 상태에서 `.env`에 키를 추가한 경우 `.env 다시 읽기`로 후보 목록을 갱신할 수 있습니다. 해당 버튼은 호출 측에서
`set_env_reloader` 콜백을 연결했을 때만 표시되며, 재로드 완료 후 창 내부의 모든 선택기에서 `rescan_env`를 호출합니다.

`result()`는 conf.json에 기록할 변경분만 반환합니다. 사용자가 아무 항목도 변경하지 않으면 None을 반환하므로,
창을 열고 저장만 눌러도 `${CODER_MODEL:-...}` 같은 기존 참조가 변경되지 않습니다.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional

from nicegui import ui

from app.agents.connection import STATE_INFO
from app.agents.model_catalog import (
    CATALOG,
    CUSTOM_ID,
    INHERIT,
    INHERIT_ID,
    LIVE,
    CurrentChoice,
    ModelConnection,
    ModelListing,
    current_choice,
    custom_connection,
    find_connections,
    list_models,
)
from app.agents.model_status import ModelStatus, ModelTarget, probe
from app.config import LLMConfig, resolve_env_vars

logger = logging.getLogger(__name__)

CUSTOM_MODEL = "__custom_model__"
INHERIT_MODEL = "__inherit_model__"
CUSTOM_MODEL_LABEL = "✎ 모델 직접 입력"
CUSTOM_CONNECTION_LABEL = "✎ 백엔드 직접 입력"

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


class ModelPicker:
    """연결(모델 백엔드) → 모델 2단계 선택기 컴포넌트. 생성 시 현재 컨텍스트 슬롯에 즉시 렌더링됩니다."""

    def __init__(
        self,
        *,
        llm: LLMConfig,
        raw_agents: Mapping[str, Any],
        raw_entry: Optional[Mapping[str, Any]] = None,
        environ: Optional[Mapping[str, str]] = None,
        lister: Optional[Lister] = None,
        prober: Optional[Prober] = None,
    ) -> None:
        self._env: Mapping[str, str] = os.environ if environ is None else environ
        self._llm = llm
        self._raw_agents = raw_agents
        self._env_reloader: Optional[EnvReloader] = None
        self._lister = lister or (lambda conn, force=False: list_models(conn, force=force))
        self._prober = prober or (lambda target: probe(target))
        self.connections: List[ModelConnection] = find_connections(llm, raw_agents, self._env)
        self.initial: CurrentChoice = current_choice(raw_entry or {}, self.connections, self._env)
        self._by_id: Dict[str, ModelConnection] = {c.id: c for c in self.connections}
        self._listing: Optional[ModelListing] = None
        self._load_serial = 0
        self._task: Optional[asyncio.Task] = None
        # 현재 설정된 모델은 목록 응답 전이나 목록 미포함 상태에서도 선택할 수 있도록 항상 포함합니다(환경 변수 참조는 직접 입력란으로 표시).
        self._pinned = self.initial.model if self.initial.model and "${" not in self.initial.model else ""
        # 코드에서 값을 설정하는 동안 활성화하여 프로그래밍 방식의 변경 이벤트를 사용자 조작과 구분합니다.
        self._syncing = False

        self._build()
        self._apply_initial()

    # ------------------------------------------------------------------ 화면

    def _build(self) -> None:
        options = {CUSTOM_ID: CUSTOM_CONNECTION_LABEL}
        options.update({c.id: c.label for c in self.connections})
        with ui.column().classes("w-full gap-1.5"):
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.connection_select = ui.select(
                    options, label="모델 백엔드", on_change=lambda _: self._on_connection_change(),
                ).props("outlined dense dark options-dense").classes("flex-grow min-w-0 text-xs")
                self.refresh_button = ui.button(
                    icon="refresh", on_click=lambda: self._reload(force=True),
                ).props("flat dense round size=sm color=grey-5")
                self.refresh_button.tooltip("서버에서 모델 목록을 다시 불러옵니다")
                self.env_button = ui.button(
                    ".env 다시 읽기", icon="key", on_click=lambda: self._reload_env(),
                ).props("flat dense no-caps size=sm color=teal-3")
                self.env_button.tooltip(".env를 다시 읽어 새로 추가한 키를 모델 백엔드 후보에 반영합니다 (conf.json도 함께 갱신)")
                self.env_button.set_visibility(False)  # set_env_reloader가 연결되면 표시됩니다

            with ui.column().classes("w-full gap-1.5") as self.custom_box:
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    self.base_input = ui.input(
                        "API URL", placeholder="http://localhost:8000/v1 또는 ${MY_API_BASE}",
                    ).props("outlined dense dark").classes("flex-grow min-w-[220px] text-xs")
                    self.provider_input = ui.input(
                        "Provider (선택)", placeholder="비워 두면 openai 호환",
                    ).props("outlined dense dark").classes("w-40 text-xs")
                self.key_input = ui.input(
                    "API 키 환경변수 이름", placeholder="예: MY_GATEWAY_API_KEY (키 값이 아니라 .env의 변수 이름)",
                ).props("outlined dense dark").classes("w-full text-xs")
                self.key_input.tooltip("conf.json에는 ${변수} 참조로 저장됩니다. 실제 API 키 값은 .env에 설정하세요")
                self.custom_apply = ui.button(
                    "이 백엔드로 목록 불러오기", icon="playlist_add_check", on_click=lambda: self._reload(force=True),
                ).props("flat dense no-caps size=sm color=indigo-3")

            self.note_label = ui.label("").classes("text-[11px] text-amber-400 leading-snug")

            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.model_select = ui.select(
                    {}, label="모델", with_input=True, on_change=lambda _: self._on_model_change(),
                ).props("outlined dense dark options-dense").classes("flex-grow min-w-0 text-xs")
                self.model_input = ui.input(
                    "모델 (직접 입력)", placeholder="예: openai/qwen3-32b · gemini/gemini-3.8-flash · ${CODER_MODEL}",
                ).props("outlined dense dark").classes("flex-grow min-w-0 text-xs")
                self.back_button = ui.button(
                    "목록에서 선택", on_click=lambda: self._leave_custom_model(),
                ).props("flat dense no-caps size=sm color=indigo-3")

            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.listing_label = ui.label("").classes("text-[11px] text-slate-400 flex-grow leading-snug")
                self.probe_button = ui.button(
                    "연결 확인", icon="network_check", on_click=lambda: self._probe(),
                ).props("flat dense no-caps size=sm color=teal-3")
                self.probe_button.tooltip("선택한 백엔드와 모델로 짧은 테스트 요청 1건을 전송해 응답을 확인합니다 (출력 최대 16토큰)")
            self.hint_label = ui.label("").classes("text-[11px] text-slate-500 leading-snug -mt-1")
            self.probe_label = ui.label("").classes("text-[11px] leading-snug")

    def _apply_initial(self) -> None:
        init = self.initial
        self._syncing = True
        try:
            self.connection_select.value = init.connection_id
            self.base_input.value = init.custom_base
            self.key_input.value = init.custom_key_var
            self.provider_input.value = init.custom_provider
            if init.plain_key:
                self.key_input.props(
                    'placeholder="비워 두면 conf.json에 저장된 기존 평문 키를 유지합니다 (.env로 이전 권장)"'
                )
        finally:
            self._syncing = False
        self._custom_model = False
        self._set_model_value(self._initial_model_value())
        self._refresh_visibility()
        self._reload(force=False)

    def _initial_model_value(self) -> str:
        if not self.initial.model and self.initial.connection_id == INHERIT_ID:
            return INHERIT_MODEL
        return self.initial.model

    # ------------------------------------------------------------------ 상태

    def selected_connection(self) -> ModelConnection:
        cid = self.connection_select.value or INHERIT_ID
        if cid == CUSTOM_ID:
            return custom_connection(
                self.base_input.value or "", self.key_input.value or "", self.provider_input.value or "", self._env,
            )
        return self._by_id.get(cid) or self.connections[0]

    def selected_model(self) -> str:
        """저장할 모델 문자열을 반환합니다. 빈 문자열은 전역 기본 모델 상속을 뜻합니다."""
        if self._custom_model:
            return (self.model_input.value or "").strip()
        value = self.model_select.value
        if value in (None, INHERIT_MODEL, CUSTOM_MODEL):
            return ""
        return str(value).strip()

    def effective_model(self) -> str:
        """실제 호출에 사용될 모델명(환경 변수 치환 완료)을 반환합니다."""
        model = self.selected_model()
        if not model:
            return self.selected_connection().inherited_model or (self._llm.model or "")
        return str(resolve_env_vars(model, self._env)).strip()

    def _connection_changed(self) -> bool:
        init = self.initial
        cid = self.connection_select.value or INHERIT_ID
        if cid != init.connection_id:
            return True
        if cid != CUSTOM_ID:
            return False
        return (
            (self.base_input.value or "").strip() != init.custom_base
            or (self.key_input.value or "").strip() != init.custom_key_var
            or (self.provider_input.value or "").strip() != init.custom_provider
        )

    def result(self) -> Optional[Dict[str, str]]:
        """conf.json의 `agents.<키>`에 기록할 필드 사전을 반환합니다. 빈 문자열은 필드 삭제(상속), 생략된 항목은 기존 값 유지를 뜻합니다.

        변경된 항목이 없으면 None을 반환하며, 유효하지 않은 조합이면 화면 표시용 `ValueError`를 발생시킵니다.
        """
        model = self.selected_model()
        connection_changed = self._connection_changed()
        model_changed = model != self.initial.model
        if not connection_changed and not model_changed:
            return None

        conn = self.selected_connection()
        if conn.kind != INHERIT and not model:
            raise ValueError("이 백엔드에서 사용할 모델을 선택하거나 직접 입력해 주세요.")
        if conn.id == CUSTOM_ID and not conn.base_ref and not conn.key_ref and not conn.provider_ref \
                and not self.initial.plain_key:
            raise ValueError("백엔드 직접 입력 시 API URL 또는 API 키 환경변수 이름 중 하나는 입력해야 합니다.")

        if not connection_changed:
            return {"model": model}
        fields = conn.fields(model)
        if conn.id == CUSTOM_ID and self.initial.plain_key and not (self.key_input.value or "").strip():
            fields.pop("api_key")  # 기존에 저장된 평문 키를 그대로 유지합니다
        return fields

    # ------------------------------------------------------------------ 동작

    def _on_connection_change(self) -> None:
        if self._syncing:
            return
        self.probe_label.set_text("")
        self._listing = None
        if not self._custom_model:
            self._set_model_value(self.model_select.value or "", unknown_as_custom=False)
        self._refresh_visibility()
        if self.connection_select.value != CUSTOM_ID:
            self._reload(force=False)
        else:
            self.listing_label.set_text("API URL과 키 변수 이름을 입력한 뒤 [이 백엔드로 목록 불러오기]를 누르세요")
            self._set_tone(self.listing_label, "idle")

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

    def _leave_custom_model(self) -> None:
        """모델 목록 선택 모드로 전환합니다. 입력한 값(또는 치환값)이 목록에 있으면 선택하고, 없으면 선택을 비웁니다."""
        typed = (self.model_input.value or "").strip()
        resolved = str(resolve_env_vars(typed, self._env)).strip() if typed else ""
        options = self._model_options()
        if typed in options:
            choice: Optional[str] = typed
        elif resolved in options:
            choice = resolved
        elif not typed and INHERIT_MODEL in options:
            choice = INHERIT_MODEL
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
        elif unknown_as_custom and value and value != INHERIT_MODEL:
            self._custom_model = True
        else:
            self._custom_model = False
            value = value if value in options else None
        self._syncing = True
        try:
            self.model_select.set_options(options, value=None if self._custom_model else value)
            if self._custom_model:
                self.model_input.value = "" if value == INHERIT_MODEL else value
        finally:
            self._syncing = False
        self._refresh_visibility()

    def _model_options(self) -> Dict[str, str]:
        conn = self.selected_connection()
        options: Dict[str, str] = {CUSTOM_MODEL: CUSTOM_MODEL_LABEL}
        if conn.kind == INHERIT:
            current = conn.inherited_model or "-"
            options[INHERIT_MODEL] = f"전역 모델 유지 (현재: {current})"
        models = self._listing.models if self._listing is not None else ()
        if self._pinned and self._pinned not in models and conn.id == self.initial.connection_id:
            options[self._pinned] = f"{self._pinned} (현재 설정값)"
        for name in models:
            options[name] = name
        return options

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

    def rescan_env(self, llm: LLMConfig) -> None:
        """재로드된 `.env` 및 전역 설정을 반영해 연결 후보 목록을 갱신합니다. 이미 선택한 연결은 후보에서 제외되어도 유지합니다."""
        if self.connection_select.is_deleted:
            return
        self._llm = llm
        current = self.connection_select.value or INHERIT_ID
        kept = self._by_id.get(current)
        connections = find_connections(llm, self._raw_agents, self._env)
        gone = kept is not None and all(c.id != kept.id for c in connections)
        if gone:
            connections.append(kept)  # 변경하지 않은 선택 항목이 저장 시 다른 연결로 바뀌지 않도록 보존합니다
        self.connections = connections
        self._by_id = {c.id: c for c in connections}
        options = {CUSTOM_ID: CUSTOM_CONNECTION_LABEL}
        options.update({c.id: c.label for c in connections})
        if gone:
            options[kept.id] = f"{kept.label} (값 없음)"
        self._syncing = True
        try:
            self.connection_select.set_options(options, value=current if current in options else INHERIT_ID)
        finally:
            self._syncing = False
        self.probe_label.set_text("")
        self._listing = None
        self._refresh_visibility()
        if self.connection_select.value != CUSTOM_ID:
            self._reload(force=True)

    def _reload(self, *, force: bool) -> None:
        self._load_serial += 1
        serial = self._load_serial
        self.listing_label.set_text("모델 목록을 불러오는 중…")
        self._set_tone(self.listing_label, "idle")
        coro = self._load(serial, force)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # 이벤트 루프 외부(동기 테스트 환경)에서는 목록 조회를 생략합니다
            coro.close()
            return
        self._task = loop.create_task(coro, name="model-picker-list")

    async def _load(self, serial: int, force: bool) -> None:
        conn = self.selected_connection()
        try:
            listing = await self._lister(conn, force=force)
        except Exception as exc:  # noqa: BLE001 - 목록 조회에 실패해도 직접 입력은 가능합니다
            logger.warning("Model list failed: %s", type(exc).__name__)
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
            # 백엔드를 변경하면 이전 백엔드의 모델은 새 목록에 없을 수 있으므로 직접 입력 모드로 전환하지 않고 선택을 비웁니다.
            keep = self.model_select.value or ""
            self._set_model_value(keep, unknown_as_custom=False)
        if listing is None:
            self.listing_label.set_text("모델 목록을 불러오지 못했습니다 · 직접 입력할 수 있습니다")
            self._set_tone(self.listing_label, "warn")
        else:
            detail = f" ({listing.detail})" if listing.detail else ""
            if not listing.models:
                tail = " · 선택 가능한 목록이 없습니다 — ✎ 모델 직접 입력"
            elif listing.state in (LIVE, CATALOG):
                tail = f" · {len(listing.models)}개" + (" · 최신이 아닐 수 있음" if listing.state == CATALOG else "")
            else:
                tail = f" · 내장 목록 {len(listing.models)}개로 대체 (최신이 아닐 수 있음)"
            self.listing_label.set_text(f"목록 출처: {listing.label}{detail}{tail}")
            self._set_tone(self.listing_label, listing.tone)
        self._refresh_hint()

    async def _probe(self) -> None:
        conn = self.selected_connection()
        model = self.effective_model()
        if not model:
            self.probe_label.set_text("확인할 모델이 없습니다. 모델을 선택하거나 직접 입력해 주세요.")
            self._set_tone(self.probe_label, "warn")
            return
        target = ModelTarget(
            id="model-picker", model=model, api_base=conn.api_base, api_key=conn.api_key,
            api_version=self._llm.api_version if conn.kind == INHERIT else None,
            provider=conn.provider, extra_headers=(), extra_body="{}", users=(),
            is_live=bool(conn.api_base or conn.has_key),
        )
        self.probe_button.disable()
        self.probe_label.set_text(f"{model}에 테스트 요청을 전송하는 중…")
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

    def _refresh_visibility(self) -> None:
        custom_conn = self.connection_select.value == CUSTOM_ID
        self.custom_box.set_visibility(custom_conn)
        self.model_select.set_visibility(not self._custom_model)
        self.model_input.set_visibility(self._custom_model)
        self.back_button.set_visibility(self._custom_model)
        conn = self.selected_connection()
        self.note_label.set_text(conn.note)
        self.note_label.set_visibility(bool(conn.note))
        self._refresh_hint()

    def _refresh_hint(self) -> None:
        model = self.selected_model()
        if model and "${" in model:
            resolved = str(resolve_env_vars(model, self._env)).strip() or "(비어 있음)"
            self.hint_label.set_text(f"환경변수로 결정되는 값입니다 · 현재: {resolved}. 다른 모델을 선택하면 이 참조를 덮어씁니다.")
        elif model and self._listing is not None and self._listing.live and model not in self._listing.models:
            self.hint_label.set_text("서버 목록에 없는 모델 이름입니다. 저장은 가능하지만 [연결 확인]으로 응답 여부를 점검하세요.")
        else:
            self.hint_label.set_text("")
        self.hint_label.set_visibility(bool(self.hint_label.text))

    @staticmethod
    def _set_tone(label: ui.label, tone: str) -> None:
        for cls in _TONE_CLASS.values():
            label.classes(remove=cls)
        label.classes(add=_TONE_CLASS.get(tone, _TONE_CLASS["idle"]))
