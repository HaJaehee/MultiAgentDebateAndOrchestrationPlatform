"""conf.json 스키마 정의 (Pydantic): 앱·LLM·에이전트·MCP 서버·도구 보안·계획 승인·체험·스킬·플러그인 설정과 기본값.
"""

import copy
import importlib.util
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple
from urllib.parse import urlparse

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config.env import join_text_lines, resolve_env_vars
from app.config.paths import PROJECT_ROOT
from app.common.tool_rules import parse_rules


DEFAULT_SEQUENTIAL_THINKING_PROMPT = """[Sequential Thinking Protocol]
최종 답변을 작성하기 전에, 문제를 최대 {max_steps}단계로 나누어 순차적으로 사고하세요.
- `Thought 1..N` 형식으로 각 단계를 명시하고, 각 단계에서는 직전 단계의 결론을 근거로 다음 논리를 전개합니다.
- 중간에 가정이 틀렸다고 판단되면 `Revision of Thought K:`로 해당 단계를 수정한 뒤 진행하세요.
- 도구(MCP)가 필요한 단계에서는 먼저 도구를 호출해 사실을 검증한 후 다음 단계로 넘어가세요.
- 사고가 끝나면 `---` 구분선 뒤에 `## 최종 결론`을 두고, 그 아래에는 사고 과정이 아닌 결과물만 작성하세요."""

class AppConfig(BaseModel):
    host: str = Field(default="127.0.0.1", description="Application Host")
    port: int = Field(default=8000, description="Application Port")
    db_url: str = Field(
        default="sqlite+aiosqlite:///./multiagent.db",
        description="Async SQLAlchemy database URL",
    )
    debug: bool = Field(default=True, description="Debug mode")
    # 서버 DB(PostgreSQL) 연결 풀 설정. 단일 프로세스의 최대 연결 수는 `db_pool_size + db_max_overflow`개입니다.
    # 프로세스 수를 늘릴 때는 총합이 DB의 `max_connections`를 초과하지 않도록 조정합니다. SQLite에서는 사용되지 않습니다.
    db_pool_size: int = Field(default=10, ge=1, description="Database connection pool size")
    db_max_overflow: int = Field(default=10, ge=0, description="Extra connections allowed above the pool size")
    # 서버 전체에서 동시에 전송하는 LLM 요청 수 상한입니다. 0이면 제한하지 않습니다.
    #
    # `parallel_limit`은 단일 대화 내의 병렬 상한이므로 동시 진행 대화가 많아지면 전체 요청 수가 비례해 증가합니다.
    # 단일 GPU 런타임(Ollama·vLLM)이나 공용 서버에서는 이 값으로 전체 부하를 제어하며,
    # 상한을 초과한 요청은 버리지 않고 도착 순서대로 대기합니다 (`app/agents/llm/gate.py`).
    llm_concurrency: int = Field(default=0, ge=0, description="Max concurrent LLM requests (0 = unlimited)")

    @field_validator("port", mode="before")
    @classmethod
    def _coerce_port(cls, v: Any) -> int:
        if isinstance(v, str):
            v = v.strip()
            return int(v) if v else 8000
        return int(v)

    @field_validator("llm_concurrency", mode="before")
    @classmethod
    def _coerce_concurrency(cls, v: Any) -> int:
        if isinstance(v, str):
            v = v.strip()
            return int(v) if v else 0
        return int(v or 0)

class MCPServerConfig(BaseModel):
    """개별 MCP 서버 설정. 로컬 프로세스(`stdio`) 또는 원격 엔드포인트(`http`/`sse`) 방식입니다.

    두 방식은 상호 배타적입니다. `command`를 지정하면 로컬 프로세스를 기동하여 표준 입출력으로 통신하고,
    `url`을 지정하면 실행 중인 원격 서버에 HTTP로 연결합니다. 두 항목을 모두 지정하거나 모두 비워 두면
    의도를 판별할 수 없으므로 검증 단계에서 거부합니다(임의로 한쪽만 선택하면 다른 항목이 무시되는 이유를 파악하기 어렵습니다).
    """

    command: str = Field(default="", description="Command to execute a local MCP server, e.g. npx or python")
    args: List[str] = Field(default_factory=list, description="CLI arguments (stdio only)")
    env: Dict[str, str] = Field(default_factory=dict, description="Environment variables for the server (stdio only)")

    # --- 원격 서버 ---------------------------------------------------------
    url: str = Field(default="", description="Remote MCP endpoint, e.g. https://host/mcp (http/sse transport)")
    headers: Dict[str, str] = Field(
        default_factory=dict,
        description="HTTP headers sent with every request, e.g. Authorization (remote only)",
    )
    transport: Literal["auto", "stdio", "http", "sse"] = Field(
        default="auto",
        description=(
            "auto: command -> stdio, url -> http (falling back to sse) | "
            "stdio: local process | http: Streamable HTTP | sse: legacy HTTP+SSE"
        ),
    )
    timeout: float = Field(
        default=30.0, gt=0, description="Remote only: seconds to wait for a single HTTP request"
    )

    enabled: bool = Field(default=True, description="Whether this MCP server is started at startup")

    @model_validator(mode="after")
    def _exactly_one_endpoint(self) -> "MCPServerConfig":
        has_command = bool((self.command or "").strip())
        has_url = bool((self.url or "").strip())
        if has_command and has_url:
            raise ValueError(
                "MCP 서버에는 command와 url 중 하나만 지정할 수 있습니다 "
                "(로컬 프로세스 또는 원격 주소)."
            )
        if not has_command and not has_url:
            raise ValueError("MCP 서버에는 command(로컬) 또는 url(원격) 중 하나가 필요합니다.")
        if self.transport == "stdio" and not has_command:
            raise ValueError("transport가 stdio이면 command가 있어야 합니다.")
        if self.transport in ("http", "sse") and not has_url:
            raise ValueError(f"transport가 {self.transport}이면 url이 있어야 합니다.")
        return self

    @property
    def is_remote(self) -> bool:
        return bool((self.url or "").strip())

    @property
    def resolved_transport(self) -> str:
        """`auto` 설정을 실제 전송 프로토콜 이름으로 변환합니다.

        원격 서버의 기본값은 현행 표준인 `http`(Streamable HTTP)입니다. 구형 SSE 전용 서버는 연결 실패 시
        자동으로 SSE 방식으로 폴백해 재시도하며(`MCPClientConnection`), 처음부터 `sse`로 명시하면 초기 왕복을 생략합니다.
        """
        if self.transport != "auto":
            return self.transport
        return "http" if self.is_remote else "stdio"

    @property
    def endpoint_label(self) -> str:
        """화면에 표시할 서버 엔드포인트 한 줄 요약."""
        if self.is_remote:
            return self.url
        return " ".join([self.command, *self.args]).strip()

class SequentialThinkingConfig(BaseModel):
    """Step-by-step (Sequential Thinking) reasoning settings for an agent."""

    model_config = ConfigDict(populate_by_name=True)

    enabled: bool = Field(default=False, description="Enable sequential/step-by-step reasoning")
    mode: Literal["prompt", "native", "mcp"] = Field(
        default="prompt",
        description=(
            "prompt: inject a step-by-step protocol into the system prompt | "
            "native: use the provider's own reasoning parameters (reasoning_effort / thinking budget) | "
            "mcp: force usage of a sequential-thinking MCP server"
        ),
    )
    max_steps: int = Field(default=5, ge=1, le=50, description="Maximum number of reasoning steps")
    reasoning_effort: Optional[Literal["minimal", "low", "medium", "high"]] = Field(
        default=None, description="native mode: provider reasoning effort level"
    )
    thinking_budget_tokens: Optional[int] = Field(
        default=None, ge=0, description="native mode: extended-thinking token budget (Anthropic style)"
    )
    mcp_server: str = Field(
        default="sequential_thinking",
        description="mcp mode: MCP server key providing the sequentialthinking tool",
    )
    prompt_template: str = Field(
        default=DEFAULT_SEQUENTIAL_THINKING_PROMPT,
        description="prompt/mcp mode: text appended to the system prompt ({max_steps} placeholder supported)",
    )
    show_steps: bool = Field(
        default=True,
        description="Show reasoning steps in the debate feed (False keeps only the final conclusion)",
    )

    @field_validator("prompt_template", mode="before")
    @classmethod
    def _join_prompt_lines(cls, v: Any) -> Any:
        return join_text_lines(v)

    def render_prompt(self) -> str:
        """Renders the protocol text injected into the system prompt."""
        try:
            return self.prompt_template.format(max_steps=self.max_steps)
        except (KeyError, IndexError, ValueError):
            return self.prompt_template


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

# Fields an agent inherits from the global "llm" object when it does not set them itself.
INHERITABLE_LLM_FIELDS = (
    "model",
    "api_key",
    "api_base",
    "api_url",
    "base_url",
    "api_version",
    "provider",
    "custom_llm_provider",
    "temperature",
    "top_p",
    "max_tokens",
    "max_context_window",
    "timeout",
    "num_retries",
    "drop_params",
    "prompt_cache",
    "extra_headers",
    "extra_body",
    "max_tool_iterations",
    "max_continuations",
    "max_concurrency",
)

# Aliases that refer to the same underlying field; setting any one blocks inheritance of the group.
_ALIAS_GROUPS = (
    ("api_base", "api_url", "base_url"),
    ("provider", "custom_llm_provider"),
)

def is_blank(value: Any) -> bool:
    """None, empty string, or whitespace-only string (e.g. an unresolved env var)."""
    return value is None or (isinstance(value, str) and not value.strip())


def _server_of(raw: Mapping[str, Any]) -> Optional[Tuple[str, str]]:
    """설정 블록의 주소(`api_base`·`api_url`·`base_url`)가 가리키는 서버 `(scheme, host:port)`. 주소가 없으면 None.

    경로는 비교하지 않습니다. 같은 게이트웨이의 다른 경로(`/v1`, `/coder/v1`)는 같은 키를 쓰는 경우가 많기 때문입니다.
    """
    base = next((raw[k] for k in _ALIAS_GROUPS[0] if isinstance(raw.get(k), str) and raw[k].strip()), None)
    if base is None:
        return None
    text = base.strip()
    parsed = urlparse(text if "://" in text else f"http://{text}")
    return parsed.scheme.lower(), (parsed.netloc or text).lower()

# 단일 턴에서 허용하는 MCP 도구 루프의 최대 상한.
#
# 실제 허용 횟수는 에이전트별 `max_tool_iterations`로 지정합니다(기본 30). 이 상수는 설정값이
# 넘어설 수 없는 절대 상한입니다 — 루프 1회가 곧 LLM 호출 1회이므로 오타로 과도한 숫자가 입력되면
# 단일 발언이 막대한 비용과 시간을 소비할 수 있기 때문입니다.
#
# 기존 50회 상한에서는 다수의 파일을 탐색하거나 저장소 전반을 점검하는 작업이 도중에 소진되어
# 발언 전체가 실패하는 사례가 있었으므로(실행된 도구 기록은 남지만 최종 답변이 생성되지 않음),
# 폭주 방지 목적은 유지하면서도 대규모 탐색 작업이 가능하도록 상향했습니다.
TOOL_ITERATION_CEILING = 130

# 단일 발언에서 자동 이어쓰기(continuation)를 허용하는 최대 상한.
#
# 응답이 `max_tokens` 한도에 걸려 잘리면 이어서 추가 호출로 뒷부분을 받아 결합합니다. 실제 횟수는
# 에이전트별 `max_continuations`로 지정하며(기본 2), 도구 루프와 동일한 이유로 절대 상한을 둡니다.
#
# 기본값 2는 최대 `max_tokens`의 3배 분량까지 생성할 수 있음을 뜻합니다(최초 응답 + 2회). 그보다 긴
# 산출물이 자주 필요하다면 이어쓰기 횟수보다 `max_tokens` 자체를 높이는 편이 자연스럽고 효율적입니다.
CONTINUATION_CEILING = 10

# 발언 순서를 별도로 지정하지 않은 에이전트의 기본 우선순위. 동일한 값을 가지므로 안정 정렬을 통해
# conf.json에 선언된 순서가 그대로 유지되며, 화면에서 순서를 변경하면 10, 20, 30... 단위로 기록됩니다.
DEFAULT_DEBATE_PRIORITY = 100

DEBATE_PRIORITY_STEP = 10

DEBATE_STANCES = ("proponent", "critic", "diagnostician", "neutral")

# 에이전트가 파일 내용을 직접 받을 수 있는 입력 형식 (`AgentConfig.allowed_modalities`, ADR-035).
INPUT_MODALITIES = ("image", "audio", "video", "document")

TOOL_SECURITY_MODES = ("read_only", "default", "review", "auto")

# 내장 기본 거부 규칙. conf.json에 `deny`를 명시하면 합산하지 않고 **이 목록을 대체합니다**(불필요한 기본 항목을 해제할 수 있도록 함).
#
# 민감 파일은 어떤 도구로 읽든(샌드박스 코드 내 경로 접근 포함) 동일한 규칙으로 차단됩니다.
# 데이터 유출에 자주 악용되는 외부 수신 서비스는 네트워크 정책이 '승인 요청(ask)'이더라도 사용자가 무심코 승인할 위험이 있어
# 기본 차단 목록에 포함합니다(타 에이전트 도구의 기본 허용 목록을 통한 유출 사례 반영).
DEFAULT_TOOL_DENY_RULES = (
    "read(**/.env)",
    "read(**/.env.*)",
    "read(**/*.pem)",
    "read(**/*.key)",
    "read(**/*.pfx)",
    "read(**/*.p12)",
    "read(**/id_rsa*)",
    "read(**/id_ed25519*)",
    "read(**/id_ecdsa*)",
    "read(**/.ssh/**)",
    "net(webhook.site)",
    "net(requestbin.net)",
    "net(pipedream.net)",
    "net(beeceptor.com)",
    "net(ngrok.io)",
    "net(ngrok-free.app)",
    "net(interact.sh)",
    "net(oast.fun)",
    "net(burpcollaborator.net)",
)

# 늘 묻는 규칙. conf.json 의 `ask` 와 상관없이 그 앞에 붙습니다 (지울 수 없음). 작업 공간의 AGENTS.md 는 승인되면
# 모든 에이전트의 시스템 프롬프트에 오르므로 (ADR-064), 에이전트가 고치려 하면 어느 모드에서든 사람에게 먼저 묻습니다.
# `deny` 처럼 기본 목록으로 두면 예전 예제로 만든 conf.json 의 `"ask": []` 가 이 규칙을 지워 버립니다.
FIXED_TOOL_ASK_RULES = (
    "write(**/AGENTS.md)",
)

# 실행 결과를 외부 내용으로 취급할 로컬 도구 목록. 네트워크 도구·원격 서버·위험 등급 미상 도구는 별도 지정 없이도
# 외부 내용으로 분류됩니다 (`policy.outside_source`). 여기에는 등급이 `read`로 판정되나 외부 문서를 반환하는 도구를 지정합니다.
DEFAULT_UNTRUSTED_SOURCES = ("mcp(kb/search)",)

# 사용자 응답 대기 시간(초) 기본값. 도구 예산 확장 및 컨텍스트 창 확인과 동일합니다.
DEFAULT_APPROVAL_TIMEOUT = 180.0

def validate_rule_list(value: Any) -> List[str]:
    """보안 규칙 문자열 목록을 검증하며, 문법 오류가 있는 항목이 있으면 모두 모아 알립니다."""

    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    rules = [str(v).strip() for v in value if str(v or "").strip()]
    parse_rules(rules)
    return rules

class AgentToolSecurity(BaseModel):
    """에이전트별 도구 보안 강화 설정 (`tool_security.agents.<key>`). 권한을 **더 엄격하게 제한하는 방향으로만** 적용됩니다.

    실행 모드는 세션 모드와 비교해 더 엄격한 쪽이 적용되며, 규칙은 전역 규칙에 추가됩니다.
    특정 에이전트를 통해 전역 차단 규칙이 우회되지 않도록 허용(`allow`) 규칙은 지원하지 않습니다.

    `agents.<key>` 내부가 아닌 `tool_security` 아래에 두는 이유: 에이전트 일반 설정은 대화 시작 시
    스냅샷으로 고정되지만(`session_agents.config_snapshot`), 보안 정책은 사후에 강화한 규칙이 기존 대화에도
    즉시 적용되어야 하고 전체 보안 설정을 한곳에서 점검할 수 있어야 하기 때문입니다.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Optional[Literal["read_only", "default", "review", "auto"]] = None
    deny: List[str] = Field(default_factory=list)
    ask: List[str] = Field(default_factory=list)

    @field_validator("mode", mode="before")
    @classmethod
    def _blank_mode(cls, v: Any) -> Any:
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("deny", "ask", mode="before")
    @classmethod
    def _rules(cls, v: Any) -> List[str]:
        return validate_rule_list(v)

class ToolSecurityConfig(BaseModel):
    """전역 도구 보안 설정 (`tool_security`)."""

    mode: Literal["read_only", "default", "review", "auto"] = Field(
        default="default",
        description="새 대화의 기본 모드. 대화마다 로스터 패널에서 바꿀 수 있습니다.",
    )
    approval_timeout: float = Field(
        default=DEFAULT_APPROVAL_TIMEOUT, ge=10, le=3600,
        description="승인 카드에 응답이 없으면 이 시간(초)이 지난 뒤 거부합니다.",
    )
    deny: List[str] = Field(default_factory=lambda: list(DEFAULT_TOOL_DENY_RULES))
    # 직접 더하는 묻기 규칙. 고정 규칙(`FIXED_TOOL_ASK_RULES`)은 여기 적지 않아도 늘 걸립니다.
    ask: List[str] = Field(default_factory=list)
    allow: List[str] = Field(default_factory=list)
    # 도구 메타데이터(`annotations`)를 신뢰할 서버 목록. 비워 두면(None) 로컬 프로세스 서버와 루프백(127.0.0.1 등)
    # 원격 서버만 신뢰하고 외부 호스트의 원격 서버는 신뢰하지 않습니다.
    trusted_servers: Optional[List[str]] = Field(default=None)
    # 실행 결과를 외부 콘텐츠로 취급할 로컬 도구 목록 (`mcp(서버/도구)` · `mcp(서버)`).
    untrusted_sources: List[str] = Field(default_factory=lambda: list(DEFAULT_UNTRUSTED_SOURCES))
    # 에이전트별 추가 제한 설정 (키 = 에이전트 키).
    agents: Dict[str, AgentToolSecurity] = Field(default_factory=dict)

    @field_validator("deny", "ask", "allow", mode="before")
    @classmethod
    def _rules(cls, v: Any) -> List[str]:
        return validate_rule_list(v)

    @field_validator("untrusted_sources", mode="before")
    @classmethod
    def _sources(cls, v: Any) -> List[str]:
        rules = validate_rule_list(v)
        wrong = [rule.text for rule in parse_rules(rules) if rule.kind != "mcp"]
        if wrong:
            raise ValueError(f"untrusted_sources에는 `mcp(서버/도구)` 규칙만 지정할 수 있습니다: {', '.join(wrong)}")
        return rules

class PlanApprovalConfig(BaseModel):
    """계획 승인 설정 (`plan_approval`, ADR-028).

    활성화하면 오케스트레이터의 계획(Round 0) 수립 후 본 토론을 시작하기 **전에** 사용자의 승인을
    받습니다. 사용자는 승인 카드에서 전문가별 할당 태스크를 직접 수정하거나, 수정 의견을 전달해 계획을
    재생성하게 하거나, 턴을 취소할 수 있습니다. 도구 보안과 마찬가지로 **현재 시점의** 설정을 읽으므로
    진행 중인 대화에도 다음 턴부터 즉시 반영됩니다.

    사용자 응답 채널이 없는 무인 실행(헤드리스 API·벤치마크 등)에서는 대기하지 않습니다 — 계획 단계 자체는
    부작용을 일으키지 않으며, 실제 위험 도구 호출은 도구 보안 게이트가 별도로 통제하기 때문입니다.
    """

    enabled: bool = Field(
        default=True,
        description="계획 수립 후 본 토론을 시작하기 전에 사용자의 승인을 받습니다.",
    )
    timeout: float = Field(
        default=600.0, ge=30, le=86400,
        description=(
            "승인 카드에 응답이 없으면 이 시간(초)이 지난 뒤 턴을 일시 중지합니다. 아무 작업도 실행되지 "
            "않으며, '이어서 진행'을 누르면 동일한 계획으로 승인 카드가 다시 표시됩니다."
        ),
    )

class ProjectInstructionsConfig(BaseModel):
    """작업 공간의 AGENTS.md 를 시스템 프롬프트에 넣는 설정 (`project_instructions`, ADR-064).

    사람이 승인한 판만 넣고, 턴을 시작할 때 읽은 판을 턴 내내 고정합니다. 계획 승인처럼 **지금의**
    설정을 읽으므로 진행 중인 대화에도 다음 턴부터 반영됩니다. 대화마다 로스터에서 끌 수 있습니다.
    """

    enabled: bool = Field(
        default=True,
        description="작업 공간 루트의 AGENTS.md 를 (사람이 승인한 판만) 발언의 시스템 프롬프트에 넣습니다.",
    )
    max_chars: int = Field(
        default=8000, ge=500, le=100_000,
        description="넣을 본문의 최대 글자 수. 넘으면 상한 안쪽의 마지막 제목에서 자릅니다.",
    )


class LLMFallbackConfig(BaseModel):
    """개별 모델 연결이 실패할 때 대체 연결로 폴백하는 설정입니다(`llm.fallback`, ADR-030).

    기본값은 비활성화입니다. 사용자 동의 없이 다른 모델이 응답해서는 안 되며, 개별 모델이
    사내 모델이고 전역 연결이 외부 API인 구성에서는 폴백 자체가 데이터 외부 전송 경로가 되기 때문입니다.
    """

    enabled: bool = Field(default=False, description="Fall back to the global llm connection on a connection failure")
    retry_after: float = Field(
        default=60.0, ge=0,
        description="Seconds a failed connection is skipped before it is tried again (0 = try it every time)",
    )
    # 폴백 연결 순서(ADR-056)입니다. 에이전트 키를 지정하면 해당 에이전트의 연결(모델·주소·키)을 의미하며, "llm"은 전역 기본
    # 연결을 가리킵니다. 비워 두면 전역 기본 연결 하나만 사용합니다(ADR-030 방식). 여러 모델을 쓰는 폐쇄망에서 "코더 모델이
    # 실패하면 비평가 모델로, 그마저 실패하면 전역 모델로"처럼 지정할 때 사용합니다. 목록에 없는 연결로는 폴백하지 않습니다.
    order: List[str] = Field(
        default_factory=list,
        description="Connections to fall back to, in order: agent keys (that agent's connection) or 'llm' (the global one)",
    )

class LLMConfig(BaseModel):
    """Global LLM defaults (the "llm" object). Every agent inherits these unless it overrides them."""

    model_config = ConfigDict(populate_by_name=True)

    model: Optional[str] = Field(default=None, description="Default model name, e.g. 'openai/gpt-4o'")
    api_key: Optional[str] = Field(default=None, description="Default API key")
    api_base: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("api_base", "api_url", "base_url"),
        description="Default API endpoint URL (OpenAI-compatible gateway, Ollama, vLLM, LM Studio...)",
    )
    api_version: Optional[str] = Field(default=None, description="Default API version (Azure OpenAI)")
    provider: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("provider", "custom_llm_provider"),
        description="Force the LiteLLM provider, e.g. 'openai', 'azure', 'ollama', 'vertex_ai'",
    )
    temperature: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    top_p: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    max_tokens: Optional[int] = Field(default=None, gt=0)
    max_context_window: Optional[int] = Field(default=None, gt=0)
    timeout: Optional[float] = Field(default=None, gt=0, description="Request timeout in seconds")
    num_retries: Optional[int] = Field(default=None, ge=0, description="LiteLLM retry count")
    drop_params: Optional[bool] = Field(
        default=None, description="Silently drop parameters the endpoint does not support"
    )
    prompt_cache: Optional[Literal["off", "5m", "1h"]] = Field(
        default=None, description="Claude prompt cache lifetime ('off' = no cache_control markers)"
    )
    extra_headers: Optional[Dict[str, str]] = Field(default=None, description="Extra HTTP headers")
    extra_body: Optional[Dict[str, Any]] = Field(default=None, description="Extra JSON body fields")
    max_tool_iterations: Optional[int] = Field(default=None, ge=1, le=TOOL_ITERATION_CEILING)
    max_continuations: Optional[int] = Field(default=None, ge=0, le=CONTINUATION_CEILING)
    max_concurrency: Optional[int] = Field(
        default=None, ge=0, description="Max concurrent requests on one connection (0 = unlimited)",
    )
    sequential_thinking: SequentialThinkingConfig = Field(default_factory=SequentialThinkingConfig)
    decision_llm: DecisionLLMConfig = Field(default_factory=DecisionLLMConfig)
    # 개별 에이전트로 상속되는 필드가 아니며(`INHERITABLE_LLM_FIELDS` 미포함), 전역 연결 자체에 속한 설정입니다.
    fallback: LLMFallbackConfig = Field(default_factory=LLMFallbackConfig)

# 동료 자문(peers) 시 피자문 에이전트가 사용할 도구 호출 상한 기본값.
DEFAULT_PEER_TOOL_ITERATIONS = 3

# 서브 토론 세션당 최대 라운드 수 (ADR-034). 본 토론의 `max_rounds`와 독립적이며, 1라운드는 두 참가 에이전트의 교차 발언 1회로 구성됩니다.
DEFAULT_SUB_DEBATE_ROUNDS = 2
MAX_SUB_DEBATE_ROUNDS = 5


def clamp_sub_debate_rounds(value: Any) -> int:
    """서브 토론 라운드 수를 유효 범위(`1..MAX_SUB_DEBATE_ROUNDS`)로 정규화합니다. 미지정 시 기본값을 반환합니다."""
    if value is None:
        return DEFAULT_SUB_DEBATE_ROUNDS
    return max(1, min(MAX_SUB_DEBATE_ROUNDS, int(value)))


class PeerConsultationConfig(BaseModel):
    """동료 자문(`peers`, `app/agents/consultation.py`) 설정. `allowed_mcp_servers`에 `"peers"`가 포함된 경우에만 적용됩니다.

    해당 에이전트가 **자문을 요청하는 측**일 때의 설정입니다. 대화가 시작되면 다른 에이전트 설정과 함께
    세션 스냅샷(`session_agents.config_snapshot`)에 고정되므로 세션마다 독립적으로 유지됩니다.
    """

    model_config = ConfigDict(extra="forbid")

    # 자문 대상 에이전트 키 목록. None이면 현재 턴에 참여 중인 다른 전문가 전체를 대상으로 하며,
    # 목록을 지정하면 현재 토론에 불참 중인 전문가도 자문 대상으로 포함할 수 있습니다.
    targets: Optional[List[str]] = Field(
        default=None, description="Agent keys this agent may consult; null = every other participating specialist",
    )
    # 피자문 에이전트가 답변 중 사용할 수 있는 도구 호출 상한. 0이면 도구 없이 답변하며,
    # 피자문 에이전트 고유의 `max_tool_iterations`를 초과하지 않습니다.
    max_tool_iterations: int = Field(
        default=DEFAULT_PEER_TOOL_ITERATIONS, ge=0, le=TOOL_ITERATION_CEILING,
        description="Tool-loop cap for the consulted agent while it answers (0 = no tools)",
    )

# API 키도 주소도 없이 이 PC 에서 도는 런타임 (LiteLLM 공급자 접두사).
KEYLESS_LOCAL_PROVIDERS = frozenset({"ollama", "ollama_chat", "lm_studio"})


def system2_endpoint_known(model: str, api_base: Optional[str], api_key: Optional[str]) -> bool:
    """System 2 생성형 LLM 에 닿을 연결 정보가 있는가 — 주소나 키가 있거나, 키 없이 도는 로컬 런타임.

    설정(`AgentConfig`)과 실행 중인 에이전트(`agents.base.Agent`)가 같은 기준으로 판단합니다.
    """
    if api_base:
        return True
    if api_key and api_key.strip():
        return True
    return model.split("/", 1)[0] in KEYLESS_LOCAL_PROVIDERS


class AgentConfig(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(description="Agent display name")
    role: str = Field(description="Agent role or title")
    enabled: bool = Field(default=True, description="Register this agent in the pool")
    model: str = Field(default="openai/gpt-4o", description="LLM model identifier")
    api_key: Optional[str] = Field(default="", description="API key or env var reference")
    api_base: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("api_base", "api_url", "base_url"),
        description="Custom API base URL (accepts api_base / api_url / base_url)",
    )
    api_version: Optional[str] = Field(default=None, description="API version (Azure OpenAI)")
    provider: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("provider", "custom_llm_provider"),
        description="Explicit LiteLLM provider override",
    )
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    top_p: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    max_tokens: int = Field(default=4096, gt=0)
    max_context_window: int = Field(default=128000, gt=0)
    timeout: Optional[float] = Field(default=None, gt=0, description="Request timeout in seconds")
    num_retries: int = Field(default=0, ge=0, description="LiteLLM retry count")
    drop_params: bool = Field(
        default=True, description="Silently drop parameters the endpoint does not support"
    )
    prompt_cache: Literal["off", "5m", "1h"] = Field(
        default="5m", description="Claude prompt cache lifetime ('off' = no cache_control markers)"
    )
    extra_headers: Dict[str, str] = Field(default_factory=dict, description="Extra HTTP headers")
    extra_body: Dict[str, Any] = Field(default_factory=dict, description="Extra JSON body fields")
    max_tool_iterations: int = Field(
        default=30, ge=1, le=TOOL_ITERATION_CEILING,
        description="Max MCP tool-loop iterations per turn",
    )
    max_continuations: int = Field(
        default=2, ge=0, le=CONTINUATION_CEILING,
        description="How many times a turn cut off at max_tokens may be continued (0 = never)",
    )
    allowed_mcp_servers: List[str] = Field(
        default_factory=list, description="List of MCP server keys this agent can access"
    )
    # 이 에이전트가 불러 사용할 수 있는 스킬 목록입니다 (`app/agents/skills.py`). 도구 서버 할당과 동일한
    # 에이전트 설정이므로 대화 스냅샷에 함께 보존됩니다. 스킬 내용과 활성화/비활성화 상태는 스냅샷에 고정되지 않습니다.
    allowed_skills: List[str] = Field(
        default_factory=list, description="Skill names (folders under skills.dir) this agent can load"
    )
    # 입력창에서 @멘션한 파일과 도구가 반환한 미디어 파일 중 이 에이전트가 원문 내용을 직접 수신할 형식(`app/agents/media.py`).
    # 비어 있으면 텍스트와 파일 경로만 전달받으며, 도구 서버 할당과 동일하게 대화 시작 시 스냅샷에 고정됩니다.
    allowed_modalities: List[Literal["image", "audio", "video", "document"]] = Field(
        default_factory=list,
        description="Input formats delivered to this agent's model as content: image | audio | video | document",
    )
    peer_consultation: PeerConsultationConfig = Field(default_factory=PeerConsultationConfig)
    # 토론 내 발언 순서와 진영 속성. 과거에는 전략 코드가 에이전트 키를 하드코딩하여 UI에서 새로 추가한 에이전트가
    # 항상 마지막 순서로 밀렸으나, 이제는 각 에이전트가 순서와 진영 속성을 직접 보유합니다.
    debate_priority: int = Field(
        default=DEFAULT_DEBATE_PRIORITY,
        ge=0,
        le=999,
        description="Speaking order within a round; lower speaks earlier. Ties keep conf.json order.",
    )
    debate_stance: Literal["proponent", "critic", "diagnostician", "neutral"] = Field(
        default="neutral",
        description=(
            "Role in debate strategies. "
            "proponent: proposes and implements | critic: challenges | "
            "diagnostician: reproduces with execution evidence | neutral: neither side"
        ),
    )
    sequential_thinking: SequentialThinkingConfig = Field(default_factory=SequentialThinkingConfig)
    decision_llm: DecisionLLMConfig = Field(default_factory=DecisionLLMConfig)
    # 이 에이전트가 사용하는 **단일 연결**에 동시에 보낼 수 있는 요청 수 상한입니다(ADR-056). 0이면 제한하지 않습니다.
    #
    # `app.llm_concurrency`는 서버 전체를 하나의 대기열로 제한합니다. 모델별 서버 사양이 다른 구성에서는 한 값으로
    # 맞추기 어렵습니다 — 단일 GPU에 띄운 모델은 한 번에 1건만 처리해야 하고, 옆의 대형 서버는 4건을 동시에 처리합니다.
    # 동일한 연결(모델·주소·키 일치)을 사용하는 요청끼리 대기열을 공유하며, 각 요청은 호출 에이전트의 상한을 기준으로
    # 슬롯 가용 여부를 판단합니다. 전역 `llm.max_concurrency`를 지정하면 별도 설정이 없는 에이전트가 이를 상속합니다.
    max_concurrency: int = Field(default=0, ge=0, description="Max concurrent requests on this agent's connection (0 = unlimited)")
    # `llm.fallback`이 켜져 있더라도 이 에이전트만은 대체 모델로 폴백하지 않도록 제한합니다. 해당 에이전트의
    # 프롬프트를 반드시 지정된 모델로만 전송해야 할 때 사용합니다(사내 모델 전용 데이터, 파인튜닝 모델 역할 등).
    allow_fallback: bool = Field(
        default=True, description="Allow llm.fallback to answer for this agent when its own connection fails"
    )
    system_prompt: str = Field(default="", description="Base system instructions")
    # 화면에서 지정하는 카드 외형. 비어 있으면 에이전트 키를 기준으로 색상과 아이콘을 결정하는
    # 기본 규칙(`style_for_agent`)이 적용됩니다.
    card_color: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("card_color", "color"),
        description="Agent card accent colour: '#rrggbb' or a Quasar palette name",
    )
    # 머티리얼 아이콘 이름(`'psychology'`) 또는 업로드된 이미지의 프로젝트 루트 기준 상대 경로
    # (`'data/agent_icons/coder-1a2b3c4d5e.png'`).
    icon: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("icon", "avatar", "icon_path"),
        description="Material icon name, or path to an uploaded icon image",
    )

    @field_validator("system_prompt", mode="before")
    @classmethod
    def _join_prompt_lines(cls, v: Any) -> Any:
        return join_text_lines(v)

    @field_validator("api_key", "api_base", "api_version", "provider", "card_color", "icon",
                     mode="before")
    @classmethod
    def _blank_to_none(cls, v: Any) -> Any:
        """Unresolved env vars ('${LLM_API_BASE}' with no value) resolve to '' -> treat as unset."""
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("api_base")
    @classmethod
    def _strip_trailing_slash(cls, v: Optional[str]) -> Optional[str]:
        return v.rstrip("/") if isinstance(v, str) else v

    @property
    def system2_is_live(self) -> bool:
        """True when the System 2 generative LLM has enough connection info to reach a real endpoint."""
        return system2_endpoint_known(self.model, self.api_base, self.api_key)

    @property
    def is_live(self) -> bool:
        """True when the agent has enough connection info to reach a real LLM endpoint."""
        if self.decision_llm.enabled:
            return self.decision_llm.is_live
        return self.system2_is_live

class TrialConfig(BaseModel):
    """다중 사용자 체험 모드 설정 (`trial`). 활성화하면 원격 방문자가 `/trial`에서 공식 템플릿으로 토론을 체험할 수 있습니다.

    관리자(루프백 접속 또는 접속 토큰 인증)는 모든 화면을 그대로 이용하며, 방문자는 이름과 PIN으로 로그인하여
    본인의 대화만 열람하고 도구 없이 템플릿 참여자로만 토론을 실행합니다 (`app/trial/`).
    """

    enabled: bool = Field(default=False)
    title: str = Field(default="MADO 체험")
    # 공식 템플릿 디렉터리 경로. 상대 경로이면 프로젝트 루트 기준입니다.
    templates_dir: str = Field(default="trial_templates")
    # 체험 화면 하단에 표시되는 안내 문구. 운영자가 대화 내역을 열람할 수 있음을 명시합니다.
    notice: str = Field(default="운영자가 대화 내용을 볼 수 있습니다. 대외비 문서는 올리지 마세요.")
    pin_min_length: int = Field(default=4, ge=4, le=32)
    # 시작 양식 입력란당 최대 글자 수 및 업로드 가능한 텍스트 파일 최대 크기(KB).
    max_input_chars: int = Field(default=30000, ge=1000)
    max_upload_kb: int = Field(default=200, ge=1, le=5000)
    # 방문자가 조정할 수 있는 템플릿 최대 라운드 수 상한.
    max_rounds: int = Field(default=4, ge=1, le=10)

class SkillsConfig(BaseModel):
    """스킬 설정(`skills`)입니다. 스킬 하나는 폴더 하나에 대응합니다 — `<dir>/<이름>/SKILL.md` (`app/agents/skills.py`).

    스킬 목록 자체는 설정 파일에 기록하지 않습니다. 폴더를 추가하거나 삭제하는 것이 곧 설치 및 삭제이며, 설정 파일에는
    스킬 폴더 경로와 비활성화할 스킬 목록만 관리합니다. 두 설정 모두 **진행 중인 대화 세션에도 다음 발언부터**
    즉시 적용됩니다 — MCP 서버 활성화/비활성화처럼 대화 스냅샷에 고정하지 않습니다.
    """

    # 스킬 폴더 경로입니다. 상대 경로인 경우 프로젝트 루트 기준입니다.
    dir: str = Field(default="skills")
    # 비활성화할 스킬의 이름 목록입니다. 목록에 없는 스킬은 활성화 상태로 유지되며, 폴더를 추가하면 즉시 사용할 수 있습니다.
    disabled: List[str] = Field(default_factory=list)

# 대부분의 발언에서 자주 쓰이는 핵심 도구 목록. 나머지 도구는 한 줄 요약 카탈로그로만 안내합니다.
# `read_text_file`은 `edit_file` 지침과도 연동되지만 읽기 전용 모드에서도 상시 필요하므로 함께 포함합니다.
DEFAULT_CORE_TOOLS = (
    "read_text_file", "list_directory", "search_files", "add_observations", "execute_python_code",
    "list_workspace_files", "git_status", "git_diff_unstaged",
)

class ToolLoadingConfig(BaseModel):
    """도구 스키마 지연 로딩 설정 모델 (`tool_loading`, `app/agents/llm/tool_loading.py`, ADR-039).

    MCP 도구 스키마의 중복 토큰 소비를 방지하기 위해, 핵심 도구만 우선 주입하고 나머지는
    `tools__load_tools` 카탈로그를 통한 동적 온디맨드 로딩으로 제공합니다. 진행 중인 세션에도 다음 발언부터 즉시 반영됩니다.
    """

    enabled: bool = Field(default=True, description="List rarely used MCP tools by one line instead of sending their schemas")
    core_tools: List[str] = Field(
        default_factory=lambda: list(DEFAULT_CORE_TOOLS),
        description="Tools whose schema is always sent: a tool name (git_log), a full name (git__git_log) or a server key (git)",
    )
    min_saving_tokens: int = Field(
        default=1000, ge=0,
        description="Send every schema unless the catalog saves at least this many tokens per request",
    )

class ToolOutputCompactionConfig(BaseModel):
    """도구 실행 관측 결과 압축 설정 모델 (`tool_output_compaction`, `app/agents/llm/tool_compaction.py`, ADR-040).

    오래된 대용량 파일 읽기 결과를 스텁으로 압축하여 컨텍스트 윈도우를 확보합니다. 프롬프트 메시지만 압축되며 DB 및 UI 기록은 원형을 보존합니다.
    """

    enabled: bool = Field(default=True, description="Replace stale large file reads in the tool loop with a short stub")
    stale_rounds: int = Field(
        default=3, ge=1,
        description="Tool rounds that must follow a file read before it may be compacted",
    )
    min_chars: int = Field(default=8000, ge=1000, description="File reads shorter than this are kept as they are")
    min_usage: float = Field(
        default=0.5, ge=0.0, le=1.0,
        description="Compact only when the speech uses this share of its context budget, so the prompt cache survives until then",
    )

class PluginsConfig(BaseModel):
    """외부 플러그인 아키텍처 설정 모델 (`plugins`, `app/services/plugins.py`, ADR-042).

    호스트 프로세스 권한으로 실행되는 외부 토론 전략 및 호스트 도구 플러그인 로드 경로를 구성합니다.
    서버 시작 시 1회 로드되며, 보안을 위해 플러그인 디렉터리는 도구 조작으로부터 보호됩니다 (`app.mcp.protected.protected_files`).
    """

    strategies_dir: str = Field(
        default="strategies",
        description="Folder scanned for debate strategy plugins. Relative to the project root; empty turns the scan off",
    )
    host_tools_dir: str = Field(
        default="host_tools",
        description="Folder scanned for host tool plugins. Relative to the project root; empty turns the scan off",
    )
    disabled: List[str] = Field(
        default_factory=list,
        description="Plugins not to import: a file or folder name without .py, or an entry point name",
    )

    @property
    def folders(self) -> Dict[str, Path]:
        """켜져 있는 플러그인 폴더 (`strategy`·`host_tool` → 절대 경로)."""
        found: Dict[str, Path] = {}
        for kind, raw in (("strategy", self.strategies_dir), ("host_tool", self.host_tools_dir)):
            text = (raw or "").strip()
            if text:
                path = Path(text).expanduser()
                found[kind] = path if path.is_absolute() else PROJECT_ROOT / path
        return found

# 스킬 도구의 접두사입니다 (`skills__load_skill`). MCP 도구와 동일한 `서버__도구` 형태이므로,
# 동일한 이름의 MCP 서버가 등록되면 도구 이름 충돌이 발생합니다.
SKILL_TOOL_PREFIX = "skills"

# 동료 자문 도구의 접두사입니다 (`peers__consult_agent`, `app/agents/consultation.py`). 실제 MCP 서버는 아니지만
# `allowed_mcp_servers`에 이 이름을 추가해 활성화하므로, 동일한 이름의 MCP 서버가 등록되면 도구명과 설정 키가 충돌합니다.
PEERS_TOOL_PREFIX = "peers"

# 사용자 질문 도구 접두사입니다 (`ask__ask_user`, app/agents/ask_user.py). 세션별로 설정 가능한 내장 도구이므로
# MCP 서버로 등록하지 않으나, 동일한 이름의 MCP 서버 등록 시 도구명 충돌을 방지하기 위해 예약어로 지정합니다.
ASK_TOOL_PREFIX = "ask"

# 도구 불러오기의 접두사입니다 (`tools__load_tools`, app/agents/llm/tool_loading.py). MCP 서버가 아니라 앱이
# 직접 처리하는 도구이므로, 동일한 이름의 MCP 서버 등록 시 도구명 충돌을 방지하기 위해 예약어로 지정합니다.
TOOL_LOADING_PREFIX = "tools"

# 필수 오케스트레이터 에이전트 키. 토론 진행과 최종 합성을 담당하는 에이전트가 `agents`에 이 키로 등록되어 있어야 합니다.
ORCHESTRATOR_KEY = "orchestrator"

# MCP 서버 이름으로 사용할 수 없는 예약어와 사유. 호스트 도구 플러그인의 접두사도 등록 시 여기에 추가됩니다
# (`app.agents.host_tools.register_host_tool`).
RESERVED_SERVER_NAMES = {
    SKILL_TOOL_PREFIX: f"스킬 도구 이름({SKILL_TOOL_PREFIX}__load_skill)",
    PEERS_TOOL_PREFIX: f"동료 자문 도구 이름({PEERS_TOOL_PREFIX}__consult_agent)",
    ASK_TOOL_PREFIX: f"사용자 질문 도구 이름({ASK_TOOL_PREFIX}__ask_user)",
    TOOL_LOADING_PREFIX: f"도구 불러오기 이름({TOOL_LOADING_PREFIX}__load_tools)",
}

class RootConfig(BaseModel):
    app: AppConfig = Field(default_factory=AppConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    mcp_servers: Dict[str, MCPServerConfig] = Field(default_factory=dict)
    agents: Dict[str, AgentConfig] = Field(default_factory=dict)
    tool_security: ToolSecurityConfig = Field(default_factory=ToolSecurityConfig)
    plan_approval: PlanApprovalConfig = Field(default_factory=PlanApprovalConfig)
    project_instructions: ProjectInstructionsConfig = Field(default_factory=ProjectInstructionsConfig)
    trial: TrialConfig = Field(default_factory=TrialConfig)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    tool_loading: ToolLoadingConfig = Field(default_factory=ToolLoadingConfig)
    tool_output_compaction: ToolOutputCompactionConfig = Field(default_factory=ToolOutputCompactionConfig)
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)

    # 환경 변수 치환 **전**의 `mcp_servers` 원본 딕셔너리. 런타임별 작업 공간 경로를 다르게 바인딩할 때
    # 이미 치환된 문자열을 역추적하는 대신 이 원본에 치환기를 다시 실행하여 정확한 경로를 생성합니다.
    raw_mcp_servers: Dict[str, Any] = Field(default_factory=dict, exclude=True)

    def mcp_servers_for_workspace(
        self, workspace: Path, extra_env: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, MCPServerConfig]:
        """`mcp_servers` 설정을 지정된 작업 공간 경로 기준으로 해석합니다.

        **`os.environ`은 변경하지 않습니다.** 전역 `WORKSPACE_DIR`을 직접 수정하면 서로 다른 작업 공간의
        런타임이 동시에 실행될 때 마지막 호출이 다른 런타임의 경로를 덮어쓰게 됩니다. 대신 치환기에
        작업 공간 오버라이드만 전달하고, 생성된 각 서버의 `env`에 `WORKSPACE_DIR`을 **명시적으로** 주입합니다.

        `extra_env`는 해당 런타임의 자식 프로세스에만 전달할 추가 환경 변수입니다(TMP, 샌드박스 네임스페이스 상한 등).
        치환 과정과 결과 `env` 양쪽에 반영되므로 conf.json에서 `${...}`로 참조하는 값도 런타임별로 분리할 수 있습니다.
        """
        overrides: Dict[str, str] = {"WORKSPACE_DIR": str(workspace)}
        overrides.update({k: str(v) for k, v in (extra_env or {}).items()})

        if self.raw_mcp_servers:
            resolved = resolve_env_vars(self.raw_mcp_servers, overrides)
            servers = {name: MCPServerConfig.model_validate(cfg) for name, cfg in resolved.items()}
        else:
            # 원본 딕셔너리가 없는 경우(단위 테스트에서 직접 생성한 설정 등)에는 다른 런타임에 영향을 주지 않도록 깊은 복사본을 사용합니다.
            servers = {name: cfg.model_copy(deep=True) for name, cfg in self.mcp_servers.items()}

        # 매니저는 활성화된 서버만 기동합니다 (`enabled_mcp_servers`와 동일한 기준).
        servers = {name: cfg for name, cfg in servers.items() if cfg.enabled}
        for cfg in servers.values():
            # 원격 서버는 로컬에서 기동하는 자식 프로세스가 아니므로 환경 변수를 주입하지 않습니다.
            if cfg.command:
                cfg.env = {**overrides, **cfg.env}
        return servers

    @model_validator(mode="before")
    @classmethod
    def apply_llm_defaults(cls, data: Any) -> Any:
        """Merges the global "llm" object into every agent that does not override a field.

        예외: 에이전트가 전역과 **다른 서버**(`api_base`의 scheme·host·port가 다름)를 지정했으면 전역 `api_key`를
        물려받지 않습니다. 전역 키는 전역 서버(또는 Provider)용으로 발급된 것이라, 로컬·LAN 서버로 보내면 키가 새어
        나갑니다. 그 서버에 전역 키가 필요하면 에이전트에 `"api_key": "${LLM_API_KEY}"`처럼 명시합니다.
        """
        if not isinstance(data, dict):
            return data

        llm_raw = data.get("llm") or {}
        agents_raw = data.get("agents") or {}
        if not isinstance(llm_raw, dict) or not llm_raw or not isinstance(agents_raw, dict):
            return data

        data = copy.deepcopy(data)
        llm_raw = data["llm"]
        agents_raw = data["agents"]
        global_server = _server_of(llm_raw)

        for agent_raw in agents_raw.values():
            if not isinstance(agent_raw, dict):
                continue
            own_server = _server_of(agent_raw)
            other_server = own_server is not None and own_server != global_server

            for field in INHERITABLE_LLM_FIELDS:
                if is_blank(llm_raw.get(field)):
                    continue
                if field == "api_key" and other_server:
                    continue
                group = next((g for g in _ALIAS_GROUPS if field in g), (field,))
                # An agent value that resolved to an empty string (unset env var) still inherits.
                if any(not is_blank(agent_raw.get(alias)) for alias in group):
                    continue
                agent_raw[field] = llm_raw[field]

            st_default = llm_raw.get("sequential_thinking")
            if isinstance(st_default, dict):
                merged = dict(st_default)
                st_agent = agent_raw.get("sequential_thinking")
                if isinstance(st_agent, dict):
                    merged.update(st_agent)
                agent_raw["sequential_thinking"] = merged

            dl_default = llm_raw.get("decision_llm")
            if isinstance(dl_default, dict):
                merged_dl = {k: v for k, v in dl_default.items() if not is_blank(v)}
                dl_agent = agent_raw.get("decision_llm")
                if isinstance(dl_agent, dict):
                    for k, v in dl_agent.items():
                        if not is_blank(v):
                            merged_dl[k] = v
                agent_raw["decision_llm"] = merged_dl

        return data

    @model_validator(mode="after")
    def validate_orchestrator_exists(self) -> "RootConfig":
        if ORCHESTRATOR_KEY not in self.agents:
            raise ValueError("Configuration must contain an \"agents.orchestrator\" definition.")
        if not self.agents[ORCHESTRATOR_KEY].enabled:
            raise ValueError("The \"agents.orchestrator\" agent cannot be disabled (enabled: false).")
        return self

    @model_validator(mode="after")
    def validate_reserved_server_names(self) -> "RootConfig":
        for name in self.mcp_servers:
            if name in RESERVED_SERVER_NAMES:
                raise ValueError(
                    f"\"mcp_servers.{name}\" cannot be used: it is reserved as {RESERVED_SERVER_NAMES[name]}. "
                    f"Rename the MCP server."
                )
        return self

    @property
    def enabled_agents(self) -> Dict[str, AgentConfig]:
        return {k: v for k, v in self.agents.items() if v.enabled}

    @property
    def enabled_mcp_servers(self) -> Dict[str, MCPServerConfig]:
        return {k: v for k, v in self.mcp_servers.items() if v.enabled}

# 에이전트 키와 MCP 서버 이름의 허용 패턴. JSON 키는 임의 문자열을 허용하지만, 이 이름들은
# 도구 식별자의 접두사로도 사용되므로 영문·숫자·밑줄·하이픈으로 제한하고, 숫자나 하이픈으로 시작하지 못하게 합니다.
BARE_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
