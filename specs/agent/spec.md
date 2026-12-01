# AGENT — managed sessions, vendor bindings, and the agent API

Canonical spec for `arbiter agent`, the vendor binding registry, each vendor's runtime, the MCP tools that agents use, and the transcript readers.

**Home repo:** arbiter
**Code:** `arbiter/bindings.py`, `arbiter/adapters.py` (`run_agent`, Claude and Codex runtimes), `arbiter/codex_app.py`, `arbiter/opencode.py` (ACP runtime), `arbiter/opencode_plugin/index.js`, `arbiter/gaia.py`, `arbiter/mcp.py`, `arbiter/transcripts.py`, `arbiter/core.py` (`start_agent`, `dispatch`, `conversation`)
**Tests:** `tests/test_contract.py` (`BindingTests`, `McpTests`, `RequestTests`), `tests/test_adapters.py`, `tests/test_opencode.py`, `tests/test_gaia.py`, `tests/test_transcripts.py`, `tests/test_http_mcp.py`, `tests/test_client.py`, `tests/test_features.py`
**Design record:** `docs/agent-integration-spec.md` §3–§5, §8, §9; `docs/agent-api.md`; `docs/protocols.md` (live checks)
**Source:** `0b7f637` (Codex and Claude adapters, MCP), `7bc056b` (Codex app-server, GAIA), `56ce904` (binding registry, OpenCode, MCP names), `17919c0`, `20d3b3e`, `0fbe9a6`, `71cf114` (board launch)

Terms:
- **Managed session:** a session that `arbiter agent` started and supervises. The supervisor owns the child process, relays its output, and stays alive after a turn to deliver messages.
- **Binding:** the code that connects one vendor in one mode (`managed` or `attached`) to Arbiter. Each binding has a manifest with a closed set of capabilities and one conversation ID pattern per vendor.

## Bindings

### AGENT-BINDING-REGISTRY: One manifest per vendor and mode, with a closed vocabulary
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:**
- Vendors are `codex`, `claude`, `gaia`, `opencode`. Managed: all four. Attachable: `claude`, `codex`, `opencode`.
- All manifests of one vendor share one ID pattern. Every capability is a known token. `session.attach` is present exactly in attached manifests.
- Session kinds are the reserved kinds plus the vendors.
- A manifest with a reserved ID (`job`), an invalid name, mode `both`, an unknown capability, or a broken pattern is refused. A second pattern for a vendor → `one conversation ID pattern`.

### AGENT-RUNTIME-CONTRACT: Managed runtimes share one supervisor contract
**Applies to:** arbiter
**Verification:** test

The supervisor has no vendor branches. Each managed vendor's runtime is a `bindings.Runtime` with `message`, `handle`, `answer`, `start`, `exit_error` and `cleanup`. The words the supervisor uses to the model follow the vendor's delivery capability.

**Acceptance criteria:** each runtime subclasses `Runtime` and has the six methods. Codex is told to use the `checkpoint tool`. GAIA is told `arbiter checkpoint --safe` and `arbiter ack m_1`.

### AGENT-CONVERSATION-IDS: Conversation IDs are checked per vendor
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** a UUID is valid for Claude and Codex. `ses_` + 26 characters is valid for OpenCode. A hex ID is valid for GAIA. An OpenCode ID for Claude, a UUID for OpenCode, `ses_../../x`, `ses_short`, `None`, and any ID for `job` are invalid.

### AGENT-THIRD-PARTY-BINDINGS: Outside bindings load only when allowed
**Applies to:** arbiter
**Verification:** test

A binding from another package (an `arbiter.bindings` entry point) loads only when `[bindings] allow` names it, because it runs code in Arbiter's processes.

**Acceptance criteria:** with no allow list, or a list without it, `acme` does not load. With `["acme"]`, it loads and `acme` becomes a session kind.

### AGENT-CAPABILITY-MIGRATION: Old capability names are rewritten
**Applies to:** arbiter
**Verification:** test

State schema 3 → 4 rewrites stored capability names for live and finished sessions.

**Acceptance criteria:** old Codex, Claude and GAIA lists upgrade to a subset of the current capabilities, with `terminal.headless`. `["hook", "cli", "interactive-terminal"]` → `["delivery.plugin-event", "session.attach", "delivery.cli", "terminal.interactive"]`. After reload, the schema is current, a live Codex session shows `Headless` with `session.resume`, and a finished hook session is `attached`.

## Managed sessions

### AGENT-LAUNCH: `arbiter agent` starts and supervises a child
**Applies to:** arbiter
**Verification:** manual

`arbiter agent {codex|claude|gaia|opencode} '<task>' --cwd <dir>` starts the child, forwards its output, and stays alive after a turn to relay messages and requests. `--once` exits after the first turn. `--resume <id>` continues a conversation. `--model` picks a model.

**Verification (manual):** run `arbiter agent claude 'say hi' --once --cwd .`, and confirm it prints the reply, appears on the board, and exits.

### AGENT-START-FROM-BOARD: The board starts a managed session
**Applies to:** arbiter
**Verification:** test

**Sessions → New session** starts a managed agent with a provider, an absolute folder, a task and an optional model. Only the operator can start one. A repeated request with the same `request_id` returns the same session. The task text is not in the snapshot. Only the first dispatch gets the task.

**Acceptance criteria:** a session token or a host token → refused. Two `start_agent` calls → one session. The prompt is not in the snapshot. The first `dispatch` returns the prompt, the second returns `None`.

### AGENT-ROUTINE-TOOLS: Only the coordination tools are preapproved
**Applies to:** arbiter
**Verification:** test

For Codex and Claude children, the routine coordination tools (`report`, `inbox`, `ack_message`, `message`, `reserve`, `release`, `checkpoint`) are preapproved for the child only: per-tool overrides for Codex, `--allowedTools` for Claude. Every other tool still asks. Claude's prompts reach the board through `--permission-prompt-tool stdio`. The Codex MCP tool timeout allows long waits.

**Acceptance criteria:**
- Claude argv has `--permission-prompt-tool stdio`, and `--allowedTools` includes `mcp__arbiter__report` and not `finish`.
- Codex preapproval is scoped to the known coordination tools.
- Codex argv includes `mcp_servers.arbiter.tool_timeout_sec=86400`.

### AGENT-CODEX: The Codex runtime
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria** (from `tests/test_adapters.py`):
- Initialization works, and a message during a turn steers the active turn.
- A message while idle starts a turn. Input that arrives while the child starts is kept.
- A provider request needs an explicit response. A withdrawn request is reported.
- Resume keeps the thread ID. A failed turn is not a completion.
- A board decision reaches a waiting Codex command, and the supervisor prints `Sent response for <id> to codex.` and the command's exit (`tests/test_http_mcp.py`).

### AGENT-CLAUDE: The Claude runtime
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** the child uses `stream-json` with a private config file, and an error is not a completion.

### AGENT-OPENCODE-ACP: The managed OpenCode runtime
**Applies to:** arbiter
**Verification:** test

Managed OpenCode runs through `opencode acp`, one child per conversation. It takes one prompt at a time, so input that arrives during a turn waits until the turn ends. Sign-in and model errors end the session with OpenCode's message.

**Acceptance criteria** (from `tests/test_opencode.py` `AcpTests`):
- The handshake gives the child a scoped MCP server, and the token is not in argv.
- Later input queues until the turn ends.
- Permission requests reach the broker and lapse with the turn.
- Resume does not replay, and a load ignores what it replays.
- A failed request names what failed.

### AGENT-OPENCODE-PLUGIN: The attached OpenCode plugin
**Applies to:** arbiter
**Verification:** test

The plugin runs in the OpenCode server and does the job of the hooks: it attaches each conversation, holds a colliding shell command with the same `WAIT, not a refusal` text, delivers requests and messages, and offers the Arbiter tools over MCP. Under a supervisor, it only guards. Without the daemon, or outside the tested OpenCode versions, it blocks nothing. Attached forms reply through a loopback server when `ARBITER_OPENCODE_URL` is set.

**Acceptance criteria:** see `tests/test_opencode.py` `PluginTests`: an attached conversation is guarded, brokered and ended; forms reply and cancel on the local server; under a supervisor the plugin only guards; without the daemon nothing is blocked. A shell named by the plugin acts as that conversation.

### AGENT-GAIA: The GAIA runtime
**Applies to:** arbiter
**Verification:** test

GAIA uses `gaiapy` or `gaia-agent`, and the Arbiter CLI for coordination. Tool confirmations go to the board. Peer messages and pauses arrive as follow-up turns. Resume uses GAIA's SQLite history.

**Acceptance criteria** (from `tests/test_gaia.py`): native launch and the approval wire work; resume uses SQLite and refuses a missing or invalid ID; the legacy display log, queue and error work.

## Agent API

### AGENT-MCP-TOOLS: MCP tool names and aliases
**Applies to:** arbiter
**Verification:** test

The MCP tools are `report`, `reserve`, `release`, `inbox`, `checkpoint`, `message`, `ack_message` and `finish`, with no prefix. The older `arbiter_*` names still work. `finish` is offered only to a hand-registered session.

**Acceptance criteria:**
- The tool set is exactly those 8. `report` and `arbiter_report` both work. `arbiter_arbiter_report` → `unknown tool`.
- An agent session's `finish` → `ends with its conversation`. `tools/list` with `ARBITER_SESSION` set has no `finish`, without it has `finish`. Both have `checkpoint`.
- Over stdio, `initialize`, `tools/list` and `tools/call` answer with IDs 1, 2, 3, the server name is `arbiter`, and a report reaches the session.

### AGENT-MCP-RETRY: `reserve` and `checkpoint` survive a retried call
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** a repeated identical `reserve` returns the same reservation, and only one exists. A different `reserve` → `release existing`. A repeated `checkpoint` during a pause returns `paused` both times. A `checkpoint` with no pause → `no pending pause`.

### AGENT-MCP-HOST-ROUTING: A host MCP server routes calls by conversation
**Applies to:** arbiter
**Verification:** test

With `ARBITER_HOST=opencode`, one MCP server serves many conversations. Each call names its conversation in `_meta["ai.opencode/sessionID"]`.

**Acceptance criteria:** two IDs map to two sessions with those `external_id`s, and a repeated ID maps to the same session. No metadata, `../etc`, a UUID, or a string `_meta` → `does not name its conversation`.

## Transcripts and context

### AGENT-TRANSCRIPTS: Read each vendor's local transcript
**Applies to:** arbiter
**Verification:** test

**View conversation** reads the local transcript of Claude, Codex, OpenCode and GAIA conversations. It shows user and assistant text, with tool activity next to it. Navigation jumps between real user inputs and skips machine context. Paths that leave the vendor's folder, and symlinks, are refused. The conversation endpoint is operator-only.

**Acceptance criteria** (from `tests/test_transcripts.py`, `tests/test_opencode.py` `TranscriptTests`, `tests/test_http_mcp.py`):
- Claude: tool blocks and metadata are skipped; mixed content keeps tool order and input.
- Codex: a row that crosses the page window is not dropped.
- GAIA: native history pages by complete turns.
- Path traversal and symlinks are refused.
- Titles prefer a custom Claude title and follow Codex thread names.
- OpenCode: the conversation page shows visible turns and tool activity; usage, title, resume and folder come from the session store; a missing store reads as no transcript.
- `/api/conversation`: no token → 401, a session token → 403, `before=-1` → 400.

### AGENT-CONTEXT-USAGE: Show the last input size of active sessions
**Applies to:** arbiter
**Verification:** test

The board and `arbiter status` show the last measured input size for active Codex and Claude sessions, sampled every 15 seconds from local usage records. The count includes cached input. It can drop after compaction. A finished session shows no count.

**Acceptance criteria:**
- A Claude record with `input_tokens: 12345` → `context_usage = {"input_tokens": 12345}` and `Context (last input): 12,345 tokens` in status. After finish, no `context_usage`.
- Codex uses the latest request and accepts a smaller count. Claude includes cached input and ignores synthetic records.

## Findings

1. **README lists `pi` as an operator provider**, but `pi` is not a binding: `arbiter agent pi` does not exist. This is correct, but a reader can confuse the operator providers with the agent vendors.
2. **Several acceptance criteria point to test files** instead of listing every assertion. The tests are the detailed record for the vendor wire protocols.
