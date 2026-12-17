"""`llm` 섹션: 전역 LLM 기본값, 연결 실패 시 폴백, 단계별 사고, 도구 루프·이어쓰기 상한.

에이전트가 전역 `llm` 을 물려받는 규칙(`apply_llm_defaults`)도 여기 둡니다. `RootConfig` 가 검증 전에 부릅니다.
"""

import copy
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple
from urllib.parse import urlparse

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from app.config.env import join_text_lines
from app.config.schema.decision import DecisionLLMConfig


DEFAULT_SEQUENTIAL_THINKING_PROMPT = """[Sequential Thinking Protocol]
최종 답변을 작성하기 전에, 문제를 최대 {max_steps}단계로 나누어 순차적으로 사고하세요.
- `Thought 1..N` 형식으로 각 단계를 명시하고, 각 단계에서는 직전 단계의 결론을 근거로 다음 논리를 전개합니다.
- 중간에 가정이 틀렸다고 판단되면 `Revision of Thought K:`로 해당 단계를 수정한 뒤 진행하세요.
- 도구(MCP)가 필요한 단계에서는 먼저 도구를 호출해 사실을 검증한 후 다음 단계로 넘어가세요.
- 사고가 끝나면 `---` 구분선 뒤에 `## 최종 결론`을 두고, 그 아래에는 사고 과정이 아닌 결과물만 작성하세요."""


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


def apply_llm_defaults(data: Any) -> Any:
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
