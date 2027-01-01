# HTTP API

> 상위: [레퍼런스 개관](README.md) · 다음: [프로젝트 구조](02-project-layout.md)
>
> 파일: `app/services/api.py`, `app/services/headless.py`, `app/services/mcp_server.py`, `app/services/webhook.py`

FastAPI 엔드포인트는 상태 점검·설정 조회뿐 아니라, 브라우저 없이 토론을 생성·실행·개입·승인·구독하는
**헤드리스 REST API(`/api/sessions/...`, `/api/graphs/...`)**와 **내장 MCP 서버(`/mcp`)**를 함께 제공합니다.

---

## `GET /api/health`

서버·설정·등록된 에이전트.

```json
{
  "status": "healthy",
  "version": "<APP_VERSION_LABEL>",
  "author": { "name": "Ha, Jaehee", "email": "lovesm135@naver.com" },
  "app": { "host": "127.0.0.1", "port": 8000, "debug": true },
  "registered_agents": ["orchestrator", "architect", "coder", "critic"],
  "event_loop": {"stall_threshold_seconds": 1.0, "stalls": 0, "longest_seconds": 0.0, "last": null}
}
```

`event_loop` 은 서버 이벤트 루프가 1초 넘게 붙잡혔던 기록의 요약입니다 (횟수, 가장 긴 시간, 마지막 위치).
자세한 스택은 `data/diagnostics/stalls.log` 에 있습니다. `MADO_DIAGNOSTICS=0` 으로 감시를 끄면 `null` 입니다.

`version` 과 `author` 는 [`app/common/about.py`](../../../app/common/about.py) 한 곳에서 옵니다.
FastAPI 메타데이터, 화면 헤더 배지, 정보 모달(우측 상단 **ⓘ**)이 같은 값을
읽으므로 버전을 올릴 때 한 곳만 고치면 됩니다.

---

## `GET /api/agents`

에이전트별 유효 구성. **API 키 값 자체는 나가지 않습니다** — 있는지 여부만.

```json
[
  {
    "key": "architect",
    "name": "System Architect",
    "role": "High-Level Architecture & Tech Stack",
    "model": "anthropic/claude-3-5-sonnet-20241022",
    "api_base": null,
    "api_version": null,
    "provider": null,
    "has_api_key": true,
    "mode": "live",
    "temperature": 0.5,
    "max_tokens": 4096,
    "sequential_thinking": { "enabled": true, "mode": "prompt", "max_steps": 5, "show_steps": true },
    "allowed_mcp_servers": ["filesystem", "memory", "fetch"],
    "allowed_skills": ["mermaid-diagrams"],
    "allowed_modalities": ["image"],
    "card_color": "#009688",
    "icon": "account_tree"
  }
]
```

| 필드 | 설명 |
| :--- | :--- |
| `mode` | `live`: 실제 LLM API 호출 가능 / `unconfigured`: API 키 미설정 등으로 발언 불가 |
| `has_api_key` | 키가 설정되어 있는지 (값은 아님) |
| `sequential_thinking` | `prompt_template` 본문은 응답 축소를 위해 제외 |
| `card_color` · `icon` | 카드 색상 및 아이콘 식별자. `null`이면 키 해시 기반으로 자동 배정 |

**설정 적용 여부를 터미널에서 신속하게 검증할 수 있는 엔드포인트**입니다.

```bash
curl -s localhost:8000/api/agents | python -m json.tool | grep -E '"key"|"mode"|"model"'
```

---

## `GET /agent-icon?src=<경로>`

에이전트 아이콘 이미지. `src` 는 `conf.json` 의 `agents.<키>.icon` 에 적힌
경로입니다 (보통 `data/agent_icons/<키>-<해시>.png`).

- 보안을 위해 **애플리케이션 디렉터리 내부의 유효한 이미지 파일**만 반환합니다. 상위 디렉터리 탐색(`../..`), 절대 경로, 또는 이미지 형식이 아닌 파일에 대한 접근은 안전하게 차단됩니다.
- 요청한 아이콘 파일을 찾을 수 없더라도 **404 에러 대신 기본 로봇 SVG 아이콘을 HTTP 200으로 반환**합니다. 브라우저 화면이 렌더링된 후 404가 발생하여 아바타 이미지가 깨진 상자로 노출되는 문제를 방지하기 위함입니다.

```bash
curl -si 'localhost:8000/agent-icon?src=data/agent_icons/critic-0491a7c46f.png' | head -3
```

---

## `GET /api/mcp`

MCP 서버별 연결 상태. `"enabled": false` 로 꺼 둔 서버도 함께 보고합니다.

서버 프로세스는 **세션 작업 공간별로 격리되어 독립** 구동됩니다. `servers` 는 기본 작업 공간의 상태이고,
지금 살아 있는 런타임 전부는 `runtimes` 에 담깁니다.

```json
{
  "servers": [
    {
      "name": "filesystem",
      "enabled": true,
      "command": "node",
      "connected": true,
      "available": true,
      "tool_count": 14,
      "error": null
    },
    {
      "name": "memory",
      "enabled": true,
      "command": "node",
      "connected": false,
      "available": false,
      "tool_count": 0,
      "error": "Cannot find package '@modelcontextprotocol/sdk' imported from ..."
    }
  ],
  "runtimes": {
    "D:\MultiAgentDebateOrchestration\workspace": {
      "workspace": "D:\MultiAgentDebateOrchestration\workspace",
      "holders": ["3f1c...세션 id"],
      "idle_seconds": 0.0,
      "initialized": true,
      "servers": { "filesystem": { "connected": true, "tool_count": 14, "...": "..." } }
    }
  },
  "max_runtimes": 4,
  "idle_ttl_seconds": 300.0
}
```

`error` 필드에는 연결 실패 시 자식 프로세스의 표준 에러(stderr) 로그가 캡처되어 포함됩니다. `holders`는 해당 런타임을 대여 중인 세션 ID 목록이며, 대여자가 없으면 유휴 상태로 전환되어 `idle_ttl_seconds` 경과 후 자동으로 프로세스가 정리됩니다.
→ [MCP 호스트](../03-core/04-mcp-host.md#연결-상태)

---

## `GET /api/plugins`

서버 시작 시 로드된 토론 전략 및 호스트 도구 플러그인의 등록 상태와 세부 결과를 조회합니다. 플러그인이 정상 등록되지 않은 경우 반환된 오류 원인을 확인할 수 있습니다.

```json
{
  "folders": {
    "strategy": "D:\\MultiAgentDebateOrchestration\\strategies",
    "host_tool": "D:\\MultiAgentDebateOrchestration\\host_tools"
  },
  "plugins": [
    {"kind": "strategy", "source": "D:\\...\\strategies\\voting.py", "name": "consensus_voting", "problem": null},
    {"kind": "host_tool", "source": "mado.host_tools:glossary", "name": null, "problem": "ImportError: ..."}
  ]
}
```

`name`은 등록된 전략 식별자 또는 호스트 도구 접두사입니다. `problem` 필드에 오류 내용이 있는 경우 등록에 실패한 플러그인입니다.
→ [플러그인 문제 해결 가이드](../03-core/11-plugins.md#문제-해결)

---

## `GET /api/skills`

스킬 디렉터리의 현재 상태를 조회합니다. 비활성화된 스킬과 유효하지 않은 스킬도 원인과 함께 반환합니다. 호출할 때마다 디렉터리 상태를 최신으로 스캔합니다.

```json
{
  "dir": "D:\\MultiAgentDebateOrchestration\\skills",
  "skills": [
    {
      "name": "mermaid-diagrams",
      "title": "mermaid-diagrams",
      "description": "Mermaid 다이어그램(순서도·시퀀스·클래스·상태·ER)을 작성할 때 사용합니다. ...",
      "enabled": true,
      "usable": true,
      "problem": null,
      "files": ["reference.md"],
      "scripts": []
    }
  ]
}
```

| 필드 | 설명 |
| :--- | :--- |
| `name` | 스킬 폴더명이며 `allowed_skills`에 지정하는 고유 식별자입니다. |
| `title` | YAML 머리말의 `name` 값이며 웹 UI 화면 표시용 타이틀입니다. |
| `enabled` | `skills.disabled` 목록에 포함되어 있지 않으면 `true`입니다. |
| `usable` | 활성화되어 있고 오류가 없는지 여부입니다. 에이전트에게는 이 값이 `true`인 스킬만 제공됩니다. |
| `problem` | 오류 원인(머리말 누락, 설명 누락 등)입니다. 정상적인 경우 `null`입니다. |
| `files` | SKILL.md를 제외한 부속 파일 목록입니다 (스킬 폴더 기준 상대 경로). |
| `scripts` | 부속 파일 중 파이썬 스크립트(`*.py`) 목록입니다. 실행 도구를 보유한 에이전트가 호출하면 작업 공간의 `.mado/skills/<이름>/` 디렉터리로 복사됩니다. |

→ [스킬](../03-core/09-skills.md)

---

## `GET /api/sessions/{session_id}/personas`

세션에서 실제로 쓰이는 페르소나와 잠금 여부.

```json
{
  "session_id": "a1b2c3d4-...",
  "personas_locked": true,
  "agents": [
    {
      "agent_key": "architect",
      "name": "System Architect",
      "role": "High-Level Architecture & Tech Stack",
      "system_prompt": "당신은 수석 소프트웨어 아키텍트입니다...",
      "is_customized": false
    }
  ]
}
```

| 필드 | 설명 |
| :--- | :--- |
| `personas_locked` | `true`: 첫 사용자 메시지가 전송되어 페르소나가 영구 고정된 세션 (편집 불가) |
| `is_customized` | `conf.json` 기본값에서 사용자 정의 프롬프트로 커스터마이징됨 |

해당 세션이 존재하지 않으면 상태 코드 `404`와 함께 `{"error": "대화 세션을 찾을 수 없습니다: …"}`를 반환합니다.

---

## `POST /api/diagnostics/client`

메인 화면의 스크립트가 보내는 진단 보고입니다. 긴 작업, 연결 끊김과 그 사유, 재접속을 받아
`data/diagnostics/client.log` 에 한 줄씩 적고 `204` 로 답합니다. 연결이 끊긴 순간에도 보낼 수 있도록
웹소켓이 아니라 HTTP 를 씁니다. 8KB 를 넘는 본문은 `413`, JSON 이 아니면 `400` 이며, 한 주소에서 1분에
60건까지 받습니다. 접근 제어는 다른 `/api/*` 와 같습니다.

---

## 헤드리스(Headless) 토론 실행 — `/api/sessions/...` & `/api/graphs/...`

외부 스크립트, CI/CD 파이프라인, 타 에이전트 환경에서 웹 UI 없이도 토론을 시작하고 실시간으로 개입·승인·결과 수신할 수 있는 REST API입니다.
동일한 세션을 웹 브라우저(`/`, `/mobile/{id}`)에서 열면 실시간으로 진행 상황을 함께 모니터링하고 응답할 수 있습니다. 상세 활용 절차는 [헤드리스 자동화와 모바일 원격 승인](../04-workflows/08-headless-and-mobile.md)을 참고하십시오.

| 엔드포인트 | 설명 |
| :--- | :--- |
| `GET /api/graphs` | 저장된 실행 그래프 목록 조회 (`id`, `name`, `agents`, `node_count`, `valid`, `problems`) |
| `GET /api/graphs/{graph_id}` | 단일 실행 그래프 요약 및 노드 목록 조회. 존재하지 않으면 `404` |
| `GET /api/packs` | 워크플로 팩 카탈로그, 설치 상태, 누락된 필수 `.env` 변수명, 시작 프롬프트 조회 ([워크플로 팩](../04-workflows/09-workflow-packs.md)) |
| `GET /api/packs/{pack_id}` | 단일 워크플로 팩의 Preflight 사전 점검 결과 조회 (`404` 미존재) |
| `POST /api/packs/{pack_id}/install` | 팩 비파괴 설치 (`conflict_policy`: `reuse` \| `rename`, `enable_mcp`). **로컬 루프백 + 유휴 전용** (원격 `403`, 진행 중 `409`) |
| `POST /api/packs/{pack_id}/uninstall` | 영수증 기반 비중복·미수정 항목 안전 제거. **로컬 루프백 + 유휴 전용** |
| `POST /api/packs/{pack_id}/launch` | 설치된 팩의 `session_preset`으로 새 대화 생성(`201`, 미설치 `409`) 및 `prompt` 지정 시 첫 턴 즉시 시작 |
| `GET /api/presets` | 저장된 토론 프리셋(`data/presets/`) 목록 및 직전 백업 유무 조회 ([토론 프리셋](../04-workflows/10-debate-presets.md)) |
| `GET /api/presets/{preset_id}` | 프리셋 적용 전 Diff 미리보기 조회 (`?pool_mode=overlay\|exclusive`) |
| `POST /api/presets` | 현재 `conf.json` 또는 지정 `session_id`(잠긴 대화 포함)에서 비밀 없는 프리셋 저장. **로컬 전용(`403`)** |
| `POST /api/presets/{preset_id}/apply` | 직전 구성 자동 백업 후 `conf.json` 전환 및 미잠금 세션 갱신/새 세션 생성. **로컬 + 유휴 전용** |
| `POST /api/presets/restore-backup` | 직전 프리셋 적용 전 상태(`_last_before_load.json`)로 `conf.json` 복구. **로컬 + 유휴 전용** |
| `POST /api/presets/{preset_id}/export-pack` | 프리셋·참조 스킬·그래프를 ADR-071 표준 워크플로 팩 `.zip`으로 다운로드. **로컬 전용** |
| `DELETE /api/presets/{preset_id}` | 저장된 프리셋 삭제. **로컬 전용** |
| `GET /api/sessions?limit=50` | 최근 대화 세션 목록 조회 (세션 ID, 제목, 토론 전략, 참여 에이전트 목록, 진행 여부) |
| `POST /api/sessions` | 새 대화 세션을 생성합니다. 요청 본문: `title`, `strategy`, `graph_id`(`graph_debate` 필수, `adaptive_graph` 선택), `max_rounds`(1~10), `round_mode`(`"fixed"` \| `"until_verified"`), `safety_max_rounds`(3~30), `parallel_limit`(1~10, 기본 3), `tool_mode`(`""` \| `"read_only"` \| `"default"` \| `"review"` \| `"auto"`), `agents`(생략 시 `graph_debate`는 그래프 참여자, 그 외 활성화된 전체 에이전트), `custom_instructions`, `workspace_dir`, `converge_early`, `token_budget`, `sub_debates`, `sub_debate_rounds`(1~5). 상태 코드 `201` 반환 |
| `POST /api/sessions/{id}/turns` | 토론 턴 시작 요청: `{"prompt": "...", "attended": false, "skill_designations": {"architect": ["..."]}, "attachments": ["상대/경로.md"], "webhook_url": "https://..."}`. 접수 시 `202`, 이미 진행 중인 경우 `409` |
| `POST /api/sessions/{id}/interject` | 진행 중인 토론에 실시간 끼어들기 전달: `{"text": "...", "skill_designations": ..., "attachments": ...}`. 진행 중이 아니면 `409` |
| `GET /api/sessions/{id}/waiting` | 현재 사람 응답을 기다리는 카드 스냅샷 조회 (`plan`, `tools`, `questions`, `decision`) |
| `POST /api/sessions/{id}/waiting/{request_id}` | 대기 중인 승인·질문·한도 요청에 응답 (`kind` 생략 시 자동 판별). 원격 및 프록시 경유 요청은 `approver="remote"`로 처리되며 `*_always` 규칙 등록은 `400`으로 차단됩니다(ADR-068). 만료·미존재 `404`, 유휴 세션 `409` |
| `POST /api/sessions/{id}/stop` | 현재까지의 발언 내용을 바탕으로 최종 결론을 도출하도록 토론 중단(Stop) 요청 |
| `GET /api/sessions/{id}/status` | 세션 실행 상태 조회: 진행 중인 경우 현재 페이즈, 상태 메시지, 사용자 응답 대기 여부(계획·도구·질문·한도)를 반환하며, 유휴 상태인 경우 마지막 턴의 상태 반환 |
| `GET /api/sessions/{id}/result?wait=0` | 마지막 턴 결과 조회: 최종 결론, 생성된 아티팩트 목록, 결정 장부, 토큰 사용량, 조기 종료 여부, 무응답 에이전트 목록, 변경된 파일 통계 반환. `wait`(초 단위, 최대 600초) 파라미터로 턴 완료까지 롱 폴링 대기 가능 |
| `GET /api/sessions/{id}/events` | Server-Sent Events(SSE) 스트림: 연결 시 초기 `snapshot` 이벤트, 턴 완료 시 `run_finished` 이벤트 수신. 진행 중인 턴이 없으면 `idle` 이벤트 후 대기 |

오류 발생 시에는 `{"error": "..."}` 형태의 JSON과 함께 적절한 HTTP 상태 코드(`400`: 유효하지 않은 전략/에이전트/`tool_mode`/스킬/빈 요청/`graph_id` 누락·검증 실패/작업 공간 밖 `attachments`/원격 `*_always`/미허용 `webhook_url`, `404`: 세션·그래프·요청 없음, `409`: 턴 충돌 또는 유휴 상태, `502`: LLM 엔드포인트 실패, `500`: `conf.json` 설정 읽기·검증 실패)가 반환됩니다. HTTP 상태 코드는 예외 분류 체계에 따라 자동으로 매핑되며, MCP 도구에서는 동일한 오류 메시지가 `{"error": "...", "http_status": 404}` 형식으로 반환됩니다.

**비대면(Unattended) 턴 실행.** API를 통해 시작된 턴은 기본적으로 사용자가 대화창에 참여하지 않는 `attended=false` 모드로 동작합니다.
계획 승인 카드를 띄우지 않고 자동 승인하며, 도구 보안 정책상 "사용자 확인(Ask)"으로 분류된 호출은 안전을 위해 자동 거부되고,
예산 한도 도달 시에도 별도 확인 없이 즉시 발언을 마무리합니다. 웹 UI·모바일(`/mobile/{id}?tab=action`) 또는 `POST /api/sessions/{id}/waiting/{request_id}`로 직접 응답하고자 하는 경우 `"attended": true`로 지정합니다.

**아웃바운드 웹훅 (`conf.json` `webhooks`).** `webhooks.enabled: true`와 `allowed_hosts`가 설정된 경우 `POST /api/sessions/{id}/turns`에 `webhook_url`을 전달해 `waiting_for_human` 및 `turn_finished` 이벤트를 비동기 수신할 수 있습니다(`X-MADO-Event`, 선택적 `X-MADO-Signature-256` HMAC-SHA256 서명, 링크로컬/메타데이터 IP 차단, 5xx 지수 백오프 재시도).

```bash
curl -s -X POST http://127.0.0.1:8000/api/sessions -H "Content-Type: application/json" -d '{"max_rounds": 2}'
curl -s -X POST http://127.0.0.1:8000/api/sessions/<id>/turns -H "Content-Type: application/json" -d '{"prompt": "..."}'
curl -s "http://127.0.0.1:8000/api/sessions/<id>/result?wait=300"
```

---

## MADO를 외부 MCP 서버로 제공 — `/mcp`

MADO의 토론 오케스트레이션 기능을 Model Context Protocol(MCP Streamable HTTP) 도구로 외부에 제공합니다.
제공 도구: `list_agents`, `list_graphs`, `list_skills`, `list_packs`, `list_presets`, `list_debates`, `start_debate`, `interject_debate`, `get_debate_status`, `get_debate_result`(완료 대기 중 진행 알림 지원), `stop_debate`.
`start_debate`는 `pack_id`, `graph_id`, `tool_mode`, `parallel_limit`, `skill_designations`, `attachments`, `attended`를 지원하며, 기존 `session_id`를 전달하면 해당 대화 세션의 맥락을 이어서 추가 질문을 진행할 수 있습니다.

```bash
claude mcp add --transport http mado http://127.0.0.1:8000/mcp
```

---

## 웹 화면 경로

| 경로 | 설명 |
| :--- | :--- |
| `/` | 메인 전문가 화면 (사이드바 + 로스터 패널 + 토론 피드 + 산출물 뷰어) |
| `/packs` | 워크플로 팩 카탈로그 · 사전 점검(Preflight) · 원클릭 설치/실행 · `.zip` 가져오기 (ADR-071) |
| `/mobile` · `/mobile/{session_id}` | 모바일 전용 화면 (대화 목록 · 3-탭 토론/원격 승인·질문 응답/산출물, `?tab=action` 딥링크 지원) |
| `/stage` · `/stage/{session_id}` | 3D 로봇 토론장 및 완료 턴 다시 보기 |
| `/focus/{session_id}?agents=...` | 선택한 에이전트 발언 모아 보기 전용 창 |
| `/changes/{session_id}` | 파일 변경 내역(쓰기 도구별 Diff) 전용 창 |
| `/personas/{session_id}` | 세션별 페르소나 편집 |
| `/graphs/{graph_id}` | 그래프 토론 편집기 |
| `/compare?a=<id>&b=<id>` | 두 대화 세션 나란히 비교 및 결론 평가 |
| `/trial` · `/trial/easy` · `/trial/admin` | 체험 서버, 비엔지니어 쉬운 화면, 체험 운영자 대시보드 |

---

## 인증 및 접근 제어

* **로컬 루프백(`127.0.0.1` / `localhost`)**에서 유입되는 요청은 마스터 권한으로 간주하여 별도 인증 없이 즉시 허용합니다.
* **외부 원격 접속 시**에는 원격 접속 토큰(`.env`의 `MADO_ACCESS_TOKEN`)이 필요합니다. 웹 브라우저는 `/login` 페이지에서
  토큰으로 로그인하여 쿠키(7일간 유지)로 인증하며, REST API(`/api/*`) 및 MCP 서버(`/mcp`) 엔드포인트는 `Authorization: Bearer <토큰>`
  헤더를 통해 인증합니다. 잘못된 토큰을 반복 입력할 경우 계정 잠금 정책이 동일하게 적용됩니다 (잠금 상태 시 `429 Too Many Requests`).
* 토큰이 설정되지 않은 경우 외부 원격 접속은 기본 차단됩니다. 체험 모드가 활성화된 경우 일반 방문자는 `/trial` 하위 페이지만 이용 가능하며 `/api/*` 엔드포인트는 접근할 수 없습니다.
* 타 사이트로부터의 무단 접근을 방지하기 위해 CSRF 및 교차 출처(Cross-Origin) 요청은 출처와 관계없이 엄격히 거부합니다.

## 관련 문서

- [설치와 첫 실행](../02-getting-started/01-installation.md#6-확인) — 기동 확인 절차
- [헤드리스 자동화와 모바일 원격 승인](../04-workflows/08-headless-and-mobile.md) — API·MCP·웹훅·모바일 실전 활용
- [MCP 호스트](../03-core/04-mcp-host.md) — 서버 상태의 의미
- [에이전트 풀과 페르소나](../03-core/02-agent-pool.md) — `is_live` 판정

---

> 다음: [프로젝트 구조](02-project-layout.md)
