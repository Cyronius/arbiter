# BOARD — the local API, its tokens, and the board

Canonical spec for the daemon's HTTP API, authentication, the principals and what each may do, the event feed, and the board's sign-in.

**Home repo:** arbiter
**Code:** `arbiter/server.py`, `arbiter/client.py`, `arbiter/pam.py`, `arbiter/tray.py`, `arbiter/static/`, `frontend/src/`, `arbiter/omarchy_plugin/open-board`, `arbiter/cli.py` (`status`, `open`, `serve`)
**Tests:** `tests/test_http_mcp.py`, `tests/test_contract.py` (`PrincipalTests`), `tests/test_features.py` (`PermissionTests`), `tests/test_core.py`, `tests/test_omarchy.py`, `tests/test_windows.py`
**Design record:** `docs/agent-integration-spec.md` §7
**Source:** `0b7f637` (server), `fb38074` (auth, session tokens, long-poll), `dd6823a` (PAM), `98651b8` (tray, Windows sign-in), `56ce904` (host tokens), `6d0a180` (`open --no-browser`)

Terms:
- **Operator token:** the token in `connection.json`. It can do everything. Hooks and CLI commands that run as the user use it.
- **Session token:** a token for one session and the job and hold sessions it registered.
- **Host token:** a token for one vendor's plugin (today only OpenCode).

## Network and authentication

### BOARD-LOOPBACK-ORIGIN: Loopback only, same-origin writes, no DNS rebinding
**Applies to:** arbiter
**Verification:** test

The daemon listens only on `127.0.0.1` (default port 7483). API requests need a bearer token or the board cookie. Host checks refuse other host names. Browser writes must come from the same origin.

**Acceptance criteria:** no token → 401. `Host: evil.example` → 403. A write with `Origin: https://evil.example` → 403, with `Origin: http://127.0.0.1:7483` → 200. The cookie `arbiter=<token>` is accepted.

### BOARD-LAUNCH-LINK: A one-time link signs in the browser
**Applies to:** arbiter
**Verification:** test

`arbiter open` (or the tray or the Omarchy icon) asks `POST /api/launch` for a link with a one-time secret. The first visit sets an HttpOnly, SameSite=Strict cookie and serves the board with a strict content security policy. The secret then stops working. An existing cookie keeps working and is not issued again. Only the operator token can ask for a link. `arbiter open --no-browser` prints the link only.

**Acceptance criteria:**
- `/` and `/?k=guess` without a cookie → 401. The link starts with `http://127.0.0.1:7483/?k=`. The first visit → 200 with `SameSite=Strict`, `HttpOnly`, `script-src 'self'`, and the root element. A second visit with the same secret → 401.
- A cookie visit → 200 with no `Set-Cookie`. `/app.js` → 200.
- A session token's `/api/launch` → 403.
- `open --no-browser` prints the link and opens nothing. `open` opens the link.
- On Windows, a launch link with `tab=settings` keeps the tab, and its cookie works for `/`.

### BOARD-PAM-SIGN-IN: Linux password sign-in
**Applies to:** arbiter
**Verification:** test

On Linux, the board offers a sign-in form for the account that runs Arbiter, checked through PAM. A sign-in needs a same-origin browser request. A failed attempt sets no cookie, and attempts are rate-limited.

**Acceptance criteria:** the page has `action="/login"`. A post without Origin → 403. A wrong password → 401 with no cookie. An immediate retry → 429, and PAM was called once. After the wait, a right password → 303 to `/` with the cookie.

## Principals

### BOARD-PRINCIPALS: Every action belongs to exactly one group
**Applies to:** arbiter
**Verification:** test

Each store action is internal (refused over HTTP for everyone), session-scoped, or operator-only. Host and child actions are subsets of session actions. Answers, controls, recovery, settings and conversation reads are never session or host actions.

**Acceptance criteria:** the union of the three groups equals the set of handlers, with no overlap. `approval_answer`, `control`, `recover`, `save_settings`, `save_answers`, `session_answers` and `conversation` are not in the session or host sets. `tick` over HTTP → 400.

### BOARD-SESSION-TOKEN: A session token acts only for its own session and children
**Applies to:** arbiter
**Verification:** test

A session token can report, reserve, release, checkpoint, message, acknowledge, finish, track, extend, requeue and raise approval requests for its own session and the job or hold sessions it registered. It cannot answer approvals, pause or resume, register agent sessions, attach, or read the event stream. A finished session's token is refused. The snapshot never contains tokens.

**Acceptance criteria:**
- Own report → 200. Another session's report → 403. `control` → 403. `register` without a parent → 403. `approval_answer` → 403, and the approval stays pending.
- Own inbox → 200, another inbox → 403. `/api/events` → 403. `/api/state` → 200.
- It may register a `job` child with itself as parent, not with another parent, and not a `claude` child. It may finish its own child, not another's. It cannot `attach`.
- A child registration over HTTP with the parent's token → 200 with that parent.
- After finish → 401. The snapshot has no `token`. Token lookup fails for a wrong or non-ASCII token.

### BOARD-HOST-TOKEN: A host token acts only for its vendor's attached sessions
**Applies to:** arbiter
**Verification:** test

A host token is kept in `host-token.<vendor>` in the state folder, readable only by the owner. It may attach that vendor's conversations and act as the sessions it attached. It cannot answer approvals or use operator controls. It survives restarts. `arbiter host-token opencode --rotate` replaces it. A token file with loose permissions is ignored and replaced.

**Acceptance criteria:**
- `host:opencode` may `hook` and `attach` OpenCode, not Claude. Each host action is allowed for its own attached session, and refused for a Claude session and a managed OpenCode session. `approval_answer`, `control`, `recover`, `save_answers`, `session_answers`, `finish`, `promote`, `register` → refused.
- Host vendors are `["opencode"]`. The file mode is `0600`. A second issue returns the same token. A rotation returns a new one. Mode `0644` → the file is not read, and a new token is issued.

## API

### BOARD-STATE-LONG-POLL: The state endpoint long-polls
**Applies to:** arbiter
**Verification:** test

`GET /api/state?wait=<cursor>&timeout=N` returns when a new event arrives, or after the timeout (at most 10 s).

**Acceptance criteria:** a report 0.2 s after the call → it returns in under 0.9 s with a larger cursor. With no event, it waits at least 0.9 s.

### BOARD-EVENTS: The event feed is paged and resumable
**Applies to:** arbiter
**Verification:** test

`GET /api/events?after=N` returns up to 200 events. `GET /events` is a server-sent event stream that honors `Last-Event-ID`. Both are operator-only.

**Acceptance criteria:** after 205 reports, the first page has 200 events and the next page has 6, with larger IDs. `after=oops` → 400. A stream with `Last-Event-ID: 2` → `text/event-stream`, includes `id: 3`, and does not include `id: 1`.

### BOARD-ERRORS: Errors are JSON, never a dropped connection
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** an unexpected error → 500 with `{"error": "internal error"}`. Malformed fields (a numeric `cwd`, non-list capabilities, a string `params`, a list as the action) → 400. An unknown path → 404.

### BOARD-SINGLE-DAEMON: A second `serve` prints the running daemon's address
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** with the lock held, `arbiter serve` prints the recorded URL (TCP or Unix socket) and never the token.

### BOARD-STATUS-CLI: `arbiter status` shows the board URL and the queue
**Applies to:** arbiter
**Verification:** test

`arbiter` with no command shows status and the board URL. Waiting reservations are listed in queue order.

**Acceptance criteria:** after two promotions, status shows `Board: http://127.0.0.1:8001/`, then `1. <second>`, `2. <first>`, `3. <urgent>`.

### BOARD-UNIX-SOCKET: Linux clients can use a Unix socket
**Applies to:** arbiter
**Verification:** manual

`arbiter serve --unix-socket /abs/path.sock` serves HTTP over a mode-0600 Unix socket for the CLI and MCP clients. The board needs TCP. `/api/launch` over the socket → 400.

**Verification (manual):** start with `--unix-socket`, run `arbiter status`, and confirm it works and the socket mode is `0600`.

## Board UI

### BOARD-OMARCHY-CLICK: The Omarchy icon brings up the board
**Applies to:** arbiter
**Verification:** test

A click focuses the board's window when one is open (also the sign-in window), and otherwise opens the board as a web app with a fresh one-time link. When the daemon is down, it shows `Arbiter is not running`.

**Acceptance criteria:** see `tests/test_omarchy.py` `OpenBoardTests` (needs bash and jq, POSIX only).

### BOARD-UI: Board tabs, grouping and filters
**Applies to:** arbiter
**Verification:** manual

The board has tabs for Sessions, Reservations, Approvals, Resources, Messages and Operator decisions. Sessions can be grouped flat, by provider (Roster) or by state (Flow). Keyword search and quick filters (**Resource wait**, **Needs approval**) work with every grouping. Groupings and tabs can be bookmarked (`?group=flow`, `?tab=reservations`). Small screens use a **Board area** selector. Conversation text renders as Markdown through React elements, never `innerHTML`.

A session link — including one under an operator decision — opens the Sessions tab, clears a filter or search that hides the row, focuses the row and records the session in the URL hash. Back, forward and reload keep the selection.

**Verification (manual):** open `/?tab=reservations&group=flow`, and confirm the tab and grouping. Narrow the window, and confirm the selector replaces the tabs. Follow a decision's session link, then use back, forward and reload.

### BOARD-TRAY: The Windows tray icon
**Applies to:** arbiter
**Verification:** manual

On Windows, the daemon shows a notification-area icon. A click opens the board with a one-time link. The menu has **Settings...** and **Exit tray**, which closes only the icon. `arbiter tray` shows the icon for a running daemon.

**Verification (manual):** click the tray icon and confirm the board opens signed in. Choose **Exit tray** and confirm `arbiter status` still works.

## Findings

1. **README says "This is not a sandbox"** for tokens. Any process that runs as the user can read `connection.json`. The token model stops confused agents, not hostile local processes.
2. **No tests for the React board.** The board UI requirements stay manual.
