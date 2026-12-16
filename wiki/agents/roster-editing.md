# Roster Editing — Changing `conf.json` From the UI

Agents used to exist only in [conf.json](file:///d:/MultiAgentDebateOrchestration/conf.json). Adding one, giving
it a different place in the round, or removing it meant opening the file in an editor and restarting
the app. The roster panel now performs all of it in place, writing through to `conf.json` so the
change survives the next boot.

Six operations share one surface and **one lock**:

| Operation | Control | Value written |
| :--- | :--- | :--- |
| Add an agent | **에이전트 추가** button in the roster header | a new `agents.<key>` section |
| Speaking order | **drag a card** | `debate_priority` |
| Debate stance | the card's **⋮ menu** | `debate_stance` |
| Disable / delete | the card's **⋮ menu** | `enabled` / section removal |
| Tool assignment | the card's **도구 N** button | `allowed_mcp_servers` |
| Skill assignment | the card's **스킬 N** button | `allowed_skills` |
| Input formats | the card's **모달 N** button | `allowed_modalities` ([Multimodal Input](multimodal-input.md)) |

A sixth `conf.json` edit — the card's colour and icon — rides along but is not part of that lock. It
is set in the **에이전트 추가** dialog (where it is simply part of adding an agent) and in the persona
editor, which has a lock of its own:

| Operation | Control | Value written |
| :--- | :--- | :--- |
| Card colour / icon | the **에이전트 추가** dialog, or the persona editor at `/personas/{id}` | `card_color` / `icon` |

Appearance follows the *persona* lock, the same one that governs name, role and system prompt: it is
editable until this conversation's first user message and read-only afterwards. Either way a started
conversation is unaffected, because it froze its own copy of both values at lock time (see
[session-personas.md §6](session-personas.md#6-a-started-conversation-is-self-contained)).

---

## 1. The lock: who may edit, and when

All six are gated by
[`agent_admin_lock_reason()`](file:///d:/MultiAgentDebateOrchestration/app/orchestration/roster_service.py). Opening
only some of them would produce the worst outcome — a user changes something and cannot tell why the
conversation ignored it.

| State | Editing |
| :--- | :--- |
| This conversation has not started, and no debate is running anywhere | 🟢 all six allowed |
| This conversation already has a first message | 🔒 locked — its agent configuration is frozen |
| Any conversation is mid-debate | 🔒 locked — the agent pool is process-wide |

The second row is the interesting one. A started conversation freezes its whole agent configuration
into `session_agents.config_snapshot` (see
[session-personas.md](session-personas.md#6-a-started-conversation-is-self-contained)), so edits made
here genuinely cannot reach it. The lock message therefore names every operation it blocks, not just
"add and delete".

The third row exists because `AgentPool` is a single process-wide registry. Reloading it mid-debate
would change the speaker list of a turn already in flight.

---

## 2. Writing to `conf.json` without destroying it

Half of `conf.json` is prose — notes explaining what each server does and why something is switched
off. JSON has no comment syntax, so those notes live as **keys beginning with `//`**, which
[`strip_comment_keys()`](file:///d:/MultiAgentDebateOrchestration/app/config/loader.py) removes before validation.
They are ordinary data, which is what makes the writers simple. Every writer in
the [app/config/editors/](file:///d:/MultiAgentDebateOrchestration/app/config/editors/) package is the same four steps:

1. **Validate the input first.** Agent keys and server names must match `BARE_KEY_PATTERN` (letters, digits, `_`, `-`; not starting with a digit or `-`), stances
   must be one of `DEBATE_STANCES`, and unknown override fields are rejected. Nothing has been
   written yet, so a bad request cannot leave a half-edited file behind.
2. **Read the raw file** with [`read_conf_file()`](file:///d:/MultiAgentDebateOrchestration/app/config/loader.py) —
   `//` notes included, `${VAR}` placeholders unresolved. The screen shows *resolved* values; echoing
   those back would bake another machine's absolute paths and a plaintext API key into the file.
3. **Edit the parsed dictionary.** Assigning to an existing key keeps its position; a new key is
   appended inside its own object, so a new agent lands among the agents and a new server among the
   servers, with no insertion-point arithmetic.
4. **Rewrite it once** with [`write_conf_file()`](file:///d:/MultiAgentDebateOrchestration/app/config/loader.py),
   which writes to a temporary file and `os.replace()`s it into place. A crash mid-write cannot leave
   a truncated config — that state stops the app from booting at all.

Steps 2–4 and the reload of the running app's config live in one place, the `_editing(path)` context manager
in `editors/_base.py`: the writer edits `edit.data` inside the block, and the file is rewritten (then
`reload_config_if_active`) only when the block ends normally. An exception inside the block writes nothing; a writer
that finds nothing to change (a rule already present, a rule not found) calls `edit.discard()` and returns.

Deleting an agent or server leaves the `//` note above it. Deleting prose a human wrote cannot be
undone, and it is exactly what you want back when you re-add the agent.

Adding then deleting an agent restores the file **byte for byte**; that round-trip is asserted in
[tests/test_agent_admin.py](file:///d:/MultiAgentDebateOrchestration/tests/test_agent_admin.py).

> This used to be considerably harder. TOML has a standard-library reader but no writer, so the
> writers edited **line ranges** — tracking multi-line string state so a `system_prompt` containing
> a `[검토 항목]` line was not mistaken for a section header, and excluding trailing comments that
> belonged to the *next* section. Moving to JSON deleted that machinery outright.

---

## 3. Adding an agent: prefilled, but not written back

The add dialog prefills the LLM tuning fields — temperature, context window, response tokens, timeout,
retries, tool-loop limit, `api_version` — from
[`agent_defaults_from_llm()`](file:///d:/MultiAgentDebateOrchestration/app/config/editors/new_agents.py), which resolves the
effective default (the `llm` value if set, otherwise the `AgentConfig` default). The connection itself (model,
API URL, API key, provider) is chosen with the model picker (§3.2) and starts on "the global connection, the
global model".

**Fields left untouched are not written to the file.**
[`prune_agent_overrides()`](file:///d:/MultiAgentDebateOrchestration/app/config/editors/new_agents.py) drops anything equal to
the prefilled default, and only the remainder lands in the section:

```json
"data_analyst": {
  "name": "Data Analyst",
  "role": "Data & Metrics Analysis",
  "temperature": 0.15,
  "allowed_mcp_servers": ["filesystem", "git"],
  "system_prompt": "..."
}
```

`temperature` is the only LLM field the user changed; everything else is absent and therefore
inherited.

Two reasons this matters:

1. **Secrets.** What the browser displays is the *resolved* value. Echoing it back would write a
   plaintext API key into `conf.json` — the same file the MCP-server writers work hard to keep free
   of resolved `${VAR}` values.
2. **Inheritance.** Fields that are absent keep inheriting `llm`, so changing `.env` moves this
   agent along with everyone else.

The same dialog sets the persona (`system_prompt`), MCP tool assignment, sequential-thinking mode,
and debate stance.

The dialog is `AddAgentDialog` in
[app/ui/components/roster/add_agent_dialog.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/add_agent_dialog.py);
`AgentAdminComponent.open_add_dialog` only checks the lock, reads `conf.json` and opens it. The sequential-thinking
and decision-LLM blocks follow the same rule through `thinking_overrides()` and `decision_overrides()`: values equal
to the `llm` default are left out, and a block that is switched on also names its core fields (`enabled`, `mode`,
`max_steps`; `enabled`, `backend`). [tests/test_add_agent_dialog.py](file:///d:/MultiAgentDebateOrchestration/tests/test_add_agent_dialog.py)
pins both, and the path from the form to `RosterService.add_agent`.

**Building by talking.** The `에이전트 만들기` button in the dialog's title row opens the beginner-page
interview (`FormBuilderChat` in [app/easy/pages/build.py](file:///d:/MultiAgentDebateOrchestration/app/easy/pages/build.py),
a subclass of the `/trial/easy/build` screen that keeps its `send` and shows a summary instead of a card).
**양식에 채우기** copies the blueprint into this form; the form's own **추가** button still does the saving,
so the rules above apply unchanged.

- Empty values never overwrite what is in the form, and the key is filled only while it is empty.
- Checkboxes are set only for servers and skills the helper could offer (enabled ones). A disabled server
  or a broken skill checked by hand stays checked.
- An empty colour or icon keeps the form's value. `sanitize_draft` drops uploaded icon paths, so this keeps
  an uploaded picture.
- The chat lives as long as the dialog. Reopening it continues the conversation from the form's current
  values, and the next message carries them as `[지금 설계도]`.

### 3.1. Copying from the agent library

`agent_library/*.json` ([app/agents/library.py](file:///d:/MultiAgentDebateOrchestration/app/agents/library.py)) is read on demand; nothing is cached, and the pool never
depends on it. The two directions have opposite failure rules:

- **Reading never raises.** `scan_library()` returns agents, issues and the files that may be written to. One
  broken file or entry is dropped on its own. Validation covers what would break later as well: a `card_color`
  that is not a colour breaks NiceGUI's style parser on the expert page, and a lone surrogate or `Infinity`
  cannot be sent to the browser or written back.
- **Writing refuses anything uncertain.** A file that cannot be read, or that repeats a key inside one object,
  is never rewritten. Update and delete take the block the screen showed (`expected`) and refuse if the file
  now says something else. Everything outside the edited entry is preserved.

Copying goes through `add_agent_blocks_to_conf_file()`, which adds raw blocks and validates the whole resulting
configuration before writing; a refused copy names the field and reason only, never the resolved input.
`tool_security.agents.<key>` is keyed by agent key, so a numbered copy (`diagnostician_2`) is **not** covered by
the rule for `diagnostician`; the confirm dialog says so.

### 3.2. Choosing a connection and a model

The add dialog's **LLM 설정** and the card's **모델** dialog (System 2) share one picker,
[app/ui/components/model_picker.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/model_picker.py), backed by
[app/agents/models/catalog.py](file:///d:/MultiAgentDebateOrchestration/app/agents/models/catalog.py). It replaces four
free-text fields (model, provider, API URL, a plaintext key override) that required knowing LiteLLM's
`provider/model` spelling and the name of the right `.env` variable.

**Model backends** (first dropdown, labelled **모델 백엔드** like the System 1 backend in §3.3; the code calls them connections):

| Entry | Found from | Written to the agent |
| :--- | :--- | :--- |
| ✎ 백엔드 직접 입력 | always first, as in System 1; typed: API URL, provider, **the name** of the key variable | `api_base`, `provider`, `api_key: "${NAME}"` |
| 전역 기본 연결 | `llm`; the default for a new agent and for an entry that inherits | nothing for the connection — it keeps inheriting |
| `<Provider> · <VAR>` | a non-empty provider key in the environment (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, `XAI_API_KEY`, `MISTRAL_API_KEY`, `MOONSHOT_API_KEY`, `DASHSCOPE_API_KEY`, `ZAI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, Together, Fireworks, Cohere, Perplexity) | `api_key: "${VAR}"`; `api_base` and `provider` removed |
| `[NAME ·] OpenAI 호환 서버 · host` | an `api_base` already on some agent, or a `<NAME>_API_BASE` variable other than `LLM_API_BASE`, the System 1 addresses (`JEV_`, `LAYA_`, `DECISION_API_BASE`) and `MADO_*` | that `api_base` text as written (e.g. `${OLLAMA_API_BASE}`), its key only if it is a `${…}` reference; from `.env` also `${NAME_API_KEY}` and `${NAME_PROVIDER}` when set |
| `<Provider> · ○ 키 없음 (<VAR>)` | the same well-known providers whose key is not in `.env` yet, listed last | as above; the agent cannot answer until the key is added and `.env 다시 읽기` is pressed |

**Several local servers** (2026-12-04): each `<NAME>_API_BASE` line in `.env` adds one backend, so Ollama, vLLM
and LM Studio can sit side by side (`OLLAMA_API_BASE`, `VLLM_GPU2_API_BASE`, `LMSTUDIO_API_BASE`). `<NAME>` comes
first in the label, because two servers on `localhost` are otherwise told apart only by port. `<NAME>_API_KEY` and
`<NAME>_PROVIDER` are optional; with provider `ollama` or `ollama_chat` the model list is read from Ollama's own
`/api/tags` instead of `/models`. A server entry without a key does **not** inherit `llm.api_key`: the global key
is only inherited by agents on the same server (scheme and host:port) as `llm.api_base`, so it never reaches a local
or LAN server ([ADR-063](../../lectures/05-adr/ADR-063-global-key-stays-with-its-server.md)). Write
`<NAME>_API_KEY=${LLM_API_KEY}` when that server really needs it.
`.env.example` shows the lines.

Well-known providers are always listed so that Claude, Gemini, ChatGPT and the rest can be chosen before a key
exists. Labels carry the product name: `OpenAI (ChatGPT · GPT)`, `Anthropic (Claude)`, `Google Gemini`, `xAI (Grok)`,
`Moonshot (Kimi)`, `Alibaba DashScope (Qwen)`, `Z.ai (GLM)`. A provider without a key is not asked for its models;
its LiteLLM built-in list is shown instead, and a note under the connection names the variable to add. An entry
saved that way (`api_key: "${ANTHROPIC_API_KEY}"` with the variable still empty) reopens on that provider, not on the
global connection. Variable names and default addresses follow LiteLLM
([models/catalog.py](file:///d:/MultiAgentDebateOrchestration/app/agents/models/catalog.py) `PROVIDERS`). Cohere chat
models are listed under `cohere_chat` in the built-in list, which is now read for `cohere`.

**Models** (second dropdown, searchable): `✎ 모델 직접 입력` is always the first entry, then the server's live
list (`GET /models`; Anthropic and Gemini use their own headers, and the Gemini key goes in `x-goog-api-key`, never
in the address). When the provider cannot be reached, its LiteLLM built-in list (`mode == "chat"`) stands in and
the status line says it may be out of date — on 2026-12-02 it did not have `gemini/gemini-3.8-flash`, which the live
list did. A connection with an address (vLLM, Ollama, a gateway) never falls back to a built-in list: those models
are not on that server, so the list stays empty and the model is typed. Embedding, speech and image models are left
out. Lists are cached for 10 minutes; ↻ asks again. The global connection adds `전역 모델 그대로 (지금: …)`.

**Direct input is saved as typed** (trimmed), whether or not any list has it, including `${VAR}` references. A model
written as a reference opens in the direct-input box with its resolved value shown, so the reference stays visible.
`목록에서 고르기` returns to the list and selects the typed value (or its resolved value) if the list has it, and
nothing otherwise.

**Only what changed is written.** Opening the dialog and saving leaves the entry as it was. Changing only the model
writes `model`. Changing the connection writes all four fields, with `""` meaning "remove so it inherits". When
reading the current entry, a reference that resolves to nothing (the default `${ARCHITECT_API_BASE}`) counts as not
set, exactly as the loader treats it. An entry whose values, once resolved, are the global connection's (same address,
same key value, same provider, and a model that is empty or resolves to the global model, as in the `conf.example`
agents' `${CRITIC_MODEL:-${LLM_MODEL}}` with `${GEMINI_API_KEY}` holding the global key) opens as `전역 기본 연결`; key
values are compared on the server only. A key reference that is still empty reopens on that provider only when the
model is plain text (picked in this dialog); with a referenced model it inherits, as at run time. An entry that
matches no listed backend opens as `✎ 백엔드 직접 입력` with its values filled in.

**Keys never reach the browser.** The picker shows variable names only; values are used on the server to list models
and for `연결 확인`. A key written into `conf.json` as plain text is not shown and is kept unless a variable name is
typed; it is never copied to another agent. `연결 확인` sends one 16-token request on the chosen connection and model
through the same probe as the model status dialog.

**Limit.** A provider entry cannot stop an agent from inheriting a global `llm.api_base`; when one is set, the picker
says so under the connection.

**A key added while the dialog is open.** The app reads `.env` once at startup, so a key added later is not a
candidate until `.env` is read again. Both dialogs have a **.env 다시 읽기** button beside the connection (System 2)
and the key (System 1); see [§7.1](#71-re-reading-env).

### 3.3. The System 1 decision LLM (Jev, Laya, typed backends)

The **⚡ System 1** box of the card's **모델** dialog and the add dialog's **결정 LLM** section use a second picker,
[app/ui/components/decision_picker.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/decision_picker.py).
Jev and Laya are not LiteLLM connections (they answer `/v1/systemone`), so there is no connection list; the rules are
the same as §3.2. Both pickers inherit the parts they share from `ListedModelPicker` in
[app/ui/components/model_choice.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/model_choice.py): the
model row (server list or `✎ 모델 직접 입력`, the current model pinned even when the list lacks it), list loading that
drops a late answer from an earlier request, the `.env 다시 읽기` button and the `연결 확인` result line. Each picker
keeps its own backend and key rows, what it asks the server for, and the wording after `목록 출처`.

- **Backend**: `✎ 백엔드 직접 입력` first, then Jev and Laya. A typed name (lowercase letter first, then letters,
  digits, `_`, `-`, at most 32; not starting with `mado`) is saved lowercased and called like Jev: `POST
  <address>/v1/systemone`, list from `<address>/v1/models`. It has no default address, so it needs the API URL or
  `<PREFIX>_API_BASE`; only Laya retries `/predict` or runs the local package. Every backend looks up
  `<PREFIX>_API_KEY`, `<PREFIX>_API_BASE` and `<PREFIX>_MODEL` (prefix: `my-judge` → `MY_JUDGE`), then `DECISION_*`.
  A typed backend with no model sends an empty `model` and shows as `기본값 (지금: 서버가 정함)`; cards and logs then
  show only the backend name. Its `*_API_BASE` is not offered as a System 2 server while some agent uses it.
  See [ADR-062](../../lectures/05-adr/ADR-062-typed-decision-backends.md).
- **Model**: `✎ 모델 직접 입력` first, then `기본값 (지금: …)` (writes nothing, so the global `decision_llm`, then
  `<PREFIX>_MODEL`/`DECISION_MODEL`, then `jev-latest`/`laya-latest`; a typed backend has none), then the decision server's live
  list. The list is `GET <root>/v1/models` next to `/v1/systemone` (Jev answers `{"models": [{"name": …}]}`; an
  OpenAI-style `{"data": [{"id": …}]}` is also read). Hosted Jev without a key is not asked (it answers 403), and the
  local `laya` package has no list. There is no built-in list to fall back on. On 2026-12-02 Jev listed `jev-latest`
  and `jev-preview`; versioned names such as `jev-1.13.0` are accepted but not listed, so they are typed.
- **API key**: `기본` writes no `api_key` (the global `decision_llm` key, else `<PREFIX>_API_KEY`, then
  `DECISION_API_KEY`); the other entries are the names of non-empty `*_API_KEY` variables, the backend's own first,
  saved as `${NAME}`. `MADO_*` variables are never offered, because the chosen key is sent to the decision server.
  `✎ 변수 이름 직접 입력` takes a variable name and refuses anything that is not one, so a pasted key value is not saved.
  A plain-text key already in `conf.json` appears as its own hidden entry and is kept until another entry is chosen.
- **API URL and Laya model path** stay text fields (references allowed); the line under the model shows the address
  and model that would actually be called.
- **연결 확인** sends one `noul` question through the model status probe (`DecisionCaller.probe`).
- Threshold, timeout and the System 1 / System 2 switch are unchanged. Only changed fields are written, as in §3.2.

---

## 4. Disable versus delete

Both remove the agent from the pool — `AgentPool.reload()` skips `"enabled": false` — but they differ
in what is recoverable.

| | Disable | Delete |
| :--- | :--- | :--- |
| `conf.json` | `"enabled": false` added | the whole agent object removed |
| Recoverable from the UI | yes, via the **꺼둔 에이전트** chips | no |
| Effect on started conversations | none | none |

A disabled agent is invisible in the pool, so the roster renders it separately as a chip row.
Without that, switching one off would be a one-way door through the UI.

Neither operation touches conversations that have already started — their configuration is frozen.
The orchestrator can be neither disabled nor deleted; it runs planning and synthesis, and
`RootConfig` refuses to validate without it.

---

## 5. Speaking order by drag

Card order **is** speaking order. Dropping a card rewrites `debate_priority` as `10, 20, 30, …`
([`set_agent_debate_order_in_conf_file()`](file:///d:/MultiAgentDebateOrchestration/app/config/editors/agent_entries.py)); the gaps
leave room to insert one agent between two others later without rewriting the rest.

### 5.1. The drop position must follow the cursor

The first implementation always inserted **before** the target. Two things were then impossible:

- **Moving one step right.** Removing the card first pulls the neighbour back into the vacated slot,
  so re-inserting before it is a no-op. `[A, C, R]` dragging `A` onto `C` yields `[A, C, R]` — the
  card visibly snaps back and the feature reads as broken.
- **Reaching the last position.** "Before the last card" is as far right as you can get.

The drop handler now takes the cursor's half: left half inserts before, right half inserts after.
[tests/test_agent_admin.py](file:///d:/MultiAgentDebateOrchestration/tests/test_agent_admin.py) pins both the
new behaviour and the fact that the old rule was a no-op, and asserts that one drag can place any
card in any position.

> Reversing three cards still takes two drags. That is a property of moving one element at a time,
> not a limitation of the drag.

### 5.2. The drag runs in the browser

`dragover` fires continuously — dozens of times per second — while the cursor is over a card.
NiceGUI emits an event to the server whenever a Python handler is registered, so the original
`card.on("dragover.prevent", lambda _: None)` flooded the websocket for the whole duration of a drag.

Passing only `js_handler` handles the event client-side and emits nothing
([`JS_DRAG_OVER`](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/common.py)). Exactly three
messages now cross the wire per drag: `dragstart`, `drop`, `dragend`.

The same JS handlers provide the feedback that makes the interaction legible: the lifted card fades
(`.agent-dragging`), and the target card grows a thick bar on the edge the card will land on
(`.agent-drop-before` / `.agent-drop-after`, defined in
[app/ui/theme.py](file:///d:/MultiAgentDebateOrchestration/app/ui/theme.py)). `box-shadow: inset` draws the
bar without affecting layout, so cards do not jump as the indicator moves.

The orchestrator card is neither draggable nor a drop target — it stands outside the rounds.

---

## 6. Debate stance

`debate_stance` (`proponent` / `critic` / `neutral`) is read only by the adversarial strategy, which
alternates the two sides. It replaced a hardcoded `["architect", "coder"]` versus `"critic"` test that
broke the moment agents could be created from the UI. See
[debate-strategies.md](../orchestration/debate-strategies.md#22-adversarial-debate-adversarial_debate).

The shipped `conf.json` and `conf.example.json` declare stances for the four built-in agents. Without
them every agent is `neutral`, the adversarial strategy finds no opposing side, and it quietly
degrades to a single priority-ordered pass.

---

## 7. Applying the change to the running app

Writing the file is not enough — the screen and the live pool would drift until the next restart.
[`RosterChanges.apply_agent_change()`](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/changes.py) chains:

```mermaid
graph LR
    W[write conf.json] --> R[get_config reload=True]
    R --> P[reload_agent_pool]
    P --> C[refresh cards + disabled chips]
    C --> S[save active_agents / known_agents to this session]
```

MCP servers are **not** restarted — none of these six operations changes a server's command line,
and restarting them costs seconds for nothing. A broken `conf.json` leaves the running configuration
untouched: `get_config()` swaps the global only after a successful parse.

The **conf.json 다시 읽기** button reaches the same end state for edits made in an external editor.

### 7.1. Re-reading `.env`

`.env` is read once when the app starts, and every `${VAR}` in `conf.json` is resolved when the configuration is read.
A key added to `.env` later therefore reaches neither the environment nor the agents. **.env 다시 읽기** (next to
**conf.json 다시 읽기**, and inside the model and add dialogs) fixes both
([ADR-061](../../lectures/05-adr/ADR-061-reload-dotenv-at-runtime.md)):

1. [`reload_dotenv()`](file:///d:/MultiAgentDebateOrchestration/app/config/env.py) reads the `.env` found at startup
   again under the startup rule: variables that existed before `.env` was first read (operating system, launch script)
   are never overwritten. New lines are added, changed values replaced, and lines deleted from `.env` are deleted
   from the environment, so a revoked key stops being used.
2. [`RosterService.reload_env()`](file:///d:/MultiAgentDebateOrchestration/app/orchestration/roster_service.py) then
   runs `reload_conf()`: the pool is refilled in place and MCP servers restart only if their resolved command,
   arguments or `env` changed. The lock is the one for **conf.json 다시 읽기** (not during a running debate).
3. The notice and the log name variables (`새 변수`, `바뀐 값`, `지운 변수`) and never show values; a read error is
   reported by exception type only.

In a dialog, one button refreshes **both** pickers: new connections and key variables appear, and a connection or
key already chosen stays chosen with `(값 없음)` when its variable left `.env`, so re-reading alone never changes
what would be saved. The cards are redrawn when the dialog closes, not while it is open, because the dialog hangs
off a card.

Not changed by it: conversations that already started keep the keys they fixed at their start (use **설정 갱신**);
the remote access token keeps its startup value (the notice points to **① .env 의 토큰 적용** when that line
changed); values the app reads only at startup, such as the port, need a restart.

Turning a **skill** on or off is not one of the six: it lives in the roster panel's 스킬 section, is not
locked during a debate, and reloads nothing but the config — the next speech reads the skills folder
anyway ([Skills §7](skills.md#7-ui)).
