# UI Components Reference

The web application workspace is organized into four primary UI components in [app/ui/components/](file:///d:/MultiAgentDebateOrchestration/app/ui/components/) alongside the dedicated persona editor page.

```text
+-----------------------------------------------------------------------------------+
|  Header Bar: App Title | MCP Server Status Chips (FS/Mem/Git/Sandbox) | Refresh  |
+---------------------+---------------------------------------+---------------------+
|                     | Top: Agent Roster & Controls          |                     |
|                     | [x] Architect [x] Coder [x] Critic    |                     |
|                     | Strategy: [Sequential v] Rounds: [3]  |                     |
| Left Sidebar:       +---------------------------------------+ Right Panel:        |
| - [+ New Chat]      | Center: Chat & Debate Feed            | Artifact Viewer     |
| - Session 1         | - [User] Prompt...                    | [Report] [Code]     |
| - Session 2         | - [Orch] Planning...                  | [Mermaid] [JSON]    |
| - Session 3         | - [Architect] Design...               |                     |
|                     |   v [Tool: write_file] (Accordion)    | Content &           |
|                     | - [Coder] Implementation...           | One-click Copy/DL   |
|                     | - [Critic] Audit...                   |                     |
|                     | - [Orch] Final Synthesis...           |                     |
|                     +---------------------------------------+                     |
|                     | Input: [ Type message here...    ] [>]|                     |
+---------------------+---------------------------------------+---------------------+
```

---

## 1. Component Breakdown

> Every component exposes an `alive` property and silently ignores updates once its page has been
> deleted. Debates outlive the page that started them (see
> [engine-lifecycle.md](../orchestration/engine-lifecycle.md#4-who-owns-the-running-turn)), so a
> late event arriving at a closed tab must not raise.
>
> Until v0.5.2 the sidebar was the exception — it checked only that its container *existed*, not
> that it was still alive. NiceGUI is deliberately silent when an element *update* lands on a
> deleted client (an async callback resuming after teardown is not a user bug), but **creating an
> element, `clear()`, `ui.notify` and `ui.download` all warn**: `Client has been deleted but is
> still being used`. Almost everything the sidebar draws happens *after* an `await`, so
> `refresh_list()` now reads first and draws second, re-checking `alive` in between — which also
> removes the blank-then-filled flash the old order produced. That warning is emitted once per
> process, so leaving a benign one in place would hide the next real use-after-free.

### 1.1. Session Sidebar ([app/ui/components/sidebar.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/sidebar.py))
- **`+ New Chat` Button**: Instantiates a fresh debate session and clears the workspace.
- **Token and time panel** (bottom of the sidebar, ADR-048): the open conversation's usage. Expanding it shortens the session list. See [§1.3.12](#1312-token-and-time-charts-adr-048).
- **Session List**: Displays historical sessions, by default ordered by `updated_at` descending.
- **Sorting** (v0.8.3): a selector next to `세션 목록` — `최근 변경` (the old order, default), `이름순`,
  `시작 시간순` (first user message, the time the card shows), `완료 시간순` — plus a direction
  button. Each key starts in its natural direction (names A→Z, times newest first).
  - *Completion* is when the latest turn's **synthesis** finished (`finished_at` of the newest row
    with `turn_started_at`, which only synthesis rows carry). Interjections after the synthesis or a
    turn in progress do not move it. Conversations older than the timing columns fall back to the
    last orchestrator message. While sorting by completion the card shows `완료 MM-DD HH:MM` instead of
    the start time, so the order does not look wrong.
  - Sessions without the value (`시작 전`, `완료 전`) stay at the bottom in **both** directions; ties
    fall back to most recently changed.
  - Names compare case-insensitively and ignore leading emoji and symbols — `🛒 이커머스 …` sorts
    under `이`, not after every letter.
  - The choice is a viewer preference, so it lives in the browser (`localStorage["mado.sessionSort"]`),
    restored once the page connects; a malformed value falls back to the default. There is no
    `storage_secret`, so NiceGUI's per-user storage is not available.
  - Pure logic in `sort_sessions()` / `title_sort_key()` / `last_completion_times()`, tested in
    `tests/test_session_sort.py`.
- **Badges & Metadata**: Displays the first user message time and an `N Agents` badge.
  - `N` is the number of agents that take part in *that* conversation (`active_agent_count()`): the
    agents left checked in its roster, or — under Graph Debate, where the graph decides who speaks —
    the orchestrator plus the agents placed on the selected graph (`1` when no graph is selected or
    the file cannot be read). The roster's `N Agents Active` badge counts the same way.
  - Saving the roster (`on_config_changed`) redraws the list when that number changes: a participation
    toggle, `모두 선택` / `모두 선택 해제`, a different strategy or a different graph. It is called on every
    keystroke in the instructions box too, so it does not redraw otherwise. Graphs shared by several
    conversations are read once per redraw. Tested in `tests/test_sidebar_agent_count.py`.
- **First title**: the first planning prompt of a new conversation asks the orchestrator to start with a single `# ...` level-1 heading summarizing the topic (`TITLE_INSTRUCTION`). A conversation with a placeholder title (`New Collaborative Debate`, `API Debate`) takes that summary heading—falling back to the first sentence when no non-generic `#` heading is present—from the orchestrator's first official speech
  ([session_title.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/session_title.py)), announced by `session_titled` so the list redraws at once. It is written before the plan card opens, so the waiting notification (§1.3.11) already carries it.
  - **What counts as a title**: a leading `# ...` heading (after any reasoning trace, `## 최종 결론` marker, or quote notice) wins unless it is a generic label such as `토론 계획` or `Plan`; explicit `제목:` / `Title:` prefixes are stripped. Otherwise thought (`Thought N`, the native trace, `<think>`), `##`–`######` headings, labels such as `**핵심 목표**`, `1. 핵심 목표` or `핵심 목표:`, block quotes (the attachment-failure notice has this shape), code and tables are skipped and the first sentence is used. Markdown marks are removed and the title is cut at 80 characters. A speech with only headings uses the first one; a speech that is all thought gives no title, and the next official speech of that turn tries again.
  - **Who wins**: the write is conditional on the placeholder, so a rename made earlier, or while the plan streams, stays. Beginner and trial conversations start with their own title and are not touched. A conversation that already had an official orchestrator speech in an earlier turn keeps its name, placeholder or not, so old conversations do not change. A failed plan is not an official speech; the next turn's plan titles the conversation.
  - **Discarding**: when `discard_turn` removes the speech the title came from and no official speech is left, the placeholder returns (plan card `거부`, 긴급 종료, discarding an unfinished turn). A title the person changed stays.
  - Another tab's list picks up the new title at its next redraw, like a rename made in another tab.
- **승인 대기 badge** (ADR-037): an amber `승인 대기 N` on a conversation whose turn is waiting for a person, in the list and in search results. See §1.3.11.
- **Per-card actions**: ✏️ rename · 💾 export the whole conversation as Markdown ·
  **» continue in a fresh session** · 🗑 delete. A forked conversation (v1.5) also has a **compare**
  button that opens it next to its original (§1.7, new tab).
- **Search** (v1.5): a box above the list searches titles and speeches
  ([app/database/search.py](file:///d:/MultiAgentDebateOrchestration/app/database/search.py)). On SQLite,
  terms of three characters or more use the FTS5 `trigram` index over `messages` (kept in sync by
  triggers); shorter terms — common in Korean ("캐시", "보안") — use `LIKE`. On PostgreSQL every term is
  `ILIKE`, found through a `pg_trgm` GIN index or by walking recent speeches, and a scan that takes over
  3 seconds falls back to word starts with a note above the results. All terms must appear in one speech; failure notes are skipped; quotes and `%`/`_` are taken literally. While a query is typed the
  list shows one row per conversation (newest match first) with the matching passage and the number of
  matching speeches; title-only matches say so. Clicking a match opens the conversation, expands that
  card, scrolls it to the centre and rings it briefly (`ChatFeed.reveal_message`), and stops auto-follow.
  Events that redraw the list keep the search. The card's date tooltip shows the conversation's total
  LLM usage (`turns.usage`).
- **» Continue** (v0.5.0): creates a new conversation that inherits the workspace, the
  knowledge graph, the agent roster and the previous conclusion — clearing only the
  transcript. Disabled while that session's debate is running, because the conclusion does
  not exist yet. See
  [Session Handoff](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/session-handoff.md).

### 1.2. Agent Roster Control ([app/ui/components/roster/](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/control.py))

> The persona button's tooltip element is created once at build time and only its text is swapped
> afterwards. `Element.tooltip()` builds a new `q-tooltip` in whatever slot is current, so calling it
> from a background callback after the page was replaced raised
> `The parent element this slot belongs to has been deleted.`

- **Agent Toggle Cards**: Allows users to include or exclude specific specialists (e.g. toggling the Critic off for faster brainstorming). The Master Orchestrator is fixed and always enabled.
- **Select all / none**: `모두 선택` and `모두 선택 해제`, under the `⚠️ 에이전트 추가·삭제와 …` hint
  (`AgentCardsComponent.on_select_all`). They set every specialist's participation for *this conversation*. The orchestrator
  is left alone and `conf.json` is untouched. They follow the checkbox lock: both are disabled under Graph
  Debate and in a started conversation. `AgentCardsComponent.fill` re-syncs them, because every lock change
  redraws the cards. Afterwards they redraw the cards, the `N Agents Active` badge and the order preview,
  and save the conversation, the same as a single toggle.
- **Card anatomy**: drag handle · avatar on the top line, then name with `수정됨` / stance /
  `이 대화 전용` badges and role *below* it (v0.9.1: always stacked — side by side, the row wrapped only
  for long names, so cards disagreed in shape) · participation checkbox · ⋮ menu (stance, disable,
  delete) · model line · tool, skill and modal buttons (icon over `도구 N` / `스킬 N` / `모달 N`, `stack`). The checkbox
  scopes to *this conversation*; everything in the ⋮ menu writes to `conf.json`. They are deliberately
  one layer apart — side by side they are indistinguishable and the mistake is expensive.
- **Card border** (v0.5.1): normally the border reports participation — indigo when enabled, grey when
  not. An agent whose `card_color` was chosen explicitly gets that colour instead, but only while it is
  enabled, so the border never stops answering "is this agent in?" first. Agents with no chosen colour
  look exactly as they did before, which is why an upgrade does not repaint an existing roster.
- **Reordering**: cards are dragged to set `debate_priority`; the lifted card fades and the drop edge
  is marked. See [roster-editing.md](../agents/roster-editing.md#5-speaking-order-by-drag).
- **View options** (v0.9.1): two checkboxes beside the roster title, held on the roster instance only
  (not saved; a reload turns them off).
  - `요약 보기` — each card is just avatar + name, no checkbox or ⋮ menu; role and model are in the
    tooltip. Participation still shows as the dimmed style.
  - `비활성 에이전트 숨기기` — cards unchecked for this conversation are not built, the
    `꺼둔 에이전트` row is hidden, and a `비활성 N개 숨김` note ends the card row. Unchecking a card
    while this is on redraws the row so the card disappears at once.
  - Dragging keeps working in both modes. A drop re-ranks the **full** roster list relative to the
    target card, so hidden agents keep their position in the speaking order.
- **Speaking-order preview** (v0.5.0): a line under the cards showing the order this round will
  actually run in, plus a note saying how much to trust it. Only Sequential Debate follows card
  order; Adversarial interleaves the camps and the orchestrator-led/parallel strategies decide per
  round. It refreshes on drag, stance change, participation toggle, strategy change, parallel-limit
  change, and session switch — and it computes the order by calling the engine's own
  `strategy.get_speakers_for_round()` rather than reimplementing it. See
  [debate-strategies.md §1-b](../orchestration/debate-strategies.md).
- **Card width**: `min-w-[270px] max-w-[340px]`. The name row also carries `min-w-0 overflow-hidden`
  so the *name* truncates when space runs out. Without it the row could not shrink below its content,
  `truncate` never engaged, and the stance badge overflowed onto the checkbox and ⋮ button.
- **Dynamic Live Refresh**: Rendered inside a reactive container (`cards_row`). When personas are updated via the persona editor or config reloads, `refresh_agent_cards()` rebuilds the cards in place, so labels, roles, order, and badges update without a page reload.
- **Configuration Tooltips**: Hovering over an agent card reveals its configured model, endpoint URL, and sequential thinking mode.
- **Strategy Dropdown**: Selects between `sequential_debate`, `adversarial_debate`,
  `orchestrator_led`, `parallel_dispatch`, `graph_debate` and `adaptive_graph`. Populated from `STRATEGY_MAP`, so a
  newly registered strategy appears without touching the UI.
- **Agent Cards**: Drag to reorder (writes `debate_priority` to `conf.json`); the ⋮ menu sets `debate_stance` and can disable or delete the agent.
- **종료 방식 (Round Mode, v2.5) & Max Rounds / Safety Cap**: Switches between **최대 라운드** (`fixed`, slider $1$ to $5$ rounds + `합의되면 일찍 끝내기`) and **진단 완료까지** (`until_verified`, enabled on round-based orchestrated strategies). In `until_verified` mode, the slider and convergence switch are replaced by **안전 상한** (`3`–`30` rounds, default `10`) and an amber `진단자 필요` badge whenever no `diagnostician` specialist is active ([Diagnostic Completion Mode](../orchestration/completion-mode.md)).
- **합의되면 일찍 끝내기** (v1.5, default on, `fixed` mode): ends the debate when two consecutive ledgers of the turn
  have no open issues and no new decisions ([Conversation Memory §2.6](../orchestration/context-memory.md)).
- **에이전트 질문 받기** (v1.5): specialists may ask the person a question mid-speech
  ([Ask the User](../agents/ask-user.md)). New conversations start with it on.
- **쟁점은 따로 토론** (default off): two specialists may settle an open issue on the side between rounds or graph
  steps ([Debate Strategies §2-b](../orchestration/debate-strategies.md)). The box right of the switch sets the maximum
  rounds of one sub-debate, separate from 최대 라운드; it stays in place, dimmed and locked, while the switch is off. In the
  feed those speeches are indented and badged 서브 토론, without a round number because they sit between rounds; the opening
  note and the conclusion stay at full width with their own badges.
- **토큰 예산** (v1.5, empty = none): the turn concludes at the next round boundary once its input+output
  tokens reach this number.
- **동시 실행 (Parallel Limit)**: How many agents run at once inside one round, stored as
  `sessions.parallel_limit`. Shown **only** while the selected strategy declares
  `orchestrator_dispatches_parallel` — every other strategy runs one speaker at a time and would
  never read it, and a control that does nothing is worse than no control. Lower it for a local
  single-GPU endpoint.
- **그래프 row (v0.9.0)**: shown only for 그래프 토론. A graph picker, a status line with the
  validation summary, **그래프 편집** (enabled once a graph is picked), **새 그래프** (saves a
  start → end graph, stores the choice on the session, then opens the editor) and **현재 카드 순서로
  만들기**. While this row is visible the participation checkboxes show whether each agent is placed in
  the graph and are disabled — in this strategy the graph decides who takes part, and a checkbox that
  changes nothing would mislead. Below it: a read-only preview of the graph, a one-line run summary and
  **크게 보기** — see §1.2.2.
  For 적응형 그래프 토론 the same row appears with the picker labelled **기준 그래프** (optional), the checkboxes stay
  live because the checked specialists take part, and the preview shows the graph the orchestrator drew, also after the
  turn ends, since it has no file to read back.

### 1.2.2. Graph execution overlay (v0.9.0)

- **What is drawn**: the preview canvas (`GraphCanvas(readonly=True)`) and the 크게 보기 dialog show the
  same run state, pushed with `set_run(view)` from `GraphRunTracker.view()`:
  - nodes: running (amber border that pulses; a steady ring under `prefers-reduced-motion`), done
    (chip `✓`, `✓ ×2`), gate verdict (chip `예` / `아니오`, with visit count), failed (`⚠ 실패`), not run
    yet (dimmed), and a `상한` badge when a node hit its visit cap;
  - wires: flowed (thicker), flowing into a running node (amber, animated), not flowed (faded); a gate wire
    that flowed is labelled `예 ✓` / `아니오 ✓`.
- **Which graph**: while a turn runs, the graph frozen for that turn (the file may change mid-turn).
  Afterwards the selected file, with the last turn's state only if the file still equals that turn's
  snapshot — an old picture on an edited graph would show wires flowing that no longer exist
  ("지난 턴 이후 그래프가 바뀌어 실행 표시를 지웠습니다").
- **Summary line**: `N단계 진행 중 — 구현, 보안 검토`, `N단계 마침 — 다음 단계 준비 중` (between steps),
  `N단계에서 끝남 · 최종 합성 노드에 닿음 — 최종 합성 중`, and `지난 턴 · N단계까지 실행` once finished.
- **Refresh**: the page rebuilds the tracker from the runner snapshot (its `graph` state and this turn's
  messages) while a turn runs, otherwise from the database and `sessions.graph_snapshot`. Slicing database
  messages at the last synthesis during a run was wrong: the synthesis is written a moment before the turn
  closes, and a page loaded in between drew an empty graph.
- **Chat badges**: cards from a graph node get `구현 · 2회차`, `판정 · 아니오`, `구현 · 방문 상한`
  (`NodeBadges`, counted per turn in record order); the round badge reads `Step N`. The Markdown export
  writes the same name after the speaker (`— 노드 “구현 · 2회차”`), a `그래프` row in the header and
  `N단계` headings.
- **Lessons**:
  - Update Vue Flow nodes and edges **in place**. Replacing them with new objects of the same id leaves
    them unmeasured (0 × 0) and `fitView` does nothing.
  - Measure after layout settles. A canvas created during the dialog's open transition read every handle
    at 0,0, so wires started at the node's top edge; the dialog canvas is drawn on `show`, and `fit()`
    calls `updateNodeInternals()` first. (In the automated browser pane, hidden pages run no animation
    frames, so measurements there stay 0 until a frame is drawn — not a product bug.)
  - Backward wires (a gate's `아니오` back to an earlier node) use a `loop` edge that dips below the nodes
    it spans; the default curve ran straight behind the node row and hid its label.
  - The roster width limits a wide graph to about 30 % zoom, so extra height does not help — hence a
    dialog, not a taller preview.
- **Custom Instructions Box**: Allows injecting ad-hoc guidelines into all agent prompts for the current session.
- **결정 장부 (Decision Ledger, v0.8.3)**: an expansion directly under the custom instructions
  box, captioned with its character count (`비어 있음` when empty). The orchestrator rewrites it after
  rounds and synthesis; every call carries it directly before the turn instruction. Updated
  live from `ledger_updated`, or from the runner snapshot when a page attaches to a running turn (the
  database only has it once the turn ends). When no run is active, `직접 고치기`
  ([ledger_panel.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/ledger_panel.py)) switches to one
  input per item: unchecking an item under `미해결 쟁점` closes it, and saving appends a `MADO` note to the feed. See
  [Conversation Memory §4.1](../orchestration/context-memory.md#41-editing-it-directly).
- **Persona Settings Button**: Links directly to `/personas/{session_id}`. Displays a lock icon if debate has commenced.
- **MCP Server Chips**: Displays real-time connection states (Green/Orange/Red) and opens diagnostic tooltips on hover. The tooltip names the transport and shows `command:` for a local server, `url:` for a remote one.
- **Built-in `peers` chip**: always shown after the configured servers, whether or not `conf.json`
  mentions it, with a `내장` badge and no switch or delete button; it is not counted in `N/M 연결됨`.
  `peers` is the peer consultation tool (`peers__consult_agent`, `app/agents/consultation.py`), not an
  MCP server — but it is switched on the way a server is, by listing `"peers"` in an agent's
  `allowed_mcp_servers`, so it lives here. The hover tooltip (`PEERS_TOOL_TOOLTIP`) states what it does
  and its limits (orchestrator excluded, one level deep, the consulted agent's tool cap) and
  names the specialists in this conversation who have it on. The agent card's tool dialog and the add
  agent dialog always list `peers` too, instead of flagging it `설정에 없음`; for the orchestrator it
  cannot be newly ticked. `peers` is a reserved MCP server name, like `skills`.
- **Peer targets (`에이전트 선택`)**: in the card's tool dialog, next to the `peers` checkbox (enabled only
  while it is ticked), with a one-line summary (`참여 전문가 전원 · 도구 3회`, `고른 2명 · 도구 0회`…).
  It opens a dialog: a radio between "every other participant this turn" (default, `targets` unset) and
  "only the ones picked", the candidates — every roster agent except the asker and the orchestrator,
  participating or not, each with its avatar (icon and colour) and a `토론 참여`/`토론 불참` badge — and a
  number for the consulted agent's tool cap (0–130, default 3, 0 = no tools). `확인` only updates the tool
  dialog's state; its `저장` writes `allowed_mcp_servers` and, if changed, `peer_consultation` together
  (`set_agent_peer_consultation_in_conf_file`). Like every tool assignment it applies to conversations
  not yet started and is frozen into `session_agents.config_snapshot` at the first message. Not offered on
  the trial or easy pages. Manual: `docs/user_manual/03-core/10-peer-consultation.md`.
- **Add server dialog**: one button covers both kinds. A `로컬 프로세스 (stdio)` / `원격 (HTTP)`
  toggle swaps the field set — command/args/env against url/headers/transport — because the two
  ask for entirely different things and showing both at once leaves the reader guessing which
  half matters. There is deliberately no separate "Remote MCP" button: what the user knows first
  is that they want to attach a server, not that it speaks HTTP.
- **Workspace Field**: The folder every workspace-bound MCP server (`filesystem`, `git`, `memory`,
  `sandbox`) shares, for *this conversation*. Applying it restarts those servers, since each one
  receives its root at spawn time. The value is stored on the session row — `conf.json` is never
  written. Blocked while a debate is running, here or in another conversation.

### 1.2.1. Appearance Editor ([app/ui/components/agent_appearance.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/agent_appearance.py))

One editor serves both places a card's colour and icon can be set — the **에이전트 추가** dialog and
the persona editor — because two copies would drift on how a value is picked or written.

- **Live preview**: an avatar rendered with `style_for_agent()`, the same call the roster and the feed
  make, so what the preview shows is what will be drawn. It is re-created rather than mutated on every
  change: a Material icon and an `img:` image are not the same Quasar property.
- **Colour**: twelve swatches plus a colour picker. Whatever is chosen is stored verbatim, since
  NiceGUI accepts a hex CSS colour and a Quasar palette name through the same `color` argument.
- **Icon**: a Material-icon combobox (free text allowed) or **이미지 업로드**. An upload is written to
  `data/agent_icons/` the moment it is selected, and the returned relative path becomes the value.
- **Change notifications are attached after the widgets are built.** NiceGUI's inputs fire
  `on_value_change` when a value is assigned programmatically too. Wired during construction, the icon
  box — empty, because an uploaded path is not in the Material list — would report itself as a user
  selection and erase the image it was created to display. The same reason a `_syncing` flag guards
  every write-back from code.

### 1.3. Chat & Debate Feed ([app/ui/components/chat_feed/](file:///d:/MultiAgentDebateOrchestration/app/ui/components/chat_feed/feed.py))
- **Color-Coded Message Timeline**: Displays user prompts, orchestrator guidance, and specialist contributions with distinct avatars, roles, and colors.
- **Per-conversation styling** (v0.5.1): the feed does not resolve colours from `conf.json`. The roster
  hands it the agents it is drawing (`set_agent_styles()`) every time it redraws, so a locked
  conversation renders from its frozen snapshot — recolouring an agent today leaves yesterday's
  transcript as it was recorded. An agent with a chosen colour also gets that colour on its message
  border; the red border of a failed turn is never overwritten, because there the colour is the
  message.
- **Real-Time Token Streaming**: Supports incremental token streaming (`start_streaming_message()`, `append_stream_chunk()`, and `_finalize_streaming_message()`). Agent messages stream directly into reactive markdown cards as LLM completion chunks arrive.
- **Speech times** (v0.6.1.2): under the speaker's name each card shows when the speech started
  and finished and how long it took — `10:56:22 → 10:58:27 · 경과 2분 5초`, elapsed to the right of the end time — with the full dated line
  in a tooltip. A streaming card reads `10:56:22 시작 · 진행 중` and is rewritten in place by
  `_finalize_streaming_message()`. Records that take no time (a person's message) and rows from
  before the columns existed show a single time; the latter are never labelled a start or an end,
  because their only timestamp is `created_at`, which is an ordering key written after the reply.
  The end carries a date when it falls on a different local day, so a speech across midnight does
  not read as time running backwards. The Markdown export uses the same rules
  (`app/common/timestamps.py` `speech_timing` / `speech_time_text`) so the two never disagree.
- **Folding Tool Accordions**: Each MCP tool call (input arguments and execution outputs) renders inside an expandable Quasar accordion, preserving timeline readability.
  A tool card appears inside the speaking agent's card as soon as that tool finishes (`tool_executed`), not when the
  speech ends; finishing the speech redraws the cards only if their count differs. A successful write tool's card
  (ADR-066) is titled with the path and `+N −M` (`새 파일 +N`, `변경 없음`, or `비교 안 함`) instead of the tool name
  (kept as the tooltip), and its body starts with a unified diff of that one call, built on the first expand, plus a
  `파일 변경 내역 창` button that opens §1.9 on that call.
- **Status & Progress Banner**: Shows real-time speaker indicators (e.g. `[Senior Python Engineer] 발언 및 분석 중...`) and round counters during execution.
- **Liveness indicators**: while a turn is running the feed says so in three places at once —
  the status bar pulses and brightens (`.feed-status-live`), a sweeping bar runs under it
  (`.feed-progress`), and a strip above the input shows bouncing dots, the current speaker, and
  an **elapsed seconds** counter. The counter is driven by a 1-second `ui.timer`, not by server
  events, because the window that reads as "frozen" — waiting for the first token, or a tool
  call that takes half a minute — is exactly the window in which no event arrives. The strip
  lives *outside* the scroll area: inside it, it would scroll out of view the moment a card is
  expanded, which is when it is needed most. Each phase restarts the counter, so it reads "how
  long has this speaker been going", not "how long since the turn started".
- **Auto-scroll while streaming**: the feed follows new output only while `ScrollFollow.following` (`chat_feed/scroll.py`, the timeline's `scroll`)
  holds, which two things can revoke.
  - **An expanded card.** Expanding is how a reader says "I am reading this", and chunks keep
    arriving from other agents meanwhile. Cards drawn open by the renderer — a speech being
    streamed — do not count: only `CardFolding.toggle()` (a real click, `chat_feed/card_folding.py`) records into
    `CardFolding.user_expanded`, otherwise following would be off for the whole debate. Finalising a
    stream leaves a user-expanded card open, and the jump button never collapses one.
  - **A wheel or touch gesture** on the scroll area (`ScrollFollow.detach`, bound with
    `throttle=0.3`). Direction is deliberately ignored: judging it would re-attach every time
    the reader nudged downward near the bottom. Watching the scroll *position* instead would
    not work at all — our own auto-scroll moves it, so the feed would detach from itself on
    every chunk. Without this, collapsing the last card re-armed auto-scroll and there was no
    way to look back through output that was still pouring in.
  While paused, an amber button in the status bar names the reason — `맨 아래로 (N개 펼침)` or
  `맨 아래로 · 따라가기 재개` — and clicking it clears what it can: a manual scroll, never the
  reader's open cards. To its left, `카드 모두 접기` appears while any card is user-expanded and collapses
  all of them at once (`CardFolding.collapse_all`; `user_expanded` maps each id to its card state for this).
  Cards being streamed stay open. Following resumes unless the reader had also scrolled by hand, and during
  a debate the feed then drops to the bottom, as when the last card is collapsed one by one.
- **Reaching the actual bottom**: scrolling uses `scroll_to(pixels=SCROLL_TO_BOTTOM_PX)` — a
  number larger than any transcript, which the browser clamps — and never `percent=1.0`.
  Quasar converts a percentage using its own *cached* content height, which does not yet
  include the text that just arrived, so percent-scrolling landed a card's height short (over
  200px, measured) and stayed there after the turn ended. The command still executes before Vue
  patches the DOM, so a second pass runs shortly after: `scroll_to_bottom()` raises a flag and
  a 0.2s timer created in `build_ui()` acts on it. The timer must be created there — one made
  inside the streaming consumer task never runs at all (verified: its callback never fired).
- **Input Bar**: an auto-growing textarea. **Enter sends, Shift+Enter breaks the line** — bound
  as `keydown.enter.exact.prevent` (`SUBMIT_KEY_EVENT`). `.exact` makes Vue skip the handler
  entirely while a system modifier is held, so Shift+Enter reaches the browser's default and
  inserts a newline; `.prevent` then stops plain Enter from leaving a stray newline behind in
  the box it is about to clear. The order matters: `.prevent.exact` would call preventDefault
  before the modifier is checked, killing the line break it is supposed to allow.
- **@mentions** (v0.8.0, [app/workdir/files.py](file:///d:/MultiAgentDebateOrchestration/app/workdir/files.py),
  [app/ui/mention_input.py](file:///d:/MultiAgentDebateOrchestration/app/ui/mention_input.py)): typing `@` in the
  input opens a list of the turn's active specialists, the usable skills, and this conversation's
  workspace files and folders. `@specialist @skill` designates a skill. See §1.3.4.
- **Workspace upload button** (`upload_file`, left of the input): saves files into
  `<workspace>/uploads/` and inserts `@path` into the input. See §1.3.4.
- **Abort & edit** (`긴급 종료`): sits next to `정지` while a turn runs, and does the opposite —
  `정지` asks for a conclusion from what has been said, while this one is for a request that was
  wrong to begin with (a typo, the wrong paste, a prompt meant for another conversation).
  Confirmed through a dialog, it kills the task mid-speech, deletes that turn's messages, tool
  records and artifacts, and puts the submitted text back in the input box to be corrected. If
  nothing is left in the conversation it also unlocks the personas — the debate never happened,
  so the roster should be editable again. `DebateRunner.abort()` reports what to delete;
  `app.services.session_ops.discard_turn()` does the deleting.
- **Failure Cards**: A message with `msg_type="error"` — an agent whose endpoint never answered — renders on a rose background with an `응답 없음` badge. `_finalize_streaming_message()` restyles the card in place when a turn that had started streaming ends in failure (`card_updates.set_card_type`), and the card then counts as a failure everywhere — a failed conclusion offers no `스킬로 저장`.
- **Reattachment**: `render_all(messages, streaming_ids=…)` rebuilds the whole feed from a
  snapshot and re-registers any still-streaming card, so a page opened mid-debate keeps receiving
  chunks.
- **Collapse on completion**: a finished speech is clamped to its first three lines, and its tool
  accordions are hidden with it — clamping the prose while leaving five accordions open saves
  nothing. A card being written stays expanded; watching generation is the point of the screen, and
  a clamped card would just cycle three lines. Reloading re-renders finished speeches collapsed.
  The expand control sits top-right and only appears on speeches long enough to clamp
  (`is_clampable()`); a chevron next to a one-line "no objection" is pure noise.
  Clamping uses `max-height`, not `-webkit-line-clamp`, which requires `display: -webkit-box` and
  would break the block layout of mixed markdown. The cut edge is faded with `mask-image` rather than
  an overlaid gradient, so it needs no per-speaker background colour.
- **Copy button**: a `content_copy` button on every card writes the **markdown source** — not the
  rendered text — to the clipboard, whether or not the card is collapsed.
  `navigator.clipboard` exists only in secure contexts (HTTPS or localhost). With the default
  `host = "0.0.0.0"`, a colleague opening `http://<ip>:8000` has no such API, and the button would
  silently do nothing while reporting success. [app/ui/clipboard.py](file:///d:/MultiAgentDebateOrchestration/app/ui/clipboard.py)
  falls back to a hidden textarea and `execCommand('copy')`; the artifact viewer's copy button uses
  the same helper.
- **Buttons at the end of an open card**: a long card that is open also has copy and collapse buttons at its
  bottom, below the tool accordions — the reader finishes at the end of the card, and the buttons used to be
  only at the top. They show only while a collapsible card is open (`card_updates.apply_clamp`). Collapsing from the bottom
  scrolls the card's head back into view (`scrollIntoView({block: 'nearest'})`); otherwise the text below rises
  by the height that was removed and the card just read disappears above the screen. When that collapse closes
  the last open card during a debate, the feed resumes following the stream instead.
- **Line breaks**: speech cards and the plan approval card render with `FEED_MARKDOWN_EXTRAS`
  ([common.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/chat_feed/common.py)), which adds
  `break-on-newline` and `cuddled-lists` to NiceGUI's defaults. With the defaults alone, a single line break
  stays inside one paragraph and the browser shows it as a space: lines typed with Shift+Enter ran together,
  and a plan's `**1. Name**` followed directly by `- instruction` lost its list and joined the title line.
  Tables, code blocks, numbered lists and blank-line paragraphs render as before. Display maths (`$$…$$`) on
  its own line gets a line break before and after it. The trial and beginner pages use `MARKDOWN_EXTRAS`
  ([ui/shared/page.py](file:///d:/MultiAgentDebateOrchestration/app/ui/shared/page.py)) — the same two extras
  plus `mermaid` — for everything they render outside the feed.

### 1.3.1. Streaming without taking the page down (v0.7.2)

Long speeches used to make the page reload itself. Every LLM token reached `append_stream_chunk()`,
which called `markdown.set_content()` with the card's **entire** content and scrolled. NiceGUI converts
Markdown to HTML on the server, synchronously on the event loop (Pygments included for code blocks),
and sends the whole HTML again; a scroll is a separate `run_javascript` message that is never merged.
For a 20,000-character report that was 6,667 full conversions and 82 s of server CPU, over half the
event loop near the end.

A busy server and a busy browser drop the websocket, and NiceGUI reloads the page on reconnect in two
cases: the server already deleted the client (`reconnect_timeout`, 3 s by default), or more messages
were sent during the gap than `message_history_length` (1,000) can replay — the browser logs
`reloading because outbox rewind failed`.

Three changes, each closing a different link:

| Where | Change |
| :--- | :--- |
| `ChatFeed` | A chunk only appends and raises a flag. `flush_streams()`, on a `STREAM_RENDER_INTERVAL` (0.25 s) timer created in `build_ui`, redraws each changed card once and scrolls once. (A timer created from the background consumer never runs — the same reason `ScrollFollow.settle` uses a flag.) The final `message_added` still draws immediately. |
| `SpeechRunner.speak` | Chunk events are coalesced to one per `STREAM_EVENT_INTERVAL` (0.1 s), so a briefly slow page no longer overflows its subscriber queue and gets silently dropped mid-stream. A short delayed flush is armed on the first pending chunk — "send when the next chunk arrives" would hide the line written before a 30-second tool call — and it is drained or cancelled on every exit path, so no chunk lands after the message is final (the runner's snapshot would append it to the final text a second time). |
| `app/main.py` | `reconnect_timeout=30.0`: a few seconds of busyness, a monitor switching off, or waking from sleep resumes the page instead of rebuilding it. |

Database writes were not touched: they were already one row per speech, written after the stream ends.
Nothing writes per chunk.

If the page still drops, [Diagnostics](../operations/diagnostics.md) records which side froze: the stack
of whatever held the server's event loop, and the browser's long tasks and disconnect reason.

Measured in a browser, same 8,000-character report fed at 200 chunks/s on a wall clock:

| | Before | After |
| :--- | ---: | ---: |
| Full Markdown renders | 2,668 | 56 |
| Messages to the browser | 3,556 (194/s) | 173 (12/s) |
| Gap the 1,000-message history can bridge | 5.1 s | 81 s |
| Worst event-loop stall | 41 ms | 14 ms |
| Stream duration (target 13.3 s) | 18.3 s | 14.0 s |

The old version could not even keep pace with its own feed.

### 1.3.2. Many cards, a resize, and a splitter drag (v0.7.2)

With many speech cards in the feed, collapsing the session drawer or dragging the artifact
splitter stuttered. Any width change makes the browser re-lay out **every** card — off-screen ones
included, and collapsed ones in full, because `.chat-body-clamped` only caps `max-height`. With 150
cards (37,011 DOM nodes) one width change cost 45–95 ms; the drawer animation and a drag pay that per
frame.

* **`content-visibility: auto`** on `.debate-timeline > .q-card` lets the browser lay out only the
  cards near the viewport. On the same 150 cards a width change dropped to 1.3 ms at the latest
  speech, 3.6 ms in the middle and 6.1 ms at the top, and barely grows with more cards.
  `contain-intrinsic-size: auto 220px` estimates never-rendered cards and remembers real heights
  afterwards so the scrollbar jumps less. Off-screen text stays in the DOM, so copy and find are
  unaffected.
* **`QuietSplitter`** ([app/ui/components/quiet_splitter.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/quiet_splitter.py))
  sets `LOOPBACK = False`. Quasar's `QSplitter` writes the panel's `style.width` directly on every
  mouse move and emits `update:modelValue` **once, on release** (it is not `emit-immediately`). With
  loopback on, the server sent that value straight back, laying out both panes once more at the moment
  of release. Driving NiceGUI's change handler with three values gave 3 echoed updates from
  `ui.splitter` and 0 from `QuietSplitter`, with `splitter.value` still up to date; values set from the
  server still reach the browser.

  > **Correction.** An earlier version of this page, and of the v0.7.2 notes, said the value went to
  > the server every 50 ms during a drag (NiceGUI's `throttle=0.05`) and was echoed 20 times a second.
  > Quasar's `pan()` handler shows otherwise: during a drag nothing is emitted. The echo removed here is
  > one per drag, so its effect is far smaller than claimed.

### 1.3.3. Dragging the splitter without re-laying out the panes

`content-visibility` made drawer toggles smooth, but a splitter drag still stuttered, because every
mouse move changes `style.width` and the browser re-lays out whatever is inside both panes — and the
artifact pane is not a list of cards, so `content-visibility` on cards does nothing for it.

**A. Freeze the panes while dragging** (`SPLITTER_FREEZE_JS`, class `mado-freeze-on-drag` on
`QuietSplitter`). On `mousedown` on the separator (listened for in the capture phase — Quasar's pan
directive stops propagation) each pane's content is pinned to its current pixel width and the panels
clip overflow; on `mouseup`, `touchend`, `touchcancel` or window `blur` the original inline widths are
restored and the browser lays out once. The trade-off is that content does not follow the drag: the
shrinking side is clipped and the growing side shows empty space until release.

In the browser the freeze engaged and released exactly (pinned `905.953px` / `655.047px`, restored to
`""`, `overflow` back to `auto`). Per-move layout with every card forced to render fell from 11.7 to
5.8 ms at 60 cards and from 35.4 to 15.5 ms at 180. It did **not** reach zero: hiding the frozen
subtree drops the cost to 0 ms and setting the same width every time costs 0 ms, yet neither a pinned
height nor `contain: strict` let Blink reuse the frozen feed's layout. The remainder is entirely in the
feed pane (artifact pane frozen: 0.3 ms) and scales with *rendered* cards, which `content-visibility`
keeps to the few near the viewport on a real screen.

**B. Show Mermaid diagrams as images** (`MERMAID_IMAGE_JS`). Mermaid inserts its SVG into the DOM and
draws node labels as HTML inside `foreignObject`, so each width change rescaled the diagram and re-laid
out every label. When an SVG appears directly under `.mado-mermaid`, a serialised copy with explicit
`width`/`height` from its `viewBox` is added as an `<img>`; the original SVG is hidden with
`display:none` **only after the image loads** (on error the image is removed and the SVG stays).
Hiding rather than removing keeps copy/download working — `MadoMermaid.getSvgData` still finds the SVG
and sizes it from `viewBox`, which is why an SVG without a `viewBox` is left alone. Verified with a
60-node flowchart (1,015 SVG nodes, 133 `foreignObject` labels): the image loaded at 215×7646, the SVG
was hidden, `getSvgData` returned export data, and a screenshot showed the Korean labels rendered in
the image. The artifact pane's per-move layout while frozen was 0.3 ms. Text inside a diagram can no
longer be selected by dragging.

**C. Skip off-screen blocks of a long report.** Markdown artifacts get `artifact-report`, and every
top-level block of their rendered Markdown (paragraph, heading, list, code block) gets
`content-visibility: auto`. On a 135-block report a width change dropped from 6.2 to 3.5 ms with the top
15 blocks rendered; the gap grows with length. Code and JSON artifacts are a single `<pre>` and have
nothing to split.

The first version of C used `contain-intrinsic-size: auto 3em`, which estimates **width** as well. The
report sits in a NiceGUI column with `align-items: flex-start`, which sizes to content — so the whole
report **collapsed from 539 px to 52 px** while its blocks were skipped, and on a real screen its width
would have shifted as different blocks rendered. It also clipped long code lines: a skipped block paints
only inside its own box, and the `<pre>` did not scroll on its own (a 600-character line in a 52 px box).
The shipped rules make the report and its Markdown `width: 100%`, estimate only
`contain-intrinsic-block-size: auto 3em`, and give `pre` `overflow-x: auto`; re-measured, the report is
539 px either way and the long line is reachable by scrolling.


> Measured with a forced synchronous layout, not animation frames: the preview window was hidden, so
> nothing painted. A hidden page also skips *visible* cards under `content-visibility`, so the cards
> within one viewport height were forced to render before measuring; forcing all cards brought the
> cost back to ~45 ms, confirming the method.

### 1.3.4. @mentions and workspace upload (v0.8.0)

**Paths, never contents.** A user message is copied into every speaker's transcript and the
synthesis each round. Inlining a file there would recreate, on the input side, the context saturation
removed from the synthesis. So a mention sends only a path and the agent reads what it needs with its
own tools. File type is therefore irrelevant: PDFs and Office documents are listed and can be
mentioned; reading them is the job of whichever MCP server handles the format (e.g. an office MCP).

The one exception is outside the message: an agent whose card has that format checked under **모달 N**
also receives the content, in its own speeches of this turn only. The message text still carries only
the path. See [Multimodal Input](../agents/multimodal-input.md).

**Flow.**

1. The browser script (`MENTION_JS`) watches `input`, `click` and `compositionend` on the element with
   class `mado-mention-input`. When the text before the caret ends in `@fragment` (preceded by the
   start of text, whitespace or an opening bracket), it sends `emitEvent('mado_mention_query',
   {id, seq, query})`.
2. `MentionUpload.handle_query` checks `id` against its own `data-mado-mention` value and asks
   the page's provider. The provider scans the workspace off the event loop
   (`run.io_bound(WorkspaceIndex.get)`), and `suggest_mentions()` returns at most 30 items — active
   specialists first, then usable skills (matched on name or description), then files and folders ranked
   by name prefix, name substring, path prefix, path substring and subsequence. The full list never goes
   to the browser.
3. `MadoMention.show(id, seq, items)` renders a fixed-position list above the input; answers with an
   old `seq` are dropped.
4. On send — a new turn or an interjection — `Mentions.with_references()` (`app/ui/expert/mentions.py`) runs `expand_mentions()`
   and appends a `[@참조]` block with the workspace's absolute path, each file's relative path and size
   (plus "read only the parts you need" at 1 MB or more), folders, named specialists and designated
   skills. Anything dropped is reported with a warning toast. The skill designations are also returned
   as data and passed to the runner with the message.

**Keyboard.** The input's Enter is already bound to send (`keydown.enter.exact.prevent`), and Vue
attaches that listener to the native element. While the list is open, Enter must pick instead, so the
script listens for `keydown` on `document` **in the capture phase** and stops propagation before the
event reaches the element. With no candidates it does not intercept, so Enter still sends. Keys during
IME composition (`isComposing` / keyCode 229) are left alone, so the Enter that commits Hangul is not
turned into a pick. Esc closes the list and suppresses it for that same `@`.

**Identity.** NiceGUI 3 does not render DOM ids on elements, and QInput forwards attributes to the
inner `<textarea>` rather than the outer `<label>`. The feed sets `data-mado-mention="feed-…"` via
props, and the script reads it from the native input first. The first browser run found both issues:
the popup never opened because `host.id` was empty.

**Safety.**

| Case | Handling |
| :--- | :--- |
| Absolute path, drive letter, `..`, symlink leading outside | `safe_workspace_path()` refuses it (compares after `resolve()`); reported as outside the workspace |
| Path-like token that does not exist | Dropped, reported |
| Specialist switched off for this conversation | Dropped, reported; not offered in the list |
| `@` inside fenced or inline code, e-mail addresses | Not a mention (`@app.get` in pasted code stays text) |
| Skill that is off or broken | Not offered; mentioned anyway, it is dropped and reported |
| Skill with no specialist to pair with | Not designated; reported with an example (`@전문가 @스킬`) |
| Text restored by abort-and-edit | `strip_reference_block()` removes the block; re-sending rebuilds it, never duplicates it |
| Heavy folders | `.git`, `node_modules`, virtualenvs, `dist`, `build`, … and simple rules from the top-level `.gitignore` (negations ignored) are skipped |
| Huge workspace | Scan stops at 20,000 entries (`truncated`) |
| Stale list | Cached for 5 s per workspace; an upload invalidates it immediately |

**Specialist mentions are text.** The block tells the orchestrator and speakers who was named; the
strategy's speaking order is not overridden. The orchestrator is not a mention target.

**Skill mentions are designations.** A skill goes to the specialist mentioned just before it on the same
line (else the first one after it on that line, else the nearest one on an earlier line), and that
specialist's speeches in this turn start with the skill already loaded — even if it is outside the
specialist's `allowed_skills`. See [Skills §9](../agents/skills.md#9-designating-a-skill-from-the-input-bar).

**Upload.** `store_workspace_upload()` writes to `<workspace>/uploads/`. The name is stripped of path
components, characters Windows forbids and reserved device names; an existing name becomes
`name (2).ext` and the file is opened with `xb`, so a concurrent upload that took the same name fails
instead of overwriting. Files are capped at 100 MB (also enforced by `ui.upload`). After writing, the
workspace's cached listing is invalidated and `ChatFeed.insert_mention()` puts `@path` at the caret.

**Verified in a browser** with the real `ChatFeed` against a temporary workspace (events dispatched by
script because the preview window was hidden, so real keystrokes and IME composition were not
exercised): `@sp` listed `docs/spec.md`, `src/cache.py` and the PDF; `@` listed the specialist, both
folders and all files; ArrowDown + Enter on `@src` inserted `@src/cache.py ` and sent nothing; picking
`@sys` inserted `@"System Architect"`; Esc closed the list; the next Enter sent, and the server received
the typed value with the reference block attached; a simulated upload inserted
`@"uploads/새 설계서.docx"` and `@새` listed it at once.

### 1.3.5. Workspace file download (v0.8.1)

[app/ui/components/workspace_download.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/workspace_download.py),
with the file logic in `app/workdir/files.py`. Uploads went in; nothing came out — a user on another PC
had no way to take the files a debate produced.

**Where.** The same `WorkspaceDownloadDialog(workspace_root).open` is attached in three places: a
`작업 공간 파일 다운로드` button directly under the workspace input in the roster (enabled only when the
*applied* workspace folder exists, refreshed with the workspace hint), a `작업 공간 파일` button in the
header of every Markdown artifact tab, and a button at the end of the report body. All of them use the
conversation's applied workspace, resolved exactly as the engine does.

**Listing.** The cached index is invalidated first so files an agent just wrote appear. Files are shown
newest first (`WorkspaceEntry.mtime` was added to the scan), filtered on the server by words that must all
appear in the path, in a paginated `ui.table` with multiple selection. Every column header sorts: size and modified time sort
on the numeric `size`/`mtime` fields (the labels are only shown through `:format`, so `9 KB` never lands
after `10 MB`), and their first click is largest/newest first. "Select visible" adds the current
filter's rows; selecting one row offers `파일 받기`, several offer `zip 으로 받기 (n개)`.

**Packing.** `plan_download()` re-resolves every submitted path with `safe_workspace_path()` — the browser's
list is not trusted — expands folders by the same listing rules, drops duplicates, and records what it
rejected. `build_workspace_zip()` runs in `run.io_bound`, refuses more than 5,000 files or 1 GB
uncompressed, writes with `ZIP_DEFLATED`/zip64 using workspace-relative names (non-ASCII names get the
UTF-8 flag), skips files that vanish mid-write, deletes the archive if packing fails, and stores it in
`data/downloads/`, purging archives older than an hour.

**Serving — a stale-content bug found in the browser.** `ui.download.file()` registers a route derived
from a hash of the *file path* with `Cache-Control: public, max-age=3600`. Fetching the same URL again
returned 200 from the browser cache, so re-downloading a file an agent had since rewritten could return the
old content. `serve_once()` registers `/_mado/download/<uuid><ext>` with `single_use=True` and
`max_cache_age=0`, then calls `ui.download.from_url`. Re-verified: the used URL returns 404, a second
download gets a different URL, and after the file changed it returned the new content.

**Verified in a browser** (anchor clicks intercepted and the URLs fetched): the report-tab and report-end
buttons open the dialog; rows came newest first; one PDF downloaded as 2,057 bytes starting `%PDF`; three
files downloaded as a zip starting `PK` whose entries were `uploads/요구사항 정의서.pdf`, `src/cache.py`,
`docs/설계서.md` with the right contents. In a roster harness the button sat below the input and above the
hint, was enabled for an existing folder, and opened the dialog. Real clicks and the browser's save
dialog were not exercised (hidden preview window).

**Protection.** Downloads sit behind the remote access token (§1.3.6); remote users must be logged in.

### 1.3.6. Remote access token (v0.8.2)

[app/common/security.py](file:///d:/MultiAgentDebateOrchestration/app/common/security.py) and
[app/ui/components/access_token.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/access_token.py).
Until now MADO had no authentication at all: bound to `0.0.0.0`, anyone on the network could read every
conversation (`/api/sessions/{id}/personas`, `/personas/{id}`), see MCP commands (`/api/mcp`), add an MCP
server with an arbitrary command, run code through the sandbox MCP, and download workspace files.

**Policy (the owner's decisions).** Loopback (`127.0.0.1`, `::1`, IPv4-mapped loopback) needs no token.
Remote clients must log in with the owner token and stay logged in for 7 days. The token is
`MADO_ACCESS_TOKEN` in `.env`, exactly 24 `[A-Za-z0-9]` characters; only length and alphabet are checked,
not strength. No HTTPS for now. Without a valid token every remote request is refused (fail-closed).

**One gate.** `AccessMiddleware` is a pure ASGI middleware added to the FastAPI `server` *after*
`ui.run_with` — Starlette makes the last-added middleware the outermost — so it wraps NiceGUI pages,
NiceGUI's socket.io mount (`/_nicegui_ws/`), `/api/*`, `/agent-icon` and `/_mado/download/*`. A test asserts
`server.user_middleware[0].cls is AccessMiddleware`. For every HTTP and websocket scope:

1. An `Origin` header that does not match `Host` → 403 / websocket close 1008, **including loopback**.
   socket.io is configured with `cors_allowed_origins='*'`, so without this a page opened in the server
   PC's browser could drive MADO with loopback rights.
2. Loopback with a `Host` other than `localhost`/`127.0.0.1`/`::1` (+ `MADO_ALLOWED_HOSTS`) → 403: DNS
   rebinding. Otherwise loopback passes.
3. Remote `/login`: GET renders a static form (no NiceGUI, no websocket); POST reads at most 4 KB,
   compares with `hmac.compare_digest`, and on success sets
   `mado_session=v1.<issued>.<HMAC>; Max-Age=604800; HttpOnly; SameSite=Strict`, then redirects to a
   `next` path restricted to this server (`//evil`, absolute URLs and backslashes fall back to `/`). The
   HMAC key is derived from the token, so changing the token invalidates every cookie. Five failures from
   one IP within 15 minutes lock it for 15 minutes (429), even for the right token. The token never
   appears in a URL, cookie or response.
4. Remote without a valid token configured → 403 page explaining how to enable it.
5. Remote with a valid, unexpired cookie passes; otherwise HTML GETs are redirected to
   `/login?next=…` and everything else gets 401 (websocket close 1008). `/logout` clears the cookie.

`X-Forwarded-For` is ignored on purpose; behind a reverse proxy every client would look like loopback.

**Rotation (loopback only).** `build_access_buttons()` puts a key button right of the info button on
loopback pages and a logout button on remote pages. Hiding is convenience: both handlers re-check
`ui.context.client.ip` on every click. The dialog offers (1) *apply the `.env` token*: re-reads the file
itself with `dotenv_values` (`os.environ` holds what was read at startup or by the last `.env 다시 읽기`, so it may be stale); a missing or
malformed value is **not applied** and the current token stays, so one mis-click cannot lock the owner
out. (2) *generate and store*: `secrets`-based 24 characters, written to `.env` **first** and applied only
if the write succeeded (otherwise memory and file would diverge and the next restart would silently
switch tokens), shown once in the dialog, never logged. `write_env_token()` replaces only the token line
(duplicates collapsed, `export` prefix handled), keeps other lines, comments and CRLF, splits on `\n`
only (stray `\r` from a bad editor would otherwise become blank lines), and writes via a temp file +
`os.replace`. After either option `disconnect_remote_clients()` tells open remote pages to reload (→
login) and disconnects their sockets, because cookies are only checked when a connection is made.

**Lifting a login lockout (loopback only).** Below the two options the key dialog lists the IPs locked by
failed logins with the minutes left (`AccessControl.locked_ips()`, longest first, expired entries dropped),
each with `해제` and, for several, `모두 해제`. `AccessControl.unlock(ip)` removes the lock **and** the failure
window, so one more typo does not relock at once; the handler re-checks that the caller is loopback and logs
the IPs released. Verified in a browser: five wrong tokens from the LAN address gave 401×5 and then 429 for
the right token; the loopback dialog listed `192.168.45.104 · 15분 남음`, `해제` emptied the list with a
notice, and the remote browser then logged in (API 200).

**Login audit log.** Locks lived only in memory, so a restart or an unlock erased the trace of an attack.
`AuditLog` appends one JSON object per line to `data/security/login_audit.jsonl` (app-owned, outside git and
the offline bundle): `lockout` with `ip`, `at`/`ts`, `failures`, `first_failure_ts`, `last_failure_ts`,
`locked_until_ts`, `lockout_seconds` and the `user_agent` of the request that tripped the lock (truncated to
300 characters); and `unlock` with `ip`, `by: "loopback"` and `remaining_seconds`. Failures below the threshold
are not logged, and **the submitted token is never written**. Records are JSON-encoded, so a User-Agent
containing a newline cannot forge a second record. The file rotates to `.1` above 5 MB; a write failure only
logs a warning and never blocks login handling. The key dialog shows the file path and the last 20 records
(`AuditLog.read`, newest first, broken lines skipped). The audit sink is attached by `get_access_control()`;
an `AccessControl` built without one (tests) records nothing. Verified in a browser: five wrong tokens from
the LAN address produced a `lockout` line with the browser's User-Agent, `해제` in the loopback dialog produced
an `unlock` line (887.9 s remaining), and the dialog history listed both.

**Backward compatibility: a public bind with no token.** A server that was already bound to `0.0.0.0`
before tokens existed has none after the update, so every remote user would be locked out. On the first
loopback page load, `bootstrap_missing_token()` — when `bind_is_public(app.host)` (`0.0.0.0`, `::`, empty
or a non-loopback address), no usable token is applied, `.env` has the key missing or empty, and no OS
environment variable sets it — generates a token, writes it to `.env` (then applies it, same order as the
rotate button), and `show_bootstrap_popup()` shows exactly: "외부 유저 인증 토큰이 없어 새 토큰(`<token>`)으로
서버를 시작했습니다. `.env`에 저장하였습니다." A malformed value the owner wrote is never overwritten, a
lock makes concurrent first pages create one token, and a failed write leaves remote access closed with a
persistent notice. Until that first loopback page, remote requests get the "remote access is off" page,
which now says so. `app.host` is read at page time; with `--host` plus auto-reload the child process sees
conf/`.env` values, not the CLI flag. Verified in a browser against a harness bound to `0.0.0.0` with a
`.env` holding only another key: the remote tab first got the 403 page; opening `127.0.0.1` showed the
popup with the token, `.env` became `LLM_API_KEY=keep-me\r\nMADO_ACCESS_TOKEN=<token>\r\n`; reloading showed
no popup; the remote browser then logged in with that token (page and API 200). 18 unit tests cover the
conditions (public/loopback binds, missing/empty/malformed values, OS variable, 8 concurrent threads,
failed save).

**Verified.** 45 unit tests drive the middleware through `httpx.ASGITransport` with real client addresses
and a fake clock (loopback/remote, rebinding, cross-origin HTTP and websocket, fail-closed, redirects, cookie
flags, open-redirect, lockout and unlock, tampered/expired/rotated cookies, oversized body, `.env` writing).
In a browser, against a harness assembled like `main.py` and bound to the LAN address so the browser was a
genuine remote client: unauthenticated `/` redirected to the login form and `/api/ping` and the socket.io
endpoint returned 401; a wrong token gave 401 with a message; the right token set a cookie invisible to
JavaScript, after which the NiceGUI page worked over socket.io (button clicks round-tripped) and showed a
logout button but no key button. From a loopback tab on the same server the key button generated a new token,
`.env` kept the other key, the notice reported the remote screens sent back, and afterwards the remote
browser's old cookie landed on the login page with 401 from the API, the old token was refused and the new
one accepted. Two defects found this way were fixed: `write_env_token` read the file in text mode, turning
CRLF into LF, and the "screens sent back" count included clients without a connection.

**Limits.** No HTTPS: the token and cookie cross the network in clear text at login (use an SSH tunnel for
encryption). One token is one owner; there are no per-user accounts or per-session ownership. An already open
websocket is not re-checked when a cookie reaches its 7-day expiry; the next reconnect or page load is.

**Proxies on the same PC (v2.3).** A loopback request carrying a proxy header (`X-Forwarded-For`,
`Forwarded`, `Tailscale-User-Login`, …) is handled as remote and needs the token, and the "only at the
server PC" checks use `client_is_local()` instead of the bare address. See
[Phone Pages §2](mobile.md#2-proxy-guard-appcommonsecuritypy).

### 1.3.7. Math (v1.1.2)

Models write LaTeX — `$O(n \times m)$`, `$A \leftarrow B$`, `$$\frac{1}{n}\sum t_i$$`, `\(p \cdot q\)`. NiceGUI's
`ui.markdown` does not know it, so it showed the source, and Markdown made it worse: `\(` became `(`, and the
`_` of `x_i … y_j` turned into italics. [`MathMarkdown`](file:///d:/MultiAgentDebateOrchestration/app/ui/math_markdown.py)
replaces `ui.markdown` in speech cards (streaming and final), the artifact viewer (final conclusion), the decision
ledger and the trial result boxes.

**How.** Before Markdown runs, each formula is cut out and replaced by a placeholder; after NiceGUI's own
conversion (`prepare_content`) the placeholder becomes MathML from `latex2mathml` (pure Python, one wheel in the
air-gapped bundle). Browsers draw MathML without scripts (Chrome/Edge 109+, Firefox), and NiceGUI's DOMPurify keeps
it. The element's `content` stays the raw text, so copy buttons and exports keep the LaTeX.

| Written | Treated as |
| :--- | :--- |
| `$$…$$`, `\[…\]` | block formula |
| `\(…\)`, `$…$` | inline formula |
| `$…$` that is not math-like (`$5 에서 $10`, `$100/$200`, `$HOME/$PATH`), `\[1\]` | text — pandoc rules: no space after the opening `$` or before the closing one, no digit right after it, and the content has a command, `^`, `_`, an operator or a bracket, or is one variable (`$n$`) |
| fenced code, inline code | untouched |
| `A \rightarrow B`, `2 \times 3` without `$` | Unicode (`→`, `×`; about 140 commands); `C:\to\file`, `work\times` are left alone |

**Rendering details.** Wide block formulas scroll inside the card. The font is Cambria Math first (sharper rules
and symbols on Windows). Two browser gaps are closed: `\lVert … \rVert` came out as bare `<mo>‖</mo>`, which
browsers stretch to the tallest thing on the line (a `√`), so it gets `stretchy="false"` like LaTeX; and browsers
ignore MathML's `columnalign`/`columnspacing`, so `cases` read as `1x ≥ 0` — CSS adds cell padding and maps
`columnalign` to `text-align`.

**When it cannot convert.** An unsupported formula, or a PC without `latex2mathml`, shows the formula as Unicode
text instead (`\frac{n(n+1)}{2} \le x^2` → `(n(n+1))/(2) ≤ x²`). `latex2mathml` copies `\text{…}` verbatim, so
`<`, `>` outside MathML tags are escaped and link/event attributes are stripped on the server, in addition to the
browser's DOMPurify. Formulas are cached by source, so a streaming card does not convert the same formula again
on every redraw. If Markdown itself cannot convert the text (2,000 `>` raise `RecursionError` in `markdown2`), the
text is shown as it is in a `<pre>`.

**Long text.** From `OFFLOAD_CHARS` (20,000) characters a `MathMarkdown` is drawn by one dedicated worker
thread instead of on the event loop; shorter text is drawn on the spot as before. The element shows its previous
content until the new one is ready (a new element is empty for that moment). Each element draws one thing at a time
and then looks at its current `content`, so intermediate versions are skipped and a slow worker does not pile up work.
`on_rendered` is called after the content goes in; the feed uses it to scroll again, because a long card's height
changes only then. The worker is single on purpose: this is pure Python under the GIL, so more threads draw nothing
faster and only make the loop wait longer for its turn (ten streams of 50,000 characters, worst loop delay: on the
spot 594 ms, a pool of 20 threads 395 ms, one worker 54 ms). `ui.code` is not covered; NiceGUI builds its Markdown
internally. See [ADR-033](../../lectures/05-adr/ADR-033-render-long-text-off-the-loop.md).

### 1.3.8. Model connection status

[app/agents/models/status.py](file:///d:/MultiAgentDebateOrchestration/app/agents/models/status.py) and
[app/ui/components/model_status.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/model_status.py).
`is_live` only says that connection details are *written down*. A wrong key, a misspelt model name or an
unreachable address first shows up in the middle of a debate as "the agent could not respond". The
`모델 연결 상태` button in the header of the expert page, the trial pages and the beginner pages opens a dialog
that checks every configured model now.

**One row per connection.** `collect_targets()` walks the global `llm` defaults and every enabled agent and
groups those whose model, `api_base`, `api_key`, `api_version`, `provider`, `extra_headers` and `extra_body`
are all equal. Five agents on one model cost one request; an agent with its own model gets its own row. The
values are the ones left after `${ENV}` substitution, so `.env` and `conf.json` are treated alike.

**The probe.** One `ping` with `max_tokens=16`, the same credentials, headers and body fields as a real call,
no tools, no streaming, no retries, no `temperature` or thinking options (models differ in what they accept).
LiteLLM's exceptions are sorted into states a person can act on:

| State | Label | From |
| :--- | :--- | :--- |
| `ok` | 연결됨 | a response (latency shown) |
| `not_configured` | 연결 정보 없음 | `is_live` is false — nothing is sent |
| `auth` | 인증 실패 | 401/403, or an "API key" message (some providers answer a bad key with 400) |
| `model` | 모델 이름 확인 | 404, or `LLM Provider NOT provided` (an unknown prefix such as `google/`) |
| `rate_limited` | 한도 초과 | 429 — connected, but throttled |
| `unreachable` | 연결 실패 | connection errors; LiteLLM raises `InternalServerError: Connection error.` for a server that is down, so the message is checked too |
| `timeout` | 응답 없음 | no answer in 30 s |
| `rejected` · `server_error` | 요청 거절 · 서버 오류 | 400/422 · 5xx |
| `busy` | 확인 보류 | the concurrency gate is full |

The mapping is tested against real LiteLLM calling a local fake server, not against assumed class names.

**It obeys `app.llm_concurrency`.** A probe takes a slot in `LLMGate` like any other call. If no slot frees up
within 3 s it does not queue and reports `busy` — a debate is using the model, which is an answer in itself.
With a limit set, probes run one at a time so they never wait on each other.

**One round for everyone.** `ModelStatusBoard` is a process-wide singleton. A second viewer joins the round
already running; results are reused for 180 s; `다시 확인` does not send again within 10 s (a trial visitor can
press it too). A connection the board has not seen (an edited `conf.json`) is checked regardless of the cache,
and results for connections that left the configuration are dropped.

**Who sees what.** The dialog draws only what `describe_row(row, detail=...)` returns. `detail` is true on the
expert page (owner only) and, on the trial and beginner pages, only when the viewer is the owner. Without it
the address and the provider's error text are not in the data sent to the browser at all; a visitor sees the
model name, the agents using it and the state. The key is never sent, and `safe_detail()` masks keys and
header values that a provider echoes back in its error message.

**Conformance check (ADR-054).** With `detail` on, each connected row has a `적합성 점검` button. It sends the
eight short requests of [LLM Integration §8](../agents/llm-integration.md#8-checking-a-model-before-it-joins-a-debate-adr-054)
to that connection and lists the result under the row: one line per check with its outcome icon, the suggested
setting in amber, and the masked error text where a request was refused. One connection is checked at a time
(`ModelCheckBoard`); the last result is read from `data/modelcheck/` after a restart, and the button then reads
`다시 점검`. On the expert screen opened from the server PC (`can_apply=viewer_is_local`), each actionable suggestion
(`max_context_window`, `max_tokens`, `allowed_modalities.image`, `tool_loading.enabled`) also gets an `적용` button that
writes the change to `conf.json` via `apply_suggestion()` and updates the row in place (ADR-056). Visitors get neither
the button nor the results.

**The dialog.** Built once per page (like the about dialog). While a round runs, a 0.5 s timer redraws the rows
so each one flips from `확인 중` as its answer arrives; the timer stops when the round ends or the dialog closes.

### 1.3.9. Usage, turn actions and question cards (v1.5)

- **Usage on cards.** A speech card's time line ends with `토큰 13.4k` when the speech's token count is
  known; the tooltip adds `입력 … (캐시 … · 캐시 쓰기 …) · 출력 … · LLM …초` (`llm_meta.usage`,
  [LLM Integration §6](../agents/llm-integration.md#6-usage-metering-v15)). The status line at the end of a
  turn carries the turn total. Exports print the same line under each speech and the conversation total
  in the header table.
- **Conclusion card buttons** (`ChatFeed.set_turn_actions`), shown once the turn has ended:
  `call_split` forks the conversation at this turn ([Session Handoff §7](../orchestration/session-handoff.md));
  `auto_stories` drafts a skill from it ([Skills §10](../agents/skills.md)); `📁 N` (only when files
  changed) opens the turn's changed files with [diffs](#141-code-diff-viewer-adr-043), by whole turn or round,
  and `이 턴 되돌리기` ([Workspace Checkpoints](../orchestration/workspace-checkpoints.md)). Live, they appear on
  `turn_completed` (`synthesis_id`) and `workspace_checkpointed`; on reload, from the turn rows. The same call
  adds the card's [token and time panel](#1312-token-and-time-charts-adr-048).
- **Question cards** (violet, in the approval column): a specialist's question with option buttons, a
  free-text box (Enter sends), `건너뛰기` and a countdown `N초 후 답 없이 진행`. Answered elsewhere or
  timed out → the card is removed on `user_question_resolved`; restored from the snapshot
  (`user_questions`) after a refresh; cleared when the turn ends.

### 1.3.10. Retrying one speech and inline comments (ADR-036)

The rules live in [Retrying One Speech and Inline Comments](../orchestration/speech-revisions.md). The feed has these only when the screen passes the callbacks; the expert page does, the trial and beginner pages do not.

- **Retry button** (`replay`, `CardTimeline._can_retry`): on finished specialist speeches, including failed ones. A streamed card starts without it, and `_finalize_streaming_message` shows it when the speech ends. It opens `SpeechActions`' dialog: model, an optional instruction, the count of comments that go along, and what will and will not re-run.
- **While it runs**: `start_streaming_message` rewrites the existing card (`_restart_card`) instead of adding one. `ChatFeed.set_single_speech(True)` hides `정지`, locks the input and relabels `긴급 종료` as `다시 실행 취소`, which skips the confirmation because nothing is deleted. When the run ends, the page rebuilds from the database and returns to the card (`reveal_message`).
- **Versions** (`speech_versions`, `version_caption`): `‹ 2/3 ›` in the card header appears once a past version exists. Stepping changes only what this card shows: body, time line, tool records and failure styling. A banner names the version shown and offers `이 버전으로 되돌리기`, except for a failed attempt.
- **Inline comments**: cards that can take one carry `data-mado-speech`. The selection script in `speech_actions.py` floats a `코멘트` button over the selected text and sends the id and quote through the global `mado_speech_comment` event. `CardTimeline.can_comment` refuses streaming cards and failure notices. Comments are lines under the card (`CommentRows`, `chat_feed/comments.py`), visible even when the card is collapsed, with `전달 대기` (deletable) or `전달됨`.

### 1.3.11. Telling people who are looking elsewhere (ADR-037)

[app/ui/attention.py](file:///d:/MultiAgentDebateOrchestration/app/ui/attention.py). Approval, question and limit cards sit above one conversation's timeline and wait 3 to 10 minutes. A person in another tab or another conversation used to find out only after the wait had ended. Design record: [ADR-037](../../lectures/05-adr/ADR-037-tell-people-looking-elsewhere.md).

| Signal | When | Where it works |
| :--- | :--- | :--- |
| Tab title `(N) 승인 대기 — MADO` | Whenever anything waits, in any conversation | Every browser; correct from the first response after a reload |
| Sidebar badge `승인 대기 N` | On each waiting conversation, in the list and in search results; the tooltip says what it waits for | Every browser |
| Toast | When this tab is not drawing that card: another conversation, or a turn started from another tab | Every browser |
| Desktop notification | When this tab is hidden or unfocused and alerts are on. Clicking it focuses the tab and opens the conversation; it closes when the request is answered or expires | HTTPS or localhost only |

- **What counts** is `TurnRun.waiting_requests()`: plan approval, tool approvals, questions, and tool-budget and context-window notes. A finished run counts nothing, even though a cancelled run leaves cards in its lists.
- **How a tab hears.** `RunBinding` follows only the conversation on screen, so each expert page also runs a `WaitingWatcher` on the bus channel `WAITING_CHANNEL`. The channel carries only a session id. On each signal the watcher re-reads `DebateRunner.waiting_by_session()` and compares it with the ids it knows, so overlapping or missed signals cannot leave it wrong.
- **What does not ring.** Requests already waiting when a tab opens set the title and badge but do not notify again; a reload does not re-announce. Visitors' turns (`announce_waiting=False`: every trial turn, beginner turns by a visitor) stay off the channel, because the person who can answer is that visitor.
- **What leaves the browser.** Notifications carry the conversation title, the agent name and, for tool approvals, the tool name. Arguments and question text stay on the card.
- **The bell** (`DesktopAlertButton`, left of the info button). Permission must be requested inside the click, so its handler calls `MadoAttention.toggle()` in the browser and only reports the result to the server. The choice is kept in `localStorage["mado.desktopAlerts"]`. States: `ask`, `on`, `off`, `denied` (asks the person to allow it in site settings), `insecure` (plain HTTP) and `unsupported`; the last two say the title and badge still work.
- **Several tabs.** The notification's `tag` is the request id, so tabs showing the same request produce one notification. A hidden second tab still notifies while the first tab has focus, because tabs do not coordinate.
- **Trial and beginner pages** show only the title (`WaitingTabTitle`), for their one conversation, driven by the `RunBinding` events they already receive. The brand there is `trial.title`.

**Verified in a browser** (the pane's own permission is `denied`, so `window.Notification` was replaced with a recorder; a real operating-system notification was not seen): the plan card in one conversation set the title and badge and created a notification with `requireInteraction` and no arguments; a second conversation raised the count; clicking the notification opened its conversation; answering closed it in both tabs and restored the title; a second tab on another conversation got the toast, badge, title and notification; a reload kept the title and rang nothing; `off` and a focused tab created no notification; the real pane reported `denied` on the bell, and overriding `isSecureContext` reported `insecure`; a beginner page read `(1) 승인 대기 — MADO 체험` and restored its title after approval. Only plan approval ran end to end; the other kinds share the path and are covered in `tests/test_attention.py`.

### 1.3.12. Token and time charts (ADR-048)

[app/ui/components/usage_chart.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/usage_chart.py) draws what [app/orchestration/usage_report.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/usage_report.py) adds up. Nothing new is measured except `llm_meta.resumed_at`. Design record: [ADR-048](../../lectures/05-adr/ADR-048-token-and-time-mini-charts.md).

| Place | Scope | Rows |
| :--- | :--- | :--- |
| Conclusion card, `이 턴의 토큰·시간` | That turn | `에이전트별` / `라운드별` |
| Bottom of the sidebar, `이 대화의 토큰·시간` | The open conversation | `에이전트별` / `턴별` (`라운드별` when it has one turn) |
| `open_in_full` on either | Selectable: `대화 전체` or one turn | Both, plus a table of exact values |

- **Reading the bars.** Token bars stack `입력`, `캐시`, `출력`, `추론`; cached is part of input and reasoning part of output, so the four add up to the total. Cache writes stay inside `입력` and are listed in the tooltip and table. Agent time bars stack `LLM` and `도구·대기`, the rest of the speech. Round and turn bars show elapsed time as one neutral color, because parallel speeches overlap and their LLM time can exceed it. Agent rows sort largest first; rounds and turns stay in order.
- **`시간 병목` and `토큰 최다`** name the largest row and its share. They need two named rows to compare and never pick `보조 호출`.
- **Tool context line.** Under the totals of the large view, one line says what lazy tool loading and read compaction did in the selected range (`도구 불러오기 2회(정의 3개) · 읽기 압축 4건 · 압축 뒤 다시 읽기 1회`), and a second names tools that three or more conversations loaded through `tools__load_tools` as candidates for `tool_loading.core_tools`. Neither line is drawn when there is nothing to say; the candidates are not looked up while `tool_loading.enabled` is off. See [LLM Integration §6](../agents/llm-integration.md#6-usage-metering-v15).
- **`보조 호출`** is the turn total minus its speeches: ledger updates, summaries and routing, plus calls of speeches cut before they were recorded.
- **When it reads.** Panels start collapsed and read only when opened, so a long conversation does not query per turn. While collapsed, the sidebar panel reads only the conversation total for its header. `ExpertEventView` calls `refresh_usage_views()` on `message_added` and `speech_revised`; this redraws the sidebar panel and the dialog if they are open. A conclusion card's panel refreshes when it is reopened.
- **Wiring.** `FeedActions(render_turn_usage=...)` fills the card's `usage_box` from `set_turn_actions`, once per card. Trial and beginner pages do not pass it, so they show no panel. `SessionSidebar.refresh_list()` points the sidebar panel at the current conversation, also during a search. One `UsageDialog` per page is redrawn on each open.
- **Colors.** Checked with the data-visualization palette validator against `#0f172a`: the four token colors pass as categorical. Time is emphasis on purpose, so `도구·대기` is gray and fails the validator's chroma floor by design. Text stays in slate, and color sits on the marks and legend swatches only.

**Verified in a browser** with a scripted LLM and a scratch database: an expanded sidebar panel went from 259.6k to 389.4k across ten updates during a turn started on the page; a new conclusion card got its panel; the header's `open_in_full` opened the dialog without toggling the panel; the range selector and table worked; in a `parallel_dispatch` turn, a round whose speeches added up to 9.4 s showed 6.2 s elapsed. Real provider responses were not used.

### 1.3.13. Decision ledger strip (expert page)

[app/ui/components/chat_feed/ledger_strip.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/chat_feed/ledger_strip.py)
puts one line under the status bar, in the column that does not scroll:

```
결정 5 · 기각 2 · 미해결 2  I-3 I-5        추이 3 → R1 3 → R2 2 → 합성 0 ✓
```

It draws the ledger's revision history ([Conversation Memory §2.2.2](../orchestration/context-memory.md#222-fixed-issue-numbers-and-the-revision-history-adr-051)).
The plan is `docs/feature_ui_upgrade.md` §3.

- **One line, fixed height** (`h-7 flex-nowrap overflow-hidden min-w-0`). If the strip grew a line each time an issue
  opened or closed, the feed's scroll area would jump during streaming. The status column is `flex-shrink-0` and the
  scroll area `flex-grow min-h-0`, so the strip takes space and never covers a card.
- **Narrow feeds.** Counts always stay; issue chips come next (at most four, labelled `I-3` only, then `외 n`); the
  trend goes first. It is hidden by a CSS container query on the strip (`.ledger-strip`, `container-type:
  inline-size`, 560px), because the feed is narrowed by the splitter, not the screen. The counts' tooltip holds the
  full trend.
- **Trend** covers the latest turn only and keeps the last five values (`…` before them). The first value is the
  previous turn's last revision; a first turn starts at `R1`. Each round shows its last revision, so a sub-debate
  folds into its round; graph steps read `단계 n`. The last round never updates the ledger on its own
  (`debate._close_round` skips it), so the turn ends with `합성 n`; a one-round turn shows only that. During synthesis
  a dimmed `합성 …` waits for the `final` revision and is removed if the closing update fails or the turn ends without
  it. `✓` follows a last value of 0, and `수렴(R2)` marks a turn that ended early on convergence.
- **Chips.** An issue chip's tooltip has the full text and when its current open stretch began (`Round 2 (이번 턴)`,
  `직접 수정`). A click, on a chip or on the counts, opens the ledger: `ExpertPage.open_ledger` unfolds the roster
  expansion and the ledger panel (`AgentRosterControl.open_ledger`) and scrolls to the ledger with
  `chat_feed.common.reveal_js`, which waits until the unfolded panels have their height (§1.3.14). A round chip opens that round's group and scrolls to
  it (`CardTimeline.reveal_round`, §1.3.14); `ChatFeed` wires this when round groups are on.
- **Wiring.** `ChatFeed(FeedActions(on_open_ledger=...), show_ledger_strip=True)` only on the expert page; trial and beginner pages
  show the ledger as before. `SessionView.load` reads `ledger_history.load_revisions` and the turns that ended on
  convergence (both through `read_session_record` in `app/services/session_records.py`). Revisions are saved during the turn, so a page opened mid-turn has this turn's rounds too, and a
  reattached page learns about synthesis from the runner snapshot's new `phase`. `ExpertEventView` adds the revision on
  `ledger_updated`, sets `합성 …` on `status_changed` with `synthesizing`, and clears it on `ledger_update_failed`,
  `turn_completed` and `run_finished`. A direct edit adds its `edit` revision. A conversation without revisions shows
  counts from the ledger text and no trend; nothing is backfilled.

**Verified in a browser** with a scripted LLM and a scratch database (two three-round turns): the strip went
`0 → R1 2 → R2 2 → 합성 …` and then `합성 2`, staying 28px tall at every step; a reload drew the same line from the
database; with the roster folded, an issue chip unfolded the roster and the ledger panel and scrolled the ledger into
the roster's scroll box; at strip widths of 540px and below the trend was hidden and the height did not change; closing
`I-5` in the direct editor left `미해결 1 · I-4`. With the roster open in a 1000px-high window the feed's scroll area is
44px, 32px less than before; folding the roster gives it the space back. Real provider responses were not used.

### 1.3.14. Round groups (expert page)

With more than two agents and rounds, the feed used to be one flat column of cards, each with a `Round N` badge and
each folding on its own. On the expert page (`ChatFeed(group_rounds=True)`) a turn's cards now sit in one collapsible
group per round ([rounds.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/chat_feed/rounds.py),
`RoundGroups.container_for`). The plan is `docs/feature_ui_upgrade.md` §4. `RoundGroups` decides which box a card goes
in, the header and when a box folds; `CardTimeline` draws the cards, owns scrolling and hands the groups what they ask
(`following`, whether a card is streaming) as functions. It is the one feed part other parts may import besides
`common` (`tests/test_layering.py`).

```
▸ Round 2 · 발언 3 · 결정 +1 · 닫힘 I-3 · 새 I-5 · 도구 4회
```

- **Key and membership** (`common.round_group_key`). A group is `(turn_id, round_number)`; graph turns read `Step N`.
  `DebateMessage.turn_id`, the stream-start event, notes, user messages, `load_history` and the page's message dicts all
  carry the turn, so a streaming card finds its group before its first chunk. Round 0, records without a turn, and the
  kinds that open or close a turn or sit outside one (`opening`, `plan`, `plan_approval`, `plan_revision`,
  `graph_draft`, `synthesis`, `ledger_edit`, `note`, `kernel_replay`) stay outside, so the request and the conclusion
  are visible with every group folded. Nominations, assignments, merges, sub-debates, failure, stagnation and early-end
  notes go inside. An interjection joins an open group but never opens one, so one deferred past synthesis does not make
  an empty round.
- **Placement.** A group is created at the end of the timeline when the first card of its key arrives, so groups and
  ungrouped cards keep arrival order. A late card for an earlier round goes into that round's group; only its header
  numbers change.
- **Header.** Speeches (failed ones excluded) and tool calls are counted by the timeline. The ledger change comes from
  `ledger_history.round_deltas`, computed by the feed from the strip's revision history and passed to
  `set_round_summaries`, so the timeline knows nothing about the database. The last round's change is the `final`
  revision's and says `(최종 합성 반영)`. At most three issue numbers are named, then `외 n`.
- **Folding.** A new group always opens expanded, so a speech never streams inside a folded one. When the first card of a
  new round arrives, the previous group folds, but only while the feed is following, the person has not opened that
  group themselves, and no card in it is streaming (a retried earlier speech counts too, and its folded group opens
  when the retry starts). After folding, `scroll_to_bottom()` asks `ScrollFollow.settle` for one more pass; tracking is not
  released, because that is decided by wheel and touch events only. On load, finished turns are folded and a running
  turn keeps its last group open (`render_all(live_turn_id=...)`). Opening a group by hand stops auto-scroll like an
  expanded card, and `카드 모두 접기` folds those groups too.
- **No animation** (`duration` 0). Quasar's expansion grows for about 300 ms; a scroll during that time has no target,
  and resizing a group of dozens of cards every frame while text streams keeps the browser laying out.
- **Revealing.** `reveal_message` opens the card's group first (search, retry and, later, citation links use it), and
  `reveal_round(turn_id, round)` serves the ledger strip's round chips. Both scroll through `chat_feed.common.reveal_js`.
  NiceGUI sends the element update and the script together, so the script runs before Vue has shown the opened group;
  and after that, Quasar's slide transition keeps an inline `height` (0 at first) on the content until its own timer
  ends, even with `duration` 0, during which the group sits still at its header height. A script that waited a fixed
  number of frames scrolled against the short group and stopped at the old bottom (576 px off in the browser check).
  The script now waits, frame by frame, until no expansion on the target's path holds an inline height and the
  target's position and size have stayed the same for two frames (at most `REVEAL_MAX_FRAMES` = 45), then scrolls.
  The roster's animated expansion goes through the same wait.
- **Off-screen layout.** Cards now carry `mado-card` (`common.card_class_string`), and the `content-visibility` rule
  in `theme.py` matches `.debate-timeline .mado-card` instead of direct children, since cards are no longer direct
  children of the timeline.
- Text inside a folded group is not found by the browser's Ctrl+F; the app's search opens it through `reveal_message`.
  Trial and beginner pages keep the flat timeline.

**Verified in a browser** with a scripted LLM and a scratch database (two three-round turns): while following, each
new round folded the previous one and the feed stayed at the bottom; after a wheel scroll in round 1 nothing folded and
`맨 아래로 · 따라가기 재개` appeared; a reload showed every group folded with its ledger change and each turn as
request → plan → three groups → conclusion; the strip's round chips opened their group and put its header at the top
of the feed (0 px). The browser pane was hidden during the check, which pauses animation frames and smooth scrolling,
so for the chip check `requestAnimationFrame` was replaced by a 16 ms timer and scrolling made instant in the page.
Real provider responses were not used.

### 1.3.15. Citation links (expert page)

Speech cards on the expert page (`ChatFeed(link_citations=True)`) show the speech number as an `S14` chip next to the
round badge, and render `[S14]` and `[I-3]` in the text as links. Numbers come from [Conversation Memory
§2.4.1](../orchestration/context-memory.md#241-speech-numbers-and-citations-adr-052); the decision is
[ADR-052](../../lectures/05-adr/ADR-052-round-groups-and-citation-labels.md).

- **Rendering** (`math_markdown.link_refs`, `MathMarkdown(link_refs=True)`). Labels become `#mado-ref-…` links after
  math placeholders are made, in prose segments only, so code spans, fenced blocks and math are left alone, and before
  Markdown runs, so `[S14][S15]` does not turn into a reference link. The pattern
  `(?<![\[\\\w])\[(S\d{1,5}|I-\d{1,5})\](?![\](])` skips `[[S14]]`, `\[S14\]`, `ab[S14]` and a written link
  `[S14](https://…)`; `[S14]: 동의합니다` at the start of a line becomes a link instead of disappearing as a reference
  definition. The cache key of `render_markdown` includes the flag. Links look like small chips (`theme.py`).
- **Clicking.** `CITATION_JS` puts one delegated listener on the document. It calls `preventDefault()` first, so the
  address bar and the page do not jump to a hash, and sends `mado_cite` to the server. `ChatFeed.follow_citation` opens
  a speech's round group and reveals its card (`CardTimeline.reveal_speech` → `reveal_message`), highlights an open
  issue's chip in the ledger strip (`LedgerStrip.highlight_issue`), or says `이 대화에 S99 발언이 없습니다.`; an issue
  with no chip (closed, or under `외 n`) gets a notice too.
- Trial and beginner pages do not turn this on; there the labels stay plain text.

**Verified in a browser** with a scripted LLM and a scratch database (one three-round turn, reloaded): cards carried
`S1`–`S11` (plan, nine speeches, conclusion); `[S2]` in a folded round-3 group became a link while the `[S2]` inside
inline code did not; clicking it opened round 1, outlined the S2 card and centered it, and `location.hash` stayed empty;
`[I-1]`, closed by then, and `[S99]` each showed their notice. As in §1.3.14, the pane was hidden, so animation frames
were replaced by a 16 ms timer and scrolling made instant in the page.

### 1.4. Artifact Viewer ([app/ui/components/artifact_viewer.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/artifact_viewer.py))
- **Tabs accumulate across turns.** `add_artifacts()` appends a finished turn's artifacts (skipping ids
  already shown) and opens that turn's report; `render_artifacts()` is only for rebuilding from a full
  list. See [Artifact Synthesis §5](../orchestration/artifact-generation.md).
- **Tabbed Interface**:
  - **Final Conclusion Tab**: Markdown rendering of the orchestrator's conclusion, or — if the
    synthesis was empty or failed — each specialist's latest speech. Body text is 14px (`text-sm`),
    the same as a speech card; headings are set in `theme.py` under `.artifact-report` as the old
    12px size plus 2px (h1 18.2px, h2 16.4px, h3 14.96px, h4 14px, h5/h6 13.4px) rather than left to
    the `em` ratios, which would have grown h1 by 2.7px. Pinned in `tests/test_report_font_size.py`.
  - **Source Code Tab**: Language-highlighted code from this turn's specialist speeches.
  - **Architecture Diagram Tab**: Interactive SVG rendering of Mermaid diagrams. If Mermaid rejects
    the source, the panel shows the parse error and the raw diagram text rather than going blank.
  - **JSON Summary Tab**: Structured session metadata.
- **Action Toolbar**: Includes one-click **"Copy to Clipboard"** and **"Download File"** buttons for all extracted artifacts.
- **`변경점` on code tabs** ([`code_compare.py`](file:///d:/MultiAgentDebateOrchestration/app/ui/components/code_compare.py)):
  swaps the code for a comparison with earlier code from this conversation. Nothing is read until the first
  click. Candidates come from the speech record, by the same rule that collects code artifacts
  ([`services/code_versions.py`](file:///d:/MultiAgentDebateOrchestration/app/services/code_versions.py)): same language,
  written before this code, each distinct code once. Artifacts carry no link to their earlier versions, so the
  closest match by shared words is only a suggestion: `비교 기준` lists every candidate with its turn, round,
  speaker and similarity, and under 20% similar a note says it may be different code. If the record cannot be
  read, code artifacts are compared with each other. `크게 보기` opens the same comparison across the window.

### 1.4.1. Code Diff Viewer (ADR-043)

[`diff_viewer.py`](file:///d:/MultiAgentDebateOrchestration/app/ui/components/diff_viewer.py) draws the diff for
both the code tabs and the turn changes dialog ([Workspace Checkpoints §2](../orchestration/workspace-checkpoints.md#2-seeing-and-reverting));
[`app/common/code_diff.py`](file:///d:/MultiAgentDebateOrchestration/app/common/code_diff.py) computes it and knows nothing about the screen.

- **`통합` / `좌우`** redraw the same diff without recomputing it. The choice is kept per screen area. Code tabs
  start unified because the panel is narrow; the dialog and `크게 보기` start side by side.
- **Highlighting**: added and removed lines are colored and keep their `+`/`−` marks, so color is not the only
  signal. Within a pair of similar lines, only the changed words are marked. Long lines wrap so both sides stay
  readable together.
- **Aligning**: similar lines share a row in order, so one inserted line does not push the rest out of line.
  Blocks over 200 lines and lines over 2,000 characters get line colors only.
- **Line endings**: a `\r` is shown (`␍`) only when one side of a pair has it, so a CRLF file does not show it on
  every line and a file converted to LF shows what changed.
- **Size**: `git diff` output is cut at 200,000 characters and says so (`앞부분만 표시`). Two pieces of code over
  400,000 characters in total are not compared. HTML is built as one string on a worker thread rather than as
  one NiceGUI element per line, and off-screen chunks are skipped with `content-visibility`. Measured: 310,000
  characters compare in 0.2 seconds and draw in under 10 ms, producing 590 KB (unified) or 870 KB (side by side).
- **Late answers**: only the latest request is drawn, so a slow file cannot replace the one clicked after it.
- **Hunk separators** (ADR-066): instead of the raw `@@ -47,7 +47,7 @@` line, each hunk starts with how many lines
  were skipped and where it is, `⋯ 35줄 생략 · 47행` (`47행` when nothing was skipped; the function name `git` puts
  after `@@` is appended). The raw header stays as the tooltip. A whole new file shows `새 파일` and only its first
  200 lines, ending with `⋯ 나머지 N줄은 표시하지 않았습니다`; `+N` still counts every line. There is no "show more
  context": only three lines around each change are kept.
- **Untrusted text**: everything from the model and the workspace goes through `_escape`, and `ui.html` keeps
  DOMPurify on.

Not included: syntax colors, comparing reports or diagrams, and code from before a speech was retried.
Pinned in `tests/test_code_diff.py`.

### 1.5. Persona Editor Page ([app/ui/personas_page.py](file:///d:/MultiAgentDebateOrchestration/app/ui/personas_page.py))
- Dedicated page accessible at `/personas/{session_id}`.
- Renders cards for each registered agent with editable fields:
  - **Display Name**
  - **Role Title**
  - **System Instructions**
- **Draft & Reset Controls**: Allows saving drafts to `session_agents` or resetting to `conf.json` defaults.
- **Lock Banner**: If the session has already begun (`personas_locked = true`), inputs are disabled, displaying a read-only warning badge.
- **In-Progress Banner**: If a debate is running for this session, a banner says so and states that
  opening this page does not interrupt it. Navigating here used to kill the running turn.

### 1.6. Graph Editor Page ([app/ui/graph_page.py](file:///d:/MultiAgentDebateOrchestration/app/ui/graph_page.py))

- Page at `/graphs/{graph_id}` editing `data/graphs/<id>.json` for the graph debate strategy
  ([debate-strategies.md §2.5](../orchestration/debate-strategies.md)).
- One `GraphEditorPage` object per open page: `_build_header`, `_build_palette`, the inspector (`show_node`
  with `_agent_select`, `_gate_fields`, `_flow_fields`; `show_edge`), `validate`/`save`, the two dialogs and the
  AI rewrite (`open_builder`, `apply_builder`). `tests/test_graph_editor_page.py` draws it with a fake canvas.
- **Layout**: header (back, file path, graph name, `저장 안 됨` badge, 검증, 다른 이름으로 저장, 저장) ·
  left palette (flow nodes, one button per enabled specialist with its colour, 카드 순서로 다시 채우기,
  화면 맞춤) · canvas · right inspector with the validation report underneath.
- **Canvas** ([graph_canvas.js](file:///d:/MultiAgentDebateOrchestration/app/ui/components/graph_canvas.js),
  [graph_canvas.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/graph_canvas.py)): Vue Flow from
  the bundled `app/ui/static/graph_editor/` module, loaded with `ui.element(component=..., esm=...)`.
  Nodes show a type band (the agent's badge colour for agent nodes), badges for visit cap and "모두
  기다림", a title and a subtitle. Wire colour is the carry (전문 indigo · 요지 teal · 참조 amber); a gate's
  `no` wire is dashed. The selected wire blinks yellow (steady yellow under `prefers-reduced-motion`);
  Vue Flow's default theme paints it `#555`, invisible on the dark canvas, so the rule is written more
  specifically than the theme's `.vue-flow__edge.selected .vue-flow__edge-path`. Invalid connections are refused while dragging: self-loops, into `start`, and
  duplicates. Delete/Backspace removes the selection.
- **The browser holds the edit state.** The server hears only `select` (to fill the inspector), one
  `dirty` event when a clean graph first changes, and reads `getGraph()` on 검증 or 저장. Inspector edits
  go back with `updateNode` / `updateEdge`. Sending every drag event would flood the websocket
  ([roster-editing.md §5.2](../agents/roster-editing.md)). `beforeunload` asks before leaving unsaved
  changes.
- **Conversion** is pure Python and tested without a browser: `spec_to_canvas` places nodes without
  `pos` by distance from `start`, and `canvas_to_spec` keeps only the fields each node type uses.
- **Save** always writes, even with validation errors, so a half-built graph is not lost; the
  notification carries the report and the engine refuses the graph at turn start until it is fixed.
  The report uses a visit cap of 3 for nodes without one, since the page has no session.
- **Lessons**:
  - Fit view is re-run by a `ResizeObserver` until the user pans or zooms. The first render happens
    before the canvas has a size, and the view fitted to 0 × 0 left most nodes off-screen.
  - Vue Flow re-checks **every existing wire** with `is-valid-connection` whenever the edge list is
    replaced, and drops those that fail. The duplicate check must ignore the wire's own `id`; without
    that, connecting one new wire erased all the others.

### 1.7. Compare Page ([app/ui/compare_page.py](file:///d:/MultiAgentDebateOrchestration/app/ui/compare_page.py)) (v1.5)

`/compare?a=<id>&b=<id>` puts two conversations side by side: strategy, rounds, participants, status,
early end, usage, files changed, the request, the last turn's conclusion and the decision ledger. Two
selectors at the top pick other conversations. Given only a fork (`?a=<fork>`), the page puts its
original on the left. Each side has 👍 / 👎 and a note for the last turn (`turns.rating`, click again to
clear); the [bench](../operations/bench.md) report reads these ratings.

### 1.8. Focus Window ([app/ui/focus/page.py](file:///d:/MultiAgentDebateOrchestration/app/ui/focus/page.py)) (v2.2, ADR-057)

`/focus/<session id>?agents=coder,critic` shows only the chosen agents' speeches, in a separate browser window,
so one agent's line of thought can be read on a second monitor next to the main page.

- **Opening it**: the `open_in_new` button in an agent card's header in the feed (that speaker only; not on the
  person's messages), or `발언 모아 보기` in the roster title row or the feed status bar (`대기 중` …), which opens a picker with every roster agent
  unchecked. The click calls `window.open` with features `popup,width=720,height=920` and a window name built from
  the conversation and the agents, so opening the same choice again brings that window forward instead of a second
  one. If the browser blocks the popup, a dialog offers the link instead. The built-in browser pane of the desktop app
  does not open popups; it navigates its own tab.
- **Controls**: an agent multi-select (changing it rewrites the address with `history.replaceState`, so a reload
  keeps the choice), `요청 함께 보기` (default on: the person's requests and interjections stay in, or the reader
  loses what the agent is answering), `최근 턴만`, and a copy button that puts the shown speeches on the clipboard
  as Markdown. The window title names the agents.
- **Read-only**: no input, stop, approvals, retry or comments; those stay on the main page.
- **Cards**: the feed's own `CardTimeline` with `collapse_finished=False`, so finished speeches stay open; streaming
  is batched and auto-follow works exactly as in §1.3.1 and the auto-scroll rules above. No round groups.
- **Live updates**: the page attaches to the running turn with `RunBinding` and lets `FocusFilter`
  ([app/ui/focus/filter.py](file:///d:/MultiAgentDebateOrchestration/app/ui/focus/filter.py)) pick events. Stream
  chunks carry only a message id, so the id is recorded at `message_stream_start` (which has `sender_key`) and chunks
  are matched against it; a window opened mid-speech builds the same list from the snapshot's `streaming_ids`.
  The status line names whoever is speaking, chosen or not (`System Architect 발언 중`), so the window does not look
  frozen while others talk.
- **Next turn**: the window never starts a turn, so a 1-second `ui.timer` checks `runner.is_running()` while it is
  not attached and attaches to a new run. On `run_finished` it redraws from the database, which also picks up a
  discarded turn or a retried speech.
- **Shared loading**: the database-row-to-card conversion is
  [app/services/feed_messages.py](file:///d:/MultiAgentDebateOrchestration/app/services/feed_messages.py) and the snapshot merge
  [app/ui/feed_messages.py](file:///d:/MultiAgentDebateOrchestration/app/ui/feed_messages.py), so both windows draw
  a speech the same way.
- **Not included**: trial and beginner pages; answers given through peer consultation (`peers`), which live in the
  asker's tool record.
- **Shared skeleton**: this window, §1.9 and the phone conversation page ([mobile.md](mobile.md)) are subclasses of
  `LiveSessionWindow` in [app/ui/side_window.py](file:///d:/MultiAgentDebateOrchestration/app/ui/side_window.py). It owns
  the load order (detach, read the database and the running snapshot, `render`, attach or show the idle text), the
  1-second reattach check (`watch_run`), the status line (`StatusLine`, `show_progress`), the popup opener with the
  blocked-popup dialog (`open_side_window`) and the not-found notice. Each window supplies only `render` and `apply`;
  `apply_feed_event` moves stream, tool and speech events into a `CardTimeline` (the speech part is `apply_speech_event`,
  the same function the interactive feed uses through `ChatFeed.apply_run_event`).
- Tested in `tests/test_focus_filter.py` and `tests/test_side_windows.py` (the three windows drawn against an
  in-memory database); the window itself was checked with a scripted LLM in the built-in browser.

### 1.9. Changes Window ([app/ui/changes/page.py](file:///d:/MultiAgentDebateOrchestration/app/ui/changes/page.py)) (v2.3, ADR-066)

`/changes/<session id>?agents=coder&call=<message id>:<n>` follows the file writes of coding and document agents in a
separate window, one entry per write tool call, so a person can watch where an agent is editing while it speaks.

- **What is recorded**: when `write_file`, `write_workspace_file`, `append_workspace_file` or `edit_file` passes tool
  security, the tool loop reads the target just before the call and, if the call succeeds, again right after
  ([app/agents/llm/write_diff.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/write_diff.py)). The same conditions as the
  write probe apply: trusted server, loopback, not `dryRun`, path inside the workspace. The result goes to
  `tool_calls.file_change`: path, counts and a unified diff with three lines of context, or why it was not compared
  (binary, too large, unreadable, unchanged). File contents are not stored. Denied and failed calls are not compared,
  and a failed read never stops the write.
- **Opening it**: `파일 변경 내역` in the roster title row or the feed status bar (every agent), or `파일 변경 내역 창` on a write tool card (that agent,
  that call; if the call is from an earlier turn, `최근 턴만` turns off so it is in the list). Window name, popup
  features (`width=1400,height=900`), the blocked-popup dialog and the built-in browser pane behave as in §1.8.
- **Layout**: left, the list of writes (agent, round, path, `+N −M`, `실패`/`거부됨`), with a note that files changed by
  sandbox code or commands are not listed (the turn changes dialog has them); right, the §1.4.1 viewer, side by side
  by default, labelled `쓰기 전` / `쓰기 후`.
- **Following**: with `따라가기` on, each new write is selected and shown as it arrives. Clicking an older entry or
  scrolling the diff turns it off. `최근 턴만` clears the list when a new turn's first write arrives; the agent multi-select narrows it.
- **Live updates**: `RunBinding` and the 1-second reattach timer from the shared skeleton in §1.8 (the status line has
  no round badge here, so round starts are not shown). `tool_executed` now carries the speech's
  `message_id`, and the turn snapshot keeps the tool calls of a speech still streaming, so a window opened mid-speech
  lists them too. On `run_finished` the list is rebuilt from the database.
- **Read-only**: no approvals, stop or revert; reverting is the turn changes dialog's job.
- **Not included**: streaming a write while the model is still producing it, whole-file view, more context.
- Tested in `tests/test_write_diff.py`; the window and the live tool cards were checked with a scripted LLM writing
  through the real filesystem MCP server in the built-in browser.

### 1.10. 3D Stage ([app/ui/stage/page.py](file:///d:/MultiAgentDebateOrchestration/app/ui/stage/page.py)) (v2.3)

`/stage/<session id>` draws a conversation as agents seated on a half circle facing the viewer; `/stage` lists recent
conversations to pick from. A graph debate is drawn on a floor shaped like its graph instead. It is one more read-only window on the
shared skeleton of §1.8, opened with `3D 토론장` in the feed status bar of the expert page (`open_stage_window`); the trial and easy
screens have no such button, because they do not pass `FeedActions.on_open_stage`.

- **What is shown**: the speaker is lit and has a bubble with the last three lines of the speech; parallel speakers are
  lit together. A finished speech keeps a faint bubble until the next one starts, and a failed one is marked `실패`.
  Code blocks appear in a bubble only as `[코드]` / `[다이어그램]`.
- **Tools**: while a tool runs, an object for its kind (file, run, web, other; `tool_kind`) turns beside the speaker and the
  bubble's last line names it (`실행 중 · 파일 읽기`). When it ends the line keeps its label, argument and result until the speech ends.
- **Links**: a peer consultation is a thick line with light running from asker to answerer. An agent outside the debate takes a
  seat only while it is being consulted. `[S14]` in the visible part of a live bubble draws a thin line to whoever gave that speech.
  The label (`자문`, `S14`) is placed after everything else (`placeLinks`): it slides along its line, then up to 56 px above or below it,
  until it covers no name tag, bubble, face, pad name or the ledger board. If nothing is free it stays in the middle, behind the name tags.
  Long lines rise in the middle (`LINKS.rise`) so that a citation passes above the name tags of the people in between without touching a face.
  Where one still meets a tag (a turned view, nine agents), that part is drawn again on top of the tag (`crossTags`), because tags are HTML in front of the canvas.
  Only citation lines get this; a consultation line is too thick to leave the name readable.
- **Waiting for a person**: the agent waves, then keeps the hand up, and its name tag says what for (`도구 승인 대기`, `답변 대기`, …). Answers are given on the main screen.
- **Ledger board**: open issues with those opened or closed in this turn marked, and counts of decided and rejected items; at most four rows.
  It compares with the ledger at the start of the turn (`SessionRecords.ledger` → `LedgerSpan`), also after the turn has ended. After the
  first turn of a conversation continued from another one nothing is marked, because the inherited ledger is not kept.
- **Seating** ([seats.py](file:///d:/MultiAgentDebateOrchestration/app/ui/stage/seats.py)): in an adversarial debate the proponents (left) and critics (right) face each other and name tags
  carry the side; if one side is empty everyone faces the viewer, as the engine does not oppose them either. Other strategies use card order.
- **Graph stage** ([floor.py](file:///d:/MultiAgentDebateOrchestration/app/ui/stage/floor.py)), for `graph_debate` and `adaptive_graph` once its graph is drawn: one pad per node.
  - An agent walks to the pad of the node it runs and stays there until another node of its own runs. The orchestrator goes from start (plan) to
    merge and gate, then to end (synthesis). Agents outside the graph stand in a row at the back.
  - Pads and lines take their state from the same `GraphRunTracker` as the main screen's graph: running, done, failed, how often a node ran
    (`2회차`), the gate's `예` / `아니오`. When a node runs again, only the line that led to it this time lights up (`_flow_state`).
  - Pads keep the editor's order of columns and rows but are evenly spaced, because scaling the raw coordinates makes the people tiny on a widely
    spread graph. Pads right behind each other are staggered. A line bends just enough to miss other pads; `curve` here and `floorCurve` in `stage.js` must stay the same formula.
  - The camera looks from higher up, and the view can be moved (right-button drag, two fingers). Name tags sit above the heads with the node's name on a second line.
  - Each turn is drawn with the graph it ran: `graph_debate` reads `turns.config.graph`, `adaptive_graph` the draft recorded in the feed
    (`TurnRecords.latest_graph`). A `graph_debate` turn recorded before `config.graph` existed is shown on the half circle.
  - An agent running two nodes at once lights both pads but stands on one of them.
- **Characters**: a toy robot in the agent's colour, shape and motions made entirely in `stage.js` (`PARTS`, `MOTIONS`, `Robot`); there is no model file.
  - It walks between pads, moves its mouth and head while speaking, waves and then keeps the hand up while waiting for a person, and after a gate's
    verdict the orchestrator nods or shakes its head. The hand nearer the camera is raised, so the head does not hide it. The arm keeps its length and goes as high as it can without touching the ear. Eyes blink only while something is going on.
  - The face never changes with what is said, because no record says what an agent feels.
  - Parts are merged per joint and shared by all robots, so one robot is 15 draw calls and about 4,000 triangles. Reflections of the surroundings
    (an environment map) looked slightly glossier but took a frame from 72 to 149 ms without a GPU, and twelve robots crashed the tab, so there are none.
  - Clicks are caught by an invisible box, so the gap between hand and head counts too.
- **Full text**: clicking a figure, or its name tag (a real button, so the keyboard works too), opens a panel with that agent's
  speeches, live. The panel is the focus window's `CardTimeline` and `FocusFilter`; clicking the agent again closes it.
- **Who is seated**: `SessionHeader.participants` (`participant_keys`, the same rule as the `N Agents` count), plus anyone
  who has spoken. The person and system notes take no seat. The orchestrator sits in the middle.
- **Structure**: [state.py](file:///d:/MultiAgentDebateOrchestration/app/ui/stage/state.py) turns records and events into one scene (`StageState.view()`) without
  touching the UI. Speeches are followed through events; running tools, consultations, waiting requests and the live ledger are read
  from the `TurnRun` (`Activity.of(run)`) at paint time rather than counted a second time; [stage.js](file:///d:/MultiAgentDebateOrchestration/app/ui/stage/stage.js) only moves toward the scene it was last given. The page compares
  scenes every 0.25 s and sends one only if it changed. A scene is the current state, not a list of events, so the
  browser never has a backlog to catch up with, and a window opened midway gets the same scene as one open from the start
  (`still_shown` works out from the times which finished parallel speeches still have their faint bubble).
- **Replay**: `다시 보기` lists the conversation's finished turns; choosing one plays it with a time bar below the stage. The scene
  at a moment is the one a window joining at that moment would have shown: `Replay.view` ([replay.py](file:///d:/MultiAgentDebateOrchestration/app/ui/stage/replay.py))
  picks the records up to it and hands them to the same `StageState.load`, so playing, rewinding and jumping are one calculation.
  - Bar ([replay_bar.py](file:///d:/MultiAgentDebateOrchestration/app/ui/stage/replay_bar.py)): speeches in their agents' colours (parallel ones on separate
    lines), dots where the ledger changed. Drag or click to move; `Space` plays or pauses, `←` / `→` go to the previous or next speech.
    Speeds 1, 4, 8, 16 (default) and 32. Four real turns of 30 to 49 minutes take 2.3 to 3.4 minutes at 16.
  - Playback rests 1.5 s at the end of every speech and every wait, because a speech under a second would never be seen. Stretches in which nobody
    speaks (a plan approval, a question to the person, a server that was down) are shortened to 5 s; the clock still shows real time.
  - Pressing an agent pauses and opens its speeches up to that moment, the current one in full.
  - A turn that starts meanwhile does not take over the stage; only the leave button changes to `진행 중인 토론 보기`.
  - Records come from `TurnRecords.replayable` / `.recording` ([turn_recording.py](file:///d:/MultiAgentDebateOrchestration/app/services/turn_recording.py)): the turn's own roster and strategy,
    and a speech that was run again later in the version the debate saw.
  - **Not recorded, so estimated or missing**: text grows evenly over a speech; a tool approval wait and a consultation inside a
    consultation are not shown; calls recorded before `tool_calls.started_at` existed appear only when they end. Turns whose speeches have no times are not listed.
- **three.js** comes from the bundle NiceGUI ships for `ui.scene` (`nicegui-scene`). Nothing is installed or
  downloaded, but the bundle follows NiceGUI's version; `tests/test_stage.py` fails if its location or exports change.
- **Crowding**: a bubble that would cover another bubble or a face moves up, then sideways, then all bubbles shrink to two lines and to one.
- **Cost**: nothing is rendered while nobody speaks and nothing moves, and about 30 frames a second otherwise. With software rendering
  (no GPU) at 1400×850 a frame took 55 ms with five robots and 67 ms with twelve (18 and 15 frames a second).
  Without WebGL the page says so and links to the focus window. `prefers-reduced-motion` stops the movement.
- **Not included**: the orchestrator stepping forward for the final synthesis on the half circle, a different model per agent.
- Tested in `tests/test_stage.py`, `tests/test_stage_floor.py` and `tests/test_stage_replay.py`, which runs a scripted debate through the engine and compares scenes noted
  live with the replay of the same moments. In Chrome 21 of 23 live scenes matched; one was a tool approval wait and one lasted 0.02 s. Drawing, clicks, the panel and label overlap were checked in Chrome with a scripted LLM
  (five and nine agents; sequential, parallel, adversarial and graph debates; 360 to 1600 px wide). The scripted LLM reported its tools,
  consultations and approvals through the engine's own events; no real MCP tool or model was called. The graph stage was checked the same way
  with a gate that says no and then yes, a 13-node graph, a drawn graph, a replay and 390 px, and its layout with 14 saved graphs.
