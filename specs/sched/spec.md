# SCHED — reservations and taking turns

Canonical spec for how Arbiter grants, queues, orders and ends reservations of named resources, CPU and memory.

**Home repo:** arbiter
**Code:** `arbiter/core.py` (`Store`: reserve, release, extend, promote, adopt, tick, admission), `arbiter/workers.py` (`run`, `hold`), `arbiter/cli.py`, `arbiter/server.py` (budgets)
**Tests:** `tests/test_core.py`, `tests/test_features.py` (`HoldTests`, `SchedulingTests`), `tests/test_http_mcp.py`, `tests/test_windows.py`
**Related:** whole-machine runs are in `specs/measure/`, disk claims in `specs/disk/`, owner liveness in `specs/session/`.
**Source:** `0b7f637` (store, reserve, release), `fb38074` (durable state, pruning, schema version), `a659fef` (holds, ETAs, aging, backfill, yielding, pressure), `e63b375` (audio), `71cf114` (preferred phase)

Terms:
- **Reservation:** one request for a bundle of named resources, CPU and memory, owned by one session.
- **Bundle:** what one reservation asks for. It is granted all at once or not at all.

## Ownership and admission

### SCHED-EXCLUSIVE: A named resource has one holder
**Applies to:** arbiter
**Verification:** test

A named resource is any name. Without a `capacity` entry in the config, only one reservation holds it at a time. Names are cooperative conventions, not OS locks.

**Acceptance criteria:**
- 16 concurrent `reserve` calls for `gpu` → exactly 1 is `granted`.
- A second session that asks for a held resource gets `requested` and is granted when the holder finishes.

### SCHED-CAPACITY: A resource can have several holders
**Applies to:** arbiter
**Verification:** test

`[resource.<name>] capacity = N` lets up to N reservations hold the resource at once.

**Acceptance criteria:** with `network` capacity 2, the first two reservations are `granted` and the third is `requested`.

### SCHED-CPU-MEMORY: CPU and memory are shared budgets
**Applies to:** arbiter
**Verification:** test

CPU and memory add up across reservations and must stay inside the daemon's budgets. The defaults are 80% of logical CPUs and 70% of RAM (`arbiter serve --cpu`, `--memory-mb`). CPU values are scheduling weights. Arbiter sets no OS quotas.

**Acceptance criteria:** with a budget of 2 CPU and 1024 MB, two reservations of 0.75 CPU and 400 MB are granted, a third is `requested`, and it is granted when one of the first two finishes.

### SCHED-MEMORY-HEADROOM: Memory admission uses measured free memory
**Applies to:** arbiter
**Verification:** test

A memory request is admitted only when it fits in measured available memory minus the headroom (`--headroom-mb`, default 512 MiB).

**Acceptance criteria:** with headroom 100 MB and 250 MB available, a 200 MB request is `requested` with a reason that names `headroom`. When 600 MB is available, it is granted.

### SCHED-QUANTITIES: Invalid quantities are refused
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** `cpu` values NaN, infinity, −1, `true`, `"2"`, and a value larger than the CPU budget each raise `ValueError`.

### SCHED-NO-HOLD-AND-WAIT: One active reservation per session
**Applies to:** arbiter
**Verification:** test

A session that has an active reservation must release it before it asks for more. This prevents deadlock.

**Acceptance criteria:** a session that holds 1 CPU and then asks for `repo` gets `ValueError` with `release existing`.

## Order

### SCHED-ORDER-AGING: Priority plus waiting time, with protection after 30 seconds
**Applies to:** arbiter
**Verification:** test

Requests are ordered by priority plus time waiting. Later requests can backfill around a waiting one. After 30 seconds (`QUEUE_PROTECTION_S`), a waiting request protects the resources it needs, so later requests that need them wait. Work on unrelated resources, and capacity the protected request does not need, stays available.

**Acceptance criteria:**
- Fresh head wait: a request for an unrelated resource is granted at once.
- Head waited 35 s for 2 CPU: a new 0.5 CPU request is `requested`.
- Head waited 40 s for `gpu`: a request for `npu` is granted.
- Head waited 40 s for `network` + `gpu` + 1 CPU: a `network` + 3 CPU request is granted, a second `network` request waits, and a 1 CPU request waits.

### SCHED-PROMOTE: The operator moves a waiting reservation to the front
**Applies to:** arbiter
**Verification:** test

`arbiter promote <reservation-id>` (or **Run next** on the board) puts the reservation first for its resources. The most recent promotion goes first. Jobs on independent resources still run. The promotion mark is removed when the reservation is granted.

**Acceptance criteria:**
- A promoted `gpu` + `npu` bundle waits behind a `gpu` holder. A later `npu` request with priority 100 still waits. A `disk-io` request is granted.
- When the `gpu` holder finishes, the bundle is granted, has no `promotion_order`, and the `npu` request still waits.

### SCHED-REASON: Every grant and wait has a reason
**Applies to:** arbiter
**Verification:** manual

Each reservation carries a `reason` that says why it was granted or why it waits. The board and `arbiter status` show it.

**Verification (manual):** create a wait on a held resource, and confirm `arbiter status` shows who holds it and why the request waits.

### SCHED-GRANT-NOTICE: A late grant notifies the owning conversation once
**Applies to:** arbiter
**Verification:** test

When a waiting reservation is granted, Arbiter sends one inbox message to its session, or to the parent conversation for a job or hold. The message names the reservation and its resources, and shortens a long list to "N more".

**Acceptance criteria:**
- A job with parent P waits for `gpu` and 63 other resources. When it is granted, P gets exactly one message that contains the reservation ID, `gpu`, and `58 more`.
- The holder that released gets no message. A session that was granted at once gets no message.

## Holds

### SCHED-HOLD-ETA: A hold without a PID lives by its ETA
**Applies to:** arbiter
**Verification:** test

A hold with no `--pid` goes stale at its ETA plus a grace of half its duration, between 10 and 60 minutes, and is released then. `arbiter extend` moves the ETA and the stale time.

**Acceptance criteria:**
- `stale_at` is later than `eta`.
- Past `stale_at`, `extend --eta 600` keeps the hold `running` after a tick.
- Past the new `stale_at`, a tick ends the hold `finished` and records `session.expired`.

### SCHED-HOLD-FAMILY: A hold covers its own conversation's commands
**Applies to:** arbiter
**Verification:** test

A hold started from a conversation lets that conversation's own `arbiter run` calls on the same resource pass. Two runs of the same conversation still take turns with each other. Other conversations wait.

**Acceptance criteria:** with a `gpu` hold for conversation A: A's first job is granted, A's second job is `requested`, and conversation B's job is `requested`.

### SCHED-HOLD-ENDS-WITH-CONVERSATION: A hold ends when its conversation ends
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** a hold with parent A and no PID is `finished` after A's `SessionEnd` hook.

### SCHED-ADOPT: A hold can move to another process
**Applies to:** arbiter
**Verification:** test

`adopt` gives a hold a new owner PID, or removes the PID.

**Acceptance criteria:** after `adopt pid=300`, the death of the old PID 200 does not end the hold. `adopt pid=None` removes `pid` from the session.

### SCHED-ETA-FORMAT: ETAs are short duration texts
**Applies to:** arbiter
**Verification:** test

`--eta` takes a number with `s`, `m` or `h`, or a combination. A bare number is minutes.

**Acceptance criteria:** `90s` → 90. `40m` → 2400. `1h30m` → 5400. `15` → 900. `soon` → `ValueError`.

### SCHED-FORCE-RELEASE: The operator can free a stuck hold
**Applies to:** arbiter
**Verification:** manual

`arbiter release <resource> --force` ends a hold or stale session that another session owns.

**Verification (manual):** hold `gpu` from session A, run `arbiter release gpu --force` from session B, and confirm `arbiter status` shows `gpu` free.

## Phases and yielding

### SCHED-PREFERRED-PHASE: Sessions learn the preferred reservation length
**Applies to:** arbiter
**Verification:** test

`[scheduler] preferred_phase_minutes` (default 10) reaches each session at start, and `arbiter status` shows it. A longer ETA is still accepted.

**Acceptance criteria:** the session-start context names the configured minutes, and a reservation with a longer ETA is granted.

### SCHED-PHASE-HANDOFF: An overdue holder gets one handoff note
**Applies to:** arbiter
**Verification:** test

When a reservation has run past the preferred interval and blocks another session, Arbiter sends its owning agent one note to release at the next safe checkpoint. It does not release the reservation.

**Acceptance criteria:** a job with parent A holds `gpu` 700 s past a 60 s ETA while `bench` waits. A has exactly 1 inbox message, which contains `bench is waiting`. The job's reservation stays `granted`.

### SCHED-YIELD: Preemptible jobs step aside, other jobs never do
**Applies to:** arbiter
**Verification:** test

A job started with `--preemptible` is asked to drain when another session waits for its resources. The wrapper creates `$ARBITER_YIELD_FILE`, and `--yield-signal` also signals the command. After a safe checkpoint, its resources go to the waiter. With `--requeue`, an exit code of 75 queues the job again behind the waiter. A job that waited for a grant gets up to one short phase before it is asked to yield again. A job without `--preemptible` is never preempted.

**Acceptance criteria:**
- A yielding `gpu` holder goes `draining` when `bench` asks for `gpu`. The pause reason contains `bench is waiting for gpu`. After checkpoint, bench is granted. After requeue, the job is `requested`, and it is granted when bench finishes.
- Two yielding jobs on 4 CPU: after the handoff, the second job runs. It goes `draining` only after its 60 s ETA has passed.
- An ordinary job that holds `gpu` stays `running` when another session waits.

### SCHED-MEMORY-PRESSURE: Pause one preemptible memory holder under pressure
**Applies to:** arbiter
**Verification:** test

When measured free memory falls below headroom, Arbiter asks one managed, preemptible session that holds memory to pause. It resumes sessions it paused for this reason after memory stays above twice the headroom for 15 seconds. Ordinary jobs are not paused.

**Acceptance criteria:**
- A preemptible session with 400 MB goes `draining` at 50 MB free. Its reservation stays `granted` until it checkpoints. After 16 s at 900 MB free, it is `running`.
- An ordinary job with 400 MB stays `running` at 50 MB free.

### SCHED-PRESERVE-INTERACTIVITY: Admission waits while the machine is busy
**Applies to:** arbiter
**Verification:** test

With **Preserve machine interactivity** on (`[scheduler] preserve_interactivity`), new reservations wait while CPU use is above `cpu_busy_pct` or free RAM is below headroom. GPU and whole-machine reservations also wait while Linux DRM reports GPU use or VRAM use above 90%. These are admission checks only. Driver support varies.

**Acceptance criteria:** with the switch on: GPU pressure `card1 GPU 96% busy` → a `gpu` reservation is `requested`. No GPU pressure, 99% CPU → the reason contains `CPU`. 10% CPU → `granted`.

## Running and audio

### SCHED-RUN: `arbiter run` holds the bundle for the life of the command
**Applies to:** arbiter
**Verification:** manual

`run` waits for the whole bundle, runs the command in a Windows Job Object or a Linux process group, sends heartbeats, answers status requests, and releases when the command and all its children exit. If the wrapper is killed, Arbiter watches the workload and releases when it exits. A pause request lets the current command finish. On Windows, Ctrl+C and `--yield-signal` send Ctrl+Break to console jobs. On Linux, the wrapper forwards termination signals to the process group.

**Verification (manual):**
1. Run `arbiter run gpu -- python -c "import time; time.sleep(30)"`.
2. Confirm `arbiter status` shows `gpu` held.
3. Kill the wrapper. Confirm `gpu` stays held until the Python process exits.

### SCHED-AUDIO: Audio is opt-in
**Applies to:** arbiter
**Verification:** test

Ordinary audio plays directly. A session that needs exclusive audio holds `audio`, then plays directly after `HELD`. A hold or release of `audio` needs no Job Object. The guard catches playback commands only when the operator adds a `resource.audio.match` rule.

**Acceptance criteria:**
- On Windows, `arbiter hold audio --eta 4m` exits 0 and leaves a granted `hold` session with no process groups. `arbiter release audio` releases it.
- See `GUARD-AUDIO` for the guard's side.

## State

### SCHED-DURABLE-STATE: State and events commit together
**Applies to:** arbiter
**Verification:** test

State and events commit in one SQLite WAL transaction. A failed action changes nothing. A daemon restart keeps reservations and events.

**Acceptance criteria:**
- A `report` that names a missing command raises `ValueError`, and the snapshot is unchanged.
- A failed `reserve` restores the pressure tracking values.
- After a restart, a granted reservation is still granted, and the event cursor is larger.

### SCHED-SCHEMA-VERSION: Newer state is refused
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** the state records `SCHEMA_VERSION` (4). A state with `schema_version` 99 makes `Store()` raise `RuntimeError` with `newer Arbiter`.

### SCHED-PRUNE: Old finished sessions are forgotten
**Applies to:** arbiter
**Verification:** test

Every 10 minutes, Arbiter forgets sessions that ended more than `--retention-days` ago (default 14, 0 keeps all), with their reservations and messages. A lineage stays while any attempt is inside retention.

**Acceptance criteria:** with retention 1 day, a session that ended 3 days ago is gone with its reservation and message, a session that just ended stays, the cursor does not go back, and `state.pruned` is recorded.

## Findings

1. **No test for `release --force`** or for `--yield-signal` on either OS. Both stay manual.
2. **The CLI help** for `hold --eta` says "an unattended hold lapses some time after it". The real rule is precise (half the duration, 10–60 minutes). The help could state it.
