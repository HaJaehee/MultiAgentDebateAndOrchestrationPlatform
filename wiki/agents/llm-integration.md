# LLM Integration & LiteLLM Gateway

The MADO: Multi-Agent Debate & Orchestration Platform integrates with Large Language Models via [LiteLLM](https://github.com/BerriAI/litellm), managed by the [`LLMCaller`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/caller.py) class in [app/agents/llm/caller.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/caller.py).

---

## 1. Unified Multi-Provider Abstraction

LiteLLM abstracts differences between provider APIs (OpenAI, Anthropic, Google Gemini, Azure OpenAI, AWS Bedrock, Vertex AI, Ollama, and self-hosted vLLM / LM Studio instances).

```mermaid
flowchart LR
    Agent[Specialist Agent Turn] --> LLMCaller[LLMCaller (llm.py)]
    LLMCaller --> ToolCheck{is_live?}
    
    ToolCheck -- Yes --> LiteLLM[LiteLLM Gateway]
    ToolCheck -- No --> Unavailable[LLMUnavailableError: speech recorded as failed]
    
    LiteLLM --> Cloud[Cloud: OpenAI / Anthropic / Gemini / Azure]
    LiteLLM --> Local[Local: Ollama / vLLM / LM Studio]
    LiteLLM --> Gateway[Corporate LLM Gateway / Proxy]
```

### Parameter Mapping ([app/agents/llm/request.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/request.py))
[`build_completion_kwargs()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/request.py) translates agent settings into LiteLLM parameters:
- `model`: e.g. `"openai/gpt-4o"`, `"anthropic/claude-3-5-sonnet-20241022"`, `"ollama_chat/qwen2.5-coder:14b"`.
- `api_base`: Base endpoint URL.
- `api_key`: API token. For keyless local endpoints (Ollama, vLLM, LM Studio) that expect a non-empty string, a dummy token (`sk-no-key-required`) is provided automatically.
- `drop_params = True`: Automatically filters out unsupported flags when communicating with local models that do not accept standard OpenAI parameters.
- `prompt_cache`: Lifetime of the `cache_control` markers on Claude connections, or `"off"` ([§7](#7-claude-prompt-cache-markers-adr-045)).
- `timeout` and `num_retries`: Ensures network resilience.
- `extra_headers` and `extra_body`: Injects organization IDs, telemetry tags, or custom headers for corporate proxies.

---

## 2. The Multi-Turn Tool Calling Loop & Real-Time Streaming

When an agent has access to MCP tools, [`_run_litellm_loop()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/loop.py) runs an autonomous observation-thought loop up to `max_tool_iterations` (default: 30):

```mermaid
sequenceDiagram
    participant Caller as LLMCaller
    participant LLM as LiteLLM Model
    participant MCP as MCPManager

    Caller->>LLM: Prompt + Tools Schema (stream=True)
    LLM-->>Caller: Stream Token Chunks (on_chunk -> UI)
    LLM-->>Caller: Assistant Message (tool_calls)
    
    loop Until No Tool Calls or Max Iterations Reached (Max: 20)
        Caller->>MCP: execute_tool(fn_name, args)
        MCP-->>Caller: Observation Output (status: success/error)
        Caller->>Caller: Append Tool Response to Context
        Caller->>LLM: Re-prompt with Observation Context
        LLM-->>Caller: Stream Token Chunks & Assistant Message
    end

    Caller-->>Caller: Return Final Text & Tool Logs
```

The loop lives in [app/agents/llm/loop.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/loop.py) as `ToolLoopMixin`, part of
`LLMCaller`; a round that calls tools is `ToolRoundMixin` in [loop_tools.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/loop_tools.py), and the state below is in [loop_state.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/loop_state.py). Everything it carries from round to round — the messages as sent, the call limit, the
effective context window, the text segments so far, the tool logs, leak retries — is one `ToolLoop` object.
The same object is what each checkpoint saves (`snapshot`) and what a resumed speech restores (`restore`),
so the two cannot drift apart. One round is a fixed sequence of steps:

| Step | Method |
| :--- | :--- |
| Fit the context window; the first time history would be dropped, ask the user | `_fit_loop_context` |
| Tell the model how many calls are left and how full the context is | `_announce_loop_limits` |
| One LLM call | `_complete_once` → `complete_request` (the override point of the MADOWarGame driver) |
| No tool calls: finish the answer (a tool call leaked into the text → `_handle_leaked_tool_call`) | `_settle_answer` |
| Tool calls: run them in order, judging, executing and recording each | `_run_tool_round` → `_run_one_tool` |
| Limit reached: ask for more calls, otherwise wrap up without tools | `_extend_tool_budget` |

### Key Behaviors:
1. **Observation Feedback**: The tool output is appended to the message context with `role: "tool"`. The LLM observes the real output (or error message) and refines its reasoning in the next iteration.
2. **Incremental Token Streaming**: Using `acompletion(stream=True)` and `litellm.stream_chunk_builder`, partial word tokens are streamed to `on_chunk`, dynamically rendering in the UI while tools are accumulating.
   The assembly (`stream_chunk_builder`, synchronous) runs in a worker thread (`asyncio.to_thread`,
   with a copy of the message list). On the event loop it held every other speech's stream, every other
   conversation and every page until it returned — the stack in [Diagnostics §1](../operations/diagnostics.md).
   The speech itself still waits for it, and the GIL means it is not faster; the loop just keeps getting turns.
   Cancelling a speech during assembly returns at once; the thread finishes and its result is dropped.
   Usage is recorded back on the loop as before. Tests: `tests/test_llm_offload.py`.
3. **Tool Execution Streaming**: As each tool executes, the `on_tool_call` asynchronous callback dispatches events to the UI, rendering an accordion widget in the chat feed before the agent's text response finishes generating.
   `on_tool_start` is called just before a tool runs, after the security check and any approval (`tool_started`). It only notifies:
   nothing is recorded, a failing callback is logged and the tool still runs, and the draft format is unchanged. When the
   fallback model repeats preloaded skills, their starts are skipped together with their ends. Tests: `tests/test_tool_started.py`.
4. **Nothing in the loop may end the turn** (v0.5.0). Malformed `tool_calls` are absorbed by
   [`_parse_tool_call()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/tool_calls.py) — object or dict
   shape, broken argument JSON, and a missing `tool_call_id` (which would make the *next*
   request a 400). Tool failures come back as `role: "tool"` observations via
   [`_execute_tool_safely()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/tool_calls.py), and a dead
   UI callback cannot discard the observation of a tool that actually ran
   ([`_notify_tool_call()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/tool_calls.py)). Only
   `CancelledError` propagates. See
   [MCP Resilience §4](file:///d:/MultiAgentDebateOrchestration/wiki/mcp/error-handling-resilience.md).


### 2.1. When a call fails, record what we sent (v0.5.3)

An endpoint does not always say why it refused. A gateway in front of vLLM was seen returning

```
Error code: 500 - {'error': "client error: 400, message='Bad Request', url='.../chat/completions'"}
```

— the upstream answered **400**, the gateway wrapped it in its own **500**, and vLLM's actual
message (`maximum context length...`, `roles must alternate...`) was discarded on the way. LiteLLM
classifies 500 as retryable, so a deterministic request-shape error was also retried twice before
surfacing. All that reached the log was the exception string, which said nothing about the request.

When the endpoint will not say why, the remaining evidence is our own. Every hard failure in
[`_complete_once()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/caller.py) — streaming and the
non-streaming retry both refused — now logs a
[`request_fingerprint()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/fingerprint.py):

```
Request fingerprint for Senior Python Engineer (model=openai/qwen3-27b, api_base=http://gateway/v1):
  messages=12 roles=system,user,assistant,tool,assistant,tool,assistant,tool,assistant,tool,assistant,tool
  tokens~124,508 / budget 123,392 (window 128,000, max_tokens 4,096)  <-- OVER BUDGET
  tools=12 tool_choice=auto
  largest: [9] tool filesystem__read_text_file 120,000 chars; [5] tool ... 64,000 chars; [11] tool ... 30,999 chars
```

Each line answers one class of 400 without a round trip to the server's own logs:

| Line | What it settles |
|---|---|
| `roles=` (run-length encoded) | consecutive `user` turns (§5.2, §5.3); a `tool` result with no `assistant` before it |
| `tokens~ / budget` | context overflow — and whether `max_context_window` is set above the model's real limit, in which case the trim never fires and the endpoint refuses first |
| `tools= tool_choice=` | tool history sent with no tools defined (§5.3), or a `tool_choice` the endpoint rejects |
| `largest:` | which tool result inflated the request, by name and size |

**Sizes only, never content.** A tool that read a source file must not copy it into the log, and
what the diagnosis needs is the volume, not the text. Note that `tokens~` and `chars` diverge on
purpose: the token count comes from the tokenizer (`litellm.token_counter`), the sizes are raw
characters, and their ratio varies with the content.

Building the fingerprint can never fail the call — any error inside it becomes a one-line
`Request fingerprint unavailable ...` and the original exception propagates untouched.


### 2.2. A tool call that was cut off mid-argument (v0.5.3)

`max_tokens` bounds the *generation*, and a tool call is generated text. When an agent writes a
large file through `filesystem__write_file`, the arguments JSON is the output — and it can hit the
cap in the middle of a string:

```
{"path": "app/util.py", "content": "def load(path):
    if path:
```

Three things then went wrong in sequence, and only the first was handled.

1. `_parse_tool_call()` could not read the JSON, so it fell back to `{"raw": <the fragment>}` —
   correct: a malformed tool call must not end the turn.
2. The MCP server refused those arguments (`MCP error -32602: Input validation error`). Also fine
   as an observation — except the agent has no way to learn *why*, so it retries the same oversized
   write and is cut off at the same place, burning its tool budget.
3. The assistant turn was appended to the context as `message.model_dump()` — **the original,
   unrepaired arguments string.** From then on every request in that turn carried JSON we had
   ourselves failed to parse. vLLM rendered it through the model's chat template and answered
   **400**; the gateway in front of it wrapped that in a 500 and discarded the reason.

**What changed.** `_complete_once()` now returns `(message, finish_reason)` — `finish_reason` was
never inspected before, so being cut off was invisible. Since v0.6.1.2 two cases are kept apart
(see "Reaching the limit with readable calls" below): arguments that would not parse mean the call
really was cut and did not run; `length` with readable arguments means the calls **did** run.

[`_assistant_turn()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/tool_calls.py) replaces the verbatim
`model_dump()`: every tool call is re-serialised from the arguments **we actually executed**, so
what leaves the process is always valid JSON. Unreadable arguments become a short
`{"_unreadable": "인자 N자를 읽지 못해 생략했습니다"}` — sending 14KB of truncated JSON back tells
the model nothing, costs tokens, and invites the same generation again. That normalisation also
closes a latent orphan: `_parse_tool_call()` invents a `tool_call_id` when the provider sends an
empty one, and previously only the `tool` result carried the invented id while the assistant turn
kept the empty one — a mismatched pair, which is a 400 in its own right.

Finally the agent is *told*, in words, via `TRUNCATED_TOOL_CALL_NOTICE`: which limit it hit, that
the call did not really run, and what to do instead. The `-32602` alone says none of that.

#### Reaching the limit with readable calls (v0.6.1.2)

A log line like `Truncated tool call ... finish_reason='length', tools=['filesystem__read_file']`
reads as if reading a file exceeded `max_tokens`. It cannot: `finish_reason` belongs to **one
response**, not to a tool, and a file's contents come back as the *input* of the next request. The
`tools` list named what the cut response was *asking for*. A 20-token read call reaches a
4,096-token cap only because something else in the same response used the budget — long reasoning
written before the call (prompt-mode `Thought 1..N`), a reasoning model's hidden
`reasoning_content`, another call in the same response, or a server that allows only what is left
of its context window once earlier tool results have filled it.

The old rule treated `length` alone as proof the arguments were cut. So a read call that parsed and
**ran** was followed by `TRUNCATED_TOOL_CALL_NOTICE` — "the call did not run, do not resend it" —
right under its own result, plus advice to split a file *write* the model never attempted.

The loop now separates the two:

| Situation | Executed? | The model is told |
| :--- | :--- | :--- |
| Some arguments would not parse (any `finish_reason`) | No | `TRUNCATED_TOOL_CALL_NOTICE` + `truncation_advice()` — unchanged |
| `length`, every call readable | **Yes** | `LIMIT_REACHED_AFTER_TOOL_CALLS_NOTICE`: the calls ran and their results are above; the cut point is the end of the **last** call, so check that its result is what was intended; anything planned after it in that response never went out; keep pre-call reasoning short |

The warning is not dropped for readable calls, because some providers repair a cut JSON so that it
parses while its content still ends mid-way. File-writing advice — "check the file really got all
of it", plus the append/split guidance — is added only when that last call is a write
(`is_file_writing_call()`), never after a read.

**The log now says what used the budget**, in sizes only, following the same rule as
`request_fingerprint`:

```
Response from Coder reached max_tokens after readable tool call(s); they were executed (the last one may be cut):
  finish_reason='length', max_tokens=4096, text=1,960 chars, reasoning=0 chars,
  prompt≈302 tok (window 128,000), calls=[filesystem__read_file(args 35 chars)]
```

`completion_budget_report()` separates the four causes at a glance: a large `text` is reasoning
written before the call; a large `reasoning` is a reasoning model thinking out of sight; a large
`args` is the call itself; all three small with `prompt` near `window` means the server capped the
output to what its window had left. A call whose arguments would not parse is marked `unreadable`
and logged as `Truncated tool call`. A tool-free answer cut at the limit (`Truncated answer`) carries
the same sizes.

**When reasoning ate the budget, say so.** Reasoning models count hidden reasoning against
`max_tokens`. One observed cut was 8,605 characters of reasoning plus a 17,672-character
`write_file` argument — a third of the output was thinking. "Split the write" alone invites the
same failure next round with a slightly smaller chunk, because the thinking still takes its third.
When reasoning is at least `REASONING_HEAVY_SHARE` (25%) of the response's output — measured in
characters with the same yardstick as `completion_budget_report`, so the log and the notice agree —
[`reasoning_heavy_note()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/budget.py) adds one paragraph:
keep the reasoning short and call the tool, and do not draft the file inside the reasoning (that
writes the same text twice). Below the threshold nothing is added; telling a model that barely
thinks to think less is noise. JSON escaping inflates argument sizes, so the share errs low —
toward saying less, not more. The same paragraph follows the readable-but-at-the-limit notice,
which has the same root.

**What to do instead depends on the tools that agent actually holds**, which is why
`truncation_advice()` resolves them by name tail — the same rule as `memory_write_tool()`, so a
renamed server key or a server that failed to start never produces advice to call a tool that is
not there. "Split the write across several calls" is good advice only if something can *append*:

| The agent has | It is told |
| :--- | :--- |
| an append tool (`append_workspace_file`, `append_file`, `edit_file`, …) | write the first part, then append with `<that tool>` by name — and *not* to continue with the overwriting tool, named too |
| only an overwriting tool (`write_file`) | splitting will not help; write several smaller **files** instead, or shorten the content |
| no file tool | just shorten the arguments |

The middle row is the one worth having. The official `@modelcontextprotocol/server-filesystem`
`write_file` *completely overwrites*, so a model that follows a naive "split it up" would resend
everything written so far on every call — 5k, then 10k, then 15k characters — growing quadratically
and hitting the same `max_tokens` again, only later. Naming the tool that can append, and the one
that cannot, is the difference between advice that works and advice that loops. An agent that holds
`edit_file` is also told that if it was changing part of an existing file, it should send only that part
with `edit_file` (§2.5).

**Which append tool, and which write tool to pair it with** ([`file_tools()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/tools.py)).
`APPEND_TOOLS` is a priority list, not a set. The sandbox's `append_workspace_file` (AirgappedPySandbox
v0.8.0) comes first because it is the only real append: the filesystem server's `edit_file` is
find-and-replace, and used as "append" it inserts at the **first** match of a repeated line (`);`,
`</div>`) — or at the **top** of the file when the search text is empty. Long TSX files broke that way.
For appending, `edit_file` is named only when nothing better is held, and it comes with one more line: put the
file's last several lines in `oldText` and those lines plus the new content in `newText`. Changing part of an
existing file is a different job, for which `edit_file` is the right tool (§2.5). The write tool for the first part is taken from
the **same server** as the append tool: the two servers read paths differently (the filesystem server
against its allowed folder, the sandbox relative to the workspace), so a first part written by one and a
rest appended by the other may not land in the same file. With `append_workspace_file` the standing rule
gains one line: its result shows the file's last lines, numbered — read them before writing the next
chunk, and never resend what is already there.

### 2.3. …and a plain answer that was cut off (v0.5.3)

A truncated *tool call* is caught by the MCP server, which refuses the arguments. A truncated
*answer* has no such objection: the turn simply ends mid-sentence, is stored that way, and the
reader cannot tell whether it was cut off or genuinely finished. Neither can the next speaker, nor
the final synthesis — and the synthesis is itself a long report from the same 4096-token budget.
The repo has quietly known this for a while: `test_unterminated_fence_is_still_extracted()` exists
because a Mermaid block in a synthesis report arrived without its closing fence.

`finish_reason` was only being consulted on the tool-calling path. Now the tool-free return — the
ordinary end of every turn — appends `TRUNCATED_ANSWER_FOOTER` when the endpoint says `length`:

```
> ⚠️ **응답 한도(max_tokens=8,192)에 걸려 이 발언은 여기서 잘렸습니다.** …
```

The two notices address different readers. `TRUNCATED_TOOL_CALL_NOTICE` goes to the *model*, in the
conversation, so it can recover on the next iteration. This footer goes to the *person*, in the
transcript, because there is nothing for the model to recover — the turn is over. The wrap-up call
can carry both this footer and `BUDGET_WRAP_UP_FOOTER`: two different limits were hit, and the knob
to raise is different for each (`max_tokens` versus `max_tool_iterations`).

### 2.5. Telling the agent the rule *before* it is cut off

§2.2 repairs a truncated tool call after the fact. That was never going to be enough on its own: one
truncated call costs a failed tool execution, a wasted tool-budget slot, arguments that cannot be
sent back, and another round to rewrite. Repair is the safety net, not the plan.

The plan is the same one every modern coding agent uses — **don't make whole-file writing the
primary path.** Those harnesses hand the model edit/patch tools first and reserve whole-file writes
for new or small files, and their prompts say to prefer targeted edits. The model is not being
clever about length; the tool surface simply does not invite a 14KB one-shot. Our architect tried
one because `write_file` was in its hand and nothing had said otherwise.

So [`file_writing_guidance()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/tools.py) adds two lines
to the system prompt of agents that hold a file-writing tool — resolved by name tail, the same rule
as `truncation_advice()`, and shaped the same three ways (append by name; split into several files
when only an overwriting tool exists; nothing at all when the agent has no file tool, so a critic's
prompt does not grow by a character).

Note what it does *not* say. An earlier version of this argument rejected a standing instruction,
correctly: "keep your arguments short" is unfollowable, because a model cannot count its own output
tokens, and trying makes the content worse instead of shorter. What goes in the prompt is not a size
but a **strategy** — which tool to reach for and what unit to split on (a section, a chapter; for code,
a function or a component). That needs no token counting, so the model can actually comply. Which
append tool is named, and which write tool goes with it, is decided as in §2.2; when it is the sandbox's
`append_workspace_file`, a third line says to read the file's last lines in each result before writing
the next chunk.

**Changing part of a file that already exists** has its own rule,
[`file_editing_guidance()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/tools.py), given only to
agents that hold `edit_file` (found by name tail, so a sandbox-only agent's prompt does not grow, and read-only
mode removes it along with the tool). The writing rule above answers "how do I get a long file out?". It never
said what to do when three lines of a large file change, so models resent the whole file; that output is time
the person waits for and budget the turn can run out of. The new rule: send only what changes, and rewrite only
when most of the file changes. `edit_file` is still find-and-replace, so the rule carries what the server does
(`applyFileEdits`, server-filesystem 2026.8.31):

| The server | The agent is told |
| :--- | :--- |
| Replaces the **first** match and never asks whether it is unique | Quote neighbouring lines until `oldText` matches one place; repeated lines such as `);` or `</div>` alone change the wrong place |
| Puts an empty `oldText` at the top of the file | Said outright |
| With no exact match, compares line by line ignoring whitespace, re-indents `newText` by guesswork and reports success (a Python block can come back mis-indented) | Read the file first, copy the lines with their indentation, check the diff in the result |
| Writes nothing if any edit in the call fails | On "could not find", nothing was applied: read again and correct `oldText` |
| Applies `edits` in order | Put several changes in one call |
| Does not strip `./workspace/` (the sandbox does), so the path is not found | Paths are relative to the workspace, with no such prefix |

[`tests/test_edit_file_contract.py`](file:///d:/MultiAgentDebateOrchestration/tests/test_edit_file_contract.py)
runs each of these against the real server through `MCPManager`. The version range is open (`^2026.8.31`), so
a release that changes one fails there instead of quietly making the rule wrong. A one-line change in a 200 KB
file answers with a diff of about 700 characters.

Two limits the rule cannot fix. The tool has no line-number or line-range argument: the place is named by context,
and replacing a long block means sending it twice (old and new). And the server writes the whole file back with
LF, so editing a CRLF file changes every line ending without the diff showing it. Files agents write are LF
already; a file a person made on Windows shows up as an all-lines change in `git diff`.

Both rules sit before `[Session Custom Instructions]`, which stay last: if a person tells the agent
something different for this session, theirs is the more specific instruction and should win.
The workspace `AGENTS.md` block (speeches only, approved versions only) sits between the tool guidance and
the session instructions — [Project Instructions](project-instructions.md).

### 2.4. Continuing a truncated answer (v0.6.1)

A footer is enough when the truncated thing is one turn of a debate — the next speaker can work
around it. It is not enough for the **synthesis report**, which *is* the deliverable: a report that
stops mid-sentence has to be regenerated, marker or no marker.

So a turn that ends with `finish_reason: "length"` is continued — **every turn, not only the
report.** The hook sits on the tool-free return, which is the ordinary end of every turn, so a
debate turn that used tools first is continued the same way; the piece is concatenated onto the
*truncated* segment, not onto the text from an earlier tool iteration, which stays a separate
paragraph. Synthesis, speaker selection, diagram repair and specialist turns all reach it through
the one `call_agent()` path.
[`_finish_truncated_answer()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/recovery.py) appends what was
written so far as an `assistant` turn, adds `CONTINUE_ANSWER_INSTRUCTION`, and calls again — up to
`max_continuations` times (default 2, ceiling 10, `0` disables it).

Three details decide whether this reads as one document or as a stitched-together one:

- **No separator at the seam.** Other `segments` are joined by a blank line, because they are
  separate paragraphs from separate tool iterations. A continuation resumes a sentence that was cut
  in half, so the piece is concatenated directly onto the previous one.
- **The instruction says it will be glued.** Without that, models open with "이어서 설명드리겠습니다"
  or re-summarise what they already wrote, and both land in the middle of the text. It also tells
  them to keep going *inside* a code block or table if that is where the cut happened, and to close
  it properly.
- **Tools are defined but cannot be called** (`tool_choice="none"`, since v0.7.0). This is the
  model finishing a sentence, not a fresh chance to go looking for something. Until v0.7.0 the tools
  were left out altogether — which Anthropic rejects with a 400 whenever the conversation already
  holds `tool_use`/`tool_result` blocks, so continuation silently failed for Claude agents after
  any tool use. `_wrap_up_without_tools()` had already learned this; continuation had not.

It stops on any of three conditions — finished, budget spent, or the continuation call itself
failed — and **whatever arrived already is always kept**. A failed continuation must not cost the
text that preceded it. Running out of budget leaves a different footer than never trying
(`CONTINUED_BUT_STILL_TRUNCATED_FOOTER` names how many continuations were used), because the reader
is choosing between raising `max_continuations`, raising `max_tokens`, and asking for less.

> Continuation is a repair, not a plan. It costs an extra call and re-sends the partial text, and
> the seam is never quite free. If long output is the norm rather than the exception, raise
> `max_tokens` — 4096 is roughly 16,000 characters, narrow for an agent that writes whole documents
> through a tool and narrow for the synthesis report. `conf.example.json` now says so next to both
> values.

### 2.6. When the whole budget went to thinking (v0.7.0)

A reasoning model counts its hidden reasoning against `max_tokens`. When it thinks long enough, the
response ends with `finish_reason: "length"` and **no visible text at all** — the reasoning arrives
in `reasoning_content`, which `prompt` mode does not show. Continuation had nothing to continue, so
the turn became a footer and nothing else. Worse, after a tool loop the continuation used
`segments[-1]` — the text from *before* a tool call — and glued the new piece onto the wrong
paragraph.

`_finish_truncated_answer()` now receives the text of the response that hit the limit
(`last_text`). If it is empty, `_recover_empty_answer()` asks for the answer instead of a
continuation:

1. It says the body was empty because reasoning used the limit (`ANSWER_AFTER_REASONING_INSTRUCTION`).
2. It hands back the **tail** of that reasoning — at most `REASONING_CARRY_CHARS` (2,000) — with
   "conclude from here", because asking the same question again makes the model think the same
   distance and stop in the same place.
3. If the body is empty again, it asks once more to answer without deliberating (`ANSWER_NOW_AGAIN`).

It makes at most `max_continuations` calls. An answer that arrives but is itself cut is continued
normally. If nothing arrives, the footer says what happened — reasoning used the limit — rather
than calling it a cut (`REASONING_EXHAUSTED_FOOTER`). A continuation that itself returns only
reasoning is asked once more to continue without it (`CONTINUE_WITHOUT_REASONING`), and each
continuation request is now assembled fresh: previously every attempt appended another full copy of
the text so far to the conversation.

Whether the body was empty is judged on the **text the model returned**, not on the composed
segment: `native` mode prepends the reasoning as a quote block, so a composed segment can be
non-empty while the answer is missing — and continuation would then have extended the quote.

#### The answer left inside the reasoning, with no limit reached

The same empty card has a second cause that has nothing to do with `max_tokens`. When a server's
reasoning parser (vLLM with Qwen3 or DeepSeek-R1, for example) does not find the end-of-thinking
marker, or the model writes its answer inside the thinking block, the **entire** output is classified
as `reasoning_content` and the response ends normally with `finish_reason: "stop"`. `prompt` mode
discards reasoning, so the turn was blank — with no log line — even when the reasoning held a
complete `## 최종 결론`.

A tool-free response with no body text, some reasoning, and a finish other than `length` now goes
to `_answer_left_in_reasoning()`:

1. **The reasoning contains a conclusion marker** (`conclusion_from_reasoning()`): the server merely
   misclassified a finished answer. The reasoning becomes the body with no further call, and because
   it is what should have been the body, `show_steps` applies to it as usual.
2. **No marker**: the model only thought. The answer is requested with
   `ANSWER_ONLY_IN_REASONING_INSTRUCTION` — which says the answer was left in the reasoning, not that
   a limit was hit — carrying the reasoning's tail, the same way as the `length` case.
3. **Still nothing**: `ANSWER_ONLY_IN_REASONING_FOOTER` explains it, and when `show_steps` is on, the
   reasoning that did arrive is kept above it as a quote block in the same shape `native` mode uses
   (so `strip_reasoning_trace()` removes it from the next speaker's prompt). A visible trace of what
   the model thought is better than a blank card. It is not added twice when `native` mode already
   prepended it.

A normal reasoning-model answer — body text *and* reasoning — is untouched. A response with neither
body nor reasoning is also left as it is: there is nothing to recover it from.

### 2.7. A tool call that leaked into the text (v0.7.0)

When a server's tool parser cannot read the call a model produced — often because the call was cut
at `max_tokens`, sometimes because the parser does not match that model's format — the markup comes
back as ordinary `content` instead of `tool_calls`. The loop used to accept it as the answer: the
tool never ran, a cut one was "continued" as though the markup were prose, and the card kept the raw
`<tool_call>{...`.

`find_leaked_tool_call()` now looks for the common formats before a tool-free response is accepted:

| Format | Marker |
| :--- | :--- |
| Hermes, Qwen 2.5 / 3 | `<tool_call>{` |
| Mistral | `[TOOL_CALLS]` |
| Llama 3.1 built-in tools | `<|python_tag|>` |
| Llama 3.x custom functions | `<function=name>{` |
| DeepSeek V3 / R1 | `<｜tool▁calls▁begin｜>` |
| gpt-oss (harmony) | `to=functions.name` |

Markers inside fenced code blocks are ignored — an answer *explaining* a tool-call format is not a
leak — and a match only counts when the speech was actually offered tools. When a leak is found the
markup is removed from the speech, the text before it is kept, and the model is told the call was
not executed and to call the tool properly (`LEAKED_TOOL_CALL_NOTICE`, with the truncation cause and
advice when the response hit the limit). This is retried at most `MAX_LEAKED_TOOL_CALL_RETRIES` (2)
times: a repeat means the server's parser and the model's format do not match, and asking again will
not change that, so the speech ends with `LEAKED_TOOL_CALL_FOOTER`. In the tool-free wrap-up after
the tool budget is spent, a call cannot be retried, so the markup is removed and the footer added.

---

### 2.8. Saving the loop so a cut speech can continue

`call_agent(..., checkpoint=..., resume_state=...)`. The loop hands its state to `checkpoint` right after
the model asks for tools and after every tool result — the messages exactly as sent, the text segments,
calls used, the (possibly extended) limit, the (possibly widened) window and the tool logs
(`SPEECH_STATE_VERSION`). The engine stores it as a speech draft.

Given `resume_state`, `call_agent` builds no prompt: the loop starts from the saved messages, so the model
sees the same conversation it saw before the cut, not one rebuilt from a ledger that moved on meanwhile.
`close_open_tool_calls` answers every tool call that was asked for but never returned with
`UNKNOWN_TOOL_RESULT` — an unpaired `tool_call` is a 400, and a made-up result would be read as fact —
and `RESUMED_SPEECH_NOTICE` tells the model it is continuing, not starting over. See
[Interrupted Turns §5](../orchestration/turn-recovery.md).

## 3. Sequential Thinking (Step-by-Step Reasoning)

Sequential Thinking enforces deliberate reasoning before answering. Configured in ``llm.sequential_thinking`` or `agents.<key>.sequential_thinking`, it supports three operational modes:

| Mode | Mechanism | Target Models |
| :--- | :--- | :--- |
| `prompt` | Injects a structured `[Sequential Thinking Protocol]` into the system prompt requiring `Thought 1..N` steps before final conclusions. | All models, including local LLMs. |
| `native` | Passes provider-native reasoning parameters (`reasoning_effort` for OpenAI o1/o3, or `thinking: {budget_tokens: N}` for Anthropic Claude 3.7 Sonnet). | Reasoning-capable cloud models. |
| `mcp` | Forces the agent to call the `sequentialthinking` tool on `@modelcontextprotocol/server-sequential-thinking`. | Models equipped with MCP tool access. |

### `show_steps` decides what *people* see, not what models read

When `show_steps = false`, [`_apply_show_steps()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/request.py)
strips intermediate thought steps from the recorded turn, keeping only the text after
`## 최종 결론` / `## Final Conclusion`.

**Reasoning traces never reach another agent's prompt, regardless of this setting** (v0.5.0).
The two used to be the same switch: with `show_steps = true` the full `Thought 1..N` text
*was* the turn body, and `ConversationMemory.build_context_for_agent()` copied that body into every later
speaker's context. Two things followed.

- Within a few rounds most of the transcript was other agents' reasoning, and
  `fit_context_window()` began discarding the goal and the early design discussion to make
  room for it.
- The planning, speaker-selection and task-dispatch prompts quote each turn at 250–300
  characters. Those characters were all `Thought 1: ...` preamble, so **the conclusion never
  made it in at all.**

[`strip_reasoning_trace()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/reasoning.py) removes the
trace at every point where a turn body becomes part of a prompt — next-speaker context,
synthesis transcript, planning prompt, speaker selection, task dispatch — while the database
and the timeline keep the full text. It handles both shapes: the `## 최종 결론` marker used by
`prompt`/`mcp` mode, and the `> **[Sequential Thinking]**` quote block that `native` mode
prepends. If an answer legitimately opens with a blockquote, or if the trace is all there is,
the original is left alone.

An agent does not get its own trace back either. `show_steps` is a switch about people;
keeping it a switch about people means enforcing the rule in exactly one place. Re-reading
your own chain from the previous round also anchors you to it, when the point of the new
round is that new evidence has arrived.

Measured on a synthetic transcript (5 thoughts + conclusion, 3 specialists × 3 rounds):
**5,556 → 1,848 tokens.**

---

## 4. Unreachable Endpoints Fail Loudly

There is no offline simulator. When an agent cannot reach its endpoint,
[`call_agent()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/caller.py) raises
`LLMUnavailableError` carrying the model, endpoint label, and the underlying error.

The engine catches it per speaker and records a message with `msg_type="error"` that
states plainly that the turn produced no response. Those messages are shown in the
timeline in a distinct colour, are excluded from every later agent's context and from
the synthesis transcript, and are listed by key in `DebateState.failed_agent_keys`.

This replaced a built-in simulator that invented persona-shaped answers on failure.
A 500 from the endpoint used to look like a successful debate, and the invented turn
then fed the next agent's prompt and the final synthesis report. Whatever partial text
arrived before the connection dropped is kept above the failure notice.

### 4.1. Falling back to the global model (opt-in, ADR-030)

[app/agents/llm/fallback.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/fallback.py).
Agents can run on different models. When one of those connections dies, `llm.fallback.enabled` lets the
global `llm` connection answer in its place. That is a real model answering, not an invented turn — but *who
answered changed*, and that must be as visible as a failure. So it is off by default, an agent can refuse it
(`allow_fallback: false`), and every switch is recorded.

**Where.** `call_agent()` now wraps `_call_agent_once()` (the former body). Every LLM call passes through it,
so the engine's six `except LLMUnavailableError` sites are untouched.

| Situation | Result |
| :--- | :--- |
| Off, agent opted out, agent already on the global connection, or no global connection | unchanged; callbacks are not even wrapped |
| First request fails with `auth` / `model` / `unreachable` / `timeout` / `server_error` (`model_status.classify`) | the same speech is asked again from scratch on the global connection |
| `rate_limited` or `rejected` | no fallback — transient, or the request itself is the problem |
| Text already streamed, or at least one round completed | no fallback — the answer would appear twice, and tool-call history made by one model can be rejected by another |
| Resuming a cut speech (`resume_state`) | no fallback, same reason |
| The global connection fails too | `LLMUnavailableError` for the original agent, carrying both reasons |

"Before the model produced anything" is tracked by `_SpeechProgress` in a context variable: `_complete_once()`
counts completed rounds, the stream loop marks the first chunk, and a failure is only considered when it came
from the LLM call itself (`llm_failed`) — not from elsewhere in the tool loop. When the first request fails on a
connection-class error, the non-streaming retry on the same connection is skipped too, except for a server
error: an endpoint that does not accept streaming may answer 5xx, so that one is asked once more first.

**What changes.** `substitute_for()` copies the agent with the *current* global connection and that model's
capacity (`max_tokens`, `max_context_window`, `timeout`, `num_retries`, `drop_params`, `prompt_cache`). Persona, tools, skills,
temperature and the tool-loop limit stay. Provider-bound thinking options (`native`) follow the global setting.
Because the speech restarts, the system prompt and context trimming are redone for the substitute's window.
A locked conversation's snapshot holds only the intended model, so the model that actually answered is
recorded per message, not in the snapshot.

**Breaker.** `FallbackBreaker` skips a failed connection (`connection_id`, the same id as a row in the status
dialog) for `retry_after` seconds, then lets one call try it again. Without it every speech would pay
`timeout × (num_retries + 1)` first. A successful probe in the status dialog closes it immediately.

**More than one place to fall back to (ADR-056).** `llm.fallback.order` lists connections in the order to try:
an agent key means that agent's connection, `"llm"` the global one. Empty is the same as `["llm"]`, which is
everything above. Each candidate is the failing agent with another connection and that connection's capacity.
The chain moves to the next candidate under the same two conditions as the first switch — a connection-class
failure, and nothing produced yet — so a candidate that streamed text or called a tool and then died ends the
chain, and so does a 400. Every switch is announced, so the speech records the model that finally answered. A
failed candidate is skipped for `retry_after` like any failed connection, except the **last** one, which is
neither tripped nor skipped: with nowhere left to go it is tried every time (and a deployment without `order`
behaves exactly as before). A connection not in the list is never used; the list is the whole answer to "where
can this conversation be sent". Left out of the candidates: the agent's own connection, one already listed,
one without connection details, a disabled agent, and a specialist on a decision LLM. A name that is not in the
configuration is skipped with one warning instead of failing the load, so deleting an agent on screen cannot
stop the app from starting. Tests: `tests/test_llm_fallback.py`.

**Telling.** The switch is announced through `llm_fallback.listening(...)` (a context variable, like
`LLM_HOLDER`, so `call_agent`'s signature — and every caller shaped like it — stays as is). `SpeechRunner.speak()` listens
and (1) emits `llm_fallback` so the streaming card shows the badge before the substitute starts, (2) writes
`MessageModel.llm_meta` when the speech succeeds, (3) adds the agent to `DebateState.fallback_agent_keys`,
which reaches `turn_completed` and the summary JSON. A fallback speech is not a failed one. What the first
attempt already announced (preloaded skills, context trims) is not announced twice.


---

## 5. Shaping the Request Before It Goes Out

`call_agent()` runs two transforms on the message list, in this order, before the tool loop.

### 5.1. Trim to the context window (`fit_context_window`)

A debate transcript grows every round, and `max_context_window` was declared in `conf.json`
and read nowhere. Past a few rounds the request exceeded the model's window and the endpoint
answered **400** (`maximum context length ... however you requested ...`).

The system prompt, the goal, and the current turn instruction are kept; the middle is dropped
oldest-first until the estimate fits the budget. The model is told how many turns were elided so it
does not invent them.

Since v0.8.3 this is the **last resort**. What must survive is placed where this trim never reaches:
the user record, this turn's plan and the rolling summary in the goal message, the decision ledger at
the start of the last message (`place_ledger_last`, kept out of the system prompt so it does not break
prompt caching). Before a speech the engine folds old messages into the summary, and older speeches
arrive as digests with long code referenced, so the trim rarely fires. See
[Conversation Memory](../orchestration/context-memory.md).

**The budget** ([`context_budget()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/context.py)) is

```
max_context_window − effective max_tokens − 512 − tool definitions
```

Two of those terms were missing until v0.7.0, and both produced requests that did not fit:

- **Tool definitions** (`tool_schema_tokens()`). They are sent with every request, and filesystem,
  memory and git alone are 35 tools and about 5,300 tokens. The output reserve was only
  `max_tokens + 512`, so a conversation filled to the budget overran the window by the size of the
  tool list — the server then either answered 400 or let the model write only what was left of its
  window, which surfaces as `finish_reason='length'` on a response that barely started. The same term
  now applies inside the tool loop (`fit_tool_loop_context`), in the pressure notices, in the context
  arbiter's numbers, in the request fingerprint, and in the synthesis transcript bound. It counts what the
  request actually carries, which since ADR-039 is usually much less than every tool ([§5.4](#54-sending-only-the-tool-definitions-that-get-used-adr-039)).
- **The effective `max_tokens`** (`effective_max_tokens()`). In `native` mode with a thinking budget
  at least as large as `max_tokens`, the request carries both added together. Only the request used
  that value; the budget, the notices, the logs and the footers all used the configured number.
  Everything now reads the one function, and people and models see `max_tokens_label()` — for example
  `8,192 (설정 4,096 + 사고 예산 4,096)` — so the number is both correct and traceable to the config.

Token counting uses `litellm.token_counter`. If it raises, the fallback now counts tool-call
arguments and weights characters by script (ASCII ÷ 3, everything else × 1.5). The old fallback,
`characters // 2` over `content` only, counted Korean at half its real size and an 18,000-character
`write_file` turn — whose `content` is empty — as 4 tokens.

The synthesis call is bounded separately, in
[`_build_synthesis_prompt()`](file:///d:/MultiAgentDebateOrchestration/app/orchestration/engine.py):
it packs the whole transcript into a *single* user message, so there are no messages for
`fit_context_window()` to drop. It fills from the most recent turn backwards — later turns
already reflect the earlier discussion, so if something must go, the front should go. Its budget is
`context_budget()` for the orchestrator's own tools, less another 512 for the instructions.

### 5.2. Merge consecutive same-role turns (`merge_consecutive_roles`)

A debate is a multi-party conversation, but the OpenAI message format has no role for
"a different agent". Every other speaker's turn becomes `user` and only the agent's own
becomes `assistant`, so three specialists produce three to five consecutive `user` messages,
growing with the round count.

OpenAI accepts that. **Anthropic, Gemini, and several OpenAI-compatible shims (llama.cpp
server, some vLLM chat templates) reject it with 400** — `roles must alternate between user
and assistant`. On such an endpoint the orchestrator's planning call succeeds (it is a single
user message) while *every specialist turn fails*, which reads as "the agents keep losing
their connection".

Consecutive `user` or `assistant` messages are merged into one, joined by a blank line. Each
turn already carries a `[Name (Role)]:` header, so who said what survives the merge. Messages
carrying `tool_calls`, and `tool` results, are never merged — that would break the
`tool_call_id` pairing.

Order matters: trim first, merge second. Trimming inserts its elision notice as a `user`
message, which would otherwise sit next to another `user` message.

### 5.3. The same two rules apply *inside* the tool loop (v0.5.2)

Sections 5.1 and 5.2 run once, before the loop. The loop then keeps appending — an assistant
message per iteration plus one `tool` result per call, and a single tool output can be tens of
kilobytes. Two things that were handled correctly before the loop were getting undone inside it.

**The in-loop trim did not merge.** [`fit_tool_loop_context()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/context.py)
drops whole `assistant(tool_calls) + tool results` blocks, oldest first — never a bare `tool`
message, which would be a 400 of its own. But its elision notice is a `user` message inserted
directly after the head (`system` + the goal, also `user`), and unlike the pre-loop path its
result went straight out to the endpoint. That is exactly the consecutive-`user` 400 from §5.2,
reappearing only in long tool loops on the endpoints least able to tolerate it. The return value
now goes through `merge_consecutive_roles()`, so the notice folds into the goal message.

Since v0.8.3 the trim also receives the speech's *turn anchor* — the last user message at the start,
holding the decision ledger and the turn instruction. Tool blocks push it back, so a long loop used to
drop both. If a dropped block held it, it is restored inside the notice (clipped to fit if needed). See
[Conversation Memory §2.2.1](../orchestration/context-memory.md).

**The wrap-up call dropped `tools` while the history still held tool blocks.** When the tool
budget runs out — or when the user declines to widen the context and chooses to wrap up —
[`_wrap_up_without_tools()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/recovery.py) asks for a
final answer with no further tool use. It used to do that by omitting `tools` entirely. The
intent was right: hand a model the list after telling it the budget is gone and it calls a tool
anyway, and that call is discarded unexecuted.

But by then `current_messages` contains the `tool_calls` assistant messages and `tool` results
of everything already executed, and **Anthropic rejects a conversation carrying `tool_use` /
`tool_result` blocks when the request defines no tools** (`Requests which include tool_use or
tool_result blocks must define tools`). OpenAI accepts it, so the symptom was selective: the
gpt-4o orchestrator was fine while a Claude specialist died with a 400 — and only on its longest,
most tool-heavy turns, which reads as a random failure.

The tools are now sent with `tool_choice: "none"`, which satisfies both requirements at once —
the tools are defined, and the model cannot call them. LiteLLM maps `"none"` onto each provider's
equivalent. `build_completion_kwargs()` takes the choice as a parameter; every other call site
still passes `"auto"`.

### 5.4. Sending only the tool definitions that get used (ADR-039)

[app/agents/llm/tool_loading.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/tool_loading.py). §5.1 made the
budget count tool definitions; this makes there be fewer of them. The design copies
[skills](skills.md#1-progressive-disclosure): a one-line catalog per request, the full text on demand.

`plan_shelf()` splits the speech's MCP tools, after `tool_gate.filter_tools`, into two groups:

| Group | Who | What the model sees |
| :--- | :--- | :--- |
| Sent | Tools the standing rules name (`tools_named_by_guidance`), `tool_loading.core_tools`, and every tool of a server with 3 or fewer | The full schema, as before |
| Waiting | The rest | One line in the description of `tools__load_tools`: `- git__git_log: Shows the commit logs` |

Host tools (skills, peers, ask) are always sent. If the catalog would save less than
`tool_loading.min_saving_tokens` per request, nothing is split and the request is the same as before.

Measured against the real servers with the `openai/gpt-4o` tokenizer:

| Servers | Tools sent | Tokens per request | Saved |
| :--- | :--- | :--- | :--- |
| filesystem + memory + git | 35 → 11 | 5,292 → 2,175 | 59% |
| + sandbox | 42 → 16 | 8,078 → 4,465 | 45% |
| filesystem + memory | 23 → 9 | 3,731 → 1,861 | 50% |
| filesystem + sandbox | 21 → 11 | 4,868 → 3,477 | 29% |
| git | 12 → 3 | 1,563 → 479 | 69% |
| filesystem, memory or sandbox alone | unchanged | unchanged | not split |

**Loading.** `tools__load_tools` takes `names` (a full name; a tail like `git_log` or a server key like `git` also
works). The result says what was loaded, and the schemas go out in `tools` from the next request. `ToolLoop` updates
`tools` and `schema_tokens` together, so the budget, the pressure notices and the wrap-up call all see the new list.
The call runs in-process and skips the tool gate; it reads no files and no network. Loaded tools are judged like any
other on each call. If a requested name is not in the speech's shelf (for example, a write tool filtered out during a
read-only planning speech, [ADR-053](../../lectures/05-adr/ADR-053-plan-speech-reads-only.md)), the answer lists it with
`UNKNOWN_TOOL_NOTE` so the model stops retrying `tools__load_tools` and proceeds with the tools it has. `mcp_servers.tools` is reserved.

**Calling a listed tool without loading it.** It runs, through the gate as usual, and its schema is sent from then on.
A refused call loads nothing. If the call fails, the result gets one more line asking the model to read the schema and
call again. A tool name that only equals a server key loads nothing.

**Kept for the conversation.** A load costs a full round that resends the conversation, so loading again on every
speech would spend more than it saves. Loaded names are remembered per (conversation, agent), in load order, and sent
from that agent's next speech on. Same order means the request prefix stays the same. The memory lives in the process
and is bounded (`MAX_REMEMBERED`); after a restart one more load restores it. A cut speech restores its own list from
the draft (`loaded_tools`, `SPEECH_STATE_VERSION` 2).

**The rules that name tools still hold.** `tools_named_by_guidance()` uses the same functions as the rules, so
`file_writing_guidance()`, `file_editing_guidance()`, `binary_file_guidance()`, `truncation_advice()` and the memory
notices read the same with the split list. `tests/test_tool_loading.py` compares them. `ConversationMemory.tools_for()`
goes through `plan_shelf()` too, so the synthesis budget counts what the speech sends.

**What it costs.** The first use of a listed tool takes one more round, and that round invalidates the provider's
prefix cache once because `tools` changes. How often that happens is now counted: every speech and turn records
`tool_load_calls` (calls of `tools__load_tools`) and `tool_loads` (definitions loaded, including a listed tool called
directly) next to its tokens ([§6](#6-usage-metering-v15)). One real run (2026-11-11, `deepseek-v4-flash`, an agent holding filesystem, sandbox and git, two turns): one `tools__load_tools` call loaded two definitions in 19 LLM calls, and the second turn loaded nothing again. One run is not a trend, and models differ. A tool that several conversations keep loading
is listed in the usage dialog as a candidate for `core_tools`. A model that ignores the catalog can answer without
tools it would otherwise have used; the [conformance check](#8-checking-a-model-before-it-joins-a-debate-adr-054)
shows that before a debate, and `tool_loading.enabled: false` is the setting for such a model. Tests:
`tests/test_tool_loading.py`.

### 5.5. Compacting stale file reads (ADR-040)

[app/agents/llm/tool_compaction.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/tool_compaction.py). §5.3 keeps the
loop inside the window by dropping whole blocks, which also loses what the model wrote around those calls. A file read
can usually be repeated, so it goes first. `_fit_loop_context()` calls `compact_loop_messages()` before it asks the
person or trims anything; if compacting makes the request fit, neither happens.

| Situation | What is compacted |
| :--- | :--- |
| Under `min_usage` of the budget (default 0.5) | Nothing. The request is identical, so the prefix cache holds. |
| Over `min_usage` | Every read at least `stale_rounds` old (default 3) and at least `min_chars` long (default 8,000), all at once |
| Over budget | The same, but only the latest round stays |

**What counts.** `read_text_file`, `read_file` and `read_multiple_files`, found by name tail. Command output, web search
and `git_diff` stay, because repeating them can give another result or cost something. Tool call arguments stay too, so
a call still has the shape it ran with (§2.2).

**Age.** The number of tool rounds after the read, counted from the messages, so the latest round is 0. No state is
kept, so a resumed speech counts the same. `SPEECH_STATE_VERSION` did not change.

**The stub** names the tool, repeats the arguments, gives the line and character counts, keeps the first 12 lines and
the last 3 (160 characters each), and explains that the tool returned the full file earlier and the app shortened the old
copy later — so values the model already quoted in its own earlier turns are genuine and should not be re-read just to
double-check, while omitted middle lines should be read again only if newly needed rather than guessed. When
`context_pressure_notice()` fires at 70 % or 85 % of the budget and `reclaimable_tokens()` is at least
`CONTEXT_RECLAIM_NOTE_MIN_TOKENS` (1,000), the notice adds how many tokens can be reclaimed automatically from old file
reads so the model does not cut its work short out of fear of hitting the window limit. A stub longer than
the original is not used, and a stub is never compacted again. No outline extraction or LLM summary: the first needs
per-language rules with an unmeasured gain, and the second adds a call and can be wrong without the model knowing.

**What stays.** `tool_logs` keeps the original, so tool cards and the DB do not change. A speech draft stores the
stubs, so a resumed speech sees what the model saw.

Measured against the real filesystem server, reading the 10 largest files in `app/` (36 to 68 KB) one per round, with a
scripted LLM and the `openai/gpt-4o` tokenizer:

| Window | Compaction | Input tokens, all requests | Largest request | Blocks dropped |
| :--- | :--- | ---: | ---: | ---: |
| 128,000 | off | 715,638 | 114,471 | 1 |
| 128,000 | on | 416,907 | 59,853 | 0 |
| 64,000 | off | 470,499 | 58,506 | 5 |
| 64,000 | on | 353,685 | 45,288 | 0 |
| 32,000 | off | 209,498 | 24,853 | 8 |
| 32,000 | on | 190,279 | 25,707 | 0 |

The 128k run changed its prefix on 3 of 11 requests. The 32k total falls less because the run without compaction was
already dropping blocks.

**What it costs.** A model that needs a compacted file again spends a round on it, counted against the tool limit.
The call order in the table above is scripted, so how often real models read again is counted at run time instead:
`compacted_reads` (results turned into stubs) and `rereads_after_compaction` (a read with the same tool and arguments
as one already stubbed, `reread_of_compacted()`) are recorded with the speech's and the turn's usage
([§6](#6-usage-metering-v15)). One real run (2026-11-11, `deepseek-v4-flash`, a 24,000-token window, eight files of about 11,600 characters read in order): nine results were compacted and three reads repeated a compacted one, out of 11 reads. The window was small on purpose and one run is not a trend. If the second number is a large share of the first, raise `stale_rounds` or
`min_usage`. Each compaction breaks the prefix cache once from that message on, and over budget that can be every
round. Tests: `tests/test_tool_compaction.py`.

---

## 6. Usage Metering (v1.5)

[app/agents/llm/usage.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/usage.py) counts tokens and
LLM time per speech and per turn, so cost, throughput and the effect of changes (early end, strategies,
the [bench](../operations/bench.md)) can be measured.

* **Where it is measured.** Every call goes through `_complete_once`: it times `complete_request`
  (after the concurrency slot is acquired — waiting for a slot is not LLM time) and counts the call, also
  when it fails. The default `complete_request` adds the response's `usage` (input, output, cached
  input — OpenAI `prompt_tokens_details.cached_tokens` or Anthropic `cache_read_input_tokens` — input
  written to the cache — `prompt_tokens_details.cache_write_tokens` or Anthropic
  `cache_creation_input_tokens` — and reasoning tokens). Cached and written tokens are part of the input
  count. The override point's signature and return value are unchanged; a replacement
  (test doubles, MADOWarGame) reports calls and time but no tokens.
* **Nested meters in a context variable.** The engine opens a turn meter (`measuring()`) around the whole
  turn; `SpeechRunner.speak` opens one per speech inside it. A call adds to every open meter, so speech
  tokens appear in both and auxiliary calls (plan tasks, routing, ledger, summary, gates, diagram repair
  outside a speech) only in the turn total. Parallel speech tasks inherit the turn meter and keep their
  own speech meter.
* **Where it lands.** Speech: `messages.llm_meta.usage` (next to the fallback fields, which readers still
  check by `fallback`). Turn: `turns.usage`, rewritten at every phase change so failed or interrupted
  turns keep what they used; a resumed turn continues from it. Events: `turn_completed.usage`. Screens:
  card time line and tooltip, the end-of-turn status line, the sidebar tooltip, the export, the compare
  page and bench report, and the [token and time charts](../ui/components.md#1312-token-and-time-charts-adr-048)
  (`app/orchestration/usage_report.py`). Nothing is written when nothing was reported. A speech resumed from
  a draft measures only the calls after the resume and records `llm_meta.resumed_at`, so the charts count its
  time from there too; the calls before the cut stay in the turn total.
* **Accuracy.** Tokens are what the provider reports. When a streaming provider does not send usage,
  LiteLLM's `stream_chunk_builder` counts with a tokenizer, which can differ slightly from the server.
* **Turn token budget.** `sessions.token_budget` ends the debate at a round boundary once the turn total
  reaches it ([Conversation Memory §2.6](../orchestration/context-memory.md)).
* **What the context savers cost.** The same meters count four events, through `note_tool_context()`:
  `tool_load_calls`, `tool_loads` ([§5.4](#54-sending-only-the-tool-definitions-that-get-used-adr-039)),
  `compacted_reads` and `rereads_after_compaction` ([§5.5](#55-compacting-stale-file-reads-adr-040)). They nest like
  tokens (a speech's counts are in its turn's), and a record carries a field only when the event happened, so
  records of speeches without them look as before and old records read as zero. A resumed speech does not count the
  tools it restores. They appear as one line in the usage dialog (`도구 불러오기 2회(정의 3개) · 읽기 압축 4건 · 압축 뒤
  다시 읽기 1회`) and as the `도구 컨텍스트` column of the bench report. `core_tool_candidates()` reads
  `tool_calls` for tools that three or more conversations loaded and that are not in `core_tools` yet; the dialog
  names them. It is a suggestion; nothing changes the setting.

Tests: `tests/test_llm_usage.py`, `tests/test_usage_report.py`.

## 7. Claude Prompt Cache Markers (ADR-045)

[app/agents/llm/prompt_cache.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/prompt_cache.py)
adds `cache_control` markers to requests on Claude connections. LiteLLM turns them into Anthropic blocks
or Bedrock `cachePoint`s. Where they go and why is in
[Conversation Memory §2.5](../orchestration/context-memory.md#25-prompt-caching).

* **Which connections.** `anthropic`, `bedrock`, `vertex_ai` and `azure_ai` routes whose model name contains
  `claude` (any model name on `anthropic`). A model LiteLLM's table lists without caching (Claude Opus 3 on
  Bedrock) is skipped; a model missing from the table is marked. `openai/claude-…` through a gateway is
  not marked: LiteLLM removes the markers on that route. A Bedrock ARN without `claude` in it cannot be
  recognized and stays unmarked. On every other connection the request is exactly what it was.
* **Setting.** `prompt_cache` in `llm` or `agents.<key>`: `"5m"` (default), `"1h"` or `"off"`. `"5m"` sends
  `{"type": "ephemeral"}`. The cache lasts as long as requests keep reading it, so `"1h"` pays off when an
  agent's next speech often starts more than 5 minutes after its last request (many speakers, long tool
  loops). It costs 2× instead of 1.25× to write. A gateway that rejects the field needs `"off"`.
* **Two steps.** `build_completion_kwargs()` marks a copy of the request through `with_cache_marks()`, since
  the tool loop keeps appending to its own list. The goal marker is the exception: `mark_goal()` sets it in
  `_call_agent_once` before `merge_consecutive_roles`, which would otherwise glue the goal and the speeches
  behind it into one string. The goal then stays its own block through merging and trimming, and survives
  a resumed speech.
* **At most four.** Claude allows four markers per request. Goal, tool-loop tail, last own speech and system
  prompt come first; the tool-definition marker is dropped when all five apply, because the system marker
  also covers the tools.
* **What breaks it.** Loading a deferred tool changes the definitions at the head of the request
  ([ADR-039](../../lectures/05-adr/ADR-039-lazy-tool-schemas.md)), so that speech rewrites the cache once.
  Compacting old file reads and trimming also rewrite what follows them.
* **Checking it.** Hits and writes appear on the speech card tooltip as `캐시` and `캐시 쓰기`.

Simulated input cost, relative to the same requests without markers (real engine, three specialists,
reads at 0.1×, writes at 1.25×, no cache expiry, no API call):

| Debate | Specialists | All calls |
| :--- | ---: | ---: |
| 1 round, no tools | 1.07 | 0.94 |
| 3 rounds, no tools | 0.72 | 0.76 |
| 5 rounds, no tools | 0.60 | 0.67 |
| 3 rounds, 4 tool calls per speech | 0.40 | 0.43 |
| 3 rounds, 8 tool calls per speech | 0.29 | 0.30 |

Most of the saving comes from tool loops, where nearly the whole request repeats. Between rounds it is
smaller because new speeches go at full price once, and old ones are already reduced to digests.

Tests: `tests/test_prompt_cache.py` passes the real engine's requests through LiteLLM's transformation and a
model of the cache's prefix rules. Change the prompt assembly and it fails if a marked place stops being stable.

## 8. Checking a Model Before It Joins a Debate (ADR-054)

[app/agents/models/check.py](file:///d:/MultiAgentDebateOrchestration/app/agents/models/check.py) (the run of one check, records, the board) with its parts `check_profile` (grades and result shapes), `check_wire` (sending requests, reading responses), `check_probes` (the checks themselves) and `check_apply` (writing a suggestion into conf.json) ·
[app/services/modelcheck.py](file:///d:/MultiAgentDebateOrchestration/app/services/modelcheck.py). The connection status dialog
([UI Components §1.3.8](../ui/components.md#138-model-connection-status)) says whether a model answers. Sections 2
and 5 of this page are a list of things that went wrong with models that *did* answer: tool calls leaking into the
text, an answer trapped in `reasoning_content`, a 400 on consecutive `user` turns, a window smaller than the
setting. Each was found in the middle of a debate. On a closed network a new model arrives without notice and the
logs have to be carried out by hand, so the same questions are now asked on the day the model arrives.

```bash
python -m app.services.modelcheck                  # every connection in conf.json
python -m app.services.modelcheck --agent coder    # only the connection that agent uses (repeatable)
python -m app.services.modelcheck --json           # for scripts; exit code 1 when any check failed
```

The same check runs from the `적합성 점검` button on each row of the connection status dialog (owner only, one
connection at a time, only on a row that is connected). Both write `data/modelcheck/<connection id>.json`.

**What is asked.** Eight short requests per generative connection (`max_tokens` ≤ 512, no retries, through
`LLMGate`) and one `GET /models`:

| Check | Passes when | Otherwise |
| :--- | :--- | :--- |
| 기본 응답 | an answer arrives (usage reported or not is noted) | `fail`, and nothing else is asked |
| 추론과 본문 | reasoning is absent or arrives apart from the answer | `warn`: the limit went to reasoning (§2.6) → raise `max_tokens`; the answer is only in the reasoning, or `<think>` is in the text → the server's reasoning parser |
| 스트리밍 | `stream=True` yields text chunks | `warn`: every speech falls back to a second, non-streaming request (§2) |
| 잘림 알림 | a 16-token cut ends with `finish_reason='length'` | `warn`: continuation and the truncation footers never fire (§2.3, §2.4) |
| 연속된 user 메시지 | two `user` turns are accepted | `info`: MADO merges them anyway (§5.2) |
| 도구 호출 | the call arrives in `tool_calls` with readable arguments | `fail` if it leaks into the text (§2.7) or tools are refused; `warn` if the model answers in prose |
| 도구 결과 뒤 마무리 | the conversation with the tool result is accepted with `tool_choice="none"` (§5.3) and the model does not call again | `fail` / `warn` |
| 도구 목록에서 불러오기 | the model calls `tools__load_tools`, or the listed tool directly (§5.4) | `warn` → `tool_loading.enabled: false` |
| 이미지 입력 | a one-colour PNG is read (`red`) | `info`; `warn` when an agent on that connection has the image modality on |
| 컨텍스트 창 | the server's window (`max_model_len` and the like in `/models`, or LiteLLM's table when there is no `api_base`) is at least every agent's `max_context_window` | `fail` → lower `max_context_window`; `skip` when the server does not say |

A decision LLM gets one request with a `noul`, a `choice` and a `score` question, and one line for each answer's shape.

**Deterministic.** No model judges the result: fields, finish reasons, markers and fixed words (`42`, `red`) only.
How well a model works is the [bench](../operations/bench.md)'s question.

**The requests are the ones the debate sends.** Connection settings come from `probe_kwargs`, tool calls are read
with `_parse_tool_call`, the catalog and its standing rule come from `catalog_tool` and `tool_loading_guidance`.
The assistant turn in the wrap-up check is the model's own, put back with `_assistant_turn`: a hand-written turn
was refused by DeepSeek's thinking mode (`reasoning_content` must be passed back) and made a working model read as
failed. When the model made no call, that check is skipped. Usage in the stream is not checked: LiteLLM fills a
tokenizer count into the last chunk whether or not the server sent one.

**Advice, not behaviour.** A result may carry a `Suggestion` naming the setting and value (`max_context_window`,
`max_tokens`, `tool_loading.enabled`, `allowed_modalities.image`), or text for what only the server can fix
(vLLM's `--tool-call-parser`, `--reasoning-parser`). Nothing at run time reads a profile, so the same `conf.json`
behaves the same whether or not the check was run.

**Applying a suggestion (ADR-056).** A suggestion that names a setting has an `적용` button, on a page opened on
the server PC only (the same rule as editing global tool rules). `apply_suggestion()` lowers `max_context_window`
for the agents on that connection that are above the value, raises `max_tokens` for those below it, removes the
image modality from those that have it, or sets the global `tool_loading.enabled`. Agent values are written on
that agent even when it inherited them, so agents on other connections keep theirs; `${VAR}` references and `//`
comments are untouched. The toast lists what changed, or says nothing needed changing. The profile is left as it
is: press `다시 점검` to confirm. The check still applies nothing by itself, and still nothing at run time reads a
profile. Agent values take effect in new conversations.

**What it cannot tell.** One request per check: a model that leaks one call in ten can pass. The window is what the
server says; a gateway that hides `/models` leaves it unknown. LiteLLM splits a paired `<think>…</think>` itself
(1.98), so reasoning mixed into the text shows only when the opening tag is missing.

Measured 2026-11-11: `deepseek/deepseek-v4-flash` passed all ten checks in 8 requests, `jev/jev-1.13.0` all four in one.
Tests: `tests/test_model_check.py` (real LiteLLM against a local fake server, one misbehaviour per model name),
`real_llm_tests/test_05_modelcheck.py`.

## 9. One Line per Connection (`max_concurrency`, ADR-056)

`app.llm_concurrency` is one line for the whole server. With several models on servers of different sizes no
single number fits: a model on one GPU should take one request at a time, and setting the global limit to 1 makes
requests for the large server next to it wait in the same line.

`agents.<key>.max_concurrency` (default 0, unlimited; inherited from `llm.max_concurrency`) limits concurrent
requests on **that agent's connection**. `ConnectionGates` in
[app/agents/llm/gate.py](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/gate.py) keeps one FIFO line per
`connection_id`, so two agents on the same model share a line and an agent on another model does not.

* **The request brings the limit.** Nothing is configured per connection. Each request asks whether fewer requests
  than its own agent's limit are running on the connection, and waits in arrival order otherwise. Agents on one
  connection with different values therefore never flip a shared limit back and forth.
* **No overtaking.** While the request at the head of a line cannot enter, a later one with a more generous limit
  waits too.
* **Connection first, server second.** `_complete_once` takes the connection slot and then the server-wide one.
  The other order would hold a server-wide slot idle while waiting for the connection.
* **Never in the way.** A call whose connection cannot be read (test doubles, an external driver's agent object)
  passes without a limit.
* The trial page's queue position looks in the connection lines when the conversation is not in the server-wide
  one. Waiting for a slot is not LLM time ([§6](#6-usage-metering-v15)); it shows as `도구·대기`.

Decision-LLM calls and conformance-check requests use the server-wide line only. Tests: `tests/test_llm_gate.py`.
