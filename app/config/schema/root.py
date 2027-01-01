"""conf.json 전체 (`RootConfig`): 섹션들을 모으고, 섹션을 넘나드는 규칙을 검증합니다.

- 전역 `llm` 을 에이전트에 물려주기 (`llm.apply_llm_defaults`)
- `agents.orchestrator` 는 있어야 하고 끌 수 없음
- MCP 서버 이름은 내장 서버 이름과 겹칠 수 없음
- 작업 공간마다 `mcp_servers` 를 다시 해석하기 (`mcp_servers_for_workspace`)
"""

import re
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from pydantic import BaseModel, Field, model_validator

from app.common.names import ORCHESTRATOR_KEY, RESERVED_SERVER_NAMES
from app.config.env import resolve_env_vars
from app.config.schema.agent import AgentConfig
from app.config.schema.features import (
    PlanApprovalConfig,
    PluginsConfig,
    ProjectInstructionsConfig,
    SkillsConfig,
    ToolLoadingConfig,
    ToolOutputCompactionConfig,
    TrialConfig,
    WebhooksConfig,
)
from app.config.schema.llm import LLMConfig, apply_llm_defaults
from app.config.schema.mcp import MCPServerConfig
from app.config.schema.server import AppConfig
from app.config.schema.tool_security import ToolSecurityConfig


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
    webhooks: WebhooksConfig = Field(default_factory=WebhooksConfig)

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
        """전역 `llm` 을 덮어쓰지 않은 에이전트에 물려줍니다 (`app.config.schema.llm.apply_llm_defaults`)."""
        return apply_llm_defaults(data)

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
