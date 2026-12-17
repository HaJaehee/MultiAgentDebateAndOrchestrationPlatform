"""모델 카탈로그 — `.env`와 설정에서 사용 가능한 연결을 탐색하고, 연결별 선택 가능한 모델 목록을 조회합니다.

기존에는 모델 입력란에 `gemini/gemini-3.8-flash` 같은 LiteLLM 식별자를 직접 입력하고 `.env`의 환경 변수
이름도 외워서 지정해야 했으나, 이 모듈이 연결 후보와 모델 목록을 자동으로 구성해 화면에 제공합니다.

## 연결 종류

- **전역 기본 연결** — `llm` 블록에 정의된 연결입니다. 선택 시 에이전트 블록에 별도 값을 기록하지 않아 전역 설정을 상속합니다.
- **Provider 키** — `.env`(환경 변수)에 `GEMINI_API_KEY` 등이 설정되어 있으면 해당 Provider를 후보로 표시하며,
  선택 시 `api_key`에 **실제 키 값이 아니라 `${GEMINI_API_KEY}` 참조**를 기록합니다.
- **OpenAI 호환 서버** — 기존 에이전트에 설정된 `api_base`와 환경 변수의 `*_API_BASE`입니다(vLLM, Ollama,
  사내 게이트웨이 등). 원본 표기(`${CODER_API_BASE}` 등)를 그대로 보존합니다.
  로컬 서버를 여러 개 두려면 `.env`에 이름마다 `<이름>_API_BASE`(필수)·`<이름>_API_KEY`·`<이름>_PROVIDER`(선택)를
  적습니다. 이름(`OLLAMA`, `VLLM_GPU2` 등)은 화면 항목 앞에 표시되며, 같은 주소는 하나로 합칩니다.
  Provider가 `ollama`·`ollama_chat`이면 모델 목록을 Ollama 자체 API(`/api/tags`)에서 읽습니다.

API 키 평문은 이 모듈 외부로 노출되지 않습니다. `ModelConnection.api_key`는 서버 측 모델 목록 조회에만 쓰이며
화면에는 변수 이름만 표시합니다. 평문으로 기록된 기존 키는 참조 형태가 아니므로 다른 에이전트로 복사하지 않습니다.

## 모델 목록

1. 서버 실시간 목록 (`/models`) — API 키 유효성도 함께 확인되며 토큰을 소비하지 않습니다.
2. LiteLLM 내장 목록 (`mode == "chat"` 한정) — Provider 서버에 연결할 수 없을 때 대체용으로 사용합니다. 최신 모델이
   누락되어 있을 수 있으며(2026-12 기준 `gemini/gemini-3.8-flash` 미포함), 별도 주소가 있는 자체 서버 연결에는 사용하지 않습니다.
3. 직접 입력 — UI에서 항상 별도 선택지로 제공합니다. 폐쇄망 등에서는 목록에 없는 신규 모델이 수시로 추가될 수 있기 때문입니다.

조회 결과는 `CACHE_SECONDS` 동안 캐시하며, 조회 실패 시 예외를 발생시키지 않고 `ModelListing.state`로 상태를 반환합니다.

## System 1 결정 LLM (Jev · Laya)

LiteLLM 연결이 아닌 `/v1/systemone` 전용 API를 사용하므로 별도로 조회합니다. `list_decision_models`는 동일 서버의
`/v1/models`(Jev: `{"models": [{"name": ...}]}`, OpenAI 호환: `{"data": [{"id": ...}]}`)를 읽으며, 내장 폴백 목록은
없습니다. 키 후보는 `decision_key_vars`가 `.env`의 변수 이름으로만 반환합니다.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlparse

import httpx

from app.agents.llm.decision import build_systemone_urls
from app.config import DEFAULT_JEV_API_BASE, DecisionLLMConfig, LLMConfig, decision_env_prefix, resolve_env_vars
from app.config.schema.llm import is_blank

logger = logging.getLogger(__name__)

LIST_TIMEOUT_SECONDS = 5.0
CACHE_SECONDS = 600.0

# 연결 종류
INHERIT = "inherit"
PROVIDER = "provider"
SERVER = "server"
CUSTOM = "custom"

INHERIT_ID = "inherit"
CUSTOM_ID = "custom"

# 목록 상태
LIVE = "live"
CATALOG = "catalog"
AUTH = "auth"
UNREACHABLE = "unreachable"
FAILED = "failed"
NO_KEY = "no_key"
LOCAL = "local"

LISTING_INFO: Dict[str, Tuple[str, str]] = {
    LIVE: ("서버 실시간 목록", "good"),
    CATALOG: ("내장 목록", "idle"),
    AUTH: ("인증 실패", "bad"),
    UNREACHABLE: ("서버 연결 실패", "warn"),
    FAILED: ("목록 조회 실패", "warn"),
    NO_KEY: ("키 없음", "idle"),
    LOCAL: ("로컬 laya 패키지 · 목록 없음", "idle"),
}

_ENV_REF = re.compile(r"^\$\{([A-Za-z0-9_]+)(?::-.*)?\}$")
_API_BASE_VAR = re.compile(r"^([A-Z0-9_]+)_API_BASE$")
# System 2 연결 후보에서 제외할 주소 변수: 전역 연결(별도 표시)과 System 1 결정 LLM 전용 서버(채팅 API 아님).
_NOT_CHAT_BASE_VARS = frozenset({"LLM_API_BASE", "JEV_API_BASE", "LAYA_API_BASE", "DECISION_API_BASE"})
# 모델 목록을 OpenAI 호환 `/models`가 아니라 Ollama 자체 API(`/api/tags`)로 읽는 Provider.
OLLAMA_PROVIDERS = frozenset({"ollama", "ollama_chat"})


@dataclass(frozen=True)
class ProviderSpec:
    """`.env` 키 변수로 식별할 수 있는 주요 Provider 명세. `style`은 모델 목록 API 호출 방식입니다."""

    provider: str
    label: str
    key_vars: Tuple[str, ...]
    list_base: Optional[str]
    style: str = "openai"  # openai · anthropic · gemini · none
    # LiteLLM 내장 목록의 `litellm_provider`가 접두사와 다를 때 지정합니다 (예: Cohere 대화 모델은 `cohere_chat`).
    catalog: Optional[str] = None


# 주요 상용 Provider 목록. `.env`에 키가 없어도 연결 후보에 항상 표시됩니다 (키 없음 표시 · 내장 모델 목록 제공).
# 키 변수 이름과 기본 주소는 LiteLLM 규격과 일치해야 하며, 첫 번째 변수가 저장 시 기록할 `${변수}` 참조가 됩니다.
PROVIDERS: Tuple[ProviderSpec, ...] = (
    ProviderSpec("openai", "OpenAI (ChatGPT · GPT)", ("OPENAI_API_KEY",), "https://api.openai.com/v1"),
    ProviderSpec("anthropic", "Anthropic (Claude)", ("ANTHROPIC_API_KEY",), "https://api.anthropic.com/v1",
                 "anthropic"),
    ProviderSpec("gemini", "Google Gemini", ("GEMINI_API_KEY",),
                 "https://generativelanguage.googleapis.com/v1beta", "gemini"),
    ProviderSpec("deepseek", "DeepSeek", ("DEEPSEEK_API_KEY",), "https://api.deepseek.com"),
    ProviderSpec("xai", "xAI (Grok)", ("XAI_API_KEY",), "https://api.x.ai/v1"),
    ProviderSpec("mistral", "Mistral", ("MISTRAL_API_KEY",), "https://api.mistral.ai/v1"),
    ProviderSpec("moonshot", "Moonshot (Kimi)", ("MOONSHOT_API_KEY",), "https://api.moonshot.ai/v1"),
    ProviderSpec("dashscope", "Alibaba DashScope (Qwen)", ("DASHSCOPE_API_KEY",),
                 "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    ProviderSpec("zai", "Z.ai (GLM)", ("ZAI_API_KEY",), "https://api.z.ai/api/paas/v4"),
    ProviderSpec("groq", "Groq", ("GROQ_API_KEY",), "https://api.groq.com/openai/v1"),
    ProviderSpec("openrouter", "OpenRouter", ("OPENROUTER_API_KEY",), "https://openrouter.ai/api/v1"),
    ProviderSpec("together_ai", "Together AI", ("TOGETHERAI_API_KEY", "TOGETHER_API_KEY"),
                 "https://api.together.xyz/v1"),
    ProviderSpec("fireworks_ai", "Fireworks AI", ("FIREWORKS_AI_API_KEY", "FIREWORKS_API_KEY"),
                 "https://api.fireworks.ai/inference/v1"),
    ProviderSpec("cohere", "Cohere", ("COHERE_API_KEY",), None, "none", catalog="cohere_chat"),
    ProviderSpec("perplexity", "Perplexity", ("PERPLEXITYAI_API_KEY", "PERPLEXITY_API_KEY"), None, "none"),
)
_BY_PROVIDER: Dict[str, ProviderSpec] = {spec.provider: spec for spec in PROVIDERS}


@dataclass(frozen=True)
class ModelConnection:
    """선택 가능한 단일 모델 연결 정보.

    `*_ref`는 conf.json에 그대로 기록할 원본 문자열이며, `api_base`·`api_key`는 환경 변수가 치환된 실제 값입니다
    (서버 측 모델 목록 조회와 연결 확인에만 사용됩니다).
    """

    id: str
    kind: str
    label: str
    model_prefix: str
    key_ref: str = ""
    base_ref: str = ""
    provider_ref: str = ""
    api_base: Optional[str] = None
    api_key: Optional[str] = field(default=None, repr=False)
    provider: Optional[str] = None
    # 전역 연결 선택 시 상속되는 기본 모델명 (치환된 값).
    inherited_model: str = ""
    note: str = ""

    @property
    def has_key(self) -> bool:
        return not is_blank(self.api_key)

    def fields(self, model: str) -> Dict[str, str]:
        """이 연결과 모델을 선택했을 때 에이전트 설정에 기록할 필드 사전을 반환합니다. 빈 문자열은 필드 제거(상속)를 뜻합니다."""
        return {
            "model": (model or "").strip(),
            "api_base": self.base_ref,
            "api_key": self.key_ref,
            "provider": self.provider_ref,
        }


@dataclass(frozen=True)
class ModelListing:
    """단일 연결의 모델 목록 조회 결과 및 출처."""

    state: str
    models: Tuple[str, ...]
    detail: str = ""
    fetched_at: float = 0.0

    @property
    def live(self) -> bool:
        return self.state == LIVE

    @property
    def label(self) -> str:
        return LISTING_INFO.get(self.state, (self.state, "idle"))[0]

    @property
    def tone(self) -> str:
        return LISTING_INFO.get(self.state, (self.state, "idle"))[1]


# ---------------------------------------------------------------- 연결 찾기


def env_ref_name(raw: Any) -> Optional[str]:
    """단일 `${VAR}` 또는 `${VAR:-기본값}` 참조이면 외부 변수 이름을 반환하고, 아니면 None을 반환합니다."""
    if not isinstance(raw, str):
        return None
    match = _ENV_REF.match(raw.strip())
    return match.group(1) if match else None


def _is_reference(raw: Any) -> bool:
    return isinstance(raw, str) and "${" in raw


def _resolved(raw: Any, environ: Mapping[str, str]) -> str:
    if not isinstance(raw, str):
        return ""
    return str(resolve_env_vars(raw, environ)).strip()


def model_prefix(model: Optional[str], provider: Optional[str] = None) -> str:
    """LiteLLM 모델명 앞에 붙일 Provider 접두사를 결정합니다(명시된 `provider` → 모델명의 접두사 → `openai` 순)."""
    if not is_blank(provider):
        return str(provider).strip()
    text = (model or "").strip()
    if "/" in text:
        return text.split("/", 1)[0]
    return "openai"


def host_label(url: str) -> str:
    parsed = urlparse(url if "://" in url else f"http://{url}")
    return parsed.netloc or url


def _connection_id(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()[:12]


def _decision_base_vars(llm: LLMConfig, raw_agents: Mapping[str, Any]) -> set:
    """설정에 사용된 System 1 백엔드들의 주소 환경 변수(`MY_JUDGE_API_BASE` 등)를 수집하여 System 2 연결 후보에서 제외합니다."""
    backends = {llm.decision_llm.backend}
    for raw in raw_agents.values():
        dl = raw.get("decision_llm") if isinstance(raw, Mapping) else None
        name = dl.get("backend") if isinstance(dl, Mapping) else None
        if isinstance(name, str) and name.strip() and "${" not in name:
            backends.add(name.strip().lower())
    return {f"{decision_env_prefix(b)}_API_BASE" for b in backends}


def _server_refs(prefix: str, env: Mapping[str, str]) -> Tuple[str, str]:
    """`.env`의 `<이름>_API_BASE`와 짝을 이루는 `<이름>_API_KEY`·`<이름>_PROVIDER` 참조를 반환합니다(값이 비어 있으면 "")."""
    key_var, provider_var = f"{prefix}_API_KEY", f"{prefix}_PROVIDER"
    return (
        f"${{{key_var}}}" if not is_blank(env.get(key_var)) else "",
        f"${{{provider_var}}}" if not is_blank(env.get(provider_var)) else "",
    )


def server_name(base_ref: str) -> str:
    """주소가 `${OLLAMA_API_BASE}` 같은 `<이름>_API_BASE` 참조이면 백엔드 이름(`OLLAMA`)을, 아니면 ""를 반환합니다."""
    match = _API_BASE_VAR.match(env_ref_name(base_ref) or "")
    return match.group(1) if match else ""


def server_label(base: str, base_ref: str, key_ref: str, provider: Optional[str]) -> str:
    """자체 서버 연결의 화면 표시 이름. 여러 로컬 서버를 구별할 수 있도록 `.env` 변수에서 얻은 이름을 앞에 붙입니다.

    예: `OLLAMA · OpenAI 호환 서버 · localhost:11434`, `GPU2 · hosted_vllm 서버 · 10.0.0.7:8000 · GPU2_API_KEY`
    """
    kind = f"{provider} 서버" if provider and provider != "openai" else "OpenAI 호환 서버"
    parts = [server_name(base_ref), kind, host_label(base), env_ref_name(key_ref) or ""]
    return " · ".join(p for p in parts if p)


def find_connections(
    llm: LLMConfig,
    raw_agents: Mapping[str, Any],
    environ: Optional[Mapping[str, str]] = None,
) -> List[ModelConnection]:
    """선택 가능한 모델 연결 목록을 구성합니다.

    순서: 전역 기본 연결 → `.env`에 키가 설정된 Provider → 기존 설정의 OpenAI 호환 서버 → 아직 키가 없는 주요 Provider.
    `raw_agents`는 conf.json의 `agents` 원본(환경 변수 치환 전)입니다.
    """
    env: Mapping[str, str] = os.environ if environ is None else environ
    found: List[ModelConnection] = []

    # 1. 전역 기본 연결
    g_model = (llm.model or "").strip()
    g_base = (llm.api_base or "").strip() or None
    g_provider = (llm.provider or "").strip() or None
    g_prefix = model_prefix(g_model, g_provider)
    if g_base:
        where_text = host_label(g_base)
    else:
        spec = _BY_PROVIDER.get(g_prefix)
        where_text = spec.label if spec else g_prefix
    found.append(ModelConnection(
        id=INHERIT_ID, kind=INHERIT, label=f"전역 기본 연결 (llm · {where_text})",
        model_prefix=g_prefix,
        api_base=g_base, api_key=llm.api_key, provider=g_provider, inherited_model=g_model,
    ))

    # 전역 설정에 api_base나 provider가 지정되어 있으면 개별 에이전트에서 비워 둔 필드는 전역 값을 그대로 상속합니다.
    inherit_note = ""
    if g_base:
        inherit_note = (
            f"전역 llm에 주소({host_label(g_base)})가 설정되어 있어 이 에이전트도 해당 주소로 요청합니다. "
            "Provider에 직접 연결하려면 전역 api_base를 비우거나 해당 게이트웨이의 모델을 선택하세요."
        )

    # 2. .env에 키가 있는 Provider (키가 없는 Provider는 4번 순서로 맨 뒤에 배치합니다)
    keyless: List[ModelConnection] = []
    for spec in PROVIDERS:
        var = next((v for v in spec.key_vars if not is_blank(env.get(v))), None)
        if var is not None:
            found.append(ModelConnection(
                id=f"provider:{spec.provider}", kind=PROVIDER, label=f"{spec.label} · {var}",
                model_prefix=spec.provider, key_ref=f"${{{var}}}", api_key=env.get(var),
                provider=spec.provider, note=inherit_note,
            ))
            continue
        var = spec.key_vars[0]
        missing = (
            f".env에 {var}가 없습니다. 저장하면 ${{{var}}} 참조로 기록되지만, .env에 키를 추가하고 "
            "[.env 다시 읽기]를 누르기 전에는 이 에이전트가 응답하지 못합니다. 모델은 내장 목록에서 선택합니다."
        )
        keyless.append(ModelConnection(
            id=f"provider:{spec.provider}", kind=PROVIDER, label=f"{spec.label} · ○ 키 없음 ({var})",
            model_prefix=spec.provider, key_ref=f"${{{var}}}", api_key=None, provider=spec.provider,
            note=" ".join(n for n in (missing, inherit_note) if n),
        ))

    # 3. OpenAI 호환 서버: 에이전트에 지정된 주소 및 환경 변수의 *_API_BASE
    seen_bases = {g_base} if g_base else set()
    candidates: List[Tuple[str, str, str]] = []  # (base_ref, key_ref, provider_ref)
    for entry in raw_agents.values():
        if not isinstance(entry, Mapping):
            continue
        base_ref = next(
            (entry[k] for k in ("api_base", "api_url", "base_url") if isinstance(entry.get(k), str)), "",
        )
        if not base_ref.strip():
            continue
        key_raw = entry.get("api_key")
        key_ref = key_raw.strip() if _is_reference(key_raw) else ""
        provider_raw = entry.get("provider") or entry.get("custom_llm_provider") or ""
        candidates.append((base_ref.strip(), key_ref, str(provider_raw).strip()))
    not_chat = _NOT_CHAT_BASE_VARS | _decision_base_vars(llm, raw_agents)
    for name in sorted(env):
        match = _API_BASE_VAR.match(name)
        if not match or name in not_chat or is_blank(env.get(name)):
            continue
        prefix = match.group(1)
        if prefix == "MADO" or prefix.startswith("MADO_"):  # MADO 자체 설정 변수는 백엔드 이름으로 쓰지 않습니다 (ADR-062와 동일)
            continue
        candidates.append((f"${{{name}}}", *_server_refs(prefix, env)))

    for base_ref, key_ref, provider_ref in candidates:
        base = _resolved(base_ref, env)
        if not base or base in seen_bases:
            continue
        seen_bases.add(base)
        provider = _resolved(provider_ref, env) or None
        found.append(ModelConnection(
            id=f"server:{_connection_id(base)}", kind=SERVER,
            label=server_label(base, base_ref, key_ref, provider),
            model_prefix=model_prefix(None, provider), key_ref=key_ref, base_ref=base_ref,
            provider_ref=provider_ref, api_base=base, api_key=_resolved(key_ref, env) or None,
            provider=provider,
        ))

    # 4. 아직 키가 설정되지 않은 주요 Provider
    found.extend(keyless)
    return found


def custom_connection(
    base_ref: str, key_var: str = "", provider_ref: str = "",
    environ: Optional[Mapping[str, str]] = None,
) -> ModelConnection:
    """화면에서 직접 입력한 백엔드 연결을 생성합니다. API 키는 실제 값이 아니라 변수 이름(`GEMINI_API_KEY`) 또는 `${...}` 참조로 받습니다."""
    env: Mapping[str, str] = os.environ if environ is None else environ
    base_ref = (base_ref or "").strip()
    key_var = (key_var or "").strip()
    provider_ref = (provider_ref or "").strip()
    key_ref = key_var if _is_reference(key_var) else (f"${{{key_var}}}" if key_var else "")
    base = _resolved(base_ref, env) or None
    provider = _resolved(provider_ref, env) or None
    return ModelConnection(
        id=CUSTOM_ID, kind=CUSTOM, label="백엔드 직접 입력",
        model_prefix=model_prefix(None, provider) if base else (provider or "openai"),
        key_ref=key_ref, base_ref=base_ref, provider_ref=provider_ref,
        api_base=base, api_key=_resolved(key_ref, env) or None, provider=provider,
    )


@dataclass(frozen=True)
class CurrentChoice:
    """에이전트에 현재 설정된 값을 연결 및 모델 선택 상태로 해석한 결과.

    `plain_key`는 conf.json에 키가 `${변수}` 참조가 아닌 평문으로 기록되어 있음을 뜻합니다. 평문 키는 화면에
    노출하지 않으며, 사용자가 새 키 변수 이름을 지정하지 않는 한 기존 값을 유지합니다.
    """

    connection_id: str
    model: str  # 원본 모델 문자열 (""이면 전역 모델 상속)
    custom_base: str = ""
    custom_key_var: str = ""
    custom_provider: str = ""
    plain_key: bool = False


def _same_as_global(
    base: str, key: str, provider: str, model: str,
    connections: Sequence[ModelConnection], env: Mapping[str, str],
) -> bool:
    """환경 변수 치환 후의 실제 연결 정보(주소·키 값·Provider·모델)가 전역 기본 연결과 동일한지 판별합니다.

    `conf.example.json`의 `critic`처럼 `${GEMINI_API_KEY}`가 지정되어 있으나 실제 키 값이 전역 `LLM_API_KEY`와 같고
    모델도 `${CRITIC_MODEL:-${LLM_MODEL}}`로 전역 설정을 따르는 경우, 실제 호출 대상은 전역 기본 연결과 동일합니다.
    이를 별도 Provider 연결로 표시하면 개별 오버라이드처럼 보이므로 전역 기본 연결로 매핑합니다.
    키 값 비교는 서버 내부에서만 수행하며 화면으로 전송하지 않습니다.
    """
    glob = next((c for c in connections if c.kind == INHERIT), None)
    if glob is None:
        return False
    if (_resolved(base, env) or None) != (glob.api_base or None):
        return False
    if (_resolved(provider, env) or None) not in (None, glob.provider or None):
        return False
    if key and (_resolved(key, env) or None) != (glob.api_key or None):
        return False
    resolved_model = _resolved(model, env) if model else ""
    return not resolved_model or resolved_model == glob.inherited_model


def current_choice(
    raw_entry: Mapping[str, Any],
    connections: Sequence[ModelConnection],
    environ: Optional[Mapping[str, str]] = None,
) -> CurrentChoice:
    """conf.json의 `agents.<key>` 원본 블록을 대응하는 연결 ID와 모델 선택 상태로 해석합니다.

    설정 로더와 동일하게, 빈 문자열로 치환되는 값(`${ARCHITECT_API_BASE}`가 미설정인 경우 등)은 지정되지 않은
    것(전역 상속)으로 간주합니다. 목록의 어느 연결과도 일치하지 않으면 `백엔드 직접 입력`으로 열어 기존 설정값이
    그대로 표시되게 합니다.
    """
    env: Mapping[str, str] = os.environ if environ is None else environ

    def raw(*names: str) -> str:
        for name in names:
            value = raw_entry.get(name)
            if isinstance(value, str) and value.strip() and _resolved(value, env):
                return value.strip()
        return ""

    model = raw_entry.get("model") if isinstance(raw_entry.get("model"), str) else ""
    model = (model or "").strip()
    base = raw("api_base", "api_url", "base_url")
    key = raw("api_key")
    provider = raw("provider", "custom_llm_provider")

    if not base and not key and not provider:
        # `${ANTHROPIC_API_KEY}`처럼 아직 .env에 키가 없는 Provider를 선택해 저장한 경우, 주소 없이 키 참조만
        # 기록되어 있으면 전역 연결이 아니라 해당 Provider가 선택된 상태로 다시 엽니다.
        pending = env_ref_name(raw_entry.get("api_key"))
        has_base = any(isinstance(raw_entry.get(k), str) and raw_entry.get(k).strip()
                       for k in ("api_base", "api_url", "base_url"))
        # 모델이 `${CODER_MODEL:-…}` 같은 환경 변수 참조이면 conf.example.json 형태의 기본 항목입니다.
        # 런타임에 빈 키 참조는 전역 키를 상속하므로 전역 연결로 표시합니다.
        if pending and not has_base and model and "${" not in model:
            for conn in connections:
                if conn.kind == PROVIDER and env_ref_name(conn.key_ref) == pending:
                    return CurrentChoice(conn.id, model)
        return CurrentChoice(INHERIT_ID, model)
    if _same_as_global(base, key, provider, model, connections, env):
        return CurrentChoice(INHERIT_ID, model)
    key_name = env_ref_name(key)
    for conn in connections:
        if conn.kind == PROVIDER and not base and key_name and key_name == env_ref_name(conn.key_ref) \
                and _resolved(provider, env) in ("", conn.provider):
            return CurrentChoice(conn.id, model)
        if conn.kind == SERVER and _resolved(base, env) == conn.api_base and key == conn.key_ref \
                and provider == conn.provider_ref:
            return CurrentChoice(conn.id, model)
    return CurrentChoice(
        CUSTOM_ID, model, custom_base=base, custom_key_var=key if _is_reference(key) else "",
        custom_provider=provider,
        plain_key=bool(key) and not _is_reference(key),
    )


# ---------------------------------------------------------------- 모델 목록


def _litellm() -> Any:
    from app.agents.llm import caller as llm_module

    return llm_module.litellm


def _cost_map() -> Mapping[str, Mapping[str, Any]]:
    try:
        return _litellm().model_cost or {}
    except Exception:  # noqa: BLE001 - 내장 목록을 읽지 못해도 직접 입력으로 선택할 수 있습니다
        return {}


def with_prefix(prefix: str, model_id: str) -> str:
    model_id = model_id.strip()
    if model_id.startswith(f"{prefix}/"):
        return model_id
    return f"{prefix}/{model_id}"


def catalog_models(provider: str) -> Tuple[str, ...]:
    """LiteLLM 내장 목록에서 해당 Provider의 대화용 모델(`mode == "chat"`) 목록을 반환합니다."""
    spec = _BY_PROVIDER.get(provider)
    listed_as = (spec.catalog if spec is not None and spec.catalog else provider)
    names = set()
    for name, info in _cost_map().items():
        if not isinstance(info, Mapping) or info.get("litellm_provider") != listed_as:
            continue
        if info.get("mode") != "chat":
            continue
        names.add(with_prefix(provider, name))
    return tuple(sorted(names))


# 내장 목록에 없는 모델 중 이름 패턴만으로 비대화형 모델임이 분명한 항목(서버 실시간 목록에는 함께 포함됨).
_NOT_CHAT_WORDS = re.compile(
    r"(^|[-_/.])(tts|embed|embedding|embeddings|whisper|dall-e|imagen|veo|lyria|moderation|transcribe|"
    r"image-generation|rerank)([-_/.]|$)",
    re.IGNORECASE,
)


def _is_chat(full_name: str, bare: str) -> bool:
    """비대화형 모델(임베딩·이미지·음성 등)을 제외합니다. 내장 목록에 없는 모델은 이름 패턴으로 판별합니다."""
    costs = _cost_map()
    info = costs.get(full_name) or costs.get(bare)
    if isinstance(info, Mapping) and info.get("mode"):
        return info.get("mode") == "chat"
    return not _NOT_CHAT_WORDS.search(bare)


def _ids_from_reply(style: str, payload: Any) -> List[str]:
    if style == "ollama":
        entries = payload.get("models") if isinstance(payload, Mapping) else None
        return [str(e.get("name") or e.get("model")) for e in entries or []
                if isinstance(e, Mapping) and (e.get("name") or e.get("model"))]
    if style == "gemini":
        entries = payload.get("models") if isinstance(payload, Mapping) else None
        ids = []
        for entry in entries or []:
            if not isinstance(entry, Mapping):
                continue
            methods = entry.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                continue
            name = str(entry.get("name") or "")
            if name:
                ids.append(name.split("/", 1)[1] if name.startswith("models/") else name)
        return ids
    entries = payload.get("data") if isinstance(payload, Mapping) else payload
    return [str(entry["id"]) for entry in entries or [] if isinstance(entry, Mapping) and entry.get("id")]


def _request_for(conn: ModelConnection) -> Optional[Tuple[str, str, Dict[str, str], Dict[str, str]]]:
    """`(style, url, headers, params)` 튜플을 반환합니다. 모델 목록을 조회할 엔드포인트가 없으면 None을 반환합니다."""
    key = (conn.api_key or "").strip()
    if conn.api_base:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if (conn.provider or "") in OLLAMA_PROVIDERS:
            # Ollama 자체 API(`ollama_chat/` 등)는 `/v1` 없는 주소를 쓰므로 OpenAI 호환 `/models` 대신 `/api/tags`를 읽습니다.
            return "ollama", conn.api_base.rstrip("/") + "/api/tags", headers, {}
        return "openai", conn.api_base.rstrip("/") + "/models", headers, {}
    spec = _BY_PROVIDER.get(conn.model_prefix)
    if spec is None or spec.list_base is None or spec.style == "none":
        return None
    if spec.style == "anthropic":
        return "anthropic", f"{spec.list_base}/models", {"x-api-key": key, "anthropic-version": "2023-06-01"}, {
            "limit": "1000"}
    if spec.style == "gemini":
        # 로그 및 프록시 기록에 키가 남지 않도록 URL 쿼리 파라미터 대신 헤더로 전달합니다.
        return "gemini", f"{spec.list_base}/models", {"x-goog-api-key": key}, {"pageSize": "1000"}
    return "openai", f"{spec.list_base}/models", {"Authorization": f"Bearer {key}"}, {}


def _listing_key(conn: ModelConnection) -> str:
    key_hash = hashlib.sha256((conn.api_key or "").encode("utf-8")).hexdigest()[:16]
    return "\x00".join((conn.model_prefix, conn.api_base or "", conn.provider or "", key_hash))


_cache: Dict[str, ModelListing] = {}


def clear_cache() -> None:
    _cache.clear()


async def list_models(
    conn: ModelConnection, *,
    force: bool = False,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    timeout_seconds: float = LIST_TIMEOUT_SECONDS,
    wall: Any = time.time,
) -> ModelListing:
    """단일 연결의 모델 목록을 조회합니다. 예외를 발생시키지 않으며, 실패 시 내장 목록과 실패 사유를 반환합니다."""
    cache_key = _listing_key(conn)
    cached = _cache.get(cache_key)
    if cached is not None and not force and wall() - cached.fetched_at < CACHE_SECONDS:
        return cached

    prefix = conn.model_prefix
    # 별도 주소가 있는 연결(vLLM·Ollama·사내 게이트웨이)에는 해당 서버의 모델만 존재합니다. 상용 Provider의 내장 목록으로
    # 대체하면 서버에 없는 모델이 표시되므로, 조회 실패 시 빈 목록으로 두고 직접 입력하도록 안내합니다.
    fallback = () if conn.api_base else catalog_models(prefix)
    request = _request_for(conn)
    if request is None:
        listing = ModelListing(CATALOG, fallback, fetched_at=wall())
    elif not conn.api_base and not conn.has_key:
        listing = ModelListing(NO_KEY, fallback, fetched_at=wall())
    else:
        style, url, headers, params = request

        def pick(payload: Any) -> List[str]:
            ids = _ids_from_reply(style, payload)
            return sorted({with_prefix(prefix, i) for i in ids if _is_chat(with_prefix(prefix, i), i)})

        listing = await _fetch(url, headers, params, pick, fallback, transport, timeout_seconds, wall)
    _cache[cache_key] = listing
    return listing


async def _fetch(
    url: str, headers: Dict[str, str], params: Dict[str, str], pick: Callable[[Any], Sequence[str]],
    fallback: Tuple[str, ...], transport: Optional[httpx.AsyncBaseTransport], timeout_seconds: float, wall: Any,
) -> ModelListing:
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds, transport=transport) as client:
            reply = await client.get(url, headers=headers, params=params)
    except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError, asyncio.TimeoutError) as exc:
        logger.info("Model list unreachable (%s): %s", host_label(url), type(exc).__name__)
        return ModelListing(UNREACHABLE, fallback, detail=type(exc).__name__, fetched_at=wall())
    except Exception as exc:  # noqa: BLE001 - 목록 조회에 실패해도 직접 입력으로 선택할 수 있습니다
        logger.info("Model list failed (%s): %s", host_label(url), type(exc).__name__)
        return ModelListing(FAILED, fallback, detail=type(exc).__name__, fetched_at=wall())

    if reply.status_code in (401, 403):
        return ModelListing(AUTH, fallback, detail=f"HTTP {reply.status_code}", fetched_at=wall())
    if reply.status_code != 200:
        return ModelListing(FAILED, fallback, detail=f"HTTP {reply.status_code}", fetched_at=wall())
    try:
        names = list(pick(reply.json()))
    except ValueError:
        return ModelListing(FAILED, fallback, detail="유효하지 않은 JSON", fetched_at=wall())
    if not names:
        return ModelListing(FAILED, fallback, detail="빈 목록", fetched_at=wall())
    return ModelListing(LIVE, tuple(names), fetched_at=wall())


# ---------------------------------------------------------------- System 1 결정 LLM

# 결정 LLM 키로 우선 표시할 환경 변수(백엔드별 설정이 비어 있을 때 조회하는 순서와 동일합니다).
def decision_default_key_vars(backend: str) -> Tuple[str, str]:
    """해당 백엔드가 기본으로 참조하는 API 키 환경 변수(`'<접두어>_API_KEY'`, `'DECISION_API_KEY'`)를 반환합니다."""
    return (f"{decision_env_prefix(backend)}_API_KEY", "DECISION_API_KEY")

_KEY_VAR = re.compile(r"^[A-Z][A-Z0-9_]*_API_KEY$")


def decision_key_vars(environ: Mapping[str, str], backend: str) -> List[str]:
    """API 키 후보로 표시할 환경 변수 이름(값이 설정된 `*_API_KEY`만)을 반환합니다. 해당 백엔드의 기본 변수가 앞에 배치됩니다.

    실제 키 값은 반환하지 않습니다. `MADO_ACCESS_TOKEN` 등 `MADO_` 접두어 변수는 선택 시 결정 서버로 전송될 수 있으므로
    후보에서 제외합니다.
    """
    preferred = [v for v in decision_default_key_vars(backend) if not is_blank(environ.get(v))]
    others = sorted(
        name for name, value in environ.items()
        if _KEY_VAR.match(name) and not name.startswith("MADO_") and not is_blank(value) and name not in preferred
    )
    return preferred + others


def decision_models_url(cfg: DecisionLLMConfig) -> Optional[str]:
    """결정 서버의 모델 목록 엔드포인트 URL을 반환합니다. HTTP 주소가 없는 로컬 `laya` 패키지 모드이면 None을 반환합니다."""
    base = cfg.effective_api_base
    if not base:
        return None
    primary, _ = build_systemone_urls(base, cfg.backend)
    for tail in ("/systemone", "/predict"):
        if primary.endswith(tail):
            root = primary[: -len(tail)]
            return f"{root}/models" if root.endswith("/v1") else f"{root}/v1/models"
    return f"{primary.rstrip('/')}/v1/models"


def _decision_names(payload: Any) -> List[str]:
    names: List[str] = []
    if isinstance(payload, Mapping):
        for entry in payload.get("models") or []:
            if isinstance(entry, Mapping) and entry.get("name"):
                names.append(str(entry["name"]))
            elif isinstance(entry, str):
                names.append(entry)
        for entry in payload.get("data") or []:
            if isinstance(entry, Mapping) and entry.get("id"):
                names.append(str(entry["id"]))
    return sorted(set(n.strip() for n in names if n.strip()))


async def list_decision_models(
    cfg: DecisionLLMConfig, *,
    force: bool = False,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    timeout_seconds: float = LIST_TIMEOUT_SECONDS,
    wall: Any = time.time,
) -> ModelListing:
    """결정 LLM 서버의 모델 목록을 조회합니다. 예외를 발생시키지 않으며, 내장 목록이 없으므로 실패 시 빈 목록을 반환합니다."""
    url = decision_models_url(cfg)
    if url is None:
        return ModelListing(LOCAL, (), fetched_at=wall())
    key = (cfg.effective_api_key or "").strip()
    key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    cache_key = "\x00".join(("decision", cfg.backend, url, key_hash))
    cached = _cache.get(cache_key)
    if cached is not None and not force and wall() - cached.fetched_at < CACHE_SECONDS:
        return cached
    # 호스팅 Jev 서비스는 API 키 없이 호출하면 403을 반환하므로 요청하지 않습니다. 자체 호스팅 서버(Laya HTTP 등)는 키 없이도 조회합니다.
    if not key and cfg.backend == "jev" and cfg.effective_api_base == DEFAULT_JEV_API_BASE:
        listing = ModelListing(NO_KEY, (), fetched_at=wall())
    else:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        listing = await _fetch(url, headers, {}, _decision_names, (), transport, timeout_seconds, wall)
    _cache[cache_key] = listing
    return listing


__all__ = [
    "CATALOG",
    "CUSTOM",
    "CUSTOM_ID",
    "INHERIT",
    "INHERIT_ID",
    "LIVE",
    "PROVIDER",
    "PROVIDERS",
    "SERVER",
    "LOCAL",
    "CurrentChoice",
    "ModelConnection",
    "ModelListing",
    "catalog_models",
    "clear_cache",
    "current_choice",
    "custom_connection",
    "decision_default_key_vars",
    "decision_key_vars",
    "decision_models_url",
    "env_ref_name",
    "find_connections",
    "list_decision_models",
    "list_models",
    "model_prefix",
]
