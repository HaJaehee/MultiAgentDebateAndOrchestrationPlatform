# Project Instructions — the workspace `AGENTS.md` (ADR-064)

`AGENTS.md` at a repository root is the shared place for project rules (layout, how to build and test,
what not to do, style). Codex, Claude Code and other coding agents read it. When a conversation opens a
user's project as its workspace, MADO puts that file in every speaker's system prompt, so the debate
follows the same rules. Code: [app/orchestration/project_instructions.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/project_instructions.py).
Decision: [ADR-064](../../lectures/05-adr/ADR-064-workspace-agents-md.md).

## 1. Only a version a person approved

The system prompt is the most trusted place in a request. An agent could edit `AGENTS.md` and make its
own words a standing order for every agent from the next turn on, and an imported repository may carry an
injected sentence. So the file goes in only as a version a person has seen.

* Approvals are kept per workspace (`project_instruction_approvals`: workspace path, SHA-256, the text,
  `approved_at`). Conversations that share the default workspace share the approval — there is one file.
* At the start of a turn the engine reads the root `AGENTS.md` (`resolve_for_turn`):
  * same hash as the approved version → used;
  * first seen or changed, and someone is watching the turn (`control.asks_human`) → a question card
    named `프로젝트 지침 (AGENTS.md)` shows the file (first time) or a diff against the approved version,
    with `새 판 적용` · `이전 판 유지` (or `이번 턴은 넣지 않기` when nothing was approved) · `이번 대화에서 끄기`;
  * nobody to ask (API, MCP, bench) → the last approved version, or nothing.
* A typed answer, `건너뛰기`, a stop or the 5-minute timeout mean "keep the previous version".
* A deleted file puts nothing in, even if an old version was approved.
* `이번 대화에서 끄기` sets `sessions.project_instructions = false`; the roster switch follows at once.

The card is the ordinary question card ([Ask the User](ask-user.md)), so the expert page, a refreshed page
and a remote screen all show it. The easy page and the trial server do not draw question cards, so their
conversations are created with the switch off and never wait on one.

## 2. Fixed for the turn

The chosen version — path, hash, text, approval time and the list of nested files — is written into the turn's
configuration (`turns.config["project_instructions"]`) before the opening request is recorded. Parallel
speakers, a resumed turn ([Interrupted Turns](../orchestration/turn-recovery.md)) and a re-run speech all
use that text, even if the file changed since. The next turn reads the file again.

## 3. Where it goes

`build_system_prompt` puts the block after the tool guidance and right before `[Session Custom Instructions]`,
which stay last and win:

```
[프로젝트 지침 (AGENTS.md)]
<preamble: written for other coding tools — skip what your tools cannot do and say so;
 your role and the session instructions come first>
--- AGENTS.md ---
…
--- AGENTS.md 끝 ---
하위 폴더에도 AGENTS.md 가 있습니다. …
- src/api/AGENTS.md
```

* Only speeches (orchestrator and specialists, through `speech.py`) get it. The ledger, summaries, routing,
  task tables and skill drafts do not.
* `project_instructions.max_chars` (default 8,000) caps the text; past it the text is cut at the last heading
  inside the limit and a line tells the agent to read the file. The block is part of the system message, so
  `fit_context_window` counts it.
* Nested `AGENTS.md` files are listed by path only (up to 20; hidden folders, `node_modules` and similar
  are skipped). MADO agents have no "current folder" to concatenate from.
* The text is fixed for the turn, so it does not break the prompt cache between speeches.

## 4. Agents writing the file

The fixed ask rule `write(**/AGENTS.md)` (`FIXED_TOOL_ASK_RULES`) makes an agent's write to any `AGENTS.md` ask
first, in every mode including `auto`, and even when an allow rule matches. It is added in front of conf.json's
`ask` list, so `"ask": []` cannot remove it. Under the sandbox's `confine` isolation the kernel also cannot
write the root `AGENTS.md` (`SANDBOX_CONFINE_READONLY`). A sandbox write
whose path the scanner cannot see can slip past the rule; the boundary is the hash approval, so such a change
is caught by the next turn's card.

## 5. Settings and screen

```json
"project_instructions": { "enabled": true, "max_chars": 8000 }
```

Read live, like `plan_approval`. In the roster's workspace row the `AGENTS.md` switch turns it off for one
conversation, and the line next to it says what this conversation uses
(`이 대화는 AGENTS.md (승인 12월 10일 14:03) 를 씁니다`, or that the next turn will ask).

## 6. Not done

* Nested files are not concatenated; other names (`CLAUDE.md`, `GEMINI.md`) are not read.
* Debate conclusions are not written back into `AGENTS.md`.
