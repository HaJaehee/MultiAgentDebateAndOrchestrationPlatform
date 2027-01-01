# Headless API & MADO as an MCP Server (v1.5 → v2.5, ADR-070)

A debate used to start only from a page (or, for MADOWarGame, by importing the engine). v1.5 added two
doors that need no browser, so scripts, CI jobs and other agents (Claude Code, an IDE) can hand MADO a
question and read back the conclusion. v2.5 extends both doors with saved execution graphs (`graph_debate` /
`adaptive_graph`), per-turn skills and workspace attachments, live interjection, remote waiting-card
inspection/resolution, and opt-in outbound webhooks. Both are thin layers over
[app/services/headless.py](file:///d:/MultiAgentDebateOrchestration/app/services/headless.py) and
[app/services/webhook.py](file:///d:/MultiAgentDebateOrchestration/app/services/webhook.py).

---

## 1. REST — `/api/sessions/...` & `/api/graphs/...`

| Method & path | What it does |
| :--- | :--- |
| `GET /api/graphs` | Saved execution graphs: `id`, `name`, `agents`, `node_count`, `valid`, `problems` |
| `GET /api/graphs/{graph_id}` | Graph summary plus node list (`id`, `type`, `agent`). `404` if missing |
| `GET /api/packs` | Workflow Pack catalog with install state, missing required env names, and starter prompts ([Workflow Packs](workflow-packs.md), ADR-071) |
| `GET /api/packs/{pack_id}` | Full Preflight diff for a Workflow Pack (`404` if missing) |
| `POST /api/packs/{pack_id}/install` | Install pack into `conf.json` / `skills/` / `data/graphs/`. **Local loopback + idle only** (`403` remote/proxied, `409` running) |
| `POST /api/packs/{pack_id}/uninstall` | Safely remove unshared, unmodified pack items per receipt. **Local loopback + idle only** |
| `POST /api/packs/{pack_id}/launch` | Create a session from an installed pack's `session_preset` (`201`, `409` if not installed) and optionally start a turn when `prompt` is set |
| `GET /api/presets` | Saved Debate Presets (`data/presets/`), parse issues, and whether a pre-load backup exists ([ADR-072](../../lectures/05-adr/ADR-072-debate-presets.md)) |
| `GET /api/presets/{preset_id}` | Preview diff for applying a preset (`?pool_mode=overlay\|exclusive`) |
| `POST /api/presets` | Capture a secret-free preset from current `conf.json` or a specified `session_id` (including locked sessions). **Local loopback only (`403` remote)** |
| `POST /api/presets/{preset_id}/apply` | Switch `conf.json` roster in one transaction (with automatic pre-load backup) and update an unlocked session or create a new session. **Local loopback + idle only** |
| `POST /api/presets/restore-backup` | Restore `conf.json` to the snapshot captured before the last preset load. **Local loopback + idle only** |
| `POST /api/presets/{preset_id}/export-pack` | Export a preset + referenced skills & graph as an ADR-071 Workflow Pack `.zip`. **Local loopback only** |
| `DELETE /api/presets/{preset_id}` | Delete a saved preset file. **Local loopback only** |
| `GET /api/sessions?limit=50` | Recent conversations: id, title, strategy, agents, `running` |
| `POST /api/sessions` | Create a conversation. Body: `title`, `strategy`, `graph_id` (required for `graph_debate`, optional baseline for `adaptive_graph`), `max_rounds` (1–10), `round_mode` (`"fixed"` \| `"until_verified"`, default `"fixed"`), `safety_max_rounds` (3–30, default 10), `parallel_limit` (1–10, default 3), `tool_mode` (`""` \| `"read_only"` \| `"default"` \| `"review"` \| `"auto"`), `agents` (keys; empty = graph agents for `graph_debate`, otherwise every enabled agent), `custom_instructions`, `workspace_dir`, `converge_early`, `token_budget`, `sub_debates`, `sub_debate_rounds` (1–5). `201` |
| `POST /api/sessions/{id}/turns` | Start a turn: `{"prompt": "...", "attended": false, "skill_designations": {"architect": ["..."]}, "attachments": ["rel/path.md"], "webhook_url": "https://..."}`. `202`; `409` if one is running |
| `POST /api/sessions/{id}/interject` | Queue a live user interjection on a running turn: `{"text": "...", "skill_designations": ..., "attachments": ...}`. `200`; `409` if idle |
| `GET /api/sessions/{id}/waiting` | Current waiting cards awaiting a human response (`plan`, `tools`, `questions`, `decision`) |
| `POST /api/sessions/{id}/waiting/{request_id}` | Resolve a waiting card (`kind` auto-detected if omitted; supports tool approval, plan approval, user question, and budget/context decision). Remote callers (and proxied loopback) get `approver="remote"` and cannot register `*_always` rules (`400`, ADR-068). `404` if stale/missing; `409` if idle |
| `POST /api/sessions/{id}/stop` | Ask the running turn to stop and conclude with what it has |
| `GET /api/sessions/{id}/status` | Running: phase, status line, whether a person's answer is awaited (plan, tools, questions, or limits). Idle: last turn's status |
| `GET /api/sessions/{id}/result?wait=0` | Last turn: `conclusion`, `artifacts`, `decision_ledger`, `usage`, `ended_early`, `failed_agents`, `files_changed`, times. `wait` (≤ 600 s) waits for a running turn first |
| `GET /api/sessions/{id}/events` | Server-Sent Events: `snapshot` first (the same snapshot a page attaches with), then every engine event, then `run_finished`. Keep-alive comments every 15 s. With no running turn: one `idle` event |

Errors are `{"error": "..."}` with `400` (bad request: unknown strategy/agent/tool_mode/skill, missing or
invalid `graph_id`, attachment path outside the workspace, empty prompt, remote `*_always` attempt,
disallowed webhook host), `404` (no such conversation, graph, or waiting request) or `409` (already
running / idle when a running turn is required); a failed LLM endpoint is `502` and an unreadable
`conf.json` `500`. The status comes from the error's category
([Module Boundaries §5.4](file:///d:/MultiAgentDebateOrchestration/wiki/architecture/module-boundaries.md));
the MCP tools return the same sentence as `{"error": "...", "http_status": 404}`. The API accepts only
current strategy names — legacy aliases and the "unknown means default" fallback that stored conversations
rely on are not applied to new requests.

## 2. Unattended turns

A turn started from the API or MCP has, by default, **nobody to ask**: `TurnControl(attended=False)`.
`control.asks_human()` is the one place that decides, and every asking site uses it:

| Would normally ask | Unattended |
| :--- | :--- |
| Plan approval (ADR-028) | Skipped — the plan is used as written |
| Tool security verdict `ask` | Not run; the agent reads "nobody to ask" (`rule = unattended`) |
| Tool budget / context window limits | Wrap up without asking |
| `ask__ask_user` | Not offered ([Ask the user](../agents/ask-user.md)) |

Stop and interjections still work. Send `"attended": true` when a person will answer the cards from the
web page, the mobile view (`/mobile/{id}?tab=action`), or `POST /api/sessions/{id}/waiting/{request_id}`.

## 3. Outbound webhooks (`conf.json` `webhooks`)

To avoid polling in CI/CD or internal chat workflows, `POST /api/sessions/{id}/turns` accepts an optional
`webhook_url`. To protect closed networks and prevent SSRF, outbound webhooks are **disabled by default**:

```json
"webhooks": {
  "enabled": false,
  "allowed_hosts": ["hooks.corp.local", "*.internal.example"],
  "secret": "${MADO_WEBHOOK_SECRET:-}",
  "timeout_seconds": 10,
  "notify_waiting": true
}
```

- **Validation (`validate_webhook_url`)**: requires `webhooks.enabled: true`, `http`/`https` scheme, a host
  matching `allowed_hosts` (exact host, subdomain, or glob), and blocks link-local/metadata/unspecified/multicast
  IPs (e.g. `169.254.169.254`).
- **Delivery (`deliver_webhook`)**: asynchronous `POST` with `X-MADO-Event` (`waiting_for_human` or
  `turn_finished`) and optional `X-MADO-Signature-256: sha256=<hmac>` when `secret` is set. Retries 5xx /
  429 / transport errors with exponential backoff (1 s, 4 s, 16 s); 4xx errors do not retry; delivery
  failures never abort the debate.
- **Payloads**: `waiting_for_human` carries `session_id`, `turn_id`, `waiting_kind`, `request_id`,
  `summary`, and `mobile_url` (`/mobile/{id}?tab=action`). `turn_finished` carries `session_id`, `turn_id`,
  `status`, `error`, `conclusion` (capped at 4,000 chars with `conclusion_truncated`), `files_changed`,
  `ended_early`, and `mobile_url` (`/mobile/{id}`).

## 4. MCP server — `/mcp`

[app/services/mcp_server.py](file:///d:/MultiAgentDebateOrchestration/app/services/mcp_server.py) exposes MADO itself as a
streamable-HTTP MCP server (FastMCP, stateless) mounted at `/mcp`:

| Tool | Purpose |
| :--- | :--- |
| `list_agents` | Agent keys, names, roles, enabled |
| `list_debates` | Recent conversations |
| `list_graphs` | Saved execution graphs (`id`, `name`, `agents`, `valid`, `problems`) |
| `list_skills` | Enabled skills (`name`, `title`, `description`, `has_scripts`) |
| `list_packs` | Workflow Packs with install status, missing required env vars, and starter prompts |
| `list_presets` | Saved Debate Presets (`data/presets/`) with strategy, tool mode, and active agents |
| `start_debate(prompt, ..., pack_id)` | New conversation (or follow-up with `session_id`). Supports `pack_id` (applies installed pack defaults), `graph_id`, `tool_mode`, `parallel_limit`, `skill_designations`, `attachments`, `attended`, and `round_mode="until_verified"` |
| `interject_debate(session_id, text)` | Queue a live interjection on a running debate |
| `get_debate_status(session_id)` | As the REST status |
| `get_debate_result(session_id, wait_seconds)` | Waits up to 600 s, sending MCP progress notifications with the status line; returns `"status": "running"` if not done yet |
| `stop_debate(session_id)` | As the REST stop |

```bash
claude mcp add --transport http mado http://127.0.0.1:8000/mcp
```

The session manager runs inside the FastAPI lifespan. FastMCP allows `run()` once per manager, so the
route forwards to whichever manager the current lifespan created (tests and restarts start a new one).
DNS-rebinding checks are left to `AccessMiddleware`, which already validates `Host` and `Origin`.

## 5. Authentication

Loopback callers are the owner, as for the pages. Remote callers send the owner token
(`MADO_ACCESS_TOKEN`) as `Authorization: Bearer <token>`. It is accepted on `/api/*` and `/mcp` only —
pages still use the login cookie — and a wrong token counts toward the same lockout as a failed login
(`429` while locked). Trial visitors never reach these paths (`app/trial/gate.py`).

## 6. Tests

- `tests/test_headless_api.py`: create/start/result/status over ASGI, `/api/graphs` and `graph_debate`,
  `tool_mode`/`parallel_limit`, `skill_designations` and workspace-confined `attachments`, live `interject`,
  `waiting` snapshot and `POST .../waiting/{request_id}` (including remote and proxied `*_always` refusal),
  unattended turns with plan approval on, SSE stream, Bearer handling and lockout, and a real MCP client
  (`streamable_http_client`) plus `list_graphs`, `list_skills`, `interject_debate`.
- `tests/test_webhook.py`: URL allowlist and metadata-IP blocking, HMAC-SHA256 signing, 5xx retry vs 4xx
  no-retry, and `waiting_for_human` / `turn_finished` event delivery with `mobile_url`.
