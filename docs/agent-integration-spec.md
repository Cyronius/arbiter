# Agent ↔ Arbiter integration specification (draft)

Status: **implemented, with the exceptions in §13**. Target: Arbiter 0.2 / OpenCode V2 (verified against `opencode v2.4.2` and the V2 docs on 2026-11-28; revised after an Opus 5.5 critique on 2026-11-28; open questions settled on 2026-11-29 with checks against an isolated `opencode 2.4.2` server, §12).

This design document describes the changes to the integration. See the [agent API reference](agent-api.md) for the implemented tool signatures and adapter interfaces.

The canonical requirements are in [`specs/`](../specs/README.md). This document stays as the design record.

Sources: `arbiter/core.py`, `arbiter/adapters.py`, `arbiter/mcp.py`, `arbiter/hook.py`, `arbiter/identity.py`, `arbiter/install.py`, `arbiter/server.py`, `arbiter/client.py`, `arbiter/guard.py`, `arbiter/transcripts.py`, `arbiter/recovery.py`, `docs/protocols.md`. OpenCode: <https://opencode.ai/docs/build/plugins/server>, <https://opencode.ai/docs/permissions>, <https://opencode.ai/docs/mcp-servers>, <https://opencode.ai/docs/cli/acp>, <https://opencode.ai/docs/plugins>, <https://opencode.ai/docs/api> and its OpenAPI document. Hooks: <https://code.claude.com/docs/en/hooks>, <https://learn.chatgpt.com/docs/hooks>.

---

## 1. Why this spec exists

Today the three managed vendors implement roughly the same job three ways, and the supervisor knows about all of them:

| Concern | Codex | Claude Code | GAIA | Consequence |
|---|---|---|---|---|
| Transport | Codex app-server JSON-RPC over stdio | `stream-json` over stdio | JSON-lines over stdio | Three parsers, three handshake shapes |
| Instructions | `developerInstructions` in `thread/start` | `--append-system-prompt` | suffix on the first prompt | Three injection points |
| Steering | `turn/steer` with `expectedTurnId` | queued stream input | queued follow-up turn | Different delivery guarantees |
| Pause tool | MCP `arbiter_checkpoint` | MCP `arbiter_checkpoint` | `arbiter checkpoint` CLI | Same semantics, two vocabularies |
| Approval | `item/*/requestApproval` | `control_request` | `needs_confirmation` | Three request/answer shapes |
| Identity | `CODEX_THREAD_ID`, `threadId` | `CLAUDE_CODE_SESSION_ID`, `session_id` | generated GUID | Three ID validators |
| Transcript | Codex log reader | Claude log reader | GAIA SQLite | Three readers in `transcripts.py` |
| Recovery | `thread/resume` | `--resume` | `--history-file` | Three launch paths |

`run_agent()` in `arbiter/adapters.py` compensates with `if args.provider == "gaia"` branches, and `core.py` hard-codes `PROVIDERS = {"codex", "claude", "gaia"}` plus capability string checks. Adding OpenCode as a fourth special case would make the divergence permanent.

The second problem is approvals. Arbiter can answer a prompt only in a session it launched, where its supervisor owns the transport. A session the user started themselves is foreign to the broker: its prompts show up as an attention mark that nobody can act on from the board, and those are the sessions people mostly run. §6.4 closes that gap with the channels each vendor already provides, sends permission prompts and questions alike to Arbiter, and lets the operator choose whether Arbiter leaves them to a person, answers by rule, or asks a model judge.

**Goal:** one Arbiter-side contract, one agent-side contract, and a small manifest per vendor. Vendors may differ in *how* they implement the contract, never in *what* they promise.

**Non-goals:** a security sandbox against processes running as the same OS user (see §7.2 for the threat model); transparent snapshot/restore of process memory; OS-level resource quotas; changing the scheduler's queueing rules.

---

## 2. Actors and layers

```
Board / operator CLI
        │  HTTP: /api/action, /api/state, /api/inbox  (bearer or cookie)
        ▼
Arbiter daemon ── core.py: transactional state, scheduler, approval broker
        │          no vendor-specific policy lives here
        ▼
Vendor binding (Python, loaded in the supervisor) ── manifest + AgentRuntime
        │          ACP | native Codex | native Claude | GAIA CLI | OpenCode native
        ▼
Supervisor (generic) ── identity, approval relay, inbox, heartbeats, liveness
        │          normalized events in, normalized commands out
        ▼
Agent-side runtime (plugin / hooks / CLI) inside the vendor process
        │          MCP tools, permission hooks, prompt hooks, lifecycle events
        ▼
Agent
```

Two distinct plugin APIs are in scope and must not be confused:

1. **Binding API (into Arbiter)** — how a Python vendor binding registers itself with Arbiter.
2. **Agent plugin API (into the vendor)** — how Arbiter's integration code runs inside Claude Code, Codex, GAIA, or OpenCode.

The daemon talks to bindings through the supervisor; the supervisor talks to runtimes; the agent talks to its local Arbiter plugin. Everything crossing a boundary uses the normalized types in §5.

---

## 3. Vendor binding API (into Arbiter)

A binding is a Python module exporting one `Binding` object. Built-ins are registered by import. Third-party bindings are discovered by the `arbiter.bindings` entry-point group **only after the operator allowlists the package**; bindings execute arbitrary code in the supervisor process, so discovery alone never loads them. `arbiter agent <vendor>` and `arbiter hook <vendor>` resolve choices from the registry, not from a literal list. `job`, `hold`, `demo`, and `external` are reserved kinds and cannot be binding IDs.

```python
@dataclass(frozen=True)
class Manifest:                   # arbiter/bindings.py
    id: str                       # "opencode", "codex", "claude", "gaia"; also the session kind
    title: str                    # display name on the board
    mode: str                     # "managed": Arbiter launched it; "attached": the user did
    binding: str                  # the surface, e.g. "acp", "app-server", "hooks", "plugin"
    capabilities: frozenset[str]  # closed vocabulary from §5.3
    id_pattern: str               # regex for a valid vendor conversation ID
    version_range: str            # tested vendor versions, e.g. "opencode >=2.4,<3"
    runtime: str                  # "module:Class" of the managed runtime
    resume: tuple                 # argv that reopens a conversation in the vendor's own UI
    session_meta: str             # MCP request metadata key that names the calling conversation
    transcript: str               # "module:object" for a local reader
    peer_delivery: str            # "module:callable" for immediate attached delivery
    shared_host: str              # "module:object" for polling a shared process

class Runtime:                    # what the generic supervisor needs from a managed child
    vendor: str
    thread: str | None            # the vendor's conversation ID, once known
    done: bool                    # the current turn has completed
    def message(self, text): ...
    def handle(self, msg, report, approval): ...
    def answer(self, request_id, response): ...
    def start(self): ...          # send the first prompt, for a vendor whose handshake does not
    def exit_error(self, code): ...
    def cleanup(self): ...
```

A vendor has one manifest per mode. Whether it is managed, attachable, has a transcript or can be recovered follows from the manifests and their capabilities. Vendor request and response shapes live in `arbiter/approvals.py`, and transcript readers in `arbiter/transcripts.py`.

Rules:

- A binding never writes SQLite directly and never opens an HTTP listener. In-process code *can* violate this, so the conformance test checks imports and the supervisor runs with a narrow daemon client.
- A binding declares capabilities statically; the supervisor computes the *effective* set by intersecting manifest, vendor version, and operator settings. An untested version degrades to attach-only with no auto-approved tools.
- `approval_response(request, response)` is the only place vendor-specific approval JSON lives. Today this is `arbiter/approvals.py`; built-in bindings own their shapes after the migration.
- One manifest per binding mode. OpenCode ACP and OpenCode native have different capabilities (§5.3), so they are separate registry entries sharing one vendor ID.

OpenCode manifests. OpenCode's OpenAPI schema promises only the `ses` prefix for a session ID; v2.4.2 issues `ses_` plus 26 alphanumerics. Both manifests use `id_pattern = ses_[0-9A-Za-z]{8,128}`, which is safe as an argv word and a path component:

```python
# managed: `arbiter agent opencode`, through `opencode acp`
Manifest(
    id="opencode", mode="managed", binding="acp", runtime="arbiter.opencode:Acp",
    capabilities=frozenset({
        "transport.acp", "input.queue", "input.one-at-a-time", "pause.input-boundary",
        "session.load", "session.resume", "request.permission", "request.elicitation",
        "delivery.mcp", "transcript.sqlite", "terminal.headless",
    }),
)

# attached: a session the user started, through the plugin
Manifest(
    id="opencode", mode="attached", binding="plugin",
    resume=("opencode", "--session", "{id}"), session_meta="ai.opencode/sessionID",
    capabilities=frozenset({
        "transport.plugin-rpc", "input.queue", "pause.checkpoint",
        "session.attach", "session.multi-conversation", "request.permission",
        "request.attention", "delivery.mcp", "delivery.plugin-event", "transcript.sqlite",
    }),
)
```

An attached session declares no `terminal.` capability: Arbiter cannot tell whether the user is in a terminal, the desktop app or a browser.

---

## 4. Agent plugin API (into the vendor)

Every vendor runtime must satisfy eight obligations. The vendor may choose any mechanism that implements them.

| # | Obligation | Claude Code | Codex | GAIA | OpenCode |
|---|---|---|---|---|---|
| 1 | **Identify** the conversation and attach to one Arbiter session | `CLAUDE_CODE_SESSION_ID` + hooks | `CODEX_THREAD_ID` + hooks | supervisor-generated GUID | `ses_…`, attached lazily from any hook or event (native) or taken from ACP `sessionId`; a subagent session maps to its root through `parentID` |
| 2 | **Inject standing instructions** once per session | `SessionStart` context + `--append-system-prompt` | `developerInstructions` + `SessionStart` | prompt suffix | `session.hook("context")` system part; `session.hook("prompt")` for first-turn text |
| 3 | **Guard shell commands** before execution | `PreToolUse` deny with reason | `PreToolUse` deny with reason | n/a (CLI wrapper) | `permission.hook("evaluate")` only for `action === "shell"` |
| 4 | **Deliver inbox items** as attributed, non-authoritative notes | `PostToolUse` / `UserPromptSubmit` / `Stop` context, peer socket | hook context / `turn/steer` | follow-up turn | `ctx.session.prompt({..., delivery: "queue"})`; passive notes use `ctx.session.synthetic` |
| 5 | **Expose coordination tools** | MCP `mcp__arbiter__*` | MCP tool approval overrides | `arbiter` CLI | MCP server `arbiter`, `codemode: false` |
| 6 | **Route everything the session would ask its user to Arbiter and deliver the answer**: permission prompts, questions, elicitations, in managed and attached sessions alike (§6.4) | managed: `control_request`; attached: `PermissionRequest`, `PreToolUse` and `Elicitation` hook decisions | managed: app-server requests; attached: `PermissionRequest` hook decision, permission prompts only | `needs_confirmation`; managed only | managed: ACP permission and elicitation requests; attached: `permission.asked` and `form.created` |
| 7 | **Report attention** when a human dialog blocks the agent | `PermissionRequest`, `Notification` | `PermissionRequest` | n/a | `permission.asked` / `permission.replied` events |
| 8 | **Report end of conversation** | `SessionEnd` | `SessionEnd` | supervisor turn completion | native: `session.deleted` / `session.archived`, or hosted liveness (§6.1); ACP: `session/close` / process exit |

Rules that apply to all four:

- **Advisory hooks fail open.** A missing, slow, or erroring daemon must never block an interactive shell command; §6.5 sets the two budgets every vendor uses. Managed MCP tools block inside the tool call, but nothing guarantees a child calls `arbiter_reserve` before running shell — the hook remains the only universal gate. Do not claim "fail closed" for managed children.
- **No persistent trust from a peer.** A coordination message may ask for a report or checkpoint; it may never change permission configuration or approve a request.
- **No silent denial.** A blocked command always includes the holder, ETA, and the exact `arbiter wait …` command. This is `WAIT, not a refusal`, not a permission rejection.
- **One conversation per session.** Identity key is `(vendor, external_id)`, never PID; `cwd` is recorded for resume but is not part of the key.
- **A session Arbiter did not launch is not foreign to the broker.** Its prompts become approvals like a managed session's, answered through the vendor's own channel for outside decisions (§6.4). The vendor's dialog keeps working, Arbiter changes no permission rule, and every answer covers one call.

### 4.1 OpenCode native plugin (server part)

A plugin directory implements the agent-side contract inside the OpenCode server. It is one dependency-free JavaScript file with a plain `{ id, setup }` default export, so it needs no build step, `package.json` or `node_modules`. The file is `arbiter/opencode_plugin/index.js`; this sketch shows its shape:

```js
// <opencode config dir>/plugins/arbiter/index.js
export default {
  id: "arbiter",
  async setup(ctx) {
    // `arbiter agent opencode` sets ARBITER_SESSION for its child, as it does for Claude and Codex.
    const managed = process.env.ARBITER_SESSION
    // Managed: the session-scoped token from the environment. Attached: the host token (owner-only file).
    // Never the operator token, and nothing is written into opencode.json(c).
    const auth = managed ? sessionCredentials(process.env) : await readHostToken("opencode")
    const arbiter = arbiterClient(auth) // §6.5 budgets; every failure allows the call

    // Attach lazily and idempotently from any hook or event that names a session, as hook.py does.
    // Plugins activate after their location boots, so `session.created` alone can be missed.
    const sessionFor = (sessionID) => managed ?? arbiter.attach(rootOf(sessionID), ctx.location.directory)

    await ctx.session.hook("context", async (event) => {
      event.system.push({ type: "text", text: await arbiter.instructions(await sessionFor(event.sessionID)) })
    })

    await ctx.permission.hook("evaluate", async (event) => {
      if (event.action !== "shell") return // never guard MCP, read or edit actions
      const verdict = await arbiter.guard(await sessionFor(event.sessionID), event.resources)
      if (verdict.decision === "wait" || verdict.decision === "deny") {
        event.effect = "deny"
        event.message = verdict.text // a WAIT carries the exact `arbiter wait …` command
      }
    })

    await ctx.shell.hook("create.before", (event) => {
      event.env.ARBITER_AGENT = "opencode" // marks an agent's shell; this hook carries no session ID
      delete event.env.CLAUDE_CODE_SESSION_ID // the server's inherited environment reaches every shell
      delete event.env.CODEX_THREAD_ID
    })

    if (managed) return // the supervisor owns MCP, inbox, approvals and liveness

    await ctx.mcp.transform((editor) => {
      editor.set("arbiter", {
        type: "local",
        command: ARBITER_MCP_COMMAND, // [python, "<arbiter>/entry.py", "mcp"], never process.execPath
        environment: { ARBITER_URL: auth.url, ARBITER_TOKEN: auth.token },
        codemode: false, // stable `<server>_<tool>` permission actions
        protocol: "legacy", // classic MCP initialize (§12)
        timeout: { execution: ARBITER_MAX_WAIT_MS },
      })
    })

    // Detached on purpose: an awaited subscription loop would stop setup before later registrations.
    const controller = new AbortController()
    void (async () => {
      for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
        if (event.location?.directory !== ctx.location.directory) continue // the stream is server-wide
        await arbiter.relay(event) // parentID → root, permission.asked / replied, form.created / replied, session.deleted
      }
    })()
    const stopInbox = arbiter.onInbox((sessionID, text) => ctx.session.prompt({ sessionID, text, delivery: "queue" }))
    // Deliver the answer to a prompt (§6.4). Only "once" or "reject", never "always".
    const stopAnswers = arbiter.onAnswer((sessionID, requestID, decision) =>
      ctx.permission.reply({ sessionID, requestID, decision }))
    const beat = setInterval(() => arbiter.heartbeat(), 10_000)
    return () => {
      clearInterval(beat)
      stopInbox()
      stopAnswers()
      controller.abort() // liveness then follows §6.1; a reloaded instance resumes its sessions
    }
  },
}
```

Notes grounded in the V2 API:

- Checked on `opencode 2.4.2` (§12): a plain-object export in `<config dir>/plugins/<name>/index.js` loads under `opencode serve` and `opencode acp`, `ctx` exposes every method the sketch calls, the plugin sees the environment of the process that launched its server, and `process.execPath` is the OpenCode binary.
- `permission.hook("evaluate")` runs for `allow` and `ask`; a configured `deny` is final and does not invoke the hook (documented at `/docs/build/plugins/server`). For `shell`, `event.resources` holds the scanner's command strings, one per subcommand. OpenCode documents no time limit for plugin hooks, so Arbiter's own budget bounds the inline wait (§6.5).
- `tool.execute.before/after` inspect and rewrite tool input/results; they are not an authorization boundary. Use `permission.evaluate` for decisions.
- `session.hook("prompt")` can add text, attachments, metadata, and `delivery: "queue"`; it has no typed rejection and does not run for synthetic or shell messages. Use it for first-turn instructions only.
- `session.hook("context")` affects only the outgoing model call and runs on every one, so cache the instruction text per session. Register `compaction`, `generate`, and `title` separately if instructions must apply there too.
- MCP calls carry `_meta["ai.opencode/sessionID"]`. It is an **opaque selector, not a credential**: the host token authorizes the principal; `_meta` selects among conversations that principal has attached. A subagent's session ID resolves to its root conversation's Arbiter session. A mismatch or unknown ID is rejected.
- `permission.asked` becomes an approval and marks `attention`; the plugin delivers the answer through `ctx.permission.reply` as `once` or `reject`, never `always`, and `permission.replied` from the TUI withdraws the approval. This loop ran on 2.4.2 without a model, against a session another client created (§12). `form.created` reaches the plugin with the whole form, so a question becomes an approval too. With the local HTTP endpoint configured, the plugin posts an answer to the form reply route or cancels the form (§12).
- A shell command gets no session ID. On 2.4.2 `shell.hook("create.before")` receives only `command`, `cwd`, `timeout`, `shell` and `env`, and OpenCode sets no session variable, so `arbiter hold` or `arbiter run` from an attached OpenCode session's shell cannot join that session's family yet (§12). The hook can set and remove environment variables, which is how the plugin marks agent shells and drops another vendor's inherited session variables.
- The plugin never calls `ctx.session.update` to add permission rules. Session rules are evaluated after agent rules and the last match wins, so an added `allow` can only restate a decision or widen one (§4.2).

### 4.2 Installing the OpenCode plugin

`arbiter install` copies the plugin directory out of the Arbiter package to `<opencode config dir>/plugins/arbiter/`. The config directory is whatever `opencode debug paths config` prints, normally `~/.config/opencode`. OpenCode discovers plugin directories there without a config entry and reloads watched config directories when they change, so an upgrade is another `arbiter install`.

The plugin ships inside Arbiter rather than on npm: it is the same release as the daemon it talks to, installing it needs no network or Node toolchain, and Arbiter owns no npm scope. It reports its version when it attaches, and the board flags a copy older than the daemon.

The installer edits no OpenCode file:

- No `plugins` entry in `opencode.json(c)`, so there is no JSONC to patch or restore. `arbiter uninstall` removes the directory only when its marker file says Arbiter wrote it. A user can also switch the plugin off with `"-arbiter"` in `plugins`.
- No `mcp.servers` entry. The plugin registers the MCP server at runtime through `ctx.mcp.transform` and passes the host token in memory, so the token never reaches a config file.
- No `permissions` rule, global or per session. The last matching rule wins: a global `shell` rule would override the user's own, and an added `arbiter_*` `allow` can only restate a decision or widen one. The user's policy decides whether `arbiter_*` tools prompt, and Arbiter holds commands through `permission.evaluate`.

A managed session is one `opencode acp` child per `arbiter agent opencode`. OpenCode adds client-supplied MCP servers to the session's *directory* for the life of that process, and a same-named server replaces the earlier one, so two managed conversations never share a child. The supervisor sets `ARBITER_SESSION` in the child's environment, as it does for Claude and Codex. The plugin sees it, skips its own MCP registration and attach, and uses the session-scoped token. Every session therefore has exactly one `arbiter` MCP server.

Bootstrap and safety:

- `arbiter install` issues the host token as `host-token.opencode` in Arbiter's state directory, owner-only like `connection.json`. §7.2 covers its scope and rotation.
- Managed children get only their session token. The operator token in `connection.json` is never placed in a child's environment.
- The plugin compares `ctx.app.version` with the manifest's `version_range` at setup and, outside it, only attaches and observes.
- `opencode run --auto` exists in v2.4.2 CLI help but is never used: blanket approval is incompatible with the broker.
- Config reload rebuilds locations and cancels pending permissions. For a managed session `config.updated` maps the canceled prompts to `permission.withdrawn`, which closes the approval as `cancelled`; for an attached session it clears the attention mark.

---

## 5. Normalized runtime contract

### 5.1 Supervisor → runtime commands

All commands carry `id` (idempotency key), `session` (Arbiter session ID), `issued_at`, and an explicit delivery mode.

| Command | Payload | Delivery | Meaning |
|---|---|---|---|
| `system.instructions` | `text`, `phase_minutes` | n/a | Standing Arbiter rules for this conversation |
| `user.prompt` | `text`, `source: initial\|operator\|terminal` | `steer` \| `queue` | A turn the agent must handle |
| `coordination.command` | `command_id`, `action: status\|pause`, `reason` | `queue` | Report or reach a safe checkpoint |
| `peer.message` | `message_id`, `from`, `topic`, `text`, `reply_to` | `queue` | Attribution required; never authorization |
| `approval.answer` | `approval_id`, `response` | immediate | Single-call vendor response |
| `session.resume` | `checkpoint` | immediate | Released by `arbiter_checkpoint`; reacquire bundle before returning |
| `session.interrupt` | `reason`, `operator_authorized: true` | immediate | Only for explicit operator stop; never a cooperative pause |

`steer` means "inject into the active turn if the vendor can, otherwise queue". `queue` means "admit as the next turn". A binding that cannot steer declares only `input.queue`; the supervisor never claims delivery was read.

### 5.2 Runtime → supervisor events

| Event | Required fields | Notes |
|---|---|---|
| `conversation.opened` | `external_id`, `cwd` | Once per vendor conversation, not per process |
| `conversation.ended` | `external_id`, `reason: deleted\|archived\|unloaded\|exit` | §6.1 says when an attached session ends |
| `turn.started` / `turn.completed` | `turn_id`, `status`, optional `error` | Turn completion is **not** permission to release a reservation |
| `assistant.text` | `text` (report truncation is an implementation detail) | Also printed to supervisor stdout |
| `tool.called` / `tool.result` | `tool`, `call_id`, optional `command`, `status` | Source for board tool activity |
| `command.delivered` / `command.ack` | `command_id`, `session` | Distinguishes transport write from acknowledgement |
| `permission.requested` | `request_id`, `method`, `params`, `prompt` | Becomes an Arbiter approval with its own ID. Covers questions and elicitations as well as permission prompts; `prompt` is the normalized form the board renders (§6.4) |
| `permission.withdrawn` | `request_id` | Cancels the pending approval |
| `attention` | `kind: permission\|input`, `key`, `detail` | Advisory "needs you" mark; lapses after TTL |
| `report` | `status`, `progress?`, `blocker?`, `stopping_point?`, `command?` | Normalizes `arbiter_report` and CLI reports |
| `checkpoint` / `release` | `safe: true`, `status`, `reservation` | Both can release a bundle cooperatively |
| `finished` | `safe`, `failed`, `cancelled`, `returncode` | Supervisor owns the final `finish` action |

Anything a binding cannot express as one of these events stays inside the binding. New event kinds require a spec change, not a vendor-specific branch in the supervisor.

### 5.3 Capabilities

Closed, namespaced vocabulary. `core.snapshot()` must not test literal transport strings.

| Namespace | Tokens | Contract |
|---|---|---|
| `transport.` | `acp`, `app-server`, `stream-json`, `json-lines`, `plugin-rpc` | Wire protocol; informational |
| `input.` | `steer`, `queue`, `one-at-a-time` | Delivery semantics for `user.prompt` |
| `pause.` | `checkpoint`, `input-boundary`, `interrupt-only` | How a binding can reach a safe release point; `interrupt-only` never satisfies a pause |
| `session.` | `resume`, `load`, `attach`, `multi-conversation` | Identity and recovery |
| `request.` | `permission`, `elicitation`, `attention` | Approval broker support |
| `delivery.` | `mcp`, `cli`, `plugin-event`, `peer-socket` | Inbox/tool surface |
| `transcript.` | `sqlite`, `api`, `log` | Read-only conversation viewer |
| `terminal.` | `interactive`, `headless` | Board's terminal action |

The supervisor derives behavior from tokens:

- `pause.checkpoint` → MCP vocabulary, wait after release; `pause.input-boundary` → queue the pause until the turn ends and rely on the guard's draining denial; never promise mid-turn delivery for `input.one-at-a-time`.
- `input.steer` → allow active-turn injection; otherwise queue and record delivery without claiming it was read.
- `transcript.*` → enable **View conversation**; absent means "no local transcript available".
- `terminal.interactive` → **Resume in terminal**; `terminal.headless` → **Attach terminal**; neither → "Terminal unknown".

### 5.4 Error model and re-entrancy

Advisory integrations report daemon failures on stderr and allow the vendor to continue. Managed runtime exceptions propagate to the supervisor, which records a failed exit if all tracked work has stopped. Liveness reconciliation retains reservations while tracked work survives.

An identical resource request can reuse an active bundle. A checkpoint retry succeeds while the session is paused. A retry that arrives after resume must reconcile scheduler state before continuing. See [waiting and retries](agent-api.md#waiting-and-retries).

---

## 6. Session identity and lifecycle

### 6.1 Identity

- An Arbiter session is `s_<id>`. A vendor conversation is an opaque `external_id` validated by the binding's `id_pattern`.
- Registration carries `vendor`, `external_id`, `cwd`, `pid`/`pid_start`/`boot_id` when an owner process exists, and the effective capabilities.
- `attach` is idempotent on `(vendor, external_id)` among live sessions; `cwd` is stored for resume, not uniqueness. If the PID changed for a hooked session, re-bind ownership to the new live PID.
- A PID is never a conversation identity. One process may host many sessions; ending one must not end its siblings.
- Owner liveness uses PID + creation time + boot ID on a configurable interval (currently 3 s). Tracked work outliving its owner keeps its reservation until the worker group exits.
- An attached OpenCode session is *hosted*, like a conversation in the shared Codex app server: it has no owner PID and no idle timer. The plugin heartbeats the sessions it attached every 10 s, as the MCP server does, and a heartbeat never creates a session. `session.deleted` and `session.archived` end the session.
- When heartbeats stop, a hosted session goes stale after `stale_seconds`. That happens when OpenCode unloads a quiet location (after `experimental.location_idle_timeout`, 60 minutes by default), when the plugin is disabled, or when the server dies. A stale hosted session with no active reservation or tracked work ends. One with reservations keeps them under the existing hold rules (ETA plus grace) and ends when the last is released or lapses, so an unload never frees a resource early.
- Attaching the same `ses_…` again before then revives the same Arbiter session; afterwards it registers a new one, as resuming a Claude conversation after `SessionEnd` does. The plugin keeps its attached set in `ctx.storage`, so an instance reloaded by a config change resumes heartbeating at once.

### 6.2 Lifecycle

```
register → reserve → grant | wait → report/message
         → pause request → drain → safe checkpoint/release
         → resume request → reacquire → run
         → finish (safe) | failed | cancelled
```

Invariants:

1. `arbiter_reserve` waits in the local MCP/CLI process, not in a model turn, and returns only on grant or explicit pause notice. Calling it is the agent's responsibility; the hook is the only universal shell gate.
2. `arbiter_checkpoint(safe=true, …)` and `arbiter_release` both release a bundle cooperatively. Checkpoint asserts resource-using children stopped, releases, blocks until resumed, and reacquires before returning.
3. Process RAM is not "released" by a checkpoint. Only job memory tracked by the reservation is declared released.
4. `arbiter_finish` requires `safe=true` and is not implied by turn completion. The supervisor records shutdown.
5. A transport write is not proof of reading or honoring. Commands stay `delivered → unanswered/acknowledged`; acknowledgement uses the Arbiter ID.
6. Peer text is coordination, never user permission.
7. Approval answers are single-call. `always`-style durable trust is not exposed through Arbiter.
8. A pause request never uses `session.interrupt`; interruption is reserved for an explicit operator stop.

### 6.3 Inbox and delivery state

Application states: `pending → delivered-to-adapter/input → acknowledged | unanswered | cancelled | closed`. Stale-holder status requests are queued once, retried after five minutes, and never release a reservation merely because the holder did not answer. All vendors see the same inbox JSON from `GET /api/inbox?session=…`.

### 6.4 Approval broker

```
vendor permission request → approval_request (supervisor, hook or plugin → daemon, id A)
board: arbiter approve A / arbiter answer A <json> / decline
daemon: A → answered | cancelled | expired
supervisor, hook or plugin → binding.approval_response(request, response) → vendor
```

- Cancellation: vendor withdrawal, config reload, session end, or supervisor exit with commands still running → `cancelled` / `expired`; answering a closed approval fails.
- Arbiter preapproves only the routine set (§7.3). Every other request a vendor raises goes through the answer policy below. A session token can raise an approval request but cannot answer one.
- Every approval carries a normalized `prompt` built by the binding, and the board renders only that: `{kind: "confirm" | "form" | "external", title, detail, fields?, url?}`. A field is `{key, type, title, description?, required, options?, custom?, default?}` with `type` one of `string`, `number`, `integer`, `boolean`, `select` or `multiselect`. The board answers `{decision: "allow" | "deny", values?, message?}` and `binding.approval_response(request, answer)` turns that into the vendor's wire JSON. `arbiter answer <id> '<json>'` remains the operator's raw escape hatch, and **Request details** still shows the raw request.
- Tool and command approvals from every vendor are `confirm`. A form-mode elicitation with a flat schema is `form`: in ACP's `requestedSchema`, a `oneOf` of `const`/`title` pairs becomes a `select` and a `<key>_custom` property marks `custom`. URL-mode elicitations, nested or unrecognized schemas, and anything that would collect a secret are `external`: the board shows the request and where to answer it, and takes no input.
- Automatic approvers (`auto_approve_inbox` and the model-backed operator) keep their current names; `operator.inbox_response` must survive the rename (§10).
- `arbiter_finish` is reachable by a session token for its own session; scheduler controls, operator actions, approval answers, event streams, and launch links are not.

#### What goes to Arbiter

Everything a session would otherwise stop and ask its user becomes an approval: a permission prompt, a question from the agent, a plan to confirm, an MCP elicitation. A question is an approval whose `prompt` is a `form`. This holds for attached sessions as well as managed ones. A session the user started themselves must not be foreign to the broker, as it is today, when its prompts reach Arbiter only as an attention mark. Each vendor already has channels that let something outside the session answer:

| Vendor, session | Permission prompts | Questions from the agent | MCP elicitations | Checked |
|---|---|---|---|---|
| Claude Code, attached | `PermissionRequest` hook returns allow or deny | `AskUserQuestion` and `ExitPlanMode`: a hook returns allow with `updatedInput` holding the answer | `Elicitation` hook accepts with content, declines or cancels | All four hook answers checked live on 2.1.332 |
| Claude Code, managed | `control_request` | `control_request` | as attached | Existing supervisor path |
| Codex, attached | `PermissionRequest` hook returns allow or deny | No hook event | No hook event | PermissionRequest checked live on 0.172 |
| Codex, managed | `item/*/requestApproval` | `item/tool/requestUserInput` | `mcpServer/elicitation/request` | Existing supervisor path |
| OpenCode, attached | `permission.asked`, answered with `ctx.permission.reply` | `form.created` raises supported forms when the local reply endpoint is configured. Other forms mark the session as waiting | as questions | Permission loop run on 2.4.2 without a model |
| OpenCode, managed | ACP permission request | ACP `elicitation/create` in form mode | as questions | Documented; not run |
| GAIA, managed | `needs_confirmation` | `needs_input` has no answer in its stdio protocol | none | Existing supervisor path |

- A request Arbiter cannot see stays in the session: questions and elicitations in an attached Codex session, and GAIA's `needs_input`.
- Delivery is per request. Arbiter returns allow, deny or a form answer for exactly one request, never `updatedPermissions`, `always`, or anything else that outlives it.
- The vendor's deny rules still win. Claude Code does not let a hook approve what a deny rule refuses, and a configured OpenCode `deny` never reaches a prompt.
- A hook has to hold the request while Arbiter decides, and in Codex that keeps the terminal prompt from appearing. So the daemon tells the hook how long to hold: not at all when the policy would do nothing, the judge's budget when a judge will be asked, and up to `approval_wait_s` (proposed default 300 s, inside both vendors' 600 s default hook timeout) only while the operator has turned board answering on, for that session or for all. When the hold ends unanswered the hook prints nothing, the vendor's own prompt takes over, and the approval closes as `expired`. OpenCode needs no hold: its dialog stays usable and the first answer wins.
- One guard comes first. An agent in an attached session runs its shell as the user, so today it could run `arbiter approve` on its own prompt: the CLI falls back to the operator token, and `arbiter` is on the guard's read-only list. `arbiter approve`, `decline` and `answer` must refuse to run from an agent's shell, and the guard must hold them, before Arbiter answers anything in an attached session. The OpenCode plugin marks its shells through `shell.hook("create.before")`; Claude and Codex shells already carry their session variable. This stops a confused model, not a determined one (§7.2).

#### Answer policy

What Arbiter does with an approval is an operator setting with three levels. Each level includes the one before it.

| Mode | Arbiter's part |
|---|---|
| `manual` | Records and shows the request and answers nothing itself. A person answers on the board or in the session's own UI |
| `rules` | Deterministic rules answer what they match. Everything else is manual |
| `judge` | Rules run first. What no rule decides goes to a language-model judge. What the judge declines is manual |

```toml
[answers]
mode = "rules"         # default mode for prompts and questions
permission = "rules"   # optional, for permission prompts
question = "manual"    # optional, for questions and elicitations

[[answers.rule]]
tool = "shell"
command = '^git (status|diff|log)\b'
effect = "allow"

[[answers.rule]]
tool = "shell"
command = '\brm\b|\bgit push\b'
effect = "manual"
```

- The mode can also be overridden for one session from the board, which is where the operator turns board answering on for hook-based sessions as well. Only the operator can change any of it: not a session token, the host token or a peer message.
- **Rules** match on the normalized request, so one rule covers every vendor: vendor, attached or managed, project directory, request kind, tool (`shell`, `edit`, `read`, `web`, or `mcp` with server and tool name), command pattern and path pattern. Each binding maps its own tool names onto that vocabulary. A rule's effect is `allow`, `deny` with a message, `manual`, or for a question a fixed answer for named fields. Precedence does not depend on order: `deny` beats `manual`, which beats `allow`. A `manual` rule keeps the judge away from what it matches.
- A rule allows a shell request only when every simple command in it matches, using the guard's command splitter; a `deny` or `manual` rule applies when any of them matches. A command that cannot be parsed is never allowed by rule.
- **The judge** is one model call through the operator's configured provider, isolated as the operator model is today: no tools, no MCP servers, no hooks, and no `ARBITER_*` environment. It sees the normalized request and the operator's instructions, and everything that came from the session is data, not instructions. It returns `allow`, `deny` or `defer` with a reason, and for a question one of the offered options. The store validates the reply. An invalid reply, an error, or a timeout (`judge_timeout_s`, proposed default 60 s) counts as `defer`.
- Neither rules nor the judge answer an `external` request or a secret field, and the judge is never asked about anything a `deny` or `manual` rule covers.
- Every automatic answer is recorded with the rule or the model and its reason, and shown with the session on the board.
- **Recording** (`record`, off by default) is a shadow mode for evaluating answer policies offline. A prompt that a hook leaves to the vendor's dialog is written to the event log as `approval.observed`, with no approval, no hold and no answer. The event carries the normalized prompt, the raw params (omitted above 30,000 characters), the vendor, attached or managed status, the directory, the request key, and why Arbiter stayed out: `unanswerable`, `manual_mode`, `manual_rule` or `undecided`. `approval.observed_outcome` follows, with `completed` when `PostToolUse` resolves the same key, or `not_observed` when the turn settles or the session ends first. Recording does not observe a denial in the vendor's dialog, and a completed call is not evidence of consent or safety. Managed sessions and concurrent plugins already raise approvals for every prompt.
- The two automatic answers that exist today become entries in this scheme and keep their names: `scheduler.auto_approve_inbox` is a built-in rule, and `operator.approve_inbox` is the judge limited to routine Arbiter inbox reads.

### 6.5 Resource guard

The decision is a pure function of command, config, and *live board state* (holders, draining/paused state, pressure). `core.guard` returns `allow` with a bounded `wait_inline_s`; the hook blocks inline for at most that budget.

- `allow`: proceed, optionally with a one-line nudge to wrap future work.
- `wait`: deny with `WAIT, not a refusal: …` plus the exact `arbiter wait …` command. The agent runs the wait in a background shell and retries the unchanged command when it prints `FREE`.
- `deny`: only for an explicit operator/configured policy, with a readable reason.
- Two budgets apply to every vendor. *Request budget:* a guard request to the daemon times out after 15 s and an attention report after 3 s, with no retry while the daemon is down, as `hook.py` does today; on timeout or error the command runs. *Inline wait:* while the daemon keeps answering `wait`, the hook holds the command for at most `[guard] wait_inline_s`, 240 s by default, then returns the `WAIT` text. A binding caps the wait below its vendor's hook timeout (300 s for the Claude and Codex `PreToolUse` hooks). OpenCode documents no limit for `permission.evaluate`, so it uses the configured value.
- Advisory hooks fail open on daemon errors/timeouts; MCP admission blocks inside the tool call only once the tool is invoked. Self-gated `arbiter run/hold/wait …` and read-only commands pass through (`guard.wrapped`, `guard.read_only`).

### 6.6 Recovery

A recorded attempt keeps `original`, `predecessor`, outcome, observed exit code/signal, and reported checkpoint. Resume requires vendor ID, readable local transcript, and original cwd; rerun requires a recorded launch vector. Claim and launch are idempotent on the predecessor. Backoff, cancellation during backoff, OOM classification, and exit-75 requeue are unchanged. Each binding supplies `resume_args()` and `transcript()`; the scheduler contains no vendor checks. For ACP recovery prefer `session/resume` (no replay); if `session/load` is used, suppress replayed `assistant.text` and `tool.*` events.

---

## 7. Permissions

### 7.1 Two independent layers

Arbiter permissions decide **what a principal may ask Arbiter to do**. Vendor permissions decide **what the model may ask the vendor to do**. Neither substitutes for the other.

### 7.2 Arbiter principals

| Principal | Credential | Scope |
|---|---|---|
| Operator | operator bearer token / HttpOnly cookie | All actions, board, events, approvals, scheduler controls |
| **Host** | per-vendor host token, `host-token.<vendor>` in the state directory (owner-only) | Attach, hook and heartbeat its own vendor's conversations; record `conversation` mappings; mark attention; for sessions it attached, read the inbox, report/message/reserve/release/checkpoint/delivered, and raise or cancel approvals and read their answers. Never `approve`, `answer`, `pause`, `resume`, `recover`, settings, events, or launch links |
| Session | per-session bearer token held by supervisor, MCP, or CLI child | Own session plus job/hold children it registered, including `finish` |
| Child job/hold | derived token | Limited to own `finish`/`extend`/`report` by parent |
| Board browser | same-origin cookie from single-use link | Operator actions only; no bearer in JavaScript |

Session-token allowlist (`server.SESSION_ACTIONS`): `heartbeat`, `report`, `reserve`, `release`, `checkpoint`, `delivered`, `finish`, `message`, `ack_message`, `approval_request`, `approval_cancel`, `track`, `extend`, `requeue`, `handoff`, `hook`, `adopt`, `cancelling`. Everything else requires operator or host where explicitly listed, including `pause`, `resume`, `answer`, `approve`, `decline`, `recover`, `auto_recover`, `operator_message`, `save_settings`, event streams, and launch links.

Redesign changes:

- The allowlist becomes a manifest-driven table with a test that every action in `Store.apply()` is classified as `operator`, `host`, `session`, `child`, or `internal`.
- In native mode, `_meta["ai.opencode/sessionID"]` selects among conversations attached by the host token; it is never an authorization credential. In ACP mode the session token is already scoped, so `_meta` is only a consistency check.
- Tokens are secrets in `connection.json`/state or 0600 files, never argv or process listings. Managed children never receive `connection.json`'s operator token.
- There is one host token per vendor and OS user, not per project. OpenCode's shared service is one per user and serves every project, and same-user processes are outside the threat model, so a per-project token would add issuance and storage without adding a boundary.
- A host token is not rotated on a timer. Like the operator token it survives daemon restarts, because long-lived plugin processes read it once. `arbiter host-token --rotate <vendor>` replaces it, `arbiter uninstall` revokes it, and the daemon reissues it when the file is missing, a symlink, or not owner-only. A plugin that gets a 401 re-reads the file once and retries, so rotation needs no OpenCode restart.
- The answer policy (§6.4) is operator configuration. A session token, the host token and a peer message can neither change the mode nor read the judge's instructions.

**Threat model:** these layers stop a confused model, a peer message, or a buggy plugin from widening authority. They do **not** stop a deliberate same-user process from reading 0600 files: today `Client` falls back to `connection.json`, `arbiter` is on the guard's read-only list, and children can read the same file. Closing that gap requires separate OS users or a helper that never exposes the operator token to agent processes; that is out of scope here but must be stated in operator docs.

### 7.3 Vendor-side routine tool set

Exactly these coordination operations are preapproved in a managed child. Adding a tool to `mcp.TOOLS` must not silently grant trust.

```
report, inbox, ack_message, message, reserve, release, checkpoint
```

`finish` is deliberately excluded from *preapproval* but remains callable with a session token. It raises an operator-visible approval in Codex and Claude, whose defaults ask; OpenCode's default does not, which §12 leaves as an open decision.

| Vendor | Mechanism | Notes |
|---|---|---|
| Codex | `-c mcp_servers.arbiter.tools.<tool>.approval_mode="approve"` | Fixed allowlist in `codex_command()` |
| Claude | `--allowedTools mcp__arbiter__<tool>` + `--permission-prompts host --permission-prompt-tool stdio` | Without the stdio prompt tool, host prompts are denied silently |
| GAIA | CLI subcommands; no MCP | Confirmations still go through the approval broker |
| OpenCode native | No rule changes: the user's own policy decides, and OpenCode's base policy already allows MCP tools | Plugin `permission.evaluate` only holds `shell` |
| OpenCode ACP | `mcpServers` on `session/new`. OpenCode's base policy allows every action, so requests arise only where the user's rules say `ask`; the supervisor then answers `once` for the routine set and sends the rest to the board | Only `allow_once` / `reject_once`; never `allow_always` |

Canonical MCP tool names lose the `arbiter_` prefix; the server name supplies it (`arbiter` + `report` → `arbiter_report`, `mcp__arbiter__report`). Old prefixed names remain aliases through the migration (§10).

### 7.4 Command guard vs permission denial

A resource hold is **not** a permission denial. In OpenCode use `permission.evaluate` only for `shell` and change `allow`→`deny` with the `WAIT` reason. Do not add a global `shell` deny/ask rule: configured denies skip the hook and lose wait instructions, and a global `ask` overrides user policy. Self-gated and read-only commands pass through.

---

## 8. ACP binding

ACP is one binding, not the universal interface. The abstract contract in §5 remains authoritative; ACP is a mapping onto it.

### 8.1 When to use it

- **ACP**: managed headless sessions — one `opencode acp` child per managed conversation (its subagent sessions included), `session/new|load|resume|fork`, prompt/cancel, permission requests, client-supplied MCP servers, usage updates.
- **Native plugin**: existing interactive OpenCode sessions — the only surface that can attach to a user-started session and inject into it via the shared server.
- Keep native app-server / stream-json bindings for Codex and Claude; an ACP bridge is optional and never required.

### 8.2 Transport and handshake

`opencode acp` starts as a child with `arbiter agent opencode --binding acp`. Newline-delimited JSON-RPC over stdin/stdout; stdout is protocol-only. The supervisor sends `initialize`, records `agentCapabilities` (`loadSession`, `sessionCapabilities.{resume,fork,list,close}`, `promptCapabilities`, HTTP MCP), and intersects with the manifest. On 2.4.2 the handshake answers with `protocolVersion: 1` and those capabilities, and `session/new` returns a `ses_…` ID, all without a model call.

### 8.3 Mapping

| Contract concept | ACP message | Rule |
|---|---|---|
| `conversation.opened` | `session/new` result `sessionId` or `session/resume` | `cwd` absolute; store project directory; record `ses_ → s_` mapping |
| `user.prompt` | `session/prompt` | One prompt at a time; second prompt is queued by the supervisor, never dropped |
| `coordination.command` | `session/prompt` with `[Arbiter command <id>]` prefix | Mark delivered after admission; mid-turn pause relies on the guard's draining denial |
| `peer.message` | `session/prompt` with attribution | No ACP synthetic-message API; passive notes need the native plugin or become attributed prompts |
| `session.resume` | `session/resume` for recovery | Checkpoint return itself needs no ACP call; `session/load` replays messages and must suppress replayed events |
| `session.interrupt` | `session/cancel` | Only with `operator_authorized: true` |
| `permission.requested` | client-side `permission_request` | Offer only `once`/`reject`; map to approval ID; never choose `always` |
| `attention` | permission request still open | Advisory "needs you" mark |
| `assistant.text` / `tool.*` | `session/update` notifications | Child sessions carry `_meta["opencode/child-session"]` and must not create Arbiter sessions; prefix call IDs as ACP does |
| `turn.completed` | `session/prompt` result `stopReason` + `usage` | Record usage; never release a reservation here |
| `finished` | `session/close` / `session/delete` / process exit | Supervisor emits final `finish` |

The supervisor supplies a stdio MCP server named `arbiter` in `session/new|load|resume|fork`, with the session-scoped token in its environment. OpenCode attaches it to the session's directory for the life of the ACP process, and a same-named server replaces the earlier one, which is why one child serves one managed conversation (§4.2). ACP supports no MCP over ACP and no OAuth for client-supplied HTTP servers; stdio is correct.

### 8.4 ACP gaps the supervisor must fill

- No Arbiter reservation/inbox/checkpoint vocabulary: those remain MCP/CLI calls.
- No durable approval memory: the broker stays in Arbiter.
- No transcript read API: use `transcript.sqlite`, with `transcript.api` only when an HTTP server is available.
- One prompt at a time and no mid-turn queued prompt: declare `input.queue`, `input.one-at-a-time`, and `pause.input-boundary`; do not claim `pause.checkpoint` for ACP.
- Auth uses provider credentials already in OpenCode; `auth_required` becomes a session error, never an Arbiter prompt for secrets.
- Config reload cancels pending permissions/forms → `permission.withdrawn`.

---

## 9. Transcript and recovery interface

```python
class TranscriptProvider(Protocol):
    def valid_id(self, value: str) -> bool: ...
    def paths(self, external_id: str) -> list[Path]: ...          # read-only, no symlinks/FIFOs
    def page(self, external_id: str, before: int | None) -> dict: ...
    def usage(self, external_id: str, previous: dict | None) -> dict | None: ...
    def can_resume(self, external_id: str) -> bool: ...
    def initial_cwd(self, external_id: str) -> str | None: ...
```

`transcripts.py` becomes a registry keyed by vendor. OpenCode uses `transcript.sqlite` (local session DB; `opencode debug paths db`) and optionally `transcript.api` (`/api/experimental/session/{id}/log`) when a server exists; headless ACP may have no HTTP server, so API support is advertised only when reachable. Never mutate vendor state. A missing transcript produces a specific reason: "no readable local OpenCode session for `ses_…`".

---

## 10. Migration from the current design

Clean redesign, in dependency order. The inventory below is explicit because earlier drafts under-counted vendor-specific sites.

1. **Principals and registry first.** Add `arbiter/bindings.py` with `BindingManifest`, config allowlist, entry-point discovery, host token issuance, and conformance tests. Preserve `operator.inbox_response` and automatic approver names (`core.py:1131-1135`, `operator.py:27-52`).
2. **Per-vendor `valid_id`.** Replace the single UUID regex in `transcripts.py:14,19`; update callers in `core.py:159,409,808` and `recovery.py:38` to use `binding.manifest.id_pattern`, so `ses_…` validates.
3. **Explicit capability migration.** v3→v4 rewrites historical sessions as well as live ones (`SCHEMA_VERSION = 3`, `core.py:23`; claims copy capabilities at `core.py:768`):

   | v3 token | v4 token |
   |---|---|
   | `stdio-json-rpc` | `transport.app-server` |
   | `stream-json` | `transport.stream-json` |
   | `json-lines` | `transport.json-lines` |
   | `steer-active-turn` | `input.steer` |
   | `queued-input` | `input.queue` |
   | `cooperative-pause` | `pause.checkpoint` |
   | `cooperative-pause-at-input-boundary` | `pause.input-boundary` |
   | `resume-thread` / `resume-session` | `session.resume` |
   | `cli`, `mcp`, `hook`, `poll-inbox` | `delivery.cli`, `delivery.mcp`, `delivery.plugin-event`, `delivery.mcp` |
   | `interactive-terminal` | `terminal.interactive` |

   Claude and GAIA already declare input-boundary pauses; the "checkpoint mandatory" rule in early drafts was wrong. Keep their behavior.
4. **Extract the generic supervisor.** Move vendor logic out of `core.py:295-324,543`, `server.py:391-409,215,416`, `adapters.py` (`run_agent`), `recovery.py:34-35`, `terminal.py:36`, `cli.py:116,169,173`, and `install.py:127-140,357-358` into bindings. `deliver_to_peer()` becomes a capability-driven strategy, and Codex hosting becomes the binding-provided *hosted* liveness that OpenCode's plugin heartbeat also uses (§6.1). The vendor approval shapes in `arbiter/approvals.py`, `frontend/src/model.ts:139-156` (`confirmationResponse`) and `frontend/src/panels.tsx:275-281` (`approvalTitles`) move behind the normalized `prompt` (§6.4).
5. **Canonical MCP names with aliases.** Rename to short names and update Claude/Codex allowlists, installer, and instruction text (`adapters.py:18`, `hook.py:21-29`, `install.py:23-100`). Accept old `arbiter_*` calls as aliases for at least one release to preserve recovery of pre-upgrade sessions and in-flight sessions; changing the hook command forces Codex `/hooks` re-trust (`docs/protocols.md:38`).
6. **Directory installer for OpenCode.** `arbiter install` copies the bundled plugin (new package data) to `<opencode config dir>/plugins/arbiter/` with a marker file and issues the host token; uninstall removes that directory and revokes the token. No OpenCode config file is parsed or written, so `install.py:190-216` keeps its JSON handling for Claude and Codex.
7. **Registry-driven CLI/state.** `arbiter agent/hook/register` choices and `KINDS`/`PROVIDERS` come from the registry; vendor sessions default `kind == provider`, with reserved kinds protected.
8. **Add OpenCode ACP binding and native plugin.** Add OpenCode to skill text and board grouping. The plugin runs in managed mode when `ARBITER_SESSION` is set, and reports its version on attach so the board can flag a copy older than the daemon.
9. **Transcript registry.** Implement `TranscriptProvider` per vendor including OpenCode; add board recovery for `ses_…`.
10. **Approvals in attached sessions.** First make `arbiter approve`, `decline` and `answer` refuse to run from an agent's shell and take them off the guard's pass-through list. Then let hooks and the host scope raise approvals, add the board switch and `approval_wait_s`, and ship OpenCode's `ctx.permission.reply` path, which is already checked. Claude and Codex follow after one live run each of a `PermissionRequest` decision; their hook timeout rises from 5 s to cover the hold, which Codex asks the user to re-trust once in `/hooks` (§6.4).
11. **Answer policy.** Add the `answers` settings and the normalized tool vocabulary to each binding, fold `scheduler.auto_approve_inbox` and `operator.approve_inbox` into rules and the judge under their current names, and record every automatic answer. For Claude, add `PreToolUse` on `AskUserQuestion` and `ExitPlanMode` and an `Elicitation` hook beside the existing `PermissionRequest` hook.

The scheduler's admission algorithm does not change; the migration is about where vendor knowledge lives.

---

## 11. Acceptance tests

1. **Install footprint:** `arbiter install` writes only `<opencode config dir>/plugins/arbiter/` and the host token. `opencode.json(c)` is byte-identical afterwards, decisions under existing user rules (`shell rm * deny`, `git * allow`, `arbiter_* ask`) are unchanged, and uninstall removes only the directory its marker file claims.
2. **Guard scope:** while draining, `arbiter_checkpoint`/`report`/`inbox` are never denied, and only `shell` is guarded.
3. **Plugin budgets:** daemon down or answering 5xx → the shell command runs at once; daemon slow → it runs within the 15 s request budget; a command held for a busy resource gets the `WAIT` text after `wait_inline_s` and the turn continues.
4. **Multi-session MCP:** two `ses_…` sessions call `arbiter_report`; each lands in its own Arbiter session, a subagent's call lands in its root conversation's session, `_meta`/host-token mismatch is rejected, and no generic external session is created.
5. **No double attach:** a session under `arbiter agent opencode` is not also attached by the plugin, which sees `ARBITER_SESSION`; exactly one `arbiter` MCP server is registered; two managed conversations never share an `opencode acp` process.
6. **Re-entry after timeout:** retried `checkpoint` and `reserve` create no duplicate reservation and no "no pending pause" error.
7. **ACP:** second prompt is queued; `allow_always` is never chosen; `auth_required` becomes a session error; child-session updates create no Arbiter sessions; `session/load` replay does not re-report.
8. **Config reload:** pending permission is closed as `cancelled` on `config.updated`.
9. **Migration:** every legacy capability token maps correctly in v3 state, a pre-upgrade session remains recoverable, old `arbiter_*` calls work via aliases, and `operator.inbox_response` still matches.
10. **Version gating:** untested OpenCode version degrades to attach-only with no auto-approved tools.
11. **Session end:** `session.deleted` ends an attached session. An unloaded location makes it stale and then ends it once it has no reservation, while a hold on it lasts until its own ETA and grace. A plugin reload inside `stale_seconds` keeps the same Arbiter session ID.
12. **Permission matrix:** every `_g_*`/`_a_*` handler is classified; host scope cannot `approve`/`answer`/`resume`; managed child env contains no operator token.
13. **Board prompts:** the board answers a Codex command approval, a Claude tool prompt, a GAIA confirmation and an ACP form elicitation through the normalized `prompt`, with no vendor shapes left in `frontend/`; a URL-mode elicitation renders as `external` and takes no input.
14. **Attached approvals:** with board answering off, a prompt in an interactive session behaves as it does today. With it on, an OpenCode prompt appears on the board while the TUI dialog stays usable and the first answer wins; a Claude or Codex `PermissionRequest` hook holds for at most `approval_wait_s`, delivers a board allow or deny for exactly that call, and falls through to the terminal prompt when nobody answers; a matching rule answers without a hold; and `arbiter approve` run from the agent's own shell is refused.
15. **Answer policy:** in `manual` nothing is answered automatically. In `rules`, an allow rule answers a shell request only when every simple command in it matches, a deny rule beats an allow rule, and a `manual` rule keeps the judge out. In `judge`, a tool-less model call answers inside its budget; an invalid, late or failed reply falls back to manual; the reason is recorded; and an `external` request is never sent to it. A session token cannot read or change the policy.
16. **Questions:** a Claude `AskUserQuestion` and an MCP elicitation are answered from the board through their hooks; an OpenCode form appears on the board and a board answer reaches it; a question in an attached Codex session stays in the session.

Run `python -m unittest discover -q` and `npm run build --prefix frontend`; live checks follow `docs/protocols.md` against real binaries.

---

## 12. Decisions on the open questions

Settled on 2026-11-29. Each decision is written into the section it names.

1. **Plugin packaging: a local directory shipped inside Arbiter, not an npm package** (§4.2). OpenCode discovers plugin directories under its config directory's `plugins/` with no config entry, so the installer edits no OpenCode file. The plugin is one dependency-free JavaScript file from the same release as the daemon, and needs no network, Node toolchain or npm scope.
2. **MCP stays on the classic `initialize` handshake, `protocol: "legacy"`** (§4.1). In OpenCode the only feature gated on the 2026-07-28 revision is connection sharing across directories (`pool`), which a small local stdio server does not need, and the same server must keep serving Claude Code and Codex. Session identity does not depend on the revision: attached sessions are selected by `_meta` under the host token, and a managed conversation gets its own `opencode acp` child (§8.3). Revisit if a client drops the classic handshake.
3. **The board renders a normalized `prompt`, never vendor JSON, and attached sessions are not foreign to the broker** (§6.4). Confirmations and flat forms are answerable; URL-mode and unrecognized requests are shown as `external`. A prompt in a session the user started becomes an approval too, answered through the Claude and Codex `PermissionRequest` hooks and OpenCode's permission reply. Hooks hold a request only when something can answer it. The native plugin changes no permission rules either way.
4. **No idle timer, and `wait_inline_s` stays one knob at 240 s** (§6.1, §6.5). An attached OpenCode session is hosted like a Codex app-server conversation: it follows the plugin's heartbeat, explicit deletion, and its own reservations. Daemon failures use the hook's existing 15 s and 3 s request budgets.
5. **Host tokens: one per vendor and OS user, rotated on demand** (§7.2). No timer and no per-project tokens.
6. **Everything a session would ask its user goes to Arbiter, which answers by setting** (§6.4). Permission prompts, questions and elicitations become approvals in attached and managed sessions alike. The operator picks `manual`, `rules` or `judge`, with a default, a separate choice for permissions and for questions, and a per-session override.

Checked against an isolated `opencode 2.4.2` server, with scratch config, data and state directories and no model call:

- A plain `{ id, setup }` export in `<config dir>/plugins/<name>/index.js` is discovered and runs under both `opencode serve` and `opencode acp`, with no `package.json`. Plugins activate after their location has booted: the first `/api/plugin` call returned an empty list.
- `ctx` exposes `permission.hook/list/reply`, `session.hook/update/prompt/synthetic`, `tool.hook`, `shell.hook`, `event.subscribe`, `mcp.transform` and `storage`, and `import("@opencode/plugin")` resolves without an install step.
- The plugin sees the environment of the process that launched its server, and `process.execPath` is the OpenCode binary.
- `opencode acp` answers `initialize` with the documented capabilities and `session/new` with a `ses_…` ID.
- For a session shell command, `shell.hook("create.before")` receives exactly `command`, `cwd`, `timeout`, `shell` and `env`. A variable it sets reaches the command, the server's inherited environment reaches it too, and nothing in it names the OpenCode session.
- The plugin context has `permission.hook/list/get/reply/assert` and no form reply.
- A plugin answers a prompt in a session it did not create: a permission request raised through the API reached the plugin as `permission.asked`, `ctx.permission.reply` with `once` resolved it, and `permission.replied` followed with nothing left pending.
- A plugin receives `form.created` with the whole form and `form.replied` with the answer, and the server's form reply route answers a form in a session another client created.

Still to check with a real model turn, before a binding declares the capability:

- Which session ID a subagent sends in `_meta["ai.opencode/sessionID"]`. A real root conversation sent its ID to the `legacy` MCP server.
- How an ACP permission request names an MCP tool, so the supervisor can recognize the routine set.
- Whether configuration reload stops the previous plugin instance. Location unload stopped the plugin heartbeats.
- Whether Claude Code's terminal dialog stays usable while a `PermissionRequest` hook is still running.
- Whether OpenCode MCP elicitations raise `form.created` in a live turn. A real `question` tool call created a form and received Arbiter's answer.
- Shell attribution with concurrent conversations. The plugin pairs the command segments from `permission.evaluate` with the later `create.before` call and sets `ARBITER_CONVERSATION` when exactly one conversation matches.

Open decisions:

- **`finish` in managed OpenCode children.** OpenCode's base policy allows every action, so a managed OpenCode child prompts only where the user's own rules say `ask`, and `arbiter_finish` does not prompt at all. Codex and Claude ask by default, which is what makes `finish` operator-visible today (§7.3). Recommendation: stop offering `finish` to managed children, since the supervisor already records shutdown (§5.2), rather than tightening the user's OpenCode policy.
- **What the judge sees.** The draft gives it the request alone. Adding the session's recent turns would inform it better and would give the session's own text more room to steer it.
- **Whether the judge may deny.** The draft lets it allow, deny or defer. Allow or defer only is the stricter option.
- **Defaults.** `manual` everywhere, `approval_wait_s` at 300 and `judge_timeout_s` at 60 are proposals.

---

## 13. Implementation status

Built and covered by the unit suite (`python -m unittest discover -s . -p 'test_*.py' -t .`) plus the live checks in `docs/protocols.md`:

- The binding registry, the capability vocabulary and the schema 3 → 4 migration; registry-driven CLI choices and session kinds; per-vendor conversation IDs.
- A vendor-neutral supervisor: `run_agent` has no vendor branches.
- Unprefixed MCP tool names with the older names as aliases; `reserve` and `checkpoint` that survive a retry; `finish` offered only to hand-registered sessions.
- The host principal, per-vendor host tokens and the classification of every store action.
- The normalized prompt, the three answer modes with rules and the judge, approvals for attached sessions through the Claude Code and Codex hooks, and the guard against a session answering its own prompts.
- OpenCode: the ACP runtime, the plugin and its installer, hosted liveness, subagent aliases and the transcript reader.
- The board: prompts and forms rendered from the normalized prompt with no vendor shapes, the answer settings, and the per-session board switch.
- Binding-selected shared-host liveness, immediate message delivery and local transcript readers.
- Attached OpenCode form replies through an explicitly configured loopback server. Unsupported and unconfigured forms continue in OpenCode.
- Live `PermissionRequest` answers in Claude Code and Codex, plus `AskUserQuestion`, `ExitPlanMode`, and `Elicitation` in Claude Code. Real attached OpenCode turns verified MCP session identity, inbox steering after a tool call, queueing at the end of a turn, an answered question, and a 225-second inline shell wait with a 240-second budget. A managed ACP turn also completed with a real model.

Not done, or done differently from the sections above:

- **The supervisor does not preapprove the routine tools over ACP.** OpenCode's base policy allows MCP tools; where a user's policy asks, the request goes to the answer policy like any other.
- **A manifest has `mode` and `binding`** instead of a set of bindings (§3).
