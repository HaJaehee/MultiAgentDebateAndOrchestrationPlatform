"""앱 전체가 같은 뜻으로 쓰는 예약 이름: 필수 오케스트레이터 키와 앱이 직접 처리하는 도구의 접두사.

설정(`app.config`)은 conf.json 을 검증할 때 이 이름들을 쓰고(오케스트레이터가 있는지, MCP 서버 이름이 예약어와
겹치지 않는지), 에이전트·토론·화면은 도구를 나누고 오케스트레이터를 찾을 때 씁니다. 설정값이 아니라 이름이므로
설정 패키지가 아니라 이 잎 모듈에 둡니다.
"""

from __future__ import annotations

# 스킬 도구의 접두사입니다 (`skills__load_skill`). MCP 도구와 동일한 `서버__도구` 형태이므로,
# 동일한 이름의 MCP 서버가 등록되면 도구 이름 충돌이 발생합니다.
SKILL_TOOL_PREFIX = "skills"

# 동료 자문 도구의 접두사입니다 (`peers__consult_agent`, `app/agents/consultation.py`). 실제 MCP 서버는 아니지만
# `allowed_mcp_servers`에 이 이름을 추가해 활성화하므로, 동일한 이름의 MCP 서버가 등록되면 도구명과 설정 키가 충돌합니다.
PEERS_TOOL_PREFIX = "peers"

# 사용자 질문 도구 접두사입니다 (`ask__ask_user`, app/agents/ask_user.py). 세션별로 설정 가능한 내장 도구이므로
# MCP 서버로 등록하지 않으나, 동일한 이름의 MCP 서버 등록 시 도구명 충돌을 방지하기 위해 예약어로 지정합니다.
ASK_TOOL_PREFIX = "ask"

# 도구 불러오기의 접두사입니다 (`tools__load_tools`, app/agents/llm/tool_loading.py). MCP 서버가 아니라 앱이
# 직접 처리하는 도구이므로, 동일한 이름의 MCP 서버 등록 시 도구명 충돌을 방지하기 위해 예약어로 지정합니다.
TOOL_LOADING_PREFIX = "tools"

# 필수 오케스트레이터 에이전트 키. 토론 진행과 최종 합성을 담당하는 에이전트가 `agents`에 이 키로 등록되어 있어야 합니다.
ORCHESTRATOR_KEY = "orchestrator"

# MCP 서버 이름으로 사용할 수 없는 예약어와 사유. 호스트 도구 플러그인의 접두사도 등록 시 여기에 추가됩니다
# (`app.agents.host_tools.register_host_tool`).
RESERVED_SERVER_NAMES = {
    SKILL_TOOL_PREFIX: f"스킬 도구 이름({SKILL_TOOL_PREFIX}__load_skill)",
    PEERS_TOOL_PREFIX: f"동료 자문 도구 이름({PEERS_TOOL_PREFIX}__consult_agent)",
    ASK_TOOL_PREFIX: f"사용자 질문 도구 이름({ASK_TOOL_PREFIX}__ask_user)",
    TOOL_LOADING_PREFIX: f"도구 불러오기 이름({TOOL_LOADING_PREFIX}__load_tools)",
}
