# 헤드리스 자동화와 모바일 원격 승인

> 상위: [워크플로우 개관](README.md) · 이전: [문서 기반 코드리뷰 (MADO × CREX)](07-spec-code-review.md)
>
> 관련 소스: `app/services/headless.py` · `app/services/webhook.py` · `app/services/mcp_server.py` · `app/ui/mobile/` · ADR-068 · ADR-070

MADO는 PC 웹 브라우저 화면(`/`) 앞에서만 토론을 진행할 필요가 없습니다. CI/CD 파이프라인이나 외부 AI 코딩 도구(Claude Code, Cursor 등)가 **Headless REST API / 내장 MCP 서버(`/mcp`)**로 토론을 자동 실행하고, 실행 중 승인이나 개입이 필요할 때는 **아웃바운드 웹훅**으로 알림을 받아 **휴대폰(`/mobile`)**에서 한 번의 탭으로 승인·질문 응답·끼어들기·후속 요청까지 처리할 수 있습니다.

---

## 1. 헤드리스 자동화 (REST API · MCP · 웹훅)

### 1.1 언제 사용하면 좋은가

- **CI/CD 자동 리뷰**: PR 생성이나 야간 배치 시점에 MADO에 설계/코드 검토 세션을 생성하고, `result` 또는 아웃바운드 웹훅으로 결론과 산출물을 수신합니다.
- **타 AI 에이전트에서 토론 위임 (`/mcp`)**: Claude Code나 Cursor 같은 코딩 에이전트가 복잡한 아키텍처 트레이드오프나 보안 점검을 MADO의 멀티 에이전트 팀에 맡기고 결론을 돌려받습니다.
- **저장된 실행 그래프 재사용**: 그래프 편집기(`/graphs/{id}`)로 설계해 둔 `graph_debate` 워크플로우를 API나 MCP에서 `graph_id` 하나로 반복 실행합니다.

### 1.2 REST API로 그래프 토론·스킬·첨부 실행하기

```bash
# 1) 저장된 그래프 목록 확인
curl -s http://127.0.0.1:8000/api/graphs

# 2) 그래프 토론 세션 생성 (graph_debate는 graph_id 필수, agents 생략 시 그래프 참여자 자동 배정)
curl -s -X POST http://127.0.0.1:8000/api/sessions \
  -H "Content-Type: application/json" \
  -d '{
    "title": "결제 모듈 그래프 검토",
    "strategy": "graph_debate",
    "graph_id": "code-review",
    "tool_mode": "read_only",
    "parallel_limit": 2,
    "max_rounds": 3
  }'

# 3) 스킬 지정 + 작업 공간 첨부 파일 + 웹훅과 함께 턴 시작
curl -s -X POST http://127.0.0.1:8000/api/sessions/<session_id>/turns \
  -H "Content-Type: application/json" \
  -d '{
    "prompt": "docs/SRS.md 기준으로 결제 모듈 설계를 검토해 줘",
    "attended": false,
    "skill_designations": { "architect": ["srs-authoring"] },
    "attachments": ["docs/SRS.md"],
    "webhook_url": "https://hooks.corp.local/mado"
  }'

# 4) 진행 중 방향 수정이 필요할 때 실시간 끼어들기
curl -s -X POST http://127.0.0.1:8000/api/sessions/<session_id>/interject \
  -H "Content-Type: application/json" \
  -d '{ "text": "재시도 멱등성 키 검증도 함께 확인해 줘" }'

# 5) 최종 결론 수신 (최대 600초 대기)
curl -s "http://127.0.0.1:8000/api/sessions/<session_id>/result?wait=300"
```

> [!NOTE]
> **첨부 파일 경로 규칙**: `attachments`에는 세션 작업 공간(`workspace_dir`) 기준의 **상대 경로**만 허용됩니다. 상위 디렉터리 탈출(`../`)이나 절대 경로, 존재하지 않는 파일은 보안상 `400`으로 거부됩니다.

원격 PC에서 API나 `/mcp`를 호출할 때는 `.env`의 `MADO_ACCESS_TOKEN`을 `Authorization: Bearer <토큰>` 헤더로 전달합니다. 전체 엔드포인트 명세는 [HTTP API 레퍼런스](../05-reference/01-http-api.md)를 참고하십시오.

### 1.3 MADO 내장 MCP 서버 (`/mcp`) 연결

```bash
claude mcp add --transport http mado http://127.0.0.1:8000/mcp
```

연결 후 외부 에이전트는 다음 도구를 바로 호출할 수 있습니다.

| MCP 도구 | 용도 |
| :--- | :--- |
| `list_agents` / `list_graphs` / `list_skills` / `list_debates` | 사용 가능한 에이전트, 실행 그래프, 스킬, 최근 세션 조회 |
| `start_debate(...)` | 새 세션 생성 또는 기존 `session_id`에 후속 턴 시작 (`graph_id`, `tool_mode`, `parallel_limit`, `skill_designations`, `attachments`, `attended` 지원) |
| `interject_debate(session_id, text)` | 진행 중인 토론에 추가 지시 전달 |
| `get_debate_status(session_id)` | 현재 단계, 진행 문구, 사람 응답 대기 여부 조회 |
| `get_debate_result(session_id, wait_seconds)` | 최대 600초 대기하며 진행 알림 전송 후 최종 결론·산출물 반환 |
| `stop_debate(session_id)` | 현재 발언을 마치고 지금까지의 내용으로 결론 합성 요청 |

### 1.4 아웃바운드 웹훅 설정과 보안 (SSRF 보호 · HMAC 서명)

폐쇄망과 사내망 환경을 보호하기 위해 웹훅은 기본적으로 **비활성화**되어 있습니다. 사용하려면 `conf.json`의 `webhooks` 블록에 허용할 대상 호스트를 명시하십시오.

```json
"webhooks": {
  "enabled": true,
  "allowed_hosts": ["hooks.corp.local", "*.internal.example"],
  "secret": "${MADO_WEBHOOK_SECRET:-}",
  "timeout_seconds": 10,
  "notify_waiting": true
}
```

- **대상 검증**: `http`/`https` 스킴만 허용하며, `allowed_hosts`(정확 일치·서브도메인·와일드카드)에 없는 호스트와 링크로컬/메타데이터 대역(`169.254.169.254` 등)은 `400`으로 즉시 차단합니다.
- **발송 이벤트**:
  - `waiting_for_human`: 계획 승인, 도구 승인, 에이전트 질문, 예산/컨텍스트 한도 도달 시 발송 (`mobile_url: "/mobile/<id>?tab=action"` 포함).
  - `turn_finished`: 턴 종료 시 결론 요약(최대 4,000자, 초과 시 `conclusion_truncated: true`), 변경 파일 수, `mobile_url: "/mobile/<id>"` 포함.
- **재시도 및 격리**: `5xx`·`429`·네트워크 오류는 `1초 → 4초 → 16초` 지수 백오프로 최대 3회 재시도하고 `4xx`는 재시도하지 않습니다. 웹훅 전송이 실패해도 진행 중인 토론에는 영향을 주지 않습니다.
- **HMAC-SHA256 서명 검증**: `.env`에 `MADO_WEBHOOK_SECRET`을 지정하면 모든 요청에 `X-MADO-Signature-256: sha256=<hex>` 헤더가 붙습니다. 수신 서버에서 요청 본문 바이트를 동일 비밀키로 HMAC-SHA256 계산해 비교하십시오.

---

## 2. 모바일 화면 (`/mobile`)으로 원격 승인 및 개입하기

### 2.1 휴대폰에서 접속하기

| 접속 방법 | 권장 여부 | 설명 |
| :--- | :--- | :--- |
| **같은 Wi-Fi**: `http://<서버 PC LAN IP>:8000/mobile` (`APP_HOST=0.0.0.0`) | 사내망·가정용 권장 | 원격 주소로 인식되어 `/login`에서 24자 접속 토큰(`MADO_ACCESS_TOKEN`)으로 로그인합니다(7일 유지). |
| **Tailscale 직접 연결**: `http://100.x.y.z:8000/mobile` | 외부 이동 중 권장 | WireGuard 암호화 터널로 안전하게 연결되며 별도 HTTPS 인증서 설정이 필요 없습니다. |
| **리버스 프록시 / Funnel / ngrok / cloudflared** | **사용 비권장** | 서버 PC의 `127.0.0.1`로 중계되므로 보안 경계를 흐릴 수 있습니다. MADO는 `X-Forwarded-For` 등 프록시 헤더가 감지되면 강제로 원격 취급하여 토큰 로그인을 요구하고 PC 전용 권한을 잠급니다(ADR-068). |

전문가 화면(`/`) 상단 헤더의 **`모바일 화면`** 버튼(또는 좁은 창 우측 하단의 `휴대폰 화면으로` 버튼)에서도 바로 미리 볼 수 있습니다.

### 2.2 화면 구성과 사용법

1. **대화 목록 (`/mobile`)**
   - 최근 대화 50건을 표시하며 3초마다 실행 상태와 `응답 대기` 배지를 갱신합니다.
   - 사람 응답을 기다리는 대화는 상단에 주황색 알림 띠로 올라오며, 탭하면 해당 대화의 **`응답` 탭(`/mobile/{id}?tab=action`)**으로 바로 이동합니다.
2. **대화 화면 (`/mobile/{session_id}`)** — 하단 3-탭 구조:
   - **`토론` 탭**: 최근 2턴의 발언 카드를 실시간 스트리밍으로 보여줍니다(`이전 턴 더 보기`로 과거 턴 확장).
     - 하단 입력창은 토론이 **진행 중일 때**는 **실시간 끼어들기**를, **대기 중일 때**는 기존 세션의 작업 공간·설정을 그대로 이어받는 **후속 요청**을 보냅니다.
     - 토론이 진행 중일 때 상단 우측에 **`정지`** 버튼이 나타나며, 누르면 현재 발언을 마친 뒤 지금까지의 내용으로 결론을 합성합니다.
   - **`응답 N` 탭**: 대기 중인 요청 건수가 탭 배지에 표시되며, 상단 주황색 대기 띠를 탭해도 이 탭으로 전환됩니다.
     - **도구 승인**: `1회 허용`, `이 대화에서 허용`, `거부`(사유 입력)를 바로 처리합니다. 원격 접속에서는 `conf.json`을 수정하는 `항상 허용/거부` 버튼이 표시되지 않습니다.
     - **계획 승인**: 계획 본문 확인, 전문가별 태스크·완료 기준 수정, `승인`·`수정 요청`을 지원합니다. **`긴급 종료(Abort)`**는 모바일 실수 탭으로 턴 기록이 삭제되는 사고를 막기 위해 **확인 대화상자**를 한 번 더 거친 뒤 실행됩니다.
     - **에이전트 질문(`ask__ask_user`)**: 선택지 칩 탭, 직접 답변 입력, 건너뛰기를 지원합니다.
     - **한도 결정(도구 상한 / 컨텍스트 창)**: 확장 버튼 또는 `지금 마무리`를 카운트다운과 함께 선택합니다.
   - **`결과 N` 탭**: 해당 대화에서 생성된 마크다운·코드·Mermaid 산출물을 확인하고 복사·다운로드합니다.

### 2.3 모바일과 서버 PC의 권한 경계 (ADR-068)

휴대폰이 분실되거나 원격 세션이 탈취되더라도 서버 설정 파일(`conf.json`, `.env`)이 바뀌지 않도록, 영구 설정 변경은 서버 PC 화면 전용으로 남겨 둡니다.

| 기능 | 모바일 (`/mobile/{id}`) | 서버 PC (`/`) |
| :--- | :---: | :---: |
| 도구 승인 (`1회` / `이 대화에서`) | ✅ (`approver="remote"`) | ✅ |
| 도구 승인 (`항상 허용/거부` → `conf.json` 저장) | ❌ 숨김 및 서버 차단 | ✅ |
| 계획 승인 (승인 / 수정 / 긴급 종료 + 확인창) | ✅ | ✅ |
| 에이전트 질문 응답 및 한도 확장 | ✅ | ✅ |
| 진행 중 정지(Stop) 및 실시간 끼어들기 | ✅ | ✅ |
| 기존 대화에 후속 요청 전송 | ✅ | ✅ |
| 새 대화 생성 · 로스터/모델/작업 공간 편집 · 토큰 교체 | ❌ | ✅ |

> [!TIP]
> 휴대폰 화면이 잠겼다가 깨어나 WebSocket이 재연결되더라도, 진행 중인 발언과 대기 중인 승인·질문 카드는 서버의 정본 스냅샷에서 자동으로 복원됩니다.

---

## 3. 실전 연동 예시: 웹훅 알림 → 모바일 원격 승인

CI 스크립트나 장시간 코드 분석을 `"attended": true`와 `webhook_url`로 실행해 두면, 자리에서 벗어나 있더라도 필요한 순간에만 개입할 수 있습니다.

```text
1. 스크립트/CI → POST /api/sessions/{id}/turns
   {"prompt": "...", "attended": true, "webhook_url": "https://hooks.corp.local/mado"}
          │
          ▼ (에이전트가 계획 승인 또는 쓰기 도구 승인 요청)
2. MADO → 사내 메신저 웹훅 발송 (event: "waiting_for_human")
   { "summary": "Coder · filesystem__write_file", "mobile_url": "/mobile/<id>?tab=action" }
          │
          ▼ (사용자가 알림 링크 탭 → 휴대폰 브라우저 열림)
3. 모바일 `/mobile/<id>?tab=action`에서 내용 검토 후 `1회 허용` 탭
          │
          ▼ (토론 재개 → 완료)
4. MADO → 사내 메신저 웹훅 발송 (event: "turn_finished", conclusion 요약 + mobile_url)
```

대안으로 사내 봇이 직접 승인 버튼을 제공하고 싶다면, `GET /api/sessions/{id}/waiting`으로 대기 카드를 조회하고 `POST /api/sessions/{id}/waiting/{request_id}`로 응답을 전달할 수 있습니다 (단, 원격 Bearer 호출에서도 `*_always` 규칙 등록은 동일하게 차단됩니다).

---

> 다음: [워크플로 팩 (Workflow Packs)](09-workflow-packs.md)
