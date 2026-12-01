# Arbiter specs

Canonical requirements for Arbiter, extracted on 2026-12-01 from the code, the README, the docs, the tests and the commit history. Each folder holds one feature. The folder name is the requirement prefix.

| Folder | Prefix | Feature |
|---|---|---|
| [`sched/`](sched/spec.md) | SCHED | Reservations, order, holds, yielding, memory pressure, state |
| [`measure/`](measure/spec.md) | MEASURE | Whole-machine runs and the CLEAN or NOISY verdict |
| [`disk/`](disk/spec.md) | DISK | Disk claims for large downloads |
| [`guard/`](guard/spec.md) | GUARD | The shell command guard in attached sessions |
| [`session/`](session/spec.md) | SESSION | Session identity, attach, liveness, stale checks |
| [`coord/`](coord/spec.md) | COORD | Status and pause requests, checkpoints, messages, delivery |
| [`answers/`](answers/spec.md) | ANSWERS | Prompts, answer modes, rules, the judge, "needs you" marks |
| [`recovery/`](recovery/spec.md) | RECOVERY | Rerun, resume, automatic retries, terminal actions |
| [`agent/`](agent/spec.md) | AGENT | Managed sessions, vendor bindings, MCP tools, transcripts |
| [`install/`](install/spec.md) | INSTALL | Install and uninstall: service, hooks, plugins, skills |
| [`board/`](board/spec.md) | BOARD | Local API, tokens and principals, sign-in, board UI |
| [`operator/`](operator/spec.md) | OPERATOR | Scheduler rules, the operator model, board settings |

`docs/agent-integration-spec.md` stays as the design record. Specs cite its sections.

## Rules

- A requirement ID (`PREFIX-NAME`) is permanent. Do not reuse a retired ID.
- Each requirement has **Verification:** `test` or `manual`. A `manual` requirement has its procedure in the spec and no test file.
- A change to specified behavior needs a plan that names the requirements it adds, changes or removes.
- Each spec ends with **Findings**: places where the code, the docs and the tests disagree, or test gaps. Findings are not fixed by extraction.

## Tests

All tests stay in `tests/` and use `unittest`. Each test method has a `# Traces: PREFIX-NAME, ...` comment that names the requirements it verifies.

```sh
python -m unittest discover -s . -p 'test_*.py' -t .
python -m unittest tests.recovery_acceptance   # not matched by the pattern above
```

### Known failures on Windows (2026-12-01)

These 9 tests also fail on a clean `HEAD` (`71cf114`). They are not caused by the specs work.

| Test | Cause |
|---|---|
| `test_peer` (2 tests) | `socket.AF_UNIX` does not exist on Windows |
| `test_gaia.test_legacy_display_log_queue_and_error` | `os.O_NOFOLLOW` does not exist on Windows |
| `test_opencode.AcpTests.test_handshake_supplies_the_scoped_mcp_server_and_keeps_the_token_out_of_argv` | The test expects `/` paths, and Windows gives `\` |
| `test_opencode.InstallTests.test_install_writes_one_directory_and_no_opencode_config` | The same path separator problem |
| `test_opencode.PluginTests.test_an_attached_conversation_is_guarded_brokered_and_ended` | One extra queued item on Windows (not analyzed) |
| `test_contract.PrincipalTests.test_host_tokens_survive_restarts_rotate_on_request_and_refuse_loose_files` | The test expects POSIX file mode `0600` (got `0666`) |
| `test_windows.test_board_and_orphaned_work_survive_daemon_restart` (fail and error) | Timeout, then the log file is still open at cleanup |

During the run, the daemon `monitor` thread also crashed on `socket.AF_UNIX`. See `session/spec.md`, Findings 1.

## Test gaps

`test` requirements with no test yet:

- `INSTALL-HOOKS-BACKUP`
- `INSTALL-HOOK-OWNERSHIP`
