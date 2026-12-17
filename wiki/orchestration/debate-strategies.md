# Debate Strategies

A strategy answers two questions for every round: **who speaks, in what order**, and **what
instruction is attached to each turn**. It never decides *what* an agent says — that comes from
the agent's persona and the transcript. One strategy also answers a third: **do they speak one
at a time, or all at once** (`parallel_dispatch`).

The orchestrator is not part of a round. It plans before round 1 and synthesises after the last
round, so every strategy excludes it from the speaker list. One strategy does not use it at all:
Single-Agent Chat (§2.0) has no plan, no ledger and no synthesis.

---

## 1. Where the order comes from

Order and stance live on the agent, not in the strategy. Both are `agents.<key>` fields in
`conf.json`, both are editable from the roster, and both are frozen into the session snapshot
when a conversation starts.

| Field | Meaning | Edited by |
|-------|---------|-----------|
| `debate_priority` | Speaking order inside a round; lower speaks earlier. Ties keep `conf.json` order. | Dragging agent cards in the roster |
| `debate_stance` | `proponent` / `critic` / `diagnostician` / `neutral` — used by sequential & adversarial strategies | The ⋮ menu on an agent card |

> **Why not hardcode the order?** It used to be `{"architect": 0, "coder": 1, "critic": 2}`
> inside the strategy. Once agents could be created from the UI, every key missing from that
> table collapsed to the same priority and was pushed to the back — and in the adversarial
> strategy it fell into `others`, neither proposing nor critiquing. The only agent key left in
> `strategies.py` is `orchestrator`, and that is structural rather than a role.

---

## 1-b. The order is shown before the debate starts (v0.5.0)

Only Sequential Debate speaks in card order. Adversarial Debate interleaves the camps, so two
proponents and one critic run `A → C → B`; neutrals always go last regardless of priority; and
the orchestrator-led and parallel strategies decide per round. Without that on screen, users
reasonably assume the card order is the speaking order and conclude that dragging a card did
nothing.

The roster now renders the computed order under the agent cards, with a line saying how much
to trust it:

```text
발언 순서:  1. System Architect  →  2. Security & Quality Critic  →  3. Senior Python Engineer
제안 ↔ 비판 교차 · 중립은 맨 뒤 (카드 순서와 다를 수 있습니다)
```

| Strategy | Note shown |
| :--- | :--- |
| Single-Agent Chat | 이 에이전트 한 명이 한 턴에 한 번 답합니다 · 오케스트레이터의 계획·결정 장부·최종 합성은 없습니다 |
| Sequential Debate | 카드 순서 그대로 · 각자 앞 에이전트의 결론을 이어받습니다 |
| Adversarial Debate | 제안 ↔ 비판 교차 · 중립은 맨 뒤 (카드 순서와 다를 수 있습니다) |
| Orchestrator-Led | 매 라운드 오케스트레이터가 지명합니다 · 아래는 지명 실패 시의 순서 |
| Parallel Dispatch | 동시 실행 (한 번에 최대 N명, 나머지는 순차로 밀림) — arrows become `·` |
| Graph Debate | 그래프 설정에 따름 — no order is listed |
| Adaptive Graph | 오케스트레이터가 턴마다 정합니다 — no order is listed |

The preview calls **the same function the engine calls** — `strategy.get_speakers_for_round()`
— rather than reimplementing the ordering. A second implementation would eventually disagree
with the first, and the screen is what people believe. It refreshes on card drag, stance
change, participation toggle, strategy change, parallel-limit change, and session switch.
Camp colours are applied only under Adversarial Debate; elsewhere stance is not read, and
colouring it would assert a rule that is not in effect.

---

## 2. Built-In Debate Strategies

```mermaid
graph TD
    subgraph S1 ["1. Sequential Debate (sequential_debate)"]
        direction LR
        SQ1["1st by priority"] -->|hands over| SQ2["2nd by priority"] -->|hands over| SQ3["3rd by priority"]
    end

    subgraph S2 ["2. Adversarial Debate (adversarial_debate)"]
        direction LR
        AD1["proponent"] <===>|Alternating Critique| AD2["critic"]
    end

    subgraph S3 ["3. Orchestrator-Led (orchestrator_led)"]
        direction LR
        OL1["Orchestrator"] -->|names who speaks| OL2["Only the named agents"]
    end

    subgraph S4 ["4. Parallel Dispatch (parallel_dispatch)"]
        direction LR
        PD0["Orchestrator"] -->|task A| PD1["Agent A"]
        PD0 -->|task B| PD2["Agent B"]
        PD0 -->|task C| PD3["Agent C"]
        PD1 --> PD4["Orchestrator merges the round"]
        PD2 --> PD4
        PD3 --> PD4
    end
```

### 2.0. Single-Agent Chat (`single_agent_chat`) ([ADR-067](../../lectures/05-adr/ADR-067-single-agent-chat.md))
- **Key**: `single_agent_chat` — first in `STRATEGY_MAP`, so first in the strategy dropdown. Not the default.
- **Display Name**: 단일 에이전트 채팅 (Single-Agent Chat)
- **Speaker**: the first checked specialist by `debate_priority`, alone. The roster keeps one specialist checked
  in this strategy (checking one unchecks the others; switching to it keeps the first card); a locked session keeps
  its checks and the engine still calls only the first. No specialist checked → `TurnPreparer.setup` raises
  before the user message is recorded or personas are frozen.
- **Rounds**: always 1 (`fixed_rounds = 1` overrides the session's `max_rounds`).
- **No orchestrator** (`uses_orchestrator = False` → `DebateState.orchestrated = False`):
  - no plan and no plan approval; a resumed turn does not re-plan;
  - the decision ledger is neither updated (`update_ledger` returns `False`) nor sent in speech prompts
    (`state.prompt_ledger`); the stored ledger and `ledger_through_id` are left as they are, so a later debate
    turn's first update reads the chat turns too; speech retry skips the ledger correction;
  - context folding is written by the answering specialist instead of the orchestrator;
  - the turn ends in `SynthesisPhaseExecutor.close_without_synthesis`: no report, no artifacts, no ledger —
    memory is persisted, drafts settled, the turn marked completed, and `turn_completed` is sent with
    `chat: true`, `consensus: false` and `synthesis_id` set to the reply. Interjections that arrive after the reply
    are recorded and deferred to the next turn.
- **Closing card**: `turns.closing_message(messages, orchestrated=…)` — the synthesis for orchestrated turns, the
  last specialist speech otherwise. Turn actions (changed-files chip, fork, skill draft, usage panel) attach to it
  live and on reload; the headless `conclusion` is its text; a chat turn's skill draft is written by the
  answering specialist without a ledger.
- **Everything else is shared**: tools and approval cards, agent questions, interjection and stop, speech retry,
  resuming interrupted turns (`CONTINUABLE_STRATEGIES`), workspace checkpoints, token budget.
- **UI**: the orchestrator card shows `사용 안 함`; the ledger panel is hidden; `최대 라운드` (shown as 1),
  `합의되면 일찍 끝내기` and `쟁점은 따로 토론` are disabled with their values kept; the artifact / result viewer
  is collapsed (splitter at 100 %, separator locked) and restored to its previous split on switching back.
  The session card and roster badge count one agent.
- **API**: `create_session` requires exactly one specialist in `agents` for this strategy.
- **Ideal For**: questions and iterative edits with one expert, at one LLM call per turn.

### 2.1. Sequential Debate (`sequential_debate`)
- **Key**: `sequential_debate`
- **Display Name**: 순차 토론 (Sequential Debate)
- **Speaker Order**: every active specialist, ordered by `debate_priority`.
- **Turn Instruction**: each speaker is told to take the **previous speaker's conclusion as
  input** — naming them explicitly — and either build on it or challenge it. From Round 2 onward,
  the first speaker receives the baton from the previous round's closing speaker (e.g. a
  `diagnostician` agent's reproduction report). `diagnostician` agents are instructed to convert
  prior critiques into execution-grounded evidence (reproduction tests, tracebacks, `file:line`
  root-cause locations) without modifying production files, and `proponent` agents in Round 2+ are
  instructed to fix root causes rather than patching symptoms ([ADR-049](../../lectures/05-adr/ADR-049-execution-grounded-diagnostician-and-stagnation-observer.md)).
- **Characteristics**: one pass per round with an explicit hand-off, so somebody always owns
  the previous conclusion.
- **Ideal For**: feature development, skeleton projects, formal design workflows.

> This strategy is the merger of the former `free_debate` and `sequential_review`. Once ordering
> moved to `debate_priority`, the two called the same agents in the same order, and the only
> difference left was the hand-off instruction — so "free debate" was not free, it was simply an
> unlabelled sequential pass. Sessions stored under either old key are mapped here by
> `resolve_strategy_name()`.

### 2.2. Adversarial Debate (`adversarial_debate`)
- **Key**: `adversarial_debate`
- **Display Name**: 디베이트 (Debate & Critique)
- **Speaker Order**: interleaves `proponent` agents with `critic` agents, each side internally
  ordered by `debate_priority`; `diagnostician` agents run immediately after the clash to verify
  contested claims via sandbox/test execution; `neutral` agents speak last.
- **Turn Instruction**: stance-specific — proponents propose and answer challenges head-on;
  critics must produce reproducible counter-examples rather than vague concerns.
- **Fallback**: if either side is empty, there is nothing to alternate, so it degrades to a
  single priority-ordered pass. Nobody is ever silenced by an unset stance.
- **Ideal For**: threat modelling, architectural refactoring, verifying critical algorithms.

### 2.3. Orchestrator-Led (`orchestrator_led`)
- **Key**: `orchestrator_led`
- **Display Name**: 오케스트레이터 지명 (Orchestrator-Led)
- **Speaker Order**: decided per round by the orchestrator, which is given the transcript so far
  and the roster and asked to name **only the agents this round needs**. Unlike the other
  strategies, not everyone speaks every round — one name is a valid answer.
- **Recorded**: the names, the stated reason, and who was *not* called all land in the feed.
- **Implementation note**: the selection call goes out on a copy of the orchestrator with tools
  and sequential thinking **disabled**. It is a routing question, not a speech — with tools
  attached it starts reading files, and with the step-by-step protocol injected it writes
  `Thought 1..N` instead of the requested JSON.
- **Robustness**: a non-JSON answer is scraped for known agent keys in order of appearance. If
  the endpoint is unreachable, or no known key is found, it falls back to `debate_priority`
  order **and records that it did** — silently running a different order is the worst outcome.
- **Ideal For**: long, open-ended sessions where calling every agent every round wastes tokens.

### 2.4. Parallel Dispatch (`parallel_dispatch`)
- **Key**: `parallel_dispatch`
- **Display Name**: 병렬 지시 (Orchestrator Parallel Dispatch)
- **Round shape**: dispatch → concurrent execution → merge. The other three strategies run one
  speaker at a time, so a round costs the *sum* of the turns; here it costs the *slowest* one.
- **Dispatch**: the orchestrator is asked for a per-agent task
  (`{"assignments": [{"agent": ..., "task": ...}], "reason": ...}`), told that the named agents
  answer simultaneously and that overlapping tasks mean duplicated work. Calling one agent is a
  valid answer; calling everyone is not required.
- **What each agent sees**: its own task, plus a board of **who else is working on what** — but
  none of their answers. Every prompt for the round is built *before* the first coroutine
  starts, so a fast sibling's reply cannot leak into a slower one's context. Agents are told to
  state assumptions rather than guess at another agent's output.
- **Merge**: after the round the orchestrator writes an interim synthesis — combined conclusion,
  contradictions and how they are judged, unverified assumptions, open items. That message is
  the input to the next round's dispatch. Without it nobody in the debate has ever seen the
  round as a whole, and contradictions survive to the final synthesis.
- **Concurrency limit**: `sessions.parallel_limit` (UI: **동시 실행**, default 3) caps how many
  run at once via an `asyncio.Semaphore`; extra assignments queue rather than being dropped.
  A local single-GPU endpoint (Ollama, vLLM, LM Studio) turns five simultaneous requests into
  timeouts, which surface as "the agent did not answer".
- **Robustness**: an unreachable endpoint or an unparseable dispatch falls back to running
  *everyone concurrently without tasks* — the dispatch was lost, not the parallelism — and the
  fallback is recorded in the feed. A broken `assignments` array is still scraped for known
  agent keys. With only one specialist active, no dispatch call is made at all.
- **Human interjections and stop**: honoured at **round boundaries only**. The other strategies
  can look between speakers; here that gap does not exist because everyone is already running.
  A stop request during a round skips the interim merge and goes straight to final synthesis.
- **Ideal For**: independent workstreams that do not need each other's output within the round —
  design + skeleton + threat review of the same feature, or auditing several modules at once.

> **Implementation notes.** Parallel speaking breaks two assumptions the sequential engine could
> take for granted. Concurrent `db.add`/`commit` on the shared `AsyncSession` raises
> `IllegalStateChangeError`, so `SpeechRunner.speak()` takes a `db_lock` covering the record block only —
> the LLM call stays outside it. And because messages are reloaded in `created_at` order,
> finishing order would otherwise reshuffle the transcript on every refresh; `SpeechRunner.speak()` accepts
> an explicit `created_at` stamped in dispatch order, and `state.messages` is re-sorted to match.

### 2.5. Graph Debate (`graph_debate`) — engine (v0.9.0)
- **Key**: `graph_debate` · **Display Name**: 그래프 토론 (Graph) · `runs_graph = True`
- **Idea**: instead of an order derived from cards, a person draws **who feeds whom**. Parallel
  branches, joins and review loops come from the drawing, not from strategy code. The card sort and
  the other four strategies are untouched; the engine branches once, before the round loop
  (`GraphRunner.run_graph`), and shares planning, synthesis, artifacts and the ledger.
- **Graph**: `data/graphs/<id>.json`, chosen per session (`sessions.graph_id`) and frozen at each turn
  start into `sessions.graph_snapshot`. Nodes `start` · `agent` · `merge` · `gate` (yes/no) · `end`;
  each wire carries `full`, `digest` (`## 요지` only) or `refs` (long code referenced). Schema,
  validation and scheduling are pure code in
  [app/orchestration/graphs/graph.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/graphs/graph.py), tested
  without an LLM.
- **Participants**: the agents placed in the graph — not the roster checkboxes.
- **Execution — supersteps**: nodes that received new input run together in one step (bounded by
  `parallel_limit`, same `db_lock`/`created_at` rules as parallel dispatch); outputs are delivered when
  the step ends. A node with `wait: "all"` waits for every **forward** input once — loop (back) edges,
  found by DFS from `start`, are never waited on, or a loop that has not run yet would stall the join
  forever. A gate forwards its verdict note **plus the inputs it judged**, so a node sent back sees why
  and what. A step is a round for the UI, interjections, stop and ledger updates.
- **Context — wires are the scope**: a node gets the pinned goal (request, user record, plan), its
  incoming wires rendered by their carry, its own previous speech if it runs again, and the node
  instruction; the ledger is added before the instruction as for every call. `sees: "all"` gives an
  agent node the regular three-tier transcript instead.
- **Stopping**: `end` becomes ready (that step is not run) · no node can run (recorded, with any join
  still waiting) · the step cap · a stop request. All but the last go on to synthesis. A node's visit
  cap defaults to the session's **최대 라운드**, which in this strategy means "how often a node may run
  again in one turn"; the step cap is the sum of all caps, so the graph is never cut short within them.
- **Validation** (on turn start and in the roster): one `start`, at least one reachable `end`, agents
  that exist and are enabled (and not the orchestrator), gate questions, valid ports, and **no loop
  that bypasses every gate** — checked as "the graph without gate nodes is acyclic". A first version
  checked whether a strongly connected component contained a gate and let `구현 → 취합 → 구현` through
  whenever it shared a component with a gated loop. Invalid graphs raise `GraphTurnError` before the
  user message is recorded; the roster shows the same report.
- **Gate**: a tool-less orchestrator copy answers `{"decision": "yes"|"no", "reason"}`. Anything else —
  including "no problem" in prose — takes the node's `default` branch and the note says so.
- **UI today**: the roster shows a graph picker, the validation summary, the concurrency limit,
  **그래프 편집** / **새 그래프** (open the canvas editor at `/graphs/<id>`), and **현재 카드 순서로
  만들기** (a chain of the checked specialists in card order). While this strategy is selected the
  participation checkboxes show the graph's agents and are locked. The editor is described in
  [UI Components §1.6](../ui/components.md). While a turn runs the roster preview becomes a live
  execution overlay, and chat cards carry node badges ([UI Components §1.2.2](../ui/components.md)).
- **Run state from the record** ([app/orchestration/graphs/graph_run.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/graphs/graph_run.py)):
  every node output stores its node and port (`messages.graph_node_id`, `graph_port`), so visit counts, gate
  branches and flowed wires are counted from messages alone. `GraphRunTracker` builds the same picture from
  live events, from the runner snapshot plus this turn's messages after a refresh, and from the database for
  a finished conversation. Only "which nodes are running now" and "why it stopped" come from events;
  `TurnRun.graph` keeps them for a refreshed page. `end` counts as reached when its incoming wires flowed,
  since the engine stops the moment they do.
- **File shape**: `GraphSpec.dump()` writes each node's `id`, `type` and only the fields that differ from
  the defaults, with integer `pos`; reading fills the defaults back in. The turn snapshot uses the
  same shape.

### 2.6. Adaptive Graph (`adaptive_graph`) ([ADR-034](../../lectures/05-adr/ADR-034-adaptive-graph-and-sub-debates.md))
- **Key**: `adaptive_graph` · **Display Name**: 적응형 그래프 토론 (Adaptive Graph) · `runs_graph = True`,
  `draws_graph = True` (`uses_graph_file` is false, which is what the API, the benchmark and the session card check).
- **Idea**: the same engine as Graph Debate, but the orchestrator draws the graph for this turn instead of a person
  drawing it in advance. Everything after the drawing — scheduler, wires, gates, overlay, badges, resume — is §2.5.
- **When**: once, after planning and plan approval and right before the first node, so the drawing takes the approved
  task split as input. Then it is frozen for the turn. It is **not** changed while running; replay depends on that.
- **Participants**: the checked specialists. The checkboxes stay live, and drawing an unchecked agent fails validation.
- **Base graph**: a graph picked in the row (labelled 기준 그래프) is shown to the orchestrator as the thing to adapt. The
  file is never written. A base that cannot be read means drawing from scratch.
- **Answer format** (`app/orchestration/graphs/graph_draft.py`, no LLM): `{"name", "reason", "nodes", "edges"}`, with edges as
  `{"from", "to", "port"?, "carry"?}`. Reading fills in what models get wrong: `start`/`end` nodes, edge ids, port names,
  and `wait: "all"` on a merge of two or more non-gate branches (the two branches of one gate never arrive together, so
  those stay `any`). Only known fields are read, so a drawing cannot turn off `plan` on the start node.
- **Limits**: `validate_graph` first, then visit caps clamped to the session's 최대 라운드, at most 12 nodes besides start
  and end, at most 40 worst-case calls, at least one specialist.
- **When it goes wrong**: a wrong answer gets one retry that quotes the errors. After that, or on a connection failure,
  the turn runs the base graph if it validates against the checked agents, otherwise the card order as one chain. The
  note is recorded with `msg_type="error"` like a failed nomination. With at most one specialist no call is made.
- **Record**: a note of kind `graph_draft` holds `spec` and `fallback` in `turn_meta`, with the reason and the edges as
  text. Resume reads this instead of asking again (`turns.drawn_graph`). `sessions.graph_snapshot` is written too, for
  the reopened screen and the saved document.

---

## 2-b. Sub-debates (any strategy)

A conversation setting, not a strategy: **쟁점은 따로 토론** (`sessions.sub_debates`, off by default). It sits between
peer consultation (one question, one answer, kept as the asker's tool output) and another whole round.

```mermaid
flowchart LR
    R["Round / step ends<br/>ledger updated"] --> Q{"Open issue<br/>in the ledger?"}
    Q -->|no| N["Next round / step"]
    Q -->|yes| A["Orchestrator decides<br/>(tool-less, JSON)"]
    A -->|no| N
    A -->|"two agents, one issue"| S["(A → B) × sub_debate_rounds"]
    S --> C["Orchestrator's conclusion"]
    C --> L["Ledger updated"]
    L --> N
```

- **Trigger**: at a boundary between rounds or graph steps (`SubDebateRunner.run_if_needed`). No call is made unless the
  ledger has an open issue, so an issue-free turn costs what it did. Not after the last round: nothing would read it.
- **Opening**: only a well-formed `{"open": true, "issue", "agents": [a, b], "reason"}` naming two different participating
  specialists opens one. Unlike nominations, agent keys are not scraped from prose; a guess would spend calls nobody chose.
  When the orchestrator uses a System 1 decision LLM (`DecisionCaller.evaluate_sub_debate`, [ADR-034](../../lectures/05-adr/ADR-034-adaptive-graph-and-sub-debates.md)),
  the check runs in two stages instead: stage 1 asks `conflict_i` (`noul`) for each open issue (up to the 16 most recent)
  to find the highest-conflict issue above `threshold`; stage 2 asks `settles` for that issue along with `party_<key>` for
  every candidate specialist and picks the top two if `settles` and at least one specialist meet `threshold`.
- **Rounds**: `sessions.sub_debate_rounds` (1–5, default 2), set in the box right of the switch. A round is one speech from
  each of the two. It is kept apart from `max_rounds`: neither value reads the other, and a sub-debate uses up no main
  round. The turn's config freezes it, so a resumed turn finishes with the value it started with. All rounds run even if the
  two agree; deciding that would cost a call per round or scraping a marker from the prose.
- **Limits**: two per turn, one per boundary. Not opened once the token budget is spent or a stop is pending. If the budget
  runs out inside, it stops before the next round and concludes from what was said. Inside, peer consultation is off and
  tool iterations are capped at 3, so it cannot branch again.
- **What speakers see**: the goal, pinned user record and plan, a digest of the preceding discussion, and this exchange.
- **Joining back**: speeches of kind `subdebate_speech` are left out of every other speaker's context, including the two
  participants' next round, and out of the ledger, summaries and synthesis (`turns.in_main_record`). The feed and the saved
  document keep them. The conclusion stays in the record, and the ledger is updated right after it so the next speaker
  does not read the issue as still open. Graph nodes read only their wires, so `context_for_node` and `run_gate` add this
  turn's conclusions explicitly (`memory.sub_debate_block`).
- **Failure**: a speaker with no response ends the exchange and the orchestrator concludes from what was said. With nothing
  said, it closes with a note and no conclusion. A stop request ends it without a conclusion; the issue stays open in the
  ledger.
- **Resume**: the boundary's record (`turns.sub_debate_at`) holds the issue, the pair and the speeches, so an interrupted
  sub-debate continues from the next speaker without asking again, and a finished one is not repeated.

---

## 3. Adding a Custom Debate Strategy

Strategies are plugins: no app code changes, and the source update package leaves them alone
([ADR-042](../../lectures/05-adr/ADR-042-plugins.md), [Host Tools and Plugins §4](../agents/host-tools.md#4-loading-plugins)).
A working example to copy is [consensus_voting.py](../../docs/examples/plugins/strategies/consensus_voting.py).

1. Put a subclass of `BaseDebateStrategy` in a file under `strategies/` (`plugins.strategies_dir`) and restart.
   A package can register it through the `mado.strategies` entry point group instead.
   ```python
   # strategies/consensus_voting.py
   from app.orchestration.strategies import BaseDebateStrategy, order_by_priority, specialists_of


   class ConsensusVotingStrategy(BaseDebateStrategy):
       name = "consensus_voting"
       display_name = "합의 투표 (Consensus Voting)"

       def get_speakers_for_round(self, active_agents, round_num, state):
           # `specialists_of` drops the orchestrator; `order_by_priority` applies debate_priority.
           return order_by_priority(specialists_of(active_agents))

       def turn_instruction(self, agent, speakers, index, state):
           return "[투표] 앞선 제안 중 하나를 고르고 그 이유를 밝히세요."
   ```
   Read `debate_priority` / `debate_stance` off the agent rather than matching on `agent.key` —
   agent keys are user-defined and a key you hardcode today may not exist tomorrow.
   One object serves every conversation, so keep per-debate state out of its attributes.
2. The loader adds it to `STRATEGY_MAP`. It appears in the web UI dropdown, the headless API, the built-in MCP server
   and `app.services.bench`. It cannot take a built-in or legacy name: stored conversations hold those. If it does not appear,
   the reason is in the log, in `GET /api/plugins` and on an amber icon next to the strategy selector.
3. If your strategy needs an LLM call to pick speakers, set
   `orchestrator_selects_speakers = True` instead of calling the model from the strategy —
   strategies stay pure, and the engine performs the call (and the fallback) in
   `DebatePhaseExecutor.select_speakers()`. For a round that runs its speakers concurrently, set
   `orchestrator_dispatches_parallel = True`; the engine then runs the whole round through
   `ParallelRoundRunner.run_parallel_round()` (dispatch, `asyncio.gather` under the session's
   `parallel_limit`, interim merge) instead of the one-speaker-at-a-time loop.
4. If a built-in strategy key is retired while sessions may hold it, add it to
   `LEGACY_STRATEGY_ALIASES` so those conversations keep running. A removed plugin falls back to the default strategy,
   logged once. The stored name survives only until the web UI saves that conversation's settings: opening it, changing
   a setting or sending a message can write the default name back, so after restoring the plugin, pick the strategy again.

**When a strategy fails.** The engine asks through `speakers_for_round` and `instruction_for_turn`, not directly. If
`get_speakers_for_round` raises or names nobody in this debate, the round runs in priority order and the timeline records
`[발언자 지명 실패]` with the reason, so nobody believes the chosen strategy ran. Agents outside this debate are filtered
out. A failing `turn_instruction` means no instruction for that turn, with a warning in the log. The roster's order
preview calls the same function, so it shows the order the engine would really use.
