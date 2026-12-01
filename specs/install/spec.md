# INSTALL — installing Arbiter into the machine and the agent tools

Canonical spec for `arbiter install` and `arbiter uninstall`: the daemon service, the hooks in Claude Code and Codex, the OpenCode plugin, the Omarchy bar icon, the skills, and the PATH link.

**Home repo:** arbiter
**Code:** `arbiter/install.py`, `arbiter/opencode.py` (`install_plugin`, `remove_plugin`), `arbiter/omarchy.py`
**Tests:** `tests/test_features.py` (`InstallTests`), `tests/test_opencode.py` (`InstallTests`), `tests/test_omarchy.py`
**Design record:** `docs/agent-integration-spec.md` §4.2
**Source:** `a659fef` (install, hooks, skills, Linux service), `98651b8` (Windows logon task, Windows hook forms), `56ce904` (OpenCode plugin, `PermissionRequest` and question hooks), `6d0a180` (Omarchy bar icon)

## Hooks

### INSTALL-HOOK-TABLE: The hook set for each vendor
**Applies to:** arbiter
**Verification:** test

`install.table(provider)` returns the hook groups that Arbiter installs. Claude Code and Codex get different sets, because Codex has fewer hook events.

**Acceptance criteria:**
- Both vendors: `SessionStart` (15 s), `UserPromptSubmit` (15 s), `PreToolUse` shell matcher (300 s), `PostToolUse` `*` (15 s), `Stop` (15 s), `PermissionRequest` `*` (600 s).
- Claude Code only: a second `PreToolUse` group with matcher `AskUserQuestion|ExitPlanMode` (600 s), `Notification` (5 s), `Elicitation` (600 s).
- `SessionEnd`: 10 s for Claude Code, 3 s for Codex (Codex caps `SessionEnd` hooks at 3 s).
- Shell matcher: Claude Code on Windows `^(Bash|PowerShell)$`, Claude Code elsewhere `Bash`, Codex `^Bash$`.
- Codex has exactly one `PreToolUse` group and no `Elicitation`.

### INSTALL-HOOKS-MERGE: Install keeps other hooks and is idempotent
**Applies to:** arbiter
**Verification:** test

`set_hooks(path, provider)` removes Arbiter's own handlers from the file, then adds the current table. Handlers that are not Arbiter's stay. Other top-level settings stay.

**Acceptance criteria:**
- A file with `model: "x"` and a foreign `UserPromptSubmit` handler → after two installs, `model` is `"x"` and `UserPromptSubmit` has exactly 2 groups (the foreign one and Arbiter's).
- Two installs give the same result as one install (no duplicate groups).

### INSTALL-HOOKS-UNINSTALL: Uninstall removes only Arbiter's hooks
**Applies to:** arbiter
**Verification:** test

`set_hooks(path, None)` removes Arbiter's handlers and any group or event that becomes empty.

**Acceptance criteria:**
- After uninstall, the foreign `UserPromptSubmit` handler is the only hook left, unchanged.
- When only Arbiter's hooks were present, the `hooks` key is removed from the file.
- A missing file stays missing.

### INSTALL-HOOKS-BACKUP: A timestamped backup before each change
**Applies to:** arbiter
**Verification:** test

Before `set_hooks` writes a file that exists, it copies the file to `<name>.arbiter-backup-YYYYMMDD-HHMMSS`. When the hooks would not change, it writes nothing and makes no backup. The write goes to a temporary file first and then replaces the original, and keeps the original file mode.

**Acceptance criteria:**
- Install into an existing file → one backup file exists, with the old content.
- A second install with no change → returns `None`, and no new backup appears.

### INSTALL-HOOK-OWNERSHIP: Arbiter recognizes its own handlers
**Applies to:** arbiter
**Verification:** test

`ours(handler)` decides which handlers Arbiter may replace or remove. It must accept each form that `table()` writes, and reject all other handlers.

**Acceptance criteria:**
- Windows Claude Code form: `command` = Python, `args` = `[<...>/arbiter/entry.py, "hook", "claude"]` → ours.
- Windows Codex form: `powershell.exe -NoProfile -NonInteractive -EncodedCommand <base64>` whose decoded script runs `<...>\arbiter\entry.py' 'hook' 'codex'` → ours.
- POSIX form: a command that contains `arbiter` and ` hook claude` or ` hook codex` → ours.
- `codegraph prompt-hook` → not ours. An `-EncodedCommand` that decodes to another script → not ours.

### INSTALL-CODEX-HOOKS: Codex hooks only where Codex exists, and the user must trust them
**Applies to:** arbiter
**Verification:** manual

Install writes `hooks.json` in `CODEX_HOME` (default `~/.codex`) only when that folder exists. Codex skips a hook until the user trusts it with `/hooks`, and asks again when the hook's content changes (for example a new timeout). Arbiter never writes Codex's trust entries.

**Verification (manual):**
1. With `~/.codex` present, run `arbiter install --no-service --no-skills`.
2. Confirm the output line says `approve them once in Codex with /hooks`.
3. Start Codex, run `/hooks`, and confirm each Arbiter hook is listed for approval.
4. Confirm `~/.codex/config.toml` has no new `hooks.state` entries until you approve them.

### INSTALL-HOOK-PICKUP: Sessions load new hooks when they start or resume
**Applies to:** arbiter
**Verification:** manual

Claude Code and Codex load hooks when a session starts or resumes. A session that is already running keeps its old hooks. Install prints this.

**Verification (manual):** run `arbiter install`, and confirm that the last line says `Existing sessions pick up the hooks when they start or resume.`

## OpenCode plugin

### INSTALL-OPENCODE-PLUGIN: One plugin folder, no OpenCode config change
**Applies to:** arbiter
**Verification:** test

When `opencode` is on PATH, install copies the plugin to `plugins/arbiter/` in OpenCode's config folder. OpenCode loads plugin folders by itself, so Arbiter reads and writes no OpenCode config file. A second install is an upgrade and replaces the files.

**Acceptance criteria:**
- The target folder holds exactly `.arbiter-plugin`, `arbiter.json`, `index.js`.
- `index.js` is byte-identical to `arbiter/opencode_plugin/index.js`.
- `arbiter.json` has `entry`, `state_dir`, and `python` (the installing interpreter).
- An existing `opencode.jsonc` is unchanged after install, upgrade and remove.
- Remove deletes the target folder.

### INSTALL-OPENCODE-FOREIGN: A folder Arbiter did not write stays untouched
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:**
- `plugins/arbiter/` exists without the `.arbiter-plugin` marker → install raises `not written by Arbiter`.
- Remove returns `None` and leaves the folder and its files unchanged.

### INSTALL-OPENCODE-PLUGIN-SHAPE: The plugin needs no build and grants nothing
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:**
- `arbiter/opencode_plugin/` holds only `index.js`.
- Every `import` in `index.js` is from `node:`.
- The source does not call `session.update`, does not answer `"always"`, and does not use `process.execPath`.

## Omarchy bar icon

### INSTALL-OMARCHY-ICON: Install, upgrade and remove the bar icon
**Applies to:** arbiter
**Verification:** test

On Omarchy, install copies the bar plugin to `~/.config/omarchy/plugins/arbiter.board/`. Only the first install places the icon on the bar. Later installs leave its place to the user. `--no-bar-icon` skips it.

**Acceptance criteria:**
- First install → returns `(target, True)`, the folder holds the plugin files and the marker, and `open-board` is executable (POSIX).
- A second install → returns `(target, False)` and restores changed files.
- Remove disables the plugin in the shell and deletes the folder.
- A folder without the marker → install raises `not written by Arbiter`, and remove leaves it.
- Placing asks the shell to rescan, then puts the icon after `omarchy.agents`. It returns `False` when no shell runs.

## Service

### INSTALL-SERVICE-WINDOWS: A logon task for the daemon
**Applies to:** arbiter
**Verification:** manual

On Windows, install creates the Task Scheduler task `Arbiter-<user SID>`. It runs `pythonw.exe entry.py serve --tray` (or `python.exe` when `pythonw.exe` is missing) at sign-in, with the user's token and least privilege. It ignores a second instance, has no time limit, runs on battery, and restarts up to 3 times, 1 minute apart. Install starts the task at once.

**Verification (manual):**
1. Run `arbiter install`.
2. Run `schtasks /Query /TN Arbiter-<SID> /XML` and confirm the settings above.
3. Confirm the tray icon appears.

### INSTALL-SERVICE-LINUX: A systemd user service for the daemon
**Applies to:** arbiter
**Verification:** manual

On Linux, install writes `~/.config/systemd/user/arbiter.service` (`serve`, `KillMode=process`, `Restart=on-failure`, `RestartSec=2`), enables it, and restarts it. A failed `enable` stops install with an error. `KillMode=process` lets recovery supervisors live through a daemon restart.

**Verification (manual):** run `./bin/arbiter install`, then `systemctl --user status arbiter.service`, and confirm it is active and enabled.

## Other parts

### INSTALL-STARTER-CONFIG: A starter config only when there is none
**Applies to:** arbiter
**Verification:** manual

Install writes `config.STARTER` to the config path only when no config file exists. It never changes an existing config.

**Verification (manual):** with an existing config, run install, and confirm the file is unchanged and no `wrote starter config` line is printed.

### INSTALL-SKILLS: The arbiter skill for Claude Code and Codex
**Applies to:** arbiter
**Verification:** manual

Install writes `skills/arbiter/SKILL.md` under the Claude Code config folder and under `CODEX_HOME`, each only when that tool's folder exists. Each install overwrites the file with the current text. Uninstall removes the `skills/arbiter` folders.

**Verification (manual):** run install, and confirm both `SKILL.md` files match `install.SKILL`.

### INSTALL-PATH-LINK: The `arbiter` command on Linux
**Applies to:** arbiter
**Verification:** manual

On Linux, install links `~/.local/bin/arbiter` to `bin/arbiter`. It replaces the path only when it is missing or is a symlink. Uninstall removes the link only when it points to this install.

**Verification (manual):** run install, then `readlink ~/.local/bin/arbiter`.

### INSTALL-SKIP-FLAGS: Install parts can be skipped
**Applies to:** arbiter
**Verification:** manual

`--no-service`, `--no-hooks`, `--no-skills` and `--no-bar-icon` each skip one part. `--no-hooks` also skips the OpenCode plugin.

**Verification (manual):** run `arbiter install --no-service --no-skills --no-bar-icon`, and confirm only the config, hooks and plugin lines are printed.

### INSTALL-UNINSTALL-KEEPS-STATE: Uninstall removes what install added, and keeps state and config
**Applies to:** arbiter
**Verification:** manual

Uninstall removes the service or logon task, Arbiter's hooks in both tools, the OpenCode plugin, the Omarchy icon, the skills, and the PATH link. It keeps the state folder and the config. When nothing is installed, it prints `nothing to remove`.

**Verification (manual):** run `arbiter uninstall`, and confirm that the state folder and `config.toml` still exist.

## Findings

Found while this spec was extracted from the code. Not fixed.

1. **No drift detection.** Nothing tells the operator when the installed hooks, plugin or skill are older than the code. On 2026-12-01 this machine had old Claude Code and Codex hooks (no `PermissionRequest`) and no OpenCode plugin. See `.claude/plans/integration-drift-check.md`.
2. **The installed skill is old too.** `~/.claude/skills/arbiter/SKILL.md` on this machine names only Claude Code and Codex, and lacks the audio guidance that `install.SKILL` now has. The drift check must include the skill files.
3. **The OpenCode plugin version never changes.** `arbiter.json` always records `0.1.0`, so a version comparison cannot find an old plugin. A content comparison is needed.
4. **README, Windows section** says install adds "the Claude Code and Codex hooks and skills". The code also installs the OpenCode plugin on Windows when `opencode` is on PATH.
5. **Test gaps:** `INSTALL-HOOKS-BACKUP` and `INSTALL-HOOK-OWNERSHIP` are `test` requirements with no test yet.
