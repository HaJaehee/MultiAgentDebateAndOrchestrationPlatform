# Module Boundaries

Which part of `app/` may import which, and the other rules that hold the code's shape. The rules are not a
convention to remember — they are checked on every test run, mostly by
[tests/test_layering.py](file:///d:/MultiAgentDebateOrchestration/tests/test_layering.py), which reads every module's
imports with `ast` (imports inside functions included, `TYPE_CHECKING` blocks excluded) and fails on a new import
that goes the wrong way. §7 lists the tests.

This page holds only the rules in force. What moved when, why, and how each move was checked is in
[ADR-069](../../lectures/05-adr/ADR-069-module-boundaries-held-by-tests.md) and the [release notes](../release-notes.md).

---

## 1. Direction of Dependencies

```mermaid
flowchart LR
    subgraph Screens
        Expert["ui/expert + expert components"]
        Trial["trial/"]
        Easy["easy/"]
        Shared["ui/shared · ui/components (shared) · run_binding"]
    end
    Orchestration["orchestration/"]
    Agents["agents/"]
    MCP["mcp/"]
    Database["database/"]
    Config["config/"]
    Rules["common/ (paths · names · tool_rules · events · routes · timestamps …)"]

    Expert --> Shared
    Trial --> Shared
    Easy --> Shared
    Easy --> Trial
    Screens --> Orchestration
    Orchestration --> Agents
    Orchestration --> Database
    Agents --> MCP
    Agents --> Database
    MCP --> Config
    Agents --> Config
    Orchestration --> Config
    Config --> Rules
    MCP --> Rules
```

| Package | May not import |
| :--- | :--- |
| `orchestration/` | any screen (`ui/`, `trial/`, `easy/`), `app.main`, NiceGUI |
| `agents/` | screens, `app.main`, `orchestration/`, NiceGUI |
| `agents/llm/` | `agents/models/` (model management uses the LLM calls, not the other way) |
| `mcp/` | screens, `app.main`, `orchestration/`, `agents/`, NiceGUI |
| `database/` | screens, `app.main`, `orchestration/`, `agents/`, `mcp/`, NiceGUI |
| `config/` | everything above it, NiceGUI |
| `common/` | every other package of `app/` (`config/` included) |

The debate never imports a screen. That is what lets a debate finish in the background after the browser
tab that started it is gone (see [Engine Lifecycle §4](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/engine-lifecycle.md)).

### 1.1. Packages outside the engine

Directly under `app/` there is only one module, `app.main`, which sits above everything and assembles it. What
is neither a screen nor the engine side lives in one of three layers, each a package. A new package under `app/`
must be listed as a screen, the engine side or one of these layers (`test_every_top_level_package_is_classified`).

| Layer | Packages and modules | May not import |
| :--- | :--- | :--- |
| Leaves | `common/` (`about`, `code_diff`, `errors`, `events`, `graph_store`, `names`, `paths`, `routes`, `security`, `timestamps`, `tool_rules`), `mermaid/` (`lint`, `staruml`, `standalone_html`) | screens, `app.main`, `orchestration/`, `agents/`, `mcp/`, `database/`, `config/`, the two layers below |
| Engine support | `workdir/` (`files`, `checkpoint`) | screens, `app.main`, `orchestration/`, `agents/`, services |
| Services above the engine | `services/` (`api`, `bench`, `code_versions`, `diagnostics`, `export`, `headless`, `mcp_server`, `feed_messages`, `modelcheck`, `new_session`, `plugins`, `roster_apply`, `roster_reads`, `roster_writes`, `session_fork`, `session_ops`, `session_records`, `turn_recording`, `turn_records`, `usage_records`) | screens, `app.main` |

The engine side (`orchestration/`, `agents/`, `mcp/`, `database/`, `config/`) may use leaves and engine support,
never a service. `services/plugins.py` is one of the services: it registers into `orchestration/` and `agents/`, and
the engine side only sees what was registered ([Host Tools and Plugins](../agents/host-tools.md)).

`workdir/` is the agents' workspace tools. It is not called `workspace/` because that name is the agents' working
folder itself: `.gitignore` and both packagers leave out every directory of that name.

`common/graph_store.py` holds only `graphs_dir()`, the folder the MADOWarGame driver writes graph files into. Reading,
writing and listing graph files is in [orchestration/graphs/graph_files.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/graphs/graph_files.py),
which looks the folder up through `graph_store.graphs_dir` on every call, so a test that swaps that function still
moves every read and write.

### 1.2. Inside `agents/`

| Part | Modules |
| :--- | :--- |
| `agents/llm/` | the LLM call: `caller` and its concerns (`request`, `recovery`, `tool_calls`, `loop`), `context`, `budget`, `tools`, `types`, `fingerprint`, `prompt_cache`, `usage`, `gate`, `fallback`, `reasoning`, `connection`, `decision`, `tool_loading`, `tool_compaction`, `write_probe`, `write_diff` |
| `agents/models/` | model management: `catalog`, `check`, `status` |
| `agents/` root | agent definitions: `base`, `pool`, `personas`, `library`, `skills`, `draft`, `catalog`, `host_tools`, `consultation`, `ask_user`, `media` |

`decision` and `connection` are in `llm/` because the LLM caller uses them; `models/` uses `llm/`, never the other way.

### 1.3. Inside `config/`

`config/schema/` has one module per top-level section of `conf.json` (`server`, `llm`, `decision`, `agent`, `mcp`,
`tool_security`, `features`, `root`), listed in its `__init__.py`. A new setting goes into the module of its section.
`config/editors/` has one module per subject of the named `conf.json` writes (`_base`, `sections`, `agent_entries`,
`new_agents`, `model_settings`); every module imports `_base`, and `new_agents` imports `model_settings`. The rest of
the app imports from `app.config`; inside the package, modules import the module they need.

## 2. Inside the Orchestration Package

`engine.py` only assembles. The services (`recording`, `speech`, `conversation`, `turn_setup`, `context`)
and the phase executors (`phases/`) share one `EngineContext` and never import the engine or the runner.

What one turn carries through its phases is one `TurnScope` (`turn_setup.py`, next to `TurnSetup`): the DB session, the
turn state, the turn's setup, the stop/approval control and the event callback. The engine makes it when it opens or
resumes a turn (`_run_turn`, `_resume_turn`) and hands it to planning, debate, sub-debates, graph and parallel rounds,
synthesis and kernel replay. Values that live in the setup — orchestrator, participants, custom instructions, parallel
limit, the graph — are read from `scope.setup`, not passed beside it. Each step unpacks only what it uses on its first
line. The services below the phases (`recording`, `speech`, `conversation`) keep their `db=…, state=…` keywords:
they are also called outside a turn (speech retry, tests) and with a copied state (`prompt_state`, `view`).

The parts of a turn live in packages:

| Package | Modules | What it is |
| :--- | :--- | :--- |
| `graphs/` | `graph`, `graph_draft`, `graph_files`, `graph_run`, `workflow_builder` | Graph debate: the graph and its check, graph files, run state, the orchestrator's draft, designing a graph by conversation |
| `memory/` | `context_memory`, `conversation`, `ledger_history`, `ledger_edit` | Conversation memory: pinned user record, decision ledger, summaries, speech context, ledger history and direct edits |
| `gates/` | `control`, `plan_gate`, `tool_gate`, `tool_audit` | Where a person steps in: the control channel (stop, interjection, limit and approval waits), plan approval, tool security |
| `speaking/` | `speech`, `speech_live`, `speech_stream`, `speech_asks`, `speech_evidence`, `speech_retry`, `speech_comments` | One speech: its run and commit, its live state, chunk streaming, limit and question prompts with the shared LLM call settings, the diagnostician's evidence check; retrying a finished speech; inline comments |
| `run/` | `runner`, `turn_run`, `worker`, `event_bus` | Running a turn in the background, its snapshot, the task workers and the event bus |

The four part packages (`graphs`, `memory`, `gates`, `speaking`) may not import the engine, `phases/` or `run/`. `run/`
sits above the engine (`runner` builds turns with it). What stays at the root is the turn itself and what every part
uses: `engine`, `context`, `turn_setup`, `recording`, `turns`, `state`, `record_fields`, `strategies`, `artifacts`,
`observed`, `diagnostic_loop`, `session_title`, `kernel_replay`, `project_instructions`, `skill_draft`,
`usage_report`, and `phases/`.

## 3. Screens

`app/ui/` holds two kinds of modules, and every module must be listed as one of them
(`test_every_ui_module_is_classified`):

- **Shared UI** — `ui/shared/`, `ui/run_binding.py`, `ui/attention.py`, the chat feed, the builder conversation
  (`ui/components/agent_builder_chat.py`), model status, appearance editor, markdown and clipboard helpers.
  They depend on no screen.
- **Expert UI** — `ui/expert/`, the roster panel, sidebar, artifact viewer, workspace download, access token,
  graph canvas, persona and graph pages.

| Screen | May not import |
| :--- | :--- |
| `trial/` | `easy/`, the expert UI |
| `easy/` | `trial/pages/` (it may use the trial site's login, gate and models), the expert UI |
| Shared UI | `trial/`, `easy/`, the expert UI |
| Expert UI | `trial/`, `easy/` |

### 3.1. Screens do not touch the database

The modules that draw — all of `app/ui/`, `trial/pages/`, `trial/web.py` (the login form) and `easy/pages/` — import
neither SQLAlchemy nor `app.database` nor the trial and easy ORM modules (`trial/models.py`, `easy/models.py`).
An ORM class used only in a type annotation comes in under `TYPE_CHECKING`. The rule is in `test_layering.py`
(`VIEWS`, `DB_ACCESS`).

A screen reads and writes through a **controller**: an object that opens one DB session per screen action, calls
the repository functions and returns plain values (or ORM rows already loaded). Its constructor takes an optional
`session_factory`, which tests use to point it at another database. If it is left out, the controller uses the
app's database.

| Controller | Module | Covers |
| :--- | :--- | :--- |
| `SessionRecords` | `services/session_records.py` | a conversation: create, settings, tool rules, agent resync, redraw (`load`), the sidebar list, search, rename, delete, export, continue, side-window header, feed and artifacts, compare view, personas |
| `TurnRecords` | `services/turn_records.py` | a turn: unfinished turn, discard, fork, ledger edit, code versions, file changes and revert, rating, skill draft, speech retry target and comments, replay (`turn_recording.py`) |
| `UsageRecords` | `services/usage_records.py` | token and time reports for the usage panel and dialog |
| `TrialRecords` | `trial/records.py` | the trial site: visitor cookie and login, admin report, PIN, templates and copies, conversations, result and feedback |
| `EasyRecords` | `easy/records.py` | the easy screen: home lists, guest agents, agent choices, new run, opening a run |

The repository functions under them take `db` and stay public, so other services and tests can chain several in
one transaction. The shared turn controls take a `TurnRecords` (`resume_turn(runner, turns, …)`), and the expert
page hands its `TurnRecords` and `UsageRecords` to the components it builds (usage panel and dialog, turn changes
dialog, skill draft dialog). Controllers, not view models: NiceGUI does not bind a screen to a state object, the
screens keep their own state objects (`RosterState`), and what had to leave the screens was the database session.

A new conversation is made in one place, `services/new_session.py` (`add_new_session`), with a named
`SessionPreset` for what differs per entrance (`EXPERT`, `API`, `TRIAL`, `EASY_OWNER`, `EASY_GUEST`: questions,
AGENTS.md, locked participants, tool mode). `tests/test_new_session.py` allows `SessionModel(...)` only there and in
the two copy paths (`session_ops` continue, `session_fork`), and fails when a setting column is added without being
written by the factory.

### 3.2. Components, not mixins

The roster panel and the chat feed are assembled from objects that take what they need through their constructor.

```mermaid
flowchart TD
    Control["AgentRosterControl — control.py assembles"]
    Control --> Cards["AgentCardsComponent"]
    Control --> Admin["AgentAdminComponent"]
    Control --> Dialogs["AgentDialogs"]
    Control --> Mcp["McpPanelComponent"]
    Control --> Skills["SkillsPanelComponent"]
    Control --> Workspace["WorkspaceRowComponent"]
    Control --> Settings["SessionSettingsComponent · ToolRulesDialog"]
    Control --> Security["ToolSecurityDialog"]
    Control --> Graph["GraphRowComponent"]
    Cards & Admin & Dialogs & Mcp & Workspace & Settings & Graph --> Changes["RosterChanges — the steps of a change"]
    Admin & Dialogs & Mcp & Skills & Workspace & Settings & Security & Graph --> Reads["RosterReads — reads, locks"]
    Cards & Admin & Dialogs & Mcp & Skills & Security --> Writes["RosterWrites — named conf.json writes"]
    Admin --> Apply["RosterApply — apply, re-read, Notice"]
    Changes --> Reads
    Changes --> Apply
    Cards & Admin & Dialogs & Mcp & Workspace & Settings & Security & Graph & Changes --> State["RosterState — this conversation's values, no NiceGUI"]
```

| Roster piece | Holds |
| :--- | :--- |
| [state.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/state.py) `RosterState` | This conversation's values and the rules over them: who is on the roster, selection, speaking order, active count. |
| [roster_reads.py](file:///d:/MultiAgentDebateOrchestration/app/services/roster_reads.py) `RosterReads` | What the roster reads — `conf.json`, the agent pool, the MCP runtime of this workspace, skills, the library, the audit log — and the lock rules (`running_debate_lock_reason`, `agent_admin_lock_reason`). A read that fails returns an empty value, so the panel still draws. `conf_path()` is the file every roster read and write uses: the one the server loaded. |
| [roster_writes.py](file:///d:/MultiAgentDebateOrchestration/app/services/roster_writes.py) `RosterWrites` | Named `conf.json` writes, one per action on screen. A failure is an exception. |
| [roster_apply.py](file:///d:/MultiAgentDebateOrchestration/app/services/roster_apply.py) `RosterApply` | Turns a write's exception into a `Notice` (`write_conf`), applies the file to the running app (`apply_to_running_app`), and re-reads `conf.json` and `.env` (`reload_conf`, `reload_env`). |
| [changes.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/changes.py) `RosterChanges` | The steps around a change on screen: check the lock, write, apply, notify, redraw. Whom to redraw is a constructor callback. |
| [control.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/control.py) `AgentRosterControl` | Builds the components, connects them with callbacks and lays them out. The page reads values from `roster_control.state` and calls the few methods left on the control. |

`ChatFeed` ([feed.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/chat_feed/feed.py)) keeps the status bar, input bar, stop and abort,
and assembles `CardTimeline` (`cards.py` — the card ledger, streaming and reveal; one card is drawn by `speech_card.py`, updated by
`card_updates.py`, folded by `card_folding.py`, its tool accordions by `tool_cards.py`), `ApprovalCards` and `PlanApprovalCard` (`approvals.py`), `DecisionBar`
and `UnfinishedTurnBar` (`decisions.py`) and `MentionUpload` (`mentions.py`). Three screens use it, so its public
methods stay on `ChatFeed` and delegate to the pieces. What the feed asks back of its screen comes in one `FeedActions`
(`feed.py`, a dataclass of optional callbacks grouped by the piece that uses them); the constructor's other arguments
(`show_ledger_strip`, `group_rounds`, `link_citations`) only decide how it looks. A new callback is a field on
`FeedActions`; a screen that leaves it `None` does not get the button or card that needs it. `CardTimeline` owns the
message column, so `alive` is its answer.

What the feed draws for a debate event is decided once, in `ChatFeed.apply_run_event`: speech cards (stream start and
chunks, fallback badge, finished speech — `apply_speech_event` in `common.py`, shared with the read-only windows'
`apply_feed_event`), the cards that wait for an answer (limit bar, plan approval, tool approval) and the stop mark. The
expert, trial and beginner screens call it first and keep only their own status text, notices and step display, which
differ by audience. A new event that only changes the feed goes into `apply_run_event`, not into three screens.

Two rules hold this in place, both in `tests/test_layering.py`: components do not import each other (they may
import shared modules only, and the assembling file imports them all), and no class under `ui/components/` is a
mixin or has more than one base. To add something, put the value in `RosterState`, a read in `RosterReads`, a
`conf.json` write in `RosterWrites`, and pass a callback from `control.py` if another component must react. A
component takes only the services it calls (the agent cards take `RosterWrites` alone; `RosterChanges` takes
`RosterReads` and `RosterApply`). Tests hand a component a small stub service in every slot it takes ([tests/test_roster_components.py](file:///d:/MultiAgentDebateOrchestration/tests/test_roster_components.py),
[tests/test_feed_components.py](file:///d:/MultiAgentDebateOrchestration/tests/test_feed_components.py)); patching a
name happens in the module that looks it up: `get_debate_runner`, `get_agent_pool`, `scan_skills` in `roster_reads`,
the `*_conf_file` writers in `roster_writes`, `reload_agent_pool` and `reload_dotenv` in `roster_apply`, and
`get_config` and `get_runtime_pool` in both `roster_reads` and `roster_apply`. To point writes at another file, patch
`roster_reads.conf_path`; the other two call it through the module.

### 3.3. The expert page

`ExpertPage` ([ui/expert/page.py](file:///d:/MultiAgentDebateOrchestration/app/ui/expert/page.py)) builds the parts,
wires them, moves between conversations and keeps the layout. The rest is in objects that take the page and read its
parts, in the same composition style (no mixins):

| Object | Module | Does |
| :--- | :--- | :--- |
| `SessionView` | `session_view.py` | redraw one conversation (`load`), new conversation, save settings, tool rules and ledger edits, agent resync |
| `TurnControl` | `turn_control.py` | send, interject, stop, abort, the answers to limit, tool and plan approvals and questions, resume or discard an interrupted turn; the screen's `TURN_TEXTS` |
| `TurnTools` | `turn_tools.py` | the closing card's fork, skill draft, changed files and code versions |
| `Mentions` | `mentions.py` | @ suggestions, references and uploads (knows only the roster) |
| `SpeechRevisions` | `speech_revisions.py` | retrying, restoring and commenting one finished speech |
| `ExpertEventView` | `events.py` | one handler per debate event |

### 3.4. Turn controls shared by the three screens

Starting, resuming, stopping and answering a turn go through
[ui/shared/turn_controls.py](file:///d:/MultiAgentDebateOrchestration/app/ui/shared/turn_controls.py), so the three
screens cannot drift apart:

| Function | Does |
| :--- | :--- |
| `refuse_while_running` | The conversation is still running: say so and unlock the input. The expert screen calls it before saving its settings. |
| `start_turn` | Clear the interrupted-turn notice and start; on failure unlock the input and say why. Returns the run or `None`. |
| `resume_turn` | Check the interrupted turn is still the one clicked (else `on_stale`, or refresh the notice), resume it with its recorded prompt and workspace (the screen's workspace as fallback); on failure unlock and bring the notice back. Returns `(run, info)` or `None`. |
| `request_stop` | Ask the runner to stop; if nothing is running, release the feed's stopping state. |
| `answer_decision` | Hand the limit-bar answer over; a late one drops the bar and says so. |
| `answer_tool_approval`, `answer_plan_approval` | Hand an approval card's answer over; a stale one says so. |

What differs per screen is one `TurnTexts` (`TURN_TEXTS` in each screen's module; the expert screen's is in
`ui/expert/turn_control.py`): the sentences, the error and idle badges, and the notice position. Attaching the screen
to the run (`RunBinding.attach`) and the screen's own state (tabs, phase, counters, the MCP lock) stay in the screen,
after the helper returns. Tests: `tests/test_turn_controls.py`.

## 4. Where Shared Pieces Live

Each of these sits below every package that uses it, so no import cycle hides behind an import inside a function:

- **Event names** — `app/common/events.py`, not `orchestration/`: `agents/consultation.py` sends events too, and
  `agents/` may not import `orchestration/`.
- **Tool rule grammar** — `app/common/tool_rules.py`: `config/schema/tool_security.py` checks the rules in `conf.json`
  when it loads, `mcp/policy.py` judges calls with them, and `config/` may not import `mcp/`.
- **Reserved names and the data folder** — `app/common/names.py` (`ORCHESTRATOR_KEY`, `SKILL_TOOL_PREFIX`,
  `PEERS_TOOL_PREFIX`, `ASK_TOOL_PREFIX`, `TOOL_LOADING_PREFIX`, `RESERVED_SERVER_NAMES`) and `app/common/paths.py`
  (`PROJECT_ROOT`, `DATA_DIR`): `config/` checks `conf.json` with the names, and `common/` itself needs the data
  folder, so neither lives in `config/`. `app.config` does not export them. `RESERVED_SERVER_NAMES` is a mutable dict:
  `agents/host_tools.register_host_tool` adds plugin prefixes to it. No leaf may import `app.config`.
- **Model connection classification** — `agents/llm/connection.py`: used by `llm/caller.py`, `llm/fallback.py`,
  the model status check and its dialog.
- **Agent draft and plain-language catalog** — `agents/draft.py`, `agents/catalog.py`: the expert add-agent
  dialog and the beginner builder both use them, and neither screen may import the other. What belongs to the
  beginner pages alone (demo agent, example tasks, visitor limits, saving a visitor's agent) stays in `easy/`.
- **A new conversation** — `services/new_session.py` (§3.1).
- **Roster rules** — `services/roster_reads.py`, `roster_writes.py`, `roster_apply.py`: services above the engine,
  so they can see the runner, the MCP pool, the agent pool and the config; the layering test keeps them free of
  NiceGUI.

## 5. Code Rules

### 5.1. Moved names are not re-exported

When a function or class moves, every import of it — test `patch` targets included — changes in the same
commit, and the old module does not re-export it or keep an alias. MADO has not been released, so there is no
outside caller to keep working. The names pinned by `tests/test_public_surface.py` (§7.1) are a public API for the
MADOWarGame driver: they move only in a commit that comes with the matching patch to the driver. Revisit this rule
when MADO starts being deployed.

A package `__init__` does not re-export its modules' names, except where it is the package's public face:
`app.config` (the config API), `config/editors/` (the writers `app.config` exports) and `mermaid/` (its four names).
The screen packages `trial/` and `easy/` (and their `pages/`) keep only their setup function there; the other
`__init__` files hold a docstring.

### 5.2. Process-wide objects, no service container

Each process-wide object is created and owned by its own `get_*()` on first use (`get_config`, `get_debate_runner`,
`get_runtime_pool`, …); tests and the MADOWarGame driver call those names. They are not gathered into a container.
`lifespan` fixes the start order in one place and `app/main.py` describes it, including that the DB engine is bound
to the address of its first caller ([Overview §4.1](file:///d:/MultiAgentDebateOrchestration/wiki/architecture/overview.md)).

### 5.3. `LLMCaller`: one class across several files, one extension point

`LLMCaller` ([agents/llm/caller.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/caller.py)) is split by
concern into mixins (`request` · `recovery` · `tool_calls` · `loop` in `agents/llm/`), and the class stays one object.
A new method goes into the file of its concern. This is the one mixin class left; components elsewhere are composed
(§3.2).

`complete_request` is the one method a subclass may override: it sends one request and returns
`(message, finish_reason)`, streams through `emit_chunk` without repeating text, and raises on a connection failure
(the fallback decision stays in `call_agent`). Queues, timing, the tool loop, fallback and recording run around it, so
a replacement still takes the real path. The MADOWarGame driver, the bench's `--dry-run`, the real-LLM harness and the
test doubles replace the model this way. The mixins and other methods are internal.

### 5.4. Exception categories

Exceptions are grouped by **who fixes it and how a screen or the API answers**, not by module. A handler catches a
category, never `ValueError` or `RuntimeError`: those are also what a bug raises (`int("x")`, a wrong attribute), and
catching them would show a bug to the person as a "fix your input" notice, or hide it in a warning line.

```text
app/common/errors.py   (a leaf: imports nothing from app)
MadoError                         str(e) is the Korean sentence the screen shows (user_message)   notice     API
├── UserInputError       the person fixes the input or request                                   warning    400
│   └── NotFoundError    what was asked for does not exist (a conversation)                      warning    404
├── StateConflictError   not possible in the current state                                       warning    409
├── ConfigError          conf.json or .env cannot be read or validated                           negative   500
└── ExternalServiceError an LLM endpoint or the decision model failed (agents.connection.classify) negative 502
                         a MadoError outside the categories                                      negative   500
```

| Category | Classes |
| :--- | :--- |
| `UserInputError` | `LibraryError`, `SkillError`, `TemplateError`, `SaveRefused`, `LedgerEditError`, `SpeechCommentError`, `SpeechRetryError`, `ForkError`, `WorkspacePathError`, `WorkspaceDownloadError`, `GraphTurnError`, `ConfigEditError` |
| `StateConflictError` | `PersonasLockedError`, `RuntimeCapacityError` (and `RuntimeWaitAborted`) |
| `ExternalServiceError` | `LLMUnavailableError`, `DecisionHTTPStatusError` |
| `MadoError` directly | `MCPToolError` (not a failure: an observation handed back to the model) |
| not a `MadoError` | `PlanApprovalExpired` — the end of a wait, not an error; the turn stays as an interrupted one |

Each category carries `notice_type` and `http_status` as class attributes; a class under a category does not set its
own. One place turns them into an answer for each surface:

| Surface | Where | What it sends |
| :--- | :--- | :--- |
| Screens | [ui/shared/notices.py](file:///d:/MultiAgentDebateOrchestration/app/ui/shared/notices.py) `notify_error` | `ui.notify(user_message, type=notice_type)`; the screen picks only position, `multi_line`, a prefix, or its own sentence (`message=`) |
| REST API | `services/api.py` `_error` | `{"error": user_message}` with `http_status` |
| MCP server | `services/mcp_server.py` `_error` | `{"error": user_message, "http_status": …}` (`status` is the turn's own state in these tools) |

- `services/headless.py` raises `UserInputError`, `NotFoundError` or `StateConflictError`; the API and MCP handlers
  catch `MadoError`, so a category raised deeper (an LLM endpoint, a broken `conf.json`) answers with its status and
  sentence.
- `config/editors/` raises `ConfigEditError`. A rule or decision backend that fails the schema's own check (which must
  raise `ValueError` for Pydantic) is turned into one there, and so is a number field that is not a number and an
  agent block that fails validation before it is written. `RosterApply.write_conf` shows a `UserInputError` as a
  warning without a stack trace; any other failure stays an error with the trace in the log.
- The config loader raises `ConfigError` for a missing or unreadable file, broken JSON and a failed validation (the
  `ValidationError` stays as `__cause__`); `get_config(reload=True)` keeps the config in use when it fails.
- The approval cards' input errors raise `UserInputError` from `gates/control.py`.
- The other `raise ValueError` with a sentence for a person (resuming a turn in `engine.py`, `skill_draft`, graph files)
  are caught by broad handlers that show the message as it is; they move to a category when their handler is touched.

`tests/test_errors.py` pins each class to its category, checks that none of them is also a `ValueError` or
`RuntimeError`, and checks the three surfaces. Broad `except` is counted (§7.4).

### 5.5. Reads of the global config

`get_config()` returns the one process-wide config; a call to it is a dependency no constructor or argument shows.
New code takes the values it needs as arguments. The calls that remain on the engine side have a reason, and each
file's count is pinned (§7.5):

| Kind | Where | Why it reads the global config |
| :--- | :--- | :--- |
| App-wide settings read **now** | `gates/tool_gate` (tool security), `gates/plan_gate`, `project_instructions`, `llm/tool_calls` (outside sources), `llm/tool_compaction`, `llm/tool_loading`, `llm/gate` (`llm_concurrency`), `mcp/manager`, `mcp/pool`, `mcp/protected`, `host_tools` (MCP server names) | Changing them during a conversation must apply from the next judgement on: the docstrings say "지금의 conf.json". A config fixed at turn start would delay "always allow" or a stricter mode to the next turn. |
| Building or editing what the whole app shares | `agents/pool`, `database/session` (engine address), `workflow_builder`, `agents/draft` (key uniqueness) | They own the process-wide objects, or check against everything in `conf.json`. |
| Config as an argument, the global as fallback | `llm/fallback`, `models/check`, `models/status`, `agents/skills` | `config or get_config()`: callers and tests already pass it in. |
| Inside a turn, beside the session snapshot | `phases/graph` (disabled agents in `conf.json`, next to the frozen roster), `phases/retry` (the global `llm` connection for a retry with another model) | Both add to the session's own values; neither replaces them. |

No call reads an agent's persona or connection from the global config where the conversation's snapshot
(`agents/personas.py`, `frozen_agents`) should be used. A new reason to read the current `conf.json` goes into the
list with the reason in the commit message.

## 6. Known Violations

`KNOWN_VIOLATIONS` in `tests/test_layering.py` lists imports that were knowingly left in place. It is empty. An entry
that is fixed but left in the list also fails the test, so the list can only shrink.

## 7. Tests That Hold These Rules

Besides `tests/test_layering.py` (§1–§3, §6):

### 7.1. Public surface

[tests/test_public_surface.py](file:///d:/MultiAgentDebateOrchestration/tests/test_public_surface.py) pins what code
outside this repository relies on. The MADOWarGame driver (`wargame/driver/mado_bridge.py`, `fake_brain.py`,
`mado_host.py`, `whatif.py`, and its tests `test_mado_profile.py`, `test_precheck.py`) uses MADO without changing it.
Last checked against MADOWarGame commit `26ece8a`.

| What the driver relies on | Where in MADO |
| :--- | :--- |
| Subclassing `LLMCaller` at `complete_request` and `emit_chunk`; the ledger and summary prompt markers | `agents/llm/caller.py`, `orchestration/memory/context_memory.py` |
| Building the engine, swapping `engine.llm_caller`, `engine.session_factory`, `run_turn`, the runner's `start` and `TurnRun` (`task`, `status`, `error`, `user_prompt`, `messages`) | `orchestration/engine.py`, `run/runner.py`, `run/turn_run.py` |
| What a turn returns: `DebateState` (`messages`, `turn_message_start`, `failed_agent_keys`, `tool_records`, `usage.as_meta()`), `DebateMessage` fields, `turns.failed_agents` | `orchestration/state.py`, `turns.py` |
| Config: `get_config(reload, config_path)`, `RootConfig` (`app`, `agents`, `tool_security.mode`, `tool_loading.enabled`), `AgentConfig.enabled`·`decision_llm`, `DecisionLLMConfig` (`enabled`, `is_live`, `backend`), the connection fields of `config_snapshot_of` | `config/`, `agents/personas.py` |
| Rows it writes or reads directly: `SessionModel`, `SessionAgentModel`, `MessageModel`, `TurnModel` columns, `TURN_COMPLETED`; strategy names `sequential_debate`, `graph_debate` | `database/models.py`, `orchestration/strategies.py` |
| Graph files it writes into `graphs_dir()`, and the behaviour they depend on: `parse_graph`, `validate_graph`, `GraphScheduler`, `GraphRunner.heading_to_end` (ADR-048) | `common/graph_store.py` (folder only), `orchestration/graphs/graph.py`, `orchestration/graphs/graph_files.py` (reading), `phases/graph.py` |
| Connection check (ADR-054): `targets_for_agents`, `check_target`, `format_profile`, `save_profile`, `ModelProfile`, `CheckResult` | `agents/models/check.py` (the result names are defined in `check_profile.py` and re-exported here) |
| The staff's scale question: `DecisionCaller().evaluate`, `DecisionQuestion`, `DecisionResponse` | `agents/llm/decision.py` |
| Branch games: `fork_session(db, session_id, turn_id)`, `compare_url` | `services/session_fork.py`, `common/routes.py` |
| Starting MADO: `app.main.server` and its lifespan, `start()` with `--config --host --port --no-reload`; the event name `message_added` | `main.py`, `common/events.py` |
| **Text and screen shape**: the synthesis prompt contains "final consensus report" (the fake LLM recognises the synthesis step by it; it was "최종 합의 보고서" before 2026-12-19; the driver's `fake_brain.py` follows it since `26ece8a`); the selected sidebar card is a `ui.card` with `border-indigo-400` around a `ui.label` holding the title (`HostedMado._follow` clicks it, and stops following without an error if it is not found) | `phases/synthesis.py`, `ui/components/sidebar.py` |

A module in this table moves only together with a patch to the driver, tested against the driver's own tests (§5.1).

### 7.2. Module size

[tests/test_module_size.py](file:///d:/MultiAgentDebateOrchestration/tests/test_module_size.py): a module under `app/`
may not pass 1,000 lines. The files already over it are listed with their current length in `OVERSIZED`, and may not
grow past that number. The list only shrinks: a file that gets shorter must have its number lowered, and one that
drops under 1,000 lines leaves the list. A listed file that has to grow either gets split or has its number raised
in the same commit, with the reason in the commit message.

| File | Lines | Why it is still whole |
| :--- | ---: | :--- |
| `mcp/policy.py` | 1,063 | A pure judgement module: everything it decides on comes in as arguments. Only the rule grammar moved out (§4). |

### 7.3. Function complexity

[tests/test_function_complexity.py](file:///d:/MultiAgentDebateOrchestration/tests/test_function_complexity.py): no
function under `app/` passes CC 20, and the ones already over it, listed in `COMPLEX` (keys `app/path.py:Class.method`),
do not grow. CC counts branches — `if`, loops, `except`, `with`, comprehensions, boolean operators — plus one; a
nested function is counted on its own. A listed function that becomes simpler must have its number lowered in the same
commit and leaves the list at the limit; one that has to grow gets split, or its number is raised with the reason in
the commit message.

### 7.4. Broad `except`

[tests/test_broad_except.py](file:///d:/MultiAgentDebateOrchestration/tests/test_broad_except.py): no new file catches
`Exception`, `BaseException` or everything (a bare `except:`, also inside a tuple), and the files listed in `BROAD` do
not gain one. A file that loses one must have its number lowered. Failures a screen or the API answers are caught by
category (§5.4).

### 7.5. Global config reads

[tests/test_global_config_reads.py](file:///d:/MultiAgentDebateOrchestration/tests/test_global_config_reads.py): no new
engine-side file (`orchestration/`, `agents/`, `mcp/`, `database/`) calls `get_config()`, and the files listed in
`GLOBAL_READS` do not call it more often. A count that drops must be lowered (§5.5).

### 7.6. Events

[tests/test_events.py](file:///d:/MultiAgentDebateOrchestration/tests/test_events.py): event names are written only as
`EventType` members, every member is sent somewhere, and the snapshot reducers handle only known events.
