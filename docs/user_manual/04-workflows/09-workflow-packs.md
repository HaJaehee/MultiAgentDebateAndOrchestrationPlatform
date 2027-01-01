# 워크플로 팩 (Workflow Packs)

> 상위: [워크플로우 개관](README.md) · 이전: [헤드리스 자동화와 모바일 원격 승인](08-headless-and-mobile.md)
>
> 관련 소스: `workflow_packs/` · `app/services/pack_schema.py` · `app/services/pack_service.py` · `app/ui/packs_page.py` · ADR-071

**워크플로 팩(Workflow Pack)**은 특정 업무에 필요한 **에이전트 · 스킬 · 실행 그래프 · 외부 MCP 서버 설정 · 도구 보안 강화 규칙 · 필수 환경변수 명세 · 세션 기본값 · 시작 프롬프트**를 하나의 폴더(또는 `.zip` 파일)로 묶어 둔 선언형 패키지입니다.

과거에 여러 화면과 설정 파일을 오가며 수동으로 조립하던 도메인 협업 구성을 **`/packs` 화면에서 사전 점검(Preflight) → 원클릭 설치 → 원클릭 새 대화 시작** 흐름으로 표준화합니다.

---

## 1. 기본 제공 워크플로 팩 2종

MADO에는 바로 사용할 수 있는 두 가지 레퍼런스 팩이 `workflow_packs/`에 기본 동봉되어 있습니다.

| 팩 ID | 이름 | 외부 의존성 | 포함 구성 |
| :--- | :--- | :--- | :--- |
| `spec-code-review` | **문서 기반 코드리뷰 (MADO × CREX)** | `CREX_HOME`, `CREX_CONFIG` | 에이전트 2종(`spec_analyst`, `crex_reviewer`), `spec-code-review` 스킬, `spec-code-review` 실행 그래프, `crex` MCP 서버, `deny: mcp(crex/set_workspace)` |
| `verified-bugfix` | **진단 완료 버그 수정 (`until_verified`)** | 없음 (기본 내장 도구만 사용) | `diagnostician` 에이전트(이미 있으면 기존 재사용), `round_mode: "until_verified"` (`safety_max_rounds: 8`) 프리셋, 버그 재현·수정 시작 프롬프트 |

---

## 2. `/packs` 화면에서 설치하고 실행하기

전문가 화면(`/`) 상단 헤더의 **`워크플로 팩`** 버튼을 누르면 `/packs` 카탈로그가 열립니다.

### 2.1 사전 점검 (Preflight) 및 설치

1. 원하는 팩 카드의 **`상세 · 점검`**을 누릅니다.
2. **환경변수 사전 점검**에서 필요한 `.env` 변수(예: `CREX_HOME`, `CREX_CONFIG`)의 설정 여부를 확인합니다.
   - 보안상 화면에는 **변수 이름과 설정 여부만** 표시되며 실제 값은 노출되지 않습니다.
   - 누락된 변수를 `.env`에 추가한 뒤 우측 상단의 **`.env 다시 읽기`**를 누르면 서버 재시작 없이 즉시 반영됩니다.
3. **설치 변경 미리보기(Diff)**에서 추가될 에이전트·스킬·그래프·MCP 서버·도구 보안 규칙과 이름 충돌 여부를 확인합니다.
   - 이미 같은 이름의 에이전트나 그래프가 있다면 **`기존 항목 유지(재사용)`** 또는 **`새 이름으로 추가(사본 생성)`**를 고를 수 있습니다(사본 생성 시 그래프 안의 에이전트 참조도 새 이름으로 자동 갱신됩니다).
4. **`설치 및 적용`**을 누르면 `skills/`, `data/graphs/`, `conf.json`에 비파괴적으로 반영되고 에이전트 풀과 MCP 런타임이 자동 동기화됩니다.

> [!NOTE]
> **서버 PC 전용 경계 (ADR-068)**: 팩 설치·제거·`.zip` 가져오기는 `conf.json`과 로컬 파일을 변경하므로 **서버 PC 로컬 접속**에서만, 그리고 **실행 중인 토론이 없을 때**만 허용됩니다. 이미 설치된 팩으로 새 대화를 시작하는 것은 원격·API·MCP 어디서나 가능합니다.

### 2.2 원클릭 새 대화 시작

설치가 완료된 팩 카드의 **`새 대화 시작`**을 누르면 대화 제목, 작업 공간 경로, 시작 프롬프트 템플릿(변수 입력란 포함)을 확인한 뒤 바로 해당 팩의 전략·그래프·참여 에이전트가 구성된 새 대화로 이동합니다.

### 2.3 안전 제거 (Uninstall)

상세 모달의 **`안전 제거`**를 누르면 설치 영수증(`data/packs/installed.json`)을 바탕으로 이 팩이 직접 추가한 항목만 정리합니다.
- 사용자가 설치 후 직접 수정한 스킬·그래프 파일(SHA-256 해시 변경)은 덮어쓰거나 삭제하지 않고 **보존**합니다.
- 다른 설치된 팩과 공유 중인 에이전트·MCP·보안 규칙도 그대로 유지합니다.

---

## 3. 폐쇄망 `.zip` 가져오기

다른 팀이나 개발 PC에서 만든 워크플로 팩 `.zip`을 폐쇄망 서버로 옮겨 설치할 수 있습니다.

1. 서버 PC 브라우저로 `/packs`에 접속해 우측 상단의 **`.zip 가져오기`**를 누릅니다.
2. ZIP 파일을 선택하면 다음 항목을 자동으로 사전 검증합니다:
   - 크기 상한(압축 10MB, 해제 20MB, 파일 200개)
   - 경로 탈출(Zip Slip: `../`, 절대 경로, 드라이브 문자) 차단
   - `pack.json` 스키마 검증 및 **`tool_security.allow` 금지** 검증
   - `agents.json`·`skills/`·`graphs/` 정합성 검증
3. 검증을 통과하면 `workflow_packs/<pack_id>/`에 배치되고 곧바로 Preflight 창이 열립니다(자동 설치되지 않으므로 변경 내역을 확인한 뒤 설치합니다).

---

## 4. 나만의 워크플로 팩 만들기

새 디렉터리 `workflow_packs/<pack_id>/`를 만들고 아래 구조로 파일을 넣으면 `/packs` 카탈로그에 즉시 나타납니다.

```text
workflow_packs/
└── my-security-audit/
    ├── pack.json                  # 필수: 매니페스트 (id는 폴더명과 동일)
    ├── README.md                  # 선택: 상세 안내 (마크다운)
    ├── agents.json                # 선택: agent_library/*.json 동일 형식
    ├── skills/                    # 선택: 표준 SKILL.md 스킬 폴더들
    │   └── threat-model/
    │       └── SKILL.md
    └── graphs/                    # 선택: data/graphs/<id>.json 동일 형식
        └── my-security-audit.json
```

### 보안 규칙 작성 시 주의사항 (강화 전용 원칙)

- 워크플로 팩은 **선언형(JSON·Markdown)** 전용이며, Python 호스트 코드를 직접 실행하지 않습니다(코드 확장은 [플러그인](../03-core/11-plugins.md) 사용).
- `pack.json`의 `tool_security`에는 **`deny`, `ask`, `untrusted_sources`만** 적을 수 있습니다. `allow` 키가 포함되어 있으면 스키마 검증 단계에서 거부됩니다.

---

## 5. REST API 및 MCP(`/mcp`)에서 사용하기

설치된 팩은 CI/CD 스크립트나 Claude Code 같은 외부 MCP 클라이언트에서도 바로 호출할 수 있습니다.

```bash
# 팩 목록 및 설치 상태 조회
curl -s http://127.0.0.1:8000/api/packs

# 로컬 서버 PC에서 팩 설치
curl -s -X POST http://127.0.0.1:8000/api/packs/verified-bugfix/install \
  -H "Content-Type: application/json" -d '{"conflict_policy": "reuse"}'

# 설치된 팩으로 새 대화 생성 + 첫 턴 즉시 실행
curl -s -X POST http://127.0.0.1:8000/api/packs/verified-bugfix/launch \
  -H "Content-Type: application/json" \
  -d '{"prompt": "빈 리스트 입력 시 ZeroDivisionError 버그를 재현하고 수정해 줘"}'
```

MCP 클라이언트(`/mcp`)에서는 `list_packs()`로 설치된 팩을 확인한 뒤 `start_debate(prompt="...", pack_id="verified-bugfix")`처럼 `pack_id`만 넘기면 해당 팩의 전략·그래프·에이전트·도구 모드가 자동으로 적용됩니다.

---

> 다음: [토론 프리셋 (Debate Presets)](10-debate-presets.md)
