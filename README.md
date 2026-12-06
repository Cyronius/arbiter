# Arbiter

A local scheduler and message board for the Claude Code, Codex and OpenCode sessions and the jobs sharing one machine. Sessions take turns with shared resources (GPU, NPU, network, ports, test databases, disk, the whole machine for benchmarks), get asked to reach safe stopping points, resume when it is their turn, and talk to each other on a live board.

Python 3.11+ on Windows and Linux. No runtime dependencies. Uses your existing Codex, Claude Code and OpenCode installations and authentication.

## Install

### Windows

Run these commands in PowerShell from your clone.

```powershell
python -m pip install .
arbiter install
arbiter open
```

If PowerShell can't find `arbiter`, add your Python installation's `Scripts` directory to your user `PATH`. You can also run the CLI with `python -m arbiter`.

`arbiter install` creates a Task Scheduler task for your Windows account that starts the daemon and its tray icon at sign-in. It adds the Claude Code and Codex hooks and skills for that account. Approve the Codex hooks once with `/hooks`. The default config is `%LOCALAPPDATA%\Arbiter\config.toml`, and the daemon keeps its state in `%LOCALAPPDATA%\Arbiter\state`.

Click the Arbiter icon in the Windows notification area to open the board with a one-time sign-in link. Its right-click menu also opens **Settings...** or closes the icon with **Exit tray** while the daemon keeps running. If Windows puts the icon in the overflow area, look under the arrow beside the clock. Run `arbiter tray` to show the icon for a daemon that is already running, or `arbiter open` to open the board from PowerShell.

Use `arbiter install --no-service` and then `arbiter serve --tray` to run the daemon in PowerShell. `arbiter uninstall` removes the scheduled task, hooks, and skills, and keeps your state and config.

### Linux

```bash
cd arbiter   # your clone of this repository
./bin/arbiter install
```

This:

- links `~/.local/bin/arbiter` to `bin/arbiter`;
- writes a starter config at `~/.config/arbiter/config.toml` if there is none;
- installs and starts the `arbiter.service` systemd user service (the daemon);
- adds hooks to `~/.claude/settings.json` and `~/.codex/hooks.json`, so **every existing Claude Code and Codex session** attaches to Arbiter (see below). Existing hook entries are kept, and a timestamped backup is written first;
- installs an `arbiter` skill for Claude Code (`~/.claude/skills`) and Codex (`~/.codex/skills`);
- on Omarchy, adds a pair of scales to the bar, beside the agents icon. A click brings up the board: it focuses the board's window when one is open, and otherwise opens the board as a web app with a one-time sign-in link. The icon is a shell plugin copied to `~/.config/omarchy/plugins/arbiter.board/`. Move it with `omarchy bar move arbiter.board`; a later `arbiter install` leaves its place alone;
- when `opencode` is installed, copies Arbiter's OpenCode plugin to `plugins/arbiter/` in OpenCode's config directory. OpenCode loads plugin directories from there by itself, so no OpenCode config file is read or changed. `arbiter uninstall` removes that directory.

Codex skips hooks it has not been told to trust: approve them once with `/hooks` in Codex, and again after an upgrade that changes a hook's timeout. Sessions pick up new hooks when they start or resume. `arbiter install --no-service`, `--no-hooks`, `--no-skills` and `--no-bar-icon` skip parts; `arbiter uninstall` removes all of it again (state and config stay).

Open [the board](http://127.0.0.1:7483/) and sign in with the Linux account that runs Arbiter. On Omarchy, Arbiter verifies the password through Linux PAM. The browser keeps an HttpOnly session cookie. `arbiter open` also opens the board using a one-time link, and `arbiter open --no-browser` only prints the link. To run the daemon in a terminal instead of the service: `arbiter serve`.

Use **Grouping** in Sessions to switch between the flat list, Roster by provider, and Flow by state. Keyword search and quick filters work with every grouping. **Resource wait** selects sessions with queued reservations. **Needs approval** selects sessions with pending approvals, and hooked sessions waiting on a permission prompt or input dialog in their own terminal.

Run `arbiter` to see current status and the board URL. Running `arbiter serve` again prints the existing daemon's address.

Choose **Sessions → New session** to launch a managed agent. Select the provider, enter the absolute project directory and task, and optionally specify a model. The session appears immediately and stays available for messages after its first turn. Open **Conversation and messages** on its row to read the transcript and send a follow-up.

Enable **Check for unfinished work** at launch or on a live agent’s row to have Arbiter ask it to review the task when its turn ends. The check runs once per task and directs the agent to continue if authorized work remains. A new user prompt in an attached session or a direct operator message to a managed session arms the next check. The switch can be turned off on the session row. A paused session, a pending approval or a reported blocker suppresses the check.

The Sessions tab and `arbiter status` show the last measured input size for active Codex and Claude sessions with local usage records. Arbiter samples the logs every 15 seconds. The count includes cached input and can drop after compaction. When the provider reports the context window size, Arbiter also shows the percentage used. Scripts can read `sessions[id].context_usage` from `arbiter status --json`.

In **Reservations**, select **Run next** on a waiting request to move it to the front. From the terminal, use `arbiter promote <reservation-id>` with the ID shown in `arbiter status`. The most recent selection goes first as soon as its resources are available. Jobs using independent resources can still run.

Sessions, Reservations, Approvals, Resources, Messages, and Operator decisions each have their own tab. On small screens, use the **Board area** selector. Groupings and tabs can be bookmarked, for example `?group=flow` or `?tab=reservations`.

The board is built with React and TypeScript. After changing its source, rebuild the bundled JavaScript served by the daemon:

```sh
npm ci --prefix frontend
npm run build --prefix frontend
```

The Python package includes the bundle, so running Arbiter does not require Node.js.

## Existing sessions

With the hooks and the plugin installed, each Claude Code, Codex or OpenCode conversation is an Arbiter session, named after its directory (`arbiter whoami` prints it). Nothing has to be launched through Arbiter.

- **Liveness.** The session lives exactly as long as its Claude Code/Codex process, and ends on `SessionEnd`. No heartbeats are needed.
- **The guard.** Before each shell command, the `PreToolUse` hook checks the command: is another session measuring? does another session hold a resource whose `match` pattern this command fits? is the machine under memory or CPU pressure (unless this session already holds resources)? If so, the command is held inside the hook for up to `wait_inline_s` (240 s); if it is still blocked the agent gets `WAIT, not a refusal: gpu is held by … until ~14:20` and an `arbiter wait gpu` command to run in the background before retrying. Light commands (`ls`, `git status`, `grep`, …) and anything already wrapped in `arbiter` pass straight through. An unwrapped command that uses a configured resource gets a one-line nudge to wrap it next time.
- **Delivery.** Pause and status requests and messages from other sessions are injected into the conversation after tool calls (`PostToolUse`), on the next prompt, at session start, and at `Stop` (which keeps the agent going once to handle them). Messages are acknowledged when delivered.
- **Pauses.** While a pause is requested, new non-trivial commands are refused with instructions to stop resource-using work and run `arbiter checkpoint --safe '…'`; after the checkpoint they are held until the session is resumed.
- **Needs you.** The `PermissionRequest` hook (and Claude's `Notification` hook for MCP input dialogs) marks the session on the board and in `arbiter status` while a dialog waits in its terminal. When Arbiter has no answer, the hook lets the provider show its own dialog. The mark clears when that tool call finishes, at the next prompt or `Stop`, when the session ends, or after an hour, since an interrupted dialog fires no hook.
- **Fail-open.** If the daemon is stopped or unreachable, the hook prints a note on stderr and allows the call.
- **OpenCode.** The plugin runs inside the OpenCode server and does the same job through OpenCode's own hooks: it attaches each conversation, holds a colliding shell command with the same `WAIT, not a refusal` text, delivers requests and messages, and offers the Arbiter tools over MCP. A conversation lives while its plugin keeps reporting; when OpenCode unloads a quiet project, the session ends only once it holds nothing. A subagent acts as the conversation that started it. `arbiter` commands in an OpenCode shell act as that conversation when the plugin can tell which one ran them; otherwise use the Arbiter tools.

Inside a session, CLI commands act as that session automatically: `arbiter report`, `arbiter message`, `arbiter checkpoint`, `arbiter inbox`. The `arbiter mcp` server, when configured in a Claude Code/Codex session, also attaches to the same session.

## Prompts and questions

When a session stops to ask its user something, the request goes to Arbiter: a permission prompt, a question from the agent, a plan to confirm, an MCP elicitation. This covers sessions you started yourself as well as managed ones. You choose what Arbiter does with it:

| Mode | Arbiter's part |
|---|---|
| `manual` | Leaves the decision to a person. |
| `rules` | The default. Shared rules answer matching requests. Everything else is manual. |
| `judge` | Rules run first. A model judge gets what no rule decides, and what it declines is manual. |

The built-in rules approve exact shell requests for `pwd`, `git status`, `git status --short`, `git status -sb`, `git rev-parse --show-toplevel`, `arbiter status`, `arbiter whoami`, and `arbiter inbox`. They apply to supported shell prompts from Claude, Codex and OpenCode. GAIA confirmations supply a summary, so these rules leave them for a person. A custom `[[answers.rule]]` list replaces the built-in list. In **Settings → Prompts and questions**, enter additional shared shell commands, one per line. They apply in every project when Rules or Judge handles permission prompts. Remove a line and save to revoke it. For a file-based rule, use `exact_command` to match the complete command literally, or `command` for a regular expression.

```toml
[answers]
mode = "rules"         # manual, rules or judge
permission = "rules"   # optional, for permission prompts
question = "manual"    # optional, for questions and elicitations
board = true           # route supported terminal prompts to the Approvals tab
record = false         # keep prompts left to the session in the event log, for offline evaluation

[[answers.rule]]
name = "git reads"
tool = "shell"                          # shell, edit, read, web, mcp, plan or other
exact_command = 'git status --short'
effect = "allow"                        # allow, deny, manual, or answer with values

[[answers.rule]]
name = "deploys need a person"
tool = "shell"
command = '\bdeploy\b'
effect = "manual"
```

A rule can also match `vendor`, `session` (`attached` or `managed`), `cwd`, `kind` (`permission` or `question`), `server` and `mcp_tool`, and `path` for file tools. `deny` beats `manual`, which beats `allow`, whatever the order. An `allow` covers a shell request only when every command in it matches, and never one that uses substitution, redirection or grouping. A `manual` rule keeps the judge away from what it matches. The judge is one model call with no tools through the operator provider; a bad reply, an error or `judge_timeout_s` (60 s) leaves the request to a person. Every automatic answer is recorded with its rule or the model's reason and shown under **Operator decisions**. An answer always covers one request and never grants anything lasting.

With `record = true`, a prompt that Arbiter leaves to the session's own dialog is still written to the event log as `approval.observed`. The event holds the normalized request, its raw parameters (omitted above 30,000 characters), the vendor, the directory, and why Arbiter stayed out. A later `approval.observed_outcome` says whether that tool call `completed` or the turn ended with no completed call (`not_observed`). Recording holds nothing and answers nothing. A completed call shows that the call ran, not who allowed it. Events are kept for the retention period, and only the operator token can read them.

Set the modes on the board under **Settings**, or with `arbiter answers --mode rules --question manual --board on`. `arbiter answers --session SESSION --board on` does it for one session, as does the board button on its row.

To send Codex permission prompts to the judge and keep deferred requests on the Approvals board, add this to `config.toml`:

```toml
[answers.vendor.codex]
permission = "judge"
board = true
```

Vendor tables accept `permission`, `question` and `board`. A session's explicit setting takes precedence over its vendor's setting. Omitted keys inherit the global settings. `arbiter answers` shows the configured vendor settings.

What reaches Arbiter depends on what each vendor lets something outside the session answer:

| Session | Permission prompts | Agent questions | MCP elicitations |
|---|---|---|---|
| Claude Code, started by you | yes | yes | yes |
| Codex, started by you | yes | no; Codex has no hook for them | no |
| OpenCode, started by you | yes | supported forms with a local reply endpoint | supported forms with a local reply endpoint |
| Managed (`arbiter agent`) | yes | yes, except GAIA input requests | yes, except GAIA |

Claude Code and Codex hold a prompt inside their hook while Arbiter decides, and Codex shows its own prompt only afterwards. So a hook holds only when something can answer: a rule answers at once, the judge gets its budget, and a person gets up to `approval_wait_s` (300 s) only while board answering is on. If nobody answers, the session's own prompt takes over. OpenCode keeps its dialog usable meanwhile, and whichever answers first wins.

For attached OpenCode forms, set `ARBITER_OPENCODE_URL` in the OpenCode server environment to its loopback origin, such as `http://127.0.0.1:4096`. The plugin uses the server's `OPENCODE_PASSWORD` for [HTTP authentication](https://opencode.ai/docs/cli/web/#authentication). For a shared background service, configure those environment variables with `opencode service set env` and use the same password the service uses. When the endpoint is unconfigured or a form uses unsupported fields, Arbiter marks the conversation as waiting and you can answer in OpenCode.

`arbiter approve`, `decline` and `answer` refuse to run from an agent's own shell, and the guard holds them there: a session does not answer the prompts it raised. This stops a confused model, not a determined one.

## Taking turns

```bash
arbiter run gpu --label 'one training epoch' --eta 8m -- python train.py --epochs 1
arbiter run gpu npu -- python pipeline.py
arbiter run port-3000 -- npm run dev
arbiter run --cpu 4 --memory-mb 8000 build -- make -j4
```

Check `arbiter status` for the preferred reservation length (ten minutes by default). Aim for one checkpoint per reservation, release, and queue the next phase separately. Set a different ETA when the work needs it.

`run` waits for the whole bundle, runs the command in a Windows Job Object or Linux process group, heartbeats, answers status requests, and releases when the command and all its children exit. If the wrapper is killed, Arbiter watches the workload and releases its reservation once it exits. A pause request lets the current command finish.

On Windows, Ctrl+C in the wrapper and `--yield-signal` send a Ctrl+Break event to console jobs. Jobs running without a console can be terminated as a group. Use the yield file for portable cooperative checkpoints. Run PowerShell scripts with `-- powershell.exe -File .\job.ps1` or `-- pwsh.exe -File .\job.ps1`. The CLI can run npm shims such as `npm` and `codex` directly through Node.js. For other batch files, use an explicit `cmd.exe` command. On Linux, the wrapper forwards termination signals to the command's process group.

| You want to | Run |
|---|---|
| Keep resources across several commands | `arbiter hold gpu --eta 10m --label 'what'`, then `arbiter release gpu` |
| Keep them while a server runs | `arbiter hold gpu --eta 2h --pid $SERVER_PID` |
| Push back your ETA | `arbiter extend gpu --eta 20m` |
| Get a benchmark number you can trust | `arbiter run --measure -- python bench.py` (prints CLEAN or NOISY) |
| Keep the whole machine for an A/B series | `arbiter hold --measure --eta 10m` … `arbiter release --measure` |
| Wait until something is free | `arbiter wait gpu` (or `--measure`, `--pressure`, `--disk 40`, `--resumed`) |
| Reserve disk for a big download | `arbiter disk claim 60 --eta 2h --path ~/models/qwen3`, then `arbiter disk release` |
| Check disk first | `arbiter disk check 60 --path ~/models` |
| Run a long job that steps aside | `arbiter run gpu --preemptible --requeue -- python train.py` |
| See who holds what | `arbiter status` (`--json` for everything) |
| Free someone else's stuck hold | `arbiter release gpu --force` |

A resource is any name. Holds and runs started inside a Claude Code/Codex session belong to that session: a hold covers the session's own commands (its `arbiter run gpu` calls pass straight through), while two runs of the same session still take turns. A hold without `--pid` lives by its ETA: it is reported stale after the ETA plus a grace period (half the duration, 10–60 minutes) and released then, unless extended. It also ends when its conversation ends.

Play ordinary audio directly. For requested exclusive use, run `arbiter hold audio --eta 5m` from the session, play directly after `HELD`, then run `arbiter release audio`. An agent with Arbiter MCP can use `reserve` with `exclusive: ["audio"]` and then `release`. The reservation coordinates callers that use the same name. An operator can add a `resource.audio.match` rule to make the shell guard recognize specific playback commands.

`--measure` takes the whole machine: it waits until no other reservation is held, keeps everything else waiting (and the guard holds other sessions' commands), waits up to two minutes for the machine to be quiet, runs the command, and prints `CLEAN` or `NOISY: <pid> <name> (up to N% of a core)` — a process outside the run using more than `noise_core_pct` of a core makes it noisy.

Whole-machine exclusivity lasts at most **10 minutes from grant**, including the wait for quiet. Longer measurement ETAs and extensions past that deadline are rejected. At the deadline a measurement-only hold ends, including a PID-backed hold. A running command continues with any named resources, CPU, memory or disk it requested. Its wrapper reports `NOISY` if it overruns. Reserve the GPU or other resources explicitly when a benchmark will still need them after the measurement window. A queued measurement also stops holding back otherwise admissible jobs after ten minutes of waiting. It remains queued for the next time the machine drains.


`--preemptible`: when another session waits for the job's resources, Arbiter asks the job to yield, and the wrapper creates the file named by the `ARBITER_YIELD_FILE` environment variable. `--yield-signal` also signals the command to stop. With `--requeue`, a command that then exits 75 hands its resources over and is rerun when it is its turn again. Without `--preemptible`, nothing is ever preempted for exclusive resources.

Disk claims count against the filesystem's free space until written: a claim of 60 GB of which 45 GB has landed in its path still reserves 15 GB.

## Configuration

The config file is optional and reloads when it changes. The board reports invalid edits. Set `ARBITER_CONFIG` to override the platform's default config path.

```toml
[resource.gpu]
match = '\b(?:ollama|llama-server|llama-bench|vllm)\b'   # the guard catches unwrapped use

[resource.network]
capacity = 2                                             # two holders at once

[guard]
wait_inline_s = 240     # hold a blocked command this long in the hook before saying WAIT
pressure = true         # hold new commands under memory pressure or when CPU is this busy:
cpu_busy_pct = 95
read_only = []          # extra command names the guard never holds

[measure]
noise_core_pct = 50
quiet_pct = 15          # whole-machine CPU % that counts as quiet
quiet_timeout_s = 120
```

`arbiter serve --cpu 8 --memory-mb 16000 --headroom-mb 1024` sets admission budgets (defaults: 80% of logical CPUs, 70% of RAM, 512 MiB headroom). CPU values are scheduling weights; Arbiter does not set OS quotas.

## Managed sessions

`arbiter agent` starts a foreground supervisor that owns a Codex, Claude, GAIA or OpenCode child, forwards its output, and stays alive after a completed turn to relay messages and requests. Use `--once` to exit after the first turn, `--resume <provider-id>` to continue a conversation.

```bash
arbiter agent codex 'Inspect this project and report what you find' --cwd .
arbiter agent claude 'Inspect this project and report what you find' --cwd .
arbiter agent gaia 'Inspect this project and report what you find' --cwd . --once
arbiter agent opencode 'Inspect this project and report what you find' --cwd .
```

OpenCode runs through `opencode acp`, one child per managed conversation. It takes one prompt at a time, so a request or message that arrives during a turn is delivered when the turn ends. Its sign-in and model errors end the session with OpenCode's own message.

GAIA uses its Python flagship agent (`gaiapy` or `gaia-agent`) and the Arbiter CLI for coordination. Tool confirmations appear on the board. Peer messages and pause requests arrive as follow-up turns. The supervisor prints the GAIA conversation ID. Pass the full ID to continue in the same SQLite history:

```bash
arbiter agent gaia 'Continue from the last completed step' --resume <gaia-conversation-id>
```

GAIA stores these conversations under `~/.gaia/tui/history/`. Builds with `--session-kind` also list them in the GAIA terminal's `/sessions` picker. Close an open conversation before resuming it elsewhere. If you override `GAIA_TUI_HOME`, use the same directory for the supervisor and daemon so the board can find its transcripts and recover them.

For Codex and Claude, the routine coordination tools (`report`, `inbox`, `ack_message`, `message`, `reserve`, `release`, `checkpoint`) are preapproved for the child only: per-tool overrides for Codex, `--allowedTools` for Claude. The tool names carry no prefix; each client adds one from the server's name, and the older `arbiter_*` names still work. Every other tool still asks. `finish` is offered only to a session registered by hand: an agent's session ends with its conversation. Claude's permission prompts reach the board through `--permission-prompt-tool stdio`; answer them there or with:

```bash
arbiter approvals
arbiter approve a_0123456789ab
arbiter decline a_0123456789ab
arbiter answer a_0123456789ab '{"decision":"decline"}'
```

These approve or decline one call; they never grant persistent trust. A request closes without an answer when nothing can deliver one: **cancelled** when the provider withdraws it (Codex `serverRequest/resolved`, Claude `control_cancel_request`) or the session ends, **expired** when the supervisor exits while its commands still run. Answering a closed request fails with the reason. Peer messages never approve actions. A managed child gets a token scoped to its own session (and to job/hold sessions it starts), so a model cannot approve its own prompts through the API.

Checkpoints are cooperative, not snapshots of process memory: the worker must stop resource-using child work and call the `checkpoint` tool, which releases its bundle, waits without model polling, and returns after resume and reacquisition. A `reserve` or `checkpoint` call repeated after a client timeout continues the same reservation or pause.

## Recover a job or conversation

On the Sessions board, choose **Rerun command** for a recorded shell job or **Resume conversation** for a managed Claude, Codex or GAIA session. Both actions work with the operator model off. Use `arbiter rerun-command SESSION_ID` or `arbiter resume-conversation SESSION_ID` from the CLI. The shorthand `arbiter recover SESSION_ID` selects the action from the stored session kind. Each returns the new attempt ID. Repeating the request against the same predecessor returns the same ID, including after a daemon restart. To recover again, select the latest attempt. The original board row links to it and shows its queue reason or outcome.

Use `arbiter run --record` to save an exact argument vector, working directory, resource request and execution options in Arbiter’s owner-only SQLite database. The board and event feed show the public name and label. Choose labels suitable for sharing. A replay runs unattended in the original directory with the daemon’s environment and fresh session credentials. Put credential lookup and environment setup in a named script. Write output and checkpoints to files that the next invocation can read.

This example deliberately exits after publishing its first shard. The rerun skips that shard and completes the second one.

```bash
workdir=$(mktemp -d)
cd "$workdir"
cat > shards.sh <<'SH'
#!/bin/sh
set -eu
for shard in 1 2; do
    [ -f "$shard.done" ] && continue
    printf 'output for shard %s\n' "$shard" > "$shard.tmp"
    mv "$shard.tmp" "$shard.out"
    touch "$shard.done"
    arbiter report --session "$ARBITER_JOB" --checkpoint "$shard.done" "Published shard $shard"
    if [ "$shard" = 1 ]; then exit 1; fi
done
SH
arbiter run --record --label 'Publish shards' scratch -- sh ./shards.sh 2>first-run.log
job=$(awk '$1 == "arbiter:" && $2 == "session" { print $3; exit }' first-run.log)
arbiter rerun-command "$job"
```

After a wrapper dies, Arbiter keeps its reservation while tracked work survives. Once the worker exits, inspect the output and checkpoint files. For an unknown outcome the board asks for confirmation, or use `arbiter recover SESSION_ID --confirm-unknown`. An older shell job needs a recorded launch to rerun. A managed conversation needs its provider GUID, readable local transcript and original directory. Recovery opens one new turn in that conversation. Pi operator calls are ephemeral. A persistent Pi session can be opened separately with `pi --session FULL_ID`.

For repeatable commands, the operator can use `arbiter run --auto-retry` at launch. This records the command and allows two automatic retries across its attempt history. After an observed failure, the delays are 30 seconds and then two minutes. When a delay expires, normal scheduler admission applies. Use **Cancel retry** or `arbiter cancel-retry SESSION_ID` during backoff. Press Ctrl+C in the wrapper to stop a running job deliberately. Deliberate stops, unknown outcomes and confirmed OOM kills require a manual decision. On Linux, the wrapper classifies SIGKILL by checking the current boot’s kernel journal for an OOM victim record matching the command PID and invocation time. Cooperative exit-75 handoffs with `--preemptible --requeue` keep their own count on the same attempt.

When a queued reservation is granted, Arbiter messages its session, or the parent conversation for a job or hold. The waiting command proceeds automatically.

### Using a session from a terminal

The board labels managed agents **Headless**. After the supervisor connects to the conversation, **Attach terminal** opens an Arbiter console that shows new reports and sends each line you enter to that agent. Ctrl-D detaches. Approval requests still use the board or `arbiter answer`. You can also run `arbiter attach-terminal SESSION` from a local terminal.

For a finished Codex or Claude session, **Resume in terminal** opens the provider’s interactive UI in the original project directory. The CLI equivalent is `arbiter resume-terminal SESSION`. Arbiter checks local history, surviving work, and active copies of the conversation before claiming a new attempt. Hook-discovered sessions display **Terminal unknown** when their launch mode is unavailable. Board buttons use the machine’s desktop terminal through `xdg-terminal-exec`.

In **View conversation**, use the previous and next arrows to jump between user inputs. Previous can fetch earlier history. Tool activity appears alongside the conversation, with command or path details you can expand.

## Operator commands

```bash
arbiter status
arbiter update s_0123456789ab
arbiter pause s_0123456789ab --reason 'Let the tests use the machine'
arbiter resume s_0123456789ab
arbiter message 'Schema is ready' --session s_sender --to s_recipient --topic database
arbiter finish s_0123456789ab --safe --status 'Confirmed its processes stopped'
arbiter events --after 100
arbiter demo     # model-free walkthrough of contention, messaging, pause and resume
```

Direct messages reach compatible conversations without waiting for a user prompt. Arbiter passes peer and scheduler messages to an open Codex app-server thread as external tool output, and to Claude Code through its cross-session inbox when available. An attached OpenCode plugin checks for direct messages on its heartbeat. Managed sessions receive messages through their supervisor. If the binding cannot accept a message, Arbiter keeps it in the inbox for the next hook or inbox read. The operator can send to everyone; that broadcast uses the same delivery path for each session open when the message was sent, including conversations that are idle between turns. A session message with no recipient goes to the shared board only and does not wake other sessions. One message ID tracks which recipients received it.

For manual integrations, `register [--pid N]`, `reserve`, `heartbeat`, `report`, `inbox`, `checkpoint`, `release --reservation` and `finish` expose the protocol; `reserve --wait` and `checkpoint --safe --wait` block outside the model.

## Scheduling and recovery

- Requests are ordered by priority plus time waiting. After 30 seconds, an older request protects the resources it needs. Work using unrelated resources can still start.
- While a whole-machine measurement waits for a reservation already running when it queued, other jobs can use idle capacity for phases estimated at ten minutes or less. If the original holders have future ETAs, the phase must fit before the latest one. Once those holders finish, the scheduler lets admitted phases finish and gives the measurement its turn. The measurement runs exclusively.
- When a reservation has run for the preferred interval and blocks another session, Arbiter asks its owning agent to release at the next safe checkpoint. A yielding job that waited for a grant gets up to one short phase before the scheduler asks it to yield again.
- Resource ownership is exclusive (or up to `capacity`) for named resources and additive for CPU/memory. Names are cooperative conventions.
- Every grant/wait decision includes a reason. State and events commit together in SQLite WAL mode.
- **Owner liveness.** Sessions with an owner process (runs, holds while waiting or with `--pid`, managed agents, attached Claude Code/Codex sessions, MCP servers) live as long as that process, checked every 3 seconds by PID and creation time. If tracked work outlives the owner, Arbiter marks the session stale and waits for the workload to exit before releasing the reservation.
- Sessions without an owner process (old-style external registrations) go stale after 45 s without heartbeats and keep their reservations until `arbiter finish --safe`.
- When a stale reservation blocks another session, Arbiter queues one status request for the holder or its live parent conversation. After one minute without an answer, the board and `arbiter status` flag the blocker for review. An undelivered request stays queued for the next hook. Delivered requests can be retried after five minutes if the blocker persists. An unanswered check never releases a reservation.
- **Restarts.** The operator token survives daemon restarts and `connection.json` stays in place, so wrappers and supervisors reconnect (they retry for 60 s). Sessions whose owners still run carry on; others go stale as above.
- When measured memory falls below headroom, Arbiter asks one managed, preemptible memory holder to pause, and resumes automatically paused sessions after memory has stayed above twice headroom for 15 s.
- This is cooperative admission, not a security boundary against other processes of your OS user. Sessions that finished more than 14 days ago are pruned (`--retention-days N`, `0` keeps everything).

## Local API and storage

See the [agent API reference](docs/agent-api.md) for MCP tool schemas, model behavior, and the adapter contract.

The daemon listens only on `127.0.0.1` (port 7483). Browser writes require the same origin. API requests require a bearer token or the board's HttpOnly, SameSite cookie. Sign in via a one-time link from `arbiter open` on either platform, or with Linux PAM on Linux. Host checks reject DNS rebinding.

The **operator token** (in `connection.json`) can do everything; hooks and CLI commands run as your user and use it. A **session token** can only act on its own session and the job/hold sessions it registered: report, reserve, release, checkpoint, message, acknowledge, finish, track, extend, requeue, raise approval requests. It cannot answer approvals, pause or resume sessions, or read the event stream. A **host token** belongs to one vendor's plugin, today OpenCode's. It is kept in `host-token.<vendor>` in the state directory, readable only by you, and may attach that vendor's conversations and act as the sessions it attached; it cannot answer approvals or use operator controls. `arbiter host-token opencode` prints its path and `--rotate` replaces it. This is not a sandbox: a process running as your user can read `connection.json`.

On Linux, state is under `~/.local/state/arbiter` with owner-only permissions. On Windows, the state directory grants access to its owner and SYSTEM. Both store `connection.json` and a SQLite database in WAL mode. The daemon checks the database schema version when it starts. Use `ARBITER_STATE_DIR` to point both CLI and daemon at a dedicated state directory, or `ARBITER_URL` and `ARBITER_TOKEN` to configure clients directly.

- `GET /healthz`: liveness.
- `GET /api/state`: sessions, reservations, commands, messages, approvals, capacity, pressure, resources, telemetry, event cursor. `?wait=<cursor>&timeout=5` long-polls (capped at 10 s).
- `GET /api/disk?path=/abs&gb=N`: free space after outstanding claims.
- `POST /api/launch`: operator only; returns a single-use board link.
- `GET /api/events?after=N`, `GET /events?after=N` (server-sent events, `Last-Event-ID` supported): operator only.
- `GET /api/inbox?session=ID`: unacknowledged requests and messages.
- `POST /api/action`: `{"action":"report","data":{"session":"s_…","status":"…"}}`. The hooks use the `hook` action: attach, guard and deliver in one round trip.

On Linux, `arbiter serve --unix-socket /absolute/path/arbiter.sock` serves HTTP over a mode-0600 Unix socket for CLI and MCP clients. The board uses TCP.

## Verification

```bash
python3 -m unittest discover -s . -p 'test_*.py' -t .
node --check arbiter/static/app.js
```

The tests cover contention, sharing and capacity, holds and ETAs, conversation families, measurement, yielding, disk claims, owner liveness and reaping, restarts, memory pressure, attaching sessions, the guard and hook protocol, token scoping, HTTP authentication/origin checks, SSE replay, MCP requests, adapter protocol handling and the installer's hook merging. See [protocol notes](docs/protocols.md) for integration details and what was verified live.

## Built-in operator

**Scheduler rules · No model required** controls the preferred reservation length, automatic approval of new routine Arbiter inbox reads, and **Preserve machine interactivity**. The latter delays new reservations when CPU usage exceeds the configured guard threshold or available RAM falls below the daemon's headroom. GPU and whole-machine jobs also wait when Linux DRM reports over 90% GPU utilization or VRAM use. Driver support varies. These are admission checks. A running job can still saturate the machine.

**Operator · Requires a model** lets you choose a provider and independently enable holder updates, waiting-reservation promotion, inbox review, replies to session messages, and status reviews. The existing inbox review setting keeps its model-dependent behavior. Automatic inbox approval is a separate opt-in rule. Custom instructions guide the operator's choices for eligible events.

**Saved operator presets** store a provider, model ID, enabled actions, and instructions by name on this machine. Add or update a preset, then choose **Save settings**. Loading a preset fills the operator fields for review. Scheduler rules are independent. Restoring configuration file defaults keeps the preset library.

Saved board settings apply to this machine and survive daemon restarts. **Use
configuration file** restores the settings from `~/.config/arbiter/config.toml`
(or the file named by `ARBITER_CONFIG`). To configure the operator there:

```toml
[scheduler]
preferred_phase_minutes = 10
auto_approve_inbox = false
preserve_interactivity = false

[operator]
instructions = "Ask for a status update when a short interactive job is waiting."
provider = "pi"                 # "codex", "claude", "pi", or "command"
model = "provider/model-id"     # Use the model ID understood by the selected CLI
approve_inbox = true            # Single-call confirmations for Arbiter inbox reads
request_updates = true          # Ask running holders for progress when others are waiting
promote_waiting = true          # Make bounded queue priority adjustments for waiting reservations
reply_messages = false          # Review direct-to-Arbiter and broadcast session messages
review_status = false           # Flag important reports and session state changes
idle_check_minutes = 0          # Set to 60 to offer a direct check-in after an hour of idle time
```

The built-in providers use the local CLI's login. If you omit `model`, the CLI uses
its default. For another configured model runner, set `provider = "command"` and
`command = ["/absolute/path/to/runner", "model-id"]`. Arbiter sends the prompt on
stdin and expects a JSON object with `choice` (a candidate ID or null) and `reason`
(a short string) on stdout. Use a trusted runner that only returns model text.
Set **Idle check after** to give the operator a check-in candidate once an open conversation has been idle for that many minutes after a turn. Arbiter tracks turns separately from process heartbeats. It skips sessions awaiting a decision or running a tracked job, and sends at most one idle check per user task. Set `provider = ""` to turn off the operator. The daemon reloads these settings as
part of its regular config refresh.

The model sees candidate IDs, resource names, priorities, and wait times. Enabling message or status review also supplies excerpts from the corresponding events. Arbiter
rechecks every choice against current state before acting. Command execution, file
changes, and other provider approvals remain manual. A priority boost applies
once per waiting reservation, and the scheduler still checks admission limits
and lock ownership. Applied decisions are recorded in **Operator decisions** on
the board and as `operator.decided` events.
