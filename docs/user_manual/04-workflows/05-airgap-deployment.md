# 폐쇄망 배포

> 상위: [워크플로우 개관](README.md) · 이전: [산출물 생성과 내보내기](04-artifact-and-export.md) · 다음: [체험 서버와 비엔지니어 화면](06-trial-and-easy-mode.md)
>
> 파일: `package_offline.py` (전체 번들) · `package_source.py` (소스 갱신)

인터넷 연결이 차단된 폐쇄망 환경에 애플리케이션을 반입·배포하는 것을 전제로 설계되었습니다. 패키징 스크립트를 두 가지로 분리한
이유는 **최초 반입**과 **이후 소스 코드 갱신**의 성격과 보안 심사 요건이 근본적으로 다르기 때문입니다.

---

## 두 개의 패키지

| | `package_offline.py` | `package_source.py` |
| :--- | :--- | :--- |
| 언제 | 최초 반입, 런타임 버전 업 | 코드만 고쳤을 때 |
| 크기 | 수백 MB | 수백 KB |
| 포함 | 런타임 전부 + 소스 + 설명서 | 소스 + 설명서 + 위키 |
| 심사 | 전체를 처음부터 | 바뀐 것만 |

런타임 및 의존성 패키지는 한 번 반입하면 런타임 자체의 버전을 업그레이드하기 전까지 그대로 유지됩니다. 소스 코드만 수정한 경우
매번 거대한 런타임 전체를 다시 반입하는 것은 전송 용량 낭비일 뿐만 아니라, **보안 반입 심사를 매번 처음부터 다시 거쳐야 하는 행정적 비효율**을 유발합니다.

---

## 전체 번들 만들기

```bash
python package_offline.py [--skip-node] [--skip-sandbox]
                          [--node-version 22.22.2] [--sandbox-src <경로>]
```

Windows 에서 실행하는 것을 전제로 합니다 — 포터블 런타임과 wheel 이 실행
플랫폼 기준으로 수집되기 때문입니다. **패키징 시점에는 인터넷이 필요하고,
산출물 실행 시점에는 필요하지 않습니다.**

패키징 PC 에 Node.js 를 설치하지 않아도 됩니다. PATH 에 npm 이 없으면 내려받은 Node 공식
zip 에 든 npm 을 `dist/_npm_tool/` 에 풀어 번들 node.exe 로 Node MCP 서버를 설치합니다 (번들에는
담지 않습니다). 그래도 설치하지 못하거나 서버 진입점(`dist/index.js`)이 빠지면 패키징은 경고와
함께 종료 코드 1 로 끝납니다 — 그 번들로 실행하면 filesystem / memory 서버가 `Cannot find module`
로 연결에 실패합니다.

```text
MultiAgentDebateOrchestration_bundle/
├── app/                    애플리케이션 소스
├── conf.json               설정 (번들 폴더에 이미 있으면 기존 설정 유지, 없을 때만 conf.json 또는 conf.example.json에서 복사)
├── conf.example.json       설정 템플릿 (빌드할 때마다 최신 개발 저장소 파일로 덮어씀)
├── LICENSE.md              라이선스 (LGPL-3.0 전문 + 제3자 고지)
├── wheels/                 오프라인 pip wheel
├── python_runtime/         포터블 CPython
├── node_runtime/           node.exe (npm 미포함)
├── mcp_node/               filesystem / memory / sequential-thinking
├── mcp_servers/            포크한 MCP 서버 원본
├── mcp_sandbox/            AirgappedPySandbox
├── docs/                   사용 설명서 (마크다운 + 렌더링된 HTML)
├── workspace/              작업 공간 (git 초기화됨)
└── run_mado.bat|ps1     실행 스크립트
```

### 실행 스크립트가 하는 일

`run_mado.bat` / `.ps1` 은 생성되는 산출물입니다.

1. MCP 경로 환경변수를 자동 주입 (`NODE_BIN`, `PYTHON_BIN`, `MCP_NODE_HOME`,
   `MCP_SANDBOX_HOME`, `WORKSPACE_DIR`)
2. 서버 기동
3. `open_browser.py` 를 백그라운드로 띄워, 포트가 응답하면 브라우저를 엽니다

**접속 주소를 하드코딩하지 않습니다.**

```bat
for /f "usebackq delims=" %%i in (`"%PYTHON_BIN%" -c "from app.config import get_config;c=get_config().app;print(f'http://{c.host}:{c.port}')"`) do set "APP_URL=%%i"
```

`conf.json` 의 `app` 을 그대로 읽습니다. 두 곳에 같은 값을 적어 두면 반드시
어긋납니다.

### 압축에서 빠지는 것

스테이징 폴더(`dist/MultiAgentDebateOrchestration_bundle/`)는 빌드 사이에 남아 있습니다.
거기서 `run_mado.bat` 로 앱을 한 번 띄우면 대화 DB 와 에이전트가 만든 파일이
그 안에 생기고, 압축 스크립트가 폴더 전체를 무조건 담던 시절에는 이러한 런타임 산출물이 그대로 반입 대상에 포함되는 문제가 있었습니다.

| 빠지는 것 | 왜 |
| :--- | :--- |
| 최상위의 `*.db` / `*.db-wal` / `*.db-shm` / `*.sqlite*` | 대화 세션 DB. 배포 대상 환경에서 최초 기동 시 자동 생성됩니다 |
| 최상위의 `.env` | 해당 호스트 장비의 실제 자격증명 및 API 키 |
| 최상위의 `*.log`, `MANIFEST.txt` | 실행·패키징 잔재 |
| `workspace/` 의 내용물 (`.gitkeep`, `.git/` 제외) | 빌드 장비에서의 테스트 실행 흔적이며 배포 대상이 아님 |

**최상위에서만** 봅니다. 벤더링한 트리(`python_runtime/`, `wheels/`,
`mcp_sandbox/`, `node_runtime/`)는 받은 그대로 나갑니다 — 그 안의 `__pycache__`
나 `MANIFEST.txt` 는 그 배포판의 일부이지 이 앱이 만든 잔재가 아닙니다.

`workspace/.git/` 은 남깁니다. git MCP 서버는 유효한 저장소가 아니면 기동에
실패합니다.

무엇이 빠졌는지는 조용히 넘기지 않고 빌드 로그에 찍습니다.

```text
      운영 잔재 5개를 제외했습니다:
        - MANIFEST.txt
        - multiagent.db
        - workspace/.memory-graphs
        - workspace/handoff.py
        - workspace/workspace
```

---

### 런타임 검증

패키징 단계에서 필수 모듈 import 를 확인하고, 하나라도 없으면 **실패로
처리합니다.**

```python
REQUIRED_IMPORTS = [
    ("nicegui", "웹 UI"),
    ("litellm", "LLM 호출"),
    ("mcp", "MCP 클라이언트"),
    ("mcp.server.fastmcp", "샌드박스 MCP 서버 (mcp 2.x 에서는 제거됨 → mcp<2 필요)"),
    ("mcp_server_git", "git MCP 서버"),
    ("jupyter_client", "샌드박스 커널"),
    ("ipykernel", "샌드박스 커널"),
]
```

사전 검증이 없으면 폐쇄망 환경에 반입하여 서버를 구동한 뒤에야 필수 의존성 누락으로 인한 런타임 장애를 발견하게 됩니다.

`PIP_CONSTRAINTS` 로 `mcp>=1.29.0,<2` 를 강제합니다. 벤더링한 샌드박스의
`requirements-server.txt` 는 `mcp>=1.2.0` 으로 상한이 없어, 그대로 두면 pip 가
mcp 2.x 를 끌어옵니다. mcp 2.x 는 `mcp.server.fastmcp` 를 제거했으므로 샌드박스
서버가 기동하지 못합니다.

---

## 소스 갱신 패키지

```bash
python package_source.py [--out-dir dist] [--max-file-mb 2] [--allow-secrets]
                         [--skip-manual-html] [--with-acceptance]
```

```text
MultiAgentDebateOrchestration_source/
├── app/                          애플리케이션 소스 (디렉터리 전체 교체)
├── mcp_servers/                  포크한 MCP 서버 원본
├── mcp_node/memory-scoped.mjs    그 실행 사본
├── docs/                         사용 설명서 (마크다운 원본 + 렌더러)
├── wiki/                         영문 기술 위키 (마크다운)
├── conf.example.json             설정 템플릿
├── .env.example
├── requirements.txt
├── setup_mcp.py
├── open_browser.py
├── README.md
├── LICENSE.md                    라이선스 (LGPL-3.0 전문 + 제3자 고지)
└── MANIFEST.txt                  파일별 SHA-256
```

### 설명서는 어떻게 담기는가

두 패키지 모두 `docs/` 디렉터리(사용자 설명서 및 `docs/examples/` 플러그인 예제 포함)를 포함합니다. 폐쇄망 환경에서는 외부 저장소나 온라인 위키에 접속할 수 없으므로
문서가 설치 패키지에 동봉되어야 합니다. 동일한 이유로 소스 업데이트 패키지는 영문 기술 위키(`wiki/`) 역시 마크다운 원본 그대로 포함합니다.

| | 마크다운 원본 | 렌더링된 HTML |
| :--- | :--- | :--- |
| 전체 번들 | 담김 | **미리 렌더링해서 담김** |
| 소스 갱신 패키지 | 담김 | **미리 렌더링해서 담김** |

두 패키지 모두 수신 환경에서 별도 빌드/런타임 실행 없이 즉시 열람 가능해야 하므로
`docs/user_manual_html/index.html`을 패키징 시점에 사전 빌드하여 포함합니다. 렌더러와
마크다운 원본도 함께 번들링되므로 필요 시 타깃 환경에서 재렌더링할 수도 있습니다.

**작업 트리의 임시 산출물 디렉터리를 단순 복사하지 않습니다.** 마크다운 문서를 수정한 후
렌더러를 재실행하지 않은 경우 원본 문서와 HTML 산출물 간의 정합성이 결여될 수 있기 때문입니다. 매번 임시 폴더에 새로
렌더링해 담으므로 둘이 어긋날 수가 없고, 담긴 HTML 도 다른 파일과 똑같이 크기
검사·비밀값 검사를 거쳐 `MANIFEST.txt` 에 해시가 남습니다.

렌더링을 건너뛰려면 `--skip-manual-html` 을 씁니다 (마크다운 원본은 그대로 담깁니다).

```bash
python docs/render_user_manual.py
```

**렌더링 실패 시에도 번들 생성을 중단하지 않습니다.** 매뉴얼은 애플리케이션의 정상 기동에 필요한
것이 아니고, 원본 마크다운은 이미 담겼습니다.

설명서 렌더러는 파이썬 표준 라이브러리만을 사용하며, 생성된 HTML 산출물은 외부 네트워크 요청(CDN, 웹 폰트, 외부 스크립트 등)을 전혀 발생시키지 않는 완전 오프라인 자립형 문서입니다.

---

### 허용 목록으로 짜는 이유

번들링 대상은 **허용 목록(Allow-list)** 방식으로 엄격히 통제됩니다. 제외 목록(Deny-list) 방식을 사용할 경우 소스 트리에 새로운 디렉터리나 임시 파일이 추가되었을 때 검증 없이 번들에 포함될 위험이 있습니다. 허용 목록 방식에서는 지정되지 않은 파일이 기본 제외되므로 보안 누출을 원천 방지할 수 있습니다.

### 세 가지 거부 조건

| 조건 | 이유 |
| :--- | :--- |
| `conf.json` 을 담지 않음 | 배포 환경에 해당 폐쇄망의 실제 엔드포인트가 설정되어 있으므로, 덮어쓰면 모든 에이전트 동작이 중단됨 |
| 2MB 초과 파일이 있으면 중단 | 소스 패키지에 메가바이트급 파일이 있다면 런타임 산출물이 샌 것 |
| 키처럼 보이는 값이 있으면 중단 | `conf.json` 은 gitignore 대상이라 누군가 실제 키를 적어 두었을 수 있음 |

세 번째 검사는 필요 시 `--allow-secrets` 옵션으로 우회할 수 있으나, **보안 반입 심사 단계에서 비밀 자격증명이 적발되는 것은 심각한 보안 결격 사유**가 되므로 사전 차단을 강력히 권장합니다.

감지 패턴: OpenAI 계열(`sk-`), Anthropic(`sk-ant-`), Google(`AIza`),
GitHub(`ghp_`), Slack(`xox*-`), 개인 키 헤더.

### 대상에서 적용

```text
1. app/ 디렉터리 전체 교체       ← 파일 단위로 덮으면 이번 갱신에서 삭제된 모듈이
                               남아 계속 import 되는 부작용 방지
2. 나머지 파일 덮어쓰기
3. conf.json 은 손대지 않음  ← 패키지에 없으므로 자동으로 살아남음
4. MANIFEST.txt 로 무결성 확인
```

새 설정 항목은 `conf.example.json` 을 보고 손으로 옮깁니다.

```powershell
Get-Content MANIFEST.txt | Where-Object { $_ -notmatch '^#' } | ForEach-Object { ... }
```

---

## 새 모델을 반입했을 때 — 점검과 수용 테스트

폐쇄망의 모델은 그 환경에만 있으므로, 해당 모델로 MADO가 정상 동작하는지는 현장에서 확인해야 합니다. 가벼운 확인부터 두 단계로 나뉩니다.

**1단계: 적합성 점검 (1분, 요청 8건).** 설치본에 이미 포함되어 있습니다.

```bat
python_runtime\python.exe -m app.services.modelcheck
```

도구 호출이 `tool_calls`로 반환되는지, 추론이 본문과 분리되어 오는지, 잘린 응답을 알려 주는지, 서버의 컨텍스트 창이 설정보다
작은지를 검사 항목별로 한 줄씩 보여 주고 고칠 설정을 안내합니다. 화면에서는 `모델 연결 상태` 창의 `적합성 점검` 버튼입니다.
자세한 내용은 [LLM 연동 — 모델 적합성 점검](../03-core/03-llm-integration.md#모델-적합성-점검-adr-054)을 참고하세요.

**2단계: 수용 테스트 (약 20분, 실제 토론 한 턴 포함).** 테스트 폴더는 기본 소스 패키지에 포함되지 않으며, 옵션을 지정해야 함께 묶입니다.

```bat
rem 개발 PC
python package_source.py --with-acceptance

rem 폐쇄망 — 패키지를 설치본 위에 풀고, 설치본 폴더에서
set MADO_REAL_LLM=1
python_runtime\python.exe -m pytest real_llm_tests -m acceptance -q -p no:cacheprovider
```

설치본의 `conf.json`과 `.env`가 가리키는 모델을 그대로 호출하며, 설치본의 설정·DB·작업 공간은 건드리지 않고 임시
폴더(`%TEMP%\mado-real-llm\<시각>`)에서 실행됩니다. 끝나면 해당 폴더의 `report.json`에 각 항목의 통과 여부(`checks`)와
모델이 실제로 수행한 행동(`notes`)이 남습니다. 모델의 판단에 달린 사항은 실패가 아니라 `notes`로 기록되므로, 새 모델의 성향은
`notes`를 읽어 파악합니다. 기록 폴더에는 모델이 작성한 텍스트가 포함되므로 반출할 때는 `report.json`만 가져가거나 내용을
확인하십시오. 자세한 사용법은 패키지의 `real_llm_tests/README.md`에 있습니다.

기본 패키지에 넣지 않는 이유는 한 번 실행할 때 모델을 수백 번 호출하며, 코드만 수정한 업데이트에는 필요하지 않기 때문입니다.

**3단계: 모델·전략 조합 비교 (Bench).** 모델이 여러 개일 때는 어느 모델을 어느 역할에 둘지 실제 작업을 시켜 보고 선택합니다.
시나리오 파일에 요청 하나와 변형들을 작성하고, `matrix`로 에이전트별 모델 목록을 지정하면 조합마다 한 턴씩 실행합니다.

```bat
python_runtime\python.exe -m app.services.bench run bench\small-impl.json
python_runtime\python.exe -m app.services.bench diff data\bench\<이전>\result.json data\bench\<이후>\result.json
```

보고서(`data/bench/<실행 ID>/report.md`)에는 토큰·소요 시간과 함께 **검사**(만든 스크립트가 실제로 동작하는지 같은 결정적 확인)와
**채점**(`conf.json`의 에이전트 하나가 판정자로 매긴 0~1 점수)이 변형마다 남습니다. 채점은 모델의 평가이므로 같은 판정자가
매긴 변형끼리의 차이로 해석하고, 판정자는 `max_tokens`가 넉넉한 에이전트로 고릅니다. `diff`는 모델이나 프롬프트를 바꾼
뒤에 실행 미완료 변형·통과 검사 수 감소·점수 하락을 짚어 내며, 해당 항목이 있으면 종료 코드 1을 반환합니다. Bench는 설치본의 DB에
`[bench]`로 시작하는 대화를 남기므로 화면에서 열어 내용을 확인할 수 있습니다.

---

## 설정 하나로 두 환경

개발 PC 와 폐쇄망 번들이 **같은 `conf.json` 을 공유**합니다. 경로가 전부
환경변수 치환이기 때문입니다.

| 변수 | 개발 PC | 번들 |
| :--- | :--- | :--- |
| `NODE_BIN` | `node` | `node_runtime\node.exe` |
| `PYTHON_BIN` | `sys.executable` | `python_runtime\python.exe` |
| `MCP_NODE_HOME` | `./mcp_node` | 번들 안의 경로 |
| `MCP_SANDBOX_HOME` | `./mcp_sandbox` | 번들 안의 경로 |
| `WORKSPACE_DIR` | 프로젝트의 `workspace` | 번들 안의 `workspace` |

```json
"command": "${NODE_BIN:-node}",
"args": ["${MCP_NODE_HOME:-./mcp_node}/node_modules/.../dist/index.js"]
```

실행 스크립트가 위 값을 자동으로 채웁니다. **설정 파일에 손댈 일이 없습니다.**

---

## 폐쇄망에서 주의할 것

| 항목 | 조치 |
| :--- | :--- |
| `npx` | 사용 금지. 로컬 패키지가 누락된 경우 인터넷 npm 레지스트리 접속을 시도하므로, 진입점 .js 파일을 `node`로 직접 실행해야 합니다 |
| `fetch` MCP 서버 | 외부 인터넷 접속이 허용된 환경에서만 동작 (기본 설정에서 `"enabled": false`로 비활성화된 사유) |
| 웹 검색 MCP | 기본 구성에서 제외됨. 필요 시 사내 검색 서비스(SearXNG 등)를 연동하여 구성 |
| LLM 엔드포인트 | 사내 게이트웨이나 로컬 서버여야 합니다 |

---

## 실행 스크립트만 다시 만들기

실행 스크립트는 생성 산출물이지 소스가 아닙니다. 번들 전체를 다시 만들지 않고
갱신할 수 있습니다.

```bash
python package_offline.py --launchers-only <설치본 경로>
```

---

## 라이선스 고지

`LICENSE.md` 는 **두 패키지 모두**에 포함됩니다. 이 프로젝트는 의존성 패키지 전체를 함께 번들링하여 재배포하므로(포터블 CPython, `node.exe`, 오프라인 wheel, 벤더링한 MCP 서버),
각 의존성의 라이선스 의무를 직접 이행해야 합니다.

- 이 프로젝트는 **LGPL-3.0** 입니다. 전문이 `LICENSE.md` 에 실려 있습니다
- 배포물에서 가장 엄격한 라이선스는 `pyzmq` wheel 에 동봉된 `libzmq`(LGPL-3.0)
  입니다. `jupyter_client` / `ipykernel` 이 커널 통신에 끌어옵니다
- 제3자 의존성의 라이선스 원문은 각 wheel 의 `.dist-info/` 안에 함께 실려
  번들로 따라옵니다 — 별도 수집 단계가 필요 없습니다

---

## 관련 문서

- [설치와 첫 실행](../02-getting-started/01-installation.md) — 개발 PC 준비
- [conf.json 설정](../02-getting-started/02-configuration.md#환경변수-치환) — 치환 규칙
- [MCP 호스트](../03-core/04-mcp-host.md) — 서버 구성
- [기술 스택](../01-overview/01-tech-stack.md) — 왜 파이썬 단일 프로세스인가

---

> 다음: [체험 서버와 비엔지니어 화면](06-trial-and-easy-mode.md)
