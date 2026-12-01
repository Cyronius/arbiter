# MEASURE — whole-machine runs for trustworthy benchmarks

Canonical spec for `--measure`: the reservation that takes the whole machine, its time limit, and the CLEAN or NOISY verdict.

**Home repo:** arbiter
**Code:** `arbiter/core.py` (`MEASURE_LIMIT_S`, `SHORT_PHASE_S`, admission), `arbiter/workers.py` (`wait_quiet`, `NoiseMeter`)
**Tests:** `tests/test_features.py` (`SchedulingTests`, `GuardTests`)
**Source:** `a659fef` (measure, backfill), `71cf114` (10-minute window)

### MEASURE-WHOLE-MACHINE: A measurement takes the whole machine
**Applies to:** arbiter
**Verification:** test

A measure reservation waits until no other reservation is held. While it is granted, every other reservation waits, and the guard holds other sessions' commands (`GUARD-MEASURE`).

**Acceptance criteria:**
- With a `build` holder, a measure request is `requested` with a reason that contains `Measurement waits`. When the holder finishes, the measure is granted.
- While it is granted, a request for `unrelated` is `requested` with a reason that contains `measuring`.

### MEASURE-LIMIT: Exclusivity lasts at most 10 minutes from grant
**Applies to:** arbiter
**Verification:** test

Whole-machine exclusivity lasts at most 10 minutes from grant (`MEASURE_LIMIT_S`), and this includes the wait for quiet. An ETA or an extension past that deadline is refused. At the deadline, a measure-only hold ends, also when it has a PID. A running command keeps any named resources, CPU, memory or disk it asked for, and its wrapper reports NOISY.

**Acceptance criteria:**
- `reserve measure=True eta=601` raises `ValueError` with `10 minutes`.
- `measure_until` = `granted` + 600.
- 300 s after grant, `extend eta=301` raises `ValueError` with `10 minutes`.
- After `measure_until`: `measure_expired` is true, a waiting `npu` request runs, a waiting `gpu` request still waits (the job keeps `gpu`), and the job stays `running`.
- A repeated `reserve` from the same job returns the same reservation ID.
- A PID-owned measure-only hold is `finished` and released after `measure_until`.

### MEASURE-BACKFILL: Short phases backfill while a measurement waits
**Applies to:** arbiter
**Verification:** test

While a measurement waits for holders that ran before it queued, other jobs can use idle capacity for phases of 10 minutes or less (`SHORT_PHASE_S`). If the earlier holders have future ETAs, a phase must end before the latest one. When those holders finish, admitted phases finish, and then the measurement runs alone.

**Acceptance criteria:**
- Holder has `gpu` for 600 s. Measure (ETA 60) waits. At +40 s, a 1 CPU request with ETA 590 waits (it does not fit), and an `npu` request with ETA 300 is granted.
- When the holder finishes, a new `gpu` request waits. When the `npu` phase finishes, the measure is granted with `eta − granted` = 60, and the `gpu` request is `waiting`.
- When the measure finishes, the `gpu` request runs.

### MEASURE-QUEUE-TIMEOUT: A queued measurement stops blocking after 10 minutes
**Applies to:** arbiter
**Verification:** test

A measurement that waits more than 10 minutes stops holding back other admissible jobs. It stays queued for the next time the machine drains.

**Acceptance criteria:** 700 s after a measure request queued behind a `gpu` holder, a 1 CPU request (ETA 601) and an `npu` request (ETA 600) are both granted.

### MEASURE-VERDICT: Wait for quiet, then print CLEAN or NOISY
**Applies to:** arbiter
**Verification:** manual

`arbiter run --measure` waits up to `quiet_timeout_s` (120 s) until whole-machine CPU stays below `quiet_pct` (15%) for `quiet_seconds` (3). If the machine does not get quiet, it says so and measures anyway. During the run, it samples other processes. It prints `CLEAN: no outside process used more than N% of a core`, or `NOISY: <pid> <name> (up to N% of a core)` when a process outside the run uses more than `noise_core_pct` (50) of one core. A run that passes the 10-minute window prints `NOISY: the whole-machine measurement window ended`.

**Verification (manual):**
1. Run `arbiter run --measure -- python -c "import time; time.sleep(5)"` on an idle machine. Expect `CLEAN`.
2. Start a busy loop in another terminal, then run step 1 again. Expect `NOISY` with that process.

### MEASURE-HOLD-SERIES: A whole-machine hold for an A/B series
**Applies to:** arbiter
**Verification:** manual

`arbiter hold --measure --eta 10m` keeps the whole machine across several commands. `arbiter release --measure` ends it. The 10-minute limit applies.

**Verification (manual):** hold with `--measure`, confirm another session's guarded command waits, then release and confirm it runs.

## Findings

1. **No test for the verdict logic** (`NoiseMeter`, `wait_quiet`). It samples real processes, so it stays manual.
