# GUARD — the shell command guard in attached sessions

Canonical spec for the `PreToolUse` guard: what it holds, what it lets pass, and what the agent is told.

**Home repo:** arbiter
**Code:** `arbiter/guard.py`, `arbiter/hook.py` (`Hook.guard`, `main`), `arbiter/core.py` (`hook` action, guard verdict), `arbiter/opencode_plugin/index.js` (same rules in OpenCode)
**Tests:** `tests/test_features.py` (`GuardTests`, `HookProtocolTests`, `PureTests`), `tests/test_opencode.py`
**Source:** `a659fef` (guard, hook), `98651b8` (Windows command names), `56ce904` (approval self-answer block), `e63b375` (audio)

Terms:
- **Guard:** the check that the `PreToolUse` hook runs on each shell command in an attached session.
- **Light command:** a command whose first word is in `READ_ONLY` (for example `ls`, `grep`, `cat`, `cp`, `rm`, read-type `git` subcommands) or in `[guard] read_only`. The guard never holds it.

### GUARD-MATCHED-RESOURCE: A command that uses another session's resource waits
**Applies to:** arbiter
**Verification:** test

A command that fits a resource's `match` pattern waits when another conversation holds that resource. The holder's own conversation passes. A command wrapped in `arbiter` passes, because `arbiter run` waits for its own turn. A light command passes.

**Acceptance criteria:** conversation A holds `gpu` with label `finetune`.
- B runs `llama-server -m model.gguf` → `wait`, and the reason contains `gpu is held by` and `finetune`.
- A runs the same command → `allow`.
- B runs `arbiter run gpu -- llama-server -m m` → `allow`.
- B runs `ls -la` → `allow`.

### GUARD-WAIT-TEXT: A held command gets wait instructions, not a refusal
**Applies to:** arbiter
**Verification:** test

The hook holds a blocked command for up to `wait_inline_s` (240 s), and passes it when it gets free. If it is still blocked, the hook denies the call with a text that starts `WAIT, not a refusal:`, names who holds what until when, and gives an `arbiter wait <resources>` command to run in the background. The agent reruns the same command when that prints `FREE`.

**Acceptance criteria:** a `PreToolUse` for `llama-server -m x` while another conversation holds `gpu` → `permissionDecision` is `deny`, and the reason starts with `WAIT, not a refusal` and contains `arbiter wait gpu`.

### GUARD-FREE-PASS: A free command passes with no output
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** `PreToolUse` for `pytest -q` with nothing held → the hook prints nothing.

### GUARD-NUDGE: Unwrapped use of a free resource gets a hint
**Applies to:** arbiter
**Verification:** test

When a command fits a resource's `match` pattern and the resource is free, the command passes with a one-line hint to wrap it next time.

**Acceptance criteria:** `llama-server -m m` with `gpu` free → `allow`, and the context contains `arbiter run --exclusive gpu`.

### GUARD-MEASURE: A measurement holds everyone else's commands
**Applies to:** arbiter
**Verification:** test

While a measurement is granted, every other conversation's non-light command waits. The measuring conversation passes.

**Acceptance criteria:** A's job holds a measurement. B's `make` → `wait`. A's `make` → `allow`.

### GUARD-PRESSURE: Heavy commands wait under memory or CPU pressure
**Applies to:** arbiter
**Verification:** test

With `[guard] pressure = true`, a non-light command waits while free memory is below headroom or CPU use is above `cpu_busy_pct` (95). A session that already holds resources is not held for pressure.

**Acceptance criteria:**
- At 50 MB free: `make -j16` → `wait`, `git status` → `allow`.
- At 5000 MB free and 99% CPU: the reason for `make` contains `CPU`.

### GUARD-PAUSE: A paused session is told to checkpoint, then held
**Applies to:** arbiter
**Verification:** test

While a pause is requested and not yet confirmed, a new non-light command is denied with instructions to stop resource-using work and run `arbiter checkpoint --safe`. The checkpoint command itself passes. After the checkpoint, new commands wait until the session is resumed.

**Acceptance criteria:** after a pause request, `make` → `deny` with `arbiter checkpoint` in the reason. `arbiter checkpoint --safe done` → `allow`. After checkpoint, `make` → `wait`.

### GUARD-AUDIO: Audio playback is guarded only by an explicit rule
**Applies to:** arbiter
**Verification:** test

There is no default `match` pattern for audio. With an operator rule (`resource.audio.match`), a playback command waits while another conversation holds `audio`, and passes for the holder.

**Acceptance criteria:**
- No rule: B's `SoundPlayer` command → `allow` while A holds `audio`.
- Rule `\bSoundPlayer\b`: A → `{"decision": "allow", "wait_inline_s": 0}`, B → `wait` with resources `["audio"]`.
- After A finishes and B's own `audio` reservation is granted, B → allow. After B releases, A → allow.

### GUARD-CLASSIFY: Light, wrapped and matched commands are recognized
**Applies to:** arbiter
**Verification:** test

The classifier splits a command at `&&`, `||`, `;`, `|`, `&` and new lines. It drops leading `VAR=value` words and transparent wrappers (`sudo`, `nice`, `env`, `timeout 5m`, and others). A command is light only when every part is light. A command is wrapped only when every part is light or starts with `arbiter`.

**Acceptance criteria:**
- `ls -la && git status | head` → light. `ls; python train.py` → not light.
- `arbiter run gpu -- python bench.py` → wrapped. `cd x && arbiter run gpu -- llama-server` → wrapped. `python bench.py` → not wrapped.

### GUARD-NO-SELF-ANSWER: An agent's shell cannot answer approvals
**Applies to:** arbiter
**Verification:** test

`arbiter approve`, `decline` and `answer` refuse to run from inside an agent session, and the guard holds them there. This stops a confused model, not a determined one.

**Acceptance criteria:** see `ANSWERS-NO-SELF-ANSWER`.

### GUARD-FAIL-OPEN: A broken or absent daemon never blocks work
**Applies to:** arbiter
**Verification:** manual

If the daemon is stopped or unreachable, or the hook fails, the hook prints `arbiter hook: <error> (allowed)` on stderr and allows the call. A hook without a `session_id` does nothing.

**Verification (manual):** stop the daemon, run a shell command in a Claude Code session, and confirm it runs with the stderr note.

### GUARD-DISABLE: The guard can be turned off
**Applies to:** arbiter
**Verification:** manual

`[guard] enabled = false` turns the guard off. `[guard] read_only` adds command names that the guard never holds.

**Verification (manual):** add `make` to `read_only`, hold a resource that `make` matches from another session, and confirm `make` passes.

## Findings

1. **`READ_ONLY` holds commands that write** (`rm`, `cp`, `mv`, `sed`, `tee`, `git commit`). The intent is "never needs a turn", not "read only". The name can mislead a reader. The README calls them "light commands".
2. **`GUARD-DISABLE` has no test.**
