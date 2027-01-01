"""기능 하나를 켜고 끄는 작은 최상위 섹션들: `plan_approval`, `project_instructions`, `trial`, `skills`,
`tool_loading`, `tool_output_compaction`, `plugins`.

모두 **지금의** 설정을 읽는 섹션입니다. 대화 스냅샷에 고정되지 않으므로 진행 중인 대화에도 다음 턴(또는 발언)부터 반영됩니다.
"""

from pathlib import Path
from typing import Dict, List

from pydantic import BaseModel, Field

from app.common.paths import PROJECT_ROOT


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


class WebhooksConfig(BaseModel):
    """헤드리스 API 턴 완료·승인 대기 비동기 웹훅 발송 설정 (`webhooks`).

    SSRF 방어를 위해 기본값은 꺼져 있으며(`enabled=False`), `allowed_hosts`에 명시된 호스트로만
    발송합니다. 시크릿은 `conf.json`에 평문으로 적지 말고 `${MADO_WEBHOOK_SECRET:-}` 참조를 사용합니다.
    """

    enabled: bool = Field(
        default=False,
        description="Enable outbound webhook delivery for headless turns (default off).",
    )
    allowed_hosts: List[str] = Field(
        default_factory=list,
        description="Allowed destination host patterns (exact host, parent domain, or * glob).",
    )
    secret: str = Field(
        default="",
        description="Optional HMAC-SHA256 signing secret (sent as X-MADO-Signature-256).",
    )
    timeout_seconds: float = Field(
        default=10.0, ge=1.0, le=60.0,
        description="HTTP timeout per webhook attempt in seconds.",
    )
    notify_waiting: bool = Field(
        default=True,
        description="Also emit waiting_for_human notifications when human approval/input is requested.",
    )
