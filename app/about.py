"""애플리케이션 기본 정보 — 이름, 버전, 작성자.

이 값들은 여러 곳(FastAPI 메타데이터, 화면 헤더, 정보 창, README)에서 공통으로 사용됩니다.
한 곳에서 관리하지 않으면 버전을 올릴 때 일부가 누락되어 화면과 API가 서로 다른 버전을
표시하게 됩니다.
"""

APP_NAME = "MADO: Multi-Agent Debate & Orchestration Platform"
APP_SHORT_NAME = "MADO"
APP_TAGLINE = "MCP-enabled Autonomous Collaborative Debate & Synthesis"

# FastAPI의 `version=` 인자는 `v` 접두사 없는 값을 받습니다.
APP_VERSION = "2.3"
APP_VERSION_LABEL = f"v{APP_VERSION}"

AUTHOR = "Ha, Jaehee"
AUTHOR_EMAIL = "lovesm135@naver.com"

LICENSE_NAME = "LGPL-3.0-or-later"

#: 정보 창과 README에 그대로 표시되는 한 줄 요약.
ABOUT_LINE = f"Author: {AUTHOR}, Email: {AUTHOR_EMAIL}, Version: {APP_VERSION_LABEL}"
