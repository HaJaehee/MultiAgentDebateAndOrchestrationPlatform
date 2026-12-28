# MADO vs OpenClaw · Zed · OpenCode · Hermes Agent 비교

> 기준 버전: **MADO v2.4** ([README.md](README.md))  
> 작성일: 2026-12-28

한 줄로 요약하면 **OpenClaw · Zed · OpenCode · Hermes Agent**는 기본적으로 **"강력한 개인/코딩 에이전트 1대(또는 작업 위임 허브)"**를 중심으로 설계된 도구이고, **MADO**는 **"여러 이기종 전문가 에이전트가 구조화된 규칙·검증·합의 절차를 거쳐 결론과 산출물을 만들고, 사내 폐쇄망과 비개발자까지 포함해 운영·감사할 수 있는 멀티 에이전트 오케스트레이션 플랫폼"**입니다.

---

## 1. 각 도구의 핵심 정체성

| 도구 | 핵심 정체성 | 주 사용 환경 |
| :--- | :--- | :--- |
| **MADO** | 구조화된 멀티 에이전트 토론·합의 웹 플랫폼 | 브라우저 Web GUI, 사내 공용 서버, 오프라인 폐쇄망 |
| **OpenClaw** | 메신저 기반 자율 에이전트 게이트웨이 & 외부 코딩 에이전트 위임 허브 | Telegram · Discord · Slack · WhatsApp 등 + 로컬 런타임 |
| **Zed** | 초고속 Rust 코드 에디터(IDE) + 내장/외부 에이전트 패널 | 로컬 데스크톱 IDE |
| **OpenCode** | 터미널 네이티브 코딩 에이전트 CLI/TUI | 터미널(TUI), 헤드리스 CI/CD (`opencode run`) |
| **Hermes Agent** | 자기개선(스킬 자동 생성·RL)과 장기 사용자 모델링을 갖춘 상주 자율 에이전트 | CLI/TUI, 메신저 게이트웨이, Docker/원격 샌드박스 |

---

## 2. MADO가 4개 도구보다 나은 점

### 2.1. 단순 서브에이전트 위임이 아닌, 진짜 "구조화된 멀티 에이전트 토론·합의 엔진"

- **비교군**: Zed(병렬 독립 스레드), OpenCode(Build/Plan + 서브에이전트), OpenClaw(Claude Code·OpenCode 등 외부 코딩 에이전트 위임), Hermes(병렬 서브에이전트)는 모두 **"단일 메인 에이전트 + 하위 작업 위임"** 구조입니다. 서로 다른 관점의 에이전트가 규칙에 따라 반박·검증하고 합의를 수렴시키는 엔진은 제공하지 않습니다.
- **MADO의 강점** ([debate-strategies.md](wiki/orchestration/debate-strategies.md), [context-memory.md](wiki/orchestration/context-memory.md)):
  - **7가지 오케스트레이션 전략 내장**: 단일 채팅(`single_agent_chat`) 외에도 순차 인계(`sequential_debate`), 찬반 교차 반박 + 실행 기반 진단(`adversarial_debate`: `proponent` ↔ `critic` ↔ `diagnostician`), 오케스트레이터 지명(`orchestrator_led`), 병렬 분배·병합(`parallel_dispatch`), Vue Flow 시각 에디터 기반 **그래프 토론(`graph_debate`)** 및 **적응형 그래프(`adaptive_graph`)**를 지원합니다.
  - **멀티 에이전트 망각·환각 방지 장치**:
    - **결정 장부(Decision Ledger)**: 요구사항·제약, 결정 사항, 기각된 대안, 미해결 쟁점, 다음 할 일을 구조화해 모든 에이전트에게 전달합니다.
    - **고정 쟁점 번호(`[I-3]`) 및 개정 이력(`ledger_revisions`)**: 모델이 표현을 바꿔도 서버가 동일 쟁점 ID를 유지하고 라운드별 변화를 추적합니다.
    - **발언 번호 인용(`[S14]`) & 앱 관측 기록(`[앱 기록]`)**: 다른 에이전트가 실제로 호출한 도구 결과와 수신한 첨부파일을 사실로 공유해, 타 에이전트가 이를 환각으로 오인하는 실패 모드를 방지합니다.
  - **세션 불변 스냅샷 & 포크 비교**: 첫 턴에 에이전트 구성·페르소나·설정이 DB에 스냅샷으로 고정되어 재현성이 유지되며, 특정 시점에서 세션을 분기(Fork)해 `/compare`에서 결과를 나란히 비교할 수 있습니다.

### 2.2. 완전한 오프라인 폐쇄망(Air-Gapped) 배포와 사내 이기종 LLM 운영 완성도

- **비교군**: 4개 도구 모두 Ollama·vLLM 등 로컬 LLM 엔드포인트 연결은 가능하지만, 기본적으로 인터넷이 연결된 개발자 PC나 클라우드·컨테이너 환경(예: Hermes의 Modal/Daytona)을 전제로 설치·업데이트합니다.
- **MADO의 강점** ([airgap-packaging.md](wiki/operations/airgap-packaging.md), [release-notes.md](wiki/release-notes.md)):
  - **원클릭 오프라인 풀 번들 & 경량 소스 갱신**:
    - [package_offline.py](package_offline.py): 포터블 CPython, 독립 `node.exe`, pip wheel(데이터 분석 커널 패키지 포함), MCP 서버, 번들 Python 샌드박스를 단일 번들로 묶고 핵심 모듈 import 스모크 테스트를 통과해야 패키징을 완료합니다.
    - [package_source.py](package_source.py): 수백 MB 전체 번들 대신 ~600KB 경량 소스 패키지로 패치를 반입합니다. allow-list 기반 포함, 파일별 SHA-256 `MANIFEST.txt`, API 키·시크릿 누출 차단 스캔, 운영 환경 `conf.json` 보호, 선택적 실모델 인수 테스트(`--with-acceptance`) 동봉을 지원합니다.
  - **사전 모델 적합성 점검(`modelcheck`)**: 사내 폐쇄망에 새 LLM이 도입되었을 때 토론 투입 전 8회 요청으로 스트리밍, reasoning 분리, `tool_calls` 누수 여부, `tool_choice="none"` 호환성, 도구 카탈로그 지연 로딩, 이미지 인식, 컨텍스트 길이 등 10개 항목을 자동 점검합니다.
  - **이기종 사내 서버 운영 제어**: 단일 GPU 서버 과부하를 막는 **연결별 동시성 제한(`max_concurrency`)**, 장애 시 순서대로 전환하는 **폴백 체인(`llm.fallback.order`)**, 라우팅·판정·루브릭 채점을 전용 소형 모델에 맡기는 **System 1 결정 LLM(Jev/Laya 등) 분리**를 지원합니다.

### 2.3. 멀티 에이전트·비감시 실행을 전제로 한 "액션·AST 기반" 다층 보안 및 오염 추적

- **비교군**: Zed·OpenCode·OpenClaw는 주로 도구/패턴 단위 승인이나 프로필 정책을 사용하고, Hermes는 Docker·원격 컨테이너 격리에 강점이 있지만 MCP 호출 인자와 Python 코드 내부를 액션 단위로 정적 분해해 제어하지는 않습니다.
- **MADO의 강점** ([tool-security.md](wiki/mcp/tool-security.md)):
  - **액션 단위 판정 + Python AST 정적 스캔**: 번들 MCP 도구의 인자 구조와 샌드박스 Python 코드의 AST를 분석해 `read` / `write` / `delete` / `exec` / `net` 액션으로 환원하여 정책을 평가합니다(`filesystem`으로 `.env` 읽기를 막아도 Python `open('.env')`로 우회하는 문제를 탐지).
  - **외부 콘텐츠 오염 추적(Taint Tracking)**: 웹(`fetch`), KB 검색, 원격 서버 등 외부 출처를 읽은 발언은 `<untrusted_content>` 래핑과 함께 오염 표시가 붙습니다. 해당 발언이 삭제·코드 실행·네트워크 호출을 시도하면 기존 `allow` 규칙이 있더라도 강제로 사용자 재승인을 요구하며, 비감시 턴에서는 자동 거부합니다.
  - **이중 하드 프로텍션 + 기본 커널 격리(`SANDBOX_ISOLATION=confine`)**: 설치 폴더·`.env`·`conf.json`·DB·플러그인 폴더·`.git` 쓰기·타 세션의 `.memory-graphs`·시크릿 환경변수 상속을 모드와 무관하게 게이트와 실행기 양쪽에서 이중 차단합니다.

### 2.4. 전략·모델 조합을 정량 검증하는 내장 벤치마크 & 회귀 검출(`bench`)

- **비교군**: 4개 도구는 실사용 중심이며, 특정 사내 업무에 어떤 모델·전략 조합이 최적인지 비교 실험하고 회귀를 자동 검출하는 벤치마크 러너를 내장하지 않습니다.
- **MADO의 강점** ([bench.md](wiki/operations/bench.md)):
  - 하나의 시나리오 파일에서 전략·라운드·에이전트별 모델 **조합 매트릭스(`matrix`)**를 격리된 작업공간에서 자동 실행합니다.
  - 파일 존재 여부, 내용/정규식 매칭, **실제 명령 실행 및 종료 코드 확인**, 미해결 쟁점 수 같은 **결정론적 체크**와 **블라인드 루브릭 채점**을 결합합니다.
  - `python -m app.services.bench diff old new`로 이전 실행과 비교해 성능·체크 통과율이 하락하면 종료 코드 1을 반환하므로 모델·프롬프트 변경 시 회귀 검증에 바로 활용할 수 있습니다.

### 2.5. 비개발자·조직 전체로 확장 가능한 Web UI, 시각화, 다중 사용자 체험 모드

- **비교군**: Zed(개발자 IDE), OpenCode(터미널 TUI), OpenClaw/Hermes(메신저·CLI 중심)는 개발자 및 파워유저 친화적입니다.
- **MADO의 강점** ([beginner-pages.md](wiki/ui/beginner-pages.md), [release-notes.md](wiki/release-notes.md)):
  - **비엔지니어 전용 화면(`/trial/easy`) & 다중 사용자 체험 서버(`/trial`)**: 챗봇과 에이전트의 차이를 `생각(Thought) → 행동(Action) → 관찰(Observation)` 단계로 시각화하고, 설정 폼 대신 대화형 인터뷰로 에이전트를 생성할 수 있습니다. 방문자는 이름/PIN 로그인과 읽기전용 게스트 격리 환경에서 안전하게 체험할 수 있으며, 16개 직군 200개 에이전트 라이브러리([agent_library/](agent_library/))가 기본 포함됩니다.
  - **풍부한 관측·개입 UX**:
    - 턴·라운드·도구 호출 단위 실시간 Side-by-Side Diff 및 Git 원클릭 롤백
    - 문장 드래그 인라인 코멘트, 완료된 턴의 단일 발언 재실행, 결정 장부 직접 편집
    - 에이전트별·라운드별 토큰/시간 병목 차트 및 컨텍스트 절감 계측
    - **3D 로봇 토론장(`/stage`) 및 리플레이**, 멀티모니터용 포커스 창(`/focus`), 읽기 전용 모바일 화면(`/mobile`)

---

## 3. 한눈에 보는 비교표

| 비교 항목 | **MADO** | **OpenClaw** | **Zed** | **OpenCode** | **Hermes Agent** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **멀티 에이전트 구조** | **7종 토론 전략 · 시각 그래프 · 결정 장부 · 쟁점/인용 추적** | 외부 코딩 에이전트 위임 허브 | 병렬 독립 스레드 | Build/Plan + 서브에이전트 | 병렬 서브에이전트 |
| **폐쇄망(Air-Gap) 배포** | **최상** (런타임·MCP·휠 풀 번들 + 경량 패치 + `modelcheck`) | 로컬 LLM 가능하나 온라인 생태계 전제 | 로컬 모델 가능, IDE 온라인 배포 | 로컬 모델 가능, CLI 온라인 설치 | 로컬 LLM 가능, 원격 샌드박스 중심 |
| **도구 보안 모델** | **액션+AST 스캔 · 외부 콘텐츠 Taint Tracking · 하드 블록** | 프로필/Denylist + 게이트웨이 시크릿 격리 | 도구/정규식 승인 규칙 | 권한 프로필 + Plan 읽기전용 | Docker/Modal/Daytona 컨테이너 격리 |
| **비개발자/조직 온보딩** | **최상** (Web GUI, `/trial/easy`, 게스트 체험, 200개 라이브러리) | 메신저 접근은 쉬우나 구성은 개발자용 | 개발자 IDE 전용 | 터미널 개발자 전용 | CLI/메신저 중심, MLOps·파워유저용 |
| **전략·모델 벤치마크** | **내장** (`bench` 매트릭스·체크·루브릭·회귀 diff) | 없음 | 없음 | 없음 | RL/Trajectory export (학습 목적) |
| **메신저/상시 자동화** | 제한적 (읽기 전용 `/mobile`, Cron 없음) | **최상** (다중 메신저 게이트웨이 + Cron/웹훅) | 없음 | 헤드리스 CLI (`opencode run`) | **최상** (다중 메신저 게이트웨이 + Cron) |
| **일상 코딩/IDE 통합** | 웹 기반 파일 편집·Diff·Git 롤백 | 외부 코딩 에이전트 경유 | **최상** (Rust IDE, Edit Prediction, LSP) | **우수** (TUI, 자동 LSP 연동) | 터미널/샌드박스 코딩 |
| **자기개선 / RL 학습** | 스킬 수동/초안 작성 | `SKILL.md` + ClawHub 공유 | Skills / `.rules` | 커스텀 커맨드 / 에이전트 | **최상** (자율 스킬 생성·개선, Honcho, Atropos RL) |

---

## 4. 반대로, 다른 4개 도구가 MADO보다 나은 점 (트레이드오프)

객관적인 도구 선택을 위해 MADO가 의도적으로 노리지 않거나 상대적으로 약한 영역도 명확히 구분할 필요가 있습니다.

- **Zed가 더 나은 점**: 일상적인 **코드 작성·리팩토링 속도**는 Zed가 압도적입니다. Rust 기반 에디터에 통합된 Edit Prediction, 인라인 멀티커서 변환, LSP 기반 코드 탐색은 웹 플랫폼인 MADO가 대체하는 영역이 아닙니다.
- **OpenCode가 더 나은 점**: 터미널에서 바로 코드베이스를 탐색·수정하는 **가벼운 개발자 루프**, 자동 **LSP 연동**, `opencode run`을 활용한 **CI/CD 헤드리스 코딩 파이프라인**은 OpenCode가 훨씬 가볍고 빠릅니다.
- **OpenClaw가 더 나은 점**: Telegram · Slack · Discord · WhatsApp 등 **메신저 양방향 원격 지시**, **Cron/웹훅 기반 24시간 백그라운드 자동화**, 그리고 Claude Code·OpenCode 등 기존 코딩 에이전트를 원격 오케스트레이션하는 **게이트웨이 역할**은 OpenClaw가 훨씬 강합니다. (MADO의 `/mobile`은 읽기 전용입니다.)
- **Hermes Agent가 더 나은 점**: 작업 경험을 스스로 `SKILL.md`로 만들어 반복 개선하는 **자율 자기개선 루프**, **Honcho 기반 장기 사용자 모델링**, **ShareGPT/Atropos RL 학습 파이프라인**, 그리고 **Docker/SSH/Modal/Daytona** 같은 다중 원격 실행 백엔드와 메신저 상주 자동화는 Hermes만의 뚜렷한 강점입니다.

---

## 5. 선택 가이드

- **"혼자 빠르게 코드를 짜고 리팩토링하고 싶다"** → **Zed** / **OpenCode**
- **"메신저로 24시간 원격 비서·자동화 에이전트를 굴리고 싶다"** → **OpenClaw**
- **"쓸수록 스스로 스킬을 만들고 사용자를 학습하며 RL까지 연계되는 상주 에이전트가 필요하다"** → **Hermes Agent**
- **"복잡한 설계·검토·의사결정을 여러 AI 전문가가 반박·검증·합의하게 하고, 그 과정을 감사·비교·시각화하며, 보안이 엄격한 사내 폐쇄망과 비개발자 조직까지 안정적으로 배포·운영하고 싶다"** → **MADO**
