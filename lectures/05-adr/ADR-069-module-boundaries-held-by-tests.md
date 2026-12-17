# ADR-069. 모듈 경계와 코드의 모양은 시험으로 고정하고, 옮긴 이름은 다시 내보내지 않는다 — v1.4.1 이후 구조 정비의 기록

> [ADR 목록](README.md) · 이전: [ADR-068](ADR-068-mobile-pages-and-proxy-guard.md)

## 상태 (Status)

채택됨 · 2026-10-24 ~ 2026-12-17 (기록 2026-12-17) · 관련: [ADR-032](ADR-032-compose-roster-and-feed.md)

## 맥락 (Context)

- v1.4.1 에서 엔진·LLM 호출·화면을 처음 나눈 뒤(계획과 측정은 `docs/refactoring-plan.md`), 두 달 가까이 구조를
  다듬는 일이 이어졌습니다. 그때마다 내린 결정과 "언제 무엇을 옮겼고 어떻게 확인했나"를 위키
  `wiki/architecture/module-boundaries.md` 의 §6 에 덧붙여 적었습니다.
- 그 결과 문서가 56KB 를 넘었고, 지금 지켜야 할 규칙(무엇이 무엇을 부를 수 있나, 어디에 두나)과 지난 이력이
  섞였습니다. 새 코드를 쓰는 사람은 규칙만 알면 되는데, 규칙이 "2026-12-17 이전에는 …" 같은 이력 문장 사이에
  흩어져 있었습니다.
- 규칙의 대부분은 이미 시험이 지킵니다(`tests/test_layering.py` 와 줄 수·복잡도·광범위 `except`·전역 설정 읽기를
  세는 시험). 문서는 그 규칙의 이유를 적는 곳이어야 했습니다.

## 결정 (Decision)

**모듈 경계 문서에는 지금 지킬 규칙만 둡니다. 결정의 이유와 이력은 이 ADR 과 릴리스 노트에 둡니다.**
이 정비 동안 내린, 지금도 유효한 결정은 다음과 같습니다.

1. **의존 방향과 경계는 시험이 지킵니다.** 패키지 사이 import 방향, 화면 사이 금지, 화면의 DB 금지(컨트롤러),
   컴포넌트의 상호 import·믹스인 금지를 `tests/test_layering.py` 가 `ast` 로 검사합니다. 알고 남긴 위반 목록
   (`KNOWN_VIOLATIONS`)은 비어 있고 줄어들기만 합니다.
2. **옮긴 이름은 다시 내보내지 않습니다.** 함수나 클래스를 옮기면 같은 커밋에서 모든 import(시험의 `patch` 대상
   포함)를 고치고, 옛 모듈에 별칭을 두지 않습니다. MADO 는 아직 배포되지 않아 지켜 줄 바깥 호출자가 없습니다.
   예외는 MADOWarGame 구동기가 기대는 공개 면(`tests/test_public_surface.py`)이며, 구동기 패치와 함께만 옮깁니다.
   배포가 시작되면 이 결정을 다시 엽니다.
3. **서비스 컨테이너를 두지 않습니다.** 계획에 있던 `AppServices` 는 하지 않았습니다. 각 `get_*()` 가 처음 불릴 때
   자기 객체를 만들어 들고 있고, 시험과 구동기가 그 이름을 부르므로 컨테이너는 소유자를 둘로 만들 뿐입니다.
   시작 순서는 `lifespan` 한 곳에서 정합니다.
4. **화면 부품은 합성하고 믹스인을 쓰지 않습니다**([ADR-032](ADR-032-compose-roster-and-feed.md)). 남은 믹스인은
   `LLMCaller` 하나이며, 구동기가 상속하는 클래스라 한 객체로 둡니다. 대신 덮어쓰는 자리를 `complete_request`
   하나로 이름 짓고 계약을 적었습니다(`emit_chunk` 로 흘려보내기).
5. **화면은 DB 를 모르고 컨트롤러를 거칩니다. 뷰모델은 쓰지 않습니다.** NiceGUI 는 화면을 상태 객체에 묶지 않고,
   화면에는 이미 자기 상태 객체(`RosterState`)가 있으며, 화면에서 빼야 했던 것은 상태가 아니라 DB 세션이었습니다.
   새 대화는 `add_new_session` 한 곳에서 만들고, 입구별 차이는 이름 붙은 프리셋으로 둡니다.
6. **예외는 모듈이 아니라 "누가 고치고 화면·API 가 어떻게 답하나"로 분류합니다.** 처리기는 분류를 잡고
   `ValueError`·`RuntimeError` 는 잡지 않습니다(버그도 그것을 던지므로). 분류가 알림 유형과 HTTP 상태를 정합니다.
7. **나빠지지 않게 세고, 한꺼번에 고치지 않습니다.** 1,000줄 넘는 모듈, CC 20 넘는 함수, 광범위 `except`, 엔진 쪽의
   `get_config()` 호출은 지금 수를 목록에 적고 늘지 못하게 합니다. 줄면 같은 커밋에서 수를 낮춥니다.
8. **전역 설정 읽기는 옮기지 않고 셉니다.** 엔진 쪽 39곳을 하나씩 읽어 보니, 대부분은 "지금의 conf.json"을 읽어야
   하는 자리였습니다(대화 중에 바꾼 도구 보안이 다음 판단부터 걸려야 함). 턴 시작 때 고정하면 일부러 둔 동작이
   바뀝니다.
9. **동작을 바꾸지 않는 정비는 골든 마스터로 확인합니다.** 옮기기 전에 바깥으로 나가는 모든 것(모델에 보낸
   메시지, 이벤트, DB 행, 화면 요소 트리, conf.json, 알림)을 기록하고, 옮긴 뒤 같은 입력으로 다시 기록해 바이트
   단위로 비교합니다. 시험이 지나지 않는 분기는 옮기기 전에 시험을 먼저 더합니다.

## 결과 (Consequences)

**좋아지는 점**

- 모듈 경계 문서가 규칙만 담아 짧아졌습니다(61KB → 35KB). 규칙을 찾으려고 이력을 읽지 않아도 됩니다.
- 규칙이 시험에 있으므로 문서와 코드가 어긋나면 시험이 먼저 실패합니다.
- 큰 파일·복잡한 함수·광범위 `except` 가 더 늘지 않습니다.

**치르는 비용**

- 이름을 옮기면 같은 커밋에서 모든 호출처를 고쳐야 하고, 공개 면이면 다른 저장소(MADOWarGame)도 함께 고쳐야
  합니다.
- 세는 목록은 줄일 때마다 손으로 수를 고쳐야 합니다.
- 이력의 세부(골든 마스터 시나리오 수 등)는 아래 요약과 git 기록에만 남습니다. 정비 직전의 문서 전체는
  `git show c1bd44d:wiki/architecture/module-boundaries.md` 로 볼 수 있습니다.

**이후에 따라올 결정**

- 배포가 시작되면 결정 2(재내보내기 금지)를 다시 엽니다.
- `OVERSIZED` 에 남은 `mcp/policy.py`(1,063줄)와 `orchestration/speaking/speech.py`(1,026줄)는 아직 나누기를
  검토하지 않았습니다.

---

## 부록: 정비 기록

날짜는 2026년. "골든"은 옮기기 전후에 같은 입력으로 바깥에 나가는 것을 기록해 비교한 것입니다.

### v1.4.1 (계획 P0 ~ P8)

- 엔진(3,033 → 495줄), LLM 호출(3,064 → 974줄), 화면, 설정을 나누고 의존 방향 시험(`test_layering.py`)과 공개 면
  시험(`test_public_surface.py`)을 두었습니다. 단계별 상태는 `docs/refactoring-plan.md`.
- 함께 바뀐 동작은 둘뿐입니다. 시작하지 못한 MCP 서버가 성공을 꾸며 내는 대역 도구를 더는 내놓지 않고, PairSlide
  연동을 지웠습니다(이진 문서를 텍스트 도구로 쓰는 것을 막는 장치는 남김).
- 계획 중 하지 않은 것: `AppServices` 컨테이너(결정 3). 10-24 에 보류했던 에이전트 초안·카탈로그 분리(P4)와 conf
  적용·잠금 규칙 분리(P5)는 10-30 에 했고, `agents/llm/` 패키지화(P6)는 처음에 `llm_*` 형제 모듈로 했다가 12-17 에
  패키지로 바꿨습니다.

### 10-24 — 발언 경로의 가장 긴 함수 둘

- `_run_litellm_loop`(400줄)는 `ToolLoop` 상태 객체와 단계 메서드로, `SpeechRunner.speak`(383줄)는 받기 → 기록 →
  알리기와 작은 클래스 둘(`_ChunkStream`, `_Speech`)로 나눴습니다.
- 확인: 시험이 지나지 않던 분기 8개를 `tests/test_speech_edges.py` 로 먼저 고정. 골든 시나리오 21개(루프)·19개(발언)가
  두 함수의 모든 문장을 지났고, 옮긴 뒤와 나눈 뒤 모두 같았습니다.

### 10-30 — 로스터와 피드를 컴포넌트로 ([ADR-032](ADR-032-compose-roster-and-feed.md))

- 믹스인으로 나뉘어 있던 `AgentRosterControl`·`ChatFeed` 를 생성자로 필요한 것을 받는 부품의 합성으로 바꾸고,
  conf.json 규칙을 `RosterService` 로 옮겼습니다. `tests/roster_patch.py` 가 없어졌습니다.
- 확인: 브라우저가 받는 요소 트리를 기준으로 한 골든 — 로스터 34개 시나리오(157단계), 피드 16개(130단계), 두
  패키지 문장의 약 95%. 차이는 MCP 추가 단추의 `disable: false` 속성 하나(브라우저에 보이지 않는 비활성·활성 왕복을
  없앤 결과). 실제 앱에서 한 턴 전체와 잠금, 새로고침, 재동기화, 그래프 전략, `/trial/easy/build` 를 확인.

### 12-16 — 예외 분류

- `common/errors.py` 에 분류(`UserInputError`, `NotFoundError`, `StateConflictError`, `ConfigError`,
  `ExternalServiceError`)를 두고 기존 클래스를 그 아래로 옮겼습니다. 옮기기 전에 `except ValueError`·
  `except RuntimeError` 마다 이 클래스들을 던질 수 있는 호출이 있는지 확인했고 없었습니다.
- conf.json 편집기는 `ValueError` 대신 `ConfigEditError` 를, 설정 읽기는 `ConfigError` 를 던집니다. 편집기 골든이
  숫자가 아닌 값이나 검증 실패가 맨 `ValueError`·`ValidationError` 로 새는 입력 195건을 찾아 함께 고쳤습니다.
- 12-17: 분류가 알림 유형과 HTTP 상태를 갖고, 화면(`notify_error`)·REST·MCP 세 곳이 한 규칙으로 답합니다.
  `HeadlessError` 가 없어졌고, 화면 처리기 21곳(15개 파일)이 `notify_error` 를 씁니다. 잠긴 페르소나와 잘못된
  체험 템플릿 알림이 빨강에서 노랑으로 바뀌었고, `GET /api/sessions/{id}/personas` 의 없는 대화 응답이 다른 경로와
  같은 `{"error": …}` 404 가 되었습니다.

### 12-16 — 복잡한 함수 나누기

- 엔진 위의 다섯: `fork_session`(CC 58), `build_session_markdown`(60), `set_agent_model_settings_in_conf_file`(45),
  `_resume_turn`(38), `SynthesisPhaseExecutor.conclude`(193줄). 골든 — 모든 행 종류를 가진 대화의 분기, 내보내기 96개
  입력, 모델 설정 2,738개 입력, 재개 52회(14개 파일)·결론 402회(72개 파일)를 시험 실행 중 기록.
- 나머지 아홉: 클래스 다이어그램 변환(CC 55), 체험 시작·편집 화면, `validate_graph`(42), `collect_round_attempts`(42),
  `set_plan_approval`(41), `open_model_settings`(192줄), `build_synthesis_prompt`(35), `_new_agent_block`(32).
  골든 — 다이어그램 4,000개, 그래프 6,000개, 메시지 목록 5,000개, 에이전트 블록 30,000개, 합성 상태 1,500개, 화면은
  서버 없는 NiceGUI 클라이언트에서 계획 카드 27개(237단계)·모델 창 136개(452단계)·체험 화면 33개(271단계). 실제 앱에서도
  확인.

### 12-16 ~ 12-17 — 큰 파일 나누기

- `config/editors.py`(1,132줄) → 주제별 패키지 다섯 모듈. 한 줄씩 옮김.
- `export_mermaid.py`(1,651줄) → `staruml.py`(954)·`standalone_html.py`(715), 이어서 흐름도·시퀀스 변환을 단계로.
  골든 — 흐름도 3,000개, 시퀀스 3,000개, HTML 54개. 독립 HTML 뷰어의 CSS·JS 는 파이썬 템플릿 안에 그대로 둡니다.
  파일로 빼면 실행 중에 읽어야 하고, 번들 패키저가 그 파일을 실어야 하며, 템플릿의 중괄호 이스케이프가 바뀝니다.
- `ui/components/chat_feed/cards.py`(1,070줄)는 목록에 올리지 않고 그날 나눴습니다. `common/security.py`·
  `mermaid/lint.py` 는 1,000줄 아래이고 순환이 없어 v1.4.1 정비에서 뺐습니다.

### 12-17 — 세는 목록

- `test_function_complexity.py`(CC 20, 처음 63개 함수)와 `test_broad_except.py`(처음 91개 파일의 240곳)를 두었습니다.
  `test_module_size.py`(1,000줄)는 12-16 에 두었습니다.

### 12-17 — 패키지 정리

- `agents/` 의 47개 모듈 중 LLM 호출·모델 관리 24개를 `agents/llm/`·`agents/models/` 로, `app/` 바로 아래 26개
  모듈을 `common/`·`mermaid/`·`workdir/`·`services/` 로 옮겼습니다. MADOWarGame 구동기를 같은 변경에서 고쳤고
  (커밋 `497aa6f`), 구동기 시험 382개가 이 트리에서 통과했습니다.
- `common/` 과 `config/` 사이의 순환(`graph_store`·`security` 가 `app.config` 의 `DATA_DIR` 을 부름)을 끊으려고 예약
  이름과 경로를 `common/names.py`·`common/paths.py` 로 옮겼습니다. 오케스트레이터 키만 28개 모듈이 부르던 것이라
  `app.config` 를 부르는 모듈이 103개였습니다. import 61개 파일을 같은 커밋에서 고쳤습니다.
- 그래프 저장소가 `orchestration/` 을 부르고 그래프 단계가 다시 그것을 부르던 순환(함수 안 import 로 숨어 있던 것)을
  `graph_store.graphs_dir`(폴더만)와 `graphs/graph_files.py`(읽고 쓰기)로 나눠 끊었습니다.
- `orchestration/` 루트의 38개 모듈 중 20개를 `graphs/`·`memory/`·`gates/`·`speaking/`·`run/` 으로 옮겼습니다
  (구동기 커밋 `ba6802d`). 그 전에는 단계 실행기가 엔진을 111번 되불렀고(v1.4.1 이전), 45개 함수가 `db`·`state`·
  `on_event` 를 나란히 받았으며 `run_graph` 는 인자가 14개였습니다. 지금은 `TurnScope` 하나입니다.
- `ChatFeed` 생성자의 키워드 인자 34개를 화면이 묻는 콜백 `FeedActions` 와 모양 인자로 나눴습니다.

### 12-17 — 세 화면의 턴 제어 공용화

- 전문가·체험·쉬운 화면이 같은 단계를 세 번 쓰다 서로 달라져 있었습니다. 쉬운 화면은 시작에 실패하면 입력이
  "토론 준비 중..."에 잠긴 채 남았고, 체험·쉬운 화면은 늦은 한도 결정 답을 무시해 막대가 남았으며, 정지할 것이
  없을 때 정지 상태를 푸는 화면은 전문가 화면뿐이었습니다. `ui/shared/turn_controls.py` 로 모으며 셋 다 고쳤습니다.

### 12-17 — 전역 설정 읽기, `LLMCaller` 확장점

- 엔진 쪽 22개 파일의 `get_config()` 39곳을 읽고 옮기지 않기로 했습니다(결정 8). `test_global_config_reads.py` 로 셉니다.
- `LLMCaller` 의 `_complete_unthrottled`·`_emit_chunk` 를 `complete_request`·`emit_chunk` 로 이름 바꾸고 계약을
  클래스 설명에 적었습니다. 별칭 없음. 구동기 커밋 `d6bb4bd`, 구동기 시험 382개 통과. 공개 면 표는 그 전 12-03 에
  구동기 커밋 `9e4ecf5` 와 대조했습니다. 지난 기록(강의, ADR, 릴리스 노트, `docs/refactoring-plan.md`)은 옛 이름을
  그대로 둡니다.

### 12-17 — 대화 생성 한 곳, 화면의 DB 분리, 전문가 화면·설정 스키마 나누기

- 새 대화를 만드는 `SessionModel(...)` 이 여섯 곳에 있었고, 입구마다 일부 설정 열을 열 기본값에 맡겨 조용히
  달랐습니다. `services/new_session.py` 의 `add_new_session` 과 프리셋 다섯(`EXPERT`, `API`, `TRIAL`, `EASY_OWNER`,
  `EASY_GUEST`)으로 모았습니다. 골든으로 입구별 결과 행을 비교.
- 화면 약 51개 파일이 DB 를 직접 다뤘습니다. 컨트롤러 `SessionRecords`·`TurnRecords`·`UsageRecords`·`TrialRecords`·
  `EasyRecords` 로 옮기고, 화면이 SQLAlchemy·`app.database`·ORM 모듈을 부르지 못하게 하는 규칙을 계층 시험에
  더했습니다. 전문가 화면 DB 메서드 골든이 같았고, 실제 앱(설정 사본, 임시 DB, 가짜 LLM)에서 체험·쉬운·전문가
  화면과 곁창을 확인.
- 전문가 화면 `ExpertPage`(885줄, 메서드 46개)를 `SessionView`·`TurnControl`·`TurnTools`·`Mentions` 로 나눴습니다
  (334줄). 골든 38단계가 같았고, 실제 앱에서 @언급 제안, 계획 승인부터 결론까지 한 턴, 개입, 새로고침 뒤 승인 카드
  복원, 긴급 종료, 스킬 초안, 분기를 확인.
- `config/schema.py`(1,108줄)를 최상위 섹션별 패키지 `config/schema/` 로 나눴습니다. `RootConfig` 의 JSON 스키마,
  실제 conf.json 검증 결과, 상속 예제, 작업 공간별 MCP 해석이 나누기 전과 같았습니다.
- 모듈 경계 문서를 지금의 규칙만 남기고 다시 썼습니다(이 ADR).

### 12-18 — 로스터 서비스를 `services/` 의 셋으로

- `orchestration/roster_service.py` 의 `RosterService`(메서드 44개)는 같은 속성을 쓰는 메서드끼리 묶으면 15덩어리로
  갈라졌습니다(LCOM4). 조회·잠금(`services/roster_reads.py` `RosterReads`), conf.json 쓰기(`roster_writes.py`
  `RosterWrites`), 실행 중인 앱 반영과 다시 읽기(`roster_apply.py` `RosterApply`)로 나눴습니다. ADR-032 가
  `orchestration/` 에 둔 까닭(러너를 볼 수 있는 가장 낮은 층)은 그 뒤 엔진 위 서비스 계층이 생겨 `services/` 가 더
  맞습니다. 엔진 측이 아니므로 전역 설정 읽기 목록에서 빠지고, 계층 시험의 NiceGUI 금지 목록에 셋을 더했습니다.
- 로스터 부품은 부르는 서비스만 받습니다(카드는 `RosterWrites` 만, `RosterChanges` 는 `RosterReads`·`RosterApply`).
  쓰기·반영이 볼 설정 파일은 `roster_reads.conf_path()` 하나로, 시험은 그 이름 하나를 바꿔 끼웁니다. 별칭 없음.
- 확인: 로스터를 건드리는 시험 파일 30개(870개 통과)와 구조 시험. 실제 앱(설정 사본, 임시 DB)에서 로스터 패널,
  conf.json 다시 읽기, 라이브러리에서 한 명 추가가 사본 conf 에만 쓰였고 서버 로그에 오류가 없었습니다.
