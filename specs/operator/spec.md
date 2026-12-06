# OPERATOR — the built-in operator and board settings

Canonical spec for the scheduler rules that need no model, the optional operator model, the saved presets, and how board settings relate to the config file.

**Home repo:** arbiter
**Code:** `arbiter/operator.py` (`candidates`, `ask_model`, `parse_decision`, `run`, `judge`), `arbiter/core.py` (`operator_decision`, `operator_events_reviewed`, `save_settings`, `board_settings`, `operator_policy`), `arbiter/config.py`
**Tests:** `tests/test_operator.py`, `tests/test_http_mcp.py`, `tests/test_features.py`
**Source:** `a659fef` (operator, board settings), `98651b8`, `56ce904` (judge provider), `71cf114`

Terms:
- **Candidate:** an event that the operator model may act on: an inbox confirmation, a waiting reservation, a message to Arbiter, or a changed status.

## Scheduler rules (no model)

### OPERATOR-AUTO-APPROVE-INBOX: Approve routine Arbiter inbox reads
**Applies to:** arbiter
**Verification:** test

With `[scheduler] auto_approve_inbox` on, a confirmation for the Arbiter `inbox` tool is approved with no model. Other tools stay pending.

**Acceptance criteria:** with the switch on and no provider, an `mcp__arbiter__arbiter_inbox` request → `answered`, a `Bash` request → `pending`.

## Operator model

### OPERATOR-CANDIDATES: The model acts only on eligible events
**Applies to:** arbiter
**Verification:** test

The model sees candidate IDs, resource names, priorities and wait times. With message or status review on, it also sees excerpts of those events. With `approve_inbox`, only Arbiter inbox confirmations are eligible approvals. Command execution, file changes and other provider approvals stay manual. Arbiter checks each choice against the current state before it acts.

**Acceptance criteria:** with an inbox confirmation and a `make build` request, the only candidate is the inbox one. Choosing it gives `{"behavior": "allow", "updatedInput": {}}`, the build stays `pending`, and the decision is recorded. Choosing it again → `candidate changed`.

### OPERATOR-QUEUE: Bounded queue help
**Applies to:** arbiter
**Verification:** test

With `manage_resources`, the model can request a status update from a holder or boost a waiting reservation's priority once. A boost never overrides a held lock: the scheduler still checks admission and ownership.

**Acceptance criteria:** a holder's candidate is `request_update`. A boost on a waiter that waited 40 s → priority 10, still `requested`, and it is no longer a candidate.

### OPERATOR-MODEL-RUNNER: The model runs without Arbiter credentials and must reply in strict JSON
**Applies to:** arbiter
**Verification:** test

Built-in providers (`codex`, `claude`, `pi`) use the local CLI login. `provider = "command"` runs a trusted runner that gets the prompt on stdin and must print `{"choice": <candidate ID or null>, "reason": "<text>"}`. The runner gets no `ARBITER_*` environment. The prompt includes the operator's instructions. An unknown choice is refused.

**Acceptance criteria:** a runner that checks for no `ARBITER_*` variables, and for `candidate` and `Favor builds` in the prompt → `("candidate", "Looks routine")`. A choice `other` → `unknown candidate`.

### OPERATOR-MESSAGES: Replies to messages sent to Arbiter
**Applies to:** arbiter
**Verification:** test

With `reply_messages`, the model reviews direct messages to Arbiter and broadcasts. It sees no private messages between sessions. Its reply is threaded, and a reply to its reply does not start a new review. A message can reopen a queue decision for its sender.

**Acceptance criteria:**
- A message sent before the switch is ignored. A private message to a peer is never a candidate. The direct question and the broadcast are candidates. The reply has `from: arbiter` and `reply_to` = the question. A `Thanks` reply leaves no new events.
- A waiter's message `Please prioritize this job.` lets the model promote that reservation (`operator_promoted`), and it stays `requested` while the lock is held.

### OPERATOR-STATUS-REVIEW: Changed status is coalesced and checked again
**Applies to:** arbiter
**Verification:** test

With `review_status`, a session's changed report becomes one candidate. A newer report replaces it, and a decision on the old one fails. A heartbeat with no change makes no candidate. A finished session's review ends.

**Acceptance criteria:** a decision on an old report → `candidate changed`. After review, the current one can be flagged (`flag_status`). The same report again plus a heartbeat → no candidates. After finish, the review state is `finished`.

### OPERATOR-NEW-DEMAND-ONLY: The model runs only for new demand
**Applies to:** arbiter
**Verification:** test

The model is not asked again about unchanged work, also after it declined or failed.

**Acceptance criteria:** over idle wakeups, two new inbox requests, and a provider error, the model is called exactly twice, each time with only the newest request.

## Settings

### OPERATOR-BOARD-SETTINGS: Board settings are scoped, durable, and can follow the config again
**Applies to:** arbiter
**Verification:** test

The board saves scheduler and operator settings for this machine. They survive daemon restarts. A save names the settings it expects, so a stale save fails. Only the operator can save. A session token sees no instructions or presets. **Use configuration file** restores the config file's values and keeps the preset library. The config file reloads when it changes.

**Acceptance criteria:**
- A session token's `save_settings` → 403. The operator's save → `overridden: true`, and the operator policy uses the new model. The same save again → 400 (stale `expected`).
- After a restart, the settings are the same.
- `preferred_phase_minutes: true`, `approve_inbox: 1`, provider `command`, or a `command` list from the board → refused.
- `settings: None` → the original settings.
- A session token's `/api/state` has no `instructions` or `presets`.

### OPERATOR-PRESETS: Saved operator presets
**Applies to:** arbiter
**Verification:** test

A preset stores a provider, model, enabled actions and instructions by name on this machine. Loading a preset fills the fields for review. Scheduler rules are separate from presets. Names are unique.

**Acceptance criteria:** saving a list with a duplicate preset → `ValueError`, and the saved settings do not change. A reset to the config file keeps the presets and turns `auto_approve_inbox` off.

### OPERATOR-DECISIONS-LOG: Every automatic decision is recorded
**Applies to:** arbiter
**Verification:** manual

Applied operator decisions, rule answers and judge answers appear under **Operator decisions** on the board and as `operator.decided` events. Each decision names its subject; a session decision links to that session, and a job's decision links to its owning session and to the job, whose state and finish time are shown.

**Verification (manual):** turn on `auto_approve_inbox`, let a session read its inbox, and confirm the board shows the decision with its rule. With a finished job decision, follow both links and confirm the focused row.

## Findings

1. **README says the board cannot set `provider = "command"`.** The test confirms the board refuses it. It can be set only in the config file. This is a safety rule, but the README states it only indirectly.
