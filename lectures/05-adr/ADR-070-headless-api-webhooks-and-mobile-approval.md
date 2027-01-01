# ADR-070. 헤드리스 API·`/mcp`에 그래프·개입·원격 승인·웹훅을 열고, 모바일(`/mobile`)은 `conf.json` 쓰기 경계를 지킨 채 인터랙티브 승인을 지원한다

> [ADR 목록](README.md) · 이전: [ADR-069](ADR-069-module-boundaries-held-by-tests.md)

## 상태 (Status)

채택됨 · 2027-01-01 · 관련: [ADR-068](ADR-068-mobile-pages-and-proxy-guard.md)(휴대폰 화면·프록시 가드) · [ADR-021](ADR-021-graph-debate.md)(그래프 토론) · [ADR-028](ADR-028-plan-approval-gate.md)(계획 승인) · [ADR-037](ADR-037-tell-people-looking-elsewhere.md)(승인 대기 알림)

## 맥락 (Context)

- v1.5 헤드리스 API(`/api/sessions/...`)와 내장 MCP 서버(`/mcp`)는 기본 전략 실행·폴링·SSE만 제공했고, 저장된 실행 그래프(`graph_debate`), 턴별 스킬 지정·작업 공간 파일 첨부, 진행 중 끼어들기, 대기 중인 승인·질문 조회/응답, 완료·대기 푸시(웹훅)를 지원하지 않았다.
- v2.3에서 도입한 `/mobile`([ADR-068](ADR-068-mobile-pages-and-proxy-guard.md))은 읽기 전용으로 출발했다. 장시간 토론이나 외부 자동 실행(`attended=true`) 중 도구 승인·계획 승인·에이전트 질문이 떠도 휴대폰에서 바로 응답하거나 방향을 수정할 수 없어 결국 서버 PC 앞으로 돌아가야 했다.
- 동시에 폐쇄망·원격 접속 환경의 보안 경계는 유지해야 했다.
  - **SSRF 위험**: 아웃바운드 웹훅 URL을 검증 없이 호출하면 클라우드 메타데이터(`169.254.169.254`)나 의도치 않은 내부 포트를 찌를 수 있다.
  - **원격 영구 설정 변경 위험**: 휴대폰이나 원격 Bearer 클라이언트가 `항상 허용/거부`(`conf.json` 쓰기), 토큰 교체, 로스터·작업 공간 변경까지 수행하면 원격 세션 탈취 시 서버 영구 정책이 바뀐다.
  - **모바일 오조작 위험**: 계획 승인의 긴급 종료(Abort)는 진행 중인 턴의 발언·산출물을 삭제하는 비가역 동작이므로, 좁은 모바일 화면에서 실수로 탭했을 때 바로 실행되면 안 된다.
- 검토한 선택지:
  - **웹훅 없이 SSE/폴링만 유지**: CI/CD나 사내 메신저(Mattermost·Teams·Slack) 알림과 모바일 딥링크 연동이 어렵다. 대신 `conf.json`에서 기본 비활성화(`enabled: false`) + `allowed_hosts` 화이트리스트 + 메타데이터 IP 차단으로 안전하게 연다. → 채택.
  - **모바일에서 계획 승인 긴급 종료(Abort)를 아예 숨김 vs 확인 창을 거쳐 허용**: 잘못된 계획을 초반에 바로 폐기할 수 있어야 한다는 운영 요구와 오조작 방지를 모두 만족하기 위해, 버튼은 노출하되 명시적 확인 대화상자(`토론을 긴급 종료하시겠습니까?`)를 거치기로 했다. → 채택.
  - **모바일에서 후속 요청 전송 허용 vs 읽기·승인만 허용**: 기존 대화의 작업 공간·로스터를 유지한 채 후속 턴만 시작하는 것은 영구 설정을 바꾸지 않으므로 허용하고, 새 대화 생성과 로스터·모델·작업 공간 편집은 계속 PC 전용으로 둔다. → 채택.
  - **원격 승인 REST 엔드포인트(`POST /api/sessions/{id}/waiting/{request_id}`) 노출 여부**: 모바일 UI뿐 아니라 사내 챗봇·CI 봇도 대면 턴의 승인 카드에 응답할 수 있어야 하므로 노출하되, NiceGUI `client_is_local()`과 동일한 프록시 가드를 FastAPI 요청(`request_is_local`)으로 확장해 원격 `*_always`를 서버에서 차단한다. → 채택.

## 결정 (Decision)

### 1. Headless REST API & 내장 MCP 서버 (`/api/...`, `/mcp`)

- **실행 그래프 조회 및 실행 (`app/services/headless.py`, `api.py`, `mcp_server.py`)**:
  - `GET /api/graphs`, `GET /api/graphs/{graph_id}`와 MCP `list_graphs()`를 추가한다.
  - `POST /api/sessions`와 MCP `start_debate`에 `graph_id`, `tool_mode`, `parallel_limit`을 추가한다. `graph_debate`는 유효한 `graph_id`를 필수로 요구하며, `agents`가 비어 있으면 그래프 참여 에이전트를 자동 채운다.
- **턴별 스킬·첨부·끼어들기**:
  - `POST /api/sessions/{id}/turns`와 `start_debate`에 `skill_designations`, `attachments`, `attended`(MCP)를 추가한다. `attachments`는 세션 `workspace_dir` 기준 상대 경로로 정규화해 상위 탈출(`../`)과 절대 경로를 차단한다. MCP `list_skills()`를 함께 제공한다.
  - `POST /api/sessions/{id}/interject`와 MCP `interject_debate(session_id, text)`로 진행 중인 턴에 실시간 끼어들기를 전달한다.
- **대기 카드 조회 및 원격 응답**:
  - `GET /api/sessions/{id}/waiting`으로 계획·도구·질문·한도 대기 스냅샷을 반환하고, `turn_status`의 `waiting_for_human`에도 질문 대기(`run.waiting.questions`)를 포함한다.
  - `POST /api/sessions/{id}/waiting/{request_id}`는 `request_is_local(request)`([app/common/security.py](../../app/common/security.py))로 호출 출처를 판별한다. 프록시 헤더가 있거나 비루프백 요청은 `approver="remote"`로 고정하고 `*_always` 결정을 `400`으로 거부한다.

### 2. 옵트인 아웃바운드 웹훅 (`app/services/webhook.py`)

- `conf.json` 최상위에 `webhooks` 섹션(`enabled: false`, `allowed_hosts: []`, `secret: "${MADO_WEBHOOK_SECRET:-}"`, `timeout_seconds: 10`, `notify_waiting: true`)을 둔다.
- `validate_webhook_url`은 `webhooks.enabled == True`, `http`/`https` 스킴, `allowed_hosts`(정확 일치·서브도메인·glob) 일치, 링크로컬/미지정/멀티캐스트 IP 차단을 모두 통과해야 턴 시작을 수락한다.
- `attach_turn_webhook`은 `TurnRun` 이벤트를 구독해 `waiting_for_human`(딥링크 `/mobile/{id}?tab=action` 포함)과 `turn_finished`(결론 4,000자 프리뷰·`conclusion_truncated`·`/mobile/{id}` 포함)를 비동기 발송한다. `secret`이 있으면 `X-MADO-Signature-256: sha256=<hmac>`를 첨부하고, 5xx·429·전송 오류만 지수 백오프(1초·4초·16초)로 재시도하며 전송 실패가 토론을 중단시키지 않는다.

### 3. 인터랙티브 모바일 화면 (`app/ui/mobile/actions.py`, `page.py`)

- `/mobile/{session_id}`를 3-탭(`토론` · `응답 N` · `결과 N`) 구조로 확장하고 `?tab=action` 딥링크를 지원한다. `/mobile`의 대기 배너와 대화 화면 상단 대기 띠를 탭하면 곧바로 `응답` 탭으로 이동한다.
- `MobileActions`는 데스크톱의 `ApprovalCards`, `PlanApprovalCard(can_abort=True)`, `DecisionBar`를 재사용하고 공용 `turn_controls`(신규 `answer_user_question` 포함)를 거친다.
  - 원격(`client_is_local(client) == False`)에서는 도구 승인의 `항상 허용/거부`를 숨기고 `approver="remote"`로 기록한다.
  - 계획 승인의 긴급 종료(Abort)는 확인 대화상자를 거친 뒤 `runner.abort`와 `TurnRecords.discard`를 실행한다.
  - 상단 `정지` 버튼과 `토론` 탭 하단 입력창을 두어 진행 중에는 끼어들기를, 유휴 상태에서는 `SessionHeader.workspace_dir`를 유지한 후속 대면 턴을 시작한다.
- 새 대화 생성, 로스터·모델·작업 공간 편집, 토큰 관리, `conf.json` 규칙 저장은 계속 서버 PC 화면 전용으로 남긴다.

## 결과 (Consequences)

**좋아지는 점**

- 외부 CI/CD와 타 AI 에이전트가 그래프 토론·스킬·첨부·실시간 개입·원격 승인·웹훅까지 브라우저 없이 완결할 수 있다.
- 웹훅 알림의 `mobile_url`에서 휴대폰 `응답` 탭으로 바로 들어가 승인·질문·한도·정지·끼어들기·후속 요청을 처리할 수 있으며, 폰이 잠들었다 재연결돼도 정본 스냅샷에서 대기 카드가 복원된다.
- ADR-068의 원격 보안 경계(`client_is_local` / `request_is_local`)가 웹 UI와 REST API 양쪽에서 일관되게 강제된다.

**치르는 비용**

- 웹훅 수신 서버 운영 시 `webhooks.allowed_hosts`와 `MADO_WEBHOOK_SECRET` 관리가 필요하다(기본 꺼짐이므로 미사용 환경에는 영향 없음).
- HTTP 환경의 모바일 브라우저는 여전히 OS 네이티브 웹 푸시를 쓸 수 없으므로, 즉시 알림이 필요하면 사내 메신저 웹훅과 조합해 써야 한다.
- `MobileActions`는 데스크톱 승인 컴포넌트의 내부 상태(`_cards`, `_card`, `_request`)로 대기 건수를 집계하므로, 컴포넌트 리팩터링 시 공개 카운트 프로퍼티로 정리하는 것이 바람직하다.
