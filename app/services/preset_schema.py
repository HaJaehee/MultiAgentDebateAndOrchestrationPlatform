"""토론 프리셋(Debate Preset) 스키마·비밀 제거·탐색·JSON 검증 (ADR-072).

프리셋은 `data/presets/<preset_id>.json`에 저장되는 쟁점별 작업 프로파일입니다.
에이전트 풀 구성(순서·진영·도구·스킬·모달리티·동료자문·프롬프트), 도구 권한, 토론 방식을
한 번에 저장하고 전환하며, 비밀값(`api_key`·`api_base`·`extra_headers` 등)과 전역
`tool_security.allow`는 스키마 차원에서 원천 차단합니다.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Set, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.common.errors import UserInputError
from app.common.paths import DATA_DIR
from app.common.tool_rules import parse_rules
from app.config import (
    BARE_KEY_PATTERN,
    DEBATE_STANCES,
    INPUT_MODALITIES,
    SKILL_NAME_PATTERN,
    strip_comment_keys,
)
from app.mcp.policy import MODES as TOOL_MODES
from app.orchestration import completion_gate
from app.orchestration.strategies import DEFAULT_STRATEGY, STRATEGY_MAP

PRESETS_DIR = DATA_DIR / "presets"
BACKUP_FILENAME = "_last_before_load.json"
PRESET_SCHEMA_VERSION = 1
MAX_PRESET_BYTES = 1 * 1024 * 1024

_PRESET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

FORBIDDEN_SECRET_FIELDS = frozenset({
    "api_key", "api_base", "api_url", "base_url", "api_version",
    "provider", "custom_llm_provider", "extra_headers",
})


def presets_dir() -> Path:
    """프리셋 저장 디렉터리. 테스트에서 monkeypatch할 수 있습니다."""
    return PRESETS_DIR


def backup_path() -> Path:
    """직전 구성 자동 백업 파일 경로."""
    return presets_dir() / BACKUP_FILENAME


class PresetAgentDecisionLLM(BaseModel):
    """System 1 결정 모델 설정 (비밀키·엔드포인트 제외)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    backend: str = ""
    model: str = ""
    threshold: Optional[float] = None
    timeout: Optional[float] = None


class PresetAgentSpec(BaseModel):
    """프리셋에 저장되는 에이전트 한 명의 구성 (비밀·엔드포인트 필드 금지)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    role: str
    enabled: bool = True
    debate_priority: int = 100
    debate_stance: str = "neutral"
    allowed_mcp_servers: List[str] = Field(default_factory=list)
    allowed_skills: List[str] = Field(default_factory=list)
    allowed_modalities: List[str] = Field(default_factory=list)
    peer_consultation: Optional[Dict[str, Any]] = None
    temperature: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(default=None, gt=0)
    card_color: str = ""
    icon: str = ""
    system_prompt: str = ""
    model: Optional[str] = None
    decision_llm: Optional[PresetAgentDecisionLLM] = None

    @field_validator("debate_stance")
    @classmethod
    def _check_stance(cls, v: str) -> str:
        s = (v or "neutral").strip()
        if s not in DEBATE_STANCES:
            raise ValueError(f"지원되지 않는 debate_stance 입니다: {v}")
        return s

    @field_validator("allowed_modalities")
    @classmethod
    def _check_modalities(cls, v: List[str]) -> List[str]:
        cleaned = [str(m).strip().lower() for m in (v or []) if str(m or "").strip()]
        bad = [m for m in cleaned if m not in INPUT_MODALITIES]
        if bad:
            raise ValueError(f"지원되지 않는 모달리티입니다: {', '.join(bad)}")
        return list(dict.fromkeys(cleaned))


class PresetDebateConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy: str = DEFAULT_STRATEGY
    graph_id: str = ""
    max_rounds: int = Field(default=3, ge=1, le=10)
    round_mode: str = completion_gate.ROUND_MODE_FIXED
    safety_max_rounds: int = Field(
        default=completion_gate.DEFAULT_SAFETY_MAX_ROUNDS,
        ge=completion_gate.MIN_SAFETY_MAX_ROUNDS,
        le=completion_gate.MAX_SAFETY_MAX_ROUNDS,
    )
    parallel_limit: int = Field(default=3, ge=1, le=10)
    converge_early: bool = True
    token_budget: int = Field(default=0, ge=0)
    ask_user: bool = True
    project_instructions: bool = True
    sub_debates: bool = False
    sub_debate_rounds: int = Field(default=2, ge=1, le=5)
    tool_mode: str = ""
    custom_instructions: str = ""

    @field_validator("strategy")
    @classmethod
    def _check_strategy(cls, v: str) -> str:
        name = (v or "").strip()
        if name not in STRATEGY_MAP:
            raise ValueError(f"지원되지 않는 토론 전략입니다: {v}")
        return name

    @field_validator("round_mode")
    @classmethod
    def _check_round_mode(cls, v: str) -> str:
        mode = (v or completion_gate.ROUND_MODE_FIXED).strip().lower()
        if mode not in completion_gate.ROUND_MODES:
            raise ValueError(f"지원되지 않는 round_mode 입니다: {v}")
        return mode

    @field_validator("tool_mode")
    @classmethod
    def _check_tool_mode(cls, v: str) -> str:
        mode = (v or "").strip()
        if mode and mode not in TOOL_MODES:
            raise ValueError(f"지원되지 않는 tool_mode 입니다: {v}")
        return mode


class PresetAgentSecurity(BaseModel):
    """에이전트별 도구 보안 강화 설정 (`allow` 금지)."""

    model_config = ConfigDict(extra="forbid")

    mode: Optional[Literal["read_only", "default", "review", "auto"]] = None
    deny: List[str] = Field(default_factory=list)
    ask: List[str] = Field(default_factory=list)

    @field_validator("deny", "ask")
    @classmethod
    def _check_rules(cls, v: List[str]) -> List[str]:
        cleaned = [str(item).strip() for item in (v or []) if str(item or "").strip()]
        parse_rules(cleaned)
        return list(dict.fromkeys(cleaned))


class PresetSecurityTighten(BaseModel):
    """전역 보안 강화 전용 규칙 (`allow` 금지)."""

    model_config = ConfigDict(extra="forbid")

    deny: List[str] = Field(default_factory=list)
    ask: List[str] = Field(default_factory=list)
    untrusted_sources: List[str] = Field(default_factory=list)

    @field_validator("deny", "ask", "untrusted_sources")
    @classmethod
    def _check_rules(cls, v: List[str]) -> List[str]:
        cleaned = [str(item).strip() for item in (v or []) if str(item or "").strip()]
        parse_rules(cleaned)
        return list(dict.fromkeys(cleaned))


class PresetToolingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mcp_enabled: List[str] = Field(default_factory=list)
    skills_enabled: List[str] = Field(default_factory=list)
    agent_tool_security: Dict[str, PresetAgentSecurity] = Field(default_factory=dict)
    security_tighten: PresetSecurityTighten = Field(default_factory=PresetSecurityTighten)
    session_tool_grants: List[str] = Field(default_factory=list)
    session_tool_denials: List[str] = Field(default_factory=list)

    @field_validator("session_tool_grants", "session_tool_denials")
    @classmethod
    def _check_session_rules(cls, v: List[str]) -> List[str]:
        cleaned = [str(item).strip() for item in (v or []) if str(item or "").strip()]
        parse_rules(cleaned)
        return list(dict.fromkeys(cleaned))

    @field_validator("skills_enabled")
    @classmethod
    def _check_skills(cls, v: List[str]) -> List[str]:
        cleaned = [str(s).strip() for s in (v or []) if str(s or "").strip()]
        for s in cleaned:
            if not SKILL_NAME_PATTERN.fullmatch(s):
                raise ValueError(f"올바른 스킬 이름이 아닙니다: {s!r}")
        return list(dict.fromkeys(cleaned))


class PresetRosterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_agents: List[str] = Field(default_factory=list)
    pool_mode: Literal["overlay", "exclusive"] = "overlay"
    agents: Dict[str, PresetAgentSpec] = Field(default_factory=dict)

    @field_validator("agents")
    @classmethod
    def _check_agent_keys(cls, v: Dict[str, PresetAgentSpec]) -> Dict[str, PresetAgentSpec]:
        for key in v:
            if not BARE_KEY_PATTERN.fullmatch(key):
                raise ValueError(f"올바른 에이전트 키가 아닙니다: {key!r}")
        return v


class DebatePreset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = PRESET_SCHEMA_VERSION
    id: str
    name: str
    description: str = ""
    category: str = "일반"
    tags: List[str] = Field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    include_models: bool = False
    starter_prompt: str = ""

    debate: PresetDebateConfig = Field(default_factory=PresetDebateConfig)
    tooling: PresetToolingConfig = Field(default_factory=PresetToolingConfig)
    roster: PresetRosterConfig = Field(default_factory=PresetRosterConfig)

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        text = (v or "").strip()
        if not _PRESET_ID_RE.fullmatch(text):
            raise ValueError(f"프리셋 ID는 영소문자·숫자·밑줄·하이픈(1~64자)만 허용합니다: {v!r}")
        return text

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        text = (v or "").strip()
        if not text:
            raise ValueError("프리셋 이름은 비어 있을 수 없습니다.")
        return text[:120]


@dataclass(frozen=True)
class PresetIssue:
    file: str
    message: str


@dataclass(frozen=True)
class PresetCatalog:
    presets: Tuple[DebatePreset, ...] = ()
    issues: Tuple[PresetIssue, ...] = ()

    def get(self, preset_id: str) -> Optional[DebatePreset]:
        for p in self.presets:
            if p.id == preset_id:
                return p
        return None


def slugify_preset_id(name: str, existing_ids: Sequence[str] = ()) -> str:
    """사람이 입력한 프리셋 이름에서 안전한 고유 ID를 생성합니다."""
    stem = re.sub(r"[^a-z0-9_-]+", "-", (name or "").strip().lower()).strip("-_")[:48]
    if not stem or not stem[0].isalnum():
        stem = "preset"
    taken: Set[str] = set(existing_ids)
    if stem not in taken:
        return stem
    idx = 2
    while f"{stem}-{idx}" in taken:
        idx += 1
    return f"{stem}-{idx}"


def parse_preset_json(raw_bytes: bytes) -> DebatePreset:
    """외부 공유/업로드된 프리셋 JSON 바이트를 검증해 `DebatePreset`으로 반환합니다."""
    if not raw_bytes:
        raise UserInputError("프리셋 JSON 파일이 비어 있습니다.")
    if len(raw_bytes) > MAX_PRESET_BYTES:
        raise UserInputError("프리셋 JSON 크기가 상한(1MB)을 초과했습니다.")
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UserInputError(f"프리셋 JSON 문법 오류: {exc}") from exc
    if not isinstance(data, dict):
        raise UserInputError("프리셋 JSON 최상위는 객체여야 합니다.")
    try:
        return DebatePreset.model_validate(strip_comment_keys(data))
    except ValidationError as exc:
        first = exc.errors(include_input=False)[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        raise UserInputError(f"프리셋 형식이 올바르지 않습니다 ({where}): {first.get('msg')}") from None


def scan_presets(directory: Optional[Path] = None) -> PresetCatalog:
    """`data/presets/*.json`을 스캔합니다 (`_`로 시작하는 내부 백업 제외, 손상 파일 격리)."""
    root = directory or presets_dir()
    if not root.is_dir():
        return PresetCatalog()
    presets: List[DebatePreset] = []
    issues: List[PresetIssue] = []
    for path in sorted(root.glob("*.json"), key=lambda p: p.name.casefold()):
        if path.name.startswith("_"):
            continue
        try:
            preset = parse_preset_json(path.read_bytes())
            if preset.id != path.stem:
                raise UserInputError(f"프리셋 ID('{preset.id}')가 파일명('{path.stem}')과 다릅니다.")
            presets.append(preset)
        except (OSError, UserInputError) as exc:
            issues.append(PresetIssue(file=path.name, message=str(exc)))
    presets.sort(key=lambda p: (p.updated_at or p.created_at, p.name.casefold()), reverse=True)
    return PresetCatalog(presets=tuple(presets), issues=tuple(issues))
