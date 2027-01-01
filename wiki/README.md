# MADO — Multi-Agent Debate & Orchestration Platform · Technical Wiki

Welcome to the **MADO: Multi-Agent Debate & Orchestration Platform** technical documentation and context wiki. This documentation repository provides comprehensive knowledge about the system architecture, agent orchestration engine, Model Context Protocol (MCP) host integration, dynamic configuration, reactive UI, and air-gapped deployment mechanisms.

---

## 🌳 Wiki Tree Structure

```text
wiki/
├── README.md                              # Main wiki index, roadmap & system summary
├── release-notes.md                       # Change history by version, linked to the topic pages
├── architecture/
│   ├── overview.md                        # High-level architecture, technology stack & data flow
│   ├── module-boundaries.md               # Which package may import which and the other code rules (checked by tests)
│   └── database-schema.md                 # SQLite + SQLAlchemy async ORM data models & relationships
├── configuration/
│   ├── conf-json-reference.md             # Complete conf.json configuration guide & schema
│   └── environment-variables.md           # Dynamic env var substitution, defaults & nested evaluation
├── agents/
│   ├── agent-pool-and-roles.md            # AgentPool registry, built-in roles, card colour/icon & debate placement
│   ├── roster-editing.md                  # Editing conf.json from the UI: add, order, stance, disable, delete
│   ├── session-personas.md                # Persona lifecycle, freeze/lock & the self-contained session snapshot
│   ├── skills.md                          # Skill folders, allowed_skills, live on/off & the skill host tools
│   ├── multimodal-input.md                # allowed_modalities: file content for chosen agents, tool images (ADR-035)
│   ├── ask-user.md                        # ask__ask_user: a specialist asks the person mid-speech (v1.5)
│   ├── project-instructions.md            # Workspace AGENTS.md in the system prompt, approved versions only (ADR-064)
│   ├── host-tools.md                      # Host tool registry; strategy and host tool plugins, their security (ADR-042)
│   └── llm-integration.md                 # LiteLLM multi-provider abstraction, tool loops & failure handling
├── mcp/
│   ├── overview-and-protocol.md           # Stdio MCP host/client architecture & persistent sessions
│   ├── bundled-servers.md                 # Filesystem, Memory, Git, Sandbox, Sequential Thinking & AnythingLLM search (kb)
│   ├── runtime-isolation.md               # Per-workspace runtime pool, concurrent sessions & process budget
│   ├── tool-security.md                   # Allow / ask / deny per action, approval cards, hard protections & outside content
│   └── error-handling-resilience.md       # Tool failure handling, Stderr streaming tee & auto-reconnect
├── orchestration/
│   ├── engine-lifecycle.md                # 3-phase execution: Planning, Debate Loop & Synthesis
│   ├── debate-strategies.md               # Sequential, Adversarial, Orchestrator-Led & Parallel Dispatch
│   ├── completion-mode.md                 # Diagnostic completion mode (until_verified): fixed ACs, S2/S1 gate & circuit breaker (v2.5)
│   ├── session-handoff.md                 # Continuing a debate in a fresh context; forking at a turn (v1.5)
│   ├── workspace-checkpoints.md           # Turn snapshots of the workspace, revert, fork export (v1.5)
│   ├── turn-recovery.md                   # Interrupted turns: turn records, detection, continue / replay / finish / discard, tool-step drafts
│   ├── plan-approval.md                   # Human approval between the plan and the debate: editable tasks, revision, parked turns
│   ├── speech-revisions.md                # Retrying one finished speech with versions; inline comments to one agent (ADR-036)
│   ├── context-memory.md                  # Pinned user record, decision ledger, summaries; convergence & early end (v1.5)
│   └── artifact-generation.md             # Markdown reports, Mermaid diagrams & diagram self-repair
├── ui/
│   ├── nicegui-fastapi.md                 # NiceGUI + FastAPI reactive SPA architecture, routes & themes
│   ├── components.md                      # Sidebar, Roster Control, Appearance Editor, Chat Feed, Artifact Viewer, Personas UI, side windows & 3D stage
│   ├── beginner-pages.md                  # /trial/easy for non-engineers: think → act → observe, building an agent by interview
│   └── mobile.md                          # /mobile for phones: conversation list, live feed, artifacts; Tailscale, proxy guard
└── operations/
    ├── getting-started.md                 # Local installation, setup scripts, execution & testing
    ├── airgap-packaging.md                # Offline packaging bundle, portable runtimes & wheel installation
    ├── diagnostics.md                     # Event-loop stall stacks & browser disconnect reports ("Connection lost")
    ├── headless-api.md                    # REST /api/sessions, MADO as an MCP server (/mcp), Bearer token (v1.5 → v2.5)
    ├── workflow-packs.md                  # Declarative Workflow Packs (workflow_packs/, /packs, preflight install, ADR-071)
    └── bench.md                           # MADO Bench: comparing strategies on one request (v1.5)
```

---

## 📌 Quick Topic Navigator

| Topic Area | Documentation Link | Key Subjects Covered |
| :--- | :--- | :--- |
| **Architecture** | [Overview](file:///d:/MultiAgentDebateOrchestration/wiki/architecture/overview.md)<br>[Module Boundaries](file:///d:/MultiAgentDebateOrchestration/wiki/architecture/module-boundaries.md)<br>[Database Schema](file:///d:/MultiAgentDebateOrchestration/wiki/architecture/database-schema.md) | FastAPI, NiceGUI, LiteLLM, Async SQLAlchemy, SQLite, Stdio MCP, StateGraph-inspired debate loops |
| **Configuration** | [conf.json Reference](file:///d:/MultiAgentDebateOrchestration/wiki/configuration/conf-json-reference.md)<br>[Environment Variables](file:///d:/MultiAgentDebateOrchestration/wiki/configuration/environment-variables.md) | JSON parsing, `//` comment keys, global `llm` inheritance, per-agent overrides, `${VAR:-default}` substitution |
| **Agents & Personas** | [Agent Pool & Roles](file:///d:/MultiAgentDebateOrchestration/wiki/agents/agent-pool-and-roles.md)<br>[Roster Editing](file:///d:/MultiAgentDebateOrchestration/wiki/agents/roster-editing.md)<br>[Session Personas](file:///d:/MultiAgentDebateOrchestration/wiki/agents/session-personas.md)<br>[Skills](file:///d:/MultiAgentDebateOrchestration/wiki/agents/skills.md)<br>[Multimodal Input](file:///d:/MultiAgentDebateOrchestration/wiki/agents/multimodal-input.md)<br>[Ask the User](file:///d:/MultiAgentDebateOrchestration/wiki/agents/ask-user.md)<br>[Project Instructions](file:///d:/MultiAgentDebateOrchestration/wiki/agents/project-instructions.md)<br>[LLM Integration](file:///d:/MultiAgentDebateOrchestration/wiki/agents/llm-integration.md) | Master Orchestrator, System Architect, Senior Coder, Security Critic, adding/removing agents from the UI, `debate_priority` / `debate_stance`, card colour and uploaded icons, session freeze and config snapshot, skills loaded on demand with `allowed_skills` and live on/off |
| **MCP Tool Protocol** | [Overview & Protocol](file:///d:/MultiAgentDebateOrchestration/wiki/mcp/overview-and-protocol.md)<br>[Bundled Servers](file:///d:/MultiAgentDebateOrchestration/wiki/mcp/bundled-servers.md)<br>[Runtime Isolation](file:///d:/MultiAgentDebateOrchestration/wiki/mcp/runtime-isolation.md)<br>[Tool Security](file:///d:/MultiAgentDebateOrchestration/wiki/mcp/tool-security.md)<br>[Resilience & Errors](file:///d:/MultiAgentDebateOrchestration/wiki/mcp/error-handling-resilience.md) | Stdio client lifecycle, long-lived server processes, tool dispatch, `isError: true` feedback, stderr tee, per-workspace runtime pool and concurrent sessions, allow/ask/deny rules, approval cards, hard protections, AnythingLLM document search (`kb`) |
| **Orchestration** | [Engine Lifecycle](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/engine-lifecycle.md)<br>[Debate Strategies](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/debate-strategies.md)<br>[Completion Mode](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/completion-mode.md)<br>[Session Handoff & Forks](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/session-handoff.md)<br>[Workspace Checkpoints](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/workspace-checkpoints.md)<br>[Interrupted Turns](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/turn-recovery.md)<br>[Plan Approval](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/plan-approval.md)<br>[Conversation Memory](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/context-memory.md)<br>[Artifact Synthesis](file:///d:/MultiAgentDebateOrchestration/wiki/orchestration/artifact-generation.md) | Round-based debate, diagnostic completion mode (`until_verified`) with pinned ACs and stagnation circuit breaker, speaker order from agent fields, speaking-order preview, orchestrator-led turn assignment, consensus criteria, continuing a session with its knowledge graph, resuming a turn cut by a restart (down to the last finished tool), pinned user record / decision ledger / summaries, multi-artifact parsing and Mermaid self-repair |
| **User Interface** | [NiceGUI & FastAPI](file:///d:/MultiAgentDebateOrchestration/wiki/ui/nicegui-fastapi.md)<br>[UI Components](file:///d:/MultiAgentDebateOrchestration/wiki/ui/components.md)<br>[Beginner Pages](file:///d:/MultiAgentDebateOrchestration/wiki/ui/beginner-pages.md)<br>[Phone Pages](file:///d:/MultiAgentDebateOrchestration/wiki/ui/mobile.md) | Single Uvicorn process, Quasar dark mode, real-time WebSocket updates, folding tool call logs, per-agent card colour and icon, a welcome page for non-engineers, live think → act → observe steps, building an agent by interview into `conf.json`, following debates from a phone |
| **Operations** | [Getting Started](file:///d:/MultiAgentDebateOrchestration/wiki/operations/getting-started.md)<br>[Air-gap Packaging](file:///d:/MultiAgentDebateOrchestration/wiki/operations/airgap-packaging.md)<br>[Diagnostics](file:///d:/MultiAgentDebateOrchestration/wiki/operations/diagnostics.md)<br>[Headless API & MCP Server](file:///d:/MultiAgentDebateOrchestration/wiki/operations/headless-api.md)<br>[Workflow Packs](file:///d:/MultiAgentDebateOrchestration/wiki/operations/workflow-packs.md)<br>[Bench](file:///d:/MultiAgentDebateOrchestration/wiki/operations/bench.md) | `setup_mcp.py`, `package_offline.py`, `package_source.py` incremental updates, zero-dependency air-gapped bundles, version pinning, declarative Workflow Packs |
| **Release History** | [Release Notes](file:///d:/MultiAgentDebateOrchestration/wiki/release-notes.md) | What changed in each version, why, and which topic page covers it |

---

## 🧭 System Overview at a Glance

The MADO: Multi-Agent Debate & Orchestration Platform is a full-stack Python application designed for autonomous multi-agent collaboration, peer review, and artifact synthesis using the Model Context Protocol (MCP).

```mermaid
graph TD
    User([Web User / Browser]) <-->|WebSocket / HTTP| UI[NiceGUI + FastAPI Reactive UI]
    UI <--> Engine[OrchestratorEngine]
    Engine <--> DB[(SQLite Database / aiosqlite)]
    Engine <--> Pool[AgentPool]
    
    Pool --> Orch[Master Orchestrator]
    Pool --> Arch[System Architect]
    Pool --> Coder[Senior Python Engineer]
    Pool --> Critic[Security & Quality Critic]
    
    Orch <--> LLM[LiteLLM Provider Layer]
    Arch <--> LLM
    Coder <--> LLM
    Critic <--> LLM
    
    Orch <--> MCP[MCPManager]
    Coder <--> MCP
    Critic <--> MCP
    Arch <--> MCP
    
    MCP <--> FS[Filesystem MCP Server]
    MCP <--> Mem[Memory Graph MCP Server]
    MCP <--> Git[Git Versioning MCP Server]
    MCP <--> Box[AirgappedPySandbox Server]
```

### Core Value Propositions
1. **Dynamic Configuration-Driven Profiling**: All agents, endpoints, credentials, models, MCP bindings, debate placement, and card appearance are defined in [conf.json](file:///d:/MultiAgentDebateOrchestration/conf.json) without touching source code — and can be edited from the roster panel without restarting the app.
2. **Self-Contained Sessions**: Personas and prompts can be customized per debate session. At the first user message the full `AgentConfig` of every agent — persona, model, endpoint, credentials, tool permissions, debate placement, card colour and icon — is snapshot into the database and locked. Afterwards the conversation no longer reads `conf.json`: agents can be deleted or re-pointed globally and that conversation keeps running exactly as it started.
3. **Robust Tool Calling via MCP**: Agents can inspect real files, maintain persistent knowledge graphs across token truncations, commit diffs to a Git repository, and execute Python code in an isolated IPython kernel sandbox.
4. **Air-Gap First Design**: The platform bundles offline runtimes (Node.js, CPython), reference MCP servers, and pinned wheels for zero-internet intranet deployment.
5. **Failures Stay Local**: A tool error is an observation the agent reads and corrects — it does not end a turn, a debate, or the process. An agent that cannot be reached is recorded as unreachable rather than simulated. A diagram that does not parse is sent back to its author before it becomes an artifact. See [Release Notes v0.5.0](file:///d:/MultiAgentDebateOrchestration/wiki/release-notes.md).
