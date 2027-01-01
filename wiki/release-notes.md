# Release Notes

Change history for the MADO: Multi-Agent Debate & Orchestration Platform, newest first. Each
entry links to the topic page carrying the full explanation — this file is an index of *what
changed*, not a second copy of the documentation.

## v2.5

Debate Presets (`data/presets/`, ADR-072), Declarative Workflow Packs (`workflow_packs/`, `/packs`, ADR-071), Headless API & `/mcp` expansion with outbound webhooks (ADR-070), interactive mobile remote approvals (`/mobile`), shell-less confined `run_command` (ADR-065), diagnostic completion mode (`until_verified`), spec-vs-code review collaboration with CREX MCP, SRS authoring skill for verifiable requirements, and dedicated agent library presets.

**Debate Presets: save/load roster profiles, 1-click undo, and export to Workflow Pack `.zip` (ADR-072).** Adds a `프리셋` dialog directly in the roster header (`app/ui/components/roster/preset_dialog.py`) backed by `app/services/preset_schema.py`, `app/services/preset_service.py`, and single-transaction `app/config/editors/preset_tx.py`. Users can capture their active roster (agent order, stance, MCP tools, skills, modalities, per-agent security, session tool grants/denials, and debate strategy) — including directly from a locked conversation's frozen snapshot — with all API keys, endpoints, and `tool_security.allow` stripped by schema. Loading previews diffs and missing resources, supports `overlay` (default) vs `exclusive` (disables without deleting) and an optional prompt-overwrite toggle, automatically backs up pre-load `conf.json` to `data/presets/_last_before_load.json` for 1-click restore, and lets tuned presets be promoted into validated ADR-071 Workflow Pack `.zip` archives (`POST /api/presets/{id}/export-pack`). Exposes `/api/presets/...` (mutations local-only per ADR-068) and MCP `list_presets()`. → [Workflow Packs §6](operations/workflow-packs.md#6-relationship-to-debate-presets-adr-072) · [ADR-072](../lectures/05-adr/ADR-072-debate-presets.md) · `tests/test_debate_presets.py`

**Declarative Workflow Packs (`workflow_packs/`, `/packs`, ADR-071).** Generalizes the v2.5 CREX setup into self-contained JSON/Markdown bundles (`pack.json`, `README.md`, `agents.json`, `skills/`, `graphs/`). Adds `app/services/pack_schema.py` (Pydantic manifest + fault-isolated scanner + Zip Slip-guarded `.zip` validation), `app/config/editors/pack_tx.py` (single-transaction `conf.json` edits enforcing tighten-only `tool_security` — `allow` strictly forbidden — while preserving `DEFAULT_TOOL_DENY_RULES`, `${VAR}`, and `//` comments), `app/services/pack_service.py` (non-leaking `.env` preflight, Copy-on-Install with `reuse`/`rename` graph remapping and rollback on failure, SHA-256 install receipts in `data/packs/installed.json` for safe uninstall, and one-click session launch), `/packs` catalog UI (`app/ui/packs_page.py`), REST `/api/packs/...` (local-only install/uninstall), and MCP `list_packs` / `start_debate(pack_id=...)`. Ships two built-in packs (`spec-code-review` and zero-dependency `verified-bugfix`) bundled in `package_source.py` and `package_offline.py`. → [Workflow Packs](operations/workflow-packs.md) · [ADR-071](../lectures/05-adr/ADR-071-workflow-packs.md) · `tests/test_workflow_packs.py`

**Headless REST API & `/mcp` expansion + opt-in outbound webhooks.** The headless API (`app/services/headless.py`, `api.py`) and built-in MCP server (`mcp_server.py`) now support saved execution graphs (`GET /api/graphs`, `GET /api/graphs/{graph_id}`, `graph_id` on `POST /api/sessions` and `start_debate`, plus MCP `list_graphs()`), per-session `tool_mode` and `parallel_limit`, per-turn `skill_designations` (with MCP `list_skills()`) and workspace-confined `attachments`, live interjection (`POST /api/sessions/{id}/interject`, MCP `interject_debate`), and human-waiting inspection/resolution (`GET /api/sessions/{id}/waiting`, `POST /api/sessions/{id}/waiting/{request_id}`, enforcing ADR-068 by rejecting `*_always` from remote or proxied callers via `request_is_local`). Opt-in outbound webhooks (`app/services/webhook.py`, `conf.json` `webhooks` section, disabled by default) deliver HMAC-SHA256-signed `waiting_for_human` and `turn_finished` notifications with `allowed_hosts` allowlisting, link-local/metadata IP blocking, exponential backoff on 5xx, and mobile deep links. → [Headless API & MCP](operations/headless-api.md) · [ADR-070](../lectures/05-adr/ADR-070-headless-api-webhooks-and-mobile-approval.md) · `tests/test_headless_api.py` · `tests/test_webhook.py`

**Interactive mobile remote approvals and intervention (`/mobile`).** `/mobile/{session_id}` is upgraded from read-only to a 3-tab interactive view (`토론` / `응답 N` / `결과 N`) powered by `MobileActions` (`app/ui/mobile/actions.py`). Remote users can now answer 1-time/session tool approvals (`항상 허용/거부` hidden under ADR-068 with `approver="remote"`), approve/revise/abort plans (with an explicit confirmation dialog for Abort), answer `ask__ask_user` questions, extend or wrap up budget/context limits, stop or interject into a running debate, and send attended follow-up prompts on idle conversations while preserving the session's workspace. Waiting strips on `/mobile` and webhook payloads deep-link directly to `/mobile/{id}?tab=action`. → [Phone Pages](ui/mobile.md) · [ADR-070](../lectures/05-adr/ADR-070-headless-api-webhooks-and-mobile-approval.md) · `tests/test_mobile_view.py`

**Shell-less confined command execution (`run_command`, ADR-065).** `AirgappedPySandbox` (`mcp_sandbox/command_runner.py`, `confine.py`) now optionally exposes `run_command(program, args, cwd?, timeout?)` when `SANDBOX_COMMANDS=on` (default `off`) **and** Windows write confinement (`SANDBOX_ISOLATION=confine`) succeeds at startup. Every call runs under the restricted token and a per-call Job Object (terminating the full process tree on timeout), rejects `.cmd`/`.bat` BatBadBut metacharacters, supports `PATH` and workspace-relative executables plus opt-in `SANDBOX_CONFINE_READ_DIRS`, and caps combined output at 32 KB (head+tail). On the MADO side (`app/mcp/command_policy.py`, `tool_rules.py`, `policy.py`, `tool_gate.py`, `approvals.py`), new `cmd(...)` token-boundary rules and the `CMD` risk class govern approvals (`read_only` deny, `default`/`review` ask, `auto` allow); direct shell or inline-eval calls (`cmd`, `powershell`, `pwsh`, `bash`, `sh`, `wsl`, `python -c`, `node -e`, …) always ask with no allow-remember button (`fixed:shell_bypass`); `tool_security.untrusted_sources` now accepts `cmd(...)` rules; approval cards show the resolved path, `cwd`, and each argument individually; and `AGENTS.md` preambles automatically mention `run_command` when available. → [Tool Security §4–§6-b](mcp/tool-security.md) · [Bundled Servers §2.4](mcp/bundled-servers.md#24-python-code-execution-sandbox-sandbox) · [ADR-065](../lectures/05-adr/ADR-065-run-command-tool.md) · `tests/test_run_command.py`

**Diagnostic completion mode (`until_verified`): debate until a diagnostician verifies completion.** Instead of stopping after a fixed round count, round-based orchestrated strategies (`sequential_debate`, `adversarial_debate`, `orchestrator_led`, `parallel_dispatch`) with at least one `diagnostician` specialist can now run in `종료 방식: 진단 완료까지` (`round_mode = "until_verified"`, `safety_max_rounds` 3–30, default 10). Planning extracts fixed `[AC-1..N]` acceptance criteria (`## 완료 기준 (Acceptance Criteria)`), pins them in the goal message so redesigns cannot move the goalposts, and tracks cumulative pass/fail status in the ledger's `## 완료 기준 상태` section. Each round places diagnosticians last (`System 2 → System 1`, post-merge in parallel dispatch, auto-appended in orchestrator-led). A pure completion gate (`app/orchestration/completion_gate.py`) enforces execution evidence when execution tools exist (and structured verdicts in non-execution document reviews), combines System 2 and System 1 (`DecisionCaller.evaluate_completion_criteria`) verdicts with **AND**, and trips a stagnation circuit breaker after `max_redesigns` (default 2) failed redesigns (`reason = verified | stagnation | round_cap | budget`). Attempt history (`diagnostic_loop.format_attempt_history`) now preserves the newest rounds first and accepts non-execution AC failure signatures. Exposed in the roster UI, REST `POST /api/sessions`, and MCP `start_debate`, with new `verdict_recorded` events. → [Diagnostic Completion Mode](orchestration/completion-mode.md) · `tests/test_completion_gate.py` · `real_llm_tests/test_96_completion_mode.py`

**CREX MCP integration and document-driven code review workflow.** `conf.example.json` adds an optional `crex` MCP server entry (`enabled: false` by default, forwarding `CREX_WORKSPACE=${WORKSPACE_DIR}`) and blocks `mcp(crex/set_workspace)` in `tool_security.deny` to preserve per-workspace isolation. New `agent_library/spec_review.json` presets (`spec_analyst`, `crex_reviewer`) and `skills/spec-code-review/SKILL.md` split large-document requirement extraction and coverage checks (MADO) from hallucination-guarded code verification (CREX MCP via `.mado/spec_pack.json`). → [Spec Code Review Manual](../docs/user_manual/04-workflows/07-spec-code-review.md)

**SRS authoring skill linked to `requirements_engineer`.** Added `skills/srs-authoring/SKILL.md` and connected it to `agent_library/product.json`'s `requirements_engineer` so specifications are authored upfront with unique `REQ-xx`/`NFR-xx` IDs, concrete conditions, explicit `Counter` exceptions, and verification criteria compatible with CREX Spec Pack extraction. Live-tested end-to-end against `Qwen4-35B-A3B` (`docs/SRS.md` → `.mado/spec_pack.json` → CREX verification).

## v2.4

3D robot debate stage with replay and graph-shaped floors, phone view with proxy guard, single-agent chat, per-tool write diffs, workspace `AGENTS.md`, sandbox write confinement enabled by default, summary-titled sessions, and module-boundary restructuring.

**Sandbox write confinement (`confine`) is enabled by default.** `conf.example.json` now defaults `SANDBOX_ISOLATION` to `confine` (Windows; falls back to `limits` on Linux, override with `off` or `limits` in `.env`), paired with `AirgappedPySandbox` v1.0.0 so kernel code and child processes stay confined to the workspace and cannot touch `.git`, `AGENTS.md`, `.memory-graphs`, the user profile, or MADO's `.env`/`conf.json`/DB. → [Bundled Servers §2.4](mcp/bundled-servers.md#24-python-code-execution-sandbox-sandbox) · [Environment Variables](configuration/environment-variables.md)

**New conversations take an explicit summary title from the orchestrator's first plan.** The first planning prompt asks the orchestrator to start with a concise `# ...` level-1 summary title (falling back to the first sentence when absent or generic, and handling `## 최종 결론` reasoning markers cleanly), which becomes the conversation's initial name before the plan card opens. → [UI Components §1.1](ui/components.md#11-session-sidebar-appuicomponentssidebarpy) · `tests/test_session_title.py`

**A debate can be watched as a 3D stage.** `/stage` lists recent conversations and `/stage/{id}` seats the agents on a half circle: whoever speaks is lit and shows the last lines in a bubble, parallel speakers light up together, and clicking an agent opens its full speeches, live. The running tool appears as an object beside the speaker, a peer consultation as a line of light, a `[S14]` citation as a thin line to the cited speaker, and an agent waiting for a person raises a hand. A board lists the open issues and marks those opened or closed this turn. In an adversarial debate the two sides face each other, and a graph debate has its own stage (next entry). A window opened midway shows the same scene as one open from the start. Read-only. It uses the three.js that ships with NiceGUI, so there is nothing to install and nothing is fetched from the internet; a browser without WebGL gets a link to the focus window instead. Checked in Chrome with a scripted LLM, five and nine agents, 360 to 1600 px wide.
→ [UI Components §1.10](ui/components.md) · `tests/test_stage.py`

**Graph debates get a stage shaped like the graph, and the agents are robots.** For `그래프 토론` and `적응형 그래프 토론` the 3D stage draws one pad per node: agents walk to the node they run, the line that led there lights up, and pads show how often a node ran and what a gate decided, live and in replays. The agents are now toy robots in each agent's colour that walk, move their mouths while speaking, wave while waiting for a person, and nod or shake their heads after a gate's verdict. They are made in code, so there is no model file to ship. The feed status bar of the expert page has a `3D 토론장` button that opens the stage in its own window; on a narrow bar it shows only its icon, and the bar's buttons wrap instead of being cut off. Each turn now records the graph it ran (`turns.config.graph`); `그래프 토론` turns recorded before this appear on the half circle. Checked in Chrome with a scripted LLM (a gate that says no, then yes; 13 nodes; 390 to 1920 px) and with the layouts of 14 saved graphs. Without a GPU, five robots run at about 18 frames a second.
→ [UI Components §1.10](ui/components.md) · `tests/test_stage_floor.py`

**A finished debate can be replayed on the 3D stage.** `다시 보기` on `/stage/{id}` lists the finished turns and plays the chosen one with a time bar: speeches in their agents' colours, dots where the decision ledger changed, speeds from 1 to 32, previous and next speech, and the keyboard (`Space`, `←`, `→`). Any moment shows the scene a window joining then would have shown, so rewinding is as exact as playing. Time in which nobody speaks is shortened to 5 seconds and every speech rests 1.5 seconds at its end; a real 36-minute turn takes under three minutes at the default 16. Pressing an agent pauses and opens its speeches up to that moment. Tool calls now record when they began (`tool_calls.started_at`), so replays of new debates also show running tools, consultations and questions; the text inside a bubble grows evenly because its real pace is not recorded. Also fixed: a stage opened while parallel speakers were finishing one by one lacked the bubbles of those already done. Checked in Chrome at 1400 and 375 px with a scripted LLM, and on a copy of a database holding four real turns.
→ [UI Components §1.10](ui/components.md) · [Database Schema §2.3](architecture/database-schema.md) · `tests/test_stage_replay.py`

**The engine announces when a tool starts, not only when it ends.** A new `tool_started` event goes out once a call has passed the security check and is about to run, and the run snapshot lists the tools still running (`running_tools`), so a page that attaches midway knows too. It also reaches `GET /api/sessions/{id}/events`. No existing screen changes, and the requests sent to the model are the same.
→ [Engine Lifecycle §3](orchestration/engine-lifecycle.md)

**Debates can be followed from a phone.** `/mobile` lists recent conversations with running and `응답 대기` marks; `/mobile/{id}` shows the live feed (last two turns, `이전 턴 더 보기` for more) and a `결과` tab with the artifacts, a waiting strip when the PC must answer, and a bottom tab bar sized with `100dvh`. Read-only: approvals and new requests stay on the PC. The expert page's header has a `모바일 화면` button left of `쉬운 화면`, and a floating `휴대폰 화면으로` button appears below 768 px. Away from home, connect the phone with Tailscale directly to the PC's `100.x` address — it logs in with the owner token like any remote client. Checked at 375×812 in the built-in browser with a scripted LLM, including a plan approval answered from a desktop tab. → [Phone Pages](ui/mobile.md) · [ADR-068](../lectures/05-adr/ADR-068-mobile-pages-and-proxy-guard.md) · `tests/test_mobile_view.py`

**A proxy on the server PC no longer turns visitors into the owner.** A loopback request with a proxy header (`X-Forwarded-For`, `Forwarded`, `Via`, `CF-Connecting-IP`, `Tailscale-User-Login`, …) now needs the token, and server-PC-only buttons (token key, "always allow") check `client_is_local()`, which refuses screens that came through a proxy. Only the header's presence is checked; putting MADO behind a proxy is still unsupported. Checked with `curl` against a running server: both headers redirected to `/login`, plain loopback stayed open. → [Phone Pages §2](ui/mobile.md#2-proxy-guard-appcommonsecuritypy) · `tests/test_access_token.py`

**Single-Agent Chat is the first strategy in the list.** `단일 에이전트 채팅` talks to one chosen specialist, one round per turn, without the orchestrator: no plan or plan approval, no decision ledger (neither updated nor put in prompts), no synthesis, artifacts or result viewer — the specialist's reply is the turn's answer, and the turn's actions (changed files, fork, skill draft, usage) attach to that card. Everything else works as in the other strategies: tools and approvals, questions, interjection and stop, speech retry, resuming, checkpoints, token budget. In this strategy the roster keeps one specialist checked, shows the orchestrator as `사용 안 함`, hides the ledger panel, locks rounds (1), early convergence and sub-debates, and collapses the right-hand viewer; switching back restores them. The API requires exactly one specialist for it. → [Debate Strategies §2.0](orchestration/debate-strategies.md#20-single-agent-chat-single_agent_chat-adr-067) · [ADR-067](../lectures/05-adr/ADR-067-single-agent-chat.md) · `tests/test_single_agent_chat.py`

**Each file write shows its diff as soon as it finishes.** Tool cards now appear inside the speaking agent's card the moment a tool ends, not after the speech. A successful write tool's card is titled `path +N −M` and opens on a diff of that one call, and the new `파일 변경 내역` window (roster title row, or the button on a write card) lists every write with a side-by-side diff and can follow new writes as they land. The diff is recorded per call in `tool_calls.file_change`; hunks are labelled `⋯ N줄 생략 · L행` instead of raw `@@` lines, and a new file shows its first 200 lines. No new dependency. Checked in the built-in browser with a scripted LLM writing through the real filesystem server. → [UI Components §1.9](ui/components.md#19-changes-window-appuichangespagepy-v23-adr-066) · [ADR-066](../lectures/05-adr/ADR-066-per-tool-write-diff.md) · `tests/test_write_diff.py`

**Code restructuring, and the few things it changed on screen.** Most of the work moved code without changing behaviour, checked each time by recording what leaves the code before and after. The engine's parts, `agents/`, the root of `app/`, `config/schema.py`, `config/editors.py`, `export_mermaid.py` and the expert page were split. The roster's `RosterService` moved to `services/` as three: reads and locks (`RosterReads`), `conf.json` writes (`RosterWrites`), and applying and re-reading (`RosterApply`). Screens no longer touch the database: they go through controllers. A new conversation is made in one place. Module size, function complexity, broad `except` and global config reads are counted and may not grow. What users see:
- Errors are grouped by who fixes them, and the group decides the answer. A locked persona and a wrong trial template are now yellow warnings (they were red). The REST and MCP APIs answer an LLM or config failure with its sentence and 502 or 500 instead of an unhandled 500, and `GET /api/sessions/{id}/personas` answers a missing conversation with `{"error": …}` and 404 like the other routes.
- The expert, trial and beginner screens share one way to start, resume, stop and answer a turn. A beginner-screen turn that fails to start no longer leaves the input locked on "토론 준비 중...", a late limit-bar answer on the trial and beginner screens now drops the bar, and every screen releases the stopping state when nothing is running.
→ [Module Boundaries](architecture/module-boundaries.md) · [ADR-069](../lectures/05-adr/ADR-069-module-boundaries-held-by-tests.md)

## v2.3

Models picked from lists instead of typed: System 1 and System 2 backends and models chosen from live or built-in lists, well-known providers offered before their key exists, keys saved only as `${VAR}` references, and `.env` read again without a restart.

**System 2 uses the same words and layout as System 1.** The first dropdown is now **모델 백엔드** (it was 연결), with `✎ 백엔드 직접 입력` as its first entry, matching the System 1 backend list. An agent whose written values resolve to exactly the global connection — same address, key value and provider, and a model that follows the global one — now opens on `전역 기본 연결` instead of a provider: the `conf.example` critic (`${GEMINI_API_KEY}` equal to `LLM_API_KEY`, model `${CRITIC_MODEL:-${LLM_MODEL}}`) used to open as `Google Gemini`. New agents start on `전역 기본 연결` as before. Checked on the real page: the label, the order, and the default in both the model and add dialogs. → [Roster Editing §3.2](agents/roster-editing.md#32-choosing-a-connection-and-a-model) · `tests/test_model_catalog.py`

**Well-known providers are always offered.** The System 2 connection list now shows OpenAI (ChatGPT · GPT), Anthropic (Claude), Google Gemini, DeepSeek, xAI (Grok), Mistral, Moonshot (Kimi), Alibaba DashScope (Qwen), Z.ai (GLM), Groq, OpenRouter, Together, Fireworks, Cohere and Perplexity even when `.env` has no key for them. Those come last, marked `○ 키 없음 (<VAR>)`, show the LiteLLM built-in model list, and say which variable to add; once the key is in `.env`, `.env 다시 읽기` turns the same entry into a normal one and keeps it selected. Choosing one saves `api_key: "${VAR}"`, and such an entry reopens on that provider. Checked on the real page: all fifteen listed, Anthropic picked without a key showed 24 built-in models and the note, and re-reading a scratch `.env` relabelled it `Anthropic (Claude) · ANTHROPIC_API_KEY`. → [Roster Editing §3.2](agents/roster-editing.md#32-choosing-a-connection-and-a-model) · `tests/test_model_catalog.py`

**A System 1 backend can be typed in.** The decision backend list now starts with `✎ 백엔드 직접 입력`, so a decision server other than Jev or Laya can be used without a code change, as long as it speaks the same HTTP API (`<address>/v1/systemone`, models at `/v1/models`). The name becomes the `.env` prefix (`my-judge` → `MY_JUDGE_API_KEY`, `_API_BASE`, `_MODEL`, then `DECISION_*`), an address is required, names starting with `mado` are refused, and its address variable is kept out of the System 2 server list. Checked on the real page: typing `My-Judge` switched the default key to `MY_JUDGE_API_KEY`, saving gave the card a `S1·MY-JUDGE` badge, and reopening the dialog showed the saved backend. → [Roster Editing §3.3](agents/roster-editing.md#33-the-system-1-decision-llm-jev-laya-typed-backends) · [ADR-062](../lectures/05-adr/ADR-062-typed-decision-backends.md) · `tests/test_decision_picker.py`

**`.env` can be read again without restarting.** `.env 다시 읽기` next to `conf.json 다시 읽기`, and beside the connection and key pickers of the `모델` and add dialogs, reads the startup `.env` again (new lines added, changed values replaced, deleted lines removed; variables set before startup are left alone) and then re-reads `conf.json`, so `${VAR}` references resolve to the new keys. In a dialog one button refreshes both pickers and keeps what was already chosen, marked `(값 없음)` if its variable is gone. Notices and logs name variables only. Started conversations keep their fixed keys until `설정 갱신`, and the remote access token is still applied from its own dialog. Checked on the real page with a scratch `.env`: new keys appeared in both pickers with the dialog open, and no key value reached the page or the log. → [Roster Editing §7.1](agents/roster-editing.md#71-re-reading-env) · [ADR-061](../lectures/05-adr/ADR-061-reload-dotenv-at-runtime.md) · `tests/test_env_reload.py`

**Models are chosen from a list, and keys are written as references.** The add dialog's LLM settings and the card's `모델` dialog now pick a connection first — the global one, a provider whose key is in `.env` (shown by variable name), an OpenAI-compatible server already in `conf.json`, or one typed in — and then a model from that connection's live `/models` list, with LiteLLM's built-in list standing in when a provider cannot be reached. `✎ 모델 직접 입력` is always the first entry and saves what is typed, even when no list has it; `✎ 백엔드 직접 입력` takes an address and the name of a key variable. The plaintext key override fields are gone: a key is written as `${VAR}`, key values are never sent to the page, and an existing plaintext key is kept, not shown. Saving without changes writes nothing, so references such as `${CODER_MODEL:-…}` survive. `연결 확인` sends one short request on the chosen model. Checked on the real page against a live Gemini list and an unreachable server. → [Roster Editing §3.2](agents/roster-editing.md#32-choosing-a-connection-and-a-model) · `tests/test_model_catalog.py`

**The System 1 decision LLM is picked the same way.** The `⚡ System 1` box of the `모델` dialog and the add dialog's 결정 LLM section choose the backend, a key from `.env` by variable name (saved as `${VAR}`; `MADO_*` secrets are never offered), and a model from the decision server's live `/v1/models` list (Jev lists `jev-latest` and `jev-preview`), with `✎ 모델 직접 입력` first for versioned names such as `jev-1.13.0`. The plaintext decision key field is gone; an existing plaintext key is kept, not shown. `연결 확인` sends one decision question. The System 2 connection list no longer offers `JEV_API_BASE`/`LAYA_API_BASE`/`DECISION_API_BASE` as OpenAI-compatible servers. Checked on the real page: live Jev list, `연결 확인` answered in 328 ms, and the saved entry held only `${JEV_API_KEY}`. → [Roster Editing §3.3](agents/roster-editing.md#33-the-system-1-decision-llm-jev-laya-typed-backends) · `tests/test_decision_picker.py`

## v2.2

An agent library to copy agents from, carried by both packages, and a window that follows selected agents.

**Agents can be picked from a library.** Every `*.json` directly under `agent_library/` contributes its `agents` object; entries look like `conf.json` agents plus the library-only `category` and `tags`. `라이브러리에서 추가` in the roster title row searches and filters them and copies any number into the pool in one write; `/agent-library` adds, edits and deletes entries. A copy keeps the source text (including `${VAR}` and names of servers or skills this machine lacks), drops `category`, `tags`, `debate_priority` and `enabled`, and gets a numbered key when the key is taken. The resulting configuration is validated as a whole before anything is written. Scanning never raises: a broken file or entry is left out and listed with its reason, including values that would only fail later (a card colour that is not a colour, text that cannot be encoded). Writing refuses files that could not be read and entries that changed since they were shown. Packages carry the files as `*.json.new`; startup installs only those that are missing, so unpacking over an installation keeps local edits. 200 example agents in 16 fields are included. → [Roster Editing §3](agents/roster-editing.md#31-copying-from-the-agent-library) · `tests/test_agent_library.py`

**One agent's speeches can be followed in a window of their own.** The `open_in_new` button on an agent's card in the feed, or `발언 모아 보기` in the roster title row (pick several), opens `/focus/<conversation>?agents=…` as a separate browser window, meant for a second monitor. It shows only those agents' speeches, with the person's requests by default (`요청 함께 보기`) and optionally the latest turn only, and does not fold finished speeches. A running turn streams there as in the main feed, a turn started later from the main page is picked up within a second, and the status line names whoever is speaking, chosen or not. The window is read-only: input, stop, approvals, retry and comments stay on the main page. The engine is unchanged; the window filters the same subscription the main page uses, matching stream chunks by the message id seen at stream start. Trial and beginner pages do not have it, and answers given through peer consultation do not appear. Checked with a scripted LLM in the built-in browser pane, which opens the page in its own tab rather than as a popup. → [UI Components §1.8](ui/components.md#18-focus-window-appuifocuspagepy-v22-adr-057) · [ADR-057](../lectures/05-adr/ADR-057-focus-window-for-chosen-agents.md) · `tests/test_focus_filter.py`

## v2.1

Closed-network, multi-model operation: check a model before it joins a debate, count what the context savers cost, score the bench, and handle several connections.

**Several models on several servers: a limit per connection, an ordered fallback, and one-click advice.** `max_concurrency` on an agent (or on `llm`, inherited) limits concurrent requests on that agent's connection, so a model on one GPU takes one request at a time while a larger server next to it is not held back; `app.llm_concurrency` remains the server-wide limit. Requests on the same model, address and key share one first-come line, each judged by its own agent's limit. `llm.fallback.order` lists where a failed connection falls back to, in order: agent keys (that agent's connection) or `"llm"`. The chain moves on only when a candidate failed on its connection before producing anything, announces every switch, skips a recently failed candidate, and always tries the last one; without `order` nothing changes, and a connection that is not listed is never used. In the conformance check, a suggestion that names a setting now has an `적용` button on a page opened on the server PC: it lowers `max_context_window` or raises `max_tokens` for the agents on that connection that need it, removes the image modality, or switches the global `tool_loading.enabled`, and says what it changed. The check still changes nothing by itself. The user manual gains a procedure for placing models in roles: check, fix, compare with a bench matrix, then set limits and fallback. Checked with unit tests and a fake server behind the real page; a deployment with two or more real generative connections has not been run, since the development PC has one. → [LLM Integration §4.1, §8, §9](agents/llm-integration.md#9-one-line-per-connection-max_concurrency-adr-056) · [ADR-056](../lectures/05-adr/ADR-056-per-connection-limits-fallback-chain-and-applying-advice.md) · `tests/test_llm_gate.py` · `tests/test_llm_fallback.py`

**The bench can say which variant did the job, and whether a change made things worse.** A scenario may now carry `checks` and a `rubric`. Checks are deterministic and run on each variant's own workspace and conclusion: a file exists, a file or the conclusion contains a text or matches a pattern, a command exits as expected (so the script a model wrote is actually run), the ledger has no more than N open issues. A rubric names an agent from `conf.json` as judge and asks it for one step of a scale per criterion; a judge on a decision LLM answers `score` questions in one request, any other judge returns one line of JSON. The judge sees the request and the conclusion and nothing about the variant, and a score it did not give is never made up: the variant says `판정 실패` instead. `matrix` turns one variant into one per combination of models per agent, for trying a closed network's models in each role, and `graph` runs a graph debate on a graph saved from the editor. `python -m app.services.bench diff old new` compares two runs by variant and exits 1 when a variant stopped completing, passes fewer checks, or lost 0.15 or more of its score; it reads the two files only. A score is a model's opinion: in two real runs the generative judge gave 0.50 both times while the decision-model judge gave the same conclusions 0.50 and 0.75, with different steps per criterion, so compare runs judged by the same judge. A `models` key that is not an agent is now refused instead of ignored. → [Bench §1.1, §3.1](operations/bench.md#11-checks-and-a-rubric) · [ADR-055](../lectures/05-adr/ADR-055-bench-checks-and-judged-rubric.md) · `tests/test_bench.py`

**The real-model tests can travel to a closed network, and what the context savers cost is now counted.** `python package_source.py --with-acceptance` adds `real_llm_tests/` to the source package (left out by default). Unpacked into an installation, `pytest real_llm_tests -m acceptance` runs four files against that installation's own models: connectivity, the conformance check, one two-round debate, and the tool scenarios. The harness no longer assumes DeepSeek: checks and notes name the model in use, the Claude-only cache assertions are skipped on other routes and the other way round, `MADO_REAL_LLM_MODEL` swaps the global model on the same connection, and standard agents missing from an operator's `conf.json` are filled into the test copy from `conf.example.json` and reported. Separately, every speech and turn now records four counts with its tokens: calls of `tools__load_tools`, definitions loaded, file reads compacted, and reads repeated after compaction. These were the two costs the notes for lazy tool schemas and read compaction said had not been measured. One real run (2026-11-11, `deepseek-v4-flash`, an agent holding filesystem, sandbox and git, two turns): one `tools__load_tools` call loaded two definitions in 19 LLM calls, and the second turn loaded nothing again. One run is not a trend, and models differ. One real run (2026-11-11, `deepseek-v4-flash`, a 24,000-token window, eight files of about 11,600 characters read in order): nine results were compacted and three reads repeated a compacted one, out of 11 reads. The window was small on purpose and one run is not a trend. The usage dialog shows them on one line and names tools that three or more conversations loaded as candidates for `core_tools`; the bench report has a `도구 컨텍스트` column. Records without such events are unchanged and old records read as zero. → [LLM Integration §5.4–§6](agents/llm-integration.md#6-usage-metering-v15) · [Air-gap Packaging §4](operations/airgap-packaging.md#carrying-the-acceptance-tests---with-acceptance) · `tests/test_llm_usage.py` · `tests/test_source_package.py`

**A new model can be checked before its first debate.** `python -m app.services.modelcheck`, or the `적합성 점검` button on a row of the `모델 연결 상태` dialog, sends eight short requests to a connection and reports, one line each: does it answer, does reasoning arrive apart from the answer, does it stream, does a cut answer say `length`, are consecutive `user` turns accepted, do tool calls arrive as `tool_calls` or leak into the text, is a tool result followed by `tool_choice="none"` accepted, does the model load a tool from the catalog, does it read an image, and is the server's context window at least the configured one. A decision LLM gets one request for its three answer shapes. Every one of these was first met as a failure in the middle of a debate; on a closed network they can now be seen on the day the model arrives. Results are advice: a line may name the setting to change (`max_context_window`, `max_tokens`, `tool_loading.enabled`, the image modality) or the server option to look at, and nothing at run time depends on them. No model judges the result. The record in `data/modelcheck/` holds states and sizes, not text. One request per check, so a fault that shows one time in ten can pass, and the window is whatever the server reports. Checked on `deepseek-v4-flash` (10 of 10 in 8 requests) and `jev-1.13.0` (4 of 4 in one). → [LLM Integration §8](agents/llm-integration.md#8-checking-a-model-before-it-joins-a-debate-adr-054) · [ADR-054](../lectures/05-adr/ADR-054-model-conformance-check.md) · `tests/test_model_check.py`

## v2.0

**Other agents now see what a speaker's tools returned and which attachments it received.** Until now the next speakers, the decision ledger and the conclusion got only a speech's text. In a real `deepseek-v4-flash` run, Architect correctly quoted a tool result and the text inside an attached image, Critic dismissed both as hallucinations ("no raw trace", "the user message says the content was not attached"), and the conclusion read "lookup failed" / "not received". Each speech now records what the app saw: up to 8 tool calls with arguments, status and the first 200 characters of output, and the attachments the model actually accepted, together with the notice not to re-read them. When the speech is handed to someone else it ends with an `[앱 기록]` block. A speaker does not get its own, a speech already answered gets a short form, a `[앱 기록]` written in the text is neutralized, and outside-source output stays wrapped. The planning roster now names the tools inside each MCP server, e.g. `probe(lookup_code)`, and the input formats an expert receives directly, and the `[@참조]` block says that such experts get the content separately. Rerunning the same two prompts on DeepSeek, Critic accepted both readings as matching the app record and the conclusions adopted them. Speeches recorded before this change have no block. → [Conversation Memory §2.4.0](orchestration/context-memory.md#240-what-the-app-saw-the-앱-기록-block) · `tests/test_observed.py`

**DeepSeek agents now see attached images.** LiteLLM 1.98, which the requirements allowed until now, joined every DeepSeek message into its text, so an attached image vanished without an error: no rejection notice, and the send toast still said the content went straight to the agent. `requirements.txt` now asks for LiteLLM `>=1.105.1,<1.106`, which forwards images to DeepSeek vision models. 1.106 and later stay out because their tool calls need mcp 2.3. A fresh install also gets greenlet again (`sqlalchemy[asyncio]`), which SQLAlchemy 2.1 no longer brings along, and the offline packager now checks for it. Checked with the full test suite and a real `deepseek-v4-flash` turn that read the image and called an MCP tool. An existing bundle keeps LiteLLM 1.98 until it is rebuilt. → [Multimodal Input §1](agents/multimodal-input.md#1-formats)

**The tech-stack badges moved from the expert header into the about dialog.** `FastAPI + NiceGUI`, `MCP Host` and `LiteLLM Multi-Model` now sit in a `Tech Stack` row of the ⓘ dialog, between `Version` and `License`, so the header keeps only controls and the version badge ([app/ui/expert/chrome.py](file:///d:/MultiAgentDebateOrchestration/app/ui/expert/chrome.py)).

**Speeches have numbers, and agents cite them.** Every agent and orchestrator speech gets a number that is fixed for the conversation, shown as an `S14` chip on its card and in the transcript header the agents read (`[System Architect (…) · S14]:`). Agents are asked to point at another speech as `[S14]` and at a ledger issue as `[I-3]`; on the expert page those become links that open the right round group and go to the card, or highlight the issue in the ledger strip, and a number the conversation does not have says so. Code, math and links the model wrote itself stay as they are. Parallel rounds number in assignment order, retried speeches keep their number, a speech resumed from a draft keeps the number it reserved, and the prompt cache holds because the number lives on the message. Continuing in a new conversation drops `[S…]` from the carried ledger, since numbering starts over. The Markdown export puts the number in each speech header. Old speeches have no number. → [Conversation Memory §2.4.1](orchestration/context-memory.md#241-speech-numbers-and-citations-adr-052) · [UI Components §1.3.15](ui/components.md#1315-citation-links-expert-page) · [ADR-052](../lectures/05-adr/ADR-052-round-groups-and-citation-labels.md) · `tests/test_speech_citations.py`

**The expert feed groups each turn's cards by round.** A round's speeches, notes and sub-debate sit in one collapsible group whose header reads `Round 2 · 발언 3 · 결정 +1 · 닫힘 I-3 · 새 I-5 · 도구 4회` (graph turns: `Step N`); the last round's change includes the final synthesis. The request and the conclusion stay outside the groups. While you follow a running turn, the previous round folds when the next one starts, but not if you scrolled up, opened that group yourself, or a card in it is still streaming. A reloaded conversation shows finished turns folded and a running turn's last round open. Search results, retries and the ledger strip's round chips open the right group and scroll to it. Text in a folded group is not found by the browser's Ctrl+F; the app's search opens it. Trial and beginner pages keep the flat timeline. → [UI Components §1.3.14](ui/components.md#1314-round-groups-expert-page) · `tests/test_feed_components.py`

**The decision ledger now has a one-line summary above the feed.** On the expert page, under the status bar, a strip reads `결정 5 · 기각 2 · 미해결 2`, the open issues as `I-3` chips, and the latest turn's trend of open issues, e.g. `추이 3 → R1 3 → R2 2 → 합성 0 ✓`. It stays one line and does not scroll away; when the feed is narrowed it drops the trend first, which is still in the counts' tooltip. While the conclusion is written a dimmed `합성 …` waits for the closing value, and a turn that converged early says `수렴(R2)`. Clicking a chip or the counts unfolds the roster and its ledger panel and scrolls to the ledger. A page opened or reloaded mid-turn shows the rounds so far. Conversations from before the revision history show counts only. Trial and beginner pages are unchanged. → [UI Components §1.3.13](ui/components.md#1313-decision-ledger-strip-expert-page) · `tests/test_feed_components.py`

**Open issues in the decision ledger keep one number for the whole conversation, and every ledger change is saved.** Items under `미해결 쟁점` now read `- [I-3] …`. MADO assigns the number, not the model: a tag that was already handed out stays, an issue written again without its tag gets its number back by matching the text (closed issues too), and only an issue never seen before gets a new number, so a duplicated or made-up tag is corrected. The ledger prompt lists up to five recently closed issues so a reopened one can take its old number back. Numbers are never reused, across turns and after a resume too. Each update is saved right away to a new `ledger_revisions` table (round, graph step, sub-debate, synthesis, resume, speech retry, direct edit), and `ledger_updated` now carries that revision; a failed save shows a `persist_failed` notice and the debate goes on. Sub-debates name the issue by number (`"issue_id": "I-3"`, `[서브 토론 결론 · I-3 · …]`), the stagnation observer signs a repeated patch with the number, so rewording no longer hides it, and the direct editor shows each number as a fixed chip and numbers new issues on save. The clip note at the end of an overlong ledger is no longer counted as an open issue. Old conversations have no revisions and are not backfilled; a reworded reopened issue gets a new number unless the model restores the tag. The screen does not show the history yet. → [Conversation Memory §2.2.2](orchestration/context-memory.md#222-fixed-issue-numbers-and-the-revision-history-adr-051) · [Database Schema §2.6.1](architecture/database-schema.md#261-ledger_revisions-table-ledgerrevisionmodel) · [ADR-051](../lectures/05-adr/ADR-051-fixed-issue-ids-and-ledger-revisions.md) · `tests/test_ledger_history.py`

**One runaway sandbox cell no longer takes the PC down with it.** With `SANDBOX_ISOLATION=limits` (sandbox v0.10.0, off by default, no administrator rights), the OS holds each kernel to a memory ceiling (`SANDBOX_KERNEL_MEMORY_LIMIT`, 25% of RAM by default) and a lower CPU priority. On Windows it also caps the kernel's processes and ends its child processes when the kernel restarts or the app is killed. A cell over the ceiling gets `MemoryError` and keeps the kernel's variables. A kernel that dies mid-cell is now reported within a second instead of after the time limit, and turn recovery reads it as lost variables. The ceiling is per kernel, so plan it with `SANDBOX_MAX_NAMESPACES`. Files and network are not confined. On Windows and on Linux (WSL2) the limits were checked to hold after a restart, and the kernel and its children were checked to end when their owner process was killed. → [Bundled Servers §2.4](mcp/bundled-servers.md#24-python-code-execution-sandbox-sandbox) · [Tool Security §10](mcp/tool-security.md#10-not-in-this-release) · sandbox ADR-023

**You can now see which agent or round used the tokens and the time.** Conclusion cards carry a collapsible `이 턴의 토큰·시간` panel, and the bottom of the sidebar has `이 대화의 토큰·시간` for the open conversation, including turns that never reached a conclusion. Each shows stacked token bars (input, cache, output, reasoning) and time bars, by agent or by round, or by turn when the conversation has several, with a line naming the slowest and the largest. Agent bars split time into LLM and `도구·대기`, the rest of the speech: tool runs, waiting for a slot, waiting for approval. Round bars show elapsed time only, because parallel speeches overlap and their LLM time can add up to more than the round took. `open_in_full` opens a larger view with a range selector and a table of exact values. Retried speeches count, and calls outside speeches appear as `보조 호출`, so the rows add up to the turn total. Speeches resumed after a restart now record `llm_meta.resumed_at`, so the hours the server was down do not read as a bottleneck; older resumed speeches still include them. Open panels follow a running turn. There are no prices, and `도구·대기` does not separate tools from approvals. Checked in the browser with a scripted LLM, not a real provider. → [UI Components §1.3.12](ui/components.md#1312-token-and-time-charts-adr-048) · [ADR-048](../lectures/05-adr/ADR-048-token-and-time-mini-charts.md) · `tests/test_usage_report.py`

**A speech that read outside content now asks before it deletes, runs code or goes online.** Results from `fetch`, `kb__search`, remote servers, open-world tools, tools of unknown risk and code the scan saw using the network reach the model inside `<untrusted_content>`, with a note to treat them as material and not as instructions; the content cannot close the wrapper. Tool cards and the DB keep the original. From then on, that speech's delete, code execution and network calls ask in `default` and `review`, even when an allow rule or a conversation grant covers them, because an injected page can send data to an allowed host too. Such a card offers no remembered allow, and a turn with nobody to ask refuses the call, so an unattended turn that reads outside content can no longer run code in that speech. `deny` rules and `read_only` still refuse and `auto` still does not ask. The mark survives context trimming and resuming, and it passes both ways through peer consultation. It does **not** pass to the next speech: text a tainted speech wrote still reaches the next speakers unmarked, and they can act on it. `tool_security.untrusted_sources` adds local tools to the list. Drafts from before this change restart their speech. → [Tool Security §6-b](mcp/tool-security.md#6-b-outside-content-and-tainted-speeches) · [ADR-047](../lectures/05-adr/ADR-047-taint-speeches-that-read-outside-content.md) · `tests/test_tool_taint.py`

**A resumed turn now knows what reached the disk, and can bring kernel variables back.** When a write tool is cut off by a restart, MADO compares the file with the SHA-256 it saved just before the call and tells the model whether the write was applied, not applied or needs a look, instead of "result unknown". So a resumed speech no longer has to guess, and an append is not repeated by mistake. This covers `write_file`, `write_workspace_file`, `append_workspace_file` and `edit_file` on local servers inside the workspace; other calls stay unknown. Speeches resumed after a restart are also told that kernel variables are gone. When the turn ran code, the violet bar adds `셀 재실행 후 이어서`: it empties the kernel, runs this turn's finished cells again through the current tool gate, stops at the first failure, and then puts back any workspace file the replay changed. Nothing is re-run unless you press it, and it refuses to run when no snapshot can be taken or another turn shares the workspace. The result is an approximation: random or time-based values can differ, earlier turns' variables are not rebuilt, and network calls cannot be undone. Drafts from before this change restart their speech. Checked against the real sandbox by killing the process right after an append. → [Interrupted Turns §5.1–5.2](orchestration/turn-recovery.md#51-checking-the-write-that-was-cut) · [ADR-046](../lectures/05-adr/ADR-046-check-cut-writes-and-replay-kernels.md) · `tests/test_turn_restore.py`

**Agents with similar keys no longer share a sandbox kernel.** The sandbox cuts a namespace at 40 characters and a conversation id takes 36, so only the first three characters of the agent key survived: `critic` and `critic2` could read each other's variables, and agents with Korean keys all landed in one kernel. MADO now sends a shortened name that fits when the full one would not, so `active_namespace` looks different in long conversations. Kernels are not saved, so nothing is lost, and knowledge graphs keep their names. Checked against the real sandbox, where `critic2` now gets a `NameError`. → [Bundled Servers](mcp/bundled-servers.md#what-is-shared-and-how-far) · `tests/test_mcp.py`

**Claude requests now use the prompt cache.** On Anthropic, Bedrock, Vertex and Azure connections, MADO marks the tool definitions, system prompt, goal message, the agent's last own speech and the end of the tool loop with `cache_control`, so repeated parts of a request are read from the cache. In a simulation, input cost dropped by 28 % for three-round debates without tools and by 60 to 71 % with tool loops, while a one-round debate without tools costs specialists about 7 % more. `prompt_cache` (`"5m"`, `"1h"`, `"off"`) sets the lifetime or turns it off. The speech tooltip now shows `캐시 쓰기` next to `캐시`. See [LLM Integration §7](agents/llm-integration.md#7-claude-prompt-cache-markers-adr-045).

**A full runtime pool now queues turns instead of refusing them, and old checkpoints get cleaned up.** When `MCP_MAX_RUNTIMES` different folders are busy, the next turn waits in line for up to `MCP_RUNTIME_WAIT` (15 minutes) and shows its position; only then does `RuntimeCapacityError` appear. Stopping a queued turn cancels it, and the request goes back in the input box because nothing was recorded. Once the head of the line has waited `MCP_RUNTIME_YIELD_AFTER` (60 seconds), a running turn gives up its slot just before its next round and rejoins the line, so folders take turns instead of waiting for a whole debate. The yielding turn's servers restart: **sandbox variables are lost**, while files and knowledge graphs survive; set the variable to `0` to turn this off. A folder that rests for `MCP_RUNTIME_IDLE_TTL` now drops the checkpoints of turns past both 200 turns and 30 days (`CHECKPOINT_KEEP_TURNS`, `CHECKPOINT_KEEP_DAYS`) and runs `git gc --auto`. Those old turns lose their file chip and revert, and a fork from one copies the current folder and says so. Disk space comes back only when git's own limits and grace period allow. A turn waiting on plan or tool approval still holds its slot. → [Runtime Isolation §3](mcp/runtime-isolation.md#capacity) · [Workspace Checkpoints §4](orchestration/workspace-checkpoints.md#4-retention-and-compaction-adr-044) · [ADR-044](../lectures/05-adr/ADR-044-runtime-queue-and-checkpoint-retention.md) · `tests/test_mcp_runtime_pool.py` · `tests/test_workspace_checkpoint.py`

**Code changes can be compared side by side, by round and by turn.** The turn changes dialog now shows each file in `통합` or `좌우` view, with line numbers, line colors and the changed words marked. A `구간` selector switches between the whole turn and one round, using a workspace snapshot now taken at each round or graph step; turns from before this change show the whole turn only, and `이 턴 되돌리기` still applies to the whole turn. Code tabs in the artifact viewer get `변경점`, which compares the code with earlier code from this conversation. Code has no link to its earlier versions, so the closest match by shared words is only a suggestion: every candidate is listed with its turn, round, speaker and similarity, and under 20% similar a note warns it may be different code. Syntax colors, reports and diagrams are not included. This also fixes a checkpoint bug: a same-size edit in the second the index was written could be recorded as no change, and so was left out of a revert (4 of 6 tries before, 0 of 6 after). → [UI Components §1.4.1](ui/components.md#141-code-diff-viewer-adr-043) · [Workspace Checkpoints §1.1](orchestration/workspace-checkpoints.md#11-round-boundaries-adr-043) · [ADR-043](../lectures/05-adr/ADR-043-code-diff-viewer.md) · `tests/test_code_diff.py`

**Debate strategies and host tools can be added without changing app code.** A file in `strategies/` or `host_tools/`, or a package's `mado.strategies` / `mado.host_tools` entry point, is read at startup and appears in the strategy selector, the tool dialog, the headless API and `app.services.bench`. `skills`, `peers`, `ask` and `tools` now go through one registry, in the same order as before, so the prompt cache holds. Plugins run with the app's privileges: their folders are hard-protected from tools, a folder inside the default workspace is refused, and a host tool plugin goes through the tool gate, where one that declares no risk counts as unknown and asks. A broken plugin never stops the app; the reason is in the log, `GET /api/plugins` and an icon next to the strategy selector. A strategy that fails mid-debate falls back to priority order and says so in the timeline. A change needs a restart. Argument-level rules do not see inside a plugin. Examples to copy are in `docs/examples/plugins/`, and both packages carry them. → [Plugin manual (Korean)](../docs/user_manual/03-core/11-plugins.md) · [Host Tools and Plugins](agents/host-tools.md) · [Debate Strategies §3](orchestration/debate-strategies.md#3-adding-a-custom-debate-strategy) · [ADR-042](../lectures/05-adr/ADR-042-plugins.md) · `tests/test_plugins.py` · `tests/test_host_tools.py`

**PostgreSQL now works, not just connects.** `db_url` could point at PostgreSQL before, but search used a SQLite-only table, later columns never arrived, and deleting a conversation failed on foreign keys. Search now has one backend per database with the same rule: `ILIKE` is found through a `pg_trgm` GIN index or by walking recent speeches, and a `tsvector` GIN index answers with word starts, and says so, when that runs past its time limit. On 300,000 speeches the slowest search measured took about 4 seconds; only rare two-character words lost results. String lengths are no longer enforced (SQLite never did), NUL characters are stripped, and foreign keys to a conversation cascade. A debate also stops holding a database connection while it waits on an LLM, on either database. The whole test suite was run against PostgreSQL 16.9. Existing SQLite data is not moved, and running several processes is still not supported: the database side is ready, the turn runner and live updates are not. → [Database Schema](architecture/database-schema.md#running-on-postgresql-adr-041) · [ADR-041](../lectures/05-adr/ADR-041-postgresql-compatibility.md) · `tests/test_postgres.py`

**Stale large file reads stop filling the context window.** Once a speech has used half of its context budget, file reads at least 3 tool rounds old and at least 8,000 characters long become a stub with the path, a few lines and how to read the file again. This happens before the app asks to widen the window or drops anything, and over budget only the latest round stays. Tool cards and the DB keep the original, and command output and web search are left alone. Nothing changes while there is room, so the prompt cache holds. Reading 10 large files through the real filesystem server on a 128k window takes input from 715,638 to 416,907 tokens across the speech, with a scripted LLM; how often real models read again has not been measured. `tool_output_compaction` sets the thresholds or turns it off. → [LLM Integration §5.5](agents/llm-integration.md#55-compacting-stale-file-reads-adr-040) · [ADR-040](../lectures/05-adr/ADR-040-compact-stale-file-reads.md) · `tests/test_tool_compaction.py`

**Requests carry fewer tool definitions.** Agents see rarely used MCP tools as one line each in `tools__load_tools` and load a definition when they need it, the way skills already work. Filesystem, memory and git drop from 5,292 to 2,175 tokens per request, measured against the real servers. Tools the standing rules name, `tool_loading.core_tools` and servers with 3 or fewer tools are always sent, and an agent whose catalog would save under 1,000 tokens is left as it was. A loaded tool stays for that agent in that conversation. Calling a listed tool directly also works, through the tool gate as usual. The first use of a listed tool costs one more round; `tool_loading.enabled: false` turns all of this off. Drafts from before this change restart their speech. → [LLM Integration §5.4](agents/llm-integration.md#54-sending-only-the-tool-definitions-that-get-used-adr-039) · [ADR-039](../lectures/05-adr/ADR-039-lazy-tool-schemas.md) · `tests/test_tool_loading.py`

**The decision ledger can be edited directly.** When no debate is running, the roster's `결정 장부` panel opens one input per item through `직접 고치기`: fix a wrong decision, add or remove an item, or uncheck an open issue to close it. The next speech reads the new ledger, with no LLM call. A note in the timeline lists what changed, and it is pinned with the user record, so later ledger updates cannot quietly undo the edit and a later chat message can still overrule it. The editor locks during a run, and a save from a stale screen is refused. A fork at that turn and a retry in the next turn start from the edit. → [Conversation Memory §4.1](orchestration/context-memory.md#41-editing-it-directly) · [ADR-038](../lectures/05-adr/ADR-038-edit-the-ledger-directly.md) · `tests/test_ledger_edit.py`

**A new conversation names itself once.** It takes the first sentence of the orchestrator's first official speech as its title, skipping thought, headings and labels, before the plan card and its notification appear. From then on the title is the person's: a rename always wins, and the next turn does not rewrite it. Rejecting the plan puts the placeholder back, and conversations that already had a turn keep their names. → [UI Components §1.1](ui/components.md#11-session-sidebar-appuicomponentssidebarpy) · `tests/test_session_title.py`

**A waiting card reaches you in another tab or conversation.** The tab title reads `(1) 승인 대기 — MADO` while any plan approval, tool approval, agent question or limit note waits, in any conversation, and each waiting conversation gets an amber `승인 대기 N` badge in the sidebar. A bell in the header turns on desktop notifications: they fire when the tab is not being looked at, open the conversation when clicked, close when the request is answered or expires, and carry no tool arguments or question text. Browsers allow them only on HTTPS or localhost, so a remote screen on plain HTTP has the title and badge, and the bell says so. A visitor's turn does not ring the owner's screen; trial and beginner pages show the title for their own conversation. → [UI Components §1.3.11](ui/components.md#1311-telling-people-who-are-looking-elsewhere-adr-037) · [ADR-037](../lectures/05-adr/ADR-037-tell-people-looking-elsewhere.md) · `tests/test_attention.py`

**One speech can be run again, and one sentence can get a comment.** A finished specialist card gets a replay button: pick another model from this conversation or add an instruction, and only that speech is rewritten in place from the record before it. Later speeches and the conclusion do not re-run; a note at the end of the conversation says so and the decision ledger is corrected. Past versions stay on the card and can be restored; a failed attempt never replaces the speech. Dragging over text in an agent's card offers a comment that reaches only that agent's next speech, this turn or a later one. → [Retrying One Speech and Inline Comments](orchestration/speech-revisions.md) · [ADR-036](../lectures/05-adr/ADR-036-retry-one-speech-and-inline-comments.md) · `tests/test_speech_retry.py` · `tests/test_speech_comments.py` · `tests/test_speech_cards.py`

**Global tool rules and blocked calls can be managed on screen.** A `전역 규칙·감사` button next to the roster's
`대화 규칙 N` opens a window with two tabs. `전역 규칙` lists `tool_security.deny`, `ask` and `allow`: on the server PC each
rule can be added, edited in place or deleted, and everyone else reads them. Changes apply to every conversation and to a
running debate from its next tool call. Each one re-reads `conf.json` and touches one line, so a rule a card just added is
not overwritten, and removing one built-in deny rule keeps the others; a button restores any that are missing. `보안 감사`
gathers the calls blocked by rules, modes and hard protections across conversations, without counting a fork's copies
twice, and opens the conversation behind any row. Rows live in `tool_calls`, so deleting a conversation removes them too.
→ [Tool Security §7.2, §8](mcp/tool-security.md#72-the-global-rules) · `tests/test_tool_security_panel.py`

**Agents can receive file content, not just paths.** Each agent card gets a **모달 N** button below 도구 and 스킬, with
이미지 · 음성 · 동영상 · 문서 boxes (`allowed_modalities`). A file @mentioned in the input bar goes to the model as base64
for the agents with that format checked, in their speeches of that turn; text documents go as text because many
providers refuse them as base64. With every box empty the request is exactly as before: text and file paths. Content
is read only when the request is sent, so drafts, tool records and the database hold paths. If a model refuses, the
speech continues without the content and says so at the top. MCP tools benefit too: `ImageContent`, `AudioContent` and
blob resources no longer become base64 text. They follow the same boxes, and the sandbox returns new charts as images
when the host asks (`SANDBOX_INLINE_IMAGES`; MADO does).
→ [Multimodal Input](agents/multimodal-input.md) · [ADR-035](../lectures/05-adr/ADR-035-agent-input-modalities.md) · `tests/test_modalities.py`

**The orchestrator can draw the turn's graph, and two specialists can settle one issue on the side.** A sixth
strategy, 적응형 그래프 토론 (`adaptive_graph`), has the orchestrator draw an execution graph after the plan is approved and
freeze it for the turn: same schema, same validation, same scheduler and resume as a hand-drawn graph, with the checked
specialists as participants. A graph picked on the conversation is the base it adapts; the file is not changed. Visit
caps stay within 최대 라운드, and a drawing has at most 12 nodes and 40 worst-case calls. A wrong answer is corrected
once with what was wrong; after that it falls back to the base graph or the card order and says so in the feed.
Separately, the new **쟁점은 따로 토론** switch (`sessions.sub_debates`, off by default, any strategy): when the ledger
has an open issue at a round or graph-step boundary, the orchestrator may put two specialists on it and write a
conclusion. The box right of the switch sets its maximum rounds (`sessions.sub_debate_rounds`, 1–5, default 2), separate
from the main 최대 라운드. Only the conclusion joins the debate; the exchange stays in the feed and the saved document.
At most two per turn, and the turn resumes inside one without asking again. With the switch off, the other five
strategies send exactly the same prompts as before (compared side by side against the previous code).
→ [Debate Strategies §2.6, §2-b](orchestration/debate-strategies.md) · `tests/test_adaptive_graph.py` · `tests/test_sub_debate.py`

**Agents can search an AnythingLLM document base.** A new MCP server owned by this repository,
`mcp_servers/anythingllm_kb/server.py`, is declared in `conf.example.json` as `kb` (switched off). It calls
only AnythingLLM's `vector-search` and workspace list routes and gives the agent numbered source chunks —
title, source, score and text — through `kb__search` and `kb__list_workspaces`; the answer is still written
by the agent's own model, so sources stay visible and tokens stay in MADO's metering. Both tools are
annotated read-only and closed-world, so the tool gate grades them `read` and they run without an approval
card in every mode, unattended turns included. A missing or rejected key, an unreachable AnythingLLM, an
unknown workspace or an empty query comes back as a tool error, never as results. Settings are
`ANYTHINGLLM_*` variables passed in the server's `env` (the key must be named there — MCP servers do not
inherit secrets). Verified against a fake AnythingLLM over stdio, through the gate and through the real
tool loop (`tests/test_anythingllm_kb.py`). Getting documents into AnythingLLM — DRM-protected files in
particular — is not part of this release.
→ [Bundled Servers §2.5](mcp/bundled-servers.md) · [Environment Variables §3.4](configuration/environment-variables.md)

**Assembling a streamed answer no longer freezes the server.** After a speech's stream ends, LiteLLM's
`stream_chunk_builder` turns the chunks into one response. It is synchronous and ran on the event loop, so
until it returned every other speech's stream, every other conversation and every page stood still (the
stall in the diagnostics example). It now runs in a worker thread. The speech waits as before and it is not
faster (GIL); the rest of the server keeps moving. A stop during assembly takes effect at once.
→ [LLM Integration §2](agents/llm-integration.md) · `tests/test_llm_offload.py`

**Long Markdown is drawn off the event loop, and what could be fixed was fixed instead.** `MathMarkdown` of 20,000
characters or more is now drawn by one dedicated worker thread, newest content only, so a long report streaming at
four redraws a second no longer takes the loop: with ten streams of 50,000 characters the worst loop delay went from
594 ms to 54 ms. Measuring first changed the plan. The Mermaid check (1.4 ms on a 25,000-character report) and the
HTML export (3 ms) stay where they are; StarUML conversion moved because it grows faster than the diagram. Most
render stalls on record were not long text at all: the first ```` ```mermaid ```` fence made Pygments import every
lexer plugin, IPython and jedi included, on the loop for over a second, so the plugins now load in a thread at
startup. Two quadratic loops are gone (a 200,000-character report full of formulas: 1.7–2.0 s → 0.33 s). `\(` and
`\[` are limited to 1,000 and 4,000 characters, because `re` holds the GIL while matching and 20,000 unclosed `\(`
stopped the server for 8 s even from a worker thread. Text Markdown cannot convert (2,000 `>` raise `RecursionError`)
is shown as it is.
→ [UI Components §1.3.7](ui/components.md) · [Diagnostics §1](operations/diagnostics.md) · [ADR-033](../lectures/05-adr/ADR-033-render-long-text-off-the-loop.md)

**The roster and the feed are made of components (no change on screen).** `AgentRosterControl` and `ChatFeed` were
one object spread over mixin files; each piece now takes what it needs through its constructor and can be read and
tested alone. The rules for changing `conf.json` and for locking moved to `RosterService`, which does not know
NiceGUI, and the agent draft and catalog moved below the screens, so the expert page no longer imports the beginner
pages. The two decisions against this from 2026-10-24 are reversed. A golden master of what the browser receives
was identical before and after.
→ [Module Boundaries §3.2](architecture/module-boundaries.md#32-components-not-mixins) · [ADR-032](../lectures/05-adr/ADR-032-compose-roster-and-feed.md)

**Agents change part of a file with `edit_file` instead of rewriting it.** The standing rule from v1.1.2 says how
to get a long file out (write the first part, append the rest) and nothing about an existing file, so changing a
few lines of a large file meant resending all of it, and the wait grew with the file. Agents that hold the
filesystem server's `edit_file` now get a second rule: send only what changes, rewrite only when most of the file
changes. A sandbox-only agent's prompt does not grow. Appending still goes to `append_workspace_file` when the agent
has it, because the reason v1.1.2 gave is still true: on server-filesystem 2026.8.31 `edit_file` changes the first
match only and an empty search text lands at the top of the file. The rule says so and tells the agent to quote
neighbouring lines, copy indentation exactly and check the diff, and `tests/test_edit_file_contract.py` holds those
statements against the real server. The tool gate and the binary write guard treat `edit_file` as before. Limits:
it has no line-number arguments, so places are named by context only, and it writes a CRLF file back as LF.
→ [LLM Integration §2.5](agents/llm-integration.md) · [Bundled Servers §2.1](mcp/bundled-servers.md)

## v1.5

**Tokens and LLM time are measured.** Every LLM call is timed and its reported usage (input, output,
cached input, reasoning) counted, per speech (`messages.llm_meta.usage`) and per turn (`turns.usage`,
including the ledger, summary and routing calls). Speech cards show `토큰 13.4k` with the details in the
tooltip, the end-of-turn status line and the export carry totals, and the sidebar tooltip shows a
conversation's total. The override point `_complete_unthrottled` is unchanged; replacements report calls
and time only. → [LLM Integration §6](agents/llm-integration.md)

**Debates end when they have converged.** After each round the engine already rewrites the decision
ledger; when two consecutive ledgers of the turn have no open issues and no new decisions, the remaining
rounds are skipped, the feed says so and the synthesis is told the debate concluded. On by default
(`합의되면 일찍 끝내기`); graph debates are unaffected. A turn token budget (`토큰 예산`) can end a debate
the same way. `is_consensus_reached` now requires the final ledger to have no open issues; the synthesis
JSON's `consensus_reached` is renamed `completed_cleanly`. → [Conversation Memory §2.6](orchestration/context-memory.md)

**A turn's file changes can be seen and reverted.** The host snapshots the workspace at the start and end
of every turn into `refs/mado/turns/…` without touching HEAD, branches or the index. The conclusion card's
file chip lists the changed files with diffs; `이 턴 되돌리기` restores them, refusing files changed again
since. → [Workspace Checkpoints](orchestration/workspace-checkpoints.md)

**Conversation search.** The sidebar searches titles and speeches — FTS5 trigram for terms of three
characters or more, `LIKE` for shorter ones — and opens the matching card. → [UI Components §1.1](ui/components.md)

**Debates without a page: REST and an MCP server.** `/api/sessions/...` creates conversations, starts and
stops turns, streams events (SSE) and returns results; `/mcp` offers the same as MCP tools, so Claude Code
or another agent can use MADO as a debate team. Such turns are unattended (no approval cards, `ask` tool
verdicts not run). Remote callers send the owner token as `Authorization: Bearer`. → [Headless API](operations/headless-api.md)

**Specialists can ask the person.** With `에이전트 질문 받기` on, a specialist may ask a short question
mid-speech (`ask__ask_user`, three per turn); a violet card waits five minutes, and the answer is shared
with later speakers as the person's words. `ask` is now a reserved MCP server name. → [Ask the User](agents/ask-user.md)

**Fork a conversation at a turn, and compare.** The conclusion card's fork button copies the
conversation up to that turn — with the memory and workspace as they were then — into a new, unlocked
conversation to replay with another strategy or model. `/compare` shows two conversations side by side
with 👍/👎 per conclusion. The continue button is now `»` and its conversations end in `(이어서)`; forks end
in `(갈래)`. → [Session Handoff §7](orchestration/session-handoff.md) · [UI Components §1.7](ui/components.md)

**MADO Bench.** `python -m app.services.bench run bench/<scenario>.json` runs one request through several variants
(strategy, rounds, participants, models) and writes a comparison table with tokens, time, early end, open
issues, tool problems, files changed and ratings. `--dry-run` checks the pipeline without an LLM. Two
example scenarios ship in `bench/`. → [Bench](operations/bench.md)

**Skills from a debate.** The conclusion card's skill button drafts a `SKILL.md` from the turn's request,
conclusion and ledger; after editing it is saved as a new skill, switched off. → [Skills §10](agents/skills.md)

## v1.4.1

**An MCP server that cannot start no longer fakes its tools.** When a server failed to start, the client used to
register stand-in `read_file` / `write_file` / `search` tools whose calls returned invented successes
(`[Simulated File Write …] (Successfully wrote N bytes)`); the same happened when a dropped session could not
reconnect. Agents believed they had written files that did not exist. Now such a server offers no tools, and a
call to a server that cannot be reached returns an error observation saying nothing was run.
→ [Resilience & Errors §3](mcp/error-handling-resilience.md)

**PairSlide integration removed.** PairSlide is discontinued. The `slide_*` / `sheet_write_table` tool names, the
presentation guidance in the system prompt, the alternative-tool hints in refusals, the policy entries for
`slide_*`, the beginner-page label for `pair_slide` and the `.pairslide` workspace exclusion are gone. The guard
that refuses writing a binary document (`.pptx`, `.xlsx`, `.docx`, `.pdf`, …) with a text-writing tool stays — it
prevents broken files and false "created" reports on its own — and now always tells the model to write Markdown
(CSV for spreadsheets) and say that the requested format could not be produced. A `conf.json` that still declares
a `pair_slide` server or `slide_writer` agent keeps loading; nothing special is done for them.

**Line breaks in chat cards are kept.** A user message split with Shift+Enter was shown on one line, and an
orchestrator plan's `**1. Name**` followed directly by `- instruction` showed the instruction glued to the
title instead of as a list. The stored text was always intact; the cards rendered single line breaks as
spaces. Speech cards and the plan approval card now render with `break-on-newline` and `cuddled-lists`, and so
do the trial and beginner pages (the request bubble, the agent builder conversation, the agreed / open boxes,
plans, steps and results).
→ [UI Components §1.3](ui/components.md) · [Beginner Pages §4](ui/beginner-pages.md)

**The trial console shows a visitor's first and last login, and the last one is now right.** The login cookie
lasts seven days, so a returning visitor goes straight in without the PIN — and `last_login_at` was written
only when the PIN was typed, so for anyone who kept coming back "마지막 로그인" stayed near their first login.
Entering the trial pages with the saved login now counts as a login too (written at most once a minute).
The operator console shows `최초 로그인 시간` (the registration, which only a first login creates) and
`마지막 로그인 시간`.

**The trial login is pinned against SQL injection.** It already sent the visitor's name only as a bound
parameter, kept the PIN out of SQL, and looked the cookie id up as a primary key; tests now try injection
strings in the name, the PIN, a signed cookie and the login form. The only SQL built from strings in the app —
the schema backfill — checks its table and column names before running, and a test fails if string-built SQL
appears anywhere else. → [Database Schema §3](architecture/database-schema.md)

**An open card has copy and collapse buttons at its end too.** They used to be only at the top, so finishing a
long speech meant scrolling back up to collapse or copy it. Collapsing from the end brings the card's head back
into view. While any card is open, the status bar also offers `카드 모두 접기` (collapse all) next to
`맨 아래로`. → [UI Components §1.3](ui/components.md)

**The code base was reorganized for maintenance; behaviour is unchanged.** The plan and its progress are in
`docs/refactoring-plan.md`.
- The engine (3,033 → about 500 lines) only assembles and owns a turn's life. Recording, speeches, conversation
  memory and turn setup are services sharing one `EngineContext`; the phase executors no longer call back into
  the engine, and the debate phase is split into rounds, parallel dispatch and graph debates.
- `app/agents/llm/caller.py` (3,064 → under 1,000 lines) keeps `LLMCaller`; request building, answer recovery, tool-call
  handling, context fitting, limit notices and reasoning traces moved to sibling modules. The model connection
  classification moved to `connection.py`, which removed an import cycle between the caller, the fallback and
  the status dialog.
- `app/config.py` became the `app/config/` package (`env`, `paths`, `schema`, `loader`, `editors`); the tool rule
  grammar moved to `app/common/tool_rules.py`.
- Event names are listed once in `app/common/events.py`; the runner's snapshot handles one event per method
  (`orchestration/run/turn_run.py`).
- The expert page (`create_ui()`, one 1,224-line function) became `app/ui/expert/`; the roster panel and the chat
  feed became packages of files by concern; the trial and beginner pages share `app/ui/shared/` and
  `app/common/routes.py` instead of importing each other; all three screens attach to a debate through one `RunBinding`.
- `/api/*` moved to `app/services/api.py`.
- Import direction between packages is now checked by a test, and the names that the MADOWarGame driver relies on
  are pinned by another.
→ [Module Boundaries](architecture/module-boundaries.md) · [Architecture Overview §4](architecture/overview.md)

**The two longest functions on the speaking path were split; behaviour is unchanged.** The 400-line tool loop
moved to `app/agents/llm/loop.py` and became a `ToolLoop` state object plus one method per step (fit the
context, announce limits, settle an answer, run a tool round, extend the budget); `llm.py` is now 460 lines.
`SpeechRunner.speak` (383 lines) reads as receive → record → publish, with its stream batching and draft
handling in two small classes. Before the change, eight untested branches were pinned by
`tests/test_speech_edges.py`, and scripted golden-master runs (every message sent to the model, callback,
checkpoint, event and DB row) came out byte-for-byte identical after it. The names the MADOWarGame driver
uses did not move. → [ADR-069](../lectures/05-adr/ADR-069-module-boundaries-held-by-tests.md) ·
[LLM Integration §2](agents/llm-integration.md)

## v1.4

**Orchestration engine split into phase executors.** The planning, debate and synthesis phases moved out of
`app/orchestration/engine.py` into `app/orchestration/phases/` (`PlanningPhaseExecutor`, `DebatePhaseExecutor`,
`SynthesisPhaseExecutor`), and the code-block and Mermaid helpers (`normalize_mermaid`, `find_mermaid_blocks`,
`extract_code_blocks`, `format_roster`, …) into plain functions in `app/orchestration/artifacts.py`. Behaviour is
unchanged: `OrchestratorEngine` keeps every method name and hands the work to the executors.

**Specialists can consult a peer mid-speech (Agent-as-a-Tool).** A specialist with `"peers"` in its
`allowed_mcp_servers` gets a `peers__consult_agent` tool during the debate: it sends one question (and optional
context) to another specialist and folds the answer into its speech. It is off unless `"peers"` is listed —
there is no other switch. Whom it may ask is chosen per agent before a conversation starts: by default every
other specialist taking part in the turn, or only the agents picked under `에이전트 선택` in the card's tool
dialog — which may include specialists who are not debating (`peer_consultation.targets`). The same dialog sets
the consulted agent's tool cap (`peer_consultation.max_tool_iterations`, default 3, 0 = answer without tools,
never above that agent's own limit). Both are frozen into the conversation at its first message with the rest of
the agent configuration, so conversations can differ. The orchestrator never gets the tool and cannot be
consulted. A consultation goes one level deep (the consulted agent cannot consult in turn) and never back to an
agent already in the chain. There is no separate time limit; the turn's stop and cancel apply as usual. Not
offered on the trial or easy pages. The consultation call itself is not a tool-security decision, but the consulted agent's own tool
calls are. On screen, the MCP server section always shows a built-in `peers` chip (`내장`, no switch, not counted
as a connection) whose tooltip explains it and names who has it on, and the card's tool dialog and the add agent
dialog always list `peers` — it no longer shows up as `설정에 없음`. `peers` is now a reserved MCP server name.
→ [UI Components §1.2](ui/components.md) · manual: `docs/user_manual/03-core/10-peer-consultation.md`

**`conf.example.json` no longer carries PairSlide.** The `pair_slide` server entry and the `slide_writer`
agent, whose whole prompt was about PairSlide's tools, are gone from the example configuration. PairSlide is a
separate project; the integration in code (tool-name guards, slide guidance) is unchanged, so an existing
`conf.json` that still declares them keeps working.

**Debate runner: worker pool and event bus.** Each turn now runs as a `TaskWorkerPool` job, which records its
status, start and end times and error. The pool does not limit how many conversations run at once — a turn
waiting for plan or tool approval would otherwise hold a slot while looking merely busy; server-wide load is
still capped by `app.llm_concurrency`. Server shutdown cancels running turns at once rather than waiting for
them to finish, and a task that ignores the cancel is left behind after `CANCEL_TIMEOUT` (20 s) so shutdown
cannot hang. A turn cancelled before its task got to run ends cleanly instead of leaving the conversation stuck
as running. Screens subscribe through `InMemoryEventBus`, one channel per conversation; a screen whose queue
fills up is dropped and catches up from the snapshot, as before.

**Node MCP servers held below 2.0.** The filesystem, memory and sequential-thinking servers are now
installed at `^2026.8.31` by `setup_mcp.py` and `package_offline.py` (one list, in `setup_mcp.py`).
2.0.0, released 2026-10-19, no longer installs `@modelcontextprotocol/sdk`, so the memory fork did
not start on a fresh install. `<2.0.0` is not the answer — the packages use calendar versions, and
npm resolves it to 1.0.0. The ranges are written into `package.json` instead of the `npm` command
line (cmd.exe strips `^`), and an `mcp_node` installed before the pin is reinstalled rather than
kept.
→ [Air-gap Packaging §2.3](operations/airgap-packaging.md)

## v1.3.1

**Model connection status.** A `모델 연결 상태` button in the header of the expert page, the trial pages and the
beginner pages opens a dialog that sends one tiny request (`ping`, at most 16 output tokens) to every model in
the resolved configuration and shows whether it answers: connected with latency, wrong key, unknown model name,
unreachable, timed out, rate-limited, or not configured. Agents sharing a model, address and key are one row;
an agent with its own model gets its own. Probes take a slot in the `app.llm_concurrency` gate and step aside
(`확인 보류`) when it is full, one round runs for all viewers, and results are reused for 180 seconds. The address
and the provider's error text are shown to the owner only; trial visitors see model names and states, and the
key is never shown.
→ [UI Components §1.3.8](ui/components.md)

**Fallback to the global model (opt-in).** With `llm.fallback.enabled`, an agent that runs on its own model and
fails with a connection-class error (bad key, unknown model, unreachable, timeout, 5xx) is answered by the global
`llm` connection with the same persona, tools and skills. It only switches before the model has produced anything
— not after text has streamed, not after a tool round, not while resuming a cut speech — and never on a rate limit
or a rejected request. A failed connection is skipped for `retry_after` seconds instead of paying the timeout on
every speech, and a good probe in the status dialog ends that at once. The switch is never silent: the speech card
gets a `기본 모델로 응답` badge, `messages.llm_meta` records the model that actually answered, the exported document
says so above the speech, and `turn_completed` lists `fallback_agents`. `allow_fallback: false` keeps an agent on
its own model (an in-house model whose prompts must not reach an external API). If the global model fails too,
nothing is made up: the speech fails with both reasons.
→ [LLM Integration §4.1](agents/llm-integration.md) · ADR-030

**Session cards count who actually takes part.** The `N Agents` badge on a session card kept the number from
when the session was created (everyone on) until the first message, because saving the roster did not redraw
the list. It now follows a participation toggle, `모두 선택` / `모두 선택 해제`, and a change of strategy or graph
at once. Under Graph Debate the participants are the agents placed on the graph, not the checkboxes, so the card
and the roster's `N Agents Active` badge both count the orchestrator plus the graph's agents.
→ [UI Components §1.1](ui/components.md)

**Larger text in the conclusion report.** The Markdown report in the artifact viewer (`최종 결론`) was drawn at
12px, small for a long conclusion. Body text is now 14px and every heading is 2px larger than before (h1 18.2px,
h2 16.4px, h3 14.96px, h4 14px, h5/h6 13.4px). Speech cards in the feed are unchanged.
→ [UI Components §1.4](ui/components.md)

## v1.3

**Select all / none in the roster.** `모두 선택` and `모두 선택 해제`, under the roster's `conf.json` hint, set
every specialist's participation for this conversation in one click. The orchestrator stays in, and `conf.json`
is untouched. They are disabled wherever the checkboxes are: under Graph Debate and in a started conversation.
→ [UI Components §1.2](ui/components.md)

**Pages for non-engineers.** `/trial/easy` is a separate set of pages that shows what an agent is and lets
a non-engineer build and run one. The welcome page compares a chatbot and an agent on the same question and
explains the think → act → observe loop and the four things an agent is made of (persona, work instructions,
tools, skills). A live run shows each speech as thought / action / observation steps, built from the
`message_stream_chunk` and `tool_executed` events the engine already sends, in arrival order. The builder is
an interview with a tool-less copy of the orchestrator that appends an `agent` blueprint block to every reply;
the blueprint is filtered against the real tools and skills and stays editable. The owner's agents go into
`conf.json` (`add_agent_to_conf_file`, inheriting `llm`); a trial visitor's stay in the `easy_agents` table and
run read-only with `filesystem` only, in a copy of the bundled example files. The expert page gains a
`쉬운 화면` header button (left of the `FastAPI + NiceGUI` badge), the trial header gains one for visitors and
the owner (with a `체험 화면` button back), and the engine is unchanged. The expert add-agent dialog gains an
`에이전트 만들기` button that runs the same interview and copies the blueprint into the form, which still saves.
→ [Beginner Pages](ui/beginner-pages.md) · ADR-029

## v1.2

**Plan approval.** After the orchestrator's plan the engine opens an approval card and no specialist speaks
until a human answers. The card lists one task per specialist (taken from the plan by one extra tool-less
call), with an optional completion criterion and, where the choice is a matter of preference, alternatives.
The human edits tasks and criteria in place and approves in one click; writing a comment swaps the approve
button for a revise button, and the orchestrator rewrites the plan (the rewritten plan replaces the old one
in every later prompt). Rejecting runs the existing abort. With no answer within `plan_approval.timeout`
(default 10 minutes) the turn is parked with nothing executed and "이어서 진행" reopens the same card.
Approved tasks are pinned with the plan, appended to each specialist's turn prompt and carried by routing
calls; the synthesis prompt lists each task with what the records show (speeches counted, response failures)
and the report gains a per-task completion check. `plan_approval.enabled = false` restores the old flow, and
a run with no human channel is not gated. This is the planning harness's plan → approval → execute → check
loop moved into the engine, where the model cannot skip it.
→ [Plan Approval](orchestration/plan-approval.md) · ADR-028

## v1.1.2

**Long files are appended, not edited into place.** The bundled sandbox is now AirgappedPySandbox v0.8.0,
which adds `append_workspace_file`: it adds a chunk verbatim to the end of a workspace file and answers with
the file's last 8 lines. The standing file-writing rule now names it first — write the first part with the
sandbox's `write_workspace_file`, append the rest — instead of the filesystem server's `edit_file`, which is
find-and-replace and put "appended" chunks at the first matching line or at the top of the file (long TSX
files broke this way). Agents with the filesystem server only still get `edit_file`. The tool gate judges
the new tool as a write, and appending text to `.pptx`/`.xlsx`/… is refused like any text write.
→ [LLM Integration §2.2, §2.5](agents/llm-integration.md) · [Bundled Servers](mcp/bundled-servers.md)

**Diagnostics for "Connection lost".** When the server's event loop is held for more than a second, a
watchdog thread writes the stack of what held it to `data/diagnostics/stalls.log` (and notes when the loop
was idle but not given a turn). The main page reports long main-thread tasks, socket disconnects with their
reason, reconnections and failed reconnects over HTTP to `client.log` — HTTP so the report gets out while
the socket is down. `/api/health` gains an `event_loop` summary. Nothing is written while healthy;
`MADO_DIAGNOSTICS=0` turns the watchdog off.
→ [Diagnostics](operations/diagnostics.md)

**Math in speeches and conclusions.** LaTeX written by the models — `$O(n \times m)$`, `$A \leftarrow B$`,
`$$\frac{1}{n}\sum t_i$$`, `\(…\)`, `\[…\]` — is drawn as MathML (via the pure-Python `latex2mathml`, a new
requirement) in speech cards, the final conclusion, the decision ledger and the trial result. Formulas are cut
out before Markdown so `\(` and `x_i` survive; prices (`$5 에서 $10`) and code are left alone; bare `\rightarrow`,
`\times` become `→`, `×`. Without the package, formulas fall back to Unicode text. Copy and export keep the LaTeX.
→ [UI Components §1.3.7](ui/components.md)

---

## v1.1.1

**Designate a skill from the input bar.** `@specialist @skill` makes that specialist use that skill in this
turn: the `@` list now offers the usable skills, a skill pairs with the specialist mentioned just before it on
the same line, and each of that specialist's speeches starts with the skill already loaded by the host (a
normal `skills__load_skill` tool card). It works outside the specialist's `allowed_skills` for that turn only,
never for a skill that is switched off, and survives resuming an interrupted turn.
→ [Skills §9](agents/skills.md#9-designating-a-skill-from-the-input-bar) · [UI Components §1.3.4](ui/components.md) · ADR-027

---

## v1.1

**Skills: instructions an agent loads when the work calls for them.** A skill is a folder under `skills/`
with a `SKILL.md` (front matter `name`, `description`, then the instructions) and optional supporting files.
Agents see only each skill's one-line description, inside the new `skills__load_skill` tool; when a task
matches they load the body, and read supporting files with `skills__read_skill_file`. Which agent may use
which skill is `agents.<key>.allowed_skills` (card button **스킬 N**, frozen with the agent like tool
assignment). The skills themselves are **live**: edits, new folders and the on/off switch (`skills.disabled`,
roster panel **스킬** section) reach running conversations from their next speech. Skill tools are host
tools, not MCP, and skip the tool gate; `mcp_servers.skills` is reserved. Ships with a `mermaid-diagrams`
skill matching MADO's Mermaid checker. `GET /api/skills` lists them.
→ [Skills](agents/skills.md) · [conf.json Reference §2.7](configuration/conf-json-reference.md) · ADR-026

**Skills with scripts.** When an agent that holds `run_python_file` loads a skill carrying Python scripts, the
folder is copied into the conversation's workspace at `.mado/skills/<name>/` (changed files only) and the
loaded text names the paths to run. The run itself is an ordinary sandbox call, judged by the tool gate. Ships
with `csv-profile`, which summarises the workspace's CSV files column by column (UTF-8 and CP949).
→ [Skills §5](agents/skills.md#5-scripts)

**Larger small text in the roster.** Agent cards, the tool and skill assignment dialogs, and the MCP
server and skill chips set their small text one pixel larger. Badge sizes given as props (which never took
effect) are now classes. → [UI Components](ui/components.md)

**Fixed.** `run_mado.ps1` / `.bat` failed on a PC without the bundled `python_runtime` (`Start-Process : The
system cannot find the file specified`); they now fall back to `python` / `node` on `PATH`. In `run_mado.bat`
the title's `&` no longer runs as a command, and the address line reads `conf.json` again (it always showed
the fallback text). → [Air-gap Packaging §3](operations/airgap-packaging.md)

---

## v1.0

**Interrupted turns can be continued, finished or discarded.** Every turn is recorded (`turns`) in the same
commit as its request, and every message and tool call points to it with its role in the flow
(`turn_meta`). At start-up a turn still marked running is marked interrupted; a turn stopped by an engine
exception is marked failed. Opening such a conversation shows a bar with *이어서 진행* (continue from the
records), *지금까지로 결론* (synthesize what was said; never consensus) and *버리기* (discard). Rounds,
nominations, parallel assignments and graph steps are rebuilt from the records; the turn finishes with the
configuration it started with. The report names the pause inside the total elapsed time. Trial visitors get
continue and finish. → [Interrupted Turns](orchestration/turn-recovery.md) · ADR-024

**A cut speech continues after its last finished tool.** A speech that uses tools saves the tool loop's state
after it asks for tools and after each result (`speech_drafts`). On continue it resumes from those exact
messages instead of starting over; a call that was running at the cut is answered "result unknown".
→ [Interrupted Turns §5](orchestration/turn-recovery.md) · [LLM Integration §2.8](agents/llm-integration.md) · ADR-025

**Tool calls are recorded as they run**, not with the finished speech, so a cut speech no longer loses the
record of tools it ran. → [Database Schema §2.3](architecture/database-schema.md)

**Fixed.** A parallel round recorded a speech's cancellation as a failure and carried on; it now re-raises it
after the other speeches are recorded, like graph steps. The summary JSON's `consensus_reached` no longer
reports a stopped turn as consensus.

---

## v0.10.0

**Tool security: allow, ask, deny.** Every MCP tool call now passes a gate before it runs. Calls become
actions — `read(path)`, `write(path)`, `delete(path)`, `exec(code)`, `net(host)`, `mcp(server/tool)` —
and are judged in the order hard protection → deny → ask → allow → mode default, so one rule such as
`read(**/.env)` covers the filesystem tools and a sandbox `open('.env')` alike. Four modes per
conversation (roster panel `도구 보안`): `read_only`, `default` (workspace writes and clean code run
without asking; deletes, outside paths, network, flagged code and unknown tools ask), `review`, `auto`.
Sandbox code is scanned before it runs; subprocess, `eval`, shell escapes and unparseable code ask
instead of being guessed safe. "Ask" raises an approval card: allow or deny, each once, for this conversation, or always
(`conf.json`, server PC only), with a deny reason the model reads verbatim; no answer within
`approval_timeout` denies. Conversation grants and denials are stored on the session, carry into later
turns, and are listed and deletable from the roster's `대화 규칙` button. Tools that can never run under the policy leave the tool list.
Rules live in `tool_security` in `conf.json`; per-agent tightening in `tool_security.agents`.
Every call records its verdict (`tool_calls.decision/risk/rule/approver`), shown in the tool accordion
and the session export. → [Tool Security](mcp/tool-security.md)

**Hard protections close three holes.** Other conversations' knowledge graphs (`.memory-graphs`) are no
longer readable through file tools; the MADO install folder (config, `.env`, DB, app code) is out of tool
reach even when a session workspace points at it; writes inside `.git` are refused. MCP servers no longer
inherit MADO's secret environment variables (access token, LLM API keys) — a server that needs a secret
declares it in its `env` block. → [Tool Security §6](mcp/tool-security.md)

---

## v0.9.1

**Roster view options: summary and hide-inactive.** Two checkboxes next to the roster title. `요약 보기`
shrinks each card to its avatar and name (role and model move to the tooltip). `비활성 에이전트 숨기기`
hides the cards unchecked for this conversation and the `꺼둔 에이전트` row, leaving a `비활성 N개 숨김`
note. Both only change the view — nothing is written to `conf.json` — and cards can still be dragged
to reorder while either is on; hidden agents keep their place in the speaking order.
→ [UI Components §1.2](ui/components.md)

---

## v0.9.0.1

**The selected wire in the graph editor is visible.** Vue Flow's default theme painted the selected wire
dark gray (`#555`), which nearly vanished on the dark canvas and overrode the carry colours. It now
blinks yellow with a glow, and its label turns yellow too; with reduced motion enabled it stays yellow
without blinking. → [UI Components §1.6](ui/components.md)

---

## v0.9.0

**Graph debate — engine (a fifth strategy).** Agents can be wired into a graph: who feeds whom, parallel
branches, joins, and review loops closed by yes/no gates. Graphs live in `data/graphs/<id>.json`; a
session picks one and each turn freezes it. Nodes run in supersteps, see only what their incoming
wires carry (full text, digest or code references), and loops stop at gates, per-node visit caps or the
step cap. Invalid graphs — including a loop that bypasses every gate — are refused before the request
is recorded. The roster offers a graph picker, the validation summary, "그래프 편집", "새 그래프" and
"현재 카드 순서로 만들기"; while this strategy is selected the participation checkboxes follow the
graph and are locked. The card sort and the other four strategies are unchanged.
→ [Debate Strategies §2.5](orchestration/debate-strategies.md)

**Graph editor page.** `/graphs/<id>` edits a graph on a canvas like a blueprint: add start, agent,
merge, gate and end nodes from the palette, drag wires between ports (a gate has yes and no), and set
each node and wire in the inspector — agent, instruction, what it sees, join rule, visit cap, gate
question and default branch, and whether a wire carries the full text, the digest or code references.
Validation shows the same report the engine applies, with the worst-case number of calls per turn. The
edit state lives in the browser and the server reads it only on save, so dragging never floods the
websocket; leaving with unsaved changes asks first. Graph files now write only the fields that differ
from the defaults, so a hand-opened file shows what was actually set.
→ [UI Components §1.6](ui/components.md)

**Watching a graph run.** While a graph debate runs, the roster preview shows it live: the running node
pulses, finished nodes show how often they ran, gates show their verdict, wires that carried output are
drawn solid (the ones feeding a running node animate), and the rest fade. 크게 보기 opens the same view in
a wide dialog. Chat cards name their node (`구현 · 2회차`, `판정 · 아니오`), and so does the Markdown
export. A refreshed page or a reopened conversation draws the same picture: each node output now records
the port it left through (`messages.graph_port`), and the state is counted from the record.
→ [UI Components §1.2.2](ui/components.md) · [Debate Strategies §2.5](orchestration/debate-strategies.md)

**Graph editor library, bundled for air-gapped networks.** [Vue Flow](https://vueflow.dev) 1.48.2 and its
dependencies are shipped as one ES module in `app/ui/static/graph_editor/` (156 KB) that imports nothing but
`vue`, which NiceGUI already provides — the editor needs no CDN. A spike page confirmed nodes render,
dragging and wiring work, Korean text round-trips and every request stays on the local server. The
licence notices (MIT · ISC · BSD-3-Clause) and rebuild instructions travel with it, and
`package_source.py` now aborts if any of these required files is missing from the package.
→ [Air-Gapped Packaging](operations/airgap-packaging.md)

---

## v0.8.3

**Long conversations no longer forget what the user said.** Every speaker's context carried the whole
session verbatim, and past the window `fit_context_window` dropped whole messages oldest-first — so
feedback given in turn 1 ("don't use Redis") was the first thing to go, along with this turn's
assignments and earlier decisions. Agents with smaller windows forgot more than the others. Three
layers now keep what matters:

- **Pinned user record.** Every user message of the session sits in the goal message, which neither
  trim ever drops, and is replaced by a short reference in the transcript so it is not sent twice. This
  turn's orchestrator plan is pinned the same way. Both have a share cap so a pasted document cannot
  push the head out of the window. Later turns' plan prompts, speaker selection, parallel dispatch and
  the synthesis prompt carry the record too.
- **Decision ledger.** After each round (except the last) and after synthesis the orchestrator rewrites
  requirements, decisions, rejected alternatives, open issues and owners. It is placed **directly before
  the turn instruction** in every call — not in the system prompt, whose custom instructions are
  injected exactly as before — so ledger updates do not break the provider's prompt cache. It is saved
  only when a turn completes, so an aborted turn leaves nothing behind; a failed update keeps the
  previous ledger. It is shown read-only under the custom instructions box and carried over when a
  session is continued.
- **Summaries instead of drops.** When a request would exceed the window, the oldest messages are
  folded into a rolling summary pinned in the goal message; an agent whose window fits the original
  keeps reading it. Dropping remains the fallback when summarizing fails.

**Speeches are passed on in proportion to what the listener needs.** Speakers end with a short
`## 요지` (no extra call). Each agent receives speeches made since it last spoke in full; older long
speeches by others arrive as their digest; its own speeches, short ones and ones that `@`-mention it
arrive in full with long code blocks replaced by a one-line reference (lines, first line, likely file).
Diagrams are never replaced, and the synthesis still reads everything verbatim. In a test with three
specialists over three rounds the critic's last prompt shrank to about 54 % of the verbatim transcript.
The round counter moved from the goal message to the end as well, so the transcript prefix stays
cacheable between rounds.

**Long tool loops keep the ledger and the turn instruction.** A speech's last user message (ledger +
"your turn" instruction with the strategy guidance, parallel task and digest request) was pushed behind
the tool results and dropped once the loop overflowed the window. It is now restored into the elision
notice when that happens — once, clipped to fit if the window is nearly full, and never at the cost of
an overflowing request.

Reproduced as a test: 8k window, ~2,100-token speeches, a turn-1 constraint, a three-round turn 2. Before,
the constraint reached the endpoint in none of the nine turn-2 speeches; now in all nine, with nothing
dropped.

The test suite also stopped writing into the developer's real `multiagent.db`: the database engine is a
singleton fixed by whoever creates it first, and some tests created it with the default path.
`tests/conftest.py` now creates it on `:memory:` before each test.

→ [Conversation Memory](orchestration/context-memory.md) · [Database Schema §2.1](architecture/database-schema.md)

**Also since v0.8.2**

- Remote login was refused with `cross-origin request refused` even with the right token. The login page
  sent `Referrer-Policy: no-referrer`, which makes browsers send `Origin: null` on its form POST. The
  policy is now `same-origin` (still no Referer to other sites). → [UI Components §1.3.6](ui/components.md)
- The workspace download list sorts by size and modified time as well as path, on the numeric values
  (`9 KB` no longer sorts after `10 MB`). → [UI Components §1.3.5](ui/components.md)
- The session list can be sorted by name, start time, or completion time of the latest turn (when its
  synthesis finished), in either direction, besides the previous most-recently-changed order. Sessions
  not yet started or completed stay at the bottom; leading emoji are ignored for names; the choice is
  remembered per browser. → [UI Components §1.1](ui/components.md)
- `conf.example.json` defaults `max_tokens` to 16000 (`llm` and the orchestrator), so file-writing
  agents and the final synthesis are not cut off at 4096.

---

## v0.8.2

**Remote access now requires the owner token.** MADO had no authentication: bound to `0.0.0.0`, anyone on the
network could read conversations, change MCP commands, run code through the sandbox and download files. Now
the server PC itself (loopback) needs nothing, while other PCs log in at `/login` with `MADO_ACCESS_TOKEN`
from `.env` (exactly 24 letters/digits) and stay logged in for 7 days. Without a valid token remote access is
refused entirely. One outer ASGI layer covers pages, NiceGUI's websocket, `/api/*` and downloads; cookies are
signed with a key derived from the token, logins lock after five failures, and Origin/Host are checked even on
loopback against malicious local pages and DNS rebinding. A key button next to the info button — shown and
honoured only on the server PC — applies the token from `.env` (keeping the current one if that value is
invalid) or generates and saves a new one; either way every remote login is ended. No HTTPS yet; use an SSH
tunnel when the network is not trusted, and do not put MADO behind a reverse proxy.

For servers already bound to `0.0.0.0` without a token, the first page opened on the server PC generates one,
saves it to `.env` and shows it in a popup ("외부 유저 인증 토큰이 없어 새 토큰(`…`)으로 서버를 시작했습니다.
`.env`에 저장하였습니다."). A malformed token written by the owner is never overwritten.

The key dialog also lists IPs locked after failed logins and lets the server PC's owner lift a lock
immediately instead of waiting 15 minutes. Lockouts and unlocks are kept as an audit trail in
`data/security/login_audit.jsonl` (IP, times, failure count, User-Agent — never the submitted token), and the
dialog shows the most recent entries.

→ [UI Components §1.3.6](ui/components.md) · [Environment Variables §3.1](configuration/environment-variables.md)

---

## v0.8.1

**Download workspace files.** A `작업 공간 파일 다운로드` button under the workspace input, and a
`작업 공간 파일` button on report tabs (also at the end of the report), open a list of the applied
workspace's files, newest first. One file downloads as is; several download as a zip with
workspace-relative paths (max 5,000 files / 1 GB). Paths are re-checked on the server, so nothing outside
the workspace is packed. A stale-content bug in NiceGUI's default download (path-derived URL cached for an
hour) was found in the browser and avoided: each download gets a fresh, single-use, uncached URL.

→ [UI Components §1.3.5](ui/components.md)

**Flowcharts with sequence-diagram syntax no longer slip through.** A diagram failed to render with
`Parse error … Note right of Validator: Expecting 'SEMI', … got 'NODE_STRING'`: the model had put a
sequence-diagram `Note` inside a flowchart. The syntax checker had no rule for mixed diagram kinds, so
it passed the diagram and no repair was requested — and a diagram taken from a specialist's speech
(when the synthesis has none or fails) was never checked at all.

- New lint rule `sequence-syntax-in-flowchart` (`note`/`participant`/`actor`/`activate`/`loop`/`alt`/
  `opt`/`par`/`critical`/`break`/`rect`/`else`/`and` followed by text, and `->>`, `-x`, `-)`),
  calibrated case by case against the Mermaid parser NiceGUI ships so that these words used as node
  names are not flagged.
- `Note right of|left of|over X: text` in a flowchart is rewritten without an LLM as
  `X -.- mado_note_1["text"]`; the converted form parses.
- Every diagram artifact is checked after that; one that still fails is titled `⚠ …`, including
  specialist diagrams that never get LLM repair.

**An edge-case pass over the Mermaid pipeline.** 121 cases were checked against the real parser, raw
and normalised; defects found and fixed:

- Valid diagrams flagged: YAML front matter or a BOM before the declaration, asymmetric shapes `A>x]`,
  `opt:::red` class shorthand, `end;`.
- Normalisation changed visible text: `[결제 (PG)]` was quoted in sequence, state, gantt, class, ER,
  journey and timeline diagrams, where it is valid. Label quoting now runs only for flowcharts and
  mindmaps.
- A backtick in a converted note broke it; re-normalising reused `mado_note_1`.
- Now fixed or flagged: `rgb()`/`rgba()` in `style`/`classDef`/`linkStyle` (converted to hex),
  parentheses inside cylinder, slanted, double-circle and asymmetric shapes and bare subgraph titles,
  and `subgraph id "title"`.
- **Code-block extraction:** a fence with an info string (```` ```mermaid title="…" ````) was not
  recognised and shifted every later fence, losing the following block; `~~~` fences were ignored;
  untagged blocks starting with front matter, `%%{init}%%` or a newer kind (`kanban`) were not seen as
  Mermaid. Extraction is now a line-based scanner.

The final run had no false positives, no diagram made worse, no text changed outside flowcharts and
mindmaps, and normalisation is idempotent. The table is frozen as `tests/test_mermaid_edge_cases.py`.

→ [Artifact Synthesis §2.2, §3.1, §3.1.1](orchestration/artifact-generation.md)

---

## v0.8.0

**Mention workspace files and specialists with `@`.** Typing `@` in the input lists this
conversation's workspace files and folders and the turn's active specialists; arrow keys and
Enter/Tab pick (Enter picks rather than sends while the list is open), Esc closes. On send, the
mentions become a `[@참조]` block at the end of the message: the workspace path, each file's relative
path and size, folders, and the named specialists. **Only paths are sent, never file contents** — a
user message is copied into every transcript and the synthesis each round, so contents would saturate
the context. Any file type can be mentioned, PDFs and Office documents included; reading them is up to
the MCP server that handles the format.

Safeguards: paths outside the workspace (absolute, `..`, outward symlinks) are refused; missing paths
and specialists switched off for the conversation are dropped with a warning; `@` inside code and
e-mail addresses is not a mention; the listing skips heavy folders and simple top-level `.gitignore`
rules, stops at 20,000 entries, is filtered on the server (30 results) and cached for 5 s; text
returned by abort-and-edit loses its block so re-sending does not duplicate it. Naming a specialist is
passed on as text and does not override the strategy's speaking order.

**Upload files into the workspace.** A button left of the input saves files to
`<workspace>/uploads/` (never overwriting — `name (2).ext`; 100 MB per file) and inserts `@path`.
The listing cache is cleared, so the file is offered immediately.

→ [UI Components §1.3.4](ui/components.md) · [Debate turn (manual)](../docs/user_manual/04-workflows/01-debate-turn.md)

---

## v0.7.2

**Debate results no longer disappear as turns accumulate.** Two bugs combined. The artifact viewer
replaced its tabs with each finished turn's artifacts (and a reload during a run did the same), so a
long session showed only the latest turn. And when the orchestrator's synthesis came back empty, the
empty body was saved under the normal report title — so that one empty tab was all that remained on
screen. Earlier reports were still in the database.

Now tabs are appended, titles carry the turn's finish time, and the latest report opens. An empty
synthesis — including one that is only a limit notice or only a reasoning block — is recorded as
`합성 실패 (빈 응답)` and filled with each specialist's latest speech from the turn, gathered without an
LLM; the turn is not marked as consensus.

**The orchestrator writes the conclusion and one overall diagram, not code.** The synthesis prompt and
the default orchestrator persona used to demand complete runnable source code; the orchestrator
re-emitted the specialists' code, exhausting its response limit and feeding the next turn's transcript
a code dump. Code tabs now come from this turn's specialist speeches (latest per specialist, de-duplicated,
at most 12). Update `system_prompt` in an existing `conf.json` if it still asks the orchestrator for code.

→ [Artifact Synthesis §1, §2, §5](orchestration/artifact-generation.md)

**The round-0 plan knows who is in the debate.** The planning prompt now lists this turn's specialists
— name, role and MCP tool server names, no system prompts — and asks the orchestrator to give each one,
by that name, a task and a deliverable, sending tool work to an agent that has the tool. The first-turn
prompt used to hard-code "(Architect, Coder, Critic)" regardless of the session's roster, and later
turns had no list. Speaker selection and parallel dispatch now build their roster with the same
function and also show tool servers.

→ [Engine Lifecycle, Phase 1](orchestration/engine-lifecycle.md)

**The example `timeout` is 600 s, not 120.** It is the wait between response chunks, not a limit on the
whole response. A tool call writing a long file can stream nothing until its arguments are complete, so
with `max_tokens` at the recommended 16,000 a 120 s wait cut speeches mid-generation with
`MidStreamFallbackError … Timeout on reading data from socket`. Raise `timeout` in an existing
`conf.json` the same way (above `max_tokens ÷ tokens per second`).

→ [conf.json Reference](configuration/conf-json-reference.md)

**Streaming a long speech no longer makes the page reload itself.**

Each LLM token redrew its whole card: NiceGUI converted the card's entire Markdown to HTML on the
server's event loop and resent all of it, plus a separate scroll message per token. A 20,000-character
report cost 82 s of server CPU. With server and browser both saturated the websocket dropped, and
NiceGUI reloads on reconnect when the server has already let the page go (3 s) or when more than 1,000
messages went out during the gap — which at ~200 messages per second is about five seconds.

The feed now appends chunks and redraws changed cards every 0.25 s; the engine coalesces chunk events
to one per 0.1 s (with a delayed flush so text before a slow tool still appears, drained before the
message is finalised); and the server waits 30 s for a reconnect instead of 3. For the same stream,
renders fell from 2,668 to 56 and browser messages from 3,556 to 173, stretching the gap the reconnect
history can bridge from 5 s to 81 s. Formatting still renders live.

Database writes were checked and left alone — one row per speech, after the stream ends.

**A long feed no longer stutters when the drawer or splitter moves.** Any width change re-laid out
every card, off-screen and collapsed ones in full: 45–95 ms per change with 150 cards. Cards now use
`content-visibility: auto`, so only those near the viewport are laid out (1–6 ms on the same feed).
The main splitter no longer has the server echo its value back (`QuietSplitter`, `LOOPBACK = False`).
Quasar emits the value once, on release, so this removes one extra layout per drag — not "20 times a
second" as first written here; that claim was wrong.

**Splitter drags do far less work per move.** The panes' content is pinned to its width while dragging
and laid out properly once on release (it does not follow the drag live). This roughly halves per-move
layout even with every card rendered — not zero, as Blink still revisits the frozen feed — and on a real
screen `content-visibility` keeps that remainder to the few cards near the viewport. Mermaid diagrams
in the artifact pane are shown as images — the SVG stays hidden for copy and download — so a width
change no longer re-lays out every node label. Long Markdown reports skip layout for blocks off screen;
a first version of that rule collapsed the report to 52 px wide and clipped long code lines, both
caught in the browser and fixed before shipping.

→ [UI Components §1.3.1, §1.3.2, §1.3.3](ui/components.md)

---

## v0.7.1

**A locked database no longer costs a final report.**

While the screen was locked, a final synthesis report failed to save with `database is locked`. It
had reached the screen, so nothing looked wrong until the page was reloaded and the report was gone.
Two things were missing, and either alone would have been enough to lose it.

**SQLite ran on its defaults.** A 5-second wait for a lock, and a journal file created and deleted on
every write. On Windows, a virus scan, the search indexer, or a backup agent opening the file for a
few seconds is enough — and Windows schedules exactly those while the user is away. Every connection
now gets `busy_timeout=30000`, `journal_mode=WAL`, and `synchronous=NORMAL`. WAL is skipped when the
database sits on a network location, where it can corrupt the file. Against a real 7-second lock the
write that used to fail after 5.5 s now waits and succeeds.

**A failed write was logged and dropped.** Every engine write now retries (2 s, then 5 s, on top of
SQLite's own wait), rolling back between attempts. If it still fails, the content is written to
`data/unsaved/` as Markdown — the report under `synthesis` — and a notification stays on screen until
closed, because this happens when nobody is looking. It never stops the debate.

The database page used to show a WAL comment and `connect_args` that were never in the code; it now
shows what the engine actually does.

→ [Database Schema §3](architecture/database-schema.md) ·
[Project Layout](../docs/user_manual/05-reference/02-project-layout.md)

---

## v0.7.0

v0.6.1.2 stopped telling a tool call that had run that it had not. Following that log line further
turned up five more ways `max_tokens` and the context window went wrong — each small on its own, all
showing up as the same symptom: a response cut short or gone, with nothing in the log to say which.

**Tool definitions now count against the context budget.** They are sent with every request —
filesystem, memory and git alone are 35 tools and about 5,300 tokens — but the budget counted only
the messages and kept `max_tokens + 512` for output. A conversation filled to the budget overran the
window by the size of the tool list, and the server either answered 400 or let the model write only
what was left, which reads as `finish_reason='length'` on a response that had barely started. The
budget now subtracts the tool definitions everywhere it is used, including the synthesis transcript.

**A turn whose whole budget went to reasoning gets its answer asked for again.** A reasoning model
counts hidden reasoning against `max_tokens`; think long enough and the body is empty. The turn used
to end as a lone footer — and after a tool loop, continuation glued onto the text from *before* the
tool call. Now the model is told its body was empty, handed the tail of its own reasoning with
"conclude from here", and asked once more without deliberating if needed, within
`max_continuations`. If nothing comes, the footer says reasoning used the limit rather than calling
it a cut.

The same blank card had a second cause unrelated to the limit: when a reasoning parser misses the
end-of-thinking marker, the whole output — answer included — arrives as `reasoning_content` with
`finish_reason: "stop"`. `prompt` mode discards reasoning, so the turn was empty and nothing was
logged. If that reasoning contains the protocol's `## 최종 결론`, it now becomes the body without
another call; if not, the answer is asked for again; and if that fails, the footer says the answer
was left in the reasoning and — with `show_steps` on — shows the reasoning rather than a blank card.

**`native` mode reports the `max_tokens` it actually sends.** With a thinking budget at least as
large as `max_tokens`, the request carries both added together, but the budget, notices, logs and
footers used the configured number. One function now decides it, and people see
`8,192 (설정 4,096 + 사고 예산 4,096)`.

**The token-count fallback no longer undercounts.** When `litellm.token_counter` raises, the old
fallback counted Korean at half its size and a large `write_file` turn — empty `content`, everything
in the arguments — as 4 tokens. It now counts tool-call arguments and weights characters by script.

**A tool call that leaks into the text is no longer taken as the answer.** When a server's parser
cannot read a call, the markup arrives as ordinary text. The tool never ran, a cut call was
"continued" as prose, and the raw markup stayed on the card. Common formats (Hermes/Qwen, Mistral,
Llama, DeepSeek, gpt-oss) are now recognised outside code blocks; the markup is removed, the model is
told the call did not run, and it is asked to call properly — at most twice, then a footer explains.

Found on the way: **continuation after tool use now keeps the tools defined** (with
`tool_choice="none"`). It used to leave them out, which Anthropic rejects when the conversation holds
tool calls, so Claude agents' continuations after any tool use silently failed.

→ [LLM Integration §2.4, §2.6, §2.7, §5.1](agents/llm-integration.md)

---

## v0.6.1.2

**Every speech now records when it started and when it finished, and both are shown.**

The obvious shortcut was `messages.created_at`, and it would have been wrong. The row is inserted
*after* the LLM reply arrives, so that value is roughly the end of the speech, not the start. In a
parallel round it is not a time at all: it is overwritten with the round's base time plus the
dispatch index in milliseconds, because completion order varies and a reload has to replay the
speeches in the order they were assigned. It is an ordering key, and it stays one.

So `started_at` and `finished_at` are new, real wall-clock columns. The start is taken before the
stream opens; the end is taken after the reply — including a reply that failed, since how long an
endpoint took to give up is worth knowing — and outside the write lock, so time spent waiting to
commit is not counted as speaking. A person's message and a speaker-selection note take no time
and record the same instant twice. In a parallel round the intervals overlap, which is the truth.

The migration adds both columns **without a default**. Backfilling would make every old speech
appear to start and finish at the moment of migration. Rows without them are shown with their
single `created_at` value and are never labelled a start or an end.

Each chat card shows `10:56:22 → 10:58:27 · 경과 2분 5초` under the speaker's name — the elapsed
time sits to the right of the end time and is labelled, because a bare `2분 5초` leaves the reader
guessing whether it is elapsed or remaining. The full dated line is in a tooltip; a streaming card
reads `시작 · 진행 중` and is rewritten when it finishes. The Markdown export writes
`시작 … · 종료 … · 경과 …` with dates.

The **final synthesis report** now ends with `*보고서 완료: … · 총 경과 …*`. The report is copied
and forwarded on its own, so when the conclusion was reached — and how long the turn took to reach
it — has to be written inside it. Completion is the synthesis speech's `finished_at`, taken after
diagram self-repair, so it matches that card's end time exactly. Code and diagram artifacts are
still cut from the original text, and a failed synthesis gets no completion line — it is a failure
notice, not a completed report. In the Markdown export the same total follows the synthesis
speech's own line: `시작 … · 종료 … · 경과 … · 총 경과 …`.

The turn total runs from **when the opening request was recorded** to the end of synthesis, so a
reader of the transcript can recompute it from the two times shown. It is not inferred from the
record. An interjection made during a debate is also a `user` message, and one made right after
planning is recorded with `round_number=0` — exactly like the request that opened the turn —
so "the last round-0 user message" would silently shorten the total of any turn someone spoke up
in. Instead the synthesis row records `turn_started_at` explicitly; it is `NULL` on every other
row, which also marks which row closed a turn.

All of this goes through one set of pure helpers in the new `app/common/timestamps.py`, so the screen,
the saved document and the report cannot disagree about a time. They began in `app/services/export.py`, but
the engine importing them from there closed a cycle — `app.services.export` → strategies → the
orchestration package → the engine → a half-loaded `app.services.export` — that only failed when something
imported `app.services.export` first. `app.main` happened to import in a safe order, which is exactly why it
would have surfaced later as a startup crash rather than now. `app.common.timestamps` imports nothing from
the app; `app.services.export` re-exports the names so existing imports keep working.

**A tool call that ran is no longer told it did not.** A log line
`Truncated tool call ... finish_reason='length', tools=['filesystem__read_file']` looked as if reading
a file had exceeded `max_tokens`. It had not: `finish_reason` describes the whole response, and the
`tools` list only named what that response was asking for. Something else in the same response —
reasoning written before the call, hidden `reasoning_content`, another call — had used the budget.
The loop treated `length` alone as proof the arguments were cut, so a read that parsed and ran was
followed by "this call did not run, do not resend it" beneath its own result, with advice to split a
file write nobody made. Now arguments that would not parse still get that notice; `length` with
readable arguments gets a truthful one — the calls ran, the last one sits at the cut point so check
its result, and anything planned after it never went out — with write advice only when that last call
was a write. The log line now reports, in sizes only, what used the budget: text, reasoning, the
prompt against the window, and each call's argument size.

→ [Database Schema §2.2](architecture/database-schema.md) · [UI Components §1.3](ui/components.md) ·
[Artifact Generation §2.1](orchestration/artifact-generation.md) ·
[LLM Integration §2.2](agents/llm-integration.md)

---

## v0.6.1.1

**The MCP status chips follow the runtime instead of the lock.**

v0.6.0 moved server startup from application boot to the first debate in a workspace, which means
the panel's state now genuinely changes while a page is open. The chips did not notice: the only
periodic path that redrew them ran when the *lock* state changed, and a debate locks the panel on
its first message and keeps the same reason until it ends. So the servers came up in two or three
seconds and the chips kept saying "미기동" until the whole turn finished.

The two-second timer now compares a fingerprint of the runtime state — connected flag and tool
count per server — alongside the lock reason, and redraws only when either moved, so the early
return that made the timer cheap is still there.

Fixed alongside it: a session whose workspace had no runtime yet fell back to the **default**
runtime's status, drawing another workspace's servers as though they were this conversation's.
A conversation with no servers running now says so, and the reconnect button explains that the
group starts with the first debate rather than starting one nobody would release.

→ [Runtime Isolation](mcp/runtime-isolation.md)

---

## v0.6.1

**A turn cut off at `max_tokens` is now continued, not just labelled.**

v0.5.3 taught the loop to notice `finish_reason: "length"` and mark the turn so a reader could see
it had been cut. That is enough for one speaker's turn in a debate — the next speaker works around
it. It is not enough for the **synthesis report**, which *is* the deliverable: a report that stops
mid-sentence has to be regenerated whether or not it carries a marker.

So the turn is continued — and every turn, not only the report: the hook sits on the tool-free
return, the ordinary end of any turn, so a specialist turn that used tools first is repaired the
same way. What was written so far goes back as an `assistant` turn, an instruction
says to resume from the last character with no preamble and no re-summarising, and the returned
piece is concatenated **with no separator** — other segments are joined by a blank line, but this
one resumes a sentence that was cut in half. Up to `max_continuations` times (default 2, `0`
disables). No tools are offered: the model is finishing a sentence, not going looking for something.

It stops when the answer finishes, when the budget is spent, or when the continuation call itself
fails — and whatever already arrived is always kept, because a failed repair must not cost the text
it was repairing. Running out of continuations leaves a footer naming how many were used, since the
reader is choosing between raising `max_continuations`, raising `max_tokens`, and asking for less.

And the rule now arrives *before* the failure: agents holding a file-writing tool carry two lines
in their system prompt saying to build a long file in sections rather than one call — naming the
append tool they actually have. Not a size limit (a model cannot count its own output tokens) but a
strategy: which tool, and what unit to split on. Agents with no file tool get nothing added.

→ [LLM Integration §2.4, §2.5](agents/llm-integration.md) ·
[conf.json Reference](configuration/conf-json-reference.md)

---

## v0.6.0

Until now the platform held one `MCPManager` for the whole process. An MCP server is told which
folder it may touch **at spawn time** — `filesystem` takes it as `argv`, `sandbox` as an
environment variable — so one manager could only ever look at one workspace. A second debate in a
different folder was refused outright (`WorkspaceConflictError`), which is the honest thing to do
when the alternative is silently reading someone else's files, but it made multi-session use
impossible.

**MCP servers are now pooled per workspace.** `MCPRuntimePool` hands out one manager per folder,
reference counted by session id: sessions sharing a folder share the processes, a different folder
gets its own group, and a turn borrows its runtime for the whole turn and returns it in a
`finally`. Idle runtimes stay warm for `MCP_RUNTIME_IDLE_TTL` so consecutive turns do not pay the
startup cost again, and `MCP_MAX_RUNTIMES` caps how many groups may exist — a memory budget, since
each one is a whole set of server processes. A runtime in use is never evicted; when nothing can be
freed the pool raises `RuntimeCapacityError` naming what holds the slots.

Worth being precise about what "isolating the Node runtime" means here: `node.exe` and
`node_modules` are read-only while running and stay shared. What was leaking was **process state** —
heap, cwd, `TMP`, `WORKSPACE_DIR`, the memory-graph directory, the sandbox's kernels — so that is
what the pool separates, by starting each group with its own environment. `HOME` is deliberately
left alone; git and Python read user configuration from it.

Two globals had to become pure first, or a second runtime would simply overwrite the first.
`mcp_servers_for_workspace()` used to assign `os.environ["WORKSPACE_DIR"]` so children would
inherit it — whichever call came last won. It now substitutes through an overrides mapping and
writes the path into each server's `env` explicitly. The MCP **Roots** callback read the same
global; it is now bound per connection, so each server is told about its own folder.

Fixing that surfaced a Windows bug that had been there all along: `Path.resolve()` can return an
extended-length path (`\\?\C:\...`), and `as_uri()` turns that into `file://?/C:/...`, which the
server rejects. The filesystem server then came up with no allowed directories, and the only trace
was one `Failed to request initial roots` line.

→ [Runtime Isolation](mcp/runtime-isolation.md)

---

## v0.5.3

v0.5.2 fixed two request-shaping bugs by reading the code. This release is about the case where
reading the code is not enough — when the endpoint refuses and *will not say why*.

**A failed LLM call now records what we sent.** An endpoint does not always
say why it refused — a gateway in front of vLLM was seen turning an upstream 400 into its own 500
and discarding the reason, which also made LiteLLM retry a deterministic error twice. When the
endpoint will not explain, the remaining evidence is our own request: message count, run-length
encoded roles, estimated tokens against the budget, tools and `tool_choice`, and the largest
messages by name and size. Sizes only — never content.

That fingerprint immediately paid for itself. It showed a request nowhere near its context budget
whose largest message was an `assistant(tool_calls*1)` of 14,546 characters — a
`filesystem__write_file` whose arguments JSON had been **cut off by `max_tokens` mid-string**. We
parsed what we could, the MCP server refused the fragment, and then we appended the assistant turn
to the context *verbatim* — resending JSON we had ourselves failed to read, on every following
request in that turn. `finish_reason` was never inspected, so nothing noticed.

Tool calls are now re-serialised from the arguments actually executed (unreadable ones collapse to
a short marker), which also fixes a mismatched `tool_call_id` when the provider sends an empty one,
and the agent is told it was truncated and what to do instead — resolved from the tools it
actually holds, because "split the write across several calls" only works when something can
*append*. With an overwriting `write_file` alone, splitting resends everything written so far
on every call and hits the same limit again, so that case is told to write several files.

The same `finish_reason` closes the other half: a plain answer cut off at `max_tokens` used to end
mid-sentence with nothing to say so. It now carries a footer — addressed to the reader, not the
model, because by then the turn is over and there is nothing left to recover.

→ [LLM Integration §2.1, §2.2, §2.3](agents/llm-integration.md)

The order matters more than either change: the fingerprint was built first, the next failure
produced one, and the fingerprint named the culprit in a single line. Diagnosis before repair, and
the diagnosis was worth shipping on its own.

---

## v0.5.2

Two request-shaping bugs that made agents fail with a **400 Bad Request** for no visible reason.
Both live in the MCP tool loop, both were already solved *outside* it, and both were selective
enough to look like an endpoint outage: one hit Anthropic models only, the other hit
OpenAI-compatible shims only, and neither could occur until a turn had run long enough.

**The wrap-up call dropped `tools` while the conversation still carried tool blocks.** When an
agent exhausts its tool budget, `_wrap_up_without_tools()` asks for a closing answer with no
further tool use — previously by omitting `tools` from the request. By that point the message
list holds the `tool_calls` assistant messages and `tool` results of every call already made, and
Anthropic refuses a conversation containing `tool_use` / `tool_result` blocks when the request
defines no tools. OpenAI accepts it. So a gpt-4o orchestrator was fine while a Claude specialist
died — but only on the tool-heavy turns that reach the budget. The tools are now sent with
`tool_choice: "none"`: defined, but uncallable.

**The in-loop context trim re-created consecutive `user` turns.** `merge_consecutive_roles()`
exists because Anthropic, Gemini and several OpenAI-compatible shims reject two `user` messages
in a row. The pre-turn path is careful about it — trim first, merge second. The loop's own trim,
`fit_tool_loop_context()`, inserts the same kind of elision notice as a `user` message directly
after the goal (also `user`) and went out unmerged. It now merges before returning.

Neither fix changes what an agent is allowed to do; they change what leaves the process.

Also in this release: **the session sidebar now checks that its page is still alive.** It was the
one component without an `alive` property, and nearly everything it draws happens after an `await`
— so a refresh mid-debate could leave it building session cards on a client NiceGUI had already
deleted (`Client has been deleted but is still being used`). Nothing broke, but that warning fires
once per process, so a benign one hides the next real bug. `refresh_list()` now reads first and
draws second, re-checking in between.

→ [LLM Integration §5.3](agents/llm-integration.md) · [UI Components §1](ui/components.md)

---

## v0.5.1

One change: **an agent's card colour and icon are now chosen, not derived.**

**Before.** Appearance came from the agent key alone — a fixed table for the five built-in keys, and
`crc32(key)` into a six-colour palette for everything else. There was no way to change it, and the
*border* was not per-agent at all: the roster border reported enabled/disabled, and the feed border
reported the message kind (user / orchestrator / error / other). So a user who added three agents got
three colours the system picked, on cards whose outline said nothing about who was speaking.

**Now.** Two optional keys per agent, `card_color` and `icon`, chosen from the UI and written back to
`conf.json`. One editor serves both entry points — the **에이전트 추가** dialog and the persona
editor — with a live preview, twelve swatches plus a colour picker, a Material-icon box, and
**image upload**.

### Where the image goes

An uploaded icon is copied into `data/agent_icons/` under the project root (created on demand) and
`conf.json` stores only the relative path, so the folder survives being moved or carried onto an
air-gapped machine. The filename is `<key>-<content-sha1[:10]>.<ext>` — naming the file ourselves
removes path traversal and name collisions in one move, and re-uploading the same image is a no-op.

### The border rule

Only agents whose colour was chosen explicitly get a coloured border. Without that condition every
existing installation would repaint on upgrade, and the roster border would stop answering "is this
agent participating?" first. A failed turn's red border is never overwritten — there the colour *is*
the message.

### Frozen with the conversation

`session_agents` gains `card_color` and `icon_path`, and both values also enter `config_snapshot`.
Recolouring an agent tomorrow leaves today's transcript exactly as it was recorded — the same reason
personas freeze. The feed no longer resolves colours from `conf.json` at all; the roster hands it the
agents it is drawing, which for a locked conversation are the frozen ones. Existing databases pick up
the two columns through the startup migration.

### Three layers of fallback

A missing icon must never leave a broken avatar, so:

1. At render time, `avatar` becomes `img:` **only** if the path resolves to a real image inside the
   project folder. Anything else falls back to the key-derived icon, with a warning in the log.
2. If the file disappears after the page was drawn, `/agent-icon` answers with a default robot SVG at
   **200, not 404**.
3. That route repeats the containment and file-type checks, so an icon path cannot become a way to
   read arbitrary files.

→ [Agent Pool §1](agents/agent-pool-and-roles.md) ·
[Session Personas §3, §6](agents/session-personas.md) ·
[conf.json Reference §2.4](configuration/conf-json-reference.md) ·
[Database Schema §2.5](architecture/database-schema.md) ·
[UI Components §1.2.1](ui/components.md) ·
[NiceGUI + FastAPI §2](ui/nicegui-fastapi.md)

### Operational impact

| | |
| :--- | :--- |
| New Python dependencies | **None** — `requirements.txt` unchanged |
| Runtime / wheels / Node re-packaging | **Not required** |
| Schema change | `session_agents.card_color` · `icon_path`, added automatically at startup |
| New folder | `data/agent_icons/`, created on first upload and gitignored |
| Update path | `python package_source.py` |
| Test suite | 500 → **528** tests |

---

## v0.5.0

Seven changes, in the order they were made. Four are fixes to failures users hit in practice;
three are new capabilities that grew out of those failures.

### 1. A tool error no longer kills the agent — or the backend

**Symptom.** An MCP tool error took the speaking agent down with it, and sometimes the whole
server.

**Cause.** One layer of defence with two holes. `except Exception` does not catch
`BaseExceptionGroup`, which is exactly what the `anyio` stdio paths raise — it passed through
`MCPManager`, `_speak()` and `DebateRunner` alike, and the debate task died leaving the screen
stuck on "토론 중...". Separately, `except (Exception, BaseException)` swallowed
`CancelledError`, so shutdown waited forever on a task that would never stop and Uvicorn was
force-killed.

**Now.** One rule — *a tool failure is an observation, never a reason to end a turn, a debate
or the process; cancellation is the sole exception* — enforced at six layers. Plus
`MCP_TOOL_TIMEOUT` (180 s) so an unresponsive server cannot hold the turn open forever,
`MCP_TOOL_MAX_CHARS` (200 k) so a huge result cannot break token counting and the browser, and
process teardown by **handle** instead of pid (a recycled pid could otherwise hit a Uvicorn
worker).

→ [MCP Resilience §4](mcp/error-handling-resilience.md) ·
[Environment Variables §3.5](configuration/environment-variables.md)

### 2. Exported diagram HTML opened as a blank white page

**Cause.** The "standalone" export fetched the Mermaid renderer from a CDN on every open. On an
air-gapped network the script never loaded, `mermaid.initialize(...)` threw on the first line
and **took the whole inline script with it** — toolbar and zoom included. What remained was the
raw source in the dark theme's white text on the always-light diagram panel: white on white.

**Now.** The already-rendered SVG is embedded and the CDN tag is not emitted at all — a
downloaded file contains zero external URLs. When the SVG cannot be captured, the fallback
checks `typeof mermaid` first and the panel pins its text colour, so the failure is a readable
warning instead of a blank page.

→ [Artifact Synthesis §4](orchestration/artifact-generation.md)

### 3. Reasoning traces stay out of other agents' prompts

`show_steps` was doing two jobs: what people see, and what models read. With it on, the whole
`Thought 1..N` body was copied into every later speaker's context — so within a few rounds
`fit_context_window()` was discarding the goal to make room for other agents' reasoning, and
the prompts that quote turns at 250–300 characters got nothing but `Thought 1: ...` preamble.

`show_steps` now decides only what the timeline and database keep. Prompts get conclusions.
Measured: **5,556 → 1,848 tokens** on a 3-specialist × 3-round transcript.

→ [LLM Integration §3](agents/llm-integration.md)

### 4. Launchers are tracked in the repository

`run_mado.bat` / `.ps1` were generated into the bundle only, so a source checkout had nothing
to run. A byte-identical snapshot is now committed — with `package_offline.py` still the source
of truth.

→ [Air-gap Packaging §3](operations/airgap-packaging.md)

### 5. The roster shows the real speaking order

Only Sequential Debate speaks in card order. Adversarial interleaves the camps, neutrals always
go last, and the orchestrator-led/parallel strategies decide per round — so dragging a card
could look like it did nothing. The roster now renders the computed order plus a note saying
how much to trust it, refreshed on every input that can change it. It calls the engine's own
`get_speakers_for_round()` rather than reimplementing the ordering.

→ [Debate Strategies §1-b](orchestration/debate-strategies.md) ·
[UI Components §1.2](ui/components.md)

### 6. Session handoff (⑂)

When the context fills up the only remedy is a new conversation, which used to mean losing the
workspace binding and the knowledge graph. The graph could not simply be "referenced": the
memory server resolves the graph id from host metadata *over* model arguments, deliberately, so
no prompt can reach another conversation's graph.

Since the host owns the boundary, the host moves it. **⑂** creates a session that inherits the
workspace, the graph file, the roster with its `config_snapshot`, the strategy settings and the
previous conclusion — clearing only the transcript.

→ [Session Handoff](orchestration/session-handoff.md) · [UI Components §1.1](ui/components.md)

### 7. The orchestrator debugs its own diagrams

A diagram that failed to parse became an artifact as-is; the user found out on opening the tab,
after the debate had ended. The synthesis is now linted before it is recorded, and broken blocks
go back to their author with the renderer's complaint attached — up to two attempts, keeping the
original if it never converges.

The linter is deliberately incomplete. A missed error costs what it always cost; a false
positive spends an LLM call and lets a model with nothing to fix ruin a working diagram. Every
rule was calibrated against the real `mermaid.parse()`: **30 valid diagrams flagged zero times,
13 rejected diagrams all caught.**

→ [Artifact Synthesis §3](orchestration/artifact-generation.md)

### Operational impact

| | |
| :--- | :--- |
| New Python dependencies | **None** — `requirements.txt` unchanged; new code uses only the standard library |
| Runtime / wheels / Node re-packaging | **Not required** |
| Update path | `python package_source.py` — 391 KB source-only package |
| Test suite | 379 → **500** tests |

---

## Earlier versions

| Version | Highlights |
| :--- | :--- |
| v0.4.1 | Context-window saturation guard |
| v0.4.0 | Tool-call budget guard |
| v0.3.0 | Multi-format Mermaid export (PNG / SVG / HTML / StarUML `.mdj`) and the interactive viewer |
