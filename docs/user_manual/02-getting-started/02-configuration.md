# conf.json 설정

> 상위: [시작하기](README.md) · 이전: [설치와 첫 실행](01-installation.md)

`conf.json`은 MADO 시스템의 **배포 설정 단일 정본(Source of Truth)**입니다. 에이전트 목록, 모델 지정, 엔드포인트 URL, 자격 증명, 도구 권한, 발언 순서, MCP 도구 서버 목록이 모두 이곳에 선언됩니다.

구현 메커니즘과 원리는 [설정 레이어](../03-core/01-config-layer.md) 문서를 참고하시기 바랍니다. 본 문서는 각 설정 항목을 "무엇을 어떻게 작성해야 하는가"를 안내합니다.

---

## 전체 구조

```json
{
  "app":         { "llm_concurrency": 0 },
  "llm":         { "sequential_thinking": { }, "fallback": { } },
  "plan_approval": { "enabled": true, "timeout": 600 },
  "tool_loading": { "enabled": true, "core_tools": [], "min_saving_tokens": 1000 },
  "tool_output_compaction": { "enabled": true, "stale_rounds": 3, "min_chars": 8000, "min_usage": 0.5 },
  "mcp_servers": { "<서버이름>": { } },
  "agents":      { "<에이전트키>": { "sequential_thinking": { } } },
  "tool_security": { },
  "skills":      { "dir": "skills", "disabled": [] },
  "plugins":     { },
  "trial":       { "enabled": false }
}
```

---

## JSON 에 없는 두 가지 규칙

### 주석 — `//` 로 시작하는 키

표준 JSON 사양에는 주석 문법이 정의되어 있지 않습니다. MADO 시스템은 **객체 키가 `//` 접두사로 시작할 경우 개발자 설명 주석으로 간주하고 파싱 시 안전하게 필터링**합니다. 값은 단일 문자열 또는 여러 줄을 표현하는 문자열 배열 형태로 작성할 수 있습니다.

```json
"// filesystem": [
  "공용 작업 공간 파일 I/O (공식 서버, 도구 14종).",
  "지정한 디렉터리 밖 경로는 서버가 자체적으로 차단합니다."
],
"filesystem": { "command": "${NODE_BIN:-node}", "enabled": true }
```

설명 주석 자체가 유효한 JSON 키-값 데이터의 일부이므로, 웹 UI 화면에서 에이전트를 추가하거나 삭제하더라도 파일 내의 주석이 지워지지 않고 안전하게 보존됩니다.

### 여러 줄 글 — 문자열 배열 활용

`system_prompt`나 `prompt_template`과 같은 장문의 프롬프트는 문자열 배열 형태로 줄 단위로 나누어 작성할 수 있으며, 시스템이 읽어 들일 때 개행 문자(`\n`)로 자동 결합합니다. 장문의 지침을 `\n` 이스케이프 문자로 한 줄에 뭉개어 작성하지 않아도 되므로 사용자가 직접 읽고 편집하기에 매우 용이합니다.

```json
"system_prompt": [
  "당신은 수석 소프트웨어 아키텍트입니다.",
  "확장성과 유지보수성을 고려하여 구조를 제안하세요."
]
```

---

## `app` — 서버 기동

```json
"app": {
  "host": "${APP_HOST:-${HOST:-127.0.0.1}}",
  "port": "${APP_PORT:-${PORT:-8000}}",
  "db_url": "${APP_DB_URL:-sqlite+aiosqlite:///./multiagent.db}",
  "debug": true
}
```

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `host` | str | `127.0.0.1` | Uvicorn 바인딩 호스트 주소입니다. |
| `port` | int | `8000` | HTTP 서비스 포트입니다 (문자열로 입력해도 정수로 자동 변환됩니다). |
| `db_url` | str | `sqlite+aiosqlite:///./multiagent.db` | 비동기 SQLAlchemy 연결 URI입니다. PostgreSQL은 `postgresql+asyncpg://사용자:비밀번호@호스트/DB`이며 [사전 준비 사항](../03-core/07-persistence.md#postgresql-로-운영하기)을 확인하십시오. 비밀번호 등 민감 정보는 `.env`의 `APP_DB_URL`로 분리 관리할 수 있으며, 기동 로그에는 마스킹되어 안전하게 출력됩니다. |
| `db_pool_size` | int | `10` | PostgreSQL 연결 풀(Connection Pool) 크기입니다. SQLite 환경에서는 사용되지 않습니다. |
| `db_max_overflow` | int | `10` | 연결 풀 크기를 초과하여 일시적으로 추가 생성할 수 있는 최대 커넥션 수입니다. |
| `debug` | bool | `true` | 코드 변경 감지 자동 재시작 및 상세 DB 쿼리 로깅 활성화 여부입니다. |
| `llm_concurrency` | int | `0` | 서버 전역 LLM 동시 요청 수 상한입니다 (`0`이면 무제한). 상한 초과 시 대기열(FIFO)에서 순차 대기합니다. |

### 원격 접속 토큰 (다른 PC 에서 접근 시)

MADO는 기본적으로 로컬 루프백(`127.0.0.1`) 환경에서만 인입 요청을 허용합니다. 동일 폐쇄망 내의 다른 PC에서 원격 접속하여 협업하려면 `APP_HOST=0.0.0.0`으로 개방하고, **서버 머신의 관리자(소유자)가 발급한 토큰을 통해 로그인**하도록 통제합니다.

| 접속 유형 | 접근 제어 규칙 |
| :--- | :--- |
| 서버 머신 로컬 접속 (`127.0.0.1`, `::1`) | 추가 인증 없이 즉시 이용 가능합니다. 우측 상단 정보(ⓘ) 버튼 옆에 관리용 **열쇠 아이콘**이 표시됩니다. |
| 외부 네트워크 원격 접속 | `/login` 페이지에서 관리자 토큰 입력 필수. 인증 성공 시 세션 쿠키가 **7일간** 유지됩니다. 우측 상단에 로그아웃 버튼이 제공됩니다. |
| 토큰 누락 또는 형식 오류 시 | 외부 네트워크 인입 접속을 **전면 차단**합니다 (보수적 실패 방어: 토큰 설정을 실수로 누락하더라도 외부로 문이 열리지 않습니다). |

**하위 호환 — 외부에 개방된 서버인데 `.env`에 토큰이 누락된 경우:** 토큰 기능 도입 전부터 `0.0.0.0`으로 운용하던 인스턴스는 업데이트 직후 토큰이 부재합니다. 서버 머신에서 **최초로 화면을 여는 순간** 신규 난수 토큰을 자동 생성하여 `.env`에 저장 및 적용하고 팝업으로 알립니다: "외부 사용자 인증 토큰이 없어 새 토큰(`토큰`)으로 서버를 시작했습니다. `.env`에 저장하였습니다." 그 전까지 외부 PC의 접근은 엄격히 차단됩니다. 단, `127.0.0.1`로만 개방된 서버, 이미 유효한 토큰이 존재하는 경우, 혹은 `.env`에 **값이 기재되어 있으나 형식이 잘못된 경우**(소유자의 의도적 설정을 임의 덮어쓰지 않음)에는 자동 생성하지 않습니다.

- **토큰 규격**: `.env` 파일의 `MADO_ACCESS_TOKEN` 설정값입니다. 영문 대소문자와 숫자로 구성된 **정확히 24자리 문자열**이어야 합니다. `.env` 파일은 Git 버전 관리와 폐쇄망 배포 번들에서 철저히 제외됩니다.
- **열쇠 관리 창 (서버 머신 로컬 전용)**: ① `.env` 파일의 토큰 반영 — 수동 편집한 토큰을 서버 재기동 없이 즉시 메모리에 적용합니다. ② 신규 난수 토큰 생성 후 `.env` 저장 — 암호학적 난수로 새 토큰을 생성하여 파일 저장에 성공했을 때만 메모리에 반영하며 모달 창에 단 1회 표시합니다. 어느 쪽이든 **기존의 모든 원격 세션이 일괄 만료**되어 로그인 페이지로 리다이렉트됩니다.
- **잠긴 IP 해제 기능 (서버 로컬 전용)**: 무차별 대입 실패로 차단된 IP 목록과 잔여 시간을 확인하고, `해제` 또는 `모두 해제` 버튼을 통해 15분의 타임아웃을 즉시 해제할 수 있습니다.
- **보안 감사 로그**: 인증 잠금 및 해제 이력은 `data/security/login_audit.jsonl` 파일에 구조화되어 영구 기록됩니다. **사용자가 입력했던 토큰 평문은 절대 기록하지 않습니다.** 파일 크기가 5MB를 초과하면 로테이션을 수행합니다.
- **차단 메커니즘**: 모든 페이지, 웹소켓 채널, `/api/*` 경로, 파일 다운로드를 최외곽에서 검증하는 단일 보안 미들웨어(`app/common/security.py`)가 전담합니다. 5회 연속 인증 실패 시 해당 IP를 15분간 차단하며, 로컬 루프백 요청에 대해서도 Host 및 Origin 헤더를 엄격히 검증하여 악성 웹사이트의 CSRF/DNS 리바인딩 공격을 원천 차단합니다.

> ⚠️ **기본 통신에 HTTPS 암호화가 적용되어 있지 않습니다.** 동일 내부망에서 패킷 스니핑이 가능한 사용자가 존재할 경우 로그인 토큰과 쿠키가 탈취될 수 있습니다. 암호화 채널이 필요한 환경이라면 `ssh -L 8000:127.0.0.1:8000 서버머신`과 같이 SSH 로컬 포트 포워딩 터널을 구성하여 접속하십시오.
>
> ⚠️ **리버스 프록시 뒷단에 직접 배치하지 마십시오.** 모든 인입 요청이 프록시의 루프백 주소(`127.0.0.1`)로 유입되어 누구나 관리자 권한을 획득하는 보안 사고가 발생합니다. 안전장치로, 루프백 요청이라도 `X-Forwarded-For`·`Forwarded`·`Via`·`CF-Connecting-IP`·`Tailscale-User-Login` 같은 프록시 헤더가 붙어 있으면 원격 접속으로 보고 토큰 로그인을 요구합니다. 다만 헤더를 붙이지 않는 프록시는 가려낼 수 없으므로 원칙은 그대로입니다.

### 휴대폰에서 보기 (`/mobile`)

휴대폰 브라우저에서 `http://<서버 주소>:8000/mobile` 을 열면 폰 화면에 맞춘 **읽기 전용** 화면이 나옵니다. 원격 접속이므로 위의 토큰으로 로그인합니다. PC 화면(`/`) 오른쪽 위 `쉬운 화면` 왼쪽의 `모바일 화면` 단추로도 열 수 있고, PC 화면을 폭이 좁은 화면에서 열면 아래쪽에 `휴대폰 화면으로` 단추가 뜹니다.

| 화면 | 내용 |
| :--- | :--- |
| `/mobile` | 최근 대화 목록. 진행 중이면 회전 표시, 사람의 답을 기다리면 `응답 대기` 배지와 위쪽 안내 띠가 붙습니다. |
| `/mobile/<대화 ID>` | 아래쪽 `토론` 탭은 실시간 발언(최근 2턴, `이전 턴 더 보기`로 더 불러옴), `결과` 탭은 보고서·코드·다이어그램 산출물(복사·다운로드)입니다. |

계획 승인, 도구 실행 승인, 에이전트 질문 답변, 새 요청 보내기는 아직 **PC 화면에서** 합니다. 휴대폰 화면은 응답이 필요할 때 노란 띠로 알려 줍니다.

**집 밖에서 접속하려면** 서버 PC 와 폰에 [Tailscale](https://tailscale.com)을 설치하고, 서버를 `APP_HOST=0.0.0.0` 으로 띄운 뒤 폰에서 PC 의 Tailscale 주소(`http://100.x.y.z:8000/mobile`)로 **직접** 접속하십시오. 연결이 암호화되고 인터넷에 공개되지 않습니다. 개인 비상업 용도는 무료 요금제로 충분합니다. `tailscale serve`·`tailscale funnel`, cloudflared, ngrok 같은 프록시 방식은 쓰지 마십시오.

---

## `llm` — 전역 LLM 기본값

여기에 선언된 기본값들은 개별 에이전트 설정에서 동일한 키를 **명시적으로 오버라이드하지 않는 한** 모든 에이전트에게 일괄 상속됩니다. 사내 공용 게이트웨이나 로컬 추론 서버를 연동할 때는 이 전역 설정 블록 하나만 수정하시면 됩니다.

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `model` | str | `openai/gpt-4o` | LiteLLM 규격의 `<공급자>/<모델명>` 문자열입니다. |
| `api_base` | str | – | 대상 엔드포인트 URL입니다 (`api_url`, `base_url`로 기재해도 동일하게 인식됩니다). |
| `api_key` | str | – | 인증 API 키입니다 (로컬 추론 모델인 경우 비워둘 수 있습니다). |
| `api_version` | str | – | Azure OpenAI 전용 API 버전입니다. |
| `provider` | str | – | LiteLLM 공급자 타입을 강제 지정할 때 사용합니다. |
| `temperature` | float | `0.4` | 생성 다양성을 조절하는 샘플링 온도값입니다 (0.0 ~ 2.0). |
| `top_p` | float | – | 뉴클리어스 샘플링 확률 임계치입니다. |
| `max_tokens` | int | `4096` | 단일 응답당 최대 출력 토큰 상한선입니다. |
| `max_context_window` | int | `128000` | **모델 엔드포인트의 실제 수용 한도에 맞추어 반드시 설정하십시오.** |
| `timeout` | float | `600` | 응답 청크 간 최대 대기 시간(초)입니다. 전체 응답 완료 시간이 아니라 스트리밍 침묵 허용 시간이므로 길게 설정하는 것을 권장합니다. |
| `num_retries` | int | `2` | 일시적 네트워크 장애 시 자동 재시도 횟수입니다. |
| `drop_params` | bool | `true` | 대상 엔드포인트가 지원하지 않는 부가 파라미터를 자동 필터링합니다. |
| `prompt_cache` | string | `"5m"` | Claude 연동(Anthropic·Bedrock·Vertex·Azure) 프롬프트 캐시 수명(TTL)입니다. `"5m"`, `"1h"`, `"off"` 중 하나이며 타 공급자 연결에는 영향이 없습니다. |
| `max_tool_iterations` | int | `30` | 단일 발언 내에서 허용되는 MCP 도구 호출 루프 최대 횟수입니다 (1~100). |
| `extra_headers` | dict | `{}` | 사내 게이트웨이 요구 커스텀 HTTP 헤더 맵입니다. |
| `extra_body` | dict | `{}` | 업스트림 요청에 포함할 커스텀 JSON 바디 필드입니다. |

> **`max_context_window` 설정 시 주의사항**: 토론의 전체 대화 이력(전사)이 이 설정값을 기준으로 자동 절삭됩니다. 실제 모델의 물리적 수용 한도보다 과도하게 크게 지정할 경우, 잘리지 않은 채 초과 토큰이 전송되어 엔드포인트로부터 400 Bad Request 오류를 반환받게 됩니다.

### 개별 모델 폴백 — `llm.fallback`

에이전트가 개별 연결을 사용하다가 네트워크 장애 등으로 실패할 경우 전역 기본 연결로 폴백하도록 설정합니다 (ADR-030). 에이전트에게 상속되는 값이 아니라 전역 연결에 딸린 설정입니다.

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `llm.fallback.enabled` | bool | `false` | 활성화하면 인증 실패·모델명 오류·연결 실패·응답 없음·서버 오류 시 대체 연결로 폴백합니다. |
| `llm.fallback.retry_after` | float | `60` | 실패한 연결을 재시도하기까지의 대기 시간(초)입니다. 대기 중에는 즉시 폴백 연결로 전송하며, `0`이면 매번 원래 모델부터 시도합니다. |
| `llm.fallback.order` | list | `[]` | 폴백 연결 순서입니다. 에이전트 키(해당 에이전트의 연결) 또는 `"llm"`(전역 기본 연결)을 지정합니다. 비워 두면 전역 연결만 사용하며, 목록에 없는 연결로는 폴백하지 않습니다(ADR-056). |
| `agents.<키>.allow_fallback` | bool | `true` | `false`이면 이 에이전트는 폴백을 사용하지 않습니다. 프롬프트를 지정된 모델로만 전송해야 할 때 설정합니다. |
| `agents.<키>.max_concurrency` | int | `0` | 이 에이전트가 사용하는 단일 연결(모델·주소·키 일치)에 동시에 전송할 수 있는 요청 수 상한입니다. `0`이면 제한이 없습니다. `llm.max_concurrency`를 지정하면 별도 설정이 없는 에이전트가 상속하며, 서버 전체 상한(`app.llm_concurrency`)과 함께 적용됩니다(ADR-056). |

> **주의**: 개별 모델이 사내 모델이고 전역이 외부 API인 배치에서는 폴백이 대화와 작업 공간 내용이 외부로 나가는 경로가 됩니다. 해당 에이전트에 `allow_fallback: false`를 지정하십시오. 동작 조건과 기록 방식은 [LLM 통합](../03-core/03-llm-integration.md#개별-모델-연결-실패-시-전역-모델로-폴백)을 참고하십시오.

### 상속 규칙

- 개별 에이전트 설정에서 값을 비워두거나(`${VAR}`가 빈 문자열로 치환된 경우) 항목 자체를 생략하면 `llm` 전역 설정을 그대로 상속받습니다.
- 상호 호환 별칭 그룹 중 하나만 지정하더라도 그룹 전체의 기본값을 덮어씁니다: `api_base`/`api_url`/`base_url`, `provider`/`custom_llm_provider`.

---

## `llm.sequential_thinking` — 단계적 사고

```json
"sequential_thinking": {
  "enabled": true,
  "mode": "prompt",
  "max_steps": 5,
  "show_steps": true
}
```

| mode | 동작 방식 | 권장 적용 대상 |
| :--- | :--- | :--- |
| `prompt` | 순차적 단계별 사고 프로토콜을 시스템 프롬프트에 자동 주입합니다. | 로컬 모델을 포함한 모든 일반 LLM |
| `native` | `reasoning_effort` 또는 `thinking` 파라미터를 API 요청 본문에 직접 전달합니다. | 공급자 네이티브 추론 지원 모델 (OpenAI o-series, Claude 3.7 등) |
| `mcp` | sequential-thinking MCP 공식 도구 서버를 강제 호출하도록 유도합니다. | 해당 MCP 서버가 활성화된 환경 |

`show_steps: false`로 설정할 경우 최종 결론 텍스트만 토론 피드에 노출하고 중간 사고 과정은 접어둡니다. `native` 모드에서는 `reasoning_effort`(`minimal`|`low`|`medium`|`high`) 및 `thinking_budget_tokens` 파라미터를 추가 지정할 수 있습니다.

개별 에이전트 블록의 `sequential_thinking` 설정은 전역 설정과 **키 단위로 병합**되므로, 변경을 원하는 특정 옵션만 부분 선언하시면 됩니다.

---

## `mcp_servers` — 도구 서버

```json
"filesystem": {
  "command": "${NODE_BIN:-node}",
  "args": [
    "${MCP_NODE_HOME:-./mcp_node}/node_modules/@modelcontextprotocol/server-filesystem/dist/index.js",
    "${WORKSPACE_DIR:-./workspace}"
  ],
  "enabled": true
}
```

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `command` | str | 필수 | 실행 파일 명령어입니다 (`node`, `python` 등). |
| `args` | list[str] | `[]` | 프로세스 기동 시 전달할 명령행 인자 목록입니다. |
| `env` | dict[str,str] | `{}` | 자식 프로세스에 주입할 추가 환경변수 맵입니다. |
| `enabled` | bool | `true` | 비활성화(`false`) 시 서버 프로세스를 기동하지 않습니다. |

기본 탑재된 도구 서버들의 상세 사양은 [MCP 호스트](../03-core/04-mcp-host.md#기본-구성-서버) 문서를 참고하시기 바랍니다.

---

## `agents` — 에이전트 정의

```json
"architect": {
  "name": "System Architect",
  "role": "High-Level Architecture & Tech Stack",
  "model": "${ARCHITECT_MODEL:-${LLM_MODEL:-anthropic/claude-3-5-sonnet-20241022}}",
  "api_base": "${ARCHITECT_API_BASE}",
  "api_key": "${ANTHROPIC_API_KEY}",
  "temperature": 0.5,
  "debate_priority": 20,
  "debate_stance": "proponent",
  "allowed_mcp_servers": ["filesystem", "memory", "fetch"],
  "system_prompt": [
    "당신은 수석 소프트웨어 아키텍트입니다.",
    "시스템 아키텍처 설계, 모듈 분리, 기술 스택 선정을 전담합니다."
  ]
}
```

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `name` | str | 필수 | UI 화면에 표시되는 에이전트 이름입니다. |
| `role` | str | 필수 | 에이전트의 전문 도메인 역할 설명입니다. |
| `enabled` | bool | `true` | 비활성화(`false`) 시 에이전트 풀에 등록되지 않습니다. |
| `allowed_mcp_servers` | list[str] | `[]` | 해당 에이전트에게 호출 권한이 허용된 MCP 도구 서버 목록입니다. |
| `allowed_skills` | list[str] | `[]` | 해당 에이전트가 불러 사용할 수 있는 스킬(스킬 폴더명) 목록입니다. [스킬](../03-core/09-skills.md)을 참조하십시오. |
| `allowed_modalities` | list[str] | `[]` | @언급된 파일 및 도구가 반환한 미디어 파일 중 본문 내용을 모델에게 직접 전달할 형식 목록입니다 (`image`, `audio`, `video`, `document`). 비어 있는 경우 텍스트 및 파일 경로 문자열만 전달됩니다. [입력 모달리티](../04-workflows/01-debate-turn.md#입력-모달-파일-내용을-직접-전달) 가이드를 참조하십시오. |
| `peer_consultation` | object | 없음 | `allowed_mcp_servers` 에 `"peers"` 가 있을 때 질의 대상 에이전트(`targets`)와 피자문 전문가의 도구 상한(`max_tool_iterations`, 기본 3)입니다. [동료 자문 (peers)](../03-core/10-peer-consultation.md)을 참조하십시오. |
| `debate_priority` | int | `100` | 라운드 내 발언 순서입니다. 값이 작을수록 선순위이며, 동일할 경우 파일 선언 순서를 따릅니다. |
| `debate_stance` | str | `neutral` | 토론 진영 속성이며 `proponent`(제안), `critic`(비판), `neutral`(중립)을 지원합니다 (디베이트 전략에서 활용). |
| `system_prompt` | str \| list[str] | `""` | 에이전트의 기본 시스템 프롬프트(페르소나)입니다. |
| 기타 LLM 파라미터 | – | `llm` 상속 | `model`, `api_base`, `temperature` 등의 설정을 개별 오버라이드할 수 있습니다. |

**`orchestrator` 키는 필수 항목입니다.** 누락될 경우 스키마 검증에서 즉시 거부(오류 처리)되며, UI 상에서도 비활성화하거나 삭제할 수 없습니다. 오케스트레이터는 토론 진행 총괄과 최종 종합 보고서 작성을 전담하는 시스템의 핵심 제어자이기 때문입니다.

---

## `skills` — 스킬 디렉터리 및 활성화 설정

```json
"skills": {
  "dir": "${SKILLS_DIR:-skills}",
  "disabled": []
}
```

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `dir` | str | `"skills"` | 스킬 디렉터리 경로입니다(`<dir>/<이름>/SKILL.md`). 상대 경로인 경우 프로젝트 루트 기준입니다. 소스 갱신 패키지가 기본 `skills/` 디렉터리를 통째로 교체하므로, 사용자 정의 스킬은 별도 디렉터리에 보관해 주십시오. |
| `disabled` | list[str] | `[]` | 비활성화할 스킬 목록입니다. 여기에 등록되지 않은 스킬은 활성화 상태를 유지합니다. 로스터 패널의 스킬 스위치 조작 시 이 목록이 갱신됩니다. |

두 설정값 모두 진행 중인 대화 세션에도 다음 발언부터 즉시 적용됩니다. 스킬 작성 규칙과 동작 원리는 [스킬](../03-core/09-skills.md) 문서를 참조하십시오.
`mcp_servers` 항목에 `skills`라는 이름의 서버는 등록할 수 없습니다 (스킬 도구 이름 `skills__…`와 충돌합니다).

---

## `plugins` — 토론 전략과 호스트 도구 플러그인

애플리케이션 코드를 수정하지 않고 토론 전략과 호스트 도구를 플러그인 형태로 확장합니다. 전용 디렉터리에 파이썬 파일을 배치하거나, 설치된 패키지의 `mado.strategies` 또는 `mado.host_tools` 엔트리포인트(entry point)로 등록합니다.

```json
"plugins": {
  "strategies_dir": "strategies",
  "host_tools_dir": "host_tools",
  "disabled": []
}
```

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `strategies_dir` | str | `"strategies"` | 토론 전략 플러그인 디렉터리 경로입니다. 상대 경로 지정 시 프로젝트 루트 기준이며, 빈 문자열로 설정 시 디렉터리 탐색을 비활성화합니다. |
| `host_tools_dir` | str | `"host_tools"` | 호스트 도구 플러그인 디렉터리 경로입니다. 규칙은 동일합니다. |
| `disabled` | list[str] | `[]` | 로드에서 제외할 비활성화 플러그인 목록입니다. 파일/폴더 이름(`.py` 제외)이나 등록된 엔트리포인트 이름을 지정합니다. |

> [!WARNING]
> **플러그인은 메인 애플리케이션과 동일한 시스템 권한으로 실행되는 파이썬 코드입니다.** 플러그인 디렉터리에 파일을 배치하는 것은 파이썬 패키지를 시스템에 설치하는 것과 동일한 보안 위험을 갖습니다. 서버 기동 시 1회만 로드되므로 파일 수정 후에는 서버를 재시작해야 합니다. 에이전트 도구의 쓰기 접근은 파일 보호 정책으로 차단되며, 기본 작업 공간(Workspace) 내부의 디렉터리는 플러그인 경로로 지정할 수 없습니다.

로드에 실패한 플러그인이 있더라도 서버 기동이 중단되지 않습니다. 실패 원인은 서버 로그, `GET /api/plugins` 엔드포인트 응답, 로스터 패널의 전략 선택 상자 옆 경고 아이콘에서 확인할 수 있습니다.

호스트 도구 플러그인은 에이전트 카드의 **도구** 패널에 표시되며, 활성화 시 해당 에이전트의 `allowed_mcp_servers` 목록에 플러그인 접두사가 추가됩니다. 도구 호출 시 MCP 도구와 동일하게 도구 보안 정책의 검증을 거치며, 위험 등급을 명시하지 않은 플러그인은 기본 모드에서 사용자 승인을 요구하고 읽기 전용 모드에서는 실행이 거부됩니다. 보안 정책 규칙은 `mcp(접두사/도구이름)` 형식으로 설정합니다. 상세 작성법과 예제는 [플러그인 개발 가이드](../03-core/11-plugins.md)를 참조하십시오.

---

## `plan_approval` — 계획 승인

오케스트레이터의 계획(Round 0) 수립 후 본 토론 개시 전에 사용자 승인 카드를 표시합니다.

```json
"plan_approval": {
  "enabled": true,
  "timeout": 600
}
```

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `enabled` | bool | `true` | `false`이면 계획 직후 사용자 대기 없이 즉시 토론을 진행합니다. |
| `timeout` | int | `600` | 승인 카드 대기 제한시간(초)입니다 (30 ~ 86400). 만료 시 턴이 approval 단계로 멈춥니다. |

승인 카드에서는 전문가별 태스크 및 완료 기준을 직접 수정한 뒤 승인하거나, 수정 요청 의견을 전달하여 계획을 재생성하도록 지시할 수 있습니다. 자세한 원리는 [오케스트레이션 엔진](../03-core/05-orchestration-engine.md#계획-승인-plan_approval)을 참고하십시오.

---

## `tool_loading` — 도구 스키마 온디맨드 로딩

다수의 도구를 보유한 에이전트의 입력 토큰 소모를 줄이기 위해, 자주 사용하는 핵심 도구 스키마만 선별하여 상시 로드하고 나머지는 지연 로딩합니다.

```json
"tool_loading": {
  "enabled": true,
  "core_tools": ["read_text_file", "list_directory", "search_files", "add_observations", "execute_python_code", "list_workspace_files", "git_status", "git_diff_unstaged"],
  "min_saving_tokens": 1000
}
```

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `enabled` | bool | `true` | 도구 스키마 지연 로딩 활성화 여부입니다. 목록 탐색을 잘 처리하지 못하는 소형 모델의 경우 `false`로 권장합니다. |
| `core_tools` | list[str] | 기본 8종 | 항상 상시 주입할 도구 이름, 전체 이름(`git__git_log`), 또는 서버 키(`git`) 목록입니다. 파일 쓰기 도구와 3개 이하 도구 서버는 자동으로 항상 로드됩니다. |
| `min_saving_tokens` | int | `1000` | 분할로 절감되는 토큰이 이 값 미만이면 전체 스키마를 분할 없이 상시 로드합니다. |

---

## `tool_output_compaction` — 대용량 파일 읽기 결과 압축

도구 루프 내 컨텍스트 사용률이 임계치를 초과할 때, 오래된 대용량 파일 읽기 결과를 스텁(요약 안내)으로 교체하여 컨텍스트 윈도우를 확보합니다.

```json
"tool_output_compaction": {
  "enabled": true,
  "stale_rounds": 3,
  "min_chars": 8000,
  "min_usage": 0.5
}
```

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `enabled` | bool | `true` | 오래된 파일 읽기 결과 압축 활성화 여부입니다. |
| `stale_rounds` | int | `3` | 압축 대상이 되기 위해 경과해야 하는 최소 도구 루프 라운드 수입니다. |
| `min_chars` | int | `8000` | 압축 대상이 되는 최소 텍스트 글자 수입니다. |
| `min_usage` | float | `0.5` | 컨텍스트 사용률(0.0~1.0)이 이 비율을 초과할 때만 압축을 수행합니다. |

---

## `trial` — 다중 사용자 체험 모드

사내 공용 서버에서 방문자 계정(이름/PIN) 기반으로 안전하게 템플릿 토론을 체험할 수 있도록 합니다.

```json
"trial": {
  "enabled": false,
  "templates_dir": "trial_templates",
  "notice": "사내 공용 체험 서버입니다."
}
```

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `enabled` | bool | `false` | 체험 모드 활성화 여부입니다. `true` 시 비인증 원격 접속자가 체험 방문자 권한으로 자동 전환됩니다. |
| `templates_dir` | str | `"trial_templates"` | 공식 템플릿 JSON 파일이 저장된 디렉터리 경로입니다. |
| `notice` | str | `""` | 체험 화면 하단에 상시 고지되는 운영 공지 문구입니다. |

상세한 사용법과 권한 모델은 [체험 서버와 비엔지니어 화면](../04-workflows/06-trial-and-easy-mode.md)을 참조하십시오.

---

## 환경변수 치환

모든 문자열 타입 설정값에 적용됩니다.

| 문법 포맷 | 치환 동작 |
| :--- | :--- |
| `${VAR}` | 해당 환경변수가 없으면 빈 문자열로 치환되어 "미설정" 상태로 간주되고 상위 설정을 상속합니다. |
| `${VAR:-기본값}` | 해당 환경변수가 없으면 지정한 기본값을 채택합니다. |
| `${A:-${B:-기본값}}` | 다단계 중첩 치환을 완벽히 지원합니다. |

시스템 특수 환경변수:

| 환경변수명 | 용도 및 기본 동작 |
| :--- | :--- |
| `PYTHON_BIN` | 파이썬 MCP 도구 서버 실행기입니다. 미지정 시 **메인 앱과 동일한 파이썬 인터프리터**(`sys.executable`)로 자동 바인딩됩니다. |
| `NODE_BIN` | Node.js 실행 바이너리입니다 (기본값: `node`). |
| `MCP_NODE_HOME` | Node MCP 도구 서버 설치 디렉터리 경로입니다 (기본값: `./mcp_node`). |
| `MCP_SANDBOX_HOME` | 파이썬 샌드박스 서버 디렉터리 경로입니다 (기본값: `./mcp_sandbox`). |
| `WORKSPACE_DIR` | 에이전트 공용 작업 공간 디렉터리입니다. **애플리케이션 기동 시 절대 경로로 자동 정규화**됩니다. |

`WORKSPACE_DIR`을 절대 경로로 고정하는 이유: 파일 시스템 서버(Node.js)와 샌드박스 서버(Python)는 서로 독립된 프로세스이며 각자의 현재 작업 디렉터리(cwd)를 기준으로 상대 경로를 해석합니다. 이를 절대 경로로 고정하지 않으면 동일한 `./workspace` 경로를 전달하더라도 두 서버 프로세스가 서로 다른 물리 디렉터리를 참조하는 치명적인 경로 불일치 결함이 발생하기 때문입니다.

---

## 엔드포인트 설정 예시

### 사내 OpenAI 호환 게이트웨이

```json
"llm": {
  "model": "openai/qwen2.5-coder-32b",
  "api_base": "https://llm-gateway.mycorp.com/v1",
  "api_key": "${CORP_LLM_TOKEN}",
  "extra_headers": { "X-Team": "platform" }
}
```

### Ollama (API 키 불필요)

```json
"model": "ollama_chat/qwen2.5-coder:14b",
  "api_base": "http://localhost:11434"
```

### LM Studio / vLLM

```json
"model": "openai/local-model",
"api_base": "http://localhost:1234/v1",
"api_key": "lm-studio"
```

### Azure OpenAI

```json
"model": "azure/my-gpt4o-deployment",
"api_base": "https://my-resource.openai.azure.com",
"api_version": "2024-10-21",
"api_key": "${AZURE_OPENAI_API_KEY}"
```

---

## 호출 모드 판정

에이전트가 실제 언어 모델을 호출할 수 있는 상태인지(`is_live`)는 다음 순서로 결정됩니다.

1. `api_base` 엔드포인트 URL이 선언되어 있는 경우 → `live` 모드로 판정합니다.
2. `api_key` 자격 증명이 선언되어 있는 경우 → `live` 모드로 판정합니다.
3. 모델명이 `ollama/`, `ollama_chat/`, `lm_studio/`로 시작하는 경우 → `live` 모드로 판정합니다.
4. 그 외의 경우 → **`unconfigured`**로 판정합니다. 에이전트의 발언 차례에 통신 실패로 처리되며 시스템 기록에 남습니다.

---

## 편집 시 주의

- 웹 UI(로스터 패널)에서 수정한 설정값 역시 이 파일에 자동으로 영속화됩니다. 만약 애플리케이션 실행 중에 외부 텍스트 에디터로 파일을 직접 수정하셨다면 상단의 **`conf.json 다시 읽기`** 버튼을 클릭하여 변경 사항을 동기화하십시오. `.env` 를 고쳤다면 옆의 **`.env 다시 읽기`** 를 누르십시오. `.env` 와 `conf.json` 을 함께 다시 읽어 `${변수}` 가 새 값으로 풀립니다.
- 현재 진행 중인 토론 세션이 존재할 경우 설정 충돌을 방지하기 위해 웹 UI에서의 설정 편집이 안전하게 잠깁니다.
- JSON 문법 오류가 발생할 경우 콘솔에 **행 번호와 열 번호**가 명확히 보고됩니다.
- 초기 템플릿의 서식 공백(빈 줄)은 첫 화면 편집 및 저장 시 표준 JSON 규격으로 정규화되면서 제거됩니다 (데이터 값과 주석 내용은 완벽히 보존됩니다).

---

## 관련 문서

- [설정 레이어](../03-core/01-config-layer.md) — 로더 및 원자적 기록기의 세부 구현 원리를 다룹니다.
- [로스터 편집](../04-workflows/03-roster-editing.md) — UI 화면에서의 설정 편집 워크플로우를 다룹니다.
- [LLM 통합](../03-core/03-llm-integration.md) — 설정값이 실제 모델 호출에 바인딩되는 구조를 다룹니다.
- [MCP 호스트](../03-core/04-mcp-host.md) — MCP 도구 서버 구성 및 수명 관리를 다룹니다.

---

> 다음 섹션: [핵심 기술 개관](../03-core/README.md)
