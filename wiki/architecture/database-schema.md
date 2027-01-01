# Database Schema & Persistence

The MADO: Multi-Agent Debate & Orchestration Platform uses SQLite with the asynchronous **SQLAlchemy 2.0 ORM** powered by `aiosqlite`. All database models are defined in [app/database/models.py](file:///d:/MultiAgentDebateOrchestration/app/database/models.py), and connection pooling and engine management are handled in [app/database/session.py](file:///d:/MultiAgentDebateOrchestration/app/database/session.py).

---

## 1. Entity-Relationship Diagram (ERD)

```mermaid
erDiagram
    sessions ||--o{ messages : "has (cascade)"
    sessions ||--o{ tool_calls : "has (cascade)"
    sessions ||--o{ artifacts : "has (cascade)"
    sessions ||--o{ session_agents : "has (cascade)"
    sessions ||--o{ turns : "has"
    turns ||--o{ speech_drafts : "has (cascade)"
    sessions ||--o{ speech_comments : "has (cascade)"
    sessions ||--o{ ledger_revisions : "has (cascade)"
    messages ||--o{ tool_calls : "contains (set null)"

    sessions {
        string id PK "UUID4"
        string title "Session Name"
        string strategy "single_agent_chat | sequential_debate | adversarial_debate | orchestrator_led | parallel_dispatch | graph_debate | adaptive_graph"
        integer max_rounds "Max debate rounds (fixed mode)"
        string round_mode "fixed | until_verified (v2.5)"
        integer safety_max_rounds "Safety round cap in until_verified mode (3..30, default 10)"
        boolean sub_debates "Allow two-specialist sub-debates between rounds"
        integer sub_debate_rounds "Max rounds of one sub-debate, apart from max_rounds"
        integer parallel_limit "Max agents running at once (parallel_dispatch)"
        json active_agents "List of participating agent keys"
        json known_agents "Agents that existed when the roster was last saved"
        text custom_instructions "Session-specific prompt additions"
        text decision_ledger "Orchestrator-maintained ledger (v0.8.3)"
        string ledger_through_id "Last message folded into the ledger"
        text transcript_summary "Rolling summary of folded messages"
        string summary_through_id "Last message the summary covers"
        boolean personas_locked "True once first user message sent"
        text workspace_dir "Per-session workspace ('' = conf.json default)"
        string tool_mode "Tool security mode ('' = conf.json default, v0.10.0)"
        json tool_grants "Rules allowed with 'this conversation' on approval cards"
        json tool_denials "Rules denied with 'this conversation' on approval cards"
        datetime created_at "UTC timestamp"
        datetime updated_at "UTC timestamp"
    }

    messages {
        string id PK "UUID4"
        string session_id FK "References sessions(id)"
        string sender_key "user | orchestrator | architect | coder | critic"
        string sender_name "Display Name"
        string sender_role "Role or Persona title"
        text content "Message text content"
        integer round_number "0 for user/plan/synthesis, 1..N for debate"
        string msg_type "user | orchestrator | agent | system"
        datetime created_at "Ordering key (not the speech time)"
        datetime started_at "Nullable: when the speech actually started"
        datetime finished_at "Nullable: when the speech actually finished"
        datetime turn_started_at "Nullable: set only on the synthesis row that closed a turn"
        string turn_id "Nullable: the turn this record belongs to"
        json turn_meta "Nullable: role in the turn's flow (kind + nomination/assignment values)"
        json revisions "Nullable: versions of this speech that are not live (ADR-036)"
    }

    turns {
        string id PK "UUID4"
        string session_id FK "References sessions(id)"
        string status "running | completed | failed | interrupted | abandoned"
        string phase "planning | debating | synthesizing | completed"
        string opening_message_id "The request that opened the turn"
        json config "Participants, strategy, rounds, parallel limit, instructions, workspace at start"
        boolean stopped_early "Entered synthesis after a stop"
        integer paused_seconds "Time spent interrupted"
        integer resumed_count "Times resumed"
        text error "Why a failed turn stopped"
        datetime started_at "UTC timestamp"
        datetime updated_at "UTC timestamp"
        datetime finished_at "Nullable"
    }

    speech_comments {
        string id PK "UUID4"
        string session_id FK "References sessions(id)"
        string message_id "The speech the comment is on"
        string agent_key "Who receives it"
        text comment "The user's comment, with the selected quote"
        string status "pending | delivered"
    }

    speech_drafts {
        string id PK "The future messages.id of the speech"
        string session_id "Owning session"
        string turn_id FK "References turns(id)"
        string agent_key "Speaker"
        string kind "speech | plan | merge | synthesis"
        integer round_number "Round or graph step"
        string graph_node_id "Nullable: graph node"
        datetime started_at "When the speech first started"
        json state "Tool loop state + tool_record_ids"
        datetime updated_at "UTC timestamp"
    }

    tool_calls {
        string id PK "UUID4"
        string session_id FK "References sessions(id)"
        string message_id FK "Nullable: references messages(id)"
        string agent_key "Invoking agent key"
        string tool_name "Qualified tool name (e.g. sandbox__execute_python_code)"
        json arguments "Tool input arguments dictionary"
        text output "Raw tool output or error string"
        string status "success | error | denied"
        string decision "Tool security verdict: allow | approved | deny | hard | rejected | timeout"
        string risk "Risk class the verdict turned on"
        text rule "Matched rule, granted scope, mode:<mode> or a marker"
        string approver "local | remote when a person answered"
        string turn_id "Nullable: the turn that ran it"
        datetime started_at "Nullable: when it began to run"
        datetime created_at "UTC timestamp"
    }

    artifacts {
        string id PK "UUID4"
        string session_id FK "References sessions(id)"
        string artifact_type "markdown | code | mermaid | json"
        string title "Artifact header/title"
        text content "Code, diagram syntax, or markdown text"
        string language "python | typescript | markdown | mermaid | json"
        datetime created_at "UTC timestamp"
    }

    session_agents {
        string id PK "UUID4"
        string session_id FK "References sessions(id)"
        string agent_key "Unique agent identifier key"
        string name "Agent display name override"
        string role "Agent role/title override"
        text system_prompt "System prompt override"
        string card_color "Agent card colour ('' = derived from the key)"
        text icon_path "Material icon name or image path"
        json config_snapshot "Whole AgentConfig, frozen at lock time"
        datetime created_at "UTC timestamp"
        datetime updated_at "UTC timestamp"
    }
```

---

## 2. Table Specifications

### 2.1. `sessions` Table ([SessionModel](file:///d:/MultiAgentDebateOrchestration/app/database/models.py#L16-L42))
Represents a single multi-agent collaboration workspace or discussion thread.

| Column | Type | Nullable | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | No | `uuid4()` | Primary key. |
| `title` | `VARCHAR(255)` | No | `'New Debate Session'` | Session title displayed in the sidebar. A conversation with a placeholder title takes the first sentence of the orchestrator's first official speech; after that only the person changes it (`app/orchestration/session_title.py`). |
| `strategy` | `VARCHAR(50)` | No | `'sequential_debate'` | Selected debate strategy (`single_agent_chat`, `sequential_debate`, `adversarial_debate`, `orchestrator_led`, `parallel_dispatch`, `graph_debate`, `adaptive_graph`). Rows saved under the retired `free_debate` / `sequential_review` names are mapped to `sequential_debate` on read by `resolve_strategy_name()`. |
| `max_rounds` | `INTEGER` | No | `3` | Maximum specialist debate rounds per user turn (`fixed` mode). |
| `round_mode` | `VARCHAR(24)` | No | `'fixed'` | Round termination mode: `'fixed'` (fixed max rounds) or `'until_verified'` (diagnostic completion mode — see [Diagnostic Completion Mode](../orchestration/completion-mode.md)). Added by `_ADDED_COLUMNS`. |
| `safety_max_rounds` | `INTEGER` | No | `10` | Safety round cap (`3..30`) for `until_verified` mode, kept separate from `max_rounds`. Added by `_ADDED_COLUMNS`. |
| `sub_debates` | `BOOLEAN` | No | `False` | Whether two specialists may settle an open issue on the side between rounds or graph steps ([Debate Strategies §2-b](../orchestration/debate-strategies.md)). Off by default because it adds calls nobody chose. |
| `sub_debate_rounds` | `INTEGER` | No | `2` | Maximum rounds of one sub-debate (1–5), where a round is one speech from each of the two. Kept apart from `max_rounds`. Added by the lightweight migration in `session.py`. |
| `parallel_limit` | `INTEGER` | No | `3` | How many agents may run concurrently in one round. Read only by `parallel_dispatch`; assignments beyond it queue on a semaphore rather than being dropped. Added by the lightweight migration in `session.py`, so existing databases get `3`. |
| `active_agents` | `JSON` | No | `[]` | Array of agent keys participating in this session. |
| `known_agents` | `JSON` | No | `[]` | Every agent that existed when this roster was last saved. `active_agents` is an allow-list, so without this a key missing from it cannot be told apart from an agent that did not exist yet — which made every conversation show newly added agents as switched off. |
| `custom_instructions` | `TEXT` | No | `''` | User-defined custom instructions injected into every agent prompt. |
| `decision_ledger` | `TEXT` | No | `''` | Decision ledger the orchestrator rewrites after rounds and synthesis; placed directly before each call's turn instruction. Written only when a turn completes. See [Conversation Memory](../orchestration/context-memory.md). |
| `ledger_through_id` | `VARCHAR(36)` | Yes | `NULL` | Id of the last message folded into the ledger. |
| `transcript_summary` | `TEXT` | No | `''` | Rolling summary of old messages folded when the context window filled. |
| `summary_through_id` | `VARCHAR(36)` | Yes | `NULL` | Id of the last message the summary covers; a summary whose anchor is missing is discarded. |
| `personas_locked` | `BOOLEAN` | No | `False` | Locks session personas once the first user message is received. |
| `workspace_dir` | `TEXT` | No | `''` | Workspace this conversation uses; empty means the `conf.json` default. Unlike personas it never locks — it must be changeable mid-debate. |
| `graph_id` | `VARCHAR(64)` | No | `''` | Graph file (`data/graphs/<id>.json`) used by the graph debate strategy. |
| `graph_snapshot` | `JSON` | Yes | `NULL` | The graph the latest turn actually ran, frozen at turn start — editing or deleting the file mid-debate does not affect it. |
| `created_at` | `DATETIME` | No | `utc_now` | UTC creation timestamp. |
| `updated_at` | `DATETIME` | No | `utc_now` | UTC last updated timestamp. |

### 2.2. `messages` Table ([MessageModel](file:///d:/MultiAgentDebateOrchestration/app/database/models.py#L44-L61))
Stores the sequential transcript of messages exchanged during a debate.

| Column | Type | Nullable | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | No | `uuid4()` | Primary key. |
| `session_id` | `VARCHAR(36)` | No | - | Foreign key referencing `sessions.id` (ON DELETE CASCADE). |
| `sender_key` | `VARCHAR(50)` | No | - | Identifier key of sender (`user`, `orchestrator`, `architect`, etc.). |
| `sender_name` | `VARCHAR(100)` | No | - | Display name of the sender at the time of message creation. |
| `sender_role` | `VARCHAR(100)` | No | `''` | Role of the sender at the time of message creation. |
| `content` | `TEXT` | No | `''` | Text content of the message. |
| `round_number` | `INTEGER` | No | `0` | Debate round number (`0` for user input, planning, synthesis). |
| `msg_type` | `VARCHAR(30)` | No | `'agent'` | Message classification: `'user'`, `'orchestrator'`, `'agent'`, `'system'`. |
| `created_at` | `DATETIME` | No | `utc_now` | **Ordering key, not the speech time.** The row is inserted after the LLM reply arrives, so this is roughly the *end*; in a parallel round it is overwritten with `round base time + dispatch index (ms)` so a reload replays in dispatch order. |
| `started_at` | `DATETIME` | Yes | - | Wall-clock time the speech actually started (taken before the stream opens). |
| `finished_at` | `DATETIME` | Yes | - | Wall-clock time the speech actually finished, including a speech that ended in failure. Taken outside the write lock, so waiting to commit is not counted. |
| `turn_started_at` | `DATETIME` | Yes | - | Set **only** on the synthesis speech that closed a turn: when that turn's opening request was recorded. `finished_at - turn_started_at` is the turn's total elapsed time, shown in the report footer and the Markdown export. Recorded explicitly rather than inferred, because an interjection right after planning is also a `user` row with `round_number=0`. `NULL` elsewhere, which also marks the row that closed a turn. |
| `graph_node_id` | `VARCHAR(64)` | Yes | - | Graph debate only: the node that produced this message. Needed because one agent can sit on several nodes. |
| `graph_port` | `VARCHAR(8)` | Yes | - | Graph debate only: the output port this message left through — `out` for agent and merge speeches, `yes`/`no` for a gate verdict. NULL for notes attached to a node that are not its output (the visit-cap notice). The live overlay, a refreshed page and a reopened conversation all count visits, gate branches and flowed wires from this column. |
| `turn_id` | `VARCHAR(36)` | Yes | - | The turn this record belongs to (`turns.id`). NULL for rows written before turns were recorded. |
| `speech_no` | `INTEGER` | Yes | - | Speech number, fixed for the conversation and shown as `S14` (ADR-052). Only agent and orchestrator speeches; NULL for user messages, notes and speeches written before the column. Failed speeches keep theirs, so gaps are allowed. Added to old databases through `_ADDED_COLUMNS`. |
| `turn_meta` | `JSON` | Yes | - | The record's role in the turn's flow: `{"kind": ...}` with `opening`, `interjection`, `plan`, `speech`, `merge`, `gate`, `nomination` (+ `speakers`), `assignment` (+ `tasks`), `note`, `failure`, `interrupted`, `synthesis`, `kernel_replay` (+ `kernels`). Interrupted turns are rebuilt from these values, not from the sentences in `content`. See [Interrupted Turns](../orchestration/turn-recovery.md). |

`revisions` (`JSON`, nullable) holds a speech's versions that are not live, oldest number first: `n`, `content`, `msg_type`, `llm_meta`, `started_at`, `finished_at`, `tool_record_ids`. It is `NULL` until the speech is run again. The row itself always holds the live version, so readers need no filter. `KIND_SPEECH` rows also keep `turn_meta.prompt_tail`, the last prompt message, for that retry ([Retrying One Speech §2](../orchestration/speech-revisions.md#2-versions)).

`started_at` equals `finished_at` for records that take no time (a person's message, a speaker-selection note). Both are `NULL` for rows written before v0.6.1.2: the migration deliberately adds them without a default, because backfilling would make every old speech appear to start and finish at the moment of migration. The chat feed and the Markdown export show such rows with the single `created_at` value and without calling it a start or an end ([`app/common/timestamps.py` `speech_timing`](file:///d:/MultiAgentDebateOrchestration/app/common/timestamps.py)).

### 2.3. `tool_calls` Table ([ToolCallRecordModel](file:///d:/MultiAgentDebateOrchestration/app/database/models.py#L63-L78))
Logs every MCP tool invocation executed by an agent during a turn.

| Column | Type | Nullable | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | No | `uuid4()` | Primary key. |
| `session_id` | `VARCHAR(36)` | No | - | Foreign key referencing `sessions.id` (ON DELETE CASCADE). |
| `message_id` | `VARCHAR(36)` | Yes | `None` | Optional foreign key referencing `messages.id` (ON DELETE SET NULL). |
| `agent_key` | `VARCHAR(50)` | No | - | Agent key that initiated the tool call. |
| `tool_name` | `VARCHAR(100)` | No | - | Qualified tool name (e.g. `filesystem__write_file`). |
| `arguments` | `JSON` | No | `{}` | JSON dictionary of inputs sent to the tool. |
| `output` | `TEXT` | No | `''` | Raw string result or error output returned by the MCP server. |
| `status` | `VARCHAR(20)` | No | `'success'` | `'success'`, `'error'`, or `'denied'` (tool security refused it; nothing ran). |
| `decision` | `VARCHAR(20)` | No | `''` | Tool security verdict (v0.10.0): `allow`, `approved`, `deny`, `hard`, `rejected`, `timeout`. Empty = ran without a gate. |
| `risk` | `VARCHAR(20)` | No | `''` | Risk class the verdict turned on (`write`, `net`, `exec_flagged`, …). |
| `rule` | `TEXT` | No | `''` | Matched rule, granted scope, `mode:<mode>`, or a marker (`once`, `repeat`, `unattended`, `unattended:taint`, `gate-error`, `taint`, `plan:read_only`). |
| `approver` | `VARCHAR(20)` | No | `''` | `local` (server PC) or `remote` when a person answered the card. |
| `turn_id` | `VARCHAR(36)` | Yes | - | The turn that ran the call. |
| `file_change` | `JSON` | Yes | `NULL` | ADR-066: for a successful write tool, the path, `added`/`removed` counts and a unified diff with three lines of context (or a `note` saying why it was not compared). `NULL` for other calls. |
| `started_at` | `DATETIME` | Yes | `NULL` | When the call began to run, after the verdict and any approval. `NULL` for a call that never ran (denied, no readable name) and for rows written before the column existed. Used by the [3D stage's replay](../ui/components.md). |
| `created_at` | `DATETIME` | No | `utc_now` | When the result was recorded, which is when the call ended. |

The four security columns are explained in [Tool Security §8](../mcp/tool-security.md).

**A call is committed the moment the tool returns**, with `message_id` empty; the speech's own commit
fills it in. Previously the rows went in with the speech, so a speech cut by a restart lost the record
of tools it had already run. A row whose `message_id` is still empty after its turn was interrupted
belongs to a speech that never finished; resuming links it to that speech or to an "interrupted" note.

### 2.4. `artifacts` Table ([ArtifactModel](file:///d:/MultiAgentDebateOrchestration/app/database/models.py#L80-L92))
Persists individual output artifacts synthesized by the Master Orchestrator at the end of a debate.

| Column | Type | Nullable | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | No | `uuid4()` | Primary key. |
| `session_id` | `VARCHAR(36)` | No | - | Foreign key referencing `sessions.id` (ON DELETE CASCADE). |
| `artifact_type` | `VARCHAR(30)` | No | `'markdown'` | Category: `'code'`, `'markdown'`, `'mermaid'`, or `'json'`. |
| `title` | `VARCHAR(255)` | No | `'Synthesized Artifact'` | Human-readable title for the artifact viewer tab. |
| `content` | `TEXT` | No | `''` | Raw text content of the artifact. |
| `language` | `VARCHAR(50)` | No | `'markdown'` | Syntax highlighting language (e.g. `'python'`, `'mermaid'`). |
| `created_at` | `DATETIME` | No | `utc_now` | UTC creation timestamp. |

### 2.5. `session_agents` Table ([SessionAgentModel](file:///d:/MultiAgentDebateOrchestration/app/database/models.py))
Holds a session's agent personas, their card appearance, and — from the first user message onward —
the frozen operating configuration that makes a started conversation self-contained.

| Column | Type | Nullable | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | No | `uuid4()` | Primary key. |
| `session_id` | `VARCHAR(36)` | No | - | Foreign key referencing `sessions.id` (ON DELETE CASCADE). |
| `agent_key` | `VARCHAR(50)` | No | - | Key of the agent (e.g., `'architect'`). |
| `name` | `VARCHAR(100)` | No | `''` | Customized display name. |
| `role` | `VARCHAR(150)` | No | `''` | Customized role description. |
| `system_prompt` | `TEXT` | No | `''` | Customized system prompt. |
| `card_color` | `VARCHAR(40)` | No | `''` | Card colour for this conversation. Empty means "not chosen", and the colour is derived from the agent key instead. |
| `icon_path` | `TEXT` | No | `''` | Material icon name, or the path to an uploaded image under `data/agent_icons/`. |
| `config_snapshot` | `JSON` | Yes | `NULL` | The whole `AgentConfig` frozen at lock time. `NULL` marks a conversation locked before this column existed; those keep following the live `conf.json`. |
| `created_at` | `DATETIME` | No | `utc_now` | UTC creation timestamp. |
| `updated_at` | `DATETIME` | No | `utc_now` | UTC update timestamp. |

`card_color` and `icon_path` also live inside `config_snapshot`. They are duplicated into columns
because drawing a card needs them without parsing JSON, and because they must attach to rows written
before the snapshot column existed.

> **Unique Constraint**: A compound unique constraint `uq_session_agent` exists across `(session_id, agent_key)`, ensuring only one persona record exists per agent per session.

### 2.6. `turns` Table ([TurnModel](file:///d:/MultiAgentDebateOrchestration/app/database/models.py))
One debate turn — from a person's request to its synthesis. Written in the same commit as the opening
request; every message and tool call of the turn points to it.

| Column | Type | Nullable | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | No | `uuid4()` | Primary key. |
| `session_id` | `VARCHAR(36)` | No | - | Owning session. |
| `status` | `VARCHAR(20)` | No | `'running'` | `running`, `completed`, `failed` (engine exception), `interrupted` (found `running` at start-up), `abandoned` (a new request was sent instead of resuming). |
| `phase` | `VARCHAR(20)` | No | `'planning'` | `planning`, `debating`, `synthesizing`, `completed` — the first hint of where to resume. |
| `opening_message_id` | `VARCHAR(36)` | Yes | - | The request that opened the turn. |
| `config` | `JSON` | No | `{}` | Participants, strategy, rounds, parallel limit, custom instructions, workspace, skill designations, mentioned files (`attachments`: workspace paths, never content) and the graph (`graph`, graph debate only) at the start. A resumed turn finishes with these even if the roster changed meanwhile. |
| `stopped_early` | `BOOLEAN` | No | `0` | Set when synthesis starts after a stop request, so a turn cut during synthesis keeps that fact. |
| `paused_seconds` / `resumed_count` | `INTEGER` | No | `0` | Time spent interrupted and times resumed; the report's elapsed time names them. |
| `error` | `TEXT` | No | `''` | Why a `failed` turn stopped. |
| `usage` | `JSON` | Yes | - | Tokens and LLM time of the whole turn (v1.5, [LLM Integration §6](../agents/llm-integration.md)). |
| `checkpoint` | `JSON` | Yes | - | `{start, end, changed}` workspace snapshots (v1.5, [Workspace Checkpoints](../orchestration/workspace-checkpoints.md)); `reverted_at` once reverted. |
| `memory` | `JSON` | Yes | - | Ledger and summary (with anchors) when the turn completed — used to fork at this turn (v1.5). A direct ledger edit also updates the latest turn's copy ([Conversation Memory §4.1](../orchestration/context-memory.md#41-editing-it-directly)). |
| `rating` | `JSON` | Yes | - | A person's 👍/👎 and note from the compare page (v1.5). |
| `started_at` / `updated_at` / `finished_at` | `DATETIME` | | | Turn timestamps. |

Sessions gained `converge_early` (default on), `token_budget` (0 = none), `ask_user` (default off; the
expert page creates conversations with it on) and `forked_from` (v1.5). `messages.llm_meta` now also
carries the speech's `usage` and, for a speech resumed from a draft, `resumed_at`
([ADR-048](../../lectures/05-adr/ADR-048-token-and-time-mini-charts.md)).

Sessions also have `project_instructions` (default on; easy and trial conversations are created with it off),
and the table `project_instruction_approvals` keeps, per workspace path, the approved `AGENTS.md` hash, text and
`approved_at` ([Project Instructions](../agents/project-instructions.md)). `turns.config.project_instructions`
holds the version a turn used.

### 2.6.1. `ledger_revisions` Table ([LedgerRevisionModel](file:///d:/MultiAgentDebateOrchestration/app/database/models.py))
One row each time the decision ledger changes, written right away during the turn (the ledger column itself is
only written when a turn ends). It carries the open issues with their fixed numbers, so issue numbers can be matched
across the conversation and the screen can show how the open issues changed round by round
([Conversation Memory §2.2.2](../orchestration/context-memory.md#222-fixed-issue-numbers-and-the-revision-history-adr-051),
[ADR-051](../../lectures/05-adr/ADR-051-fixed-issue-ids-and-ledger-revisions.md)). There is no separate issue table.

| Column | Type | Nullable | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | No | `uuid4()` | Primary key, chosen by the writer. |
| `session_id` | `VARCHAR(36)` | No | - | Owner; `ON DELETE CASCADE`, and cascades on ORM delete of the session. |
| `turn_id` | `VARCHAR(36)` | Yes | - | The turn that changed the ledger. `NULL` for a direct edit between turns. No foreign key, like `messages.turn_id`. |
| `seq` | `INTEGER` | No | `0` | Order within the session. `created_at` can repeat (the Windows clock ticks about every 15 ms). |
| `round_number` | `INTEGER` | No | `0` | Round (graph: step). `0` for a direct edit. |
| `kind` | `VARCHAR(16)` | No | `'round'` | `round`, `step`, `subdebate`, `final`, `resume`, `retry`, `edit`. |
| `reason` | `VARCHAR(120)` | No | `''` | The event's `reason`, e.g. `Round 2`. |
| `ledger` | `TEXT` | No | `''` | The full ledger at that point. |
| `open_issues` | `JSON` | No | `[]` | `[{"no": 3, "text": "…"}]`, text without the tag. Read instead of parsing `ledger` each time. |
| `decided` / `rejected` | `INTEGER` | No | `0` | Item counts only; the items are in `ledger`. |
| `issue_high` | `INTEGER` | No | `0` | The largest issue number used so far. Numbers are never reused. |
| `message_id` | `VARCHAR(36)` | Yes | - | The note a direct edit (`edit`) left. |
| `created_at` | `DATETIME` | No | `utc_now` | When it was written. |

Deleted with the conversation (sidebar), with a discarded turn (`session_ops.discard_turn`, by `turn_id`) and by the
trial server's ORM delete. A fork copies the rows inside its boundary with new ids.

---

### 2.7. `speech_drafts` Table ([SpeechDraftModel](file:///d:/MultiAgentDebateOrchestration/app/database/models.py))
The in-progress state of a speech that uses tools, so an interrupted speech continues after its last
finished tool instead of starting over. Deleted in the speech's own commit; a surviving row is an
unfinished speech. Details in [Interrupted Turns §5](../orchestration/turn-recovery.md).

| Column | Type | Nullable | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | No | - | The `messages.id` the speech will be recorded under — fixed in advance so tool rows written before a cut link to the resumed speech. |
| `session_id` / `turn_id` | `VARCHAR(36)` | No | - | Owners. `turn_id` cascades on ORM delete of the turn. |
| `agent_key` / `kind` / `round_number` / `graph_node_id` | | | | Which speech this draft belongs to (`turns.draft_key`). |
| `started_at` | `DATETIME` | No | `utc_now` | When the speech first started; the resumed card counts from here. |
| `state` | `JSON` | No | `{}` | Tool loop state (`SPEECH_STATE_VERSION`): messages as sent, text segments, calls used, limit, window, tool logs, file hashes of write calls (`open_writes`, `known_files`), outside content read (`tainted_by`) — plus `tool_record_ids`. |
| `updated_at` | `DATETIME` | No | `utc_now` | Last save. |

---

### 2.7.1. `speech_comments` Table ([SpeechCommentModel](file:///d:/MultiAgentDebateOrchestration/app/database/models.py))
A user's comment on part of a speech, waiting for that agent's next speech. Marked delivered in the commit that records that speech ([Retrying One Speech §6](../orchestration/speech-revisions.md#6-inline-comments)).

| Column | Type | Nullable | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | No | `uuid4()` | Primary key. |
| `session_id` | `VARCHAR(36)` | No | - | Owner; cascades on ORM delete of the session. |
| `message_id` | `VARCHAR(36)` | No | - | The speech the comment is on. Removed with it when a turn is discarded. |
| `agent_key` | `VARCHAR(50)` | No | - | That speech's speaker, the only recipient. |
| `round_number` | `INTEGER` | No | `0` | That speech's round, for the prompt's wording. |
| `quote` | `TEXT` | No | `''` | The selected rendered text (up to 1,000 characters). |
| `comment` | `TEXT` | No | `''` | The user's comment (up to 4,000 characters). |
| `status` | `VARCHAR(20)` | No | `pending` | `pending` or `delivered`. |
| `delivered_message_id` / `delivered_at` | | Yes | - | The speech that carried it, and when. |
| `created_at` | `DATETIME` | No | `utc_now` | Delivery and display order. |

---

### 2.8. `messages_fts` — search index (v1.5)

An external-content FTS5 table over `messages.content` with the `trigram` tokenizer, kept in sync by
`AFTER INSERT/UPDATE/DELETE` triggers and filled once (`rebuild`) when first created
([app/database/search.py](file:///d:/MultiAgentDebateOrchestration/app/database/search.py)). Created by
`init_db` for SQLite; if FTS5 or trigram is missing, search falls back to `LIKE` only.

On PostgreSQL there is no such table. `PostgresBackend` creates three indexes on `messages` instead:
`ix_messages_content_trgm` (GIN `gin_trgm_ops`, finds rare words through `ILIKE`), `ix_messages_created_at`
(walks recent speeches until the row cap, for common and short words) and `ix_messages_content_words`
(GIN `to_tsvector('simple', left(content, 100000))`, the word-start fallback). Search tries them in that
order under time limits. See [ADR-041](../../lectures/05-adr/ADR-041-postgresql-compatibility.md).

## 3. Session Initialization & Connection Management

The database connection engine is configured in [app/database/session.py](file:///d:/MultiAgentDebateOrchestration/app/database/session.py):

```python
engine = create_async_engine(db_url, echo=False, future=True, **engine_options(db_url))
if engine.dialect.name == "sqlite":
    configure_sqlite(engine, db_url)     # busy_timeout + WAL, per connection
elif engine.dialect.name == "postgresql":
    configure_postgresql(engine)         # strip NUL characters from parameters
session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
```

> Until v0.7.1 this page showed a WAL comment and `connect_args` that were never in the code. The
> engine used SQLite's defaults — which is exactly what failed (see below).

### SQLite concurrency (v0.7.1)

With no configuration, Python's SQLite driver waits **5 seconds** for a lock and then raises
`database is locked`, and in the default rollback-journal mode every write transaction creates and
deletes `multiagent.db-journal`. On Windows a file that another process has open cannot be replaced,
so a brief open by a virus scanner, the search indexer, or a backup/sync agent is enough to fail a
write. Windows schedules exactly those jobs while the user is away — and a final synthesis report
was lost that way while the screen was locked.

`configure_sqlite()` sets three pragmas on every new connection:

| Pragma | Value | Why |
| :--- | :--- | :--- |
| `busy_timeout` | 30000 ms | A message write is milliseconds; anything holding the lock for 30 s is an outside process, and that much is survivable. |
| `journal_mode` | `WAL` | No journal file created and deleted per write, and readers stop blocking the writer. |
| `synchronous` | `NORMAL` | The recommended pairing with WAL: a power cut may lose the last few transactions but never corrupts the file. |

WAL coordinates processes through shared memory (`-shm`), which network file systems do not
guarantee, so **WAL is not enabled when the database is on a network location** — a UNC path, or a
Windows drive whose `GetDriveTypeW` is `DRIVE_REMOTE`. `busy_timeout` still applies there. The
`-wal`/`-shm` files next to the database were already excluded by both packaging scripts.

Measured against a real lock held for 7 seconds by another connection: before, `journal_mode=delete`,
`busy_timeout=5000`, and the write failed with `database is locked` after 5.5 s; after,
`journal_mode=wal`, `busy_timeout=30000`, and the write waited 7.0 s and succeeded.

### Never silently dropping a write (v0.7.1)

The engine used to catch a failed message commit, log one line, roll back, and move on — sensible
for keeping the debate alive, but the final synthesis took the same path, so the deliverable reached
the screen and then vanished on the next reload.

Every engine write — a speech with its tool records, the artifacts, a user message, a note — now goes
through `TurnRecorder.persist()`:

1. **Retry.** On failure it rolls back (skip that and every later commit in the session fails too)
   and tries again after `PERSIST_RETRY_DELAYS` (2 s, then 5 s), on top of SQLite's own 30 s wait.
   Rows are rebuilt for each attempt with the same ids, because a rollback detaches the objects that
   were added.
2. **Keep it anyway.** If every attempt fails, `save_unpersisted()` writes the content as Markdown to
   `data/unsaved/<time>-<session>-<kind>-<rand>.md`, with the session id and the error in a header.
   The final synthesis is named `synthesis` so it is the first thing a person finds.
3. **Say so.** A `persist_failed` event raises a notification that stays until it is closed — this
   tends to happen while nobody is watching, and a toast that fades is useless then.

It never raises (except cancellation): a write failure that stopped the debate would cost every
speech still to come.

### Table Auto-Creation
When the application starts up inside `lifespan()` in [app/main.py](file:///d:/MultiAgentDebateOrchestration/app/main.py#L33-L35), it calls `init_db(db_url)`. This executes:
```python
async with engine.begin() as conn:
    await conn.run_sync(Base.metadata.create_all)
```
This guarantees that all required tables and constraints are created automatically without requiring separate migration tools.

### Columns added later

`create_all` creates missing *tables*; it never adds a column to a table that already exists. So
before it runs, `_add_missing_columns()` walks the `_ADDED_COLUMNS` map, compares it against the
SQLAlchemy inspector, and issues `ALTER TABLE ... ADD COLUMN` for whatever is absent — idempotent, and
skipped entirely for a table `create_all` just created. The map's values are SQLite syntax; on other
databases `_column_ddl_for()` takes the type from the model and keeps only `NOT NULL DEFAULT ...`.

```python
_ADDED_COLUMNS = {
    "messages": {..., "turn_id": "VARCHAR(36)", "turn_meta": "JSON", "revisions": "JSON"},
    "tool_calls": {..., "turn_id": "VARCHAR(36)", "file_change": "JSON", "started_at": "DATETIME"},
    "turns": {"stopped_early": "BOOLEAN NOT NULL DEFAULT 0", "usage": "JSON", "checkpoint": "JSON",
              "memory": "JSON", "rating": "JSON"},
    "sessions": {"personas_locked": ..., "workspace_dir": ..., "known_agents": ..., "parallel_limit": ...,
                 "decision_ledger": ..., "ledger_through_id": ..., "transcript_summary": ..., "summary_through_id": ...,
                 "graph_id": ..., "graph_snapshot": ..., "converge_early": ..., "token_budget": ...,
                 "ask_user": ..., "forked_from": ...},
    "session_agents": {"config_snapshot": "TEXT",
                       "card_color": "VARCHAR(40) NOT NULL DEFAULT ''",
                       "icon_path": "TEXT NOT NULL DEFAULT ''"},
}
```

This is why an existing `multiagent.db` can be carried across upgrades without a migration tool.
It does not move a SQLite database to PostgreSQL: a new `db_url` starts empty.
Note the deliberate asymmetry: `config_snapshot` is nullable because `NULL` carries meaning
("locked before this column existed"), while the appearance columns default to `''` because "not
chosen" and "no row yet" want the same behaviour.

### SQL is never built from strings (injection)

Everything a person types — a trial visitor's name, search text, session titles — reaches the database
only through the ORM or bound parameters. The trial login, for example, compares the visitor's name key
with `TrialUserModel.name_key == …`; the PIN never reaches SQL (only its scrypt hash is stored), and the
user id in the login cookie is used, after its signature is checked, only as a primary key (`db.get`). A
name such as `' OR '1'='1` is just a name: it asks to be registered like any new name.

The one place that does put text into SQL is this backfill, because table and column names cannot be bound
parameters. They come only from `_ADDED_COLUMNS` in the same file, and `_identifier()` /
`_column_ddl()` refuse anything that is not a plain identifier or a plain column definition (no `;`,
comments or unbalanced quotes) before the statement runs.
[tests/test_sql_strings.py](file:///d:/MultiAgentDebateOrchestration/tests/test_sql_strings.py) fails if
code anywhere in `app/` passes an f-string, `+`, `%` or `.format()` string to `text()` / `execute()`
outside this function and the connection `PRAGMA busy_timeout`; the trial login cases are in
`tests/test_trial_auth.py`.

### Running on PostgreSQL (ADR-041)

Set `db_url` to `postgresql+asyncpg://…`. SQLite never checked foreign keys, string lengths or NUL characters,
so the app had grown to rely on that. On PostgreSQL:

| What | How it is kept the same |
| :--- | :--- |
| String lengths | `String(n)` compiles to `TEXT` (`@compiles` in `models.py`). Nothing was ever length-checked. |
| Foreign keys | Every key to `sessions.id` has `ON DELETE CASCADE`, so deleting a conversation is not blocked by the trial or easy tables. |
| NUL characters | A `before_cursor_execute` hook strips them from parameters (`configure_postgresql`). JSON values are already escaped. |
| Search | Same rule, different index: see §2.8. |
| Starting together | `prepare_schema` takes `pg_advisory_xact_lock`, so processes do not race on `CREATE`. |
| Live turns of another process | `no_other_instance` / `instance_presence` keep a restart from marking them interrupted. |

A debate also commits before waiting on an LLM (`SpeechRunner._release_connection`), so a slow answer holds no
connection. Running several processes on one database is still not supported: the turn runner, live updates,
approval cards, `llm_concurrency` and MCP runtimes all live in process memory.
