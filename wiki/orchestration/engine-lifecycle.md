# Orchestration Engine & Execution Lifecycle

The [`OrchestratorEngine`](file:///d:/MultiAgentDebateOrchestration/app/orchestration/engine.py) coordinates the multi-agent debate workflow, turn management, database synchronization, and artifact synthesis. It implements an asynchronous state machine inspired by StateGraph patterns.

---

## 1. The 3-Phase Orchestration Workflow

Every user prompt initiates a 3-phase execution turn:

```mermaid
flowchart TD
    Start([User Submits Prompt]) --> Freeze[Snapshot / Lock Personas]
    Freeze --> Phase1[Phase 1: Planning & Goal Decomposition]
    
    subgraph P1 ["Phase 1: Planning"]
        OrchPlan["Master Orchestrator decomposes goal into milestones & guidelines"]
    end
    
    Phase1 --> Phase2[Phase 2: Specialist Debate Loop]
    
    subgraph P2 ["Phase 2: Specialist Debate (Rounds 1..N)"]
        RoundStart["Round Start (1..max_rounds)"]
        StrategyOrder["Resolve Speaker Order via DebateStrategy"]
        SpeakerTurn["Speaker Turn (Context + MCP Tool Loop)"]
        RecordMsg["Record Message & Tool Traces in DB"]
        SideDebate["Between rounds: optional sub-debate on one open issue"]
        RoundStart --> StrategyOrder --> SpeakerTurn --> RecordMsg --> SideDebate
    end
    
    Phase2 --> Phase3[Phase 3: Consensus & Synthesis]
    
    subgraph P3 ["Phase 3: Consensus & Synthesis"]
        SynthPrompt["Orchestrator reviews full transcript"]
        SynthOutput["Synthesize Final Report & Extract Artifacts"]
        PersistArt["Persist ArtifactModels (Markdown, Code, Mermaid, JSON)"]
        SynthPrompt --> SynthOutput --> PersistArt
    end
    
    Phase3 --> Complete([Turn Completed & UI Notified])
```

---

## 2. Phase Breakdown

### Phase 0: Borrowing the MCP Runtime
Before anything else, `run_turn()` acquires the MCP runtime for this session's workspace
and holds it for the whole turn, releasing it in a `finally` so the reference is returned
however the turn ends — completion, user stop, cancellation, or an exception. Sessions
pointing at the same folder share one runtime; a different folder gets its own group of
server processes, which is what allows debates in different workspaces to run at the same
time. Every `call_agent()` in the turn is handed that runtime explicitly. See
[Runtime Isolation](file:///d:/MultiAgentDebateOrchestration/wiki/mcp/runtime-isolation.md).

### Phase 1: Planning & Goal Decomposition
1. **Multi-Turn Context Restoration**: At the start of a turn, the engine loads all previous `MessageModel` records for the session from SQLite into `state.messages`. This ensures previous user prompts and agent remarks are fully restored.
2. The user's input is saved as a `MessageModel` with `sender_key = "user"` and `round_number = 0`.
3. The engine invokes the **Master Orchestrator** with a planning prompt (which incorporates a summary of past session history if multiple turns have occurred, plus the **pinned user record** — every earlier user message in full — and, in the system prompt, the saved **decision ledger**; see [Conversation Memory](context-memory.md)).
4. The Orchestrator deconstructs the request, identifies system constraints, and assigns specific responsibilities to each participating specialist. The planning speech runs inside `tool_gate.reads_only_speech()` ([ADR-053](../../lectures/05-adr/ADR-053-plan-speech-reads-only.md)): the orchestrator may inspect the workspace with `read`-class tools to ground the plan, while `write`, `exec`, `net` and `unknown` tools are filtered out of its shelf and refused with `rule = "plan:read_only"` if called directly. The planning prompt carries a **roster** of this turn's active specialists (the orchestrator excluded), built by `format_roster()`: one line per agent with name, role and MCP tool server names, e.g. `- Senior Python Engineer (Implementation) · 도구: filesystem`. System prompts are deliberately left out — a few dozen tokens per agent is enough to divide work, while personas cost thousands per call. Tool servers are listed so work that needs a tool (writing files) goes to an agent that has it; the sequential-thinking server is omitted because it does no work. A specialist answering through a System 1 decision LLM is listed without tools or skills, marked `· ⚡ System 1: fixed verdict only (no tools, no code, no files, no written text)`. Such a specialist answers the same three fixed questions every turn (`DecisionCaller.evaluate_specialist_turn`): whether the current proposal meets the requirements (a yes/no probability), a 4-level quality score, and a recommended next step (approve, revise, re-examine, alternative). The task text is only context and never becomes a question. When any such agent is on the roster, a closing note (`ROSTER_SYSTEM1_NOTE`) tells the orchestrator this, and that it must not ask the agent to pick between named options, judge against some other criterion, or write reasons, summaries or questions. The orchestrator gives it only a check of the current proposal, placed after the work being checked. Execution goes to a System 2 specialist with the right tools, and choosing, explaining or drafting goes to a System 2 specialist or the orchestrator itself. If no one can do the work, the orchestrator says so. A System 1 specialist also gets no stance instruction: `instruction_for_turn()` builds its turn instruction as if its `debate_stance` were `neutral`, so the diagnostician's "run the sandbox yourself" or the proponent's "put forward a concrete proposal" never enters the text its decision model judges. Its speaking slot still follows its stance. Two cases led to this: a System 1 diagnostician was told to install dependencies, run pytest and write `workspace/03-run-evidence.md`, and a System 1 helper was told to choose between interpretations A and B and draft questions for the user. The orchestrator is told to address each specialist by the listed name and not to assign roles outside the list. Previously the first-turn prompt hard-coded "(Architect, Coder, Critic)", so a session with a different roster had work handed to agents that did not exist, and later turns had no roster at all. Speaker selection and parallel dispatch use the same function with `with_keys=True`, since they return agent keys as JSON.

   **Prompt language.** Every instruction the engine writes for the orchestrator is in English: planning, the task table, speaker selection, parallel dispatch and merge, sub-debate decision and conclusion, graph drawing, gates and merges, the stagnation redesign, the decision ledger and summary, synthesis, Mermaid repair, the skill draft, and the System 1 questions the orchestrator's decision LLM answers. Models follow English instructions more accurately and in fewer tokens. Calls whose output a person reads end with `REPLY_IN_USER_LANGUAGE` (`app/orchestration/prompt_language.py`), so plans, reports, ledgers and the `reason` and `task` values in JSON answers still come out in the user's language. The ledger keeps its five Korean headings and `없음` because code parses them; the prompt says to copy them exactly. Instructions given to specialists, timeline notices, and blocks shared with specialists (the user record, placeholders, the citation and digest rules) are still in Korean.
5. The plan is streamed incrementally to the UI and committed to the database. Its position is kept in `state.plan_index` so later speakers get it pinned in their goal message.

### v1.5 additions around the phases
- **Usage**: the whole turn runs inside a usage meter; speeches open their own ([LLM Integration §6](../agents/llm-integration.md)).
- **Checkpoints**: the workspace is snapshotted right after the request is recorded and again when the turn ends or fails ([Workspace Checkpoints](workspace-checkpoints.md)).
- **Early end & diagnostic completion**: closing a round may end the debate early on ledger convergence or turn token budget ([Conversation Memory §2.6](context-memory.md)), or run in diagnostic completion mode (`round_mode = "until_verified"`) until `diagnostician` agents verify fixed acceptance criteria — bounded by `safety_max_rounds`, token budget, and the stagnation circuit breaker ([Diagnostic Completion Mode](completion-mode.md)).
- **Unattended turns**: `TurnControl(attended=False)` (API, MCP, bench) asks nobody; see [Headless API §2](../operations/headless-api.md).

### Phase 2: Multi-Round Specialist Debate Loop
For each round $r \in [1, \text{max\_rounds}]$:
1. The active strategy (e.g. `sequential_debate`) determines the speaker order. Under `orchestrator_led` the orchestrator is asked, each round, which agents should speak.
2. For each agent in the speaker list:
   - [`ConversationMemory.context_for_speech()`](file:///d:/MultiAgentDebateOrchestration/app/orchestration/memory/conversation.py) first folds old messages into the rolling summary if the request would exceed this agent's window, then [`ConversationMemory.build_context_for_agent()`](file:///d:/MultiAgentDebateOrchestration/app/orchestration/memory/conversation.py) constructs the transcript labeled by speaker name and role. Its goal message pins the user record, this turn's plan and (when needed) the summary; pinned messages appear in the transcript as references.
   - The engine emits `message_stream_start` and streams response tokens via `message_stream_chunk` events in real time.
   - If the agent calls MCP tools (e.g. reading files or executing code in the sandbox), every tool invocation is stored in the database (`ToolCallRecordModel`) and streamed to the UI as a real-time event.
   - Once completed, the agent's full text response is finalized in the database (`MessageModel`) and emitted via `message_added`.
3. After every round except the last (and not after a stop request) the orchestrator updates the **decision ledger**, which every later call carries directly before its turn instruction (not in the system prompt, to keep the prompt cache).
4. Each speaker receives speeches made since it last spoke in full; older long speeches by others as their `## 요지` digest; its own, short and `@`-mentioning speeches with long code blocks referenced. See [Conversation Memory §2.4](context-memory.md).

### Phase 3: Consensus & Synthesis

`SpeechRunner.speak()` accepts an optional `post_process` coroutine applied to the turn body **before** the
database write and before `message_added`. The synthesis call uses it to run the Mermaid
self-repair loop, so the streaming card is finalised with the corrected text and the artifacts
are extracted from it. Failures inside `post_process` are logged and the original body is kept
— post-processing must never cost a turn. See
[Artifact Synthesis §3](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/artifact-generation.md).

1. Once all debate rounds conclude, the engine transitions to `status = "synthesizing"`.
2. The **Master Orchestrator** receives the complete transcript of the debate.
3. The Orchestrator synthesizes the consensus, integrating architectural proposals, code revisions, and security audit recommendations.
4. [`SynthesisPhaseExecutor.extract_artifacts_from_synthesis()`](file:///d:/MultiAgentDebateOrchestration/app/orchestration/phases/synthesis.py) parses the output, extracting code blocks, Mermaid diagrams, and JSON summaries into individual [`ArtifactModel`](file:///d:/MultiAgentDebateOrchestration/app/database/models.py#L80-L92) records.
5. `artifacts_synthesized` is sent as soon as the artifacts are saved; then the ledger is updated once more with the conclusions, and the ledger and summary are saved to `sessions` (only on this path — an aborted turn saves neither).
6. The state status is marked `completed` with `is_consensus_reached = True`.

---

## 3. Real-Time Event Dispatching

The engine communicates with the UI layer through an asynchronous event callback (`EventCallback`):

```python
async def on_event(event: Dict[str, Any]) -> None:
    ...
```

Event names are members of `EventType` in [app/common/events.py](file:///d:/MultiAgentDebateOrchestration/app/common/events.py) (a `StrEnum`, so a member equals its
string and goes out as JSON unchanged). Senders and receivers never spell an event name as a string —
`tests/test_events.py` checks that, and that every name is sent somewhere.

### Event Specification:

| Event Type | Payload Attributes | UI Reaction |
| :--- | :--- | :--- |
| `status_changed` | `status`, `speaker`, `round` | Updates progress banner in the chat header. |
| `round_started` | `round`, `max_rounds`, `round_mode` | Displays round transition notifications (`Round r/M` in `fixed`, `Round r (완료까지 · 상한 M)` in `until_verified`). |
| `message_stream_start` | `msg_id`, `sender_key`, `sender_name`, `sender_role` | Creates an in-flight streaming message card in the chat feed. |
| `message_stream_chunk` | `message_id`, `delta` | Appends streaming token chunks to the active markdown message card. |
| `session_titled` | `session_id`, `title` | A new conversation got its first title, just before the speech's `message_added`. The sidebar redraws ([UI Components §1.1](../ui/components.md#11-session-sidebar-appuicomponentssidebarpy)). |
| `message_added` | `message` dictionary | Finalizes or appends color-coded message bubble to feed. |
| `speech_revised` | `message_id`, `agent_name`, `ok`, `restored` | A single-speech run has a result: a new version, a failed attempt or a restored version. Toast ([Retrying One Speech](speech-revisions.md)). |
| `speech_comments_delivered` | `ids`, `message_id`, `agent_name` | Inline comments went out with this speech; their lines on the cards change to `전달됨` ([Retrying One Speech §6](speech-revisions.md#6-inline-comments)). |
| `tool_started` | `agent_key`, `agent_name`, `message_id`, `tool_name` | A tool passed the security check and is about to run. Drawn by the 3D stage ([UI Components §1.10](../ui/components.md)). A denied call and a call without a readable name never run, so they send only `tool_executed`; a cancelled speech may send only `tool_started`. A speech runs its tools one at a time, so at most one is open per `message_id`. Text chunks are batched every 0.1 s and may arrive after it: a chunk does not mean the tool ended. A consulted peer's tools are not reported, as with `tool_executed`. |
| `tool_executed` | `agent_key`, `agent_name`, `message_id`, `tool_call` | Appends a collapsible accordion item showing input & output to the speech card while it streams; a write's `tool_call.file_change` carries its diff ([UI Components §1.9](../ui/components.md#19-changes-window-appuichangespagepy-v23-adr-066)). |
| `peer_consultation_started` / `peer_consultation_finished` | `caller_key`, `caller_name`, `target_key`, `target_name`, `depth`; `question` at the start, `status` at the end | One agent asks another during its speech. A cancelled consultation may send no end, so the run also drops it, with any nested in it, when the caller's speech ends. |
| `mermaid_repair_started` | `agent_name`, `broken`, `total`, `attempt`, `max_attempts` | Progress banner: a diagram failed the syntax check and is being redrawn. |
| `mermaid_repair_finished` | `agent_name`, `resolved`, `attempts`, `remaining` | Positive toast when fixed; warning toast naming how many diagrams still fail. |
| `artifacts_synthesized` | `artifacts` list (this turn only) | Appended to the Artifact Viewer's tabs (`add_artifacts`); earlier turns' tabs stay. |
| `graph_started` / `graph_step_started` / `graph_gate_decided` / `graph_finished` | graph id, nodes and `spec` (the frozen graph, drawn by the overlay); `step`, `max_steps`, active `nodes`; `node_id`, `decision`, `reason`, `fallback`; `reason` (`end` · `idle` · `step_cap` · `stopped`) | Graph debate only. Status line shows the step and its nodes; gate verdicts and early stops toast. `round_started` is also sent per step. |
| `ledger_update_started` / `ledger_updated` / `ledger_update_failed` | `reason`; `ledger` on success; `error` on failure | Status line; `ledger_updated` refreshes the roster's 결정 장부 panel; failure toasts and keeps the previous ledger. |
| `context_summarizing` / `context_summarized` / `context_summary_failed` | `agent_name`; `messages` / `folded`, `total` / `error` | Status line and toasts. On failure the oldest messages are dropped as before. |
| `verdict_recorded` | `round`, `completed`, `verdict`, `overridden`, `override_reason`, `passed`, `failed`, `passed_ac`, `failed_ac`, `next_focus`, `s2_count`, `s1_count`, `detail`, `max_rounds`, `round_mode` | v2.5 (`until_verified`). Records each round's diagnostic completion gate verdict; shows a warning toast when a `COMPLETE` verdict was overridden ([Diagnostic Completion Mode](completion-mode.md)). |
| `debate_ended_early` | `reason` (`converged` · `budget` · `verified` · `stagnation` · `round_cap`), `round`, `max_rounds`, `round_mode` | v1.5 / v2.5. Toast; the remaining rounds are skipped ([Conversation Memory §2.6](context-memory.md), [Diagnostic Completion Mode](completion-mode.md)). |
| `user_question_requested` / `user_question_resolved` | the question card (`id`, `agent_name`, `question`, `options`, `opened_at`, `wait_seconds`); `outcome`, `answer` | v1.5. Question card in the feed ([Ask the User](../agents/ask-user.md)). |
| `turn_completed` | `status`, `failed_agents`, `error_message`, `usage`, `round_mode`, `converged_round`, `verified_round`, `stagnation_stopped`, `cap_reached`, `budget_stopped`, `consensus`, `synthesis_id` | Re-enables user input and marks personas locked; names any agent that never answered; status line ends with the turn's usage; conclusion card gets its buttons. |
| `workspace_checkpointed` | `turn_id`, `changed`, `message_id` | v1.5, after `turn_completed`. File chip on the conclusion card ([Workspace Checkpoints](workspace-checkpoints.md)). |
| `run_finished` | `status` (`completed` / `failed` / `cancelled`), `error`, `parked`; `retry_target` on a single-speech run only | Emitted by `DebateRunner`, not the engine. Detaches the page's subscription. With `retry_target`, the page rebuilds from the database and returns to that card. |

---

## 4. Who Owns the Running Turn

`run_turn()` is never awaited from a page callback.
[`DebateRunner`](file:///d:/MultiAgentDebateOrchestration/app/orchestration/run/runner.py) owns it:
`runner.start(session_id, prompt)` spawns an `asyncio.Task` and returns immediately.

This is not a detail. Awaiting the turn inside a NiceGUI click handler tied the debate to
one browser client, and that had two consequences:

- Refreshing the page, or visiting `/personas/{id}`, deleted the client. The coroutine
  kept a slot whose parent element was then garbage-collected, so the next UI update
  raised `RuntimeError: The parent element this slot belongs to has been deleted.` — which
  propagated out of `run_turn()` and killed the debate, usually near the end of a turn.
- Even when it survived, there was no way to see progress after coming back.

`DebateRunner` keeps a [`TurnRun`](file:///d:/MultiAgentDebateOrchestration/app/orchestration/run/turn_run.py) per session with two things:

| | Purpose |
| :--- | :--- |
| **Canonical snapshot** | Every message emitted this turn, with live-updated content, plus `streaming_ids`, `running_tools` (the `tool_started` payloads still open), `consultations` (those still open), current artifacts, and the busy label. A page attaching mid-debate renders this. |
| **Subscriber queues** | One bounded `asyncio.Queue` per attached page. A page that goes away just loses its queue. A page that cannot keep up is dropped, not the run. |

The runner never touches NiceGUI. The task is created with `asyncio.create_task`, which
starts with an empty `Slot` stack, so UI elements cannot be created from it even by mistake.

On the UI side ([`app/ui/expert/session_view.py`](file:///d:/MultiAgentDebateOrchestration/app/ui/expert/session_view.py)):

- `SessionView.load()` reads the conversation once through the `SessionRecords` controller (`read_session_record()` in
  [`app/services/session_records.py`](file:///d:/MultiAgentDebateOrchestration/app/services/session_records.py):
  settings and frozen roster, feed messages, each turn's closing card and changed-file count, ledger revisions,
  converged rounds, artifacts; no UI, `tests/test_session_record.py`). It then merges in the run's snapshot messages
  by id for anything not yet committed, and re-registers the streaming card so incoming
  chunks have somewhere to land. A *finished* run's snapshot is ignored — the database is
  authoritative once the turn ends. The screen side is split into `_show_roster`, `_show_graph_run` and
  `_show_live_run` (pending approvals, questions, stop state, then `RunBinding.attach`).
- Every screen (expert, trial, beginner) attaches through one
  [`RunBinding`](file:///d:/MultiAgentDebateOrchestration/app/ui/run_binding.py): it subscribes, feeds each
  event to the page inside the client context, stops at `run_finished`, and unsubscribes on `client.on_delete`.
  The expert page draws events with one handler per event type
  ([`ExpertEventView`](file:///d:/MultiAgentDebateOrchestration/app/ui/expert/events.py)).
- `RunBinding` follows one conversation. Whether anyone is waiting anywhere travels separately: `TurnRun.publish`
  sends the session id on `WAITING_CHANNEL` for the events in `WAITING_EVENTS`, always after the snapshot has
  changed, and each expert page re-reads `DebateRunner.waiting_by_session()`
  ([UI Components §1.3.11](../ui/components.md#1311-telling-people-who-are-looking-elsewhere-adr-037)).
- Every component (`ChatFeed`, `AgentRosterControl`, `ArtifactViewer`) exposes `alive` and ignores updates
  aimed at a deleted page.
- Server shutdown cancels outstanding runs via `DebateRunner.shutdown()`; deleting a
  session cancels its run via `forget()`.

Runs in different workspaces are no longer refused. `DebateRunner` used to raise
`WorkspaceConflictError` when a second session tried to start a debate in a different
folder, because the MCP servers were shared process-wide and switching the workspace under
a running debate would have pointed its tools at someone else's files. With one runtime per
workspace there is nothing to clash over. When the runtime budget is exhausted the turn
waits in line, and running turns yield at round boundaries once someone has waited long
enough. The only remaining refusal is `RuntimeCapacityError` when the wait runs out
([Runtime Isolation §3](../mcp/runtime-isolation.md#capacity)).

---

## 5. Turns Are Recorded, and an Interrupted Turn Can Be Resumed

`run_turn()` now writes a `turns` row in the same commit as the opening request and splits its body into
`TurnPreparer.setup` → `PlanningPhaseExecutor.plan` → `DebatePhaseExecutor.debate` → `SynthesisPhaseExecutor.conclude`. `resume_turn(session_id, turn_id, mode)` reuses the same
phases to finish (`finish`) or continue (`continue`) a turn that was cut by a restart or an engine
exception: it rebuilds the state from the records, resumes the round, graph step or speech where it
stopped, and continues a tool-using speech after its last finished tool from its draft.
`DebateRunner.resume()` runs it in the background like a new turn. Full description:
[Interrupted Turns](turn-recovery.md).

