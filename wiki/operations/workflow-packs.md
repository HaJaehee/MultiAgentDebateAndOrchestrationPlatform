# Workflow Packs (`workflow_packs/`, `/packs`, ADR-071)

A **Workflow Pack** packages a complete domain workflow — agent presets, skills, execution graphs, MCP
server templates, tighten-only tool security rules, environment variable requirements, session defaults,
and starter prompts — into one declarative directory (or `.zip` archive) under `workflow_packs/<pack_id>/`.

It generalizes the v2.5 MADO × CREX pattern so teams and air-gapped sites can inspect, preflight,
install, launch, and share multi-agent workflows without hand-editing `conf.json` across six locations.

---

## 1. Design invariants

- **Declarative-only**: JSON and Markdown only (no host-side Python execution, unlike `plugins/` in ADR-042).
- **Tighten-only security**: `tool_security` inside `pack.json` only accepts `deny`, `ask`, and
  `untrusted_sources`. Any `allow` key is rejected by both `PackToolSecurity` (`extra="forbid"`) and
  `apply_pack_to_conf_file`. When appending `deny` rules to a `conf.json` that did not previously list
  `deny`, `DEFAULT_TOOL_DENY_RULES` is preserved first.
- **Copy-on-Install + install receipts**: Installing copies new skills into `skills/`, new graphs into
  `data/graphs/`, and applies agents, MCP servers, and security rules to `conf.json` in a single atomic
  transaction (`app/config/editors/pack_tx.py`) validated against `RootConfig`. A receipt in
  `data/packs/installed.json` records added keys and SHA-256 digests so uninstall preserves user-modified
  files and items shared with other installed packs.
- **No secret leakage**: Environment variable checks report only variable names and `present: bool`
  (ADR-060/061).
- **Server-PC-only mutations**: Installing, uninstalling, and `.zip` importing are restricted to direct
  loopback (`client_is_local` / `request_is_local`, ADR-068) while no debate turn is running.
- **Zero engine changes**: `OrchestratorEngine` and `DebateRunner` remain pack-agnostic.

---

## 2. Directory layout & `pack.json` (schema v1)

```text
workflow_packs/
└── <pack_id>/                # ^[a-z0-9][a-z0-9-]{0,63}$ (must match pack.json id)
    ├── pack.json             # Manifest (schema_version: 1)
    ├── README.md             # Optional Markdown shown in /packs detail dialog
    ├── agents.json           # Optional, same format as agent_library/*.json
    ├── skills/<name>/        # Optional, standard SKILL.md folders
    └── graphs/<id>.json      # Optional, standard GraphSpec v1 JSON
```

Modules:
- [app/services/pack_schema.py](file:///d:/MultiAgentDebateOrchestration/app/services/pack_schema.py):
  `PackManifest`, `scan_packs()` (fault-isolated into `PackIssue`), and `validate_pack_zip()` (size caps,
  Zip Slip blocking, manifest + skill check).
- [app/config/editors/pack_tx.py](file:///d:/MultiAgentDebateOrchestration/app/config/editors/pack_tx.py):
  `apply_pack_to_conf_file()` and `remove_pack_from_conf_file()` — single `_editing()` transaction preserving
  `${VAR}` and `//` comments.
- [app/services/pack_service.py](file:///d:/MultiAgentDebateOrchestration/app/services/pack_service.py):
  `preflight_pack()`, `install_pack()` (with asset rollback on `conf.json` validation failure and
  `conflict_policy="reuse"|"rename"` with automatic graph node agent remapping), `uninstall_pack()`,
  `import_pack_zip()`, `resolve_pack_session_defaults()`, and `launch_pack_session()`.
- [app/ui/packs_page.py](file:///d:/MultiAgentDebateOrchestration/app/ui/packs_page.py):
  `/packs` catalog, Preflight diff dialog, `.zip` upload dialog, and one-click Launch dialog with
  `{{var}}` starter prompt substitution.

---

## 3. Built-in reference packs

| Pack ID | Dependencies | Contents |
| :--- | :--- | :--- |
| `spec-code-review` | `CREX_HOME`, `CREX_CONFIG` (optional `CREX_PYTHON_BIN`) | `spec_analyst` + `crex_reviewer`, `spec-code-review` skill, `spec-code-review` execution graph, `crex` MCP template, `deny: mcp(crex/set_workspace)` |
| `verified-bugfix` | None (built-in `filesystem`, `sandbox`, `git`) | `diagnostician` agent preset (reused if already present), `sequential_debate` + `round_mode="until_verified"` (`safety_max_rounds=8`), bug-repro starter prompt |

Both `package_source.py` and `package_offline.py` bundle `workflow_packs/`.

---

## 4. REST API & MCP

| Interface | Behaviour |
| :--- | :--- |
| `GET /api/packs` | List packs with install state, counts, missing required env names, and starter prompts |
| `GET /api/packs/{pack_id}` | Full Preflight report (env status, agent/skill/graph/MCP/security diffs) |
| `POST /api/packs/{pack_id}/install` | Local loopback + idle only (`403` remote/proxied, `409` running). Body: `conflict_policy`, `enable_mcp` |
| `POST /api/packs/{pack_id}/uninstall` | Local loopback + idle only. Removes unshared/unmodified items per receipt |
| `POST /api/packs/{pack_id}/launch` | Creates a session from the installed pack's `session_preset` (`409` if not installed) and optionally starts a turn when `prompt` is given |
| MCP `list_packs()` | Lists packs, states, and starter prompts |
| MCP `start_debate(..., pack_id=...)` | Applies the installed pack's session defaults before explicit overrides |

---

## 5. Tests

`tests/test_workflow_packs.py`: built-in pack validation, `tool_security.allow` & reserved-name rejection,
broken-pack fault isolation, env-value non-leakage, `preflight` → `install` → `rename` graph remapping →
rollback on `conf.json` failure → safe `uninstall` preserving modified files, Zip Slip & broken-overwrite
protection, REST `403`/`409`/`200`/`201`, and MCP `list_packs` + `start_debate(pack_id=...)`.

---

## 6. Relationship to Debate Presets (ADR-072)

While a **Workflow Pack** (`workflow_packs/`, `/packs`) is an **additive distribution bundle** for
installing external MCP servers, skills, graphs, and agents into a machine, a **Debate Preset**
(`data/presets/<id>.json`, accessed from the roster header's `프리셋` dialog) is an **everyday
profile switcher** that captures and restores the active roster (agent order, stance, tools, skills,
modalities, per-agent tool security, session tool grants/denials, and debate strategy) in one click.

- **Secret-free & non-destructive**: `app/services/preset_schema.py` strips all credentials/endpoints
  and forbids `tool_security.allow`; `app/config/editors/preset_tx.py` never deletes existing agents
  (`overlay` unchecks unlisted agents, `exclusive` sets `enabled: false`), preserves existing API keys
  and `DEFAULT_TOOL_DENY_RULES`, and snapshots pre-load state to `data/presets/_last_before_load.json`
  for one-click undo (`restore_last_backup`).
- **Locked-session capture**: `capture_preset_from_session` can extract a preset directly from a
  started (frozen) conversation's `session_agents.config_snapshot`.
- **Promotion to Workflow Pack**: `export_preset_as_pack_zip` (`POST /api/presets/{id}/export-pack` or
  the dialog's export icon) packages a tuned preset together with its referenced `skills/` and
  `data/graphs/` into a validated ADR-071 `.zip` ready to import on `/packs`.
- **Tests**: `tests/test_debate_presets.py` covers secret stripping, `allow` refusal, `overlay`/
  `exclusive`/prompt-preservation toggling, 1-click backup restore, locked-session extraction,
  preset → pack `.zip` round-trip import, REST `/api/presets/...` (`403` remote), and MCP `list_presets`.
