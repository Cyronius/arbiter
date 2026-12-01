# COORD — requests, messages, pauses and checkpoints between sessions

Canonical spec for how sessions and the operator talk to each other: status requests, pause requests, checkpoints, messages, and their delivery into a conversation.

**Home repo:** arbiter
**Code:** `arbiter/core.py` (`control`, `report`, `checkpoint`, `message`, `ack_message`, `operator_message`, inbox, delivery, completion check), `arbiter/hook.py` (delivery points), `arbiter/peer.py`, `arbiter/mcp.py`
**Tests:** `tests/test_core.py`, `tests/test_features.py` (`AttachTests`, `HookProtocolTests`), `tests/test_http_mcp.py`, `tests/test_peer.py`, `tests/test_contract.py`
**Source:** `0b7f637` (control, report, message, checkpoint), `a659fef` (hook delivery), `7bc056b` (peer delivery), `71cf114` (completion checks)

### COORD-STATUS-REQUEST: Status requests and their answers
**Applies to:** arbiter
**Verification:** test

`arbiter update <session>` queues a status request. The session answers with `arbiter report --command <id> '<text>'`. A request without an answer before its deadline stays visible as `unanswered`, and a late answer still closes it.

**Acceptance criteria:**
- `control action=status`, then `report command=<id>` → closed.
- A request past its deadline is `unanswered` in the inbox. A late report removes it from the inbox.
- `arbiter update <id>` from the CLI queues a command with `action: status`.

### COORD-PAUSE-CHECKPOINT: A pause ends with a safe checkpoint
**Applies to:** arbiter
**Verification:** test

A pause request asks the session to reach a safe stopping point. The reservation stays held until the session runs `checkpoint` with `safe: true`. The checkpoint releases the bundle to waiters. A paused session cannot reserve. `resume` takes the session back to the queue, and it runs again when its bundle is free. `resume` before a checkpoint cancels the pause. Checkpoints are cooperative: they do not save process memory.

**Acceptance criteria:**
- After a pause, the reservation is still `granted`. `checkpoint safe=False` → `ValueError`. `checkpoint safe=True` → the waiter is granted.
- After `resume`, the session is `waiting`. When the other holder finishes, it is `running` with its reservation `granted`.
- A paused session's `reserve` → `ValueError`.
- `resume` before a checkpoint → the pause command is `cancelled`, the session is `running`.

### COORD-CHECKPOINT-WAIT: The checkpoint tool waits for resume without model polling
**Applies to:** arbiter
**Verification:** test

Over MCP, `checkpoint` releases the bundle, blocks until the session is resumed and its bundle is granted again, then returns. A pause during a blocked `reserve` does not deadlock. A pause that races a grant returns the grant with `pause_requested` and keeps ownership.

**Acceptance criteria:**
- A's MCP `checkpoint` blocks while B reserves and releases `repo`. After resume and release, it returns `running`, and A's reservation is `granted`.
- B's blocked MCP `reserve` survives pause and resume and returns `granted`.
- A pause right after a grant → result `granted` with `pause_requested: true`, session `draining`.

### COORD-MESSAGE: Messages between sessions
**Applies to:** arbiter
**Verification:** test

A session can send a message to another session, or to everyone. The recipient acknowledges it. Only the recipient can acknowledge. A reply names the message it answers. Peer messages never approve actions.

**Acceptance criteria:**
- A message from B to A is in A's inbox. After A acknowledges it, A's inbox has no messages.
- C cannot acknowledge a message sent to B (`ValueError`).
- A reply has `reply_to` = the original ID.

### COORD-OPERATOR-MESSAGE: The operator writes to one session or to all
**Applies to:** arbiter
**Verification:** test

An operator message has no sender (`from` is `None`). A direct one reaches one session, a broadcast reaches all. A session can reply `to: "arbiter"`. A session token cannot send operator messages.

**Acceptance criteria:** Alice's inbox = [direct, broadcast], Bob's = [broadcast]. Alice's reply to `arbiter` returns 200 and does not reach Bob. `operator_message` with Alice's token → 403.

### COORD-DELIVERY: Hooks deliver requests and messages once
**Applies to:** arbiter
**Verification:** test

Hooks put pending requests and messages into the conversation at session start, after tool calls (`PostToolUse`), on the next prompt, and at `Stop`. At `Stop`, pending items block the stop once, so the agent handles them. A delivered message is acknowledged. Each item is delivered once.

**Acceptance criteria:**
- The first `collect` returns 1 command and 1 message (sender `proj-conv`), with `arbiter report --command` in the text. The second `collect` returns nothing.
- `Stop` with a pending message → `decision: block` with the text. `Stop` with `stop_hook_active` → nothing.
- A later message arrives in `PostToolUse` context.

### COORD-PEER-DELIVERY: Board messages go straight into a running Claude Code session
**Applies to:** arbiter
**Verification:** test

A running Claude Code session can take messages through a local peer socket, so they arrive without a hook. The peer authenticates, and then queues the text in an envelope. It refuses a different conversation or protocol.

**Acceptance criteria:** see `tests/test_peer.py`: send authenticates, then queues an enveloped prompt. A different conversation or protocol is refused.

### COORD-COMPLETION-CHECK: An optional check for unfinished work at the end of a turn
**Applies to:** arbiter
**Verification:** test

With **Check for unfinished work** on, Arbiter asks the agent to review its task when its turn ends. The check runs once per task. A new user prompt in an attached session, or a direct operator message to a managed session, arms the next check. A paused session, a pending approval or a reported blocker skips the check.

**Acceptance criteria:** see `tests/test_contract.py` `test_completion_check_once_per_task_and_only_when_ready`.

### COORD-DEMO: A model-free demo runs the whole loop
**Applies to:** arbiter
**Verification:** test

`arbiter demo` shows contention, messages, pause and resume with no model, and prints `Verified:` when each step worked.

**Acceptance criteria:** `demo(0)` through the HTTP handlers prints `Verified:`.
