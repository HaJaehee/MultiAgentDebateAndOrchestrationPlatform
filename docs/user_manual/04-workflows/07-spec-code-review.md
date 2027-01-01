# 문서 기반 코드리뷰 (MADO × CREX)

> 상위: [워크플로우 개관](README.md) · 이전: [체험 서버와 비엔지니어 화면](06-trial-and-easy-mode.md)

수십 페이지에 달하는 요구사항 정의서·설계서와 실제 C++/C#/Python 소스 코드가 서로 어긋나지 않았는지 검토하고 싶을 때, **MADO**와 **CREX(Code Review EXpert)**를 MCP로 연결해 협업하는 방법을 안내합니다.

---

## 왜 MADO와 CREX를 함께 쓰는가

두 도구는 강점이 뚜렷하게 다릅니다. 한쪽이 모든 일을 떠안지 않고 역할을 나누면 **긴 문서 이해력**과 **환각 없는 정밀 코드 검증**을 동시에 얻을 수 있습니다.

| 역할 | 담당 | 이유 |
| :--- | :--- | :--- |
| 큰 설계서·요구사항 문서·사내 KB 독해 | **MADO** (`문서·요구사항 분석가`) | 긴 컨텍스트(128K), `filesystem`·`kb`(AnythingLLM)·`memory` MCP 활용 |
| 검증 가능한 단위 요구사항(`REQ-xx`) + 예외 조건 추출 | **MADO** (`문서·요구사항 분석가`) | 모호한 서술을 코드로 판정 가능한 계약 조건으로 압축 |
| 정적분석 + AST/호출흐름 + Guided Decoding 기반 **직접 모순·코드 결함 검증** | **CREX MCP** (`CREX 스펙 코드리뷰어`) | 라인 번호·룰 ID·`spec_id`를 `enum` 강제하고 교차 모델로 재판정해 환각 차단 |
| 전체 문서 대비 **요구사항 누락 점검** 및 수정안 종합 | **MADO** (`CREX 스펙 코드리뷰어` / 오케스트레이터) | 청크 단위 검증기만으로는 "다른 파일에 구현됨"을 알 수 없어 MADO가 전체 맥락을 종합 |

```text
[큰 설계서 / 요구사항 문서 / AnythingLLM KB]
              │
              ▼  1단계: MADO 문서·요구사항 분석가
   검증 가능한 REQ-01..N + 예외(counter) + 대상 파일 추출
   → 작업 공간의 .mado/spec_pack.json 저장
              │
              ▼  2단계: MADO CREX 스펙 코드리뷰어 → CREX MCP 호출
   crex__review_staged / review_diff / review_file(..., spec_file=".mado/spec_pack.json")
   → 정적분석 + enum 강제 + 교차 모델 재판정으로 확정 결함·스펙 위반 반환
              │
              ▼  3단계: 최종 3분할 보고서
   ① 확정 코드 결함 및 스펙 모순 (CREX 원문 보존)
   ② 요구사항 누락 의심 체크리스트 (확인 필요)
   ③ 설계 해석 및 수정 제안
```

---

## 사전 준비 (5분 설정)

CREX는 MADO에 코드가 병합되어 있지 않고 **독립 MCP 서버**로 연결합니다. 아래 세 단계만 완료하면 바로 사용하실 수 있습니다.

### 1. CREX 단독 동작 먼저 확인하기

MADO에 붙이기 전에 CREX가 설치된 폴더에서 아래 명령으로 vLLM 연결과 구조화 출력이 정상인지 먼저 확인하십시오.

```bash
cd D:\CodeReviewExpertAgent
python -m crex doctor
```

LLM 항목의 **연결·모델**과 **구조화 출력**이 모두 `OK`로 나오면 준비 완료입니다.

### 2. MADO `.env`에 CREX 경로 등록하기

MADO 루트의 `.env` 파일에 CREX 설치 경로와 설정 파일 위치를 추가합니다. CREX가 별도 가상환경(`.venv`)에 `fastmcp`를 설치해 두었다면 `CREX_PYTHON_BIN`에 그 파이썬 실행기를 지정하십시오.

```dotenv
CREX_HOME=D:\CodeReviewExpertAgent
CREX_CONFIG=D:\CodeReviewExpertAgent\crex.json
CREX_PYTHON_BIN=D:\CodeReviewExpertAgent\.venv\Scripts\python.exe
```

### 3. `conf.json`에서 `crex` MCP 서버 켜기

[`conf.example.json`](../../conf.example.json)에 `crex` MCP 서버 예시가 이미 들어 있습니다. 사용 중인 `conf.json`의 `mcp_servers`에 아래 항목이 있는지 확인하고 `"enabled": true`로 바꾸십시오 (웹 UI의 MCP 관리 화면에서도 켤 수 있습니다).

```json
"crex": {
  "command": "${CREX_PYTHON_BIN:-${PYTHON_BIN:-python}}",
  "args": ["-m", "crex.mcp"],
  "env": {
    "PYTHONPATH": "${CREX_HOME:-}",
    "CREX_WORKSPACE": "${WORKSPACE_DIR:-./workspace}",
    "CREX_CONFIG": "${CREX_CONFIG:-}",
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUTF8": "1"
  },
  "enabled": true
}
```

> **보안 권장 (`tool_security.deny`)**: MADO는 대화의 작업 공간마다 MCP 런타임을 격리 관리합니다. 에이전트가 임의로 다른 저장소로 대상을 바꾸지 못하도록 `conf.json`의 `tool_security.deny` 목록에 `"mcp(crex/set_workspace)"`를 유지해 두십시오 (`conf.example.json`에는 기본으로 포함되어 있습니다).

---

## 에이전트와 스킬 준비하기

MADO에는 문서 기반 코드리뷰에 바로 투입할 수 있는 **에이전트 프리셋 2종**과 **협업 스킬 1종**이 함께 들어 있습니다.

### 1. 에이전트 라이브러리에서 두 에이전트 추가하기

1. MADO 웹 화면에서 좌측 메뉴 또는 `/agent-library` 페이지(또는 로스터의 **라이브러리에서 추가**)를 엽니다.
2. `품질·테스트` 분류(또는 검색어 `CREX`)에서 아래 두 에이전트를 찾아 에이전트 풀(`conf.json`)로 복사합니다 (`agent_library/spec_review.json`).
   - **`문서·요구사항 분석가` (`spec_analyst`)**: `filesystem`, `kb`, `memory` MCP와 `spec-code-review` 스킬을 사용합니다. 큰 문서를 읽고 `.mado/spec_pack.json`을 작성합니다.
   - **`CREX 스펙 코드리뷰어` (`crex_reviewer`)**: `filesystem`, `git`, `crex`, `memory` MCP와 `spec-code-review` 스킬을 사용합니다. CREX MCP를 호출해 코드 결함과 스펙 불일치를 검증합니다.

> **중요**: `crex` MCP 서버 권한(`allowed_mcp_servers`)은 **`CREX 스펙 코드리뷰어` 한 명에게만** 부여하는 편이 좋습니다. 여러 에이전트가 병렬로 동시에 CREX를 호출하면 사내 단일 GPU/vLLM 서버에서 대기열이 길어질 수 있습니다.

### 2. 스킬 확인하기

- **`skills/srs-authoring/SKILL.md`** *(요구사항명세서가 아직 없을 때)*: `기획·제품` 분류의 **`요구사항 엔지니어` (`requirements_engineer`)**에 기본 연결되어 있습니다. 구두 요구사항이나 기획안을 CREX 검증에 바로 연계할 수 있는 표준 SRS(`REQ-xx`, `Condition`, `Counter`, `Verification`) 형식으로 작성합니다.
- **`skills/spec-code-review/SKILL.md`** *(문서와 코드 대조 리뷰 시)*: `spec_analyst`와 `crex_reviewer` 프리셋에 기본 연결되어 있어, Spec Pack 추출·예외 조건 필수화·CREX 결과 원문 보존·3분할 보고서 규약을 자동으로 따릅니다.

```text
[명세서부터 작성할 때의 전체 흐름]
요구사항 엔지니어 (srs-authoring) → docs/SRS.md 작성
  → 코더 구현 → 문서·요구사항 분석가 (spec-code-review) → .mado/spec_pack.json 추출
  → CREX 스펙 코드리뷰어 → CREX MCP 정밀 검증
```

---

## 실전 워크플로 (처음부터 끝까지 따라 하기)

### 1단계: 세션 작업 공간과 참여 에이전트 설정

1. MADO에서 새 대화를 만들고, **작업 공간** 입력란에 리뷰할 코드 저장소 경로(예: `D:\work\payment-service`)를 입력합니다.
   - 설계서 파일이 저장소 안에 있으면 그대로 읽을 수 있고, 사내 AnythingLLM 지식베이스에 올라가 있다면 `kb` MCP를 활성화해 검색할 수 있습니다.
2. 상단 로스터에서 **`문서·요구사항 분석가`**와 **`CREX 스펙 코드리뷰어`**를 활성화합니다 (토론 전략은 `orchestrator_led` 또는 `sequential_debate` 권장).

### 2단계: 리뷰 요청 입력하기

다음처럼 검토할 문서와 코드 범위를 함께 알려 주시면 됩니다.

```text
docs/payment_design_v2.md 설계서를 기준으로 현재 스테이징된 변경사항(또는 src/payment/ 폴더)이
요구사항과 어긋나는 부분이 없는지 검토해 줘.
1) 먼저 문서에서 코드로 검증 가능한 요구사항과 예외 조건을 .mado/spec_pack.json으로 정리하고,
2) CREX 도구로 코드 결함과 스펙 불일치를 검증한 뒤,
3) 확정 위반과 누락 의심 항목을 구분해서 보고해 줘.
```

### 3단계: `.mado/spec_pack.json` 확인하기

`문서·요구사항 분석가`가 작업 공간에 아래와 같은 Spec Pack 파일을 생성합니다.

```json
{
  "source": "docs/payment_design_v2.md",
  "requirements": [
    {
      "id": "REQ-01",
      "title": "결제 재시도 상한 및 타임아웃 오류 코드",
      "condition": "결제 API 호출 실패 시 재시도는 최대 3회로 제한하고, 타임아웃 시 ERR_TIMEOUT을 반환해야 한다.",
      "counter": "헬스체크 엔드포인트(/health) 및 테스트 스텁에는 적용하지 않는다.",
      "source_ref": "§3.2 재시도 정책",
      "target_paths": ["src/payment/client.py"],
      "severity": "high"
    }
  ]
}
```

- **확인 포인트**: 문서에 단서 조항("단, 관리자는 예외", "배치 작업 제외")이 있는데 `counter`에 빠져 있다면, 사용자 피드백으로 보완을 요청한 뒤 다음 단계로 넘기면 오탐이 크게 줄어듭니다.

### 4단계: CREX MCP 정밀 검증

`CREX 스펙 코드리뷰어`가 대상 범위에 맞는 CREX 도구를 호출하면서 `spec_file=".mado/spec_pack.json"`을 넘깁니다.

| 검토 범위 | 호출되는 도구 |
| :--- | :--- |
| 커밋 직전 스테이징 변경 | `crex__review_staged(paths=..., spec_file=".mado/spec_pack.json")` |
| 커밋하지 않은 전체 변경 | `crex__review_working_tree(paths=..., spec_file=".mado/spec_pack.json")` |
| 브랜치·MR 비교 | `crex__review_diff(from_ref="main", paths=..., spec_file=".mado/spec_pack.json")` |
| 기존 파일·폴더 전체 감사 | `crex__review_file` / `crex__review_directory` |

일반 코드 결함 없이 요구사항 일치 여부만 빠르게 점검하고 싶다면 프롬프트에 *"스펙 대조만 단독(`spec_only`)으로 돌려 줘"*라고 지정할 수 있습니다.

### 5단계: 최종 3분할 보고서 읽기

토론이 끝나면 보고서는 다음 세 영역으로 나뉘어 정리됩니다.

1. **확정 코드 결함 및 스펙 모순 (CREX 검증 완료)**
   - `[any.spec-mismatch / REQ-01]`처럼 요구사항 ID와 정확한 `파일:라인` 위치, 상세 리포트 경로가 원문 그대로 표시됩니다.
2. **요구사항 누락 의심 (체크리스트 — 확인 필요)**
   - `.mado/spec_pack.json`의 항목 중 대상 코드에서 구현 흔적을 찾지 못한 항목입니다. 다른 모듈이나 상위 호출 계층에 구현되었을 수 있으므로 확정 버그가 아니라 **담당자 확인 항목**으로 구분해 읽으십시오.
3. **설계 해석 및 수정 제안**
   - 확정 위반을 고치기 위한 코드 수정 방향과, 문서 자체가 모호하거나 서로 충돌하는 부분에 대한 정리입니다.

---

## 운영 팁과 자주 묻는 질문

### Q. MADO와 CREX가 같은 GPU(vLLM) 서버를 쓰면 느려지지 않나요?

- `crex_reviewer`가 CREX MCP를 호출하는 동안 MADO 에이전트는 도구 응답을 기다리므로 기본적으로 직렬 실행됩니다.
- 여러 사용자가 동시에 MADO를 쓰거나 병렬 전략(`parallel_dispatch`)을 함께 사용한다면, `.env`의 `APP_LLM_CONCURRENCY`와 CREX `crex.json`의 `review.max_workers`를 서버 GPU 용량에 맞춰 낮추어 두십시오.

### Q. CREX가 "오류"를 반환하거나 MCP 연결에 실패합니다

1. `.env`의 `CREX_HOME`, `CREX_CONFIG`, `CREX_PYTHON_BIN` 경로가 정확한지 확인하십시오 (`CREX_PYTHON_BIN` 환경에 `fastmcp`가 설치되어 있어야 합니다).
2. CREX 폴더에서 `python -m crex doctor`를 실행해 vLLM 서버 연결과 구조화 출력이 모두 `OK`인지 확인하십시오.
3. 대상 작업 공간에 `.git` 폴더가 없다면 `review_staged` / `review_diff` 대신 `review_file` 또는 `review_directory`를 사용해야 합니다.

### Q. 작업 공간에 `.mado/spec_pack.json` 파일이 남는 게 부담스럽습니다

리뷰가 끝난 뒤 `.mado/spec_pack.json`을 삭제하거나 대상 저장소의 `.gitignore`에 `.mado/`를 추가해 두시면 Git 변경 이력에 섞이지 않습니다. 반면 팀과 검토 기준을 공유하고 싶다면 파일로 남겨 CLI(`python -m crex review --staged --spec .mado/spec_pack.json`)에서도 그대로 재사용할 수 있습니다.

---

> 다음: [헤드리스 자동화와 모바일 원격 승인](08-headless-and-mobile.md)
