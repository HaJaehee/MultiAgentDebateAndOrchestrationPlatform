"""`app` 섹션: 서버 주소·포트, DB 연결과 연결 풀, 서버 전체의 LLM 동시 요청 상한."""

from typing import Any

from pydantic import BaseModel, Field, field_validator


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
