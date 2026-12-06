# Protocol investigation

Use the [agent API reference](agent-api.md) for the current model and adapter contract.

Inspected locally on 2026-11-08: Codex CLI 0.167.0 and Claude Code 2.1.319. No existing conversations, inbox sockets, credentials, or global agent settings were modified. Dibs was not found in the inspected workspace or command path.

## Codex

The [official app-server protocol](https://learn.chatgpt.com/docs/app-server) covers JSON-RPC-like JSONL over stdio, notifications, client requests, and server-initiated permission/input requests. It also documents Unix socket transport; that does not establish that an arbitrary terminal or app session exposes an attachable endpoint.

Arbiter owns the launched `codex app-server --listen stdio://` process. It initializes the connection, starts/resumes a thread, starts turns, steers active turns, records agent messages and completion, and surfaces server-initiated requests for explicit responses. It does not invoke `turn/interrupt` for cooperative pauses because interrupting a tool is not proof of a safe stopping point.

The installed executable generated its JSON schemas with:

```bash
codex app-server generate-json-schema --out /tmp/arbiter-codex-schema
```

Routine coordination uses the documented per-tool `mcp_servers.arbiter.tools.<tool>.approval_mode="approve"` command-line overrides, scoped to the owned child and a fixed allowlist. See [MCP configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=cli). No global config or blanket approval policy is changed. Pending non-coordination requests still go through the explicit board/CLI response flow.

Checked `ThreadStartParams`, `ThreadResumeParams`, `TurnStartParams`, and `TurnSteerParams` against adapter payloads. In particular, steering requires `expectedTurnId` and thread resume requires `threadId`. The actual executable answered `initialize` successfully over stdio using a fresh temporary `CODEX_HOME`, then exited cleanly with no thread/model turn requested. The normal protected `.codex` directory could not be initialized from this development sandbox.

For a targeted peer or scheduler message, Arbiter uses `turn/start` with empty `input` and `toolOutput` on threads already loaded in the shared app server. Codex can start a turn or queue the output in its active turn. The message appears as `functionCallOutput` with its sender in the text. An isolated Codex 0.174.0 app server emitted that item when a test message reached an idle thread. [Codex app-server turns](https://learn.chatgpt.com/docs/app-server#turns)

## Claude Code

The [CLI reference](https://code.claude.com/docs/en/cli-reference) and [streaming input documentation](https://code.claude.com/docs/en/agent-sdk/streaming-vs-single-mode) expose persistent structured input/output. Arbiter uses `claude -p --input-format stream-json --output-format stream-json --verbose --permission-prompts host --permission-prompt-tool stdio --allowedTools <routine arbiter tools>` with a child-specific MCP configuration file (0600; token excluded from argv; removed on supervisor shutdown). Without `--permission-prompt-tool stdio`, `host` prompts were denied silently and never reached the board (found in a live run on 2026-11-17 with Claude Code 2.1.327).

The installed executable answered a `control_request` with subtype `initialize` successfully, using a fresh temporary `CLAUDE_CONFIG_DIR` and no model prompt. Arbiter performs that handshake before submitting its initial user message. Input messages use type `user`; output includes system initialization, assistant content, result messages, and host control requests. Host requests are persisted on the board for explicit response. These CLI control-envelope details are version-sensitive; tests check adapter envelopes. Live on 2026-11-18 (Claude Code 2.1.327, Codex 0.170.0): a managed Claude child and a managed Codex child each called `arbiter_report` without an approval prompt; a non-routine tool's `can_use_tool` request reached the board and was approved with `arbiter approve`.

Incoming managed-session prompts are queued stream input. Arbiter does not claim that this interrupts an active tool or that delivery is immediate. A safe pause is confirmed only through the Arbiter MCP checkpoint tool.

Arbiter can deliver direct messages to an attached Claude Code session through its per-session inbox socket. Peer messages carry their sender and are subject to Claude's inbound controls. The hook inbox is the fallback when the socket is unavailable. [Cross-session messaging](https://code.claude.com/docs/en/cross-session-messaging)

## Existing sessions: lifecycle hooks

`arbiter install` adds one command, `arbiter hook claude|codex`, for `SessionStart`, `UserPromptSubmit`, `PreToolUse` (matcher `Bash`, timeout 300 s), `PostToolUse` (all tools), `Stop` and `SessionEnd`, to `~/.claude/settings.json` and `~/.codex/hooks.json`. Both providers use the same JSON shapes ([Claude hooks](https://code.claude.com/docs/en/hooks), [Codex hooks](https://learn.chatgpt.com/docs/hooks)):

- Identity: stdin `session_id` (equal to `CLAUDE_CODE_SESSION_ID` / `CODEX_THREAD_ID` in the agent's shell commands, which the CLI uses to act as the same session). The owner PID is `CLAUDE_PID`, or the nearest `claude`/`codex` ancestor process.
- Deny with a reason the model reads: `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"…"}}`. Allowing prints nothing (Codex rejects a bare `allow`); context is added with `hookSpecificOutput.additionalContext` (PreToolUse, PostToolUse, UserPromptSubmit, SessionStart).
- `Stop` returns `{"decision":"block","reason":"…"}` only when there is something new to deliver (or once, for an unacknowledged pause), so it cannot loop.
- Codex caps `SessionEnd` hooks at 3 s and skips user hooks until they are trusted (`/hooks`); trust is stored per handler hash, so changing a hook's command or timeout needs re-approval.
- One process can host several conversations (Codex app-server threads; Claude `/clear`), so a new conversation never replaces another with the same PID.

Live on 2026-11-18: a headless Claude Code 2.1.327 session with these hooks attached on `SessionStart`, was refused `llama-server --version` with the `WAIT, not a refusal` message while another session held `gpu`, and ended its registration on `SessionEnd`. The hook takes about 65 ms per call and allows the call if the daemon is down.

## Prompts answered through hooks

For a conversation the user started, `PermissionRequest` is the channel through which something outside the session answers a prompt. Both vendors document the same output: `{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"allow"}}}`, or `"deny"` with a `message`. Printing nothing leaves the prompt to the vendor's own dialog. Codex shows its prompt only after the hook has declined to decide, and accepts no `updatedInput`, `updatedPermissions` or `interrupt` there. Claude Code also lets a `PreToolUse` hook answer `AskUserQuestion` and `ExitPlanMode` by allowing with an `updatedInput` that carries the answer, and an `Elicitation` hook answer an MCP form with `action: "accept"` and its `content`. Arbiter never returns `updatedPermissions`.

The hook gives the daemon three seconds to say whether Arbiter will answer. Only then does it hold, for the judge's budget or for the time the operator allows a person. These hooks are installed with the vendors' 600-second default timeout; Codex asks to re-trust a hook whose timeout changed. The hook decisions are covered by vendor-shaped tests. Isolated live sessions in Claude Code 2.1.332 and Codex 0.172 both accepted a `PermissionRequest` answer from a rule scoped to one harmless shell command. Interactive Claude Code tests also accepted a rule answer to `AskUserQuestion`, approved a plan through `ExitPlanMode`, and returned a rule answer to an MCP server through the `Elicitation` hook.

## OpenCode

The first OpenCode 2.4.2 checks on 2026-11-29 used an isolated server with scratch config, data and state directories and no model calls. Subsequent attached-session tests used OpenCode 2.4.3 with the same isolation and a free OpenCode model.

- **Plugin.** A directory in OpenCode's config directory under `plugins/`, holding one `index.js` with a plain `{ id, setup }` default export, is discovered and loaded with no config entry, `package.json` or install step, under `opencode serve` and `opencode acp` alike. Plugins activate shortly after their project location boots. The context offers `session.hook`, `permission.hook/list/get/reply`, `shell.hook`, `tool.hook`, `event.subscribe`, `mcp.transform` and `storage`; it has no form reply.
- **Attached sessions.** With Arbiter's plugin installed and a temporary daemon running, a session created through OpenCode's API became an attached Arbiter session; the plugin's MCP server showed as connected; a permission request raised through the API was answered by a rule, and another by `arbiter approve`, each delivered with `permission.reply` as `once`; `permission.hook("evaluate")` turned a shell request for a held resource into a deny; deleting the session ended it in Arbiter.
- **Identity.** A session ID is `ses_` followed by 26 alphanumerics; OpenCode's schema promises only the `ses` prefix. `shell.hook("create.before")` receives `command`, `cwd`, `timeout`, `shell` and `env`, and nothing names the session, so the plugin names the conversation for a shell only when exactly one was just cleared to run that command. MCP calls carry the session in `_meta["ai.opencode/sessionID"]`, which the host token turns into a selector, never a credential.
- **Attached forms.** With `ARBITER_OPENCODE_URL` and `OPENCODE_PASSWORD` set for an isolated OpenCode server, Arbiter answered a supported form through `POST /api/session/{sessionID}/form/{formID}/reply` and declined another through `DELETE /api/session/{sessionID}/form/{formID}`. When OpenCode answered first, Arbiter closed its pending approval. A real model used the OpenCode question tool and continued after Arbiter supplied a choice. A server without the local reply configuration leaves form answers in OpenCode.
- **Managed sessions.** `opencode acp` answers `initialize` with protocol version 1 and `sessionCapabilities` for resume, fork, list, close and delete. `session/new` accepts Arbiter's stdio MCP server and returns the conversation ID. A managed `--once` session completed a real free-model turn. The supervisor also reports OpenCode's error when a provider is unavailable.
- **Model turns.** A real root conversation called the Arbiter MCP report tool and the report reached its own session. An Arbiter message sent during a turn arrived by steering after a tool call. The plugin also checks for direct messages on its heartbeat and steers or queues them independently of OpenCode activity.
- **Inline shell guard.** OpenCode reported a compound shell command as two entries in `permission.evaluate`'s `resources` array. With a 240-second wait budget, a real model turn held a shell command for 225 seconds and completed the tool call after the test reservation was released. Evicting the location stopped the plugin heartbeats.
- **Remaining live checks.** MCP session identity for subagents, tool names in ACP permission requests, and cleanup on configuration reload.

## Shared Arbiter protocol

Every provider that uses MCP receives the same stdio tools, named without a prefix (`report`, `reserve`, `checkpoint`, …); the older `arbiter_*` names remain as aliases. Arbiter's own transport is local authenticated HTTP (TCP or Unix socket); SQLite state transitions and events are atomic. Application-level command states distinguish pending, delivered-to-adapter/input, acknowledged, unanswered, cancelled, and closed. A transport write is not proof that a model read or honored it. Peer messages carry explicit sender attribution, and agents acknowledge them using the message ID.

The common lifecycle is register → reserve → grant/wait → report/message → pause request → drain → safe checkpoint → release/suspend bundle → resume request → reacquire → run → finish. MCP waiting takes place in the local tool process without repeated model turns.

The board was rendered in headless Chromium against a live daemon for sessions, holds with ETAs, waiting reasons, and SSE. A later check confirmed that a decimal default and an explicit No reach Arbiter from the approval form and that the answer settings are available. Resume is conversation/job admission, not transparent checkpoint/restore of arbitrary executable memory.

## Recovery requests and supervision

The operator posts `{"action":"recover","data":{"session":"s_predecessor"}}` to `/api/action`. For an unknown outcome, include `"confirm_unknown":true` after inspecting the surviving work. The response contains the claimed attempt’s `id`. The predecessor is the idempotency key. The scheduler commits the successor link, fresh registration, reservation and claim event together. Each attempt exposes its `original`, `predecessor`, outcome, observed exit code or signal, and reported checkpoint where available. A pending retry exposes `retry_at` in Unix seconds. The operator can post `cancel_retry` with the same session ID during backoff.

A recorded job’s private launch row is keyed by its original session ID. Manual and automatic claims load this record inside the daemon. A recovery supervisor reads its private launch ticket from a pipe after the daemon commits its PID, boot ID and process start time. A second pipe gates workload execution on the commit of its process-group identity. A crash before workload tracking can reuse the pending claim. After tracking, loss of the supervisor retains the grant until the worker group exits and leaves the outcome unknown. The service unit lets recovery supervisors survive a daemon restart. The full lineage and private record expire together under the existing retention policy.

Run `python -m unittest discover -q` for the state, admission, identity, privacy and protocol checks. On Linux with Chromium and ChromeDriver installed, `python -m tests.recovery_acceptance` exercises an isolated loopback daemon, browser, migrated conversation fixtures and temporary jobs with the operator model off. Allow about three minutes for the real retry delays. The check uses fixture provider executables and a temporary browser profile.
