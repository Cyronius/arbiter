# DISK — disk claims for large downloads

Canonical spec for `arbiter disk check`, `claim` and `release`.

**Home repo:** arbiter
**Code:** `arbiter/core.py` (`disk_check`, disk admission, `DISK_INTERVAL`), `arbiter/cli.py`, `arbiter/server.py` (`/api/disk`)
**Tests:** `tests/test_features.py` (`SchedulingTests`, `LivenessTests`), `tests/test_windows.py`
**Source:** `a659fef`

### DISK-CLAIM-UNTIL-WRITTEN: A claim counts until its bytes land
**Applies to:** arbiter
**Verification:** test

A disk claim reserves space on the filesystem of its path. The part already written to the claim's path stops counting. Arbiter measures this every 15 seconds (`DISK_INTERVAL`). A claim of 60 GB with 45 GB written still reserves 15 GB.

**Acceptance criteria:**
- A 70 GB claim is granted. A second 40 GB claim on the same filesystem is `requested` with a reason that contains `Disk`, and `disk_check(path, 40)` is not ok.
- After 60 GB is written to the first claim's path and free space is 55 GB, a tick grants the second claim.

### DISK-CHECK: Check free space after claims
**Applies to:** arbiter
**Verification:** test

`arbiter disk check N --path P` and `GET /api/disk?path=P&gb=N` report whether N GB are free on P's filesystem after outstanding claims. The path does not need to exist yet.

**Acceptance criteria:** on Windows, `/api/disk` for a folder that does not exist, with `gb=0`, returns `ok: true`.

### DISK-STALE-CHECK: A stale claim is checked only when it blocks
**Applies to:** arbiter
**Verification:** test

A claim whose owner went stale gets a status check only when it blocks another claim.

**Acceptance criteria:** a stale 70 GB claim and a waiting 40 GB claim with 35 GB free → no check. With 100 GB free and the stale claim still counted → exactly one `stale_check` command for the holder.

### DISK-RELEASE: Release a claim
**Applies to:** arbiter
**Verification:** manual

`arbiter disk release` ends the session's disk claim. The claim also ends with its session.

**Verification (manual):** run `arbiter disk claim 1 --eta 5m --path <dir>`, then `arbiter disk release`, and confirm `arbiter status` shows no claim.
