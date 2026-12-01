# RECOVERY — rerun a job, resume a conversation, and use a session from a terminal

Canonical spec for recorded launches, recovery attempts, automatic retries, and the terminal actions.

**Home repo:** arbiter
**Code:** `arbiter/recovery.py`, `arbiter/recovery_worker.py`, `arbiter/core.py` (`recover`, `auto_recover`, `cancel_retry`, `dispatch`, `handoff`, `terminal_action`, `terminal_claim`, `terminal_input`), `arbiter/launch.py` (`tracked_popen`), `arbiter/terminal.py`, `arbiter/system.py` (OOM check)
**Tests:** `tests/test_recovery.py`, `tests/test_terminal.py`, `tests/recovery_acceptance.py`, `tests/test_windows.py`
**Design record:** `docs/job-recovery-plan.md`
**Source:** `a659fef` (recorded launches, recovery, retries), `98651b8` (Windows), `7bc056b` (terminal actions)

Terms:
- **Attempt:** one run of a job or one turn of a conversation. A recovery makes a new attempt linked to its predecessor and to the original.
- **Launch record:** the exact argument vector, folder, resource bundle and options of a job, saved with `arbiter run --record`.

## Recorded launches

### RECOVERY-PRIVATE-RECORD: The launch record stays private
**Applies to:** arbiter
**Verification:** test

`arbiter run --record` saves the launch record in the owner-only SQLite database. The board and the event feed show only the name and label. Arguments never appear in the snapshot or the events.

**Acceptance criteria:** the recovered attempt's record has the original arguments (`"", "private argument"`), the text `private argument` is not in the snapshot or events, and the database file mode is `0600` on POSIX.

## Recovery

### RECOVERY-RERUN: Rerun a recorded job
**Applies to:** arbiter
**Verification:** test

`arbiter rerun-command <id>`, `arbiter recover <id>`, or **Rerun command** on the board starts a new attempt of a recorded job. The rerun runs unattended in the original folder, with the daemon's environment and new session credentials. It works with the operator model off.

**Acceptance criteria:**
- 12 concurrent `recover` calls on one failed job → one new attempt ID. After a restart, `recover` returns the same ID.
- The attempt's `original` is the first job. Its token differs. There is one reservation.
- On Windows, after a daemon restart, a confirmed recovery of an unknown outcome replays the exact arguments `arguments α & β`.

### RECOVERY-RESUME-CONVERSATION: Resume a managed conversation
**Applies to:** arbiter
**Verification:** test

`arbiter resume-conversation <id>` or **Resume conversation** opens one new turn in a finished managed Claude, Codex or GAIA conversation. It needs the provider's conversation ID, a readable local transcript, and the original folder.

**Acceptance criteria:** in `recovery_acceptance.py` `test_migrated_conversations`, `resume-conversation <kind> --confirm-unknown` makes the stand-in provider resume with the original conversation ID, in the original folder, as the new attempt's session.

### RECOVERY-ELIGIBILITY: Recovery explains why it cannot start
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:**
- A job whose folder is gone → `ValueError` with `working directory`.
- A managed `claude` session with no conversation ID → `ValueError` with `GUID`.
- A session whose work still runs → `still run`. Its `finish` → `still running`.
- An unknown outcome → `unknown`, and `confirm_unknown=True` starts the attempt.

### RECOVERY-IDEMPOTENT-CLAIM: One claim per predecessor
**Applies to:** arbiter
**Verification:** test

A repeated recovery request on the same predecessor returns the same attempt, also after a daemon restart. A crash before the dispatch is acknowledged reuses the claim. A dispatch after the attempt was already dispatched returns nothing. To recover again, select the latest attempt.

**Acceptance criteria:** dispatch with PID 200, then PID 200 dies and the daemon restarts → the attempt has no `pid`, and a dispatch with PID 300 succeeds. A second dispatch → `None`.

### RECOVERY-ADMISSION: A recovered attempt waits for normal admission
**Applies to:** arbiter
**Verification:** test

A recovered attempt goes through the scheduler like any reservation. An empty bundle still obeys **Preserve machine interactivity** and waits for a measurement. A bundle that no longer fits the capacity is refused, and the lineage stays as it was.

**Acceptance criteria:**
- Empty bundle, interactivity on, 0 MB free → `requested` with `headroom`. With 2000 MB free and a measurement → reason `measuring`. When the measurement finishes → `granted`.
- A record that needs 3 CPU with capacity 1 → `auto_recover` raises `exceeds`, and no new session is created.

## Automatic retries

### RECOVERY-AUTO-RETRY: Two automatic retries for repeatable commands
**Applies to:** arbiter
**Verification:** test

`arbiter run --auto-retry` records the command and allows two automatic retries across its attempt history, after observed failures only. The delays are 30 seconds, then 2 minutes. When a delay ends, normal admission applies. The budget survives restarts and does not reset on a manual recovery. `arbiter cancel-retry <id>` or **Cancel retry** stops a retry during the delay.

**Acceptance criteria:**
- First failure → `retry_at − ended` = 30. Second → 120. Before `retry_at`, `auto_recover` → `None`. At `retry_at`, a new attempt with `retries_used` 1, then 2, and `original` = the first job.
- A third failure → no `retry_at`. A manual recovery → `retries_used` stays 2.
- After `cancel_retry` and a restart, `auto_recover` at `retry_at` → `None`, and `retry_cancelled` is true.

### RECOVERY-OUTCOMES: Each end is classified, and some need a person
**Applies to:** arbiter
**Verification:** test

A deliberate stop (Ctrl+C), an unknown outcome, and a confirmed out-of-memory kill need a manual decision, so they get no automatic retry. A cooperative exit 75 is `yielded` and keeps its own count. On Linux, a SIGKILL is an OOM kill only when the current boot's kernel journal has an OOM record for that PID and time.

**Acceptance criteria:**
- `oom` → outcome `oom`. `cancelled` → `cancelled`. `uncertain` → `unknown`. `yielded` with 75 → `yielded`. None of them gets `retry_at`.
- Return code −9 without OOM proof → outcome `failure`, `signal` 9, and a `retry_at`.

### RECOVERY-HANDOFF: A yielding job hands off before it queues again
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** a yielding job with priority 25 that calls `handoff` → the waiting peer is granted, the job's reservation is `requested`, and `yield_count` is 1.

### RECOVERY-LIVENESS-IDENTITY: A reused PID or a new boot does not keep work alive
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** a job whose owner PID returns with a different start time, or whose recorded boot ID differs, is `failed` after a tick.

### RECOVERY-EXEC-GATE: A launched command waits for its acknowledgment
**Applies to:** arbiter
**Verification:** test

`tracked_popen` starts the command only after the supervisor acknowledges it, and the gate process exits when its owner dies.

**Acceptance criteria:** when the supervisor is killed before it acknowledges, the gate exits and the command never runs. With an immediate acknowledgment, the command runs and exits 0.

## Terminal actions

### RECOVERY-ATTACH-TERMINAL: Type into a running managed agent
**Applies to:** arbiter
**Verification:** test

After the supervisor reports the conversation ready, **Attach terminal** (or `arbiter attach-terminal <id>`) opens a console that shows new reports and sends each line to the agent as a message. Ctrl-D detaches. Approvals still go through the board or `arbiter answer`.

**Acceptance criteria:** before `terminal_ready`, `terminal_action` is `None`. After it, `attach-terminal`. `terminal_input` adds a message marked `terminal_input`. A session token may use `terminal_input`, `terminal_claim` and `open_terminal` for its own session.

### RECOVERY-RESUME-TERMINAL: Resume a finished conversation in its own UI
**Applies to:** arbiter
**Verification:** test

For a finished Codex or Claude session, **Resume in terminal** (or `arbiter resume-terminal <id>`) opens the provider's interactive UI in the original folder. Arbiter checks local history, surviving work, and other active copies of the conversation before it claims a new attempt. Only one claim can succeed. Board buttons use the desktop terminal through `xdg-terminal-exec`.

**Acceptance criteria:** with no readable transcript → `transcript`. With one → a new attempt with the same `external_id` and `predecessor` = the old session. A second claim → `unavailable`.

### RECOVERY-ACCEPTANCE: End-to-end recovery
**Applies to:** arbiter
**Verification:** test

`tests/recovery_acceptance.py` runs a real daemon. It covers a board-started managed session, the README example with a Unix restart, commit and launch boundaries, outcomes and cooperative handoff, migrated conversations, and live recovery.

**Acceptance criteria:** each test in `recovery_acceptance.py` passes.

## Findings

1. **`terminal.open_window` works only with `xdg-terminal-exec` on Linux.** On Windows, the board buttons fail with "Run arbiter resume-terminal <id> in a terminal". The README says this ("Board buttons use the machine's desktop terminal through `xdg-terminal-exec`"), but it does not say Windows has no board button.
2. **`recovery_acceptance.py` does not match the `test_*.py` pattern**, so the normal suite command does not run it. Run it separately.
