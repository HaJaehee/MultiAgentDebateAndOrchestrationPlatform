# Phone Pages (`/mobile`) and Reaching MADO from a Phone (v2.3, ADR-068)

MADO runs on one PC. These pages let a phone browser follow that PC's debates: the conversation list,
the live feed and the artifacts. They are read-only for now — plan approval, tool approval, answering an
agent's question and sending the next request still happen on the PC.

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
- The middleware writes `scope["state"]["mado_via_proxy"] = True`. `client_is_local(client)` reads it, and
  every "only at the server PC" check uses it instead of `is_loopback(client.ip)`: the token key button
  and its handlers, "always allow" in tool approvals (expert and easy pages), and
  `disconnect_remote_clients()` after a token change.
- Failed logins through a proxy all count against `127.0.0.1`, so five wrong tokens lock every proxied
  client for 15 minutes (loopback without proxy headers is unaffected).
- A proxy configured to add none of these headers cannot be told apart. The rule stays: do not put MADO
  behind a proxy. The guard is there so a mistakenly enabled Funnel does not become a token-free server.

## 3. Pages ([app/ui/mobile/page.py](file:///d:/MultiAgentDebateOrchestration/app/ui/mobile/page.py))

**`/mobile` — conversation list.** The 50 most recent conversations (`headless.list_sessions`): title,
strategy, time (`14:05` today, `12-03 14:05` otherwise), a spinner while running and a `응답 대기` badge
when a person's answer is awaited. Every waiting conversation also gets an amber strip at the top, and the
tab title becomes `(N) 승인 대기 — MADO`. The list is read again every 3 s and redrawn only when
something changed.

**`/mobile/{session_id}` — one conversation.** A top bar (back, title, desktop page, logout on remote
screens), a status line (speaker, round), the waiting strip, and a bottom tab bar:

- **토론**: the same speech cards as the PC feed (`CardTimeline`, finished speeches collapsed to three
  lines, tool calls folded), streaming live through `RunBinding`. Only the last **2 turns** are drawn
  (`recent_turns`); `이전 턴 N개 더 보기` adds 3 more and shows the top without pulling back to the bottom.
- **결과 N**: the session's artifacts in the regular `ArtifactViewer` (tabs, copy, download, Mermaid).

The tabs toggle visibility instead of using Quasar tab panels, so the feed keeps its scroll position.
A 1 s timer picks up a turn started on the PC and updates the waiting strip; `RUN_FINISHED` reloads
the feed and artifacts. Loading, reattaching and the status line come from the same skeleton as the focus
and changes windows (`LiveSessionWindow` in [app/ui/side_window.py](file:///d:/MultiAgentDebateOrchestration/app/ui/side_window.py),
[components.md §1.8](components.md)).

**Why a separate page.** The expert page assumes width (drawer, 58/42 splitter, 64rem dialogs) and most of
it is configuration nobody does on a phone. Comparable tools keep mobile to watching and answering.

**Phone constraints.**

- Height is `100dvh`, so the bottom bar stays above a collapsing address bar; NiceGUI's default content
  padding is removed.
- A sleeping phone drops the websocket; after `reconnect_timeout` the page is rebuilt from scratch. That is
  why only recent turns are drawn.
- No push notifications or "install as app": both need a secure context (HTTPS), which a Tailscale `http://`
  address is not. Copy buttons still work through the `execCommand` fallback in `clipboard.py`.

## 4. Links from the expert page

- The header has a `모바일 화면` button left of `쉬운 화면`, at every width (`build_header` in
  `app/ui/expert/chrome.py`), to preview the page or read its address before opening it on a phone.
- On a screen narrower than 768 px a floating `휴대폰 화면으로` button also appears (`.mado-mobile-hint` in
  `theme.py`, CSS only), since the header is hard to reach there. Neither redirects — some people use the
  expert page in a narrow window on purpose.

## 5. Tests

`tests/test_access_token.py` (proxy headers, tunnel host name, login through a proxy and the state mark,
`client_is_local`, the screens' use of it), `tests/test_mobile_view.py` (turn trimming, labels, times,
URLs), `tests/test_layering.py` (`app.ui.mobile` is expert UI). Checked in the built-in browser at 375×812
against a scratch server with a scripted LLM: list, feed, results tab, "더 보기", the waiting strip and
tab title while a plan awaited approval, the strip clearing when the plan was approved from a desktop tab,
live cards and the result count after the turn, the hint shown only below 768 px, and `curl` with
`X-Forwarded-For` / `Tailscale-User-Login` against loopback redirected to `/login`.
