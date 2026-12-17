"""conf.json 스키마 (Pydantic). 최상위 섹션마다 모듈 하나입니다.

- `server` — `app`: 주소·포트, DB 와 연결 풀, LLM 동시 요청 상한
- `llm` — `llm`: 전역 LLM 기본값, 폴백, 단계별 사고, 도구 루프·이어쓰기 상한, 에이전트가 물려받는 규칙
- `decision` — `decision_llm`: System 1 결정 LLM 과 백엔드 이름 규칙
- `agent` — `agents.<키>`: 에이전트 하나, 발언 순서·진영, 동료 자문, 서브 토론 라운드
- `mcp` — `mcp_servers.<이름>`: MCP 서버 하나
- `tool_security` — `tool_security`: 보안 모드와 규칙
- `features` — 기능을 켜고 끄는 작은 섹션들 (계획 승인, AGENTS.md, 체험, 스킬, 도구 지연 로딩, 관측 압축, 플러그인)
- `root` — `RootConfig`: 섹션을 모으고 섹션을 넘나드는 규칙을 검증

설정 패키지 밖에서는 `app.config` 가 내보내는 이름을 씁니다. 패키지 안(`loader`, `editors`)은 필요한 모듈을 직접 부릅니다.
"""
