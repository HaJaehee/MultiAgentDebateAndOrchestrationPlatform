# 프로젝트 구조

> 상위: [레퍼런스 개관](README.md) · 이전: [HTTP API](01-http-api.md) · 다음: [테스트](03-testing.md)

---

## 최상위

```text
MultiAgentDebateOrchestration/
├── app/                      애플리케이션 소스
├── tests/                    테스트 (2,147개)
├── wiki/                     영문 기술 위키
├── docs/
│   ├── user_manual/          이 문서 모음 (마크다운)
│   ├── user_manual_html/     렌더링 산출물 (생성물)
│   ├── examples/plugins/     복사하여 활용 가능한 전략·호스트 도구 플러그인 예제
│   └── render_user_manual.py 렌더러
├── mcp_servers/              자체 내장 MCP 서버 디렉터리
│   ├── memory_scoped/        세션별 격리 지식 그래프 (공식 memory 포크)
│   ├── anythingllm_kb/       AnythingLLM 사내 문서 검색 (kb)
│   └── ddg_search/           DuckDuckGo 웹 검색 실행기 (Safari TLS 흉내)
│
├── bench/                    전략 비교 시나리오 (python -m app.services.bench)
│
├── conf.example.json         설정 템플릿 (저장소에 커밋)
├── conf.json                 실제 설정 (gitignore)
├── .env.example / .env       환경변수
├── requirements.txt
│
├── setup_mcp.py              개발 PC MCP 서버 준비
├── open_browser.py           서버 응답 시 브라우저 열기
├── package_offline.py        폐쇄망 전체 번들
├── package_source.py         소스 갱신 패키지
│
├── README.md                 저장소 안내
├── LICENSE.md                라이선스 (LGPL-3.0 전문 + 제3자 고지)
└── CLAUDE.md                 프로젝트 명세서
```

생성물 (gitignore): `workspace/`, `data/`(올린 에이전트 아이콘, `data/unsaved/`),
`multiagent.db`(과 WAL 파일 `multiagent.db-wal`·`multiagent.db-shm`),
`mcp_node/`, `mcp_sandbox/`, `dist/`, `docs/user_manual_html/`

`data/unsaved/` 에는 **DB에 정상 기록되지 못한 발언·최종 보고서·산출물**이 비상 마크다운 파일로
보존됩니다. 백신 소프트웨어나 백업 유틸리티가 DB 파일에 파일 잠금(Lock)을 장시간 유지하는 예외적인 상황에
대비한 긴급 안전망이며, 해당 상황 발생 시 UI 상단에 영구 알림 배너가 표시됩니다. 평소에는 항상 빈 상태를 유지합니다.

데이터베이스 파일은 반드시 **로컬 디스크**에 배치하십시오. 네트워크 드라이브(NFS, SMB 등)에서는 동시 기록에 강한
SQLite WAL 모드가 정상 동작하지 않아(데이터 파일 손상 위험) 잠금 충돌에 취약해집니다. 장시간 무인 운영 시
기록 실패를 방지하려면 DB 저장 폴더를 백신 실시간 감시 및 클라우드 동기화·백업 대상에서 제외하는 것을 권장합니다.

---

## `app/` 상세

```text
app/
├── main.py                          265   조립: FastAPI 서버, lifespan(시작·종료 순서), 화면·라우터·접근 제어, CLI
├── common/                                잎 계층: 다른 패키지를 모르는 작은 도구 (설정도 이 계층에 기댐)
│   ├── about.py                      22   앱 이름·버전·저작자 (단일 출처)
│   ├── paths.py                      16   프로젝트 루트·데이터 폴더 data/
│   ├── names.py                      36   예약 이름: 오케스트레이터 키, 앱이 직접 처리하는 도구 접두사
│   ├── routes.py                     22   화면 주소 (체험·쉬운 화면)
│   ├── events.py                    115   토론 이벤트 이름표 EventType
│   ├── tool_rules.py                125   도구 보안 규칙 문법 (read(경로) · net(호스트) …)
│   ├── timestamps.py                176   발언·턴·보고서 시각 표기 (화면·문서·보고서 공용)
│   ├── security.py                  782   원격 접속 토큰, 접근 제어 미들웨어
│   ├── code_diff.py                 234   코드 Diff 연산 엔진 (git diff 파싱, 인라인 단어 강조)
│   ├── errors.py                     76   도메인 예외 분류 체계 및 분류별 응답 매핑 (UI 알림 유형·HTTP 상태 코드)
│   └── graph_store.py                14   그래프 파일 폴더 위치 data/graphs/ (외부 구동기가 경로로 쓰는 고정 표면)
├── mermaid/                               Mermaid → StarUML·HTML 변환 (외부 의존 없음)
│   ├── lint.py                      491   다이어그램 문법 검사·복구
│   ├── staruml.py                   954   StarUML .mdj 변환 (순서도·클래스·시퀀스)
│   └── standalone_html.py           715   독립 실행형 HTML 과 SVG 정리 함수
├── workdir/                               엔진 보조: 에이전트 작업 공간 도구
│   ├── files.py                     797   작업 공간 파일 목록·@언급·업로드·다운로드 (경로 안전장치)
│   └── checkpoint.py                465   작업 공간 턴 체크포인트·라운드 구간 스냅샷·롤백·세션 분기 내보내기·보존 및 GC 압축
├── services/                              엔진 위 서비스 (화면을 모름)
│   ├── api.py                       296   HTTP 엔드포인트 /api/* · /agent-icon
│   ├── plugins.py                   224   토론 전략 및 호스트 도구 플러그인 로더 (디렉터리 및 엔트리포인트 지원, ADR-042)
│   ├── roster_reads.py              222   로스터 조회와 잠금 규칙: conf.json·에이전트 풀·MCP 런타임·스킬·라이브러리 (UI 비종속)
│   ├── roster_writes.py             161   로스터의 conf.json 쓰기: 화면 조작 하나에 이름 있는 쓰기 하나
│   ├── roster_apply.py              171   로스터 변경 반영: 쓰기 실패를 알림으로, 실행 중인 앱에 반영, conf.json·.env 다시 읽기
│   ├── session_ops.py               592   세션 롤백·이어받기, 유휴 작업 공간 유지보수
│   ├── session_records.py           670   대화 기록 읽기·쓰기 — 저장소 함수와 화면용 컨트롤러 SessionRecords
│   ├── turn_records.py              108   턴 단위 화면용 컨트롤러 TurnRecords (끊긴 턴·버리기·분기·장부 편집·파일 변경·평가·코멘트)
│   ├── new_session.py               110   새 대화 생성 add_new_session 과 입구별 프리셋
│   ├── feed_messages.py              80   피드에 그릴 발언 목록 읽기 (도구 출력 자르기 포함)
│   ├── usage_records.py              56   토큰·시간 보고서를 읽는 화면용 컨트롤러 UsageRecords (ADR-048)
│   ├── export.py                    239   대화 → 마크다운 문서
│   ├── diagnostics.py               394   이벤트 루프 정체 스택·브라우저 끊김 보고
│   ├── headless.py                  256   헤드리스 토론 실행 코어 (REST·MCP 공용)
│   ├── mcp_server.py                180   내장 MCP 서버 엔드포인트 /mcp
│   ├── code_versions.py              96   세션 발언 기반 코드 버전 추출 및 비교 추천 엔진
│   ├── session_fork.py              291   대화 세션 분기(Fork), 비교 데이터 구성 및 결론 평가
│   ├── bench.py                     811   전략 벤치마크 하네스 python -m app.services.bench — 검사·채점·모델 행렬·실행 비교 (ADR-055)
│   └── modelcheck.py                 75   모델 적합성 점검 명령줄 python -m app.services.modelcheck (ADR-054)
│
├── config/
│   ├── __init__.py                  137   공개 API (앱은 app.config 로 가져다 씀)
│   ├── env.py                        96   .env 읽기, ${VAR} 치환
│   ├── paths.py                     119   conf.json 위치·작업 공간·아이콘 저장소
│   ├── schema/                            Pydantic 모델과 기본값 (최상위 섹션마다 모듈 하나)
│   │   ├── server.py                 41   app: 주소·포트·DB·LLM 동시 요청 상한
│   │   ├── llm.py                   259   llm: 전역 기본값·폴백·단계별 사고·루프 상한, 에이전트가 물려받는 규칙
│   │   ├── decision.py              213   decision_llm: System 1 결정 LLM
│   │   ├── agent.py                 208   agents.<키>: 에이전트 하나, 동료 자문, 서브 토론 라운드
│   │   ├── mcp.py                    76   mcp_servers.<이름>
│   │   ├── tool_security.py         126   tool_security: 모드·규칙
│   │   ├── features.py              159   계획 승인·AGENTS.md·체험·스킬·도구 지연 로딩·관측 압축·플러그인
│   │   └── root.py                  115   RootConfig: 섹션 모으기, 섹션을 넘나드는 검증
│   ├── loader.py                    101   conf.json 읽기·쓰기, get_config 싱글턴
│   └── editors/                           UI 수정값을 conf.json에 반영 (주제별 모듈)
│       ├── _base.py                 206   읽기 → 고치기 → 쓰기 → 다시 읽기 틀, ConfigEditError, 이름·값 규칙
│       ├── sections.py              252   MCP 서버·도구 보안 규칙·도구 지연 로딩·스킬 켜기
│       ├── agent_entries.py         293   기존 에이전트 고치기·삭제·순서·진영·허용 도구
│       ├── new_agents.py            274   새 에이전트 블록·라이브러리 복사·상속 기본값
│       └── model_settings.py        224   System 2 연결 항목·System 1 결정 LLM
│
├── agents/
│   ├── base.py                      215   Agent 모델, 카드 색·아이콘
│   ├── pool.py                       78   AgentPool 레지스트리
│   ├── personas.py                  415   세션별 페르소나·외형, 구성 스냅샷
│   ├── skills.py                    762   스킬 스캔·도구·지침·스크립트 복사
│   ├── host_tools.py                362   호스트 도구 통합 레지스트리 및 HostToolProvider 기반 인터페이스 (ADR-042)
│   ├── ask_user.py                  129   에이전트 사용자 질문 ask__ask_user
│   ├── consultation.py              458   동료 자문 peers__consult_agent
│   ├── draft.py                     306   에이전트 설계도 및 프롬프트 빌더, 관리자 설정 저장
│   ├── catalog.py                   155   도구 및 스킬 카탈로그 메타데이터 및 선택 목록
│   ├── media.py                     454   입력 모달리티 처리: LLM 요청 직전 멀티모달 파일 주입 및 도구 반환 미디어 처리 (ADR-035)
│   ├── llm/                               에이전트의 LLM 호출 (models/ 를 모름)
│   │   ├── caller.py                469   LLMCaller: 호출, 폴백 판단, 단일 호출 실행
│   │   ├── loop.py                  630   도구 루프 (ToolLoop 상태 + 단계별 함수)
│   │   ├── write_probe.py           159   중단된 파일 쓰기의 디스크 반영 여부 해시 검증 (ADR-046)
│   │   ├── request.py               170   시스템 프롬프트·LiteLLM 인자
│   │   ├── prompt_cache.py          147   Claude 프롬프트 캐시 마커 주입 (ADR-045)
│   │   ├── tool_calls.py            281   도구 호출 한 번: 읽기·판정·실행·기록
│   │   ├── recovery.py              568   잘린 답·빈 답·새어 나온 도구 호출 되살리기
│   │   ├── context.py               464   토큰 어림, 컨텍스트 창 맞춤
│   │   ├── budget.py                271   도구 상한·응답 한도 안내
│   │   ├── tools.py                 271   도구 명칭 해석, 파일 생성 및 부분 수정 프롬프트 지침
│   │   ├── tool_loading.py          299   도구 스키마 온디맨드 지연 로딩: 스키마 분할, 동적 로드 및 세션 유지 (ADR-039)
│   │   ├── tool_compaction.py       130   과거 대용량 파일 읽기 결과의 스텁(Stub) 압축 최적화 (ADR-040)
│   │   ├── fingerprint.py           101   거절 시 요청 지문
│   │   ├── usage.py                 180   토큰 및 LLM 실행 시간 계측
│   │   ├── types.py                  51   LLMUnavailableError, 콜백 형식
│   │   ├── reasoning.py              86   사고 과정 떼기·결론 찾기
│   │   ├── gate.py                  218   서버 전체·연결별 LLM 동시 요청 상한 (ADR-056)
│   │   ├── fallback.py              350   연결 실패 시 폴백 — 전역 모델, 지정 순서 폴백 체인 (ADR-030, ADR-056)
│   │   └── connection.py            174   모델 연결 ID, 실패 분류
│   └── models/                            모델 목록·연결 점검·상태 판 (llm/ 위)
│       ├── status.py                394   모델 연결 상태 확인
│       └── check.py                 990   모델 적합성 점검 — 도구 호출·추론 분리·잘림 감지·컨텍스트 창 크기, 권고 적용 (ADR-054, ADR-056)
│
├── mcp/
│   ├── client.py                    746   stdio·HTTP 세션 하나, 도구 검색·실행
│   ├── manager.py                   734   작업 공간 하나의 서버 묶음, 도구 색인
│   ├── protected.py                  40   도구가 닿으면 안 되는 MADO 자신의 파일 (manager·client 가 함께 씀)
│   ├── pool.py                      611   작업 공간별 런타임 풀 (FIFO 대기열·라운드 경계 협업적 슬롯 양보)
│   ├── policy.py                    952   도구 보안 판정 허용·묻기·거부
│   ├── guards.py                    102   바이너리 문서 쓰기 거부
│   └── exec_scan.py                 343   실행 전 코드 검사
│
├── orchestration/
│   ├── engine.py                     845   조립과 턴 수명 (run_turn · resume_turn · retry_speech)
│   ├── context.py                     90   EngineContext — 서비스가 함께 쓰는 것
│   ├── turn_setup.py                 334   턴 구성·참여자·도구 게이트, TurnScope
│   ├── recording.py                  703   TurnRecorder — 기록, 재시도, data/unsaved/
│   ├── session_title.py              124   신규 대화 세션의 초기 제목 자동 추출: 첫 공식 발언 첫 문장
│   ├── artifacts.py                  338   코드 블록·Mermaid 정규화, 로스터 글
│   ├── strategies.py                 496   토론 전략 레지스트리 및 전략 실행 실패 시 우선순위 폴백 메커니즘
│   ├── skill_draft.py                151   결론 기반 스킬 초안 생성
│   ├── turns.py                      727   턴 기록, 끊긴 턴 (ADR-024)
│   ├── record_fields.py               15   기록 한 줄(DB 행·dict)에서 값 읽기 field_of
│   ├── usage_report.py               343   토큰 및 소요 시간을 에이전트별·라운드별·턴별로 집계 (ADR-048)
│   ├── kernel_replay.py              278   중단된 턴 재개 전 커널 코드 셀 선별 재실행 (ADR-046)
│   ├── state.py                      186   DebateState · DebateMessage · ArtifactItem
│   ├── phases/                            단계 실행기
│   ├── phases/base.py                 70   단계 실행기 바탕
│   ├── phases/planning.py            347   1단계: 계획과 계획 승인
│   ├── phases/debate.py              580   2단계: 라운드, 발언자 지명
│   ├── phases/parallel.py            363   병렬 지시 라운드
│   ├── phases/graph.py               711   그래프 토론
│   ├── phases/graph_drafting.py      161   적응형 그래프 토론: 오케스트레이터의 동적 실행 그래프 생성 및 스키마 검증 (ADR-034)
│   ├── phases/sub_debate.py          377   쟁점별 서브 토론: 두 전문가 간 독립 심층 토론 및 결론 메인 합류 (ADR-034)
│   ├── phases/retry.py               262   완료된 발언의 신규 버전 생성 및 이전 버전 롤백 (ADR-036)
│   ├── phases/routing.py             128   지명·분배 응답 읽기
│   ├── phases/synthesis.py           941   3단계: 합성, 다이어그램 수선, 산출물
│   ├── speaking/                          발언 하나의 처리
│   ├── speaking/speech.py            445   SpeechRunner — 발언 받기·기록·확정
│   ├── speaking/speech_live.py       310   LiveSpeech — 진행 중인 발언의 상태: 도구 기록·초안·기록할 행
│   ├── speaking/speech_stream.py      74   ChunkStream — 스트리밍 조각 묶어 보내기
│   ├── speaking/speech_asks.py       169   한도·확인 질문 통로, 발언 LLM 호출 설정(call_options)
│   ├── speaking/speech_evidence.py    86   진단 전문가 실행 증거 확인·1회 보완 실행
│   ├── speaking/speech_retry.py      350   완료된 단일 발언 재생성: 대상 선별, 리비전 이력 관리 및 타임라인 안내 (ADR-036)
│   ├── speaking/speech_comments.py   153   문장 단위 인라인 코멘트 영속화 및 에이전트 프롬프트 주입 (ADR-036)
│   ├── memory/                            대화 기억
│   ├── memory/context_memory.py      796   대화 기억 규칙 (LLM 을 부르지 않음)
│   ├── memory/conversation.py        618   ConversationMemory — 맥락·요약·장부
│   ├── memory/ledger_history.py      471   결정 장부의 쟁점 고정 번호와 개정 이력 (ADR-051)
│   ├── memory/ledger_edit.py         277   결정 장부 항목 단위 직접 편집, 서식 재구성 및 낙관적 락 저장 (ADR-038)
│   ├── graphs/                            그래프 토론의 모델과 파일
│   ├── graphs/graph.py               590   그래프 모델·검증·스케줄러
│   ├── graphs/graph_files.py         105   그래프 파일 읽기·쓰기·목록
│   ├── graphs/graph_run.py           300   그래프 실행 표시
│   ├── graphs/graph_draft.py         279   그래프 작성 프롬프트·응답 읽기·허용 범위 (LLM 을 부르지 않음)
│   ├── graphs/workflow_builder.py    626   대화로 실행 그래프와 새 에이전트 짜기 (ADR-050)
│   ├── gates/                             사람이 끼어드는 자리
│   ├── gates/control.py              701   정지·개입·한도·승인 제어 채널
│   ├── gates/plan_gate.py            431   계획 승인 규칙 (ADR-028)
│   ├── gates/tool_gate.py            533   도구 보안 판정을 토론에 붙임
│   ├── gates/tool_audit.py           120   규칙·모드·고정 보호가 막은 도구 호출 모아 보기
│   ├── run/                               백그라운드 실행
│   ├── run/runner.py                 449   DebateRunner — 백그라운드 턴 시작·끝
│   ├── run/turn_run.py               774   TurnRun — 턴 스냅샷 (이벤트별 리듀서)
│   ├── run/event_bus.py              114   구독자 큐 이벤트 버스
│   └── run/worker.py                 168   태스크 워커 풀
│
├── database/
│   ├── search.py                    331   대화 세션 및 발언 검색, DB 별 색인 (FTS5 / pg_trgm + tsvector) (ADR-041)
│   ├── models.py                    396   SQLAlchemy ORM
│   └── session.py                   406   비동기 엔진·세션 팩토리, init_db, 컬럼 이관, PostgreSQL 설정
│
├── easy/                                  비엔지니어 화면 /trial/easy (ADR-029) · 기록은 컨트롤러 records.py 의 EasyRecords
├── trial/                                 체험 서버 /trial · 기록은 컨트롤러 records.py 의 TrialRecords
│
└── ui/
    ├── run_binding.py                94   화면이 토론에 붙는 구독 (세 화면 공용)
    ├── attention.py                 307   승인 대기 알림: 탭 제목, 데스크톱 알림, 모든 대화 감시
    ├── expert/page.py               334   전문가 화면 ExpertPage: 부품 조립, 대화 옮겨 다니기
    ├── expert/session_view.py       247   대화 하나 다시 그리기, 설정·도구 규칙·장부 저장
    ├── expert/turn_control.py       283   보내기·개입·정지·긴급 종료, 승인·질문 답, 끊긴 턴
    ├── expert/turn_tools.py          62   결론 카드의 분기·스킬 초안·바꾼 파일·코드 버전
    ├── expert/mentions.py            82   @언급 제안·해석, 업로드
    ├── expert/events.py             612   이벤트별 화면 반영
    ├── expert/chrome.py             135   머리 줄, 정보 창
    ├── shared/page.py               119   체험·쉬운 화면 공용 틀
    ├── shared/turn_controls.py      214   턴 시작·재개·정지·한도 결정·승인 응답·개입 (세 화면 공용)
    ├── shared/notices.py             31   도메인 예외를 UI 알림으로 변환하는 notify_error (전 화면 공용)
    ├── personas_page.py             347   /personas/{id}
    ├── compare_page.py              162   /compare 대화 세션 비교 및 평가
    ├── graph_page.py                430   /graphs/{id} 그래프 편집
    ├── theme.py                     512   색·아이콘·파비콘
    ├── mermaid_export.py            407   다이어그램 내려받기 스크립트
    ├── clipboard.py                  43   클립보드 복사
    ├── mention_input.py             221   입력창 @언급 창 (브라우저 스크립트)
    ├── diagnostics_script.py        120   브라우저 진단 보고 스크립트
    ├── math_markdown.py             266   LaTeX → MathML 마크다운
    ├── components/roster/                 5,655   로스터 패널 (control 이 조립 · state · changes · agent_cards · agent_admin · add_agent_dialog · agent_dialogs · mcp_panel · skills_panel · workspace_row · session_settings · ledger_panel · graph_row · builder_dialog · widgets · common)
    ├── components/chat_feed/              3,218   토론 피드 (feed 가 조립 · cards · approvals · decisions · mentions · speech_actions · common)
    ├── components/agent_builder_chat.py 111   도우미와 대화해 설계도를 채우는 부분 (전문가·쉬운 화면 공용)
    ├── components/sidebar.py        664   세션 목록
    ├── components/artifact_viewer.py 405   산출물 탭, 복사·다운로드
    ├── components/agent_appearance.py 257   카드 색·아이콘 편집기
    ├── components/model_status.py   258   모델 연결 상태 버튼과 창, 항목별 적합성 점검 버튼·결과·권고 적용
    ├── components/access_token.py   352   원격 접속 토큰 버튼
    ├── components/workspace_download.py 224   작업 공간 파일 다운로드 창
    ├── components/turn_changes.py   221   턴 파일 변경 내역(Diff) 및 롤백 다이얼로그
    ├── components/usage_chart.py    444   토큰·시간 미니 차트 및 상세 분석 다이얼로그 (ADR-048)
    ├── components/diff_viewer.py    199   코드 변경점 뷰어 (Unified / Split 뷰 지원)
    ├── components/code_compare.py   155   산출물 코드 탭 버전 간 Diff 비교 컴포넌트
    ├── components/skill_draft_dialog.py 97   스킬 초안 생성 및 편집 창
    ├── components/graph_canvas.py   217   그래프 편집 캔버스
    └── components/quiet_splitter.py  98   드래그가 가벼운 스플리터
```

총 49,738줄.

---

## 어디를 고쳐야 하나

| 하고 싶은 것 | 파일 |
| :--- | :--- |
| 설정 항목 추가 | `config/schema/` 의 해당 섹션 모듈 (Pydantic 모델) · 화면에서 고치려면 `config/editors/` (주제별 모듈) |
| 새 토론 전략 확장 | 코드를 수정하지 않고 프로젝트 루트의 `strategies/` 디렉터리 또는 `mado.strategies` 엔트리포인트를 통해 플러그인으로 등록 ([플러그인 가이드](../03-core/11-plugins.md)) · 예제: `docs/examples/plugins/`, 기반 클래스: `orchestration/strategies.py` |
| 새 호스트 도구 확장 | 코드를 수정하지 않고 프로젝트 루트의 `host_tools/` 디렉터리 또는 `mado.host_tools` 엔트리포인트를 통해 플러그인으로 등록 ([플러그인 가이드](../03-core/11-plugins.md)) · 예제: `docs/examples/plugins/`, 기반 클래스 및 레지스트리: `agents/host_tools.py` |
| 토론 흐름 변경 | `orchestration/phases/` (계획·토론·합성) · 턴 수명은 `orchestration/engine.py` |
| 발언 한 번의 처리 | `orchestration/speaking/speech.py` |
| 신규 대화의 첫 제목 | `orchestration/session_title.py` · 설정 위치: `orchestration/speaking/speech.py`의 `_title_new_session` · 복원 로직: `session_ops.py`의 `discard_turn` |
| 단일 발언 재생성 및 버전 관리 | `orchestration/speaking/speech_retry.py` · 실행 파이프라인: `orchestration/phases/retry.py`, UI 대화상자: `ui/components/chat_feed/speech_actions.py` |
| 문장별 인라인 코멘트 | `orchestration/speaking/speech_comments.py` · 선택 스크립트 및 UI: `ui/components/chat_feed/speech_actions.py` |
| 발언 맥락·요약·결정 장부 | `orchestration/memory/conversation.py` (규칙은 `context_memory.py`) |
| 결정 장부 직접 편집 | `orchestration/memory/ledger_edit.py` · UI 편집 패널: `ui/components/roster/ledger_panel.py` |
| 새 토론 이벤트 | `events.py` 에 이름 → 스냅샷은 `orchestration/run/turn_run.py`, 전문가 화면은 `ui/expert/events.py` |
| 사용자 승인 대기 상태 정의 | `orchestration/run/turn_run.py`의 `waiting_requests`, `events.py`의 `WAITING_EVENTS`, 알림 메시지는 `ui/attention.py` |
| LLM 호출 파라미터 | `agents/llm_request.py` (`build_completion_kwargs`) |
| Claude 프롬프트 캐시 마커 위치 정의 | `agents/llm_prompt_cache.py` |
| 도구 루프 | `agents/llm/loop.py` (`_run_litellm_loop` 와 단계 함수) · 상태·초안 형식은 `agents/llm/loop_state.py` · 도구를 부른 판은 `agents/llm/loop_tools.py` · 도구 호출 한 번은 `agents/llm_tool_calls.py` |
| MCP 서버 다루는 방식 | `mcp/manager.py` · 작업 공간별 런타임은 `mcp/pool.py` |
| 도구 보안 규칙 | 문법은 `tool_rules.py`, 판정은 `mcp/policy.py` |
| 발언 카드 모양 | `ui/components/chat_feed/cards.py` |
| 에이전트 카드 색·아이콘 | `agents/base.py` (해석·폴백) · `ui/components/agent_appearance.py` (편집기) |
| 로스터 컨트롤 | `ui/components/roster/` (조립은 `control.py`, 값과 선택 규칙은 `state.py`, 대화 설정은 `session_settings.py`, conf.json 편집 화면은 `agent_admin.py`, 에이전트 추가 대화상자는 `add_agent_dialog.py`) · 조회와 잠금 규칙은 `services/roster_reads.py`, conf.json 쓰기는 `roster_writes.py`, 반영·다시 읽기는 `roster_apply.py` |
| 전문가 화면 배치·동작 | 조립은 `ui/expert/page.py` · 대화 불러오기·설정 저장은 `session_view.py` · 턴 제어는 `turn_control.py` · 결론 카드 도구는 `turn_tools.py` · @언급은 `mentions.py` |
| 비엔지니어 화면 (홈·대화형 빌더·생각/행동/관찰 단계) | `easy/` — 도구 레이블/안내 문구는 `agents/catalog.py`, 설계도와 도우미 프롬프트는 `agents/draft.py` |
| 체험·쉬운 화면 공용 틀 | `ui/shared/page.py` · 화면 주소는 `routes.py` |
| 턴 시작·재개·정지, 한도 결정·승인 카드 답·끼어들기 전달 (세 화면 공용) | `ui/shared/turn_controls.py` |
| 도메인 예외 분류 및 오류 응답 매핑 (알림 유형·HTTP 상태) | 분류 체계: `common/errors.py` · UI 알림: `ui/shared/notices.py` · REST API: `services/api.py`의 `_error` · MCP 서버: `services/mcp_server.py`의 `_error` |
| 스킬 (스캔·도구·스크립트 복사) | `agents/skills.py` · 기본 스킬 디렉터리는 루트의 `skills/` |
| 에이전트 라이브러리 | 읽기·검색·쓰기는 `agents/library.py`, 목록과 복사 확인 창은 `ui/components/agent_library.py`, 로스터 창은 `ui/components/roster/library_dialog.py`, 관리 페이지는 `ui/library_page.py` · 파일은 루트의 `agent_library/` |
| 산출물 렌더링 | `ui/components/artifact_viewer.py` |
| 내보내기 형식 | `export.py` |
| 발언·보고서 시각 표기 | `timestamps.py` (화면·저장 문서·보고서가 모두 여기를 거칩니다) |
| API 엔드포인트 | `api.py` · 헤드리스 토론 실행은 `headless.py`, 내장 MCP 서버 도구는 `mcp_server.py` |
| 토큰 및 LLM 실행 시간 계측 | 계측은 `agents/llm_usage.py`, 집계는 `orchestration/usage_report.py`, 차트 시각화는 `ui/components/usage_chart.py` |
| 합의 판정 및 조기 종료 | 판정은 `orchestration/memory/context_memory.py` (`ledger_converged`), 라운드 마감은 `orchestration/phases/debate.py` (`_close_round`) |
| 턴 체크포인트 및 롤백 | `workspace_checkpoint.py` · 화면은 `ui/components/turn_changes.py` |
| 코드 변경점 Diff 비교 | 연산 코어는 `code_diff.py`, 비교 추천은 `code_versions.py` · UI는 `ui/components/diff_viewer.py`, `ui/components/code_compare.py` |
| 대화 세션 및 발언 검색 | `database/search.py` · 화면은 `ui/components/sidebar.py` |
| 세션 분기, 비교 및 결론 평가 | `session_fork.py` · 화면은 `ui/compare_page.py` |
| 에이전트 사용자 질문 | `agents/ask_user.py` · 응답 대기는 `orchestration/gates/control.py`, UI 카드는 `ui/components/chat_feed/approvals.py` |
| 전략 비교 벤치마크 | `bench.py` · 테스트 시나리오는 루트 디렉터리의 `bench/` |
| 결론 기반 스킬 초안 생성 | `orchestration/skill_draft.py` · 화면은 `ui/components/skill_draft_dialog.py` |
| 버전·저작자 표기 | `about.py` (이곳만 수정하면 전체에 일괄 반영) |
| DB 스키마 | `database/models.py` |

---

## 큰 파일

큰 파일 두 가지의 사정은 이렇습니다.

**`export_mermaid/`** — 외부 의존 없이 Mermaid 를 StarUML·HTML 로 옮기는 독립 변환기. 한 파일(1,651줄)이던 것을
StarUML 변환(`staruml.py`)과 독립 HTML(`standalone_html.py`)로 나눴습니다.

**`mcp/policy.py` (952줄)** — 도구 호출 판정 한 가지 일을 합니다. 규칙 문법만 `tool_rules.py` 로 내렸습니다.

로스터 패널(`AgentRosterControl`)과 토론 피드(`ChatFeed`)는 생성자 주입 기반의 하위 컴포넌트 합성 구조로 조립됩니다.
컴포넌트 간 상호 의존성이 차단되어 개별 컴포넌트 단위로 격리 테스트를 수행할 수 있습니다 (ADR-032). `LLMCaller`는 MADOWarGame 실행기의
상속 호환성을 위해 믹스인 분할 구조를 유지하고 있습니다. 세부 구조 개선 내역은 `docs/refactoring-plan.md`에 기술되어 있습니다.

---

## 의존 방향

```text
ui/ · trial/ · easy/  ──▶  orchestration/  ──▶  agents/  ──▶  mcp/  ──▶  config/  ──▶  common/
                               │                   │
                               └──────────────▶  database/
```

**역방향 참조가 없고, 테스트가 그것을 지킵니다** (`tests/test_layering.py`, 위키 `architecture/module-boundaries.md`).
특히 `orchestration/` 은 화면도 NiceGUI 도 import 하지 않습니다 — 토론 실행 태스크가 화면 요소를 직접 참조하지
않아야 브라우저 연결이 끊어지더라도 백그라운드에서 안전하게 완료될 수 있기 때문입니다. 단계 실행기와 서비스는
엔진을 되부르지 않고, 화면 패키지끼리는 공용 부품(`ui/shared/`, `ui/components/`)만 함께 씁니다.

---

## 관련 문서

- [아키텍처](../01-overview/02-architecture.md) — 레이어와 데이터 흐름
- [핵심 기술 개관](../03-core/README.md) — 모듈별 내부 원리
- [테스트](03-testing.md) — 무엇이 검증되고 있는가

---

> 다음: [테스트](03-testing.md)
