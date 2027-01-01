# Phone Pages (`/mobile`) and Reaching MADO from a Phone (v2.3 → v2.5, ADR-068 · ADR-070)

MADO runs on one PC. These pages let a phone browser follow that PC's debates, answer pending approvals,
agent questions, and budget/context limit bars remotely, stop or interject into a running debate, and send
follow-up requests to an existing conversation. Server-PC-only administration (`conf.json` writes such as
`항상 허용/거부`, token rotation, creating new conversations, roster/model/workspace editing) remains
restricted to the PC screen under ADR-068.

---

## 1. Getting there

| Way | Verdict | Why |
| :--- | :--- | :--- |
| Same Wi-Fi: `http://<PC LAN address>:8000/mobile` with `APP_HOST=0.0.0.0` | Works | A remote address, so the owner token login applies ([UI Components §1.3.6](components.md#136-remote-access-token-v082)). |
| **Tailscale, connecting directly**: `http://100.x.y.z:8000/mobile` | Recommended away from home | No code involved. The phone appears as a remote address and logs in with the token. WireGuard encrypts the link, so the "no HTTPS" decision still holds, and nothing is published to the internet. The Personal plan is free for personal, non-commercial use. |
| SSH tunnel | Works | Arrives as loopback (no token), by design. Awkward on a phone. |
| Tailscale Serve / Funnel, cloudflared, ngrok, nginx on the same PC | **Do not use** | They connect to `127.0.0.1`, so everyone behind them would look like the owner at the PC. See §2. |

Air-gapped sites: same network only.

## 2. Proxy guard ([app/common/security.py](file:///d:/MultiAgentDebateOrchestration/app/common/security.py))

A loopback request that carries any of `Forwarded`, `X-Forwarded-For`, `X-Forwarded-Host`,
`X-Forwarded-Proto`, `X-Real-IP`, `Via`, `CF-Connecting-IP`, `True-Client-IP` or `Tailscale-User-Login`
(`PROXY_HEADERS`) is treated as **remote**: it needs the token, like any other remote client. Only the
presence of the header is checked, never its value — `X-Forwarded-For` is still not trusted as an address.

- The DNS-rebinding Host check runs only for plain loopback, so a tunnel's own host name
  (`mypc.tailXXXX.ts.net`) gets the login page instead of a 403.
- The middleware writes `scope["state"]["mado_via_proxy"] = True`. `request_is_local(request)` and
  `client_is_local(client)` read it (plus `PROXY_HEADERS` directly), and every "only at the server PC"
  check uses it instead of `is_loopback(client.ip)`: the token key button and its handlers, "always allow"
  in tool approvals (expert, easy, mobile pages, and `POST /api/sessions/{id}/waiting/{request_id}`), and
  `disconnect_remote_clients()` after a token change.
- Failed logins through a proxy all count against `127.0.0.1`, so five wrong tokens lock every proxied
  client for 15 minutes (loopback without proxy headers is unaffected).
- A proxy configured to add none of these headers cannot be told apart. The rule stays: do not put MADO
  behind a proxy. The guard is there so a mistakenly enabled Funnel does not become a token-free server.

## 3. Pages ([app/ui/mobile/page.py](file:///d:/MultiAgentDebateOrchestration/app/ui/mobile/page.py), [app/ui/mobile/actions.py](file:///d:/MultiAgentDebateOrchestration/app/ui/mobile/actions.py))

**`/mobile` — conversation list.** The 50 most recent conversations (`headless.list_sessions`): title,
strategy, time (`14:05` today, `12-03 14:05` otherwise), a spinner while running and a `응답 대기` badge
when a person's answer is awaited. Every waiting conversation also gets an amber strip at the top that
deep-links directly to `/mobile/{session_id}?tab=action`, and the tab title becomes `(N) 승인 대기 — MADO`.
The list is read again every 3 s and redrawn only when something changed.

**`/mobile/{session_id}` — interactive conversation.** A top bar (back, title, `정지` button while running,
desktop page, logout on remote screens), a status line (speaker, round), a clickable waiting strip that
jumps straight to the `응답` tab, a bottom composer bar on the `토론` tab, and a 3-tab bottom bar:

- **토론**: the same speech cards as the PC feed (`CardTimeline`, finished speeches collapsed to three
  lines, tool calls folded), streaming live through `RunBinding`. Only the last **2 turns** are drawn
  (`recent_turns`); `이전 턴 N개 더 보기` adds 3 more and shows the top without pulling back to the bottom.
  The bottom composer sends a live **interjection** while a turn is running and starts an attended
  **follow-up turn** (inheriting the session's `workspace_dir` from `SessionHeader`) when idle.
- **응답 N** (`MobileActions` in [app/ui/mobile/actions.py](file:///d:/MultiAgentDebateOrchestration/app/ui/mobile/actions.py)):
  reuses the desktop `ApprovalCards`, `PlanApprovalCard`, and `DecisionBar` without the desktop 40–45 vh
  cap, synced from the canonical `TurnRun` snapshot on load/reconnect and updated live via events plus a
  1 s countdown timer.
  - **Tool approvals**: on remote screens (`client_is_local(client) == False`), `항상 허용/거부` is hidden
    and answers are recorded with `approver="remote"` (1-time / session-scoped rules only).
  - **Plan approval**: supports Approve, Revise (with inline task edits and comments), and **Abort** behind
    an explicit confirmation dialog (`토론을 긴급 종료하시겠습니까?`) to prevent accidental taps on a phone.
  - **Agent questions & limit bars**: supports `ask__ask_user` option chips / free-text reply / skip, and
    tool-budget / context-window extension or wrap-up.
  - **Deep link**: opening `/mobile/{session_id}?tab=action` (from `/mobile` or an outbound webhook's
    `mobile_url`) lands directly on the `응답` tab.
- **결과 N**: the session's artifacts in the regular `ArtifactViewer` (tabs, copy, download, Mermaid).

The tabs toggle visibility instead of using Quasar tab panels, so the feed keeps its scroll position.
A 1 s timer picks up a turn started on the PC and updates the waiting strip and countdowns; `RUN_FINISHED`
clears pending cards and reloads the feed and artifacts. Loading, reattaching and the status line come from
the same skeleton as the focus and changes windows (`LiveSessionWindow` in
[app/ui/side_window.py](file:///d:/MultiAgentDebateOrchestration/app/ui/side_window.py),
[components.md §1.8](components.md)).

**Security boundary (PC-only vs Mobile).**

| Capability | Mobile (`/mobile/{id}`) | Server PC (`/`) |
| :--- | :---: | :---: |
| Tool approval (1-time / this session) | ✅ (`approver="remote"`) | ✅ |
| Tool approval (`항상 허용/거부` → `conf.json`) | ❌ Hidden & blocked | ✅ |
| Plan approval (Approve / Revise / Abort with confirm) | ✅ | ✅ |
| Agent question (`ask__ask_user`) & limit extension | ✅ | ✅ |
| Stop running turn & live interjection | ✅ | ✅ |
| Follow-up turn in existing conversation | ✅ | ✅ |
| New conversation / roster / model / workspace / token | ❌ | ✅ |

**Phone constraints.**

- Height is `100dvh`, so the bottom bar and composer stay above a collapsing address bar; NiceGUI's default
  content padding is removed, and inputs use `font-size: 16px` to prevent iOS Safari auto-zoom.
- A sleeping phone drops the websocket; after `reconnect_timeout` the page is rebuilt from scratch and
  restores both recent turns and any pending approval cards from the canonical `TurnRun` snapshot.
- No push notifications or "install as app": both need a secure context (HTTPS), which a Tailscale `http://`
  address is not. For external alerts with a one-tap deep link, pair with opt-in webhooks
  ([Headless API §3](../operations/headless-api.md#3-outbound-webhooks-confjson-webhooks)). Copy buttons
  still work through the `execCommand` fallback in `clipboard.py`.

## 4. Links from the expert page

- The header has a `모바일 화면` button left of `쉬운 화면`, at every width (`build_header` in
  `app/ui/expert/chrome.py`), to preview the page or read its address before opening it on a phone.
- On a screen narrower than 768 px a floating `휴대폰 화면으로` button also appears (`.mado-mobile-hint` in
  `theme.py`, CSS only), since the header is hard to reach there. Neither redirects — some people use the
  expert page in a narrow window on purpose.

## 5. Tests

`tests/test_access_token.py` (proxy headers, tunnel host name, login through a proxy and the state mark,
`client_is_local`, the screens' use of it), `tests/test_mobile_view.py` (turn trimming, labels, times,
URLs, `MobileActions` snapshot/event handling, remote `approver="remote"` enforcement, abort confirmation
flow, `MobileSessionPage` `?tab=action` deep link, stop, interject, and follow-up turn start),
`tests/test_layering.py` (`app.ui.mobile` is expert UI).
