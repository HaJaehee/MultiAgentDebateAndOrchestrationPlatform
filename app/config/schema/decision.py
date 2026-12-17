"""`decision_llm` 섹션 (`llm.decision_llm`, `agents.<키>.decision_llm`): System 1 결정 LLM 과 그 백엔드 규칙 (ADR-060·062)."""

import importlib.util
import os
import re
import sys
from typing import Any, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


# 기본 내장 결정 LLM 백엔드 목록. 목록 외의 백엔드 이름도 지정할 수 있으며, 해당 백엔드는 Jev와 동일한
# HTTP 규약(`<주소>/v1/systemone`)으로 호출합니다(ADR-062).
DECISION_BACKENDS = ("jev", "laya")
# 사용자 정의 백엔드 이름 규칙. 환경 변수 접두어(`MY-JUDGE` → `MY_JUDGE_API_KEY`)로도 사용되므로 영문·숫자·`_`·`-`만 허용합니다.
DECISION_BACKEND_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
DEFAULT_JEV_MODEL = "jev-latest"
DEFAULT_LAYA_MODEL = "laya-latest"
DEFAULT_JEV_API_BASE = "https://api.typesafe.ai/v1"
DEFAULT_DECISION_THRESHOLD = 0.5
DEFAULT_DECISION_TIMEOUT = 15.0


def _first_env(*names: str) -> Optional[str]:
    """전달된 환경 변수 이름 중 값이 설정된 첫 번째 값을 반환합니다."""
    for name in names:
        raw = os.environ.get(name)
        if raw is not None and raw.strip():
            return raw.strip()
    return None


def decision_env_prefix(backend: str) -> str:
    """결정 LLM 백엔드의 환경 변수 접두어를 반환합니다 (`jev` → `JEV`, `my-judge` → `MY_JUDGE`)."""
    return backend.strip().upper().replace("-", "_")


def check_decision_backend(value: str) -> str:
    """백엔드 이름을 소문자로 정규화하고 유효성을 검증합니다. 유효하지 않으면 화면 표시용 `ValueError`를 발생시킵니다."""
    backend = value.strip().lower()
    if not DECISION_BACKEND_NAME.match(backend):
        raise ValueError(
            f"'{value}'은(는) 결정 LLM 백엔드 이름으로 사용할 수 없습니다. "
            "영문 소문자로 시작하고 영문·숫자·_·-만 사용하여 32자 이하로 입력하세요 (예: jev, laya, my-judge)."
        )
    if backend.startswith("mado"):
        # 접두어가 `MADO_`가 되면 원격 접속 토큰 등 MADO 내부 비밀값이 결정 서버의 API 키로 전송될 수 있습니다.
        raise ValueError("'mado'로 시작하는 이름은 결정 LLM 백엔드로 사용할 수 없습니다.")
    return backend


class DecisionLLMConfig(BaseModel):
    """System 1 결정 LLM 설정 (`llm.decision_llm` 및 `agents.<key>.decision_llm`).

    기본값은 비활성화(`enabled: false`)되어 기존 생성형 LLM(System 2)을 사용합니다.
    활성화하면 Jev(TypeSafe AI), Laya(Convai Innovations) 또는 호환 서버의 `/v1/systemone` 단일 패스
    확률·선택지·점수 판정 모델을 사용합니다.

    API 키는 `.env`(`JEV_API_KEY`, `LAYA_API_KEY`, `<접두어>_API_KEY`, `DECISION_API_KEY`)에서 기본으로 읽으며,
    `conf.json`에 `api_key`가 지정된 경우 오버라이드로 우선 적용합니다.
    """

    model_config = ConfigDict(populate_by_name=True)

    enabled: bool = Field(default=False, description="Enable System 1 Decision LLM (Jev or Laya)")
    backend: str = Field(
        default="jev",
        description="Decision LLM engine ('jev' | 'laya' | any name served over the same /v1/systemone HTTP API)",
    )
    model: Optional[str] = Field(
        default=None, description="Decision LLM model identifier (e.g. 'jev-latest', 'laya-latest')"
    )
    api_base: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("api_base", "api_url", "base_url"),
        description="Decision LLM HTTP API base URL",
    )
    api_key: Optional[str] = Field(
        default=None,
        description="Optional API key override in conf.json (defaults to .env JEV_API_KEY / LAYA_API_KEY / DECISION_API_KEY)",
    )
    model_path: Optional[str] = Field(
        default=None,
        description="Local weight or HuggingFace repo path for in-process Laya Router",
    )
    threshold: float = Field(
        default=DEFAULT_DECISION_THRESHOLD,
        ge=0.0,
        le=1.0,
        description="Probability threshold for noul binary judgements",
    )
    timeout: float = Field(
        default=DEFAULT_DECISION_TIMEOUT,
        gt=0.0,
        description="HTTP request timeout in seconds for Decision LLM calls",
    )

    @field_validator("backend", mode="before")
    @classmethod
    def _normalize_backend(cls, v: Any) -> Any:
        if v is None or (isinstance(v, str) and not v.strip()):
            return (_first_env("DECISION_BACKEND") or "jev").lower()
        if isinstance(v, str):
            return check_decision_backend(v)
        return v

    @field_validator("model", "api_base", "api_key", "model_path", mode="before")
    @classmethod
    def _blank_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("api_base")
    @classmethod
    def _strip_trailing_slash(cls, v: Optional[str]) -> Optional[str]:
        return v.rstrip("/") if isinstance(v, str) else v

    @property
    def is_builtin_backend(self) -> bool:
        """기본 내장 백엔드(Jev·Laya)인지 여부. False이면 엔드포인트 주소가 필수인 사용자 정의 HTTP 백엔드입니다."""
        return self.backend in DECISION_BACKENDS

    @property
    def env_prefix(self) -> str:
        """현재 백엔드의 환경 변수 접두어 (`JEV`, `LAYA`, `MY_JUDGE` 등)."""
        return decision_env_prefix(self.backend)

    @property
    def env_api_key(self) -> Optional[str]:
        """`.env`(`os.environ`)에 설정된 결정 LLM 기본 API 키 (`<접두어>_API_KEY` → `DECISION_API_KEY`)."""
        return _first_env(f"{self.env_prefix}_API_KEY", "DECISION_API_KEY")

    @property
    def has_conf_api_key(self) -> bool:
        """`conf.json`에서 API 키를 명시적으로 오버라이드했는지 여부."""
        return bool(self.api_key and self.api_key.strip())

    @property
    def has_env_api_key(self) -> bool:
        """`.env`에 현재 백엔드의 API 키가 설정되어 있는지 여부."""
        return bool(self.env_api_key)

    @property
    def effective_api_key(self) -> Optional[str]:
        """실제 호출에 사용할 API 키 (`conf.json` 오버라이드 우선, 없으면 `.env` 기본 키)."""
        if self.api_key and self.api_key.strip():
            return self.api_key.strip()
        return self.env_api_key

    @property
    def explicit_api_base(self) -> Optional[str]:
        """`conf.json` 또는 `.env`에 명시적으로 지정된 엔드포인트 URL."""
        if self.api_base and self.api_base.strip():
            return self.api_base.strip().rstrip("/")
        env_url = _first_env(f"{self.env_prefix}_API_BASE", "DECISION_API_BASE")
        return env_url.rstrip("/") if env_url else None

    @property
    def effective_api_base(self) -> Optional[str]:
        """실제 호출에 사용할 HTTP 엔드포인트 URL (Laya 로컬 파이썬 모드이면 None)."""
        if self.explicit_api_base:
            return self.explicit_api_base
        if self.backend == "jev":
            return DEFAULT_JEV_API_BASE
        return None

    @property
    def effective_model(self) -> str:
        """실제 호출에 사용할 결정 LLM 모델 이름."""
        if self.model and self.model.strip():
            return self.model.strip()
        env_model = _first_env(f"{self.env_prefix}_MODEL", "DECISION_MODEL")
        if env_model:
            return env_model
        if self.backend == "jev":
            return DEFAULT_JEV_MODEL
        if self.backend == "laya":
            return DEFAULT_LAYA_MODEL
        return ""  # 사용자 정의 백엔드는 모델을 지정하지 않으면 서버 기본 모델을 따릅니다

    @property
    def label(self) -> str:
        """화면 및 로그에 표시할 `백엔드/모델` 문자열. 서버가 모델을 결정하는 경우 백엔드 이름만 반환합니다."""
        model = self.effective_model
        return f"{self.backend}/{model}" if model else self.backend

    @property
    def effective_model_path(self) -> Optional[str]:
        """Laya 인프로세스 실행 시 사용할 로컬 가중치 또는 HuggingFace 경로."""
        if self.model_path and self.model_path.strip():
            return self.model_path.strip()
        return _first_env("LAYA_MODEL_PATH")

    @property
    def is_live(self) -> bool:
        """결정 LLM 호출에 필요한 연결 정보(키·URL·로컬 패키지)가 준비되어 있는지 여부."""
        if self.backend == "jev":
            return bool(self.effective_api_key or self.explicit_api_base)
        if self.backend != "laya":
            return bool(self.explicit_api_base)  # 사용자 정의 백엔드는 기본 엔드포인트 주소가 없습니다
        if self.effective_api_base or self.effective_model_path or self.effective_api_key:
            return True
        return "laya" in sys.modules or importlib.util.find_spec("laya") is not None

    @property
    def endpoint_label(self) -> str:
        """UI 툴팁 및 로그용 결정 LLM 엔드포인트 설명."""
        if self.effective_api_base:
            return self.effective_api_base if self.is_live else "no endpoint configured"
        if self.backend == "laya" and self.is_live:
            return f"local laya ({self.effective_model_path or 'default'})"
        return "no endpoint configured"
