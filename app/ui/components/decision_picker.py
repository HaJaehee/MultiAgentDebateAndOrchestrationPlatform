"""System 1 결정 LLM(Jev · Laya) 선택기 — 백엔드 · 모델 · 키 · 주소를 고릅니다.

System 2 의 `ModelPicker` 와 같은 원칙을 따릅니다 (ADR-060).

- 백엔드: Jev · Laya · **✎ 백엔드 직접 입력** (늘 맨 위). 직접 적은 백엔드는 Jev 와 같은 HTTP 규약
  (`<주소>/v1/systemone`)으로 부르므로 주소가 꼭 있어야 합니다 (ADR-062).
- 모델: 결정 서버의 실시간 목록(`/v1/models`) · **✎ 모델 직접 입력** (늘 맨 위) · 기본값(비워 둠).
- 키: `.env` 의 변수 이름만 보여 주고 `${JEV_API_KEY}` 같은 참조로 적습니다. 키 값은 화면에 오지 않습니다.
  이미 평문으로 적힌 키는 보이지 않은 채 그대로 둘 수 있습니다.
- 주소·Laya 모델 경로는 글로 적되(참조 가능), 실제로 쓰일 값을 아래에 보여 줍니다.
- 창을 연 채로 `.env` 에 키를 넣었다면 `.env 다시 읽기` 로 후보를 새로 만듭니다 (`ModelPicker` 와 같이
  `set_env_reloader` 를 받을 때만 보이고, 새로 채우는 일은 `rescan_env`).

`result()` 는 바뀐 항목만 돌려줍니다. 창을 열고 저장만 누르면 `${DECISION_MODEL}` 같은 원래 값이 그대로입니다.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional

from nicegui import ui

from app.agents.connection import STATE_INFO
from app.agents.model_catalog import (
    LOCAL,
    NO_KEY,
    ModelListing,
    decision_default_key_vars,
    decision_key_vars,
    env_ref_name,
    list_decision_models,
)
from app.agents.model_status import ModelStatus, ModelTarget, probe
from app.config import (
    DECISION_BACKENDS,
    DecisionLLMConfig,
    LLMConfig,
    check_decision_backend,
    decision_env_prefix,
    resolve_env_vars,
)
from app.config.schema import is_blank

logger = logging.getLogger(__name__)

CUSTOM_BACKEND = "__custom_backend__"
CUSTOM_MODEL = "__custom_model__"
DEFAULT_MODEL = "__default_model__"
KEY_DEFAULT = "__default_key__"
KEY_PLAIN = "__plain_key__"
KEY_CUSTOM = "__custom_key__"
CUSTOM_BACKEND_LABEL = "✎ 백엔드 직접 입력"
CUSTOM_MODEL_LABEL = "✎ 모델 직접 입력"
CUSTOM_KEY_LABEL = "✎ 변수 이름 직접 입력"

BACKENDS = {
    "jev": "Jev (TypeSafe AI · 호스팅 API)",
    "laya": "Laya (Convai · 오픈웨이트 로컬/HTTP)",
}

_VAR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_TONE_CLASS = {
    "good": "text-emerald-400",
    "warn": "text-amber-400",
    "bad": "text-rose-400",
    "idle": "text-slate-400",
}

Lister = Callable[..., Awaitable[ModelListing]]
Prober = Callable[[ModelTarget], Awaitable[ModelStatus]]
# `.env 다시 읽기` 버튼이 부르는 함수 (`ModelPicker` 와 같은 모양).
EnvReloader = Callable[[], Awaitable[None]]


@dataclass
class DecisionChoice:
    """conf.json `decision_llm` 에 적을 값. `fields` 의 빈 문자열은 "지운다", 빠진 항목은 "건드리지 않음" 입니다."""

    backend: str
    fields: Dict[str, str] = field(default_factory=dict)
    clear_api_key: bool = False


def _raw_text(raw: Mapping[str, Any], *names: str) -> str:
    for name in names:
        value = raw.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


class DecisionPicker:
    """결정 LLM 선택기. 만드는 자리에 바로 그려집니다."""

    def __init__(
        self,
        *,
        raw_dl: Optional[Mapping[str, Any]],
        global_dl: DecisionLLMConfig,
        backend: str,
        environ: Optional[Mapping[str, str]] = None,
        lister: Optional[Lister] = None,
        prober: Optional[Prober] = None,
    ) -> None:
        self._env: Mapping[str, str] = os.environ if environ is None else environ
        self._global = global_dl
        self._env_reloader: Optional[EnvReloader] = None
        self._lister = lister or (lambda cfg, force=False: list_decision_models(cfg, force=force))
        self._prober = prober or (lambda target: probe(target))
        raw = dict(raw_dl or {})
        try:
            self.init_backend = check_decision_backend(backend or "jev")
        except ValueError:
            self.init_backend = "jev"
        self.init_model = _raw_text(raw, "model")
        self.init_base = _raw_text(raw, "api_base", "api_url", "base_url")
        self.init_path = _raw_text(raw, "model_path")
        self._raw_key = _raw_text(raw, "api_key")
        self.plain_key = bool(self._raw_key) and "${" not in self._raw_key
        if not self._raw_key:
            self.init_key = KEY_DEFAULT
        elif self.plain_key:
            self.init_key = KEY_PLAIN
        else:
            self.init_key = self._raw_key  # `${VAR}` 참조 (기본값 문법도 적힌 그대로)
        # 지금 적힌 모델은 목록이 오기 전에도, 목록에 없어도 고를 수 있게 넣어 둡니다 (참조는 직접 입력 칸으로).
        self._pinned = self.init_model if self.init_model and "${" not in self.init_model else ""
        self._listing: Optional[ModelListing] = None
        self._load_serial = 0
        self._task: Optional[asyncio.Task] = None
        self._custom_model = False
        self._syncing = False

        self._build()
        self._apply_initial()

    # ------------------------------------------------------------------ 화면

    def _build(self) -> None:
        with ui.column().classes("w-full gap-1.5"):
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.backend_select = ui.select(
                    self._backend_options(), label="결정 모델 백엔드", on_change=lambda _: self._on_backend_select(),
                ).props("outlined dense dark options-dense").classes("flex-grow min-w-0 text-xs")
                self.backend_input = ui.input(
                    "백엔드 이름", placeholder="예: my-judge (영문·숫자·_·-)",
                ).props("outlined dense dark").classes("w-56 text-xs")
                self.backend_input.on("blur", lambda _: self._on_backend_change())
                self.backend_input.on("keydown.enter", lambda _: self._on_backend_change())
                self.backend_input.tooltip(
                    "Jev 와 같은 HTTP 규약(<주소>/v1/systemone)을 따르는 결정 서버. "
                    ".env 에서 <이름>_API_KEY · <이름>_API_BASE · <이름>_MODEL 을 찾습니다"
                )
                self.refresh_button = ui.button(
                    icon="refresh", on_click=lambda: self._reload(force=True),
                ).props("flat dense round size=sm color=grey-5")
                self.refresh_button.tooltip("모델 목록을 서버에 다시 묻습니다")

            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.key_select = ui.select(
                    {}, label="API 키", on_change=lambda _: self._on_key_change(),
                ).props("outlined dense dark options-dense").classes("flex-grow min-w-0 text-xs")
                self.key_input = ui.input(
                    "API 키 환경변수 이름", placeholder="예: MY_JEV_KEY (값이 아니라 .env 의 변수 이름)",
                ).props("outlined dense dark").classes("w-56 text-xs")
                self.key_input.on("blur", lambda _: self._reload(force=False))
                self.key_input.tooltip("conf.json 에는 ${변수} 참조로 적습니다. 키 값은 .env 에 두세요")
                self.env_button = ui.button(
                    ".env 다시 읽기", icon="key", on_click=lambda: self._reload_env(),
                ).props("flat dense no-caps size=sm color=teal-3")
                self.env_button.tooltip(".env 를 다시 읽어 새로 넣은 키를 후보에 올립니다 (conf.json 도 함께 다시 읽음)")
                self.env_button.set_visibility(False)  # set_env_reloader 를 받으면 보입니다

            with ui.row().classes("w-full gap-2 flex-wrap"):
                self.base_input = ui.input(
                    "결정 API URL (선택)", placeholder="비우면 .env 또는 백엔드 기본 주소 · ${MY_API_BASE} 가능",
                ).props("outlined dense dark").classes("flex-grow min-w-[220px] text-xs")
                self.base_input.on("blur", lambda _: self._on_address_change())
                self.base_input.on("keydown.enter", lambda _: self._on_address_change())
                self.path_input = ui.input(
                    "Laya 로컬 모델 경로 (선택)", placeholder="비우면 .env LAYA_MODEL_PATH",
                ).props("outlined dense dark").classes("flex-grow min-w-[180px] text-xs")
                self.path_input.on("blur", lambda _: self._refresh_hint())

            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.model_select = ui.select(
                    {}, label="결정 모델", with_input=True, on_change=lambda _: self._on_model_change(),
                ).props("outlined dense dark options-dense").classes("flex-grow min-w-0 text-xs")
                self.model_input = ui.input(
                    "결정 모델 (직접 입력)", placeholder="예: jev-1.13.0 · laya-latest · ${DECISION_MODEL}",
                ).props("outlined dense dark").classes("flex-grow min-w-0 text-xs")
                self.model_input.on("blur", lambda _: self._refresh_hint())
                self.back_button = ui.button(
                    "목록에서 고르기", on_click=lambda: self._leave_custom_model(),
                ).props("flat dense no-caps size=sm color=cyan-3")

            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.listing_label = ui.label("").classes("text-[11px] text-slate-400 flex-grow leading-snug")
                self.probe_button = ui.button(
                    "연결 확인", icon="network_check", on_click=lambda: self._probe(),
                ).props("flat dense no-caps size=sm color=teal-3")
                self.probe_button.tooltip("고른 백엔드·키·모델로 판정 질문 하나를 보내 봅니다")
            self.hint_label = ui.label("").classes("text-[11px] text-slate-500 leading-snug -mt-1")
            self.probe_label = ui.label("").classes("text-[11px] leading-snug")

    def _apply_initial(self) -> None:
        self._syncing = True
        try:
            self.backend_select.value = self.init_backend
            self.base_input.value = self.init_base
            self.path_input.value = self.init_path
            self.key_select.set_options(self._key_options(), value=self.init_key)
        finally:
            self._syncing = False
        self._set_model_value(self.init_model or DEFAULT_MODEL)
        self._refresh_visibility()
        self._reload(force=False)

    # ------------------------------------------------------------------ 상태

    @property
    def backend(self) -> str:
        """고른 백엔드 이름. 직접 입력 칸이 비었거나 쓸 수 없는 이름이면 빈 문자열입니다."""
        value = self.backend_select.value or "jev"
        if value == CUSTOM_BACKEND:
            value = self.backend_input.value or ""
        try:
            return check_decision_backend(str(value))
        except ValueError:
            return ""

    def _backend_options(self) -> Dict[str, str]:
        options: Dict[str, str] = {CUSTOM_BACKEND: CUSTOM_BACKEND_LABEL}
        options.update(BACKENDS)
        if self.init_backend not in BACKENDS:
            options[self.init_backend] = f"{self.init_backend} (직접 입력한 백엔드 · /v1/systemone HTTP)"
        return options

    def selected_model(self) -> str:
        """적을 모델 문자열. 빈 문자열은 기본값(전역 설정 → .env → 백엔드 기본)을 쓴다는 뜻입니다."""
        if self._custom_model:
            return (self.model_input.value or "").strip()
        value = self.model_select.value
        if value in (None, DEFAULT_MODEL, CUSTOM_MODEL):
            return ""
        return str(value).strip()

    def selected_key_ref(self) -> Optional[str]:
        """적을 키 참조. None 은 conf.json 에 키를 적지 않음(기본 키), KEY_PLAIN 은 적힌 평문을 그대로 둠."""
        choice = self.key_select.value or KEY_DEFAULT
        if choice == KEY_DEFAULT:
            return None
        if choice == KEY_PLAIN:
            return KEY_PLAIN
        if choice == KEY_CUSTOM:
            text = (self.key_input.value or "").strip()
            if not text:
                return None
            return text if text.startswith("${") else f"${{{text}}}"
        return str(choice)

    def _resolve(self, raw: str) -> str:
        return str(resolve_env_vars(raw, self._env)).strip() if raw else ""

    def effective_config(self) -> DecisionLLMConfig:
        """지금 고른 값으로 실제로 호출할 설정 (전역 결정 LLM 설정을 물려받은 뒤 풀린 값)."""
        data: Dict[str, Any] = {
            k: v for k, v in self._global.model_dump(include={"model", "api_base", "api_key", "model_path", "timeout"}).items()
            if not is_blank(v)
        }
        backend = self.backend
        if not backend:  # 비워 두면 스키마가 jev 로 채우므로 여기서 막습니다
            raise ValueError("결정 모델 백엔드 이름이 비었거나 쓸 수 없는 이름입니다.")
        data.update({"enabled": True, "backend": backend})
        for name, raw in (
            ("model", self.selected_model()),
            ("api_base", (self.base_input.value or "").strip()),
            ("model_path", (self.path_input.value or "").strip()),
        ):
            value = self._resolve(raw)
            if value:
                data[name] = value
        key_ref = self.selected_key_ref()
        if key_ref == KEY_PLAIN:
            data["api_key"] = self._raw_key
        elif key_ref:
            key = self._resolve(key_ref)
            if key:
                data["api_key"] = key
            else:
                data.pop("api_key", None)
        return DecisionLLMConfig.model_validate(data)

    def result(self) -> DecisionChoice:
        """바뀐 항목만 담습니다. 쓸 수 없는 값이면 ValueError (화면에 보여 줄 문장)."""
        if self.backend_select.value == CUSTOM_BACKEND:
            typed = (self.backend_input.value or "").strip()
            if not typed:
                raise ValueError("결정 모델 백엔드 이름을 적거나 목록에서 고르세요.")
            check_decision_backend(typed)
        choice = DecisionChoice(backend=self.backend)
        for name, now, before in (
            ("model", self.selected_model(), self.init_model),
            ("api_base", (self.base_input.value or "").strip(), self.init_base),
            ("model_path", (self.path_input.value or "").strip(), self.init_path),
        ):
            if now != before:
                choice.fields[name] = now

        key_choice = self.key_select.value or KEY_DEFAULT
        if key_choice == KEY_CUSTOM:
            text = (self.key_input.value or "").strip()
            name = env_ref_name(text) if text.startswith("${") else text
            if not text:
                raise ValueError("API 키 환경변수 이름을 적거나 다른 키를 골라 주세요.")
            if not name or not _VAR_NAME.match(name):
                raise ValueError("API 키 칸에는 키 값이 아니라 .env 의 변수 이름(예: MY_JEV_KEY)을 적습니다.")
        if key_choice != self.init_key or key_choice == KEY_CUSTOM:
            key_ref = self.selected_key_ref()
            if key_ref is None:
                choice.clear_api_key = bool(self._raw_key)
            elif key_ref != KEY_PLAIN and key_ref != self._raw_key:
                choice.fields["api_key"] = key_ref
        return choice

    # ------------------------------------------------------------------ 동작

    def _on_backend_select(self) -> None:
        if self._syncing:
            return
        if self.backend_select.value == CUSTOM_BACKEND and not (self.backend_input.value or "").strip():
            self._refresh_visibility()  # 이름을 적고 칸을 벗어날 때 목록을 묻습니다
            return
        self._on_backend_change()

    def _on_backend_change(self) -> None:
        if self._syncing:
            return
        self.probe_label.set_text("")
        current = self.key_select.value or KEY_DEFAULT
        options = self._key_options()
        self._syncing = True
        try:
            self.key_select.set_options(options, value=current if current in options else KEY_DEFAULT)
        finally:
            self._syncing = False
        self._listing = None
        if not self._custom_model:
            self._set_model_value(self.model_select.value or "", unknown_as_custom=False)
        self._refresh_visibility()
        self._reload(force=False)

    def _on_key_change(self) -> None:
        if self._syncing:
            return
        self.probe_label.set_text("")
        self._refresh_visibility()
        if self.key_select.value != KEY_CUSTOM:
            self._reload(force=False)

    def _on_address_change(self) -> None:
        self.probe_label.set_text("")
        self._reload(force=False)

    def _on_model_change(self) -> None:
        if self._syncing:
            return
        self.probe_label.set_text("")
        if self.model_select.value == CUSTOM_MODEL:
            self._custom_model = True
            self._syncing = True
            try:
                self.model_input.value = ""
            finally:
                self._syncing = False
            self._refresh_visibility()
        self._refresh_hint()

    def _leave_custom_model(self) -> None:
        """목록으로 돌아갑니다. 입력해 둔 값(참조면 풀린 값)이 목록에 있으면 그것을, 없으면 아무것도 고르지 않습니다."""
        typed = (self.model_input.value or "").strip()
        resolved = self._resolve(typed)
        options = self._model_options()
        if typed in options:
            pick: Optional[str] = typed
        elif resolved in options:
            pick = resolved
        elif not typed:
            pick = DEFAULT_MODEL
        else:
            pick = None
        self._custom_model = False
        self._syncing = True
        try:
            self.model_select.set_options(options, value=pick)
        finally:
            self._syncing = False
        self._refresh_visibility()

    def _set_model_value(self, value: str, *, unknown_as_custom: bool = True) -> None:
        options = self._model_options()
        if value and value in options and "${" not in value:
            self._custom_model = False
        elif unknown_as_custom and value and value != DEFAULT_MODEL:
            self._custom_model = True
        else:
            self._custom_model = False
            value = value if value in options else DEFAULT_MODEL
        self._syncing = True
        try:
            self.model_select.set_options(options, value=None if self._custom_model else value)
            if self._custom_model:
                self.model_input.value = value
        finally:
            self._syncing = False
        self._refresh_visibility()

    def _default_model_name(self) -> str:
        data = {
            k: v for k, v in self._global.model_dump(include={"model"}).items() if not is_blank(v)
        }
        data["backend"] = self.backend or "jev"
        return DecisionLLMConfig.model_validate(data).effective_model

    def _model_options(self) -> Dict[str, str]:
        options: Dict[str, str] = {
            CUSTOM_MODEL: CUSTOM_MODEL_LABEL,
            DEFAULT_MODEL: f"기본값 (지금: {self._default_model_name() or '서버가 정함'})",
        }
        models = self._listing.models if self._listing is not None else ()
        if self._pinned and self._pinned not in models and self.backend == self.init_backend:
            options[self._pinned] = f"{self._pinned} (지금 값)"
        for name in models:
            options[name] = name
        return options

    def _key_options(self) -> Dict[str, str]:
        backend = self.backend
        default_vars = decision_default_key_vars(backend) if backend else ("DECISION_API_KEY",)
        if self._global.has_conf_api_key:
            default_label = "기본 — 전역 결정 LLM 설정의 키"
        else:
            has = any(not is_blank(self._env.get(v)) for v in default_vars)
            default_label = f"기본 — .env {' · '.join(default_vars)} ({'있음' if has else '비어 있음'})"
        options: Dict[str, str] = {KEY_DEFAULT: default_label}
        if self.plain_key:
            options[KEY_PLAIN] = "conf.json 에 적힌 평문 키 그대로 (화면에 보이지 않음 · .env 로 옮기기 권장)"
        if self._raw_key and not self.plain_key:
            name = env_ref_name(self._raw_key)
            empty = name is not None and is_blank(self._env.get(name)) and not self._resolve(self._raw_key)
            options[self._raw_key] = f"{name or self._raw_key}{' (값 없음)' if empty else ''} · 지금 값"
        for name in decision_key_vars(self._env, backend):
            options.setdefault(f"${{{name}}}", name)
        options[KEY_CUSTOM] = CUSTOM_KEY_LABEL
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
        """`.env 다시 읽기` 버튼이 부를 함수. 주면 버튼이 보입니다."""
        self._env_reloader = reloader
        self.env_button.set_visibility(reloader is not None)

    def rescan_env(self, llm: LLMConfig) -> None:
        """다시 읽은 `.env` 와 전역 설정으로 키 후보를 새로 만듭니다. 고른 키 변수는 값이 사라져도 그대로 둡니다."""
        if self.key_select.is_deleted:
            return
        self._global = llm.decision_llm
        current = self.key_select.value or KEY_DEFAULT
        options = self._key_options()
        if current not in options:
            # 고른 변수가 .env 에서 빠졌어도 저장 때 기본 키로 바뀌지 않게 남깁니다.
            options[current] = f"{env_ref_name(current) or current} (값 없음)"
        self._syncing = True
        try:
            self.key_select.set_options(options, value=current)
        finally:
            self._syncing = False
        self.probe_label.set_text("")
        self._refresh_visibility()
        self._reload(force=True)

    def _reload(self, *, force: bool) -> None:
        self._load_serial += 1
        serial = self._load_serial
        self.listing_label.set_text("모델 목록을 불러오는 중…")
        self._set_tone(self.listing_label, "idle")
        try:
            cfg = self.effective_config()
        except Exception as exc:  # noqa: BLE001 - 잘못 적힌 주소 등은 목록 없이 둡니다
            self.listing_label.set_text(f"설정을 읽지 못해 목록을 묻지 않았습니다 ({type(exc).__name__})")
            self._set_tone(self.listing_label, "warn")
            return
        coro = self._load(serial, cfg, force)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # 이벤트 루프 밖(시험의 동기 코드)에서는 목록 없이 둡니다
            coro.close()
            return
        self._task = loop.create_task(coro, name="decision-picker-list")

    async def _load(self, serial: int, cfg: DecisionLLMConfig, force: bool) -> None:
        try:
            listing: Optional[ModelListing] = await self._lister(cfg, force=force)
        except Exception as exc:  # noqa: BLE001 - 목록이 없어도 직접 입력은 됩니다
            logger.warning("Decision model list failed: %s", type(exc).__name__)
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
            self._set_model_value(self.model_select.value or "", unknown_as_custom=False)
        if listing is None:
            self.listing_label.set_text("모델 목록을 불러오지 못했습니다 · 직접 입력할 수 있습니다")
            self._set_tone(self.listing_label, "warn")
        else:
            detail = f" ({listing.detail})" if listing.detail else ""
            if listing.state == LOCAL and self.backend != "laya":
                tail = " · 주소가 없어 목록을 묻지 않았습니다. 결정 API URL 을 적으세요"
            elif listing.state == LOCAL:
                tail = " · 모델은 경로로 정해집니다. 이름이 필요하면 ✎ 모델 직접 입력"
            elif listing.state == NO_KEY:
                tail = " · 키를 고르면 서버 목록을 불러옵니다"
            elif not listing.models:
                tail = " · 고를 목록이 없습니다 — ✎ 모델 직접 입력"
            else:
                tail = f" · {len(listing.models)}개"
            self.listing_label.set_text(f"목록 출처: {listing.label}{detail}{tail}")
            self._set_tone(self.listing_label, listing.tone)
        self._refresh_hint()

    async def _probe(self) -> None:
        try:
            cfg = self.effective_config()
        except Exception as exc:  # noqa: BLE001
            self.probe_label.set_text(f"설정을 읽지 못했습니다: {type(exc).__name__}")
            self._set_tone(self.probe_label, "warn")
            return
        target = ModelTarget(
            id="decision-picker", model=cfg.label, api_base=None, api_key=None,
            api_version=None, provider=None, extra_headers=(), extra_body="{}", users=(),
            is_live=cfg.is_live, decision_cfg=cfg,
        )
        self.probe_button.disable()
        self.probe_label.set_text(f"{target.model} 에 판정 질문을 보내는 중…")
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
        self.backend_input.set_visibility(self.backend_select.value == CUSTOM_BACKEND)
        self.key_input.set_visibility(self.key_select.value == KEY_CUSTOM)
        self.path_input.set_visibility(self.backend == "laya" or bool((self.path_input.value or "").strip()))
        self.model_select.set_visibility(not self._custom_model)
        self.model_input.set_visibility(self._custom_model)
        self.back_button.set_visibility(self._custom_model)
        self._refresh_hint()

    def _refresh_hint(self) -> None:
        parts: List[str] = []
        backend = self.backend
        if not backend:
            parts.append("백엔드 이름을 영문 소문자로 시작해 영문·숫자·_·- 로 적으세요 (예: my-judge)")
        elif backend not in DECISION_BACKENDS:
            prefix = decision_env_prefix(backend)
            parts.append(
                f"직접 적은 백엔드는 Jev 와 같은 HTTP 규약(<주소>/v1/systemone)으로 부릅니다. "
                f"결정 API URL 이나 .env {prefix}_API_BASE 가 있어야 하고, 키는 .env {prefix}_API_KEY 를 찾습니다"
            )
        try:
            cfg = self.effective_config()
        except Exception as exc:  # noqa: BLE001
            parts.append(f"설정을 읽지 못했습니다 ({type(exc).__name__})")
        else:
            where = cfg.effective_api_base or f"로컬 laya 패키지 ({cfg.effective_model_path or '기본 경로'})"
            parts.append(f"호출: {where} · 모델 {cfg.effective_model}")
            if not cfg.is_live:
                parts.append("키나 주소가 없어 지금은 호출할 수 없습니다")
        model = self.selected_model()
        if model and "${" in model:
            parts.append("모델이 환경변수로 정해집니다. 다른 모델을 고르면 이 참조를 덮어씁니다")
        elif model and self._listing is not None and self._listing.live and model not in self._listing.models:
            parts.append("서버 목록에 없는 이름입니다. 저장은 되지만 [연결 확인]으로 응답하는지 보세요")
        self.hint_label.set_text(" · ".join(parts))
        self.hint_label.set_visibility(bool(parts))

    @staticmethod
    def _set_tone(label: ui.label, tone: str) -> None:
        for cls in _TONE_CLASS.values():
            label.classes(remove=cls)
        label.classes(add=_TONE_CLASS.get(tone, _TONE_CLASS["idle"]))
