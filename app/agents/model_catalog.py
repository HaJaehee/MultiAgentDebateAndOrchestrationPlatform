"""모델 고르기 — `.env` 에서 쓸 수 있는 연결을 찾고, 연결마다 고를 수 있는 모델 목록을 만듭니다.

모델 칸에는 `gemini/gemini-3.8-flash` 같은 LiteLLM 표기를 손으로 적어야 했고, 키는 `.env` 의 변수
이름을 기억해 두었다가 적어야 했습니다. 여기서는 그 두 가지를 화면이 대신 찾아 줍니다.

## 연결

- **전역 기본 연결** — `llm` 에 적힌 연결입니다. 고르면 에이전트에는 아무것도 적지 않아 계속 상속합니다.
- **Provider 키** — `.env`(환경)에 `GEMINI_API_KEY` 같은 키가 있으면 그 Provider 를 후보로 올립니다.
  고르면 `api_key` 에 **값이 아니라 `${GEMINI_API_KEY}` 참조**를 적습니다.
- **OpenAI 호환 서버** — 에이전트에 이미 적힌 `api_base` 와 환경의 `*_API_BASE` 입니다 (vLLM, Ollama,
  사내 게이트웨이). 원래 적힌 문자열(`${CODER_API_BASE}` 등)을 그대로 옮겨 적습니다.

키 값은 이 모듈 밖으로 나가지 않습니다. `ModelConnection.api_key` 는 목록 조회에만 쓰고, 화면에는 변수
이름만 보여 줍니다. 평문으로 적힌 키는 참조가 아니므로 다른 에이전트로 옮기지 않습니다.

## 모델 목록

1. 서버의 실시간 목록 (`/models`) — 키가 유효한지도 이것으로 압니다. 토큰을 쓰지 않습니다.
2. LiteLLM 내장 목록 (`mode == "chat"` 만) — Provider 에 닿지 않을 때. 최신이 아닐 수 있습니다
   (2026-12 기준 `gemini/gemini-3.8-flash` 가 없었습니다). 주소가 있는 연결(자체 서버)에는 쓰지 않습니다.
3. 직접 입력 — 화면이 늘 따로 둡니다. 폐쇄망에는 새 모델이 예고 없이 들어옵니다.

결과는 `CACHE_SECONDS` 동안 다시 씁니다. 실패는 예외가 아니라 `ModelListing.state` 로 돌려줍니다.

## System 1 결정 LLM (Jev · Laya)

LiteLLM 연결이 아니라 `/v1/systemone` 전용 API 이므로 따로 묻습니다. `list_decision_models` 는 같은 서버의
`/v1/models` (Jev: `{"models": [{"name": ...}]}`, OpenAI 호환: `{"data": [{"id": ...}]}`) 를 읽습니다.
내장 목록은 없습니다. 키 후보는 `decision_key_vars` 가 `.env` 의 변수 이름으로만 돌려줍니다.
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

from app.agents.decision import build_systemone_urls
from app.config import DEFAULT_JEV_API_BASE, DecisionLLMConfig, LLMConfig, decision_env_prefix, resolve_env_vars
from app.config.schema import is_blank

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
    AUTH: ("키 거절", "bad"),
    UNREACHABLE: ("서버에 닿지 못함", "warn"),
    FAILED: ("목록 조회 실패", "warn"),
    NO_KEY: ("키 없음", "idle"),
    LOCAL: ("로컬 laya 패키지 · 목록 없음", "idle"),
}

_ENV_REF = re.compile(r"^\$\{([A-Za-z0-9_]+)(?::-.*)?\}$")
_API_BASE_VAR = re.compile(r"^([A-Z0-9_]+)_API_BASE$")
# System 2 연결 후보에서 빼는 주소 변수: 전역 연결(따로 보임)과 System 1 결정 LLM 전용 서버(대화 API 가 아님).
_NOT_CHAT_BASE_VARS = frozenset({"LLM_API_BASE", "JEV_API_BASE", "LAYA_API_BASE", "DECISION_API_BASE"})


@dataclass(frozen=True)
class ProviderSpec:
    """`.env` 키 하나로 알아볼 수 있는 Provider. `style` 은 모델 목록을 묻는 방식입니다."""

    provider: str
    label: str
    key_vars: Tuple[str, ...]
    list_base: Optional[str]
    style: str = "openai"  # openai · anthropic · gemini · none
    # LiteLLM 내장 목록의 `litellm_provider` 가 접두사와 다를 때 (Cohere 대화 모델은 `cohere_chat`).
    catalog: Optional[str] = None


# 널리 쓰이는 Provider. `.env` 에 키가 없어도 연결 후보에 늘 나옵니다 (키 없음 표시 · 내장 모델 목록).
# 키 변수 이름과 주소는 LiteLLM 이 쓰는 것과 같아야 합니다. 첫 변수가 저장할 때 적을 참조입니다.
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
    """고를 수 있는 연결 하나.

    `*_ref` 는 conf.json 에 그대로 적을 원래 문자열이고, `api_base`·`api_key` 는 환경변수가 풀린 값입니다
    (목록 조회와 연결 확인에만 씁니다).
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
    # 전역 연결일 때 상속되는 모델 (풀린 값).
    inherited_model: str = ""
    note: str = ""

    @property
    def has_key(self) -> bool:
        return not is_blank(self.api_key)

    def fields(self, model: str) -> Dict[str, str]:
        """이 연결과 모델을 고를 때 에이전트에 적을 값. 빈 문자열은 "적지 않음(상속)" 입니다."""
        return {
            "model": (model or "").strip(),
            "api_base": self.base_ref,
            "api_key": self.key_ref,
            "provider": self.provider_ref,
        }


@dataclass(frozen=True)
class ModelListing:
    """연결 하나의 모델 목록과 그 출처."""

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
    """`${VAR}` · `${VAR:-기본값}` 한 덩어리면 바깥 변수 이름을, 아니면 None."""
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
    """LiteLLM 모델 이름 앞에 붙일 Provider. 명시한 provider → 모델의 접두사 → openai 순입니다."""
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
    """설정에 적힌 System 1 백엔드들의 주소 변수 (`MY_JUDGE_API_BASE` 등). 대화 API 가 아니므로 연결 후보에서 뺍니다."""
    backends = {llm.decision_llm.backend}
    for raw in raw_agents.values():
        dl = raw.get("decision_llm") if isinstance(raw, Mapping) else None
        name = dl.get("backend") if isinstance(dl, Mapping) else None
        if isinstance(name, str) and name.strip() and "${" not in name:
            backends.add(name.strip().lower())
    return {f"{decision_env_prefix(b)}_API_BASE" for b in backends}


def find_connections(
    llm: LLMConfig,
    raw_agents: Mapping[str, Any],
    environ: Optional[Mapping[str, str]] = None,
) -> List[ModelConnection]:
    """고를 수 있는 연결: 전역 기본 연결, `.env` 에 키가 있는 Provider, 이미 적힌 OpenAI 호환 서버,
    키가 아직 없는 널리 쓰이는 Provider 순입니다.

    `raw_agents` 는 conf.json 의 `agents` 원본(환경변수가 풀리기 전)입니다.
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

    # 전역에 주소나 provider 가 있으면 에이전트는 비워 둔 값을 그대로 물려받습니다 (막을 방법이 없습니다).
    inherit_note = ""
    if g_base:
        inherit_note = (
            f"전역 llm 에 주소({host_label(g_base)})가 있어, 이 에이전트도 그 주소로 요청합니다. "
            "Provider 에 직접 붙이려면 전역 api_base 를 비우거나 그 게이트웨이의 모델을 고르세요."
        )

    # 2. .env 에 키가 있는 Provider. 키가 없는 Provider 는 맨 뒤(4)에 둡니다.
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
            f".env 에 {var} 가 없습니다. 저장하면 ${{{var}}} 참조로 적히지만, .env 에 키를 넣고 "
            "[.env 다시 읽기] 를 누르기 전에는 이 에이전트가 답하지 못합니다. 모델은 내장 목록에서 고릅니다."
        )
        keyless.append(ModelConnection(
            id=f"provider:{spec.provider}", kind=PROVIDER, label=f"{spec.label} · ○ 키 없음 ({var})",
            model_prefix=spec.provider, key_ref=f"${{{var}}}", api_key=None, provider=spec.provider,
            note=" ".join(n for n in (missing, inherit_note) if n),
        ))

    # 3. OpenAI 호환 서버: 에이전트에 적힌 주소, 환경의 *_API_BASE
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
        key_var = f"{match.group(1)}_API_KEY"
        candidates.append((f"${{{name}}}", f"${{{key_var}}}" if not is_blank(env.get(key_var)) else "", ""))

    for base_ref, key_ref, provider_ref in candidates:
        base = _resolved(base_ref, env)
        if not base or base in seen_bases:
            continue
        seen_bases.add(base)
        provider = _resolved(provider_ref, env) or None
        key_name = env_ref_name(key_ref)
        found.append(ModelConnection(
            id=f"server:{_connection_id(base)}", kind=SERVER,
            label=f"OpenAI 호환 서버 · {host_label(base)}" + (f" · {key_name}" if key_name else ""),
            model_prefix=model_prefix(None, provider), key_ref=key_ref, base_ref=base_ref,
            provider_ref=provider_ref, api_base=base, api_key=_resolved(key_ref, env) or None,
            provider=provider,
        ))

    # 4. 키가 아직 없는 널리 쓰이는 Provider
    found.extend(keyless)
    return found


def custom_connection(
    base_ref: str, key_var: str = "", provider_ref: str = "",
    environ: Optional[Mapping[str, str]] = None,
) -> ModelConnection:
    """화면에서 직접 적은 연결. 키는 값이 아니라 변수 이름(`GEMINI_API_KEY`)이나 참조(`${...}`)로 받습니다."""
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
    """에이전트에 지금 적힌 값을 연결과 모델로 읽은 것.

    `plain_key` 는 conf.json 에 키가 참조가 아니라 값으로 적혀 있다는 뜻입니다. 그 값은 화면에 싣지 않고,
    사람이 키 변수를 새로 적지 않으면 그대로 둡니다.
    """

    connection_id: str
    model: str  # 원래 적힌 모델 문자열 ("" 이면 전역 모델 상속)
    custom_base: str = ""
    custom_key_var: str = ""
    custom_provider: str = ""
    plain_key: bool = False


def _same_as_global(
    base: str, key: str, provider: str, model: str,
    connections: Sequence[ModelConnection], env: Mapping[str, str],
) -> bool:
    """적힌 값이 풀고 나면 전역 기본 연결과 똑같은지 (주소·키 값·Provider·모델).

    conf.example 의 critic 처럼 `${GEMINI_API_KEY}` 를 적었지만 그 값이 전역 `LLM_API_KEY` 와 같고 모델도
    `${CRITIC_MODEL:-${LLM_MODEL}}` 로 전역을 따르면, 실제로 부르는 곳은 전역 연결과 같습니다. 그런 항목을
    `Google Gemini · GEMINI_API_KEY` 로 열면 따로 고른 것처럼 보이므로 전역 기본 연결로 엽니다.
    키 값은 서버 안에서만 비교하고 화면에 싣지 않습니다.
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
    """conf.json 의 `agents.<key>` 원본을 어느 연결의 어느 모델로 볼지 정합니다.

    설정을 읽을 때처럼, 비어 있게 풀리는 값(`${ARCHITECT_API_BASE}` 에 값이 없을 때)은 적히지 않은
    것으로 봅니다 — 실제로 그 칸은 전역에서 상속됩니다. 어느 연결에도 들어맞지 않으면 "연결 직접
    입력" 으로 열어, 적힌 값이 그대로 보이게 합니다.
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
        # `${ANTHROPIC_API_KEY}` 처럼 키가 아직 .env 에 없는 Provider 를 골라 둔 경우: 전역 연결로 보이면
        # 고른 것과 다르게 보입니다. 주소 없이 키 참조만 적혔으면 그 Provider 로 엽니다.
        pending = env_ref_name(raw_entry.get("api_key"))
        has_base = any(isinstance(raw_entry.get(k), str) and raw_entry.get(k).strip()
                       for k in ("api_base", "api_url", "base_url"))
        # 모델이 `${CODER_MODEL:-…}` 같은 참조면 conf.example 식 기본 항목입니다. 실행할 때 빈 키는 전역 키를
        # 물려받으므로 전역 연결로 보는 것이 맞습니다.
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
    from app.agents import llm as llm_module

    return llm_module.litellm


def _cost_map() -> Mapping[str, Mapping[str, Any]]:
    try:
        return _litellm().model_cost or {}
    except Exception:  # noqa: BLE001 - 내장 목록이 없어도 고를 수는 있습니다 (직접 입력)
        return {}


def with_prefix(prefix: str, model_id: str) -> str:
    model_id = model_id.strip()
    if model_id.startswith(f"{prefix}/"):
        return model_id
    return f"{prefix}/{model_id}"


def catalog_models(provider: str) -> Tuple[str, ...]:
    """LiteLLM 내장 목록에서 이 Provider 의 대화 모델 (`mode == "chat"`)."""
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


# 내장 목록에 없는 모델 가운데 이름만 보고도 대화 모델이 아닌 것 (서버 목록에는 섞여 옵니다).
_NOT_CHAT_WORDS = re.compile(
    r"(^|[-_/.])(tts|embed|embedding|embeddings|whisper|dall-e|imagen|veo|lyria|moderation|transcribe|"
    r"image-generation|rerank)([-_/.]|$)",
    re.IGNORECASE,
)


def _is_chat(full_name: str, bare: str) -> bool:
    """대화 모델이 아닌 것(임베딩·이미지·음성)만 뺍니다. 내장 목록이 모르는 모델은 이름으로 판단합니다."""
    costs = _cost_map()
    info = costs.get(full_name) or costs.get(bare)
    if isinstance(info, Mapping) and info.get("mode"):
        return info.get("mode") == "chat"
    return not _NOT_CHAT_WORDS.search(bare)


def _ids_from_reply(style: str, payload: Any) -> List[str]:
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
    """(style, url, headers, params). 목록을 물을 곳이 없으면 None."""
    key = (conn.api_key or "").strip()
    if conn.api_base:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        return "openai", conn.api_base.rstrip("/") + "/models", headers, {}
    spec = _BY_PROVIDER.get(conn.model_prefix)
    if spec is None or spec.list_base is None or spec.style == "none":
        return None
    if spec.style == "anthropic":
        return "anthropic", f"{spec.list_base}/models", {"x-api-key": key, "anthropic-version": "2023-06-01"}, {
            "limit": "1000"}
    if spec.style == "gemini":
        # 키를 주소(쿼리)에 싣지 않습니다. 기록과 프록시 로그에 남습니다.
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
    """연결 하나의 모델 목록. 예외를 올리지 않고, 실패하면 내장 목록과 그 이유를 돌려줍니다."""
    cache_key = _listing_key(conn)
    cached = _cache.get(cache_key)
    if cached is not None and not force and wall() - cached.fetched_at < CACHE_SECONDS:
        return cached

    prefix = conn.model_prefix
    # 주소가 있는 연결(vLLM·Ollama·게이트웨이)에는 그 서버의 모델만 있습니다. 내장 목록(OpenAI 의 모델 등)으로
    # 대신하면 없는 모델을 고르게 되므로, 목록을 못 받으면 비워 두고 직접 입력하게 합니다.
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
    except Exception as exc:  # noqa: BLE001 - 목록을 못 받아도 고를 수는 있습니다
        logger.info("Model list failed (%s): %s", host_label(url), type(exc).__name__)
        return ModelListing(FAILED, fallback, detail=type(exc).__name__, fetched_at=wall())

    if reply.status_code in (401, 403):
        return ModelListing(AUTH, fallback, detail=f"HTTP {reply.status_code}", fetched_at=wall())
    if reply.status_code != 200:
        return ModelListing(FAILED, fallback, detail=f"HTTP {reply.status_code}", fetched_at=wall())
    try:
        names = list(pick(reply.json()))
    except ValueError:
        return ModelListing(FAILED, fallback, detail="JSON 아님", fetched_at=wall())
    if not names:
        return ModelListing(FAILED, fallback, detail="빈 목록", fetched_at=wall())
    return ModelListing(LIVE, tuple(names), fetched_at=wall())


# ---------------------------------------------------------------- System 1 결정 LLM

# 결정 LLM 키로 먼저 보여 줄 변수 (백엔드마다 설정이 비었을 때 읽는 순서와 같습니다).
def decision_default_key_vars(backend: str) -> Tuple[str, str]:
    """이 백엔드가 기본으로 찾는 키 변수 (`<접두어>_API_KEY` → `DECISION_API_KEY`)."""
    return (f"{decision_env_prefix(backend)}_API_KEY", "DECISION_API_KEY")

_KEY_VAR = re.compile(r"^[A-Z][A-Z0-9_]*_API_KEY$")


def decision_key_vars(environ: Mapping[str, str], backend: str) -> List[str]:
    """키로 고를 만한 환경변수 이름 (값이 있는 `*_API_KEY` 만). 이 백엔드의 기본 변수가 앞에 옵니다.

    값은 돌려주지 않습니다. `MADO_ACCESS_TOKEN` 같은 MADO 자체의 비밀은 후보에 올리지 않습니다. 고르면
    결정 서버로 보내지기 때문입니다.
    """
    preferred = [v for v in decision_default_key_vars(backend) if not is_blank(environ.get(v))]
    others = sorted(
        name for name, value in environ.items()
        if _KEY_VAR.match(name) and not name.startswith("MADO_") and not is_blank(value) and name not in preferred
    )
    return preferred + others


def decision_models_url(cfg: DecisionLLMConfig) -> Optional[str]:
    """결정 서버의 모델 목록 주소. HTTP 주소가 없으면(로컬 laya 패키지) None."""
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
    """결정 LLM 서버의 모델 목록. 예외를 올리지 않습니다. 내장 목록이 없으므로 실패하면 빈 목록입니다."""
    url = decision_models_url(cfg)
    if url is None:
        return ModelListing(LOCAL, (), fetched_at=wall())
    key = (cfg.effective_api_key or "").strip()
    key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    cache_key = "\x00".join(("decision", cfg.backend, url, key_hash))
    cached = _cache.get(cache_key)
    if cached is not None and not force and wall() - cached.fetched_at < CACHE_SECONDS:
        return cached
    # 호스팅 Jev 는 키 없이 물으면 403 입니다. 자체 서버(Laya HTTP 등)는 키 없이도 물어봅니다.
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
