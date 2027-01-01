# 문서 기반 코드리뷰 (MADO × CREX)

큰 요구사항 문서·설계서를 MADO의 `문서·요구사항 분석가`(`spec_analyst`)가 원자적 Spec Pack(`.mado/spec_pack.json`)으로 구조화하고, `CREX 스펙 코드리뷰어`(`crex_reviewer`)가 CREX MCP로 정적분석·Guided Decoding 기반 정밀 검증을 수행하는 표준 워크플로 팩입니다.

## 포함 구성
- **에이전트 2종**: `spec_analyst`, `crex_reviewer`
- **스킬 1종**: `spec-code-review`
- **실행 그래프 1종**: `spec-code-review` (`시작 → 문서 분석 → CREX 정밀 검증 → 최종 합성`)
- **MCP 서버 1종**: `crex` (`python -m crex.mcp`)
- **보안 규칙**: `deny: mcp(crex/set_workspace)` (세션 작업 공간 격리 유지)

## 사전 준비
1. CREX 설치 폴더에서 `python -m crex doctor`가 `OK`인지 확인합니다.
2. `.env`에 `CREX_HOME`, `CREX_CONFIG`(선택: `CREX_PYTHON_BIN`)를 설정하고 `.env 다시 읽기`를 누릅니다.
3. 이 팩을 설치한 뒤 **이 워크플로로 새 대화 시작**을 누르면 그래프와 참여 에이전트가 바로 구성됩니다.
