# Module Boundaries

Which part of `app/` may import which. The rules are not a convention to remember — they are checked on
every test run by [tests/test_layering.py](file:///d:/MultiAgentDebateOrchestration/tests/test_layering.py),
which reads every module's imports with `ast` (imports inside functions included, `TYPE_CHECKING` blocks
excluded) and fails on a new import that goes the wrong way.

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
| Services above the engine | `services/` (`api`, `bench`, `code_versions`, `diagnostics`, `export`, `headless`, `mcp_server`, `feed_messages`, `modelcheck`, `new_session`, `plugins`, `session_fork`, `session_ops`, `session_records`, `turn_records`, `usage_records`) | screens, `app.main` |

The engine side (`orchestration/`, `agents/`, `mcp/`, `database/`, `config/`) may use leaves and engine support,
never a service. `services/plugins.py` is one of the services: it registers into `orchestration/` and `agents/`, and
the engine side only sees what was registered ([Host Tools and Plugins](../agents/host-tools.md)).

`workdir/` is the agents' workspace tools. It is not called `workspace/` because that name is the agents' working
folder itself: `.gitignore` and both packagers leave out every directory of that name.

Until 2026-12-17 these modules sat directly under `app/`, kept there because the MADOWarGame driver imported some of
them by path (§5). They moved into the packages above together with a patch to the driver (§6.16).

`common/graph_store.py` holds only `graphs_dir()`, the folder the driver writes graph files into. Reading, writing and
listing graph files is in [orchestration/graphs/graph_files.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/graphs/graph_files.py),
which looks the folder up through `graph_store.graphs_dir` on every call, so a test that swaps that function still
moves every read and write. Before this split the graph store imported `orchestration/` and was imported back by
the graph phase, a cycle hidden behind a function-level import.

## 2. Inside the Orchestration Package

`engine.py` only assembles. The services (`recording`, `speech`, `conversation`, `turn_setup`, `context`)
and the phase executors (`phases/`) share one `EngineContext` and never import the engine or the runner.
Before this split the phase executors called back into the engine 111 times, and the engine delegated
straight back to them.

What one turn carries through its phases is one `TurnScope` (`turn_setup.py`, next to `TurnSetup`): the DB session, the
turn state, the turn's setup, the stop/approval control and the event callback. The engine makes it when it opens or
resumes a turn (`_run_turn`, `_resume_turn`) and hands it to planning, debate, sub-debates, graph and parallel rounds,
synthesis and kernel replay. Values that live in the setup — orchestrator, participants, custom instructions, parallel
limit, the graph — are read from `scope.setup`, not passed beside it. Each step unpacks only what it uses on its first
line. Before 2026-12-17, 45 functions took `db`, `state` and `on_event` side by side, and run_graph took fourteen
arguments. The services below the phases (`recording`, `speech`, `conversation`) keep their `db=…, state=…` keywords:
they are also called outside a turn (speech retry, tests) and with a copied state (`prompt_state`, `view`).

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
| `TurnRecords` | `services/turn_records.py` | a turn: unfinished turn, discard, fork, ledger edit, code versions, file changes and revert, rating, skill draft, speech retry target and comments |
| `UsageRecords` | `services/usage_records.py` | token and time reports for the usage panel and dialog |
| `TrialRecords` | `trial/records.py` | the trial site: visitor cookie and login, admin report, PIN, templates and copies, conversations, result and feedback |
| `EasyRecords` | `easy/records.py` | the easy screen: home lists, guest agents, agent choices, new run, opening a run |

The repository functions under them take `db` and stay public, so other services and tests can chain several in
one transaction. The shared turn controls take a `TurnRecords` (`resume_turn(runner, turns, …)`), and the expert
page hands its `TurnRecords` and `UsageRecords` to the components it builds (usage panel and dialog, turn changes
dialog, skill draft dialog). A controller was chosen over a view model because NiceGUI does not bind a screen to a
state object. The screens already keep their own state objects (`RosterState`), and what needed to move was the
database session, not the state.

## 4. Known Violations

`KNOWN_VIOLATIONS` in the test lists imports that were knowingly left in place. It is empty. An entry that
is fixed but left in the list also fails the test, so the list can only shrink.

## 5. Related Contract Tests

- [tests/test_public_surface.py](file:///d:/MultiAgentDebateOrchestration/tests/test_public_surface.py) — what
  code outside this repository relies on. The MADOWarGame driver (`wargame/driver/mado_bridge.py`, `fake_brain.py`,
  `mado_host.py`, `whatif.py`, and its tests `test_mado_profile.py`, `test_precheck.py`) uses MADO without changing
  it. It changes only together with that driver. Checked against MADOWarGame commit `9e4ecf5` (2026-12-03); the
  paths below were moved on 2026-12-17 with the matching driver patches, MADOWarGame commits `497aa6f` (§6.16) and
  `ba6802d` (§6.19); the `LLMCaller` extension point was renamed with commit `d6bb4bd` (§6.21).

  | What the driver relies on | Where in MADO |
  | :--- | :--- |
  | Subclassing `LLMCaller` at `complete_request` and `emit_chunk`; the ledger and summary prompt markers | `agents/llm/caller.py`, `orchestration/memory/context_memory.py` |
  | Building the engine, swapping `engine.llm_caller`, `engine.session_factory`, `run_turn`, the runner's `start` and `TurnRun` (`task`, `status`, `error`, `user_prompt`, `messages`) | `orchestration/engine.py`, `run/runner.py`, `run/turn_run.py` |
  | What a turn returns: `DebateState` (`messages`, `turn_message_start`, `failed_agent_keys`, `tool_records`, `usage.as_meta()`), `DebateMessage` fields, `turns.failed_agents` | `orchestration/state.py`, `turns.py` |
  | Config: `get_config(reload, config_path)`, `RootConfig` (`app`, `agents`, `tool_security.mode`, `tool_loading.enabled`), `AgentConfig.enabled`·`decision_llm`, `DecisionLLMConfig` (`enabled`, `is_live`, `backend`), the connection fields of `config_snapshot_of` | `config/`, `agents/personas.py` |
  | Rows it writes or reads directly: `SessionModel`, `SessionAgentModel`, `MessageModel`, `TurnModel` columns, `TURN_COMPLETED`; strategy names `sequential_debate`, `graph_debate` | `database/models.py`, `orchestration/strategies.py` |
  | Graph files it writes into `graphs_dir()`, and the behaviour they depend on: `parse_graph`, `validate_graph`, `GraphScheduler`, `GraphRunner.heading_to_end` (ADR-048) | `common/graph_store.py` (folder only), `orchestration/graphs/graph.py`, `orchestration/graphs/graph_files.py` (reading), `phases/graph.py` |
  | Connection check (ADR-054): `targets_for_agents`, `check_target`, `format_profile`, `save_profile`, `ModelProfile`, `CheckResult` | `agents/models/check.py` |
  | The staff's scale question: `DecisionCaller().evaluate`, `DecisionQuestion`, `DecisionResponse` | `agents/llm/decision.py` |
  | Branch games: `fork_session(db, session_id, turn_id)`, `compare_url` | `services/session_fork.py`, `common/routes.py` |
  | Starting MADO: `app.main.server` and its lifespan, `start()` with `--config --host --port --no-reload`; the event name `message_added` | `main.py`, `common/events.py` |
  | **Text and screen shape**: the synthesis prompt contains "최종 합의 보고서" (the fake LLM recognises the synthesis step by it); the selected sidebar card is a `ui.card` with `border-indigo-400` around a `ui.label` holding the title (`HostedMado._follow` clicks it, and stops following without an error if it is not found) | `phases/synthesis.py`, `ui/components/sidebar.py` |

  A module in this table moves only together with a patch to the driver, tested against the driver's own tests
  (6.2, 6.16).
- [tests/test_module_size.py](file:///d:/MultiAgentDebateOrchestration/tests/test_module_size.py) — no module under
  `app/` passes 1,000 lines, and the ones already over it do not grow (§6.6).
- [tests/test_function_complexity.py](file:///d:/MultiAgentDebateOrchestration/tests/test_function_complexity.py) — no
  function under `app/` passes CC 20 (counted as in §6.11; a nested function is counted on its own), and the ones
  already over it, listed in `COMPLEX`, do not grow (§6.15).
- [tests/test_broad_except.py](file:///d:/MultiAgentDebateOrchestration/tests/test_broad_except.py) — no new file
  catches `Exception`, `BaseException` or everything, and the files listed in `BROAD` do not gain one (§6.10, §6.15).
- [tests/test_global_config_reads.py](file:///d:/MultiAgentDebateOrchestration/tests/test_global_config_reads.py) — no new
  engine-side file calls `get_config()`, and the files listed in `GLOBAL_READS` do not call it more often (§6.20).
- [tests/test_events.py](file:///d:/MultiAgentDebateOrchestration/tests/test_events.py) — event names are
  written only as `EventType` members, every member is sent somewhere, and the snapshot reducers handle only
  known events.

## 6. Decisions from the v1.4.1 Restructuring

The plan and its measurements are in `docs/refactoring-plan.md`. This section keeps the decisions a
maintainer needs when changing the code.

### 6.1. Behaviour changes that came with it

Only two; everything else was moved without changing behaviour.

- An MCP server that cannot start offers no tools; it used to register stand-in tools that reported invented
  successes. → [Resilience & Errors §3](file:///d:/MultiAgentDebateOrchestration/wiki/mcp/error-handling-resilience.md)
- The PairSlide integration is gone (PairSlide is discontinued). The guard that refuses writing `.pptx`,
  `.xlsx`, `.docx`, `.pdf` … with a text-writing tool stays: it prevents broken files and false "created"
  reports without PairSlide. → [Release Notes v1.4.1](file:///d:/MultiAgentDebateOrchestration/wiki/release-notes.md)

### 6.2. Moved names are not re-exported

When a function or class moves, every import of it — test `patch` targets included — changes in the same
commit, and the old module does not re-export it. MADO has not been released, so there is no outside caller
to keep working. The names pinned by `tests/test_public_surface.py` are a public API for the MADOWarGame
driver: they move only in a commit that comes with the matching patch to the driver (§6.16). Revisit this rule when MADO starts being deployed.

### 6.3. No service container

The plan proposed gathering the process-wide `get_*()` objects into one `AppServices`. It was not done. Each
`get_*()` already creates and owns its object on first use, tests and the MADOWarGame driver call those
names, and a container would give each object a second owner. Instead `lifespan` fixes the start order in
one place and `app/main.py` describes it, including that the DB engine is bound to the address of its first
caller ([Overview §4.1](file:///d:/MultiAgentDebateOrchestration/wiki/architecture/overview.md)).

### 6.4. One class across several files (mixins)

`LLMCaller` ([agents/llm/caller.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/caller.py)) is split by concern into mixins (`request` ·
`recovery` · `tool_calls` · `loop` in `agents/llm/`), and the class stays one object. The MADOWarGame driver subclasses
it and overrides `complete_request`, so that shape is part of the public surface. A mixin file cannot be read
or tested on its own, because it uses attributes that other files set. Put a new method in the file of its concern.

`AgentRosterControl` and `ChatFeed` used to be built the same way and were replaced by components: see 6.9.

### 6.5. Where shared pieces live

Each of these sits below every package that uses it, which is what removed the import cycles that had been
hidden by imports inside functions:

- **Event names** — `app/common/events.py`, not `orchestration/`: `agents/consultation.py` sends events too, and
  `agents/` may not import `orchestration/`.
- **Tool rule grammar** — `app/common/tool_rules.py`: `config/schema.py` checks the rules in `conf.json` when it
  loads, `mcp/policy.py` judges calls with them, and `config/` may not import `mcp/`.
- **Reserved names and the data folder** — `app/common/names.py` (`ORCHESTRATOR_KEY`, the host tool prefixes,
  `RESERVED_SERVER_NAMES`) and `app/common/paths.py` (`PROJECT_ROOT`, `DATA_DIR`): `config/` checks `conf.json` with
  the names, and `common/` itself needs the data folder, so neither lives in `config/` (§6.18).
- **Model connection classification** — `agents/llm/connection.py`: used by `llm/caller.py`, `llm/fallback.py`,
  the model status check and its dialog, which used to import each other.
- **Agent draft and plain-language catalog** — `agents/draft.py`, `agents/catalog.py`: the expert add-agent
  dialog and the beginner builder both use them, and neither screen may import the other. What belongs to the
  beginner pages alone (demo agent, example tasks, visitor limits, saving a visitor's agent) stays in `easy/`.
- **A new conversation** — `services/new_session.py` (`add_new_session`). The expert screen, the headless API,
  the trial and the beginner screens each wrote their own `SessionModel(...)`, leaving some setting columns to the column
  default, so the entrances differed silently and a new column had to be found in four places. What differs per
  entrance is a named `SessionPreset` (`EXPERT`, `API`, `TRIAL`, `EASY_OWNER`, `EASY_GUEST`: questions, AGENTS.md,
  locked participants, tool mode). `tests/test_new_session.py` allows `SessionModel(...)` only there and in the two
  copy paths (continue, fork), and fails when a setting column is added without being written by the factory.
- **Roster rules** — `orchestration/roster_service.py`: the lowest layer that can see the runner, the MCP pool,
  the agent pool and the config, and one the layering test keeps free of NiceGUI.

### 6.6. Files left whole

A module under `app/` may not pass 1,000 lines. The files already over it are listed with their current length in
`OVERSIZED` in [tests/test_module_size.py](file:///d:/MultiAgentDebateOrchestration/tests/test_module_size.py), and
may not grow past that number. Like `KNOWN_VIOLATIONS`, the list only shrinks: a file that gets shorter must have its
number lowered, and one that drops under 1,000 lines leaves the list. A listed file that has to grow either gets split
or has its number raised in the same commit, with the reason in the commit message.

Listed on 2026-12-16:

| File | Lines | Why it is still whole |
| :--- | ---: | :--- |
| `config/schema.py` | 1,108 | The Pydantic models of `conf.json`. Grew past the limit after v1.4.1; not yet reviewed for a split (by section is the obvious cut). |
| `mcp/policy.py` | 1,063 | A pure judgement module: everything it decides on comes in as arguments. Only the rule grammar moved out (6.5). |
| `orchestration/speaking/speech.py` | 1,026 | `SpeechRunner` after the split of 6.8. Grew past the limit afterwards; not yet reviewed. Two lines on 2026-12-17 from the import splits of §6.18 and §6.19. |

`ui/components/chat_feed/cards.py` (1,070 lines) was split the same day instead of being listed (§6.9).
`config/editors.py` was listed at 1,132 lines and split into a package later the same day (§6.13).
`export_mermaid.py` was listed at 1,651 lines and split into a package on 2026-12-17 (§6.14), now `mermaid/`.
`security.py` and `mermaid_lint.py` (now `common/security.py`, `mermaid/lint.py`) were under 1,000 lines and in no import cycle, so the v1.4.1 restructuring left them out.

### 6.7. Planned but not done

The first two were decided against on 2026-10-24 and reversed on 2026-10-30, when the cost of keeping them
(6.4 as it then was) came up again ([ADR-032](../../lectures/05-adr/ADR-032-compose-roster-and-feed.md)).

| Plan item | State |
| :--- | :--- |
| Move the agent draft and catalog out of the screens (P4) | Done 2026-10-30. `agents/draft.py`, `agents/catalog.py`; the builder conversation is `ui/components/agent_builder_chat.py` and `FormBuilderChat` moved into the roster. The expert UI may no longer import `easy/`. |
| Move applying roster changes to `conf.json` and the lock rules into a service without NiceGUI (P5) | Done 2026-10-30. `orchestration/roster_service.py` (`RosterService`), tested with a temporary `conf.json` in `tests/test_roster_service.py`. |
| Make `agents/llm.py` an `agents/llm/` package (P6) | First done as sibling modules (`llm_request`, `llm_recovery`, …) so the driver's import path stayed. Done as a package on 2026-12-17 (§6.16), with the driver patched. |

### 6.8. The two longest functions, split (2026-10-24)

After the restructuring, the two longest functions on the speaking path were still whole:
`_run_litellm_loop` (400 lines) and `SpeechRunner.speak` (383 lines, the old `engine._speak`). Both were
split into steps with behaviour unchanged.

- **Tool loop** — moved to `agents/llm_loop.py` (now `agents/llm/loop.py`, `ToolLoopMixin`) first, in a commit that only moves, so
  `llm.py` stays under 1,000 lines (974 → 460). Its eleven local variables became one `ToolLoop`, which is
  also the checkpoint format. Steps: [LLM Integration §2](file:///d:/MultiAgentDebateOrchestration/wiki/agents/llm-integration.md).
- **Speech** — `speak()` keeps its signature and reads as receive → record → publish. The closures that
  shared its local variables became two small classes: `_ChunkStream` (batching stream chunks) and `_Speech`
  (the speech's id, tool records, draft and the callbacks handed to the tool loop).
- **Unchanged for the MADOWarGame driver**: `LLMCaller` in `app/agents/llm/caller.py`, `complete_request`
  and `emit_chunk` (checked by `tests/test_public_surface.py` and the driver's own tests).

How the absence of a behaviour change was checked:

1. **Branch tests first.** `tests/test_speech_edges.py` pins eight branches no test went through
   (a failing checkpoint, a widened context window, wrap-up at the context limit, a broken budget arbiter,
   trimmed-context events, a failing draft save, a failing post-process, a tool record saved with the
   speech). It was committed and passing before any code moved.
2. **Golden master.** Scripted scenarios — 21 for the loop, 19 for the speech — recorded everything that
   leaves each function: every message sent to the model, tool choice, chunks, callbacks, checkpoints,
   events, DB rows, the returned value or exception. The recordings after the move and after each split
   were byte-for-byte identical to the one before. Together with the test suite, these scenarios executed
   every statement of both functions before the split, and of every new step after it.
3. The full test suite and the MADOWarGame driver tests.

### 6.9. Roster and feed as components (2026-10-30)

The mixins of 6.4 shared one object's attributes, so no file could be read or tested alone, and a name imported
by several files had to be replaced in each of them. Both classes are now assembled from objects that take what
they need through their constructor.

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
    Cards & Admin & Dialogs & Mcp & Skills & Workspace & Settings & Security & Graph --> Service["RosterService — conf.json, locks, no NiceGUI"]
    Changes --> Service
    Cards & Admin & Dialogs & Mcp & Workspace & Settings & Security & Graph & Changes --> State["RosterState — this conversation's values, no NiceGUI"]
```

| Roster piece | Holds |
| :--- | :--- |
| [state.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/state.py) `RosterState` | This conversation's values and the rules over them: who is on the roster, selection, speaking order, active count. |
| [roster_service.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/roster_service.py) `RosterService` | The roster's only way out: named `conf.json` writes, applying them to the running app, re-reading the file, the lock rules. Results come back as `Notice`. |
| [changes.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/changes.py) `RosterChanges` | The steps around a change on screen: check the lock, write, apply, notify, redraw. Whom to redraw is a constructor callback. |
| [control.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/control.py) `AgentRosterControl` | Builds the components, connects them with callbacks and lays them out. The page reads values from `roster_control.state` and calls the few methods left on the control. |

`ChatFeed` ([feed.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/chat_feed/feed.py)) keeps the status bar, input bar, stop and abort,
and assembles `CardTimeline` (`cards.py` — the card ledger, streaming and reveal; one card is drawn by `speech_card.py`, updated by
`card_updates.py`, folded by `card_folding.py`, its tool accordions by `tool_cards.py`), `ApprovalCards` and `PlanApprovalCard` (`approvals.py`), `DecisionBar`
and `UnfinishedTurnBar` (`decisions.py`) and `MentionUpload` (`mentions.py`). Three screens use it, so its public
methods stay on `ChatFeed` and delegate to the pieces. What the feed asks back of its screen comes in one `FeedActions`
(`feed.py`, a dataclass of optional callbacks grouped by the piece that uses them); the constructor's other arguments
(`show_ledger_strip`, `group_rounds`, `link_citations`) only decide how it looks. Before 2026-12-17 the constructor took
34 keyword arguments of both kinds. A new callback is a field on `FeedActions`; a screen that leaves it `None` does not
get the button or card that needs it. `CardTimeline` owns the message column, so `alive` is its
answer.

What the feed draws for a debate event is decided once, in `ChatFeed.apply_run_event`: speech cards (stream start and
chunks, fallback badge, finished speech — `apply_speech_event` in `common.py`, shared with the read-only windows'
`apply_feed_event`), the cards that wait for an answer (limit bar, plan approval, tool approval) and the stop mark. The
expert, trial and beginner screens call it first and keep only their own status text, notices and step display, which
differ by audience. A new event that only changes the feed goes into `apply_run_event`, not into three screens.

Two rules hold this in place, both in `tests/test_layering.py`: components do not import each other (they may
import shared modules only, and the assembling file imports them all), and no class under `ui/components/` is a
mixin or has more than one base. To add something, put the value in `RosterState`, the outside call in
`RosterService`, and pass a callback from `control.py` if another component must react. Tests hand a component a
small stub service ([tests/test_roster_components.py](file:///d:/MultiAgentDebateOrchestration/tests/test_roster_components.py),
[tests/test_feed_components.py](file:///d:/MultiAgentDebateOrchestration/tests/test_feed_components.py)); patching a name happens in one module,
`roster_service`, so `tests/roster_patch.py` is gone.

How the absence of a behaviour change was checked:

1. **Golden master through the browser's view.** Before any code moved, a script drew the real panels, clicked
   buttons found by their text or icon and fired the same events a browser sends, then recorded everything visible
   from outside: the element tree the browser receives, `conf.json` after each step, notifications, navigation,
   JavaScript sent, callbacks and state. 34 roster scenarios (157 steps) and 16 feed scenarios (130 steps) reached
   about 95% of the statements of both packages. The recordings after the move were identical except for one prop:
   the MCP add button no longer carries `disable: false`, because a disable and enable around a synchronous write
   (invisible to the browser) was removed.
2. The full test suite, unchanged in what it asserts.
3. The real app in a browser with a temporary config, database and a fake LLM: selection, add-agent with the builder
   dialog, a full turn through plan approval to conclusion, the lock during it, reload, resync, graph strategy,
   and `/trial/easy/build`.

### 6.10. Exception categories (2026-12-16)

Exceptions are grouped by **who fixes it and how a screen or the API answers**, not by module. A handler catches a
category, never `ValueError` or `RuntimeError`: those are also what a bug raises (`int("x")`, a wrong attribute), and
catching them showed a bug to the person as a yellow "fix your input" notice, or hid it in a warning line.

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
| `UserInputError` | `LibraryError`, `SkillError`, `TemplateError`, `SaveRefused`, `LedgerEditError`, `SpeechCommentError`, `SpeechRetryError`, `ForkError`, `WorkspacePathError`, `WorkspaceDownloadError`, `GraphTurnError` |
| `StateConflictError` | `PersonasLockedError`, `RuntimeCapacityError` (and `RuntimeWaitAborted`) |
| `ExternalServiceError` | `LLMUnavailableError`, `DecisionHTTPStatusError` |
| `MadoError` directly | `MCPToolError` (not a failure: an observation handed back to the model) |
| not a `MadoError` | `PlanApprovalExpired` — the end of a wait, not an error; the turn stays as an interrupted one |

`tests/test_errors.py` pins each class to its category and checks that none of them is also a `ValueError` or
`RuntimeError`.

Steps:

1. The categories, and the existing classes moved under them. Before the move, every `except ValueError` /
   `except RuntimeError` in `app/` was checked for a call that could raise one of these classes; there was none.
2. `config/editors.py` raises `ConfigEditError` (a `UserInputError`) instead of `ValueError`; a rule or decision backend
   that fails the schema's own check (which must raise `ValueError` for Pydantic) is turned into one there, and so is
   a number field that is not a number and an agent block that fails validation before it is written. The model
   and decision pickers raise `UserInputError`, and the dialogs that showed their message catch it.
   `RosterService.write_conf` shows a `UserInputError` as a warning without a stack trace; any other failure stays an
   error with the trace in the log.
3. `ConfigError` from the config loader: `read_conf_file` and `load_config` raise it for a missing or unreadable
   file, broken JSON, and a failed validation (the `ValidationError` stays as `__cause__`); `get_config(reload=True)`
   keeps the config in use when it fails. `RosterService` catches `ConfigError` instead of `Exception` where it only
   guarded against a broken `conf.json` (agent and tool-security reads, the MCP fingerprint, and `reload_conf`, which
   now logs it as a warning without a stack trace). The trial templates, the workflow builder, the skill draft dialog
   and the easy builder name it next to the categories they already caught. The broad catches that also guard a
   running MCP runtime or the skill folder (`mcp_view`, `runtime_status`, `skills_view`) stay as they were.

4. **The category decides the answer (2026-12-17).** Each category carries `notice_type` and `http_status` as class
   attributes (the table above); a class under a category does not set its own. One place turns them into an answer
   for each surface:

   | Surface | Where | What it sends |
   | :--- | :--- | :--- |
   | Screens | [ui/shared/notices.py](file:///d:/MultiAgentDebateOrchestration/app/ui/shared/notices.py) `notify_error` | `ui.notify(user_message, type=notice_type)`; the screen picks only position, `multi_line`, a prefix, or its own sentence (`message=`) |
   | REST API | `services/api.py` `_error` | `{"error": user_message}` with `http_status` |
   | MCP server | `services/mcp_server.py` `_error` | `{"error": user_message, "http_status": …}` (`status` is the turn's own state in these tools) |

   - `HeadlessError(status, message)` is gone. `services/headless.py` raises `UserInputError`, `NotFoundError` or
     `StateConflictError`; the API and MCP handlers catch `MadoError`, so a category raised deeper (an LLM endpoint,
     a broken `conf.json`) now answers 502 or 500 with its sentence instead of escaping as an unhandled 500.
   - `GET /api/sessions/{id}/personas` answers a missing conversation like the other routes: `{"error": …}` with 404
     (it was `{"detail": "session not found"}`).
   - Every screen handler that caught a category now calls `notify_error` (21 places in 15 files). Colours that were
     chosen by hand change where they disagreed with the category: a locked persona (`PersonasLockedError`) and a
     wrong trial template (`TemplateError`) were red and are now yellow warnings.
   - The approval cards' input errors (an empty or too narrow remembered scope, a revise request without a comment,
     an approval with one) raise `UserInputError` from `gates/control.py` instead of `ValueError`, so
     `turn_controls` no longer catches `ValueError`.
   - `tests/test_errors.py` pins the table, that every class answers like its category, and the three surfaces.

The other `raise ValueError` with a sentence for a person (resuming a turn in `engine.py`, `skill_draft`, graph files)
are caught by broad handlers that show the message as it is; they move to a category when their handler is touched.
The broad `except` that are left are counted per file and may not grow
([tests/test_broad_except.py](file:///d:/MultiAgentDebateOrchestration/tests/test_broad_except.py), §6.15).

### 6.11. Five complex functions above the engine, split (2026-12-16)

The v1.4.1 work tidied the engine's parts; the services above it and the config editors kept a few long,
branchy functions. Five were split into named steps with behaviour unchanged, one commit each.
"CC" counts branches (`if`, loops, `except`, `with`, comprehensions, boolean operators) plus one.

| Function | Before | Steps now | Largest step |
| :--- | :--- | :--- | :--- |
| `session_fork.fork_session` | 169 lines, CC 58 | `_plan_fork` (a `_ForkPlan`: kept rows, id map, boundary), `_fork_workspace`, `_forked_session`, one `_copy_*` per row kind, in the old `db.add` order | CC 16 |
| `export.build_session_markdown` | 146 lines, CC 60 | `_settings_table`, `_debate_section` → `_speech_block` (`_speech_header`, `_speech_notes`), `_orphan_tool_section`, `_artifact_section` | CC 14 |
| `config.editors.set_agent_model_settings_in_conf_file` | 98 lines, CC 45 | `_require_known`, `_apply_system2`, `_apply_decision_llm` (`_merged_decision_values`, `_drop_new_default_numbers`, `_has_custom_decision`) | CC 8 |
| `OrchestratorEngine._resume_turn` | 161 lines, CC 38 | `_rebuild_turn`, `_reopen_turn`, `_take_resume_drafts`, `_continue_debate` | CC 11 |
| `SynthesisPhaseExecutor.conclude` | 193 lines | `_enter_synthesis`, `_write_synthesis`, `_record_artifacts`, `_finish_turn` (`_judge_outcome`, `_turn_completed_event`) | CC 8 |

How the absence of a behaviour change was checked — a golden master per function, recorded before and after
and compared byte for byte (ids, times and temporary paths normalised):

- **fork** — a source conversation with every row kind (four turns, notes between turns, revert notes, tool
  rows, comments, ledger revisions including a retry after the boundary, artifacts, personas), forked at each
  turn and at missing ids; every row of the new conversation.
- **export** — 96 inputs: six strategies (parallel, graph, drawn graph, an old name, none) × graph ×
  speeches × tool records × artifacts.
- **model settings** — 2,738 inputs over the file's `decision_llm`, the global switch, the form values,
  key clearing and System 2 fields; the resulting agent block or the exception.
- **resume and conclude** — a pytest plugin wrapped the method and recorded every event and the final state
  while the test files that reach it ran (52 resumes in 14 files, 402 conclusions in 72 files).

The model-settings recording found 195 inputs where a non-number or a failed agent validation still left the
editor as a bare `ValueError` or `ValidationError`; they now raise `ConfigEditError` (§6.10, its own commit).

Still long or branchy: `export_mermaid._convert_class_diagram` (CC 55), the trial pages' `build_start` /
`build_edit` (CC 41–44), `graph.validate_graph` (42), `diagnostic_loop.collect_round_attempts` (42),
`approvals.set_plan_approval` (41), `agent_dialogs.open_model_settings` (192 lines, CC 40),
`synthesis.build_synthesis_prompt` (CC 35), `editors._new_agent_block` (CC 32).

### 6.12. The remaining long functions, split (2026-12-16)

The functions listed at the end of §6.11 were split in the same way: behaviour unchanged, one commit per
function (the two trial pages one each). Two things were left out on purpose. The StarUML project wrapper
of the class diagram stays separate from the other converters. The trial pages' entry check (trial off →
visitor → login redirect) stays inline in each page and is not shared yet. Since §6.15 a test caps function
complexity.

| Function | Before | Steps now | Largest step |
| :--- | :--- | :--- | :--- |
| `export_mermaid._convert_class_diagram` | 281 lines, CC 55 | `_parse_class_lines` (`_ensure_class`, `_relation_from_match` → `_relation_kind`, `_aggregation`), `_layout_classes`, `_class_element`, `_relation_element` (`_association_end`, `_edge_label`), `_class_view`, `_relation_view`, `_class_project_json` | CC 7 (body) |
| trial `build_start` (page `trial_start`) | 141 lines, CC 34 | `_template_heading`, `_input_card` → `_input_field`, `_participant_grid`, `_strategy_panel`, `_start_row` (`_show_problems`, `_launch_debate`) | CC 9 |
| trial `build_edit` (page `trial_edit`) | 152 lines, CC 16 + 7 inner functions | `_load_copy`, `_basics_card`, `_ParticipantEditor` (cards, `remove`, `add`), `_edit_actions`, `_save`, `_remove_copy` | CC 10 |
| `graph.validate_graph` | 94 lines, CC 42 | `_node_errors`, `_agent_problem`, `_edge_errors`, `_path_errors`, `_reach_warnings`, `_max_calls` | CC 13 |
| `diagnostic_loop.collect_round_attempts` | CC 42 | `_messages_by_round`, `_RoundScan` (`add`, `active_failures`), `_add_failure_signatures`, `_add_open_issues`, `_add_patch_signatures` | CC 15 |
| `approvals.set_plan_approval` | CC 41 | `_can_draw_plan`, `_plan_tasks`, `_plan_header`, `_plan_intro`, `_plan_task` (`_plan_alternatives`, `_plan_task_toggles`), `_plan_actions` | CC 10 |
| `agent_dialogs.open_model_settings` | 192 lines, CC 40 | `_model_sources`, `_model_dialog_title`, `_model_mode_radio`, `_system1_box` (`_decision_key_badge`), `_emphasise_system1`, `_save_model_settings` (`_clamped`, `_split_system2`) | CC 8 (body) |
| `synthesis.build_synthesis_prompt` | CC 35 | `_trim_notice`, `_speech_renderer`, `_summary_and_start`, `_newest_that_fit`, `_early_stop_note`, `_missing_note`, `_completion_note`, `_synthesis_request` | CC 10 (body) |
| `editors._new_agent_block` | CC 32 | `_required_text`, `_reject_unknown` (also used by the decision-LLM and model-settings checks, same messages), `_require_stance`, `_appearance`, `_known_fields` | CC 12 (body) |

Golden masters, recorded before and after and compared byte for byte:

- **class diagram**: 4,000 random diagrams with classes, members, every relation kind, labels and
  cardinalities; the `.mdj` with StarUML ids numbered by first appearance.
- **validate_graph**: 6,000 random graphs, errors and warnings.
- **collect_round_attempts**: 5,000 random message lists.
- **_new_agent_block**: 30,000 inputs; the block or the exception message.
- **build_synthesis_prompt**: 1,500 states (strategies, early stop, missing speakers, approved tasks,
  context limits); the prompt, the trim notices and `context_dropped`.
- **screens**: the panel was built in a NiceGUI `Client` with no server. Events were fired at elements
  found by text and icon. Each step recorded the element tree and what went outside: notify, dialog,
  navigation, conf writes and stub calls.
  - Plan approval card: 27 scenarios, 237 steps.
  - Model dialog: 136 scenarios, 452 steps.
  - Trial pages: 33 pages, 271 steps, including the element numbers in the upload URL. Only the client
    uuid was removed.

Afterwards the screens were also checked in the real app, on a copy of the config, a scratch DB and a fake
LLM:

- **Model dialog**: switching to System 1 highlighted the System 1 box, and saving wrote `decision_llm`.
- **Plan card**: an alternative filled the task. Typing a comment swapped [승인] for [수정 요청], and the
  approved task reached the debate.
- **Trial pages**: the login redirect, the empty-field error, the example fill and copy → edit all worked.
  On the edit page we checked participant limits at 6 and 2, the stance field for the for/against debate,
  a failed save with an empty title, save and start, and delete cancel and confirm. The server log showed
  no errors.

### 6.13. `config/editors.py` split by subject (2026-12-16)

`editors.py` held every named `conf.json` write. It started at 680 lines when the config package was split
(2026-10-24) and reached 1,132 lines, one writer per screen setting: the System 1 decision LLM (+222), global
tool rules, the workflow builder, connection limits and the agent library. Each writer was already short, so
the file was long only because every subject lived in one place. It is now a package with one module per
subject, and the code moved line for line:

| Module | Lines | What it holds |
| :--- | ---: | :--- |
| `_base.py` | 206 | `_editing` (read → edit → write → reload), `_editing_agent`, `ConfigEditError`, key and skill name rules, value conversion |
| `sections.py` | 252 | Sections outside `agents`: MCP servers, tool security rules, tool loading, skills on/off |
| `agent_entries.py` | 293 | Existing `agents.<key>` blocks: persona, appearance, enable, remove, order, stance, allowed servers/skills/modalities, peer consultation, limits, raw read |
| `new_agents.py` | 274 | New agent blocks (one or several), library block copies, the `llm` defaults and pruning |
| `model_settings.py` | 224 | System 2 connection fields and the System 1 `decision_llm`, including the check `new_agents` uses for a new block |

Dependencies run one way: every module imports `_base`, and `new_agents` imports `model_settings`. The
package `__init__` exports the same 30 names as before, and `app.config` imports them from there. MADOWarGame
uses only `app.config.get_config` and `AgentConfig` and none of the writers. Two tests reach inside: the
workflow builder's single-write test now patches `editors._base.write_conf_file`, and the decision backend test
imports `_normalize_decision_llm_dict` from `editors.model_settings`. The file left `OVERSIZED`.

### 6.14. `export_mermaid.py` split, then its flowchart and sequence converters (2026-12-17)

`export_mermaid.py` held two jobs that never call each other: the StarUML `.mdj` converter and the standalone
HTML viewer. Most of the HTML half is CSS and JS written inside one f-string. The file became a package, and the
code moved line for line:

| Module | Lines | What it holds |
| :--- | ---: | :--- |
| `staruml.py` | 954 | `MermaidToStarUMLConverter`, the class-diagram pieces, `convert_mermaid_to_staruml_mdj` |
| `standalone_html.py` | 715 | `generate_mermaid_standalone_html` (CSS and JS inside the template), `SVG_SANITIZE_JS` (also used by `ui/mermaid_export.py`) |

The package `__init__` exports the same four names, so `artifact_viewer`, `ui/mermaid_export` and the tests did not
change. The CSS and JS stay inside the Python template. As separate files they would be read at run time, the bundle
packager would have to ship them, and the brace escaping of the template would change.

Then the two long converters in `staruml.py` were split the way the class diagram was (§6.12), one commit:

| Method | Before | Steps now | Largest step |
| :--- | :--- | :--- | :--- |
| `_convert_flowchart_diagram` | 184 lines, CC 27 | `_parse_flow_lines` (`_flow_node`, `_first_label`), `_layout_flow_nodes`, `_component_element`, `_component_view`, `_dependency_view`, `_flowchart_project_json` | CC 11 |
| `_convert_sequence_diagram` | 282 lines, CC 20 | `_parse_sequence_lines` (`_new_participant`), `_layout_lifelines`, `_lifeline_element`, `_lifeline_view` (`_name_compartment`), `_message_element`, `_message_view` (`_message_label`, `_message_points`), `_sequence_project_json` | CC 12 |

The regular expressions moved to module constants with their text unchanged. The project wrappers stay one per
diagram kind. The same golden master checked both commits, using only the public names:

- 3,000 random flowcharts: every node shape, arrow, edge label, chained edges, relabelled and standalone
  nodes, skipped lines.
- 3,000 random sequence diagrams: participants and actors with aliases, every arrow, self messages,
  replies, undeclared participants, skipped lines.
- The class, empty and comment-only diagrams.
- 54 standalone HTML documents: titles with quotes and tags, with and without an SVG.
- `SVG_SANITIZE_JS`.

StarUML ids were numbered by first appearance and the HTML time stamp removed. Before and after matched byte
for byte.

### 6.15. Ratchets for function complexity and broad `except` (2026-12-17)

Two lists that only shrink, like `OVERSIZED` (§6.6) and `KNOWN_VIOLATIONS` (§4). They change no code; they stop the
measures from getting worse while the code is changed for other reasons.

| Test | Limit | Listed on 2026-12-17 |
| :--- | :--- | :--- |
| `tests/test_function_complexity.py` | CC 20 per function, a nested function counted apart from the one around it (keys `app/path.py:Class.method`) | 63 functions in `COMPLEX` |
| `tests/test_broad_except.py` | no `except Exception`, `except BaseException` or bare `except:` (also inside a tuple) in a file not listed | 240 handlers in 91 files in `BROAD` |

A listed function that becomes simpler, or a file that loses a broad `except`, must have its number lowered in the same
commit, and leaves the list when it reaches the limit. One that has to grow gets split, or its number is raised with the
reason in the commit message.

### 6.16. `agents/` split into `llm/` and `models/`, and the root of `app/` into layer packages (2026-12-17)

Files moved; no code changed except imports. `agents/` had 47 modules side by side, and 24 of them were the LLM call
or model management, named by prefix (`llm_*`, `model_*`). The root of `app/` had 26 modules whose layer was written
only in `tests/test_layering.py`.

| Before | After |
| :--- | :--- |
| `agents/llm.py`, `llm_request`, `llm_recovery`, `llm_tool_calls`, `llm_loop`, `llm_context`, `llm_budget`, `llm_tools`, `llm_types`, `llm_fingerprint`, `llm_prompt_cache`, `llm_usage`, `llm_gate`, `llm_fallback` | `agents/llm/caller.py`, `request`, `recovery`, `tool_calls`, `loop`, `context`, `budget`, `tools`, `types`, `fingerprint`, `prompt_cache`, `usage`, `gate`, `fallback` |
| `agents/reasoning`, `connection`, `decision`, `tool_loading`, `tool_compaction`, `write_probe`, `write_diff` | the same names in `agents/llm/` |
| `agents/model_catalog`, `model_check`, `model_status` | `agents/models/catalog`, `check`, `status` |
| `app/about`, `code_diff`, `errors`, `events`, `graph_store`, `routes`, `security`, `timestamps`, `tool_rules` | `app/common/` |
| `app/mermaid_lint`, `app/export_mermaid/` | `app/mermaid/lint`, `app/mermaid/` |
| `app/workspace_files`, `workspace_checkpoint` | `app/workdir/files`, `checkpoint` |
| `app/api`, `bench`, `code_versions`, `diagnostics`, `export`, `headless`, `mcp_server`, `modelcheck`, `plugins`, `session_fork`, `session_ops`, `session_records` | `app/services/` |

- `decision` and `connection` went to `llm/` because the LLM caller uses them; `models/` uses `llm/`, and the
  layering test now refuses the other direction. The agent-definition modules (`base`, `pool`, `personas`, `library`,
  `skills`, `draft`, `catalog`, `host_tools`, `consultation`, `ask_user`, `media`) stay in `agents/`.
- `security` (the remote access token) went to `common/`: it reads only the config.
- The command lines are now `python -m app.services.bench` and `python -m app.services.modelcheck`.
- Package `__init__` files are empty apart from a docstring, except `mermaid/` (the four names it already exported).
  Nothing is re-exported under the old names (6.2).
- The MADOWarGame driver was patched in the same change (commit `497aa6f`: `fake_brain.py`, `mado_bridge.py`, `whatif.py`,
  `precheck.py`, `tests/test_precheck.py`, comments in `timing.py` and `wargame/__init__.py`), and its whole suite
  (382 tests) passed against this tree.

### 6.17. Turn controls shared by the three screens (2026-12-17)

The expert, trial and beginner screens each had their own `send` / `resume` / `stop` / `decide`, the same steps written
three times, and they had drifted apart:

- A beginner-screen turn that failed to start, or found the conversation already running, left the feed locked on
  "토론 준비 중..." (the feed locks its input before it calls the screen). Typing then went to the interjection path,
  which answered that the debate was gone.
- The trial and beginner screens ignored a late limit-bar answer (`resolve_decision` returning False), so the bar stayed
  up; only the expert screen dropped it and said so.
- Only the expert screen released the feed's "stopping" state when there was nothing to stop; the beginner screen did not
  bring the interrupted-turn notice back after a failed resume.

They now go through [ui/shared/turn_controls.py](file:///d:/MultiAgentDebateOrchestration/app/ui/shared/turn_controls.py),
which already carried the approval-card answers:

| Function | Does |
| :--- | :--- |
| `refuse_while_running` | The conversation is still running: say so and unlock the input. The expert screen calls it before saving its settings. |
| `start_turn` | Clear the interrupted-turn notice and start; on failure unlock the input and say why. Returns the run or `None`. |
| `resume_turn` | Check the interrupted turn is still the one clicked (else `on_stale`, or refresh the notice), resume it with its recorded prompt and workspace (the screen's workspace as fallback); on failure unlock and bring the notice back. Returns `(run, info)` or `None`. |
| `request_stop` | Ask the runner to stop; if nothing is running, release the feed's stopping state. |
| `answer_decision` | Hand the limit-bar answer over; a late one drops the bar and says so. |

What differs per screen is one `TurnTexts` (`TURN_TEXTS` in each screen's module; the expert screen's is in `ui/expert/turn_control.py`): the sentences, the error and idle badges,
and the notice position. Attaching the screen to the run (`RunBinding.attach`) and the screen's own state (tabs, phase,
counters, the MCP lock) stay in the screen, after the helper returns. Five broad `except` left the screens and two came
into `turn_controls.py` (`BROAD`, §6.15). Tests: `tests/test_turn_controls.py`.

### 6.18. Reserved names and paths moved out of `config/` (2026-12-17)

`common/` was described as a leaf, but `graph_store` and `security` imported `DATA_DIR` from `app.config`, while
`config/` imports `common.errors` and `common.tool_rules`: a package cycle. And `app.config` exported names that are not
settings — the orchestrator key (imported by 28 modules) and the prefixes of the tools the app handles itself — so
modules that only wanted a name depended on the whole config package (103 importers).

| Moved to | Names | Was in |
| :--- | :--- | :--- |
| `app/common/paths.py` | `PROJECT_ROOT`, `DATA_DIR` | `config/paths.py` |
| `app/common/names.py` | `ORCHESTRATOR_KEY`, `SKILL_TOOL_PREFIX`, `PEERS_TOOL_PREFIX`, `ASK_TOOL_PREFIX`, `TOOL_LOADING_PREFIX`, `RESERVED_SERVER_NAMES` | `config/schema.py` |

- `app.config` no longer exports these names (6.2); every import changed in the same commit (61 files, tests and
  `real_llm_tests/` included). `config/paths.py` and `config/schema.py` import them from `common/`.
- `RESERVED_SERVER_NAMES` stays a mutable dict: `agents/host_tools.register_host_tool` still adds plugin prefixes to it.
- The layering test now forbids every leaf to import `app.config`; the separate rule for `common/tool_rules.py` went
  into it. The MADOWarGame driver imports none of these names.

### 6.19. `orchestration/` split into part packages (2026-12-17)

Files moved; no code changed except imports. The root of `orchestration/` held 38 modules side by side. Twenty of them
form five groups that the import graph already showed, and now live in packages; module names are unchanged.

| Package | Modules | What it is |
| :--- | :--- | :--- |
| `graphs/` | `graph`, `graph_draft`, `graph_files`, `graph_run`, `workflow_builder` | Graph debate: the graph and its check, graph files, run state, the orchestrator's draft, designing a graph by conversation |
| `memory/` | `context_memory`, `conversation`, `ledger_history`, `ledger_edit` | Conversation memory: pinned user record, decision ledger, summaries, speech context, ledger history and direct edits |
| `gates/` | `control`, `plan_gate`, `tool_gate`, `tool_audit` | Where a person steps in: the control channel (stop, interjection, limit and approval waits), plan approval, tool security |
| `speaking/` | `speech`, `speech_retry`, `speech_comments` | One speech: streaming, tool records, limit requests, commit; retrying a finished speech; inline comments |
| `run/` | `runner`, `turn_run`, `worker`, `event_bus` | Running a turn in the background, its snapshot, the task workers and the event bus |

What stays at the root is the turn itself and what every part uses: `engine` (assembles), `context`, `turn_setup`,
`recording`, `turns`, `state`, `record_fields`, `strategies`, `artifacts`, `observed`, `diagnostic_loop`, `session_title`,
`kernel_replay`, `project_instructions`, `skill_draft`, `roster_service`, `usage_report`, and `phases/`.

- `tests/test_layering.py`: the four part packages (`graphs`, `memory`, `gates`, `speaking`) may not import the engine,
  `phases/` or `run/`. `run/` sits above the engine (`runner` builds turns with it).
- Package `__init__` files hold only a docstring. Nothing is re-exported under the old names (6.2).
- `runner`, `turn_run`, `graph`, `graph_files` and `context_memory` are in the public surface (§5). The MADOWarGame driver
  was patched in the same change (commit `ba6802d`: `mado_bridge.py`, `fake_brain.py`, `tests/test_mado_profile.py`) and its whole suite
  (382 tests) passed against this tree.
- `speaking/speech.py` grew by one line (an import split), so its `OVERSIZED` number went up by one (§6.6).


### 6.20. Reads of the global config on the engine side, counted (2026-12-17)

`get_config()` returns the one process-wide config. A call to it is a dependency that no constructor or argument shows.
The plan was to hand the turn its config instead (through `TurnScope`). Reading the 39 calls in 22 engine-side files
(`orchestration/`, `agents/`, `mcp/`, `database/`) showed that this would change behaviour on purpose left in place:

| Kind | Where | Why it reads the global config |
| :--- | :--- | :--- |
| App-wide settings read **now** | `gates/tool_gate` (tool security, 3), `gates/plan_gate`, `project_instructions`, `llm/tool_calls` (outside sources), `llm/tool_compaction`, `llm/tool_loading`, `llm/gate` (`llm_concurrency`), `mcp/manager`, `mcp/pool`, `mcp/protected`, `host_tools` (MCP server names) | Changing them during a conversation must apply from the next judgement on: the docstrings say "지금의 conf.json". A config fixed at turn start would delay "always allow" or a stricter mode to the next turn. |
| Building or editing what the whole app shares | `agents/pool`, `roster_service` (7: writes and re-reads `conf.json`), `database/session` (engine address), `workflow_builder`, `agents/draft` (key uniqueness) | They own the process-wide objects, or check against everything in `conf.json`. |
| Config as an argument, the global as fallback | `llm/fallback` (2), `models/check` (3), `models/status`, `agents/skills` (2) | `config or get_config()`: callers and tests already pass it in. |
| Inside a turn, beside the session snapshot | `phases/graph` (disabled agents in `conf.json`, next to the frozen roster), `phases/retry` (the global `llm` connection for a retry with another model) | Both add to the session's own values; neither replaces them. |

No call reads an agent's persona or connection from the global config where the conversation's snapshot
(`agents/personas.py`, `frozen_agents`) should be used. So nothing was moved. Instead
[tests/test_global_config_reads.py](file:///d:/MultiAgentDebateOrchestration/tests/test_global_config_reads.py) lists
each file with its count in `GLOBAL_READS`, like `BROAD` (§6.15): a new engine-side file may not call `get_config()`, a
listed file may not call it more often, and a count that drops must be lowered. New code takes the values it needs as
arguments; a new reason to read the current `conf.json` goes into the list with the reason in the commit message.

### 6.21. `LLMCaller` has one named extension point (2026-12-17)

The MADOWarGame driver, the bench's `--dry-run`, the real-LLM harness and seven test doubles replace the model by
subclassing `LLMCaller` and overriding `_complete_unthrottled`, streaming text through `_emit_chunk`. The underscore
said "internal" while the public-surface test pinned both names for an outside repository.

- Renamed to `complete_request` and `emit_chunk`; arguments and return value unchanged. No alias under the old names
  (6.2).
- The class docstring states the contract: `complete_request` is the one method a subclass may override; it sends one
  request and returns `(message, finish_reason)`, streams through `emit_chunk` without repeating text, and raises on a
  connection failure (the fallback decision stays in `call_agent`). Queues, timing, the tool loop, fallback and
  recording run around it, so a replacement still takes the real path. The mixins and other methods are internal.
- `tests/test_public_surface.py` checks the new names and signatures. The driver was patched in the same change
  (MADOWarGame commit `d6bb4bd`, `fake_brain.py`); its whole suite (382 tests) passed against this tree.
- Past records (`lectures/`, ADRs, the release notes, `docs/refactoring-plan.md`) keep the old name.

