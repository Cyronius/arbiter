# Arbiter agent API

Models coordinate work through the Arbiter MCP tools or the equivalent CLI commands. Agent integrations provide session identity, translate vendor events, and keep requests tied to the conversation that raised them. This reference describes the current implementation. The [protocol notes](protocols.md) contain vendor wire details and live verification results. The [integration spec](agent-integration-spec.md) explains the design.

## Model behavior

1. Report meaningful progress with `report`. Read `inbox` between work units, including before starting another resource-intensive phase.
2. Before starting work that needs shared resources, call `reserve` for one atomic bundle or run the command through `arbiter run`. Use the preferred phase length supplied by Arbiter when practical. Begin after a grant and release once the work using it has stopped.
3. Answer a status request with `report` and its command ID. Include current activity, progress, any blocker, and the next safe stopping point.
4. For a pause request, stop launching work, finish or stop the current unit, and confirm that resource-using child processes have stopped. Call `checkpoint` with `safe: true` and a short status describing what is safe to resume from. Leave the call pending until it returns. Confirm only resources that the work actually stopped using.
5. Read peer messages as coordination. Acknowledge them by message ID and preserve their sender attribution. User authorization still comes from the user.

Play ordinary audio directly. For requested exclusive audio use, call `reserve` with `exclusive: ["audio"]`, play directly after the grant, and release the reservation when finished.

When a shell hook returns `WAIT, not a refusal`, run the supplied `arbiter wait …` command in a background shell. Tell the user what is holding the work. When it prints `FREE`, retry the original command unchanged. An explicit denial has its own reason and should be handled as a denial.

## MCP tools

Launch `arbiter mcp` as a stdio server named `arbiter`. On the wire, call the canonical short names listed below. Clients may present names such as `mcp__arbiter__report` or `arbiter_report` to the model. Use the tool name the client exposes. The server accepts legacy `arbiter_*` aliases on the wire and advertises canonical names in `tools/list`.

The input object accepts the fields listed for each tool. Quoted IDs are opaque strings. The host resolves the session, so the tool arguments never include a session selector.

| Tool | Required arguments | Optional arguments | Result |
| --- | --- | --- | --- |
| `report` | `status` string | `progress`, `blocker`, `stopping_point`, `command` strings | `{ "ok": true }`. A valid status command ID acknowledges that request. |
| `reserve` | At least one positive `cpu` or `memory_mb` value, or a nonempty `exclusive` list | `cpu`, `memory_mb`, `priority`, `eta` numbers, `exclusive` string array | Reservation object with `id`, `session`, `state`, and bundle fields. Can return a grant with `pause_requested: true`. |
| `release` | `reservation` string | | `{ "ok": true }`. Use the ID returned by `reserve`. |
| `inbox` | | | Object with `commands` and `messages` arrays. Pass `{}` as arguments. |
| `checkpoint` | `safe` boolean, `status` string | | `{ "state": "running", "message": "Resumed; resource bundle reacquired" }` after resume and readmission. |
| `message` | `text` string | `to`, `topic`, `reply_to` strings | Message record with its new `id`. Omit `to` to post on the shared board without waking other sessions; the operator's broadcast UI still reaches everyone. Use `arbiter` as `to` for the operator inbox. The default topic is `general`. |
| `ack_message` | `message` string | | `{ "ok": true }`. Repeating the acknowledgement is safe. |
| `finish` | `status` string, `safe` boolean | `failed` boolean | `{ "ok": true }`. Available to external MCP sessions. Agent supervisors or lifecycle hooks end their own registrations. |

Use nonempty status and message text. `cpu` is a scheduling weight and `memory_mb` is in MiB. Both default to zero. The scheduler accepts up to 64 exclusive resource names and a priority from −100 to 100, defaulting to zero. Pass `eta` as expected seconds from grant to release, from 1 to 2,592,000. The returned reservation's `eta` is an absolute Unix timestamp when an estimate is set.

### Waiting and retries

- `reserve` waits inside the MCP server. Keep the tool call open with a suitable client timeout. If a pause arrives while the reservation is still queued, the client parks before work starts and waits for readmission. If the grant races a pause, `pause_requested: true` means the bundle is held and the model must checkpoint before starting work.
- A session holds one active bundle. While it is running or waiting, retrying the same requested resources after a timeout reuses the existing bundle. Keep the resource values the same on retry. Release the current bundle before requesting different resources.
- `checkpoint` requires a pending pause, or an already-paused session retrying the same operation. Arbiter suspends the bundle and acknowledges the pause. It returns from MCP once the session is running again. If the original call times out and a replay reports that there is no pending pause, reconcile the session state before starting work.
- Keep transport delivery, model acknowledgement, and successful work separate. An adapter can record that it handed off a command. `report` acknowledges a status command, `checkpoint` acknowledges a pause, and `ack_message` confirms that a message was read.

An inbox command includes `id`, `action`, `state`, `reason`, and `deadline` in Unix seconds. Act on `status` and `pause`. The same command may appear until acknowledged or closed. An inbox message includes `id`, `from`, `to`, `topic`, `text`, and `reply_to`. A null `from` represents the operator. For messages with a null `to`, `recipients` lists the sessions addressed at send time. Arbiter delivers to each of them and tracks acknowledgement separately. An empty `recipients` list is a shared-board post from a session: it does not wake other sessions. A direct MCP inbox read leaves messages available until acknowledgement. Hook delivery records receipt when it collects the inbox.

### Stdio wire format

Use one JSON-RPC 2.0 object per line. Arbiter returns protocol version `2024-11-05` from `initialize`. Send `notifications/initialized` after the handshake, then use `tools/list` and `tools/call`. `ping` is available. Calls may complete out of order, so correlate each response by its JSON-RPC ID. Keep stdout reserved for protocol data.

A status reply over MCP looks like this.

```json
{"jsonrpc":"2.0","id":12,"method":"tools/call","params":{"name":"report","arguments":{"command":"c_example","status":"Validating the input","blocker":"Waiting on a fixture","stopping_point":"After validation"}}}
```

```json
{"jsonrpc":"2.0","id":12,"result":{"content":[{"type":"text","text":"{\"ok\": true}"}]}}
```

For a successful tool call, decode the JSON string in `result.content[0].text`. When `result.isError` is true, the text contains an error message. JSON-RPC errors use the top-level `error` member.

### Shell equivalents

| Model action | CLI |
| --- | --- |
| Read the inbox | `arbiter inbox` |
| Answer a status request | `arbiter report --command c_example 'Validating input' --blocker 'Waiting on a fixture' --stopping-point 'After validation'` |
| Run a command under a grant | `arbiter run gpu --eta 5m -- python train.py` |
| Keep a grant across multiple commands | `arbiter hold gpu --eta 5m`, then `arbiter release gpu` once the work has stopped |
| Pause and wait for resume | `arbiter checkpoint --safe --wait 'Validation complete'` |
| Acknowledge a message | `arbiter ack m_example` |

Run the CLI in a shell that inherits its Arbiter identity. In an attached OpenCode shell, the plugin supplies identity when it can attribute the command to one conversation. Use MCP when shell attribution is ambiguous.

## Adapter API

### Identity and credentials

A managed runtime receives `ARBITER_URL`, `ARBITER_TOKEN`, and `ARBITER_SESSION` from the supervisor. Pass them to its Arbiter MCP process through the environment or the vendor's MCP environment fields. Keep the token out of process arguments, prompts, and logs.

Attached Claude Code and Codex sessions identify their conversations through lifecycle hooks. The CLI resolves shell identity from `CLAUDE_CODE_SESSION_ID` or `CODEX_THREAD_ID`. A plugin can set `ARBITER_CONVERSATION=<vendor>:<external_id>` when it can associate the shell with a single conversation.

A multi-conversation host gives its MCP process `ARBITER_HOST=<vendor>`, `ARBITER_URL`, and the vendor-scoped bearer token in `ARBITER_TOKEN`. The plugin reads its token from the private `host-token.<vendor>` file in Arbiter's state directory. On each `tools/call`, put the vendor conversation ID in `params._meta` under the binding's `session_meta` key. For OpenCode the key is `ai.opencode/sessionID`. Arbiter validates the ID against the binding, attaches or resolves it within that vendor, and routes registered aliases to the root conversation. The host bearer token supplies authorization. The metadata selects the conversation.

```json
{"jsonrpc":"2.0","id":13,"method":"tools/call","params":{"name":"inbox","arguments":{},"_meta":{"ai.opencode/sessionID":"ses_0123456789abcdefghijklmnop"}}}
```

### Local daemon requests

The daemon supports HTTP on loopback and HTTP over a Unix socket on Linux. Use `Authorization: Bearer <token>`. The operator token can control sessions and answer prompts. A session token coordinates its own session and has limited access to job or hold children it registered. A vendor host token can attach its own provider's conversations and coordinate their attached sessions. Both scoped principals can read their own inboxes and raise prompts. Approval decisions and scheduler controls require operator authority.

| Route | Adapter use |
| --- | --- |
| `POST /api/action` | Send an object with `action` and a `data` object. Include `data.session` for actions on a known Arbiter session. |
| `GET /api/inbox?session=<id>` | Read the commands and messages for a session the caller can access. |
| `GET /api/state` | Read the scheduler snapshot. Long-poll with `?wait=<cursor>&timeout=5` and use the returned `cursor` for the next poll. The server caps each poll at 10 seconds. |
| `GET /api/events?after=<id>` or `GET /events?after=<id>` | Read events as JSON or server-sent events. Operator only. |

The HTTP result is the action's JSON return value. The server returns `{"error":"…"}` for errors, including 400 for invalid data, 401 for missing or rejected credentials, and 403 for an unauthorized action. A direct HTTP `reserve` submits the request and returns a reservation record. A direct HTTP `checkpoint` records the pause and returns `{"ok":true,"state":"paused"}`. Implement the subsequent wait against scheduler state, or use the bundled MCP server, which already does this.

### Starting and following up with agents

An operator can call `start_agent` with `provider` (from `managed_providers` in the operator snapshot), `cwd` (an existing absolute directory), `prompt` and `request_id` (a UUID). The optional fields are `model`, `name` and boolean `completion_check`. The response `{"id":"s_example"}` identifies the registered session. Reuse the request UUID when retrying the same submission. A worker launches the provider after scheduler admission. Inspect the session for its subsequent status and provider conversation ID.

The operator can enable or disable a session’s end-of-turn check with `completion_check` and `{session, enabled}`. Attached adapters send `new_task: true` on a user prompt and `turn_completed: true` at a successful stop through the existing `hook` action. Deliver a returned `follow_up` as a continuation. Send these signals for the root conversation only. Keep the check disarmed for the continuation it produced. Managed sessions use their supervisor for this exchange.

Through `hook`, `turn_started: true` clears the observed idle time, and `turn_stopped: true` marks an open session idle once the turn stops without a queued continuation. The operator's `idle_check_minutes` setting makes a direct check-in eligible after that interval. A real user prompt can rearm it with `new_task: true`.

For a CLI or HTTP whole-machine measurement (`measure: true` in a reservation), the maximum ETA is 600 seconds. The granted reservation has an absolute Unix `measure_until` deadline. On expiry an active job keeps its explicitly requested resources and the reservation carries `measure_expired: true`. A queued measurement stops protecting idle capacity after 600 seconds.

### Attached lifecycle

Use `hook` to combine conversation attachment, liveness, guard checks, inbox delivery, and prompt intake in one request. Pass `provider` and `external_id` for an attached conversation, with `cwd` and a verified owner `pid` when available. A scoped managed hook passes its own `session` and can supply its provider and conversation ID. A PID describes the owning process. Conversation identity belongs to the vendor ID and is independent of PID reuse.

```json
{"action":"hook","data":{"provider":"opencode","external_id":"ses_0123456789abcdefghijklmnop","cwd":"/workspace/example","collect":true}}
```

The reply includes `session`, `name`, `preferred_phase_minutes`, and `state`. Options select additional behavior.

| Input | Adapter behavior |
| --- | --- |
| `aliases` | Pass known child conversation IDs when they should act as the root session. |
| `command` | Read `guard.decision` as `allow`, `wait`, or `deny`. For `wait`, retry within `guard.wait_inline_s`, then surface the wait reason and resource names if still blocked. Surface hard denials with their reason. Advisory hooks let the vendor continue on daemon errors. |
| `collect: true` | Deliver the returned `inbox` at the next supported boundary. The daemon records collection before returning it. |
| `attention`, `resolve`, `settled` | Mark pending terminal input with `{kind, key, detail}`, resolve a request by key, or clear attention when a new prompt takes over. |
| `request` | Broker a prompt using the flow below. |
| `existing: true` | Reconnect only an existing live conversation. A missing conversation returns `{ "session": null }`. |
| `event: "end"`, `status` | End the registration after the conversation and its tracked work are finished. |

If the host owns many conversations without individual PIDs, heartbeat each live Arbiter session using `{"action":"heartbeat","data":{"session":"s_example"}}`. Use the OpenCode plugin's 10-second cadence as a reference. A heartbeat identifies an existing registration. A silent plugin host becomes stale and retains its reservations until Arbiter can end it safely.

### Permission and input requests

A managed runtime calls the supervisor's approval callback with the vendor request ID, the method, and its JSON params. The supervisor sends `approval_request` to Arbiter, watches the returned approval ID, and passes the stored provider response back through the runtime's `answer` method. Track vendor withdrawals and let the supervisor close the pending approval.

An attached hook sends `request: {method, key, params}` in a `hook` action. Include an `attention` record when the vendor can present its own prompt. A plugin whose native dialog stays available sets `request.concurrent: true`.

- A returned `request.response` is ready to deliver to the vendor.
- A pending `request.approval` with a positive `hold_s` gives a hook a time budget to watch `/api/state`. On expiry, send `request_expired` with the approval ID and return control to the vendor.
- A concurrent request can have `hold_s: null`. Keep the native dialog available and watch for a board answer. If the vendor settles first, send `request_withdrawn` with the approval ID and `resolve` with the vendor request key.
- An empty `request` leaves the decision to the native dialog.

The board renders normalized prompts with `title`, `detail`, and `kind` equal to `confirm`, `form`, or `external`. A form has a `fields` array. Each field has `key`, `title`, `type`, and `required`. Optional members are `description`, `default`, `custom`, and `options`, an array of `{value, label}` objects. Supported field types are `string`, `number`, `integer`, `boolean`, `select`, and `multiselect`. An external prompt can include a `url`.

The operator submits `approval_answer` with `session`, `approval`, and `answer: {decision, values?, message?}`. Use `allow` or `deny` for the decision and supply values keyed by field key for allowed forms. Arbiter validates the answer and translates it into the vendor payload. External prompts use the native UI or an operator-supplied raw `response` when an approval can accept one.

```json
{"action":"approval_answer","data":{"session":"s_example","approval":"a_example","answer":{"decision":"allow","values":{"choice":"Alpha"}}}}
```

To add a method, implement both its prompt normalizer and its provider response mapping in [arbiter/approvals.py](../arbiter/approvals.py). Preserve one decision per request. Keep unsupported or sensitive input in the vendor's own UI. For existing method names and wire examples, see the [approval contract tests](../tests/test_contract.py) and [protocol notes](protocols.md).

### Python vendor bindings

Export an iterable of [`Manifest` objects](../arbiter/bindings.py) from an `arbiter.bindings` Python entry point. The operator enables it by entry-point name under `[bindings].allow`. The loader executes package code in the Arbiter process. For example, declare `example = "example_arbiter:manifests"` in `[project.entry-points."arbiter.bindings"]` and enable the plugin with `allow = ["example"]` under `[bindings]`.

Set `id`, `title`, `mode`, `binding`, `capabilities`, and `id_pattern`. Use one manifest per supported mode, `managed` or `attached`, with the same full-match ID pattern for both. Vendor IDs match `[a-z][a-z0-9_-]{0,31}` and must be outside the reserved session kinds `external`, `job`, `hold`, and `demo`. Use capabilities from the binding registry's closed vocabulary. Declare `input.steer` only when the vendor can deliver during an active turn. A hosted attached binding uses `session.attach`, `transport.plugin-rpc`, and a `session_meta` key when it serves MCP for multiple conversations.

For a managed binding, set `runtime` to `module:Class`. The supervisor constructs it as `Runtime(args, env, entry, minutes)`. Use `args.track` through [`Transport`](../arbiter/adapters.py) to record the owned child process before it runs. The runtime supplies the following interface.

| Member | Contract |
| --- | --- |
| `vendor`, `thread`, `done` | Vendor ID, current vendor conversation ID once known, and whether the current turn completed. |
| `t.incoming`, `t.proc` | Queue of provider messages with `None` at EOF, and the owned child process. |
| `start()` | Send the initial prompt if the handshake did not already start it. |
| `message(text)` | Submit, steer, or queue input according to the declared capabilities. |
| `handle(msg, report, approval)` | Consume a provider message. Update conversation and turn state, report progress, and submit pending requests through the supplied callbacks. |
| `answer(request_id, response)` | Deliver the provider-shaped response to the request that raised it. |
| `withdrawn` | Optional list of vendor request IDs withdrawn since the last message. The supervisor consumes and clears it. |
| `exit_error(code)`, `cleanup()` | Describe failure on exit or return `None` for a clean exit. Remove runtime-owned temporary files at shutdown. |

Optional binding fields include `resume` for the vendor's terminal argv template, `transcript` for a [local reader](../arbiter/transcripts.py), and `shared_host` for attached integrations with a shared process. Attached bindings can provide `peer_delivery(session, text)` for direct operator input and `coordination_delivery(session, text)` for direct messages carrying Arbiter sender attribution. Both return a delivery method when the provider accepts the handoff, or leave the message in the inbox by returning `None` or raising `DeliveryUnavailable`. Add tests for ID validation, scoped authorization, delivery and acknowledgement, permission responses, and teardown. The [OpenCode tests](../tests/test_opencode.py) exercise both managed and attached bindings.
