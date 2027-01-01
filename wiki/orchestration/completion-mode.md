# Diagnostic Completion Mode (`until_verified`)

Instead of stopping after a fixed number of rounds (`round_mode = "fixed"`), **Diagnostic Completion Mode** (`round_mode = "until_verified"`, UI: **진단 완료까지**) keeps the debate, implementation, verification, and redesign loop running until the participating `diagnostician` agent(s) verify that the user's request satisfies every fixed **Acceptance Criterion (AC)** — bounded by a safety round cap, token budget, and a stagnation circuit breaker.

Implementation:
- Pure gate, AC parsing, verdict evaluation, and notices: [app/orchestration/completion_gate.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/completion_gate.py)
- System 1 AC evaluator: [`DecisionCaller.evaluate_completion_criteria()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/decision.py)
- Loop integration: [app/orchestration/phases/debate.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/phases/debate.py), [app/orchestration/phases/parallel.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/phases/parallel.py), [app/orchestration/phases/planning.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/phases/planning.py), [app/orchestration/phases/synthesis.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/phases/synthesis.py), [app/orchestration/strategies.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/strategies.py)
- Attempt history & stagnation signatures: [app/orchestration/diagnostic_loop.py](file:///d:/MultiAgentDebateOrchestration/app/orchestration/diagnostic_loop.py)

---

## 1. Eligibility & Core Policies

A conversation can run in `until_verified` mode when **both** conditions hold:

1. **Supported strategy** (`completion_gate.supports_until_verified`): round-based orchestrated strategies only — `sequential_debate`, `adversarial_debate`, `orchestrator_led`, and `parallel_dispatch`. Strategies with fixed rounds or graph execution (`single_agent_chat`, `graph_debate`, `adaptive_graph`) automatically fall back to `fixed` in `TurnPreparer` and are rejected by the REST/MCP APIs.
2. **At least one `diagnostician` specialist** (Policy **3-A**, `completion_gate.has_diagnostician`): the active roster (excluding the orchestrator) must include at least one agent whose `debate_stance` is `"diagnostician"`. Starting a turn without one raises a validation error before recording the user message; the roster displays an amber `진단자 필요` badge.

### Confirmed Policies

| Policy | Rule |
| :--- | :--- |
| **1-A · Dual Execution / Non-Execution Gate** | If a System 2 diagnostician holds execution tools (`speech_evidence.execution_tools_for`), declaring `VERDICT: COMPLETE` requires at least one executed verification tool call in that round with zero execution failures. In tool-less/non-execution sessions (pure document or design reviews), the structured verdict alone is sufficient. |
| **2-A · Stagnation Circuit Breaker** | Repeated identical failures escalate to orchestrator redesign (`ADR-049`) up to `max_redesigns` (default `2`). If stagnation recurs after reaching `max_redesigns`, the circuit breaker halts the debate (`reason = "stagnation"`) and moves to synthesis with the unresolved failure evidence. |
| **3-A · Diagnostician Required** | At least one active `diagnostician` specialist is mandatory; there is no silent fallback to another stance. |
| **S2 + S1 AND Combination** | When both System 2 (tool-using) and System 1 (`Jev`/`Laya`, tool-less) diagnosticians participate, **every** active diagnostician must pass (**AND**) for the round to complete. |
| **Air-Gapped Token Guard** | No monetary cost lookup is used; upper bounds rely strictly on `safety_max_rounds` (`3..30`, default `10`) and `token_budget`. |

---

## 2. End-to-End Flow

```mermaid
flowchart TD
    P1["Phase 1: Planning<br/>Emit ## 완료 기준 (Acceptance Criteria) [AC-1..N]"] --> Pin["Pin [고정 완료 기준] in Goal Message"]
    Pin --> Round["Round r (1..safety_max_rounds)"]
    Round --> Work["Non-diagnosticians speak / run in parallel (+ merge)"]
    Work --> Diag["Diagnosticians verify in order: System 2 → System 1"]
    Diag --> Ledger["Update Decision Ledger (+ ## 완료 기준 상태)"]
    Ledger --> Gate{"completion_gate.evaluate_round_completion"}
    Gate -->|"All S2 & S1 pass (AND) + exec evidence valid"| Done["EARLY_END_VERIFIED → Synthesis"]
    Gate -->|"Overridden / CONTINUE / MISSING"| Budget{"Token budget reached?"}
    Budget -->|yes| StopBudget["EARLY_END_BUDGET → Synthesis (incomplete)"]
    Budget -->|no| Cap{"r >= safety_max_rounds?"}
    Cap -->|yes| StopCap["EARLY_END_ROUND_CAP → Synthesis (incomplete)"]
    Cap -->|no| Stag{"Stagnation detected?"}
    Stag -->|no| Next["Optional sub-debate → Round r + 1"]
    Stag -->|"redesigns < max_redesigns"| Redesign["Orchestrator redesigns plan (keep original AC pin)"]
    Redesign --> Next
    Stag -->|"redesigns >= max_redesigns"| StopStag["EARLY_END_STAGNATION (circuit breaker) → Synthesis"]
```

---

## 3. Fixed Acceptance Criteria & Long-Round Memory

### 3.1. Planning & Goal Pinning
- During Phase 1 planning, `planning_ac_instruction()` asks the orchestrator to include a dedicated `## 완료 기준 (Acceptance Criteria)` section with 3 to 6 concrete, verifiable items formatted as `- [AC-1] ...`, `- [AC-2] ...`.
- `extract_acceptance_criteria()` parses those IDs deterministically (tolerating Markdown variations such as numbered lists or bold labels, deduplicating IDs) and stores them on `state.acceptance_criteria`.
- `ConversationMemory.build_context_for_agent()` pins `build_ac_pin()` (`[고정 완료 기준 (Acceptance Criteria)]`) inside the goal message right between the pinned user record and the pinned plan.
- On turn resume or after a stagnation redesign (`_redesign_plan`), `first_plan_criteria()` restores the criteria from the **initial pre-debate approved plan** (`round_number == 0`), so redesigning the approach never moves the goalposts.

### 3.2. Cumulative AC Tracking in the Decision Ledger
- In long debates (e.g. 6–10+ rounds), older verification outputs fold into summaries or digests, which can cause stateless judges (especially System 1 decision LLMs) to forget earlier passes.
- Each ledger update appends `ledger_ac_instruction()`, instructing the orchestrator to maintain a sixth section `## 완료 기준 상태` tracking cumulative `PASS (Round N 근거)` / `FAIL (남은 결함)` status per `[AC-n]`.
- `context_memory.fit_ledger()` treats `완료 기준 상태` as a known protected section alongside the five standard ledger headings so trimming does not drop it first.

### 3.3. Attempt History & AC Failure Signatures
- `diagnostic_loop.format_attempt_history()` preserves the **newest rounds first** when the history exceeds `ATTEMPT_HISTORY_MAX_CHARS` (3,200 chars), inserting an omission notice for older rounds so the latest failures and edits are never clipped off the end.
- For non-execution sessions (or rounds where a diagnostician omits the verdict block), `ac_failure_signatures_by_round()` emits `ac_fail:<sorted AC IDs>` or `ac_fail:missing_verdict` into `observe_stagnation(..., extra_failure_signatures=...)`, enabling stagnation detection and the circuit breaker even without sandbox tracebacks.

---

## 4. Speaking Order Across Strategies

In `until_verified` mode, diagnosticians always verify **after** the round's work finishes, ordered **System 2 → System 1** (`_order_diagnosticians_last`):

| Strategy | Round Execution in `until_verified` |
| :--- | :--- |
| `sequential_debate` | Non-diagnosticians by `debate_priority`, then S2 diagnosticians, then S1 diagnosticians. |
| `adversarial_debate` | Proponent ↔ critic alternation, then `neutral` (`others`), then S2 diagnosticians, then S1 diagnosticians. |
| `orchestrator_led` | Orchestrator nominates non-diagnosticians as usual; even if the orchestrator omits diagnosticians, `select_speakers()` automatically appends all active diagnosticians (S2 → S1) at the end of the round. |
| `parallel_dispatch` | `_filter_parallel_candidates()` dispatches non-diagnosticians concurrently, the orchestrator writes the interim merge, and `_run_post_merge_diagnosticians()` then runs the diagnosticians sequentially (S2 → S1) against the merged result. |

---

## 5. Dual Verification Gate

### 5.1. System 2 Diagnostician Verdict Format
Every System 2 diagnostician receives `diagnostician_verdict_instruction()` at the end of its turn instruction and must conclude with:

```markdown
## 완료 판정
VERDICT: COMPLETE | CONTINUE
CRITERIA:
- [AC-1] PASS — <evidence>
- [AC-2] FAIL — <remaining defect>
NEXT_FOCUS: <1-2 lines for the next round when CONTINUE>
```

`parse_completion_verdict()` parses only from the last `## 완료 판정` header onward so earlier prose cannot collide with the verdict. `_evaluate_one_s2()` overrides `COMPLETE` (`overridden = True`) whenever:
- any `[AC-n]` is marked `FAIL`,
- the diagnostician has execution tools (`exec_capable_keys`) and ran **zero** verification tool calls this round, or
- any executed verification tool call in that speech reported a failure (`FAILED`, `TIMEOUT`, `RAN_WITH_ERRORS`, non-zero exit code, traceback, etc.).

When overridden before the safety cap, the engine records a `[완료 판정 보류 · Round N]` note (`format_override_note`) and continues to the next round.

### 5.2. System 1 Diagnostician Single-Pass AC Evaluation
After a round's speeches finish, `_evaluate_s1_diagnosticians()` runs [`DecisionCaller.evaluate_completion_criteria()`](file:///d:/MultiAgentDebateOrchestration/app/agents/llm/decision.py) for each System 1 diagnostician that spoke in that round. It sends one `noul` request containing:
- `overall_complete` (worded for execution evidence vs. specification evidence based on `has_exec_tools`), and
- one `noul` question per criterion (`[AC-1] .. [AC-12]`).

A System 1 diagnostician passes only if `overall_prob >= threshold` **and** every asked AC probability is `>= threshold`. If no System 2 diagnostician spoke in an execution-capable session and the latest non-diagnostician execution failed, the gate overrides an S1 pass (`구현 실행 실패`).

### 5.3. Round Closing & Early-End Outcomes
`_close_until_verified_round()` evaluates in strict order and emits `verdict_recorded` followed (when ending) by `debate_ended_early`:

| Outcome (`turns.EARLY_END_*`) | Incomplete? | State Flag | Synthesis Behaviour |
| :--- | :---: | :--- | :--- |
| `verified` | No | `verified_round = r` | `is_consensus_reached` can be `True` even if the ledger still lists minor notes; synthesis prompt states verified completion. |
| `budget` | Yes | `budget_stopped = True` | Stopped early on token budget; synthesis summarizes progress so far. |
| `round_cap` | Yes | `cap_reached = True` | Reached `safety_max_rounds` without verification; synthesis explicitly reports passed vs. unmet ACs and forbids claiming full completion. |
| `stagnation` | Yes | `stagnation_stopped = True` | Circuit breaker tripped after `max_redesigns`; synthesis lists unresolved failures, unmet ACs, and required human intervention. |

Notice that in `until_verified` mode, standard ledger convergence (`converge_early`) is replaced by the diagnostic completion gate, and `_should_close_round()` runs `_close_round()` even on the final (`safety_max_rounds`) round so the last round's diagnostician verdict is still evaluated before declaring `round_cap`.

---

## 6. Persistence, UI, and Headless API

- **Database (`sessions`)**: `round_mode` (`VARCHAR(24)`, default `'fixed'`) and `safety_max_rounds` (`INTEGER`, default `10`), added automatically to existing databases via `_ADDED_COLUMNS` in [app/database/session.py](file:///d:/MultiAgentDebateOrchestration/app/database/session.py). Both fields are copied on session handoff (`continue_session`) and frozen into `turns.config` (together with `max_redesigns`) so interrupted turns resume identically.
- **Roster UI** ([session_settings.py](file:///d:/MultiAgentDebateOrchestration/app/ui/components/roster/session_settings.py)): **종료 방식** selector switches between **최대 라운드** (`fixed`) and **진단 완료까지** (`until_verified`). In `until_verified` mode, the slider and `합의되면 일찍 끝내기` switch are replaced by the **안전 상한** (`3..30`) input and a `진단자 필요` warning badge whenever no `diagnostician` is active.
- **Live Events & Status**: `round_started` carries `round_mode` (`Round N (완료까지 · 상한 M)` in status bars and side windows); `verdict_recorded` toasts warnings on overridden verdicts; `debate_ended_early` and `turn_completed` carry `round_mode`, `verified_round`, `stagnation_stopped`, and `cap_reached`.
- **Headless REST & MCP**: `POST /api/sessions` and MCP `start_debate` accept `round_mode` (`"fixed"` | `"until_verified"`) and `safety_max_rounds` (`3..30`), validating strategy support and diagnostician presence upfront.

---

## 7. Tests & Verification Scripts

- **Unit & Integration**: [tests/test_completion_gate.py](file:///d:/MultiAgentDebateOrchestration/tests/test_completion_gate.py) — AC extraction/pinning, S2 verdict parsing, execution override (Policy 1-A), non-execution completion, S2 + S1 AND combination, stagnation circuit breaker (Policy 2-A), strategy ordering (`sequential_debate`, `adversarial_debate`, `orchestrator_led`, `parallel_dispatch`), resume restoration, and REST/MCP validation.
- **Live LLM Tests & Stress Scripts**:
  - [real_llm_tests/test_96_completion_mode.py](file:///d:/MultiAgentDebateOrchestration/real_llm_tests/test_96_completion_mode.py)
  - [real_llm_tests/scripts/verify_completion_e2e.py](file:///d:/MultiAgentDebateOrchestration/real_llm_tests/scripts/verify_completion_e2e.py)
  - [real_llm_tests/scripts/demo_completion_mode.py](file:///d:/MultiAgentDebateOrchestration/real_llm_tests/scripts/demo_completion_mode.py)
  - [real_llm_tests/scripts/stress_long_rounds_saturation.py](file:///d:/MultiAgentDebateOrchestration/real_llm_tests/scripts/stress_long_rounds_saturation.py)
