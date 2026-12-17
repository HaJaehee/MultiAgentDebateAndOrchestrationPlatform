"""`mcp_servers.<이름>` 섹션: MCP 서버 하나 (로컬 프로세스 또는 원격 주소)."""

from typing import Dict, List, Literal

from pydantic import BaseModel, Field, model_validator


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
