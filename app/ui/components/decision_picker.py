"""System 1 결정 LLM(Jev · Laya) 선택기 — 백엔드 · 모델 · 키 · 주소를 선택합니다.

System 2의 `ModelPicker`와 동일한 원칙을 따릅니다(ADR-060).

- 백엔드: **✎ 백엔드 직접 입력**(항상 최상단) · Jev · Laya. 직접 입력한 백엔드는 Jev와 동일한 HTTP 규약
  (`<주소>/v1/systemone`)으로 호출하므로 엔드포인트 주소가 필수입니다(ADR-062).
- 모델: **✎ 모델 직접 입력**(항상 최상단) · 기본값(비워 둠) · 결정 서버의 실시간 목록(`/v1/models`).
- 키: `.env`의 환경 변수 이름만 표시하고 `${JEV_API_KEY}`와 같은 참조 형태로 기록하며, 실제 키 값은 화면에 노출하지 않습니다.
  이미 평문으로 기록된 기존 키는 화면에 표시하지 않은 채 그대로 유지할 수 있습니다.
- 주소 및 Laya 로컬 모델 경로는 문자열 입력란으로 제공하며(`${변수}` 참조 가능), 실제 호출에 적용될 값을 하단에 안내합니다.
- 창을 열어 둔 상태에서 `.env`에 키를 추가한 경우 `.env 다시 읽기`로 후보 목록을 갱신할 수 있습니다(`ModelPicker`와 동일하게
  `set_env_reloader`가 연결된 경우에만 버튼이 표시되며 `rescan_env`로 목록을 재구성합니다).

`result()`는 변경된 항목만 반환하므로, 창을 열고 변경 없이 저장하면 `${DECISION_MODEL}` 같은 기존 참조가 그대로 보존됩니다.

모델 줄·목록 불러오기·`.env 다시 읽기`·연결 확인의 공통 동작은 `model_choice.ListedModelPicker` 에 있습니다.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Dict, List, Mapping, Optional

from nicegui import ui

from app.agents.models.catalog import (
    LOCAL,
    NO_KEY,
    ModelListing,
    decision_default_key_vars,
    decision_key_vars,
    env_ref_name,
    list_decision_models,
)
from app.agents.models.status import ModelTarget
from app.config import (
    DECISION_BACKENDS,
    DecisionLLMConfig,
    LLMConfig,
    check_decision_backend,
    decision_env_prefix,
    resolve_env_vars,
)
from app.config.schema.llm import is_blank
from app.common.errors import UserInputError
from app.ui.components.model_choice import CUSTOM_MODEL, CUSTOM_MODEL_LABEL, ListedModelPicker, Lister, Prober

logger = logging.getLogger(__name__)

CUSTOM_BACKEND = "__custom_backend__"
DEFAULT_MODEL = "__default_model__"
KEY_DEFAULT = "__default_key__"
KEY_PLAIN = "__plain_key__"
KEY_CUSTOM = "__custom_key__"
CUSTOM_BACKEND_LABEL = "✎ 백엔드 직접 입력"
CUSTOM_KEY_LABEL = "✎ 변수 이름 직접 입력"

BACKENDS = {
    "jev": "Jev (TypeSafe AI · 호스팅 API)",
    "laya": "Laya (Convai · 오픈웨이트 로컬/HTTP)",
}

_VAR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass
class DecisionChoice:
    """conf.json의 `decision_llm`에 기록할 변경 결과. `fields`의 빈 문자열은 필드 삭제, 생략된 항목은 기존 값 유지를 뜻합니다."""

    backend: str
    fields: Dict[str, str] = field(default_factory=dict)
    clear_api_key: bool = False


def _raw_text(raw: Mapping[str, Any], *names: str) -> str:
    for name in names:
        value = raw.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


class DecisionPicker(ListedModelPicker):
    """결정 LLM 선택기 컴포넌트. 생성 시 현재 컨텍스트 슬롯에 즉시 렌더링됩니다."""

    DEFAULT_VALUE = DEFAULT_MODEL
    FALLBACK_TO_DEFAULT = True
    LIST_TASK_NAME = "decision-picker-list"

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
        super().__init__(prober=prober)
        self._env: Mapping[str, str] = os.environ if environ is None else environ
        self._global = global_dl
        self._lister: Lister = lister or (lambda cfg, force=False: list_decision_models(cfg, force=force))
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
            self.init_key = self._raw_key  # `${VAR}` 참조 (기본값 구문도 원본 그대로 유지)
        self._pinned = self.init_model if self.init_model and "${" not in self.init_model else ""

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
                    "Jev와 동일한 HTTP 규약(<주소>/v1/systemone)을 따르는 결정 서버입니다. "
                    ".env에서 <이름>_API_KEY · <이름>_API_BASE · <이름>_MODEL을 조회합니다"
                )
                self.refresh_button = ui.button(
                    icon="refresh", on_click=lambda: self._reload(force=True),
                ).props("flat dense round size=sm color=grey-5")
                self.refresh_button.tooltip("서버에서 모델 목록을 다시 불러옵니다")

            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.key_select = ui.select(
                    {}, label="API 키", on_change=lambda _: self._on_key_change(),
                ).props("outlined dense dark options-dense").classes("flex-grow min-w-0 text-xs")
                self.key_input = ui.input(
                    "API 키 환경변수 이름", placeholder="예: MY_JEV_KEY (키 값이 아니라 .env의 변수 이름)",
                ).props("outlined dense dark").classes("w-56 text-xs")
                self.key_input.on("blur", lambda _: self._reload(force=False))
                self.key_input.tooltip("conf.json에는 ${변수} 참조로 저장됩니다. 실제 API 키 값은 .env에 설정하세요")
                self._build_env_button(".env를 다시 읽어 새로 추가한 키를 후보 목록에 반영합니다 (conf.json도 함께 갱신)")

            with ui.row().classes("w-full gap-2 flex-wrap"):
                self.base_input = ui.input(
                    "결정 API URL (선택)", placeholder="비워 두면 .env 또는 백엔드 기본 주소 사용 · ${MY_API_BASE} 가능",
                ).props("outlined dense dark").classes("flex-grow min-w-[220px] text-xs")
                self.base_input.on("blur", lambda _: self._on_address_change())
                self.base_input.on("keydown.enter", lambda _: self._on_address_change())
                self.path_input = ui.input(
                    "Laya 로컬 모델 경로 (선택)", placeholder="비워 두면 .env의 LAYA_MODEL_PATH 사용",
                ).props("outlined dense dark").classes("flex-grow min-w-[180px] text-xs")
                self.path_input.on("blur", lambda _: self._refresh_hint())

            self._build_model_row(
                label="결정 모델", input_label="결정 모델 (직접 입력)",
                placeholder="예: jev-1.13.0 · laya-latest · ${DECISION_MODEL}", back_color="cyan-3",
            )
            self.model_input.on("blur", lambda _: self._refresh_hint())
            self._build_status_rows(probe_tooltip="선택한 백엔드·키·모델로 테스트 판정 질문 1건을 전송해 응답을 확인합니다")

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
        """선택한 백엔드 이름을 반환합니다. 직접 입력란이 비어 있거나 형식이 올바르지 않으면 빈 문자열을 반환합니다."""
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

    def selected_key_ref(self) -> Optional[str]:
        """저장할 키 참조를 반환합니다. None은 conf.json 미기록(기본 키 사용), `KEY_PLAIN`은 기존 평문 키 유지를 뜻합니다."""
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

    def _resolve_typed(self, typed: str) -> str:
        return self._resolve(typed)

    def effective_config(self) -> DecisionLLMConfig:
        """현재 선택한 값으로 실제 호출에 적용될 설정(전역 결정 LLM 설정 상속 및 환경 변수 치환 완료)을 반환합니다."""
        data: Dict[str, Any] = {
            k: v for k, v in self._global.model_dump(include={"model", "api_base", "api_key", "model_path", "timeout"}).items()
            if not is_blank(v)
        }
        backend = self.backend
        if not backend:  # 빈 값으로 전달하면 스키마에서 기본값 'jev'로 대체되므로 사전에 차단합니다
            raise UserInputError("결정 모델 백엔드 이름이 비어 있거나 사용할 수 없는 형식입니다.")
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
        """변경된 항목만 담아 반환하며, 유효하지 않은 입력이면 화면 표시용 `UserInputError`를 발생시킵니다."""
        if self.backend_select.value == CUSTOM_BACKEND:
            typed = (self.backend_input.value or "").strip()
            if not typed:
                raise UserInputError("결정 모델 백엔드 이름을 입력하거나 목록에서 선택해 주세요.")
            try:
                check_decision_backend(typed)
            except ValueError as exc:  # 스키마 검증기와 같은 함수라 ValueError 를 올립니다
                raise UserInputError(str(exc)) from exc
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
                raise UserInputError("API 키 환경변수 이름을 입력하거나 다른 키를 선택해 주세요.")
            if not name or not _VAR_NAME.match(name):
                raise UserInputError("API 키 입력란에는 실제 키 값이 아니라 .env의 변수 이름(예: MY_JEV_KEY)을 입력해야 합니다.")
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
            self._refresh_visibility()  # 백엔드 이름을 입력하고 포커스를 벗어날 때 목록을 조회합니다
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

    def _default_model_name(self) -> str:
        data = {
            k: v for k, v in self._global.model_dump(include={"model"}).items() if not is_blank(v)
        }
        data["backend"] = self.backend or "jev"
        return DecisionLLMConfig.model_validate(data).effective_model

    def _model_options(self) -> Dict[str, str]:
        options: Dict[str, str] = {
            CUSTOM_MODEL: CUSTOM_MODEL_LABEL,
            DEFAULT_MODEL: f"기본값 (현재: {self._default_model_name() or '서버 지정'})",
        }
        models = self._listing.models if self._listing is not None else ()
        if self._pinned and self._pinned not in models and self.backend == self.init_backend:
            options[self._pinned] = f"{self._pinned} (현재 설정값)"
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
            default_label = f"기본 — .env {' · '.join(default_vars)} ({'설정됨' if has else '비어 있음'})"
        options: Dict[str, str] = {KEY_DEFAULT: default_label}
        if self.plain_key:
            options[KEY_PLAIN] = "conf.json에 저장된 평문 키 유지 (화면에 표시되지 않음 · .env로 이전 권장)"
        if self._raw_key and not self.plain_key:
            name = env_ref_name(self._raw_key)
            empty = name is not None and is_blank(self._env.get(name)) and not self._resolve(self._raw_key)
            options[self._raw_key] = f"{name or self._raw_key}{' (값 없음)' if empty else ''} · 현재 설정값"
        for name in decision_key_vars(self._env, backend):
            options.setdefault(f"${{{name}}}", name)
        options[KEY_CUSTOM] = CUSTOM_KEY_LABEL
        return options

    def rescan_env(self, llm: LLMConfig) -> None:
        """재로드된 `.env` 및 전역 설정을 반영해 키 후보 목록을 갱신합니다. 이미 선택한 키 변수는 값이 삭제되어도 유지합니다."""
        if self.key_select.is_deleted:
            return
        self._global = llm.decision_llm
        current = self.key_select.value or KEY_DEFAULT
        options = self._key_options()
        if current not in options:
            # 선택된 변수가 .env에서 삭제되었더라도 저장 시 임의로 기본 키로 바뀌지 않도록 항목을 유지합니다.
            options[current] = f"{env_ref_name(current) or current} (값 없음)"
        self._syncing = True
        try:
            self.key_select.set_options(options, value=current)
        finally:
            self._syncing = False
        self.probe_label.set_text("")
        self._refresh_visibility()
        self._reload(force=True)

    def _list_request(self, force: bool) -> Optional[Awaitable[ModelListing]]:
        try:
            cfg = self.effective_config()
        except Exception as exc:  # noqa: BLE001 - 잘못된 주소 등이 입력된 경우 목록 조회를 생략합니다
            self.listing_label.set_text(f"설정을 읽지 못해 모델 목록을 조회하지 않았습니다 ({type(exc).__name__})")
            self._set_tone(self.listing_label, "warn")
            return None
        return self._lister(cfg, force=force)

    def _listing_tail(self, listing: ModelListing) -> str:
        if listing.state == LOCAL and self.backend != "laya":
            return " · 주소가 없어 목록을 조회하지 않았습니다. 결정 API URL을 입력하세요"
        if listing.state == LOCAL:
            return " · 모델은 경로로 결정됩니다. 모델명 지정이 필요하면 ✎ 모델 직접 입력"
        if listing.state == NO_KEY:
            return " · API 키를 선택하면 서버 목록을 불러옵니다"
        if not listing.models:
            return " · 선택 가능한 목록이 없습니다 — ✎ 모델 직접 입력"
        return f" · {len(listing.models)}개"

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
        await self._run_probe(target, f"{target.model}에 판정 질문을 전송하는 중…")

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
            parts.append("백엔드 이름은 영문 소문자로 시작해 영문·숫자·_·-로 입력하세요 (예: my-judge)")
        elif backend not in DECISION_BACKENDS:
            prefix = decision_env_prefix(backend)
            parts.append(
                f"직접 입력한 백엔드는 Jev와 동일한 HTTP 규약(<주소>/v1/systemone)으로 호출합니다. "
                f"결정 API URL 또는 .env의 {prefix}_API_BASE가 필요하며, 키는 .env의 {prefix}_API_KEY를 참조합니다"
            )
        try:
            cfg = self.effective_config()
        except Exception as exc:  # noqa: BLE001
            parts.append(f"설정을 읽지 못했습니다 ({type(exc).__name__})")
        else:
            where = cfg.effective_api_base or f"로컬 laya 패키지 ({cfg.effective_model_path or '기본 경로'})"
            parts.append(f"호출 대상: {where} · 모델 {cfg.effective_model or '(서버 지정)'}")
            if not cfg.is_live:
                parts.append("키 또는 주소가 없어 현재 호출할 수 없습니다")
        model = self.selected_model()
        if model and "${" in model:
            parts.append("모델이 환경변수로 지정되어 있습니다. 다른 모델을 선택하면 이 참조를 덮어씁니다")
        elif model and self._listing is not None and self._listing.live and model not in self._listing.models:
            parts.append("서버 목록에 없는 모델 이름입니다. 저장은 가능하지만 [연결 확인]으로 응답 여부를 점검하세요")
        self.hint_label.set_text(" · ".join(parts))
        self.hint_label.set_visibility(bool(parts))
