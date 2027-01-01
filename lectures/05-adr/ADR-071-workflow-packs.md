# ADR-071. 도메인 워크플로를 선언형 번들("워크플로 팩")로 표준화하고, 복사-설치와 영수증 기반으로 비파괴적 적용·제거를 제공한다

> [ADR 목록](README.md) · 이전: [ADR-070](ADR-070-headless-api-webhooks-and-mobile-approval.md)

## 상태 (Status)

채택됨 · 2027-01-01 · 관련: [ADR-021](ADR-021-graph-debate.md)(그래프 토론) · [ADR-026](ADR-026-skills-as-host-tools.md)(스킬) · [ADR-042](ADR-042-plugins.md)(플러그인) · [ADR-050](ADR-050-build-workflows-by-conversation.md)(단일 원자적 저장) · [ADR-060](ADR-060-pick-models-from-connections.md)(`${VAR}` 참조) · [ADR-068](ADR-068-mobile-pages-and-proxy-guard.md)(서버 PC 전용 쓰기) · [ADR-070](ADR-070-headless-api-webhooks-and-mobile-approval.md)(헤드리스 API·MCP)

## 맥락 (Context)

- v2.5에서 도입한 **문서 기반 코드리뷰 (MADO × CREX)**는 에이전트 프리셋(`agent_library/spec_review.json`), 협업 스킬(`skills/spec-code-review/`), 외부 MCP 서버(`conf.example.json`의 `crex`), 필수 격리 보안 규칙(`tool_security.deny`의 `mcp(crex/set_workspace)`), `.env` 환경변수(`CREX_HOME`·`CREX_CONFIG`), 그리고 권장 세션 설정·시작 프롬프트가 6곳에 흩어져 있어 사용자가 매뉴얼을 보고 수동 조립해야 했다.
- 앞으로 사내 도메인별 워크플로(진단 완료 버그 수정, 보안 위협 모델링, 데이터 분석, 고객사 자체 MCP 연동 등)가 늘어날 때, 폐쇄망 반입과 팀 간 공유를 단일 디렉터리/아카이브 단위로 표준화할 규격이 필요했다.
- 검토한 선택지:
  - **설치 방식 — Copy-on-Install + 설치 영수증(`data/packs/installed.json`) vs Mount-in-Place(런타임 동적 병합)**:
    - Mount-in-Place는 `conf.json`을 건드리지 않지만, 사용자가 모델·프롬프트·그래프를 수정할 때 "팩 원본 vs 로컬 오버라이드" 이중 상태가 생겨 로스터·그래프 편집기·모델 설정 다이얼로그 전체에 특수 분기를 넣어야 한다.
    - Copy-on-Install은 설치 시 기존 표준 위치(`conf.json`, `skills/`, `data/graphs/`)에 복사/등록하므로 엔진과 모든 기존 화면이 무변경으로 호환된다. 영수증(`data/packs/installed.json`)에 설치 항목과 파일 SHA-256을 기록해 두면 제거 시 사용자 수정본과 다른 팩의 공유 항목을 안전하게 보존할 수 있다. → **채택**.
  - **보안 규칙 범위**:
    - 워크플로 팩이 임의로 `tool_security.allow`를 추가하면 외부에서 반입된 팩 하나로 서버의 도구 보안 경계가 무력화된다. 따라서 팩은 **`deny`·`ask`·`untrusted_sources` 강화 전용(Tighten-Only)**만 허용하고 `allow`는 스키마와 편집기 양쪽에서 거부한다. → **채택**.
  - **실행 코드 포함 여부**:
    - 호스트 프로세스 Python 코드는 `plugins/`(ADR-042)의 역할이다. 워크플로 팩은 **JSON과 Markdown 선언형 전용**으로 제한해 반입 심사 부담을 없앤다. → **채택**.

## 결정 (Decision)

1. **표준 번들 구조 (`workflow_packs/<pack_id>/`)**:
   - 필수 `pack.json`(`schema_version: 1`, `PackManifest`)과 선택 `README.md`, `agents.json`, `skills/<name>/SKILL.md`, `graphs/<id>.json`으로 구성한다. 기존 라이브러리·스킬·그래프 파일 포맷과 검증기를 그대로 재사용한다.
   - `scan_packs()`([app/services/pack_schema.py](../../app/services/pack_schema.py))는 손상된 팩이 있어도 예외를 올리지 않고 `PackIssue`로 격리한다.
2. **사전 점검(Preflight) → 단일 트랜잭션 설치 → 안전 제거 (`app/services/pack_service.py`, `app/config/editors/pack_tx.py`)**:
   - `preflight_pack`은 `.env` 필수/선택 변수 존재 여부(값 비노출), 에이전트·그래프·스킬·MCP 충돌 여부, 보안 강화 규칙 diff를 디스크 변경 없이 계산한다.
   - `install_pack`은 `conflict_policy`(`reuse` | `rename`, 그래프 내 에이전트 참조 자동 리매핑)에 따라 스킬·그래프를 복사한 뒤 단일 `_editing` 트랜잭션(`apply_pack_to_conf_file`)으로 MCP·보안규칙·에이전트를 기록하고 전체 `RootConfig`를 검증한다. 실패 시 방금 복사한 파일은 롤백한다. `deny`가 `conf.json`에 없던 경우 `DEFAULT_TOOL_DENY_RULES`를 먼저 보존한다.
   - `uninstall_pack`은 `data/packs/installed.json` 영수증을 참조해 다른 팩과 공유 중이거나 사용자가 수정한(SHA-256 불일치) 파일을 보존하고 비중복·미수정 항목만 정리한다.
3. **폐쇄망 `.zip` 가져오기 (`validate_pack_zip`, `import_pack_zip`)**:
   - 크기·파일 수 상한, Zip Slip(`..`·절대 경로·드라이브 문자) 차단, `pack.json` 스키마 검증, 스테이징 폴더 전체 로더 검증 통과 후에만 `workflow_packs/<id>/`에 배치한다.
4. **서버 PC 전용 쓰기 경계 및 UI·API·MCP 노출**:
   - UI `/packs`([app/ui/packs_page.py](../../app/ui/packs_page.py))와 REST `POST /api/packs/{id}/install`·`/uninstall`은 `client_is_local`/`request_is_local` 로컬 접속 + 실행 중인 토론이 없을 때만 허용한다(원격 `403`, 실행 중 `409`).
   - 조회(`GET /api/packs`, `GET /api/packs/{id}`, MCP `list_packs`)와 설치된 팩의 세션 실행(`POST /api/packs/{id}/launch`, MCP `start_debate(pack_id=...)`)은 PC·원격 API·MCP 모두 지원한다.
5. **기본 내장 레퍼런스 팩 2종 & 패키징**:
   - `workflow_packs/spec-code-review/`(v2.5 CREX 패턴 정식 번들, 기존 `agent_library/spec_review.json` 및 `skills/spec-code-review/` 하위 호환 유지)와 외부 의존성 없는 `workflow_packs/verified-bugfix/`(`until_verified` + `diagnostician` 포함)를 동봉하고 `package_source.py`·`package_offline.py` 허용 목록에 추가한다.

## 결과 (Consequences)

**좋아지는 점**

- 6단계 수동 설정이 "카탈로그 선택 → 사전 점검 → 원클릭 설치 → 원클릭 새 대화 시작"으로 단축된다.
- 엔진·로스터·그래프 편집기·모델 설정·보안 패널을 한 줄도 바꾸지 않고 팩으로 설치한 자산을 자유롭게 현지화할 수 있다.
- 폐쇄망 팀 간에 `.zip` 파일 하나로 도메인 워크플로를 안전하게 배포·반입할 수 있다.

**치르는 비용**

- 설치 이후 팩 원본(`workflow_packs/<id>/`)을 업그레이드해도 이미 복사된 `conf.json`·`skills/`·`data/graphs/`는 자동으로 덮어써지지 않으며, 사용자가 재설치/재적용을 선택해야 한다(의도된 비파괴 동작).
- 현재 설정에서 역으로 새 팩 `.zip`을 추출하는 "팩 내보내기 빌더" UI는 후속 과제로 남겨 두었다.
