# SESSION — session identity, attach and liveness

Canonical spec for how a session starts, attaches, stays alive, goes stale, and ends.

**Home repo:** arbiter
**Code:** `arbiter/core.py` (`register`, `attach`, `hook`, `tick`, liveness, stale checks), `arbiter/hook.py`, `arbiter/identity.py`, `arbiter/system.py`, `arbiter/client.py`
**Tests:** `tests/test_features.py` (`LivenessTests`, `AttachTests`, `HookProtocolTests`), `tests/test_core.py`, `tests/test_client.py`, `tests/test_opencode.py` (`HostedTests`), `tests/test_windows.py`
**Source:** `0b7f637` (register, heartbeat), `fb38074` (monotonic staleness, heartbeats not persisted, client retry), `a659fef` (attach through hooks, owner liveness, stale checks), `56ce904` (shared-host liveness)

Terms:
- **Attached session:** a Claude Code, Codex or OpenCode conversation that the user started, and that reaches Arbiter through hooks or the plugin.
- **Owner process:** the process whose life decides the session's life.

## Attach

### SESSION-ATTACH: Each conversation is one session, found again on resume
**Applies to:** arbiter
**Verification:** test

`attach` maps a provider and conversation ID to one session. A repeated attach returns the same session. A resumed conversation in a new process keeps its session and takes the new PID. The name is the directory name plus a short conversation suffix. Two conversations in one process stay two sessions.

**Acceptance criteria:**
- `attach(conv-1, pid 100)` twice → the same ID. With `pid 300` → the same ID, and `pid` is 300.
- The name is `proj-conv` for cwd `/home/u/proj`.
- `conv-1` and `conv-9` in one process → two IDs, both `running`.

### SESSION-START-CONTEXT: Session start explains Arbiter to the agent
**Applies to:** arbiter
**Verification:** test

The `SessionStart` hook attaches the session and returns context that names the session, explains `arbiter run`, and includes the audio guidance and the preferred phase.

**Acceptance criteria:** the context contains `arbiter run gpu`, `Play ordinary audio directly`, and `proj-conv`.

### SESSION-MANAGED-CHILD: A managed child uses its own session
**Applies to:** arbiter
**Verification:** test

A hook that runs with `ARBITER_SESSION` set belongs to a managed session. It does not attach a new session and does not relay prompts, because the supervisor does that.

**Acceptance criteria:** `PostToolUse` with `ARBITER_SESSION` set returns nothing, and no session with a `provider` is created.

## Liveness

### SESSION-OWNER-LIVENESS: A session lives as long as its owner process
**Applies to:** arbiter
**Verification:** test

Sessions with an owner process live as long as that process. Arbiter checks every 3 seconds by PID and process start time, so a reused PID does not count. When the owner dies with no tracked work, the session is reaped and its reservations are released. When tracked work outlives the owner, the session is `stale` and its reservations stay until the work exits. Registering a dead owner is refused.

**Acceptance criteria:**
- Dead owner, no process group → session `failed`, reservation `released`, waiter `granted`, `session.reaped` recorded.
- Dead owner, live process group 555 → session `stale`, reservation `granted`. When the group exits → `released`.
- An attached session whose agent PID dies → `finished` or `failed`.
- `register pid=999` (not running) → `ValueError` with `not running`.

### SESSION-SESSION-END: `SessionEnd` ends the session
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** after `SessionStart` and `SessionEnd`, the session is `finished`.

### SESSION-HEARTBEAT: Sessions without an owner live by heartbeats
**Applies to:** arbiter
**Verification:** test

A session with no owner process (a manual registration) goes `stale` 45 s after its last heartbeat. A stale session keeps its reservations until `arbiter finish --safe`. A heartbeat revives it. Heartbeats are kept in memory, not written to the database. A stale session that waits is not granted resources.

**Acceptance criteria:**
- 100 s without a heartbeat → `stale`, reservation still `granted`, waiter still `requested`. A heartbeat → `running`.
- A heartbeat on a running session changes neither the cursor nor the stored state.
- A stale waiting session stays `stale` when the holder finishes, and gets `running` only after a heartbeat.

### SESSION-RESTART: Sessions live through a daemon restart
**Applies to:** arbiter
**Verification:** test

After a daemon restart, a session whose owner still runs stays `running` without heartbeats. A session with no owner process goes `stale`. The operator token and `connection.json` stay, so wrappers and supervisors reconnect. Clients retry refused connections for up to 60 s, and never retry other errors.

**Acceptance criteria:**
- A job with a live PID is `running` after restart and after a tick with an old heartbeat.
- A heartbeat-only session is `stale` after restart, and its reservation is `granted`.
- The client retries two refused connections and then succeeds. With patience 0, it raises `Unreachable`. A `RuntimeError` is not retried.
- On Windows, a restarted daemon on the same port has the same token, and a surviving process group keeps `worker_survived`.

### SESSION-SHARED-HOST: A conversation in a shared host lives while the host has it loaded
**Applies to:** arbiter
**Verification:** test

For a vendor whose conversations run in a shared host (OpenCode, and Codex app-server), the session has no owner process. It lives while the host reports the conversation as loaded. An unknown report (`None`) changes nothing. When the host stops listing it, the session ends only once it holds nothing.

**Acceptance criteria:**
- Codex host lists the ID → attach gives `hosted: "codex"`. A `None` report → still `running`. An empty list → status `Codex closed the conversation`, reservation `released`.
- See `tests/test_opencode.py` `HostedTests` for the OpenCode rules: no owner process and no terminal claim, a silent host ends the session only when it holds nothing, deleting the conversation ends it, and a subagent acts as its parent.

### SESSION-FINISH-SAFE: Finishing needs a safe confirmation
**Applies to:** arbiter
**Verification:** test

`finish` needs `safe: true`, which confirms that the session's processes stopped. A finished session's token stops working.

**Acceptance criteria:** `finish` without `safe` → `ValueError`. After `finish safe=True`, `session_for_token(token)` is `None`.

## Stale checks

### SESSION-STALE-CHECK: A stale blocker gets one status check, never a forced release
**Applies to:** arbiter
**Verification:** test

When a stale reservation blocks another session, Arbiter queues one status request for the holder, or for its live parent conversation when the holder is a job. The check waits in the inbox until a hook delivers it. Delivery starts a 60-second answer time. After that, the board and `arbiter status` flag the blocker as unanswered. A new check can go out 5 minutes after the last one if the block stays. An unanswered check never releases the reservation. The flag clears when the holder answers or when nothing waits any more.

**Acceptance criteria:**
- No waiter → no check. A waiter → one check with `waiter is waiting` in the reason.
- Late delivery → the deadline is the delivery time + 60 s. `unanswered_since` is set, and the reservation stays `granted`.
- Before 5 minutes, the same check stays, in state `unanswered`. At 5 minutes, a new check replaces it. A report clears it, the session is `running`, and `session.stale_check_unanswered` is recorded once.
- When the waiter finishes, `unanswered_since` clears and the inbox is empty.
- A stale job's check goes to its live parent conversation, not to the job.

## Findings

1. **Probable Windows bug, not confirmed on the live daemon: the monitor thread can die.** `server.py:619` calls each shared host's `loaded()` outside the `try` at `server.py:625`. On Windows, `codex_app.SharedHost.loaded()` opens an `AF_UNIX` socket, and `socket.AF_UNIX` does not exist in Python 3.11–3.13 on this machine. The `AttributeError` is not `CodexUnavailable`, so it escapes and ends the thread. That would stop liveness checks, ticks, hold expiry and recovery dispatch. The test run on 2026-12-01 printed this traceback (`Exception in thread Thread-1 (monitor)`). The live daemon showed no overdue holds, so it may run older code. This needs a check and a fix.
2. **README says liveness is checked "every 3 seconds"**, but the tests drive liveness through `tick` and do not assert the interval. The interval is an implementation detail unless you want it as a requirement.
