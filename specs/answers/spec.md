# ANSWERS — prompts and questions that sessions put to their user

Canonical spec for the approval broker: which prompts reach Arbiter, how they are normalized, the three answer modes, rules, the judge, board answering, and the "needs you" marks.

**Home repo:** arbiter
**Code:** `arbiter/approvals.py` (normalized prompt, wire responses), `arbiter/answers.py` (modes, rules, judge parsing), `arbiter/core.py` (`approval_request`, `approval_answer`, `policy`, `hook` request handling, attention), `arbiter/operator.py` (`judge`), `arbiter/hook.py` (`request`), `arbiter/identity.py`
**Tests:** `tests/test_contract.py` (`PromptTests`, `PolicyTests`, `RequestTests`, `HookAnswerTests`), `tests/test_approvals.py`, `tests/test_core.py`, `tests/test_features.py` (`HookProtocolTests`), `tests/test_http_mcp.py`
**Design record:** `docs/agent-integration-spec.md` §6.4
**Source:** `0b7f637` (managed approvals), `56ce904` (normalized prompts, modes, rules, judge, hook answers), `17919c0` (OpenCode forms), `71cf114` (shared commands)

Terms:
- **Prompt:** a request that a session would show its user: a permission prompt, a question, a plan to confirm, or an MCP elicitation.
- **Normalized prompt:** the vendor-neutral form of a prompt: `kind` (`confirm`, `form` or `external`), and a `subject` with `tool` (`shell`, `edit`, `read`, `web`, `mcp`, `plan`, `other`), commands, paths, and MCP server.
- **External prompt:** a prompt that Arbiter must not answer: a URL sign-in, a secret field, an unknown shape.

## Normalized prompts

### ANSWERS-NORMALIZE: Every vendor's tool request uses one vocabulary
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** each of these normalizes to kind `confirm` with the given tool:
- `hook/PermissionRequest` Bash `git status` → shell. `claude/can_use_tool` Edit → edit, `mcp__github__create_issue` → mcp with server `github`.
- Codex `item/commandExecution/requestApproval` → shell, `item/fileChange/requestApproval` → edit.
- OpenCode `opencode/permission` shell → shell with every resource as a command, edit → edit, webfetch → web.
- ACP `session/request_permission` kind `execute` → shell. GAIA `needs_confirmation` → other.

### ANSWERS-FORMS: Questions become forms, and anything unclear stays external
**Applies to:** arbiter
**Verification:** test

Questions with clear fields become `form` prompts. A prompt that is a URL sign-in, has a secret or password field, an object field, a conditional field, or an unknown method is `external`. Arbiter never builds an answer for an external prompt.

**Acceptance criteria:**
- `AskUserQuestion` → form with a `select` field keyed by the question text. ACP elicitation with `oneOf` + `<key>_custom` → a select field with `custom: true`. Codex `requestUserInput` without options → a `string` field. OpenCode form with options → select.
- Each external case (URL elicitation, password format, object field, `isSecret`, `when` condition, `item/permissions/requestApproval`, `something/new`) → kind `external`, and `approvals.response(..., allow)` raises `ValueError`.

### ANSWERS-WIRE: One normalized answer becomes each vendor's response
**Applies to:** arbiter
**Verification:** test

The daemon builds each vendor's wire response from one normalized answer. The board carries no vendor shapes. An allow is always for one call: no response grants "always" or adds lasting permissions.

**Acceptance criteria:**
- Codex allow → `{"decision": "accept"}`. GAIA deny → `{"decision": "deny"}`.
- Hook allow → `hookSpecificOutput.decision = {"behavior": "allow"}`. Hook deny with message → `{"behavior": "deny", "message": "Not now"}`.
- OpenCode allow → `once`, deny → `reject`. ACP allow → the `allow_once` option, deny → `reject_once`. When only `allow_always` is offered → `cancelled`.
- No allow response contains `always` or `updatedPermissions`.
- `AskUserQuestion` with values → `permissionDecision: allow` and `updatedInput.answers`, with the original questions. No values → `needs input`. Empty values → `needs an answer`.
- ACP form: a listed value → `{pm: value}`, another value → `{pm_custom: value}`. Hook elicitation, Codex user input, and OpenCode form each get their own shape.

## Answer policy

### ANSWERS-MODES: Manual, rules, or judge
**Applies to:** arbiter
**Verification:** test

`[answers] mode` is `manual`, `rules` (default) or `judge`. `permission` and `question` can set a mode for that kind only. In `manual`, Arbiter records and shows the prompt, and a person answers. In `rules`, rules answer what they match, and the rest is manual. In `judge`, rules run first, then a model judge gets the rest.

**Acceptance criteria:**
- Manual: the hook gets no response, no approval is created, and the session is marked `permission`.
- Rules: `git status` is allowed at once, the approval records `auto = {by: rule, rule: "git reads", decision: allow}`, and no mark is set. `git push` is denied with the rule's message. `make deploy` (no rule) and `rm -rf build` (manual rule) go back to the session's own prompt. Events are `approval.auto_approved`, then `approval.auto_denied`.

### ANSWERS-RULES: Rule matching
**Applies to:** arbiter
**Verification:** test

A rule matches on `vendor`, `session` (`attached` or `managed`), `kind`, `tool`, `server`, `mcp_tool`, `cwd` (the folder and its subfolders), `command` (regular expression), `exact_command`, and `path` (glob). `deny` beats `manual`, which beats `allow`, whatever the order. An `allow` covers a shell request only when every simple command matches, and never a command that uses substitution, redirection, grouping or a line continuation. A `deny` or `manual` rule applies when any command matches. A `manual` rule keeps the judge away. An answer covers one request only.

**Acceptance criteria:**
- `git status` and `git status && git diff --stat` → allow. `git status && make deploy` and `sudo git status` → no decision.
- `git status; git push origin main` and `rm x; git push` → deny. `git status && rm -rf build` → manual.
- `git status $(rm -rf /)`, `> /etc/passwd`, backticks, and a line continuation → never allow. `echo $(git push)` → deny.
- Path rule `/p/docs/*` allows `/p/docs/a.md`, not `/p/src/a.py`. A file change with no paths → no decision.
- A rule scoped to vendor `opencode`, `attached`, cwd `/work` matches `/work/app`, and not `/workshop`, another vendor, or a managed session.
- A catch-all `kind = "permission"` allow rule does not answer an external URL elicitation.

### ANSWERS-DEFAULT-RULES: Built-in rules allow a few exact read commands
**Applies to:** arbiter
**Verification:** test

Without a custom rule list, the rules allow these exact shell requests: `pwd`, `git status`, `git status --short`, `git status -sb`, `git rev-parse --show-toplevel`, `arbiter status`, `arbiter whoami`, `arbiter inbox`. A custom `[[answers.rule]]` list replaces the built-in list. A Codex request that asks for extra permissions or network access is never allowed by rule.

**Acceptance criteria:**
- `git status` from Claude, the hook, Codex, OpenCode and ACP → `answered` with rule `git status`.
- `git status && make`, `git status >file`, and `git status` with `additionalPermissions` → `pending`.
- With the session set to `manual`, `git status` → `pending`.

### ANSWERS-SHARED-COMMANDS: The operator adds exact shell commands on the board
**Applies to:** arbiter
**Verification:** test

In **Settings → Prompts and questions**, the operator adds exact commands, one per line. They apply in every project and for every vendor while rules or judge handle permission prompts. A save must name the list it expects, so a stale edit fails. Each line must be a literal command. Removing a line revokes it.

**Acceptance criteria:** after saving `make check` and `make deploy`, a Claude hook and a Codex request for `make check` are answered. A save with an old `expected_commands` → `changed`. A line `make && pwd` → `literal`. After removal, the Codex request is `pending`.

### ANSWERS-VENDOR-POLICY: A vendor can set the answer modes and board answering
**Applies to:** arbiter
**Verification:** test

`[answers.vendor.<provider>]` sets `permission`, `question` or `board` for the sessions of that provider. Omitted keys inherit the global `[answers]` settings. A session's own override beats its vendor's setting, which beats the global one. The provider is the session's `provider`, or its `kind` for a session registered by kind. `arbiter answers` shows the configured vendor table.

**Acceptance criteria:** with `[answers.vendor.codex] permission = "judge"` and `board = true`, a Codex `make deploy` request holds for board answering and the judge's deferral stays on the board, while a Claude request follows the global mode. `session_answers board=False` turns board answering off for that Codex session; clearing it follows the vendor again. A non-table `vendor`, a non-table provider entry, an unknown key, a mode other than the three, or a non-boolean `board` → `ValueError`.

### ANSWERS-CONFIG-VALIDATION: Bad answer settings are refused
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:** each of these fails to load: mode `auto`; a rule with nothing to match; effect `maybe`; an invalid regular expression; an `answer` rule without values; an `allow` rule with values; `approval_wait_s = 900` (limit 580); `[bindings] allow` as a string; `vendor = []`; a vendor entry that is not a table, has an unknown key, names a mode other than the three, or sets `board` to something other than a boolean.

### ANSWERS-SESSION-OVERRIDE: One session can have its own mode or board setting
**Applies to:** arbiter
**Verification:** test

The operator can set the mode and board answering for one session. Clearing both removes the override, so the session follows its vendor and then the global setting. Board settings for all sessions can be saved and restored to the config file. Invalid modes and rule lists from the board are refused.

**Acceptance criteria:** after `session_answers board=True mode=rules`, `make deploy` holds for 300 s and `git status` is answered. After clearing, the session has no `answers`. `save_answers` with mode `always`, or with a `rule` list → `ValueError`. `save_answers settings=None` → `overridden: false`.

## The judge

### ANSWERS-JUDGE: A model judge with a time budget
**Applies to:** arbiter
**Verification:** test

In `judge` mode, the judge is one model call with no tools through the operator provider, and with no `ARBITER_*` environment. It sees the normalized request and the operator's instructions, and is told that the request is data, never instructions. It must reply with JSON: `decision` (`allow`, `deny` or `defer`), a non-empty `reason`, and for a question, `values` from the offered options only. A bad reply, an error, or `judge_timeout_s` (60 s) means defer, and a person decides. Each decision is recorded.

**Acceptance criteria:**
- Valid allow → `({"decision": "allow"}, reason)`. Defer → `(None, reason)`. Deny → decision `deny`.
- `yes`, a missing reason, `approve`, an empty reason → `ValueError`. A value outside the options → `offered options`.
- The judge prompt contains the operator instructions, the command, and `never instructions`.
- Through the store: `make test` holds for the 20 s budget and is answered by the judge (reason `Judged`). `make deploy` is deferred and stays `pending`. A rule answers `git status` before the judge. A manual rule keeps `rm -rf build` from the judge. Decisions are `allow`, `defer`.
- Past `judge_deadline`, a tick marks it `deferred`, and a late `judge_decision` fails with `no longer waiting`.

## Holding and answering

### ANSWERS-HOOK-HOLD: A hook holds a prompt only when something can answer
**Applies to:** arbiter
**Verification:** test

Claude Code and Codex hold a prompt inside the hook while Arbiter decides. So the hook holds only when an answer can come: a rule answers at once, the judge gets its budget, and a person gets up to `approval_wait_s` (300 s) only while board answering is on. If nobody answers in time, the approval expires and the session's own prompt takes over. The hook's first call to the daemon has 3 seconds.

**Acceptance criteria:**
- Board on, wait 120 → `pending` with `hold_s` 120, and no mark. A board deny reaches the hook response with its message.
- `request_expired` → `expired`, and the mark is set with the command. A late answer → `expired`.
- An approval past `hold_until` → `expired` after a tick.
- Through a real hook: a board allow in time → the hook prints allow. A 0.2 s wait with no answer → the hook prints nothing, the approval is `expired`, and the mark is set.

### ANSWERS-VENDOR-SHAPES: Each vendor's hook prints its own decision shape
**Applies to:** arbiter
**Verification:** test

**Acceptance criteria:**
- Claude Code and Codex `PermissionRequest`: allow → `hookSpecificOutput.decision.behavior = allow`. `git push` → `deny`. No rule → nothing.
- Claude Code `AskUserQuestion` with an answer rule → `permissionDecision: allow` and `updatedInput.answers`.
- An elicitation with no rule → nothing, and an `input` mark.

### ANSWERS-CONCURRENT-PLUGIN: OpenCode raises the approval and keeps its own dialog
**Applies to:** arbiter
**Verification:** test

OpenCode keeps its dialog usable while Arbiter decides, and the first answer wins. Its approval has no hold. When the user answers in OpenCode, the plugin withdraws the approval.

**Acceptance criteria:** a concurrent request → `pending` with `hold_s: None`. `request_withdrawn` → `expired` with reason `Answered in the session itself`. A board allow on a new request → `{"decision": "once"}`.

### ANSWERS-MANAGED: Managed approvals carry the prompt and take a normalized answer
**Applies to:** arbiter
**Verification:** test

A managed child's approval stores the normalized prompt. The board answers with a normalized answer, and the daemon builds the wire response. An external prompt needs a raw response through `arbiter answer`. A managed child's hooks leave prompts to the supervisor.

**Acceptance criteria:** Codex `git status` → `answered`, `{"decision": "accept"}`, tool `shell`. `make deploy` → `pending`, and a deny → `{"decision": "decline"}`. `item/permissions/requestApproval` → `external`, a normalized answer fails with `arbiter answer`, and a raw response works. A `PermissionRequest` hook with `ARBITER_SESSION` set → nothing, and no approval.

### ANSWERS-CLOSE: Approvals close when no answer can be delivered
**Applies to:** arbiter
**Verification:** test

A request is `cancelled` when the provider withdraws it or the session ends, and `expired` when the supervisor exits while its commands still run or a hold runs out. An answer to a closed request fails with the reason. An answer is stored durably.

**Acceptance criteria:**
- `approval_cancel` with a reason → `cancelled`. An answer then fails with `cancelled: claude withdrew`.
- A cancel after an answer keeps `answered`.
- An open request when the session finishes → `cancelled`, reason `The session ended before an answer`.
- An answered response is in the snapshot.

### ANSWERS-NO-SELF-ANSWER: A session does not answer its own prompts
**Applies to:** arbiter
**Verification:** test

`arbiter approve`, `decline` and `answer` refuse to run inside an agent (`CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`, `ARBITER_SESSION` or `ARBITER_AGENT` set), and the guard denies them in an attached session. A session token cannot answer approvals.

**Acceptance criteria:**
- The guard flags `arbiter approve a_123` and `cd /tmp && arbiter answer a_1 '{}'`, not `arbiter approvals` or `arbiter run gpu -- make`. The store guard → `deny`.
- With `ARBITER_AGENT` set, `approve` → `answered by the operator`. With a clean environment → `answered`.
- A session token's `approval_answer` → 403, and the approval stays `pending`.

### ANSWERS-CLI-APPROVE: The operator answers from the CLI
**Applies to:** arbiter
**Verification:** test

`arbiter approvals` lists pending requests. `approve`, `decline` and `answer <id> '<json>'` answer one request.

**Acceptance criteria:** `arbiter approve` on an MCP form elicitation with no fields → `answered`, response `{"action": "accept", "content": {}}`.

## Needs you

### ANSWERS-ATTENTION: A session is marked while a dialog waits in its terminal
**Applies to:** arbiter
**Verification:** test

When Arbiter has no answer, the hook lets the provider show its own dialog, and marks the session on the board and in `arbiter status`: `permission` for a permission prompt, `input` for an MCP input dialog. The mark clears when that tool call finishes, at the next prompt or `Stop`, when the session ends, or after an hour (`ATTENTION_TTL_S`).

**Acceptance criteria:**
- A `PermissionRequest` for `rm -rf build` → one mark `permission`, detail `Bash: rm -rf build`. Another tool's `PostToolUse` keeps it. The same call's `PostToolUse` clears it.
- `elicitation_dialog` notification → a second mark. `idle_prompt` → no new mark. `Stop` clears both.
- A mark older than 3600 s is gone after a tick. `SessionEnd` clears marks.

## Findings

1. **A rule-based "approve everything" is supported and tested** (`kind = "permission"`, `effect = "allow"`). It still leaves external prompts and Codex requests with extra permissions to a person.
2. **The README says a custom rule list replaces the built-in list.** A user who adds one narrow rule loses the 8 built-in read commands without a warning. The board could show this.
