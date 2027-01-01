# ADR-072. 쟁점별 로스터·도구·권한·토론 방식을 "토론 프리셋"으로 즉시 저장·전환하고, 자동 백업 복구와 워크플로 팩 승격 내보내기를 제공한다

> [ADR 목록](README.md) · 이전: [ADR-071](ADR-071-workflow-packs.md)

## 상태 (Status)

채택됨 · 2027-01-01 · 관련: [ADR-011](ADR-011-session-config-snapshot.md)(세션 스냅샷) · [ADR-060](ADR-060-pick-models-from-connections.md)(비밀 비노출) · [ADR-068](ADR-068-mobile-pages-and-proxy-guard.md)(서버 PC 전용 쓰기) · [ADR-071](ADR-071-workflow-packs.md)(워크플로 팩)

## 맥락 (Context)

- 에이전트 풀의 활성화·발언 순서·진영·도구·스킬·멀티모달·동료자문·에이전트별 보안 규칙은 `conf.json`에, 토론 전략·라운드·종료 방식·도구 모드·사용자 지침·세션 허용/거부 규칙은 `sessions` 테이블에 나뉘어 있다.
- 사용자가 **쟁점 유형**(아키텍처 찬반 검토, 코드 버그 진단·수정, 대형 설계서 검증, 비기술 기획 브레인스토밍 등)을 바꿀 때마다 로스터의 여러 설정을 매번 수동으로 재조정해야 했다.
- [ADR-071](ADR-071-workflow-packs.md)의 **워크플로 팩**이 외부에서 가져와 설치하는 배포 패키지(Additive)라면, 일상적으로 잘 튜닝해 둔 현재 로스터나 "방금 잘 풀린 대화(잠긴 세션 스냅샷)"를 **이름 붙여 즉시 저장하고 원클릭 전환(Switch)**할 수 있는 경량 작업 프로파일이 추가로 필요했다.
- 동시에 기존 `ADR-011`에 따라 이미 시작된 대화는 `session_agents.config_snapshot`에 고정되어 있으므로, 새 쟁점을 위해 `conf.json` 로스터를 전환하더라도 과거 대화의 재개와 기록은 훼손되지 않는다.

## 결정 (Decision)

1. **프리셋 스키마 및 저장 위치 (`data/presets/<id>.json`, `app/services/preset_schema.py`)**:
   - `DebatePreset`(`schema_version: 1`)은 **에이전트 구성(`roster`)**, **도구·스킬·보안 권한(`tooling`)**, **토론 방식(`debate`)**을 하나로 묶는다.
   - `data/presets/` 아래에 저장해 `.gitignore`와 패키지 갱신에서 사용자 프리셋을 보호한다.
   - **비밀·인프라 비저장 불변식**: `api_key`, `api_base`, `api_version`, `provider`, `extra_headers`, `decision_llm.api_key/api_base`, `mcp_servers.*.command/env/url`, `workspace_dir`, 전역 `tool_security.allow`는 캡처 시 자동 제거하고 스키마(`extra="forbid"`)에서 원천 거부한다.
   - 모델 바인딩(`model`, `decision_llm`) 포함 여부는 저장 시 선택(기본 OFF)으로 두어 엔드포인트가 다른 환경에서도 안전하게 이식한다.
2. **단일 트랜잭션 전환 & 1-클릭 직전 구성 복구 (`app/config/editors/preset_tx.py`, `app/services/preset_service.py`)**:
   - `capture_preset`과 `capture_preset_from_session`을 제공해, 열린 로스터뿐 아니라 **이미 시작되어 잠긴 대화의 스냅샷**에서도 프리셋을 추출할 수 있다.
   - `preview_preset`은 변경 에이전트·신규 생성·비활성화·프롬프트 차이·미등록 MCP/스킬/그래프 경고를 디스크 변경 없이 계산한다.
   - `apply_preset`은 직전 `conf.json` 관련 섹션을 `data/presets/_last_before_load.json`에 자동 백업한 뒤 단일 `_editing` 트랜잭션으로 반영한다.
     - 에이전트는 절대 삭제하지 않는다(`pool_mode="overlay"` 기본은 미포함 에이전트를 참여 체크에서만 제외, `exclusive`는 `enabled: false`로 숨김).
     - `overwrite_prompts`(기본 ON 체크박스)로 기존 에이전트의 `system_prompt` 덮어쓰기 여부를 사용자가 선택한다.
     - 기존 연결 정보(`api_key`·`api_base`·`extra_headers`)와 `DEFAULT_TOOL_DENY_RULES`는 항상 보존한다.
   - `restore_last_backup`으로 직전 `conf.json` 상태를 클릭 한 번에 복구한다.
3. **워크플로 팩(`.zip`) 승격 내보내기 (`export_preset_as_pack_zip`)**:
   - 잘 다듬은 프리셋과 참조 중인 스킬 폴더·실행 그래프를 ADR-071 표준 `.zip`으로 즉시 패키징하고 `validate_pack_zip()`으로 자가 검증해 반환한다. 이로써 **프리셋 튜닝 → `.zip` 내보내기 → `/packs` 폐쇄망 반입**의 순환 고리를 완성한다.
4. **로스터 UI · REST API · MCP 노출 및 보안 경계**:
   - 로스터 제목 줄에 `프리셋` 버튼([app/ui/components/roster/preset_dialog.py](../../app/ui/components/roster/preset_dialog.py))을 두어 별도 페이지 이동 없이 불러오기·저장·복구·JSON 공유·팩 `.zip` 내보내기를 처리한다.
   - REST `/api/presets/...`와 MCP `list_presets()`를 제공하며, 저장·적용·복구·삭제·내보내기는 서버 PC 로컬 접속(`request_is_local`, ADR-068) 및 유휴 상태(적용/복구 시)로 제한한다.

## 결과 (Consequences)

**좋아지는 점**

- 쟁점별 최적 에이전트 조합·순서·진영·도구·스킬·모달리티·도구 권한·토론 방식을 몇 초 만에 저장하고 전환할 수 있다.
- 잘 풀린 잠긴 대화에서도 스냅샷을 바로 프리셋으로 저장하고, 팀 공유가 필요해지면 원클릭으로 워크플로 팩 `.zip`으로 승격할 수 있다.
- 직전 구성 자동 백업과 비삭제 원칙 덕분에 부담 없이 여러 프리셋을 비교·전환할 수 있다.

**치르는 비용**

- `apply_preset`은 `conf.json`을 전환하므로 다른 세션에서 토론이 진행 중일 때는 로스터 전역 잠금 규칙에 따라 대기해야 한다.
- 직전 구성 백업은 최신 1회분(`_last_before_load.json`)만 보관한다.
