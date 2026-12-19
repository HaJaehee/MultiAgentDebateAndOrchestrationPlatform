import logging
import zlib
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import quote
from pydantic import BaseModel, Field
from app.config import (
    DEFAULT_DEBATE_PRIORITY,
    AgentConfig,
    DecisionLLMConfig,
    PeerConsultationConfig,
    SequentialThinkingConfig,
    resolve_agent_icon,
    system2_endpoint_known,
)
from app.common.names import ORCHESTRATOR_KEY
from app.common.paths import PROJECT_ROOT

logger = logging.getLogger(__name__)

# Color and avatar mappings for UI styling
AGENT_STYLE_MAP: Dict[str, Dict[str, str]] = {
    "orchestrator": {"avatar": "forum", "color": "indigo-8", "badge_color": "#3f51b5"},
    "architect": {"avatar": "account_tree", "color": "teal-8", "badge_color": "#009688"},
    "coder": {"avatar": "code", "color": "deep-purple-8", "badge_color": "#673ab7"},
    "critic": {"avatar": "security", "color": "amber-9", "badge_color": "#ff8f00"},
    "diagnostician": {"avatar": "biotech", "color": "cyan-8", "badge_color": "#0097a7"},
    "user": {"avatar": "chat_bubble", "color": "blue-grey-8", "badge_color": "#607d8b"},
}

DEFAULT_STYLE = {"avatar": "smart_toy", "color": "primary", "badge_color": "#1976d2"}

# 화면에서 추가한 에이전트는 위 기본 표에 없습니다. 모두 같은 회색 로봇 아이콘으로 표시되면
# 토론 피드에서 발언자를 색상으로 구분할 수 없으므로, 에이전트 키를 기준으로 색상을 자동
# 배정합니다. 동일한 키는 언제 어느 프로세스에서든 같은 색상이어야 하므로 실행마다 값이
# 달라지는 파이썬 내장 `hash` 대신 `crc32`를 사용합니다.
CUSTOM_STYLE_PALETTE: List[Dict[str, str]] = [
    {"avatar": "psychology", "color": "cyan-8", "badge_color": "#0097a7"},
    {"avatar": "insights", "color": "pink-8", "badge_color": "#c2185b"},
    {"avatar": "science", "color": "light-green-8", "badge_color": "#689f38"},
    {"avatar": "travel_explore", "color": "orange-9", "badge_color": "#ef6c00"},
    {"avatar": "gavel", "color": "brown-7", "badge_color": "#6d4c41"},
    {"avatar": "diversity_3", "color": "deep-orange-8", "badge_color": "#e64a19"},
]


# 화면에서 선택할 수 있는 카드 색상. 선택한 값은 그대로 conf.json의 `card_color`에 저장되며,
# NiceGUI는 '#'으로 시작하는 값을 CSS 색상으로 그대로 사용하므로 팔레트 외 색상을 직접
# 지정해도 동일한 경로로 처리됩니다.
CARD_COLOR_CHOICES: List[Dict[str, str]] = [
    {"label": "인디고", "hex": "#3f51b5"},
    {"label": "청록", "hex": "#009688"},
    {"label": "보라", "hex": "#673ab7"},
    {"label": "호박", "hex": "#ff8f00"},
    {"label": "시안", "hex": "#0097a7"},
    {"label": "자홍", "hex": "#c2185b"},
    {"label": "연두", "hex": "#689f38"},
    {"label": "주황", "hex": "#ef6c00"},
    {"label": "갈색", "hex": "#6d4c41"},
    {"label": "진홍", "hex": "#e64a19"},
    {"label": "청회색", "hex": "#607d8b"},
    {"label": "파랑", "hex": "#1976d2"},
]

# 화면에서 선택할 수 있는 머티리얼 아이콘 목록. 별도 이미지를 업로드하지 않을 때 사용합니다.
ICON_CHOICES: List[str] = [
    "forum", "account_tree", "code", "security", "psychology", "insights",
    "science", "travel_explore", "gavel", "diversity_3", "smart_toy", "biotech",
    "calculate", "design_services", "engineering", "fact_check", "hub",
    "lightbulb", "manage_search", "policy", "query_stats", "rocket_launch",
    "school", "support_agent", "terminal", "verified",
]

# Quasar 색상 이름 -> 실제 HEX 색상 매핑. 테두리처럼 CSS로 직접 지정해야 하는 곳에
# 사용합니다 (Quasar 색상 이름은 클래스이므로 인라인 스타일에 직접 쓸 수 없습니다).
QUASAR_HEX: Dict[str, str] = {
    style["color"]: style["badge_color"]
    for style in list(AGENT_STYLE_MAP.values()) + CUSTOM_STYLE_PALETTE + [DEFAULT_STYLE]
}

# 업로드한 아이콘 이미지를 서빙하는 라우트. 파일을 찾지 못하면 기본 아이콘을 대신
# 반환하므로 아바타가 깨진 이미지로 표시되지 않습니다.
ICON_ROUTE = "/agent-icon"

def icon_url(path_value: str) -> str:
    """conf.json에 지정된 아이콘 경로를 브라우저가 요청할 수 있는 URL로 변환합니다."""
    return f"{ICON_ROUTE}?src={quote(str(path_value), safe='')}"


def _avatar_value(key: str, icon: Optional[str], fallback: str) -> str:
    """`ui.avatar()`에 전달할 값을 반환합니다. 이미지 파일이면 `'img:...'`, 아니면 머티리얼 아이콘 이름입니다.

    폴백 처리를 이곳 한곳에 모아 둡니다. 이미지를 지정했으나 파일이 없는 경우 —
    삭제되었거나, 경로가 잘못되었거나, 설정 파일만 다른 PC로 옮긴 경우 — 키 기준으로
    정해지는 기본 아이콘으로 자동 대체하여 화면이 깨지지 않게 합니다.
    """
    raw = (icon or "").strip()
    if not raw:
        return fallback

    resolved = resolve_agent_icon(raw)
    if resolved is not None:
        try:
            resolved.relative_to(PROJECT_ROOT)
        except ValueError:
            # 임의 파일 읽기 경로로 악용되지 않도록 프로젝트 외부 파일은 제공하지 않고 기본 아이콘으로 대체합니다.
            logger.warning(
                "Agent '%s' icon '%s' is outside the project folder; using the default icon.",
                key, raw,
            )
            return fallback
        return f"img:{icon_url(raw)}"

    if "/" in raw or "\\" in raw or "." in raw:
        # 이미지 경로 형태이지만 파일을 찾지 못한 경우, 머티리얼 아이콘 이름으로 쓸 수 없으므로
        # 빈 아바타 대신 기본 아이콘을 사용합니다.
        logger.warning("Agent '%s' icon '%s' could not be found; using the default icon.", key, raw)
        return fallback

    return raw  # 머티리얼 아이콘 이름


def style_for_agent(
    key: str, card_color: Optional[str] = None, icon: Optional[str] = None
) -> Dict[str, str]:
    """에이전트 카드에 적용할 아바타 및 색상 스타일을 반환합니다.

    `card_color`와 `icon`은 conf.json에서 사용자가 지정한 값입니다. 지정하지 않으면
    에이전트 키에 따라 기본 스타일 표 또는 팔레트에서 결정됩니다.
    """
    base = AGENT_STYLE_MAP.get(key)
    if base is None:
        base = (
            DEFAULT_STYLE if not key
            else CUSTOM_STYLE_PALETTE[zlib.crc32(key.encode("utf-8")) % len(CUSTOM_STYLE_PALETTE)]
        )

    style = dict(base)
    style["avatar"] = _avatar_value(key, icon, base["avatar"])

    chosen = (card_color or "").strip()
    if chosen:
        style["color"] = chosen
        style["badge_color"] = QUASAR_HEX.get(chosen, chosen)
    return style


class Agent(BaseModel):
    key: str
    name: str
    role: str
    enabled: bool = True
    model: str = "openai/gpt-4o"
    api_key: Optional[str] = ""
    api_base: Optional[str] = None
    api_version: Optional[str] = None
    provider: Optional[str] = None
    temperature: float = 0.7
    top_p: Optional[float] = None
    max_tokens: int = 4096
    max_context_window: int = 128000
    timeout: Optional[float] = None
    num_retries: int = 0
    drop_params: bool = True
    # Claude 연동 프롬프트 캐시 마커 설정 (`app/agents/llm/prompt_cache.py`). 캐시 수명(TTL)을 지정하며 `"off"`이면 비활성화됩니다.
    prompt_cache: Literal["off", "5m", "1h"] = "5m"
    extra_headers: Dict[str, str] = Field(default_factory=dict)
    extra_body: Dict[str, Any] = Field(default_factory=dict)
    max_tool_iterations: int = 30
    max_continuations: int = 2
    # 이 에이전트가 사용하는 단일 연결에 동시에 보낼 수 있는 요청 수 상한입니다. 0이면 제한하지 않습니다 (`app/agents/llm/gate.py`).
    max_concurrency: int = 0
    allowed_mcp_servers: List[str] = Field(default_factory=list)
    allowed_skills: List[str] = Field(default_factory=list)
    # 파일 내용을 직접 수신할 입력 모달리티 목록 (`app/agents/media.py`). 비어 있으면 텍스트와 파일 경로만 수신합니다.
    allowed_modalities: List[str] = Field(default_factory=list)
    allow_peer_consultation: bool = False
    # 이 에이전트가 동료 자문(peers)을 요청할 때의 대상과 도구 호출 상한 (`PeerConsultationConfig`).
    peer_consultation: PeerConsultationConfig = Field(default_factory=PeerConsultationConfig)
    # 토론 내 발언 순서와 진영 설정. 에이전트 키를 하드코딩하던 기존 방식 대신 전략이 이 값을 기준으로 순서와 진영을 결정합니다.
    debate_priority: int = DEFAULT_DEBATE_PRIORITY
    debate_stance: Literal["proponent", "critic", "diagnostician", "neutral"] = "neutral"
    sequential_thinking: SequentialThinkingConfig = Field(default_factory=SequentialThinkingConfig)
    decision_llm: DecisionLLMConfig = Field(default_factory=DecisionLLMConfig)
    # 개별 연결 실패 시 전역 기본 모델로 폴백을 허용할지 여부 (`llm.fallback`, ADR-030).
    allow_fallback: bool = True
    system_prompt: str = ""
    # conf.json에 기록된 원본 외형 설정. 설정 파일 저장이나 세션 스냅샷 생성 시 이 값을 사용합니다.
    card_color: Optional[str] = None
    icon: Optional[str] = None
    # 위 두 값을 UI에서 바로 사용할 수 있도록 변환한 값. `avatar`는 머티리얼 아이콘 이름
    # 또는 `'img:...'`이고, `badge_color`는 테두리 등 CSS 인라인 스타일에 쓰는 실제 색상값입니다.
    avatar: str = "forum"
    color: str = "primary"
    badge_color: str = "#1976d2"

    @property
    def has_custom_appearance(self) -> bool:
        """사용자가 색상이나 아이콘을 직접 지정했는지 여부. 카드 테두리 색상 적용 여부를 결정합니다."""
        return bool((self.card_color or "").strip() or (self.icon or "").strip())

    @property
    def uses_decision_llm(self) -> bool:
        """System 1 결정 LLM(Jev/Laya 등) 옵션이 활성화되어 있는지 여부."""
        return bool(self.decision_llm.enabled)

    @property
    def speaks_with_system1(self) -> bool:
        """전문가가 System 1 으로 발언하는지 여부. 도구 없이 고정 세 질문에만 답하며 글을 쓰지 않습니다.

        오케스트레이터는 System 1 을 진행 판단에만 쓰고 발언은 System 2 로 하므로 제외합니다.
        """
        return bool(self.decision_llm.enabled) and self.key != ORCHESTRATOR_KEY

    @property
    def display_model(self) -> str:
        """카드 및 폴백 안내에 표시할 활성 모델 식별자."""
        if self.decision_llm.enabled and self.key != ORCHESTRATOR_KEY:
            return self.decision_llm.label
        return self.model

    @property
    def system2_is_live(self) -> bool:
        """System 2 생성형 LLM 엔드포인트의 연결 정보가 설정되어 있는지 여부 (`config.system2_endpoint_known`)."""
        return system2_endpoint_known(self.model, self.api_base, self.api_key)

    @property
    def is_live(self) -> bool:
        """True when the agent has enough connection info to reach a real LLM endpoint.

        False이면 발언 차례에 `LLMUnavailableError`가 발생하며, 임의의 대체 응답은 생성하지 않습니다.
        """
        if not self.decision_llm.enabled:
            return self.system2_is_live
        if self.key == ORCHESTRATOR_KEY:
            return self.system2_is_live and self.decision_llm.is_live
        return self.decision_llm.is_live

    @property
    def endpoint_label(self) -> str:
        """Short human-readable endpoint description for the UI."""
        if self.decision_llm.enabled and self.key != ORCHESTRATOR_KEY:
            return self.decision_llm.endpoint_label
        if self.api_base:
            return self.api_base
        return "provider default endpoint" if self.system2_is_live else "no endpoint configured"

    @classmethod
    def from_config(cls, key: str, cfg: AgentConfig) -> "Agent":
        style = style_for_agent(key, cfg.card_color, cfg.icon)
        return cls(key=key, **cfg.model_dump(), **style)
