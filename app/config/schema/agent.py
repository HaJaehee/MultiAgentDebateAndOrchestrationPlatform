"""`agents.<키>` 섹션: 에이전트 하나 — 모델 연결, 도구·스킬·입력 형식, 발언 순서와 진영, 동료 자문, 카드 외형."""

from typing import Any, Dict, List, Literal, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from app.config.env import join_text_lines
from app.config.schema.decision import DecisionLLMConfig
from app.config.schema.llm import CONTINUATION_CEILING, TOOL_ITERATION_CEILING, SequentialThinkingConfig


# 발언 순서를 별도로 지정하지 않은 에이전트의 기본 우선순위. 동일한 값을 가지므로 안정 정렬을 통해
# conf.json에 선언된 순서가 그대로 유지되며, 화면에서 순서를 변경하면 10, 20, 30... 단위로 기록됩니다.
DEFAULT_DEBATE_PRIORITY = 100

DEBATE_PRIORITY_STEP = 10

DEBATE_STANCES = ("proponent", "critic", "diagnostician", "neutral")

# 에이전트가 파일 내용을 직접 받을 수 있는 입력 형식 (`AgentConfig.allowed_modalities`, ADR-035).
INPUT_MODALITIES = ("image", "audio", "video", "document")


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
