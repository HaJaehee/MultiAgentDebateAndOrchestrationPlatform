# ADR-058. 구독 계정 로그인으로 모델을 쓰는 기능은 넣지 않고, 인터넷 PC와 폐쇄망의 쓰임을 나눈다

> [ADR 목록](README.md) · 이전: [ADR-057](ADR-057-focus-window-for-chosen-agents.md) · 다음: [ADR-059](ADR-059-defer-dynamic-recruitment.md)

## 상태 (Status)

채택됨 · 2026-11-26 · 관련: [ADR-001](ADR-001-python-single-process.md) · [ADR-002](ADR-002-litellm-gateway.md) · [ADR-006](ADR-006-airgap-first-packaging.md) · [ADR-023](ADR-023-keep-litellm-and-own-engine.md) · [ADR-042](ADR-042-plugins.md)

## 맥락 (Context)

- 오르카(Orca) 같은 데스크톱 도구는 Claude Code·Codex·Antigravity를 사용자의 구독 계정으로 실행합니다. 별도의 API 요금을 결제하지 않아도 에이전트를 쓸 수 있습니다. 반면 MADO는 모델 공급자의 API 키(또는 로컬 추론 서버 주소)가 있어야 에이전트가 발언할 수 있으므로, "MADO도 계정 로그인으로 Pro 요금제를 쓰게 할 수 없는가"라는 질문이 나왔습니다.
- 오르카는 모델을 직접 호출하지 않는 것으로 보입니다. 각 회사의 **공식 CLI 프로그램을 터미널에 그대로 띄우고**, 로그인도 사용자가 그 CLI 안에서 합니다. MADO는 발언마다 LiteLLM으로 모델 API를 직접 호출하고(ADR-002), 그 위에서 도구 루프·도구 보안 정책·승인·작업 공간 체크포인트·컨텍스트 자르기·사용량 집계를 자체 엔진이 처리합니다(ADR-023, ADR-042).
- 2026-11-26 기준으로 확인한 공급자별 정책은 다음과 같습니다.
  - **Anthropic**: 다른 앱이 Claude 로그인을 제공하거나 구독 자격 증명으로 사용자 대신 요청을 보내는 것을 허용하지 않으며, Agent SDK도 API 키를 쓰도록 안내합니다. 보도에 따르면 2026-06-15부터 Agent SDK·`claude -p`·외부 도구 같은 프로그램 방식 사용은 구독 한도가 아니라 구독료만큼의 별도 크레딧에서 API 요금으로 차감되며 이월되지 않습니다.
  - **Google**: Antigravity 로그인을 외부 도구에서 쓰는 것을 약관으로 금지합니다. 2026년 2월에는 이 방식으로 쓰던 유료 계정이 대량으로 정지되었고, 오르카와 Antigravity의 조합도 개발자 포럼에서 약관 문제가 제기되었습니다. 외부 코딩 에이전트에는 Vertex·AI Studio API 키를 쓰도록 권합니다.
  - **OpenAI**: Codex CLI의 ChatGPT 로그인은 공식 기능입니다. 다른 앱이 CLI를 실행하는 경우는 문서에서 다루지 않습니다. ChatGPT 요금제를 외부 앱에서 쓰는 것은 승인된 파트너 앱에 한한다는 보도가 있으나 원문은 확인하지 못했습니다.
- 검토한 선택지는 세 가지였습니다. (가) 구독 로그인 토큰을 받아 MADO가 모델 API를 직접 호출하는 방식, (나) 공식 CLI를 발언자 대신 실행하고 결과를 발언으로 받는 방식, (다) 현행처럼 API 키·로컬 추론 서버만 연결하는 방식.

## 결정 (Decision)

### 1. 구독 로그인 토큰으로 모델을 직접 호출하지 않습니다

- 선택지 (가)는 Anthropic과 Google의 약관을 정면으로 위반하며, 실제로 계정 정지 사례가 있습니다. 사용자의 구독 계정 전체를 잃을 수 있는 위험을 MADO 기능 하나 때문에 감수하게 할 수 없습니다.

### 2. 공식 CLI를 발언자 대신 실행하는 방식도 넣지 않습니다

- **도구를 MADO가 통제할 수 없습니다.** CLI는 자체 도구 루프를 가진 에이전트이므로, CLI가 실행하는 도구는 MADO의 MCP 도구 보안 정책·승인 게이트·외부 콘텐츠 격리(ADR-047)·체크포인트를 거치지 않습니다. CLI의 내장 파일 수정·셸 기능을 끄면 말만 하는 에이전트가 되고, 도구가 필요한 역할에는 여전히 API 키가 필요합니다.
- **엔진 기능이 CLI 동작에 끌려갑니다.** 컨텍스트 자르기·프롬프트 캐시·사용량 집계·모델 적합성 점검(ADR-054)·연결별 상한과 폴백(ADR-056)이 모두 CLI 쪽에서 무엇을 보고하느냐에 따라 달라집니다.
- **폐쇄망 원칙과 맞지 않습니다.** CLI는 Node.js 툴체인과 인터넷 로그인을 전제로 하므로, 반입 파일을 최소화하는 단일 프로세스·폐쇄망 우선 패키징(ADR-001, ADR-006)에 들어갈 수 없습니다.
- **여러 사람이 쓰는 서버에서는 쓸 수 없습니다.** 한 사람의 구독으로 다른 사람의 요청을 처리하는 것은 세 공급자 모두 금지하는 대리 호출에 해당하므로, 체험 서버(ADR-029)에는 처음부터 넣을 수 없습니다.
- 비용 이득도 작습니다. Anthropic은 프로그램 방식 사용을 구독료만큼의 API 요금 크레딧으로 돌렸으므로, Claude 구독으로 얻는 몫은 사실상 월 구독료만큼의 API 사용량입니다.

### 3. 쓰임을 나눕니다: 인터넷 PC는 구독형 코딩 에이전트 도구, 폐쇄망은 MADO

- 인터넷이 되는 PC에서 구독 요금제로 코딩 에이전트를 쓰고 싶으면 오르카처럼 공식 CLI를 그대로 띄우는 도구를 씁니다.
- MADO의 주 사용처는 **폐쇄망과 로컬 추론 서버**(Ollama·vLLM·LM Studio 등)입니다. 모델 연결은 계속 LiteLLM의 API 키·`api_base` 방식 하나로 유지합니다(ADR-002).
- 비용 문제는 이 방식 안에서 풉니다. 저렴한 공급자나 로컬 모델을 연결하고, 연결별 상한과 폴백 체인(ADR-056)으로 역할마다 다른 모델을 배치합니다.

## 결과 (Consequences)

- 모델 연결 경로가 하나로 유지되므로 도구 보안 정책·승인·체크포인트·사용량 집계가 모든 발언에 예외 없이 적용됩니다.
- 공급자 약관 변경 때문에 사용자 계정이 정지될 위험을 MADO가 만들지 않습니다.
- 기능을 고를 때는 "인터넷 없이, 로컬 모델로 돌아가는가"를 먼저 따집니다.

**치르는 비용**

- 인터넷 PC에서도 MADO로 상용 모델을 쓰려면 구독과 별도로 API 요금을 결제해야 합니다.
- Claude Pro·Gemini 같은 구독 요금제는 MADO 안에서 쓸 수 없습니다.

**다시 검토할 조건**

- 공급자가 외부 앱이 구독 요금제를 쓰는 길을 공식적으로 열고(파트너 승인 없이), 그 길이 API 키와 같은 방식으로 도구 호출·스트리밍을 지원할 때 다시 검토합니다. 이 경우에도 체험 서버처럼 여러 사람이 쓰는 경로에는 넣지 않습니다.

## 근거 자료 (2026-11-26 확인)

- [Claude Code Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)
- [The Register: Anthropic tosses agents into the API billing pool (2026-05-14)](https://www.theregister.com/ai-ml/2026/05/14/anthropic-tosses-agents-into-the-api-billing-pool/5240748)
- [VentureBeat: Google clamps down on Antigravity usage](https://venturebeat.com/orchestration/google-clamps-down-on-antigravity-malicious-usage-cutting-off-openclaw-users)
- [Google AI 개발자 포럼: Support for Orca Agent IDE](https://discuss.ai.google.dev/t/support-for-orca-agent-ide/186192)
- [OpenAI: Using Codex with your ChatGPT plan](https://help.openai.com/articles/11369540)
