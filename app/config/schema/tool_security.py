"""`tool_security` 섹션: 도구 보안 모드, 기본 거부·고정 묻기 규칙, 외부 내용 출처, 에이전트별 추가 제한."""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.common.tool_rules import parse_rules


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
    # 실행 결과를 외부 콘텐츠로 취급할 로컬 도구·명령 목록 (`mcp(서버/도구)`, `mcp(서버)`, `cmd(명령)`).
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
        wrong = [rule.text for rule in parse_rules(rules) if rule.kind not in ("mcp", "cmd")]
        if wrong:
            raise ValueError(
                f"untrusted_sources에는 `mcp(서버/도구)` 또는 `cmd(명령)` 규칙만 지정할 수 있습니다: {', '.join(wrong)}"
            )
        return rules
