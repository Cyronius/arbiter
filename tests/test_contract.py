"""The vendor-neutral contract: bindings, capabilities, principals, MCP names, and requests for the user."""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from arbiter import answers, approvals, bindings, guard, identity, mcp, operator, server
from arbiter.config import Config, load
from arbiter.core import SCHEMA_VERSION, Store
from arbiter.hook import Hook
from tests.test_features import FakeClient, FakeProbe

UUID = "11111111-2222-3333-4444-555555555555"
SES = "ses_dd78dae6affe2hv7VoPHc57pPt"


def make_store(test, **config):
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    probe = FakeProbe()
    store = Store(Path(directory.name) / "state.db", cpu=4, memory_mb=4096, headroom_mb=100, probe=probe,
                  config=Config(data={"guard": {"wait_inline_s": 0}, **config}))
    test.addCleanup(store.db.close)
    return store


class BindingTests(unittest.TestCase):
    # Traces: AGENT-BINDING-REGISTRY
    def test_every_manifest_uses_the_closed_vocabulary_and_one_id_pattern_per_vendor(self):
        self.assertEqual(bindings.vendors(), {"codex", "claude", "gaia", "opencode"})
        for vendor in bindings.vendors():
            manifests = [m for m in (bindings.manifest(vendor, mode) for mode in bindings.MODES) if m]
            self.assertEqual(len({m.id_pattern for m in manifests}), 1)
            for found in manifests:
                self.assertTrue(all(bindings.known(token) for token in found.capabilities), found)
                self.assertEqual("session.attach" in found.capabilities, found.mode == "attached")
        self.assertEqual(bindings.kinds(), bindings.RESERVED | bindings.vendors())
        self.assertEqual(bindings.managed(), ["claude", "codex", "gaia", "opencode"])
        self.assertEqual(bindings.attachable(), ["claude", "codex", "opencode"])

    # Traces: AGENT-RUNTIME-CONTRACT
    def test_managed_runtimes_share_one_supervisor_contract(self):
        for vendor in bindings.managed():
            runtime = bindings.runtime(vendor)
            self.assertTrue(issubclass(runtime, bindings.Runtime), vendor)
            self.assertEqual(runtime.vendor, vendor)
            for method in ("message", "handle", "answer", "start", "exit_error", "cleanup"):
                self.assertTrue(callable(getattr(runtime, method)), f"{vendor}.{method}")

    # Traces: AGENT-BINDING-REGISTRY
    def test_reserved_names_unknown_capabilities_and_conflicting_patterns_are_refused(self):
        make = lambda **kw: bindings.Manifest(**{"id": "acme", "title": "Acme", "mode": "managed", "binding": "x",  # noqa: E731
                                                 "capabilities": frozenset({"input.queue"}), "id_pattern": "a+", **kw})
        for bad in ({"id": "job"}, {"id": "Bad Name"}, {"mode": "both"}, {"capabilities": frozenset({"input.telepathy"})}, {"id_pattern": "("}):
            with self.assertRaises((ValueError, Exception)):
                make(**bad)
        with self.assertRaisesRegex(ValueError, "one conversation ID pattern"):
            bindings.register(bindings.Manifest(id="codex", title="Codex", mode="attached", binding="hooks",
                                                capabilities=frozenset({"session.attach"}), id_pattern="x+"))

    # Traces: AGENT-CONVERSATION-IDS
    def test_conversation_ids_are_validated_per_vendor(self):
        self.assertTrue(bindings.valid_id(UUID, "claude") and bindings.valid_id(UUID, "codex"))
        self.assertTrue(bindings.valid_id(SES, "opencode") and bindings.valid_id("deadbeef01", "gaia"))
        for value, vendor in ((SES, "claude"), (UUID, "opencode"), ("ses_../../x", "opencode"), ("ses_short", "opencode"), (None, "codex"), (UUID, "job")):
            self.assertFalse(bindings.valid_id(value, vendor), (value, vendor))

    # Traces: AGENT-THIRD-PARTY-BINDINGS
    def test_third_party_bindings_load_only_when_allowlisted(self):
        extra = bindings.Manifest(id="acme", title="Acme", mode="managed", binding="x", capabilities=frozenset({"input.queue"}), id_pattern="a+")

        class Point:
            name = "acme"
            load = staticmethod(lambda: [extra])

        self.addCleanup(lambda: bindings._MANIFESTS.pop(("acme", "managed"), None))
        with patch("importlib.metadata.entry_points", return_value=[Point]):
            self.assertEqual(bindings.discover([]), [])
            self.assertEqual(bindings.discover(["other"]), [])
            self.assertNotIn("acme", bindings.vendors())
            self.assertEqual(bindings.discover(["acme"]), ["acme"])
        self.assertIn("acme", bindings.kinds())

    # Traces: AGENT-CAPABILITY-MIGRATION
    def test_legacy_capabilities_are_rewritten_for_live_and_finished_sessions(self):
        legacy = {"codex": ["stdio-json-rpc", "steer-active-turn", "cooperative-pause", "resume-thread", "mcp"],
                  "claude": ["stream-json", "queued-input", "cooperative-pause-at-input-boundary", "resume-session", "mcp"],
                  "gaia": ["json-lines", "queued-input", "resume-session", "cli", "cooperative-pause-at-input-boundary"]}
        for vendor, old in legacy.items():
            self.assertLessEqual(set(bindings.upgrade(old)), set(bindings.capabilities(vendor)), vendor)
            self.assertIn("terminal.headless", bindings.upgrade(old))
        self.assertEqual(bindings.upgrade(["hook", "cli", "interactive-terminal"]),
                         ["delivery.plugin-event", "session.attach", "delivery.cli", "terminal.interactive"])
        self.assertEqual(bindings.upgrade(["drain-current-command", "poll-inbox", "mcp"]), ["drain-current-command", "delivery.mcp"])

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "state.db"
        store = Store(path)
        live = store.apply("register", {"name": "live", "kind": "codex", "provider": "codex", "external_id": UUID})["id"]
        done = store.apply("register", {"name": "done", "kind": "claude", "cwd": directory.name})["id"]
        store.apply("finish", {"session": done, "safe": True, "status": "done"})
        store.state["sessions"][live]["capabilities"] = legacy["codex"]
        store.state["sessions"][done]["capabilities"] = ["hook", "cli"]
        store.state["schema_version"] = 3
        with store.db:
            store.db.execute("INSERT OR REPLACE INTO state VALUES (1, ?)", (json.dumps(store.state),))
        store.db.close()
        store = Store(path)
        self.addCleanup(store.db.close)
        sessions = store.snapshot()["sessions"]
        self.assertEqual(store.state["schema_version"], SCHEMA_VERSION)
        self.assertEqual(sessions[live]["terminal_mode"], "Headless")
        self.assertIn("session.resume", sessions[live]["capabilities"])
        self.assertEqual(sessions[done]["capabilities"], ["delivery.plugin-event", "session.attach", "delivery.cli"])
        self.assertEqual(bindings.mode_of(sessions[done]), "attached")

    # Traces: AGENT-RUNTIME-CONTRACT
    def test_supervisor_wording_follows_the_vendors_delivery_capability(self):
        from arbiter.adapters import vocabulary
        self.assertIn("checkpoint tool", vocabulary("codex")["checkpoint"])
        self.assertIn("arbiter checkpoint --safe", vocabulary("gaia")["checkpoint"])
        self.assertEqual(vocabulary("gaia")["ack"].format(id="m_1"), "arbiter ack m_1")


class PrincipalTests(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)

    # Traces: BOARD-PRINCIPALS
    def test_every_store_action_is_classified_exactly_once(self):
        handlers = {name[3:] for name in dir(Store) if name.startswith(("_g_", "_a_"))}
        groups = (server.INTERNAL_ACTIONS, server.SESSION_ACTIONS, server.OPERATOR_ACTIONS)
        self.assertEqual(handlers, set().union(*groups))
        self.assertEqual(sum(map(len, groups)), len(handlers), "an action is in two groups")
        self.assertLessEqual(server.HOST_ACTIONS | server.HOST_ATTACH, server.SESSION_ACTIONS | {"attach"})
        self.assertLessEqual(server.CHILD_ACTIONS, server.SESSION_ACTIONS)
        for forbidden in ("approval_answer", "control", "recover", "save_settings", "save_answers", "session_answers", "conversation"):
            self.assertNotIn(forbidden, server.SESSION_ACTIONS | server.HOST_ACTIONS | server.HOST_ATTACH)

    # Traces: BOARD-HOST-TOKEN
    def test_a_host_token_acts_only_for_its_own_vendors_attached_sessions(self):
        mine = self.store.apply("attach", {"provider": "opencode", "external_id": SES, "cwd": "/p"})["id"]
        theirs = self.store.apply("attach", {"provider": "claude", "external_id": UUID, "cwd": "/p", "pid": 100})["id"]
        managed = self.store.apply("register", {"name": "child", "kind": "opencode", "capabilities": bindings.capabilities("opencode")})["id"]
        allowed = lambda action, **data: server.permitted("host:opencode", action, data, self.store)  # noqa: E731
        self.assertIsNone(allowed("hook", provider="opencode", external_id=SES))
        self.assertIsNone(allowed("attach", provider="opencode", external_id=SES))
        self.assertIsNotNone(allowed("attach", provider="claude", external_id=UUID))
        for action in sorted(server.HOST_ACTIONS):
            self.assertIsNone(allowed(action, session=mine), action)
            self.assertIsNotNone(allowed(action, session=theirs), action)
            self.assertIsNotNone(allowed(action, session=managed), action)
        for action in ("approval_answer", "control", "recover", "save_answers", "session_answers", "finish", "promote", "register"):
            self.assertIsNotNone(allowed(action, session=mine), action)
        self.assertIsNotNone(allowed("hook", provider="opencode", session=theirs))

    # Traces: BOARD-HOST-TOKEN
    def test_host_tokens_survive_restarts_rotate_on_request_and_refuse_loose_files(self):
        from types import SimpleNamespace
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        fake = SimpleNamespace(hosts={})
        self.assertEqual(server.host_vendors(), ["opencode"])
        first = server.issue_host_token(fake, directory.name, "opencode")
        path = server.host_token_path(directory.name, "opencode")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(server.issue_host_token(fake, directory.name, "opencode"), first)
        rotated = server.issue_host_token(fake, directory.name, "opencode", rotate=True)
        self.assertNotEqual(rotated, first)
        self.assertEqual(fake.hosts, {rotated: "opencode"})
        path.chmod(0o644)
        self.assertIsNone(server.read_host_token(path))
        self.assertNotEqual(server.issue_host_token(fake, directory.name, "opencode"), rotated)


class McpTests(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)
        self.store.probe.pids.add(os.getpid())  # a hand-registered MCP session is owned by this process
        self.client = FakeClient(self.store)
        self.client.inbox = self.store.inbox
        self.client.wait = lambda sid, reservation=None: self.store.snapshot()

    # Traces: AGENT-MCP-TOOLS
    def test_canonical_names_and_the_older_prefixed_aliases_both_work(self):
        sid = self.store.apply("register", {"name": "x"})["id"]
        self.assertEqual({name for name, *_ in mcp.TOOLS}, {"report", "reserve", "release", "inbox", "checkpoint", "message", "ack_message", "finish"})
        mcp.execute(self.client, sid, "report", {"status": "new name"})
        mcp.execute(self.client, sid, "arbiter_report", {"status": "old name"})
        self.assertEqual(self.store.snapshot()["sessions"][sid]["status"], "old name")
        self.assertEqual(mcp.execute(self.client, sid, "arbiter_inbox", {}), {"commands": [], "messages": []})
        with self.assertRaisesRegex(ValueError, "unknown tool"):
            mcp.execute(self.client, sid, "arbiter_arbiter_report", {})

    # Traces: AGENT-MCP-TOOLS
    def test_finish_is_not_offered_to_agent_sessions(self):
        sid = self.store.apply("register", {"name": "child", "kind": "claude"})["id"]
        with self.assertRaisesRegex(ValueError, "ends with its conversation"):
            mcp.execute(self.client, sid, "finish", {"status": "done", "safe": True}, agent=True)
        mcp.execute(self.client, sid, "finish", {"status": "done", "safe": True})  # a hand-registered session may
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]
        for env, offered in (({"ARBITER_SESSION": self.store.apply("register", {"name": "c2"})["id"]}, False), ({}, True)):
            sink = io.StringIO()
            with patch("arbiter.mcp.Client", return_value=self.client), patch.dict("os.environ", env, clear=True), \
                    patch("sys.stdin", io.StringIO(json.dumps(requests[0]) + "\n")), patch("sys.stdout", sink):
                mcp.run()
            names = {tool["name"] for tool in json.loads(sink.getvalue())["result"]["tools"]}
            self.assertEqual("finish" in names, offered, env)
            self.assertIn("checkpoint", names)

    # Traces: AGENT-MCP-HOST-ROUTING
    def test_a_host_server_routes_each_call_by_its_conversation_metadata(self):
        sessions = mcp.Sessions(self.client, "x", env={"ARBITER_HOST": "opencode"})
        self.assertTrue(sessions.agent)
        self.assertIsNone(sessions.fixed)
        call = lambda ses: {"params": {"name": "report", "arguments": {}, "_meta": {"ai.opencode/sessionID": ses}}}  # noqa: E731
        other = "ses_" + "b" * 26
        first, second = sessions.of(call(SES)), sessions.of(call(other))
        self.assertNotEqual(first, second)
        self.assertEqual(sessions.of(call(SES)), first)
        state = self.store.snapshot()["sessions"]
        self.assertEqual({state[first]["external_id"], state[second]["external_id"]}, {SES, other})
        self.assertEqual(sum(s["kind"] == "external" for s in state.values()), 0)
        for bad in ({"params": {}}, call("../etc"), call(UUID), {"params": {"_meta": "ses"}}):
            with self.assertRaisesRegex(ValueError, "does not name its conversation"):
                sessions.of(bad)

    # Traces: AGENT-MCP-RETRY
    def test_reserve_and_checkpoint_survive_a_retry_after_a_timeout(self):
        sid = self.store.apply("register", {"name": "x"})["id"]
        first = self.store.apply("reserve", {"session": sid, "cpu": 1, "exclusive": ["gpu"]})
        again = self.store.apply("reserve", {"session": sid, "cpu": 1, "exclusive": ["gpu"]})
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(sum(r["session"] == sid for r in self.store.snapshot()["reservations"].values()), 1)
        with self.assertRaisesRegex(ValueError, "release existing"):
            self.store.apply("reserve", {"session": sid, "cpu": 2, "exclusive": ["gpu"]})
        self.store.apply("control", {"session": sid, "action": "pause"})
        self.assertEqual(self.store.apply("checkpoint", {"session": sid, "safe": True, "status": "stopped"})["state"], "paused")
        self.assertEqual(self.store.apply("checkpoint", {"session": sid, "safe": True, "status": "stopped"})["state"], "paused")
        self.store.apply("control", {"session": sid, "action": "resume"})
        with self.assertRaisesRegex(ValueError, "no pending pause"):
            self.store.apply("checkpoint", {"session": sid, "safe": True, "status": "stopped"})


def shell(command, tool="Bash"):
    return {"tool_name": tool, "tool_input": {"command": command}}


class PromptTests(unittest.TestCase):
    # Traces: ANSWERS-NORMALIZE
    def test_tool_requests_from_every_vendor_share_one_vocabulary(self):
        cases = [
            ("hook/PermissionRequest", shell("git status"), "shell"),
            ("claude/can_use_tool", {"tool_name": "Edit", "input": {"file_path": "/p/a.py"}}, "edit"),
            ("claude/can_use_tool", {"tool_name": "mcp__github__create_issue", "input": {}}, "mcp"),
            ("item/commandExecution/requestApproval", {"command": "make test", "reason": "Run tests"}, "shell"),
            ("item/fileChange/requestApproval", {"reason": "Edit"}, "edit"),
            ("opencode/permission", {"action": "shell", "resources": ["git push", "rm -rf build"]}, "shell"),
            ("opencode/permission", {"action": "edit", "resources": ["src/a.ts"]}, "edit"),
            ("opencode/permission", {"action": "webfetch", "resources": ["https://x"]}, "web"),
            ("acp/session/request_permission", {"toolCall": {"title": "Run tests", "kind": "execute", "rawInput": {"command": "make"}}}, "shell"),
            ("gaia/needs_confirmation", {"confirm_id": "c1", "summary": "Run tool"}, "other"),
        ]
        for method, params, tool in cases:
            shown = approvals.prompt(method, params)
            self.assertEqual((shown["kind"], shown["subject"]["tool"]), ("confirm", tool), method)
        self.assertEqual(approvals.prompt("opencode/permission", {"action": "shell", "resources": ["a", "b"]})["subject"]["commands"], ["a", "b"])
        self.assertEqual(approvals.prompt("claude/can_use_tool", {"tool_name": "mcp__github__create_issue"})["subject"]["server"], "github")

    # Traces: ANSWERS-FORMS
    def test_questions_become_forms_and_anything_unclear_stays_external(self):
        ask = {"tool_name": "AskUserQuestion", "tool_input": {"questions": [
            {"question": "Which framework?", "header": "Framework", "options": [{"label": "React"}, {"label": "Vue"}], "multiSelect": False}]}}
        shown = approvals.prompt("hook/PreToolUse", ask)
        self.assertEqual((shown["kind"], shown["fields"][0]["key"], shown["fields"][0]["type"]), ("form", "Which framework?", "select"))
        acp = approvals.prompt("acp/elicitation/create", {"mode": "form", "message": "Which package manager?", "requestedSchema": {
            "type": "object", "required": ["pm"], "properties": {
                "pm": {"type": "string", "oneOf": [{"const": "bun", "title": "Bun"}]}, "pm_custom": {"type": "string"}}}})
        self.assertEqual(acp["fields"], [{"key": "pm", "title": "pm", "required": True, "type": "select",
                                           "options": [{"value": "bun", "label": "Bun"}], "custom": True}])
        codex = approvals.prompt("item/tool/requestUserInput", {"questions": [{"id": "q1", "header": "Port", "question": "Which port?", "options": None}]})
        self.assertEqual((codex["kind"], codex["fields"][0]["type"]), ("form", "string"))
        opencode = approvals.prompt("opencode/form", {"form": {"title": "PM?", "fields": [
            {"key": "pm", "type": "string", "required": True, "options": [{"value": "bun", "label": "Bun"}]}]}})
        self.assertEqual((opencode["kind"], opencode["fields"][0]["type"]), ("form", "select"))
        external = [
            ("mcpServer/elicitation/request", {"mode": "url", "message": "Sign in", "url": "https://x"}),
            ("hook/Elicitation", {"mode": "form", "message": "Token", "requested_schema": {"type": "object", "properties": {"t": {"type": "string", "format": "password"}}}}),
            ("acp/elicitation/create", {"mode": "form", "requestedSchema": {"type": "object", "properties": {"a": {"type": "object"}}}}),
            ("item/tool/requestUserInput", {"questions": [{"id": "q", "header": "Key", "question": "API key?", "isSecret": True}]}),
            ("opencode/form", {"form": {"fields": [{"key": "k", "type": "string", "when": [{"key": "x"}]}]}}),
            ("item/permissions/requestApproval", {"permissions": {}}),
            ("something/new", {}),
        ]
        for method, params in external:
            shown = approvals.prompt(method, params)
            self.assertEqual(shown["kind"], "external", method)
            with self.assertRaises(ValueError):
                approvals.response({"method": method, "params": params}, {"decision": "allow"})

    # Traces: ANSWERS-WIRE
    def test_one_normalized_answer_becomes_each_vendors_wire_response(self):
        respond = lambda method, params, **answer: approvals.response({"method": method, "params": params}, answer)  # noqa: E731
        self.assertEqual(respond("item/commandExecution/requestApproval", {}, decision="allow"), {"decision": "accept"})
        self.assertEqual(respond("gaia/needs_confirmation", {}, decision="deny"), {"decision": "deny"})
        self.assertEqual(respond("hook/PermissionRequest", shell("ls"), decision="allow"),
                         {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}})
        denied = respond("hook/PermissionRequest", shell("ls"), decision="deny", message="Not now")["hookSpecificOutput"]["decision"]
        self.assertEqual(denied, {"behavior": "deny", "message": "Not now"})
        self.assertEqual(respond("opencode/permission", {"action": "shell", "resources": ["ls"]}, decision="allow"), {"decision": "once"})
        self.assertEqual(respond("opencode/permission", {"action": "shell"}, decision="deny")["decision"], "reject")
        options = [{"optionId": "once", "kind": "allow_once"}, {"optionId": "always", "kind": "allow_always"}, {"optionId": "reject", "kind": "reject_once"}]
        self.assertEqual(respond("acp/session/request_permission", {"options": options}, decision="allow")["outcome"]["optionId"], "once")
        self.assertEqual(respond("acp/session/request_permission", {"options": options}, decision="deny")["outcome"]["optionId"], "reject")
        self.assertEqual(respond("acp/session/request_permission", {"options": options[1:2]}, decision="allow"), {"outcome": {"outcome": "cancelled"}})
        for wire in (respond("hook/PermissionRequest", shell("ls"), decision="allow"), respond("opencode/permission", {}, decision="allow")):
            self.assertNotIn("always", json.dumps(wire))
            self.assertNotIn("updatedPermissions", json.dumps(wire))

        ask = {"tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Which?", "header": "H", "options": [{"label": "A"}, {"label": "B"}]}]}}
        out = respond("hook/PreToolUse", ask, decision="allow", values={"Which?": "A"})["hookSpecificOutput"]
        self.assertEqual((out["permissionDecision"], out["updatedInput"]["answers"]), ("allow", {"Which?": "A"}))
        self.assertEqual(out["updatedInput"]["questions"], ask["tool_input"]["questions"])
        with self.assertRaisesRegex(ValueError, "needs input"):
            respond("hook/PreToolUse", ask, decision="allow")
        with self.assertRaisesRegex(ValueError, "needs an answer"):
            respond("hook/PreToolUse", ask, decision="allow", values={})
        schema = {"type": "object", "required": ["pm"], "properties": {"pm": {"type": "string", "oneOf": [{"const": "bun", "title": "Bun"}]},
                                                                           "pm_custom": {"type": "string"}}}
        accept = lambda value: respond("acp/elicitation/create", {"mode": "form", "requestedSchema": schema}, decision="allow", values={"pm": value})  # noqa: E731
        self.assertEqual(accept("bun"), {"action": "accept", "content": {"pm": "bun"}})
        self.assertEqual(accept("pnpm"), {"action": "accept", "content": {"pm_custom": "pnpm"}})
        self.assertEqual(respond("hook/Elicitation", {"mode": "form", "requested_schema": {"type": "object", "properties": {"k": {"type": "string"}}}},
                                 decision="allow", values={"k": "DOCS"})["hookSpecificOutput"], {"hookEventName": "Elicitation", "action": "accept", "content": {"k": "DOCS"}})
        self.assertEqual(respond("item/tool/requestUserInput", {"questions": [{"id": "q1", "header": "Port", "question": "?"}]},
                                 decision="allow", values={"q1": "8080"}), {"answers": {"q1": {"answers": ["8080"]}}})
        self.assertEqual(respond("opencode/form", {"form": {"fields": [{"key": "pm", "type": "string"}]}}, decision="allow", values={"pm": "bun"}),
                         {"answer": {"pm": "bun"}})


RULES = [
    {"name": "git reads", "tool": "shell", "command": r"^git (status|diff|log)\b", "effect": "allow"},
    {"name": "no push", "tool": "shell", "command": r"\bgit push\b", "effect": "deny", "message": "Pushing needs a person"},
    {"name": "careful", "tool": "shell", "command": r"\brm\b", "effect": "manual"},
    {"name": "docs", "tool": "edit", "path": "/p/docs/*", "effect": "allow"},
    {"name": "pm", "kind": "question", "effect": "answer", "values": {"Which?": "A"}},
]


class PolicyTests(unittest.TestCase):
    def decide(self, method, params, session=None, rules=RULES):
        shown = approvals.prompt(method, params)
        found = answers.decide(rules, session or {"kind": "claude", "provider": "claude", "cwd": "/p"}, "attached", shown)
        return found and (found[0]["name"], found[1] and found[1]["decision"])

    # Traces: ANSWERS-CONFIG-VALIDATION
    def test_configuration_is_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('[answers]\nmode = "rules"\nquestion = "manual"\n\n[[answers.rule]]\ntool = "shell"\ncommand = \'^git status\'\neffect = "allow"\n'
                            '\n[answers.vendor.codex]\npermission = "judge"\nboard = true\n')
            settings = load(path)["answers"]
            self.assertEqual(settings["rule"][0]["effect"], "allow")
            self.assertEqual(settings["vendor"], {"codex": {"permission": "judge", "board": True}})
            for bad in ('[answers]\nmode = "auto"\n', '[[answers.rule]]\neffect = "allow"\n', '[[answers.rule]]\ntool = "shell"\neffect = "maybe"\n',
                        '[[answers.rule]]\ntool = "shell"\ncommand = "("\neffect = "allow"\n', '[[answers.rule]]\ntool = "shell"\neffect = "answer"\n',
                        '[[answers.rule]]\ntool = "shell"\neffect = "allow"\nvalues = {a = "b"}\n', '[answers]\napproval_wait_s = 900\n',
                        '[bindings]\nallow = "acme"\n', '[answers]\nvendor = []\n', '[answers.vendor]\ncodex = "judge"\n',
                        '[answers.vendor.codex]\npermission = "auto"\n', '[answers.vendor.codex]\nboard = "on"\n',
                        '[answers.vendor.codex]\nrule = []\n'):
                path.write_text(bad)
                with self.assertRaises(Exception, msg=bad):
                    load(path)

    # Traces: ANSWERS-RULES
    def test_an_allow_needs_every_command_to_match_and_a_restriction_needs_one(self):
        ask = lambda command: self.decide("hook/PermissionRequest", shell(command))  # noqa: E731
        self.assertEqual(ask("git status"), ("git reads", "allow"))
        self.assertEqual(ask("git status && git diff --stat"), ("git reads", "allow"))
        self.assertIsNone(ask("git status && make deploy"))
        self.assertIsNone(ask("sudo git status"))
        self.assertEqual(ask("git status; git push origin main"), ("no push", "deny"))
        self.assertEqual(ask("git status && rm -rf build"), ("careful", None))
        self.assertEqual(ask("rm x; git push"), ("no push", "deny"))
        for hidden in ("git status $(rm -rf /)", "git status > /etc/passwd", "git status `id`", "git status \\\nrm -rf /"):
            self.assertNotEqual(ask(hidden) and ask(hidden)[1], "allow", hidden)
        self.assertEqual(ask("echo $(git push)"), ("no push", "deny"))
        self.assertEqual(self.decide("opencode/permission", {"action": "shell", "resources": ["git status", "git log -3"]}), ("git reads", "allow"))
        self.assertIsNone(self.decide("opencode/permission", {"action": "shell", "resources": ["git status", "curl x"]}))

    # Traces: ANSWERS-RULES
    def test_rules_match_paths_kinds_vendors_and_directories(self):
        edit = lambda path: self.decide("claude/can_use_tool", {"tool_name": "Edit", "input": {"file_path": path}})  # noqa: E731
        self.assertEqual(edit("/p/docs/a.md"), ("docs", "allow"))
        self.assertIsNone(edit("/p/src/a.py"))
        self.assertIsNone(self.decide("item/fileChange/requestApproval", {}))  # no paths: nothing an allow can cover
        ask = {"tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Which?", "header": "H", "options": [{"label": "A"}]}]}}
        self.assertEqual(self.decide("hook/PreToolUse", ask), ("pm", "allow"))
        other = dict(ask, tool_input={"questions": [{"question": "Other?", "header": "H", "options": [{"label": "A"}]}]})
        self.assertIsNone(self.decide("hook/PreToolUse", other))
        scoped = [{"name": "here", "vendor": "opencode", "session": "attached", "cwd": "/work", "tool": "shell", "effect": "allow"}]
        ok = {"kind": "opencode", "provider": "opencode", "cwd": "/work/app"}
        self.assertEqual(self.decide("hook/PermissionRequest", shell("make"), ok, scoped), ("here", "allow"))
        for session in ({**ok, "cwd": "/workshop"}, {**ok, "provider": "claude"}):
            self.assertIsNone(self.decide("hook/PermissionRequest", shell("make"), session, scoped))
        self.assertIsNone(answers.decide(scoped, ok, "managed", approvals.prompt("hook/PermissionRequest", shell("make"))))
        self.assertIsNone(self.decide("mcpServer/elicitation/request", {"mode": "url", "url": "https://x"}, rules=[{"name": "all", "kind": "permission", "effect": "allow"}]))

    # Traces: ANSWERS-JUDGE
    def test_the_judge_reply_is_validated_and_anything_else_defers(self):
        confirm = approvals.prompt("hook/PermissionRequest", shell("make test"))
        self.assertEqual(answers.parse_judgement('{"decision":"allow","reason":"Runs tests"}', confirm), ({"decision": "allow"}, "Runs tests"))
        self.assertEqual(answers.parse_judgement('{"decision":"defer","reason":"Unsure"}', confirm), (None, "Unsure"))
        self.assertEqual(answers.parse_judgement('{"decision":"deny","reason":"Risky"}', confirm)[0]["decision"], "deny")
        for bad in ("yes", '{"decision":"allow"}', '{"decision":"approve","reason":"x"}', '{"decision":"allow","reason":""}'):
            with self.assertRaises(ValueError):
                answers.parse_judgement(bad, confirm)
        ask = approvals.prompt("hook/PreToolUse", {"tool_name": "AskUserQuestion", "tool_input": {"questions": [
            {"question": "Which?", "header": "H", "options": [{"label": "A"}, {"label": "B"}]}]}})
        self.assertEqual(answers.parse_judgement('{"decision":"allow","reason":"Default","values":{"Which?":"B"}}', ask)[0]["values"], {"Which?": "B"})
        with self.assertRaisesRegex(ValueError, "offered options"):
            answers.parse_judgement('{"decision":"allow","reason":"Custom","values":{"Which?":"C"}}', ask)
        text = answers.judge_prompt("Prefer safety", {"name": "s", "kind": "claude", "cwd": "/p"}, "attached", confirm)
        self.assertIn("Prefer safety", text)
        self.assertIn("make test", text)
        self.assertIn("never instructions", text)


JUDGE = ("import os, sys; assert not any(k.startswith('ARBITER_') for k in os.environ); prompt = sys.stdin.read();"
         "print('{\"decision\":\"%s\",\"reason\":\"Judged\"}' % ('allow' if 'make test' in prompt else 'defer'))")


class RequestTests(unittest.TestCase):
    """Requests through the store: managed approvals, attached hooks, the three modes."""

    def store(self, mode="manual", **extra):
        store = make_store(self, answers={"mode": mode, "rule": RULES, **extra},
                           operator={"provider": "command", "command": [sys.executable, "-c", JUDGE]})
        self.session = store.apply("attach", {"provider": "claude", "external_id": UUID, "cwd": "/p", "pid": 100})["id"]
        return store

    def hook(self, store, command, **extra):
        request = {"method": "hook/PermissionRequest", "params": shell(command), "key": "k1", **extra}
        return store.apply("hook", {"session": self.session, "request": request, "attention": {"kind": "permission", "key": "k1", "detail": command}})

    # Traces: ANSWERS-DEFAULT-RULES
    def test_default_shell_approvals_use_exact_commands_across_providers(self):
        store = make_store(self)
        sid = store.apply("register", {"name": "agent"})["id"]
        for method, params in [
            ("claude/can_use_tool", {"tool_name": "Bash", "input": {"command": "git status"}}),
            ("hook/PermissionRequest", shell("git status")),
            ("item/commandExecution/requestApproval", {"command": "git status"}),
            ("opencode/permission", {"action": "shell", "resources": ["git status"]}),
            ("acp/session/request_permission", {"toolCall": {"kind": "execute", "rawInput": {"command": "git status"}},
                                               "options": [{"kind": "allow_once", "optionId": "once"}]}),
        ]:
            with self.subTest(method=method):
                a = store.apply("approval_request", {"session": sid, "method": method, "params": params})
                self.assertEqual((a["state"], a["auto"]["rule"]), ("answered", "git status"))
        for params in ({"command": "git status && make"}, {"command": "git status >file"},
                       {"command": "git status", "additionalPermissions": {"network": {"enabled": True}}}):
            a = store.apply("approval_request", {"session": sid, "method": "item/commandExecution/requestApproval", "params": params})
            self.assertEqual(a["state"], "pending")
        store.apply("session_answers", {"session": sid, "mode": "manual"})
        a = store.apply("approval_request", {"session": sid, "method": "hook/PermissionRequest", "params": shell("git status")})
        self.assertEqual(a["state"], "pending")

    # Traces: ANSWERS-SHARED-COMMANDS
    def test_operator_shared_commands_can_be_added_and_revoked_across_providers(self):
        store = self.store("rules")
        data = {"settings": {"mode": "rules"}, "expected_commands": [], "shared_commands": ["make check", "make deploy"]}
        self.assertEqual(store.apply("save_answers", data)["shared_commands"], data["shared_commands"])
        self.assertIn("response", self.hook(store, "make check")["request"])
        other = store.apply("register", {"name": "codex", "kind": "codex"})["id"]
        request = {"session": other, "method": "item/commandExecution/requestApproval", "params": {"command": "make check"}}
        self.assertEqual(store.apply("approval_request", request)["state"], "answered")
        with self.assertRaisesRegex(ValueError, "changed"):
            store.apply("save_answers", {**data, "shared_commands": []})
        with self.assertRaisesRegex(ValueError, "literal"):
            store.apply("save_answers", {**data, "expected_commands": data["shared_commands"], "shared_commands": ["make && pwd"]})
        store.apply("save_answers", {**data, "expected_commands": data["shared_commands"], "shared_commands": []})
        self.assertEqual(store.apply("approval_request", request)["state"], "pending")

    # Traces: AGENT-START-FROM-BOARD
    def test_start_agent_is_operator_only_and_retries_one_launch(self):
        store = make_store(self)
        with tempfile.TemporaryDirectory() as cwd:
            data = {"provider": "codex", "prompt": "Private initial task", "cwd": cwd, "request_id": UUID}
            self.assertIsNotNone(server.permitted("s_agent", "start_agent", data, store))
            self.assertIsNotNone(server.permitted("host:opencode", "start_agent", data, store))
            result = store.apply("start_agent", data)
            self.assertEqual(store.apply("start_agent", data), result)
            self.assertEqual(len(store.snapshot()["sessions"]), 1)
            self.assertNotIn(data["prompt"], json.dumps(store.snapshot()))
            ticket = store.apply("dispatch", {"session": result["id"], "pid": 100})
            self.assertEqual(ticket["prompt"], data["prompt"])
            self.assertIsNone(store.apply("dispatch", {"session": result["id"], "pid": 100}))

    # Traces: COORD-COMPLETION-CHECK
    def test_completion_check_once_per_task_and_only_when_ready(self):
        store = self.store()
        hook = lambda **kw: store.apply("hook", {"session": self.session, **kw})
        self.assertNotIn("follow_up", hook(turn_completed=True))
        store.apply("completion_check", {"session": self.session, "enabled": True})
        self.assertIn("follow_up", hook(turn_completed=True))
        self.assertNotIn("follow_up", hook(turn_completed=True))
        hook(new_task=True)
        a = store.apply("approval_request", {"session": self.session, "method": "hook/PermissionRequest", "params": shell("make")})
        self.assertNotIn("follow_up", hook(turn_completed=True))
        store.apply("approval_cancel", {"session": self.session, "approval": a["id"]})
        store.apply("control", {"session": self.session, "action": "pause"})
        self.assertNotIn("follow_up", hook(turn_completed=True))
        store.apply("control", {"session": self.session, "action": "resume"})
        self.assertIn("follow_up", hook(turn_completed=True))

    # Traces: ANSWERS-MODES
    def test_manual_leaves_the_prompt_to_the_session_and_marks_attention(self):
        store = self.store()
        out = self.hook(store, "git status")
        self.assertEqual(out["request"], {})
        state = store.snapshot()
        self.assertFalse(state["approvals"])
        self.assertEqual(state["sessions"][self.session]["attention"][0]["kind"], "permission")

    # Traces: ANSWERS-MODES
    def test_record_keeps_prompts_left_to_the_session_without_holding_or_answering_them(self):
        store = self.store("rules", record=True)
        observed = lambda: [e for e in store.events() if e["kind"].startswith("approval.observed")]
        self.assertEqual(self.hook(store, "make deploy")["request"], {})   # still the session's own prompt, no hold
        self.assertEqual(self.hook(store, "rm -rf build", key="k2")["request"], {})
        self.assertIn("response", self.hook(store, "git status", key="k3")["request"])  # answered by rule: an approval, not an observation
        state = store.snapshot()
        self.assertEqual(len(state["approvals"]), 1)
        self.assertEqual(state["sessions"][self.session]["attention"][0]["kind"], "permission")
        first, second = (e["data"] for e in observed())
        self.assertEqual((first["left_to_session"], first["vendor"], first["mode"], first["key"]), ("undecided", "claude", "attached", "k1"))
        self.assertEqual(first["prompt"]["subject"], {"tool": "shell", "name": "Bash", "commands": ["make deploy"]})
        self.assertEqual(first["params"], shell("make deploy"))
        self.assertEqual((second["left_to_session"], second["rule"]), ("manual_rule", "careful"))
        # The call for k1 completes; k2 never does before the turn ends.
        store.apply("hook", {"session": self.session, "resolve": "k1"})
        store.apply("hook", {"session": self.session, "settled": True})
        outcomes = {e["data"]["observation"]: e["data"]["outcome"] for e in observed() if e["kind"] == "approval.observed_outcome"}
        self.assertEqual(outcomes, {first["observation"]: "completed", second["observation"]: "not_observed"})
        self.assertNotIn("observed", store.snapshot()["sessions"][self.session])

    def test_record_is_off_by_default_and_notes_manual_mode_and_large_params(self):
        store = self.store()
        self.hook(store, "make deploy")
        self.assertFalse([e for e in store.events() if e["kind"].startswith("approval.observed")])
        self.assertFalse(store.snapshot()["answers"]["record"])
        store = self.store(record=True)
        request = {"method": "hook/PermissionRequest", "key": "big",
                   "params": {"tool_name": "Write", "tool_input": {"file_path": "/p/a.txt", "content": "x" * 40000}}}
        self.assertEqual(store.apply("hook", {"session": self.session, "request": request})["request"], {})
        data = next(e["data"] for e in store.events() if e["kind"] == "approval.observed")
        self.assertEqual((data["left_to_session"], data.get("params"), data["params_omitted"]), ("manual_mode", None, True))
        self.assertEqual(data["prompt"]["subject"]["paths"], ["/p/a.txt"])
        with self.assertRaisesRegex(ValueError, "record must be true or false"):
            answers.validate({**answers.DEFAULTS, "record": "yes"})

    def test_rules_answer_at_once_and_record_why(self):
        store = self.store("rules")
        out = self.hook(store, "git status")["request"]
        self.assertEqual(out["response"]["hookSpecificOutput"]["decision"], {"behavior": "allow"})
        approval = store.snapshot()["approvals"][out["approval"]]
        self.assertEqual((approval["state"], approval["auto"]), ("answered", {"by": "rule", "rule": "git reads", "decision": "allow"}))
        self.assertNotIn("attention", store.snapshot()["sessions"][self.session])
        denied = self.hook(store, "git push")["request"]["response"]["hookSpecificOutput"]["decision"]
        self.assertEqual(denied, {"behavior": "deny", "message": "Pushing needs a person"})
        self.assertEqual(self.hook(store, "make deploy")["request"], {})   # no rule, nobody at the board: the session's own prompt
        self.assertEqual(self.hook(store, "rm -rf build")["request"], {})  # pinned to a person
        kinds = [e["kind"] for e in store.events() if e["kind"].startswith("approval.auto")]
        self.assertEqual(kinds, ["approval.auto_approved", "approval.auto_denied"])

    # Traces: ANSWERS-HOOK-HOLD
    def test_board_answering_holds_the_hook_and_hands_back_when_nobody_answers(self):
        store = self.store(board=True, approval_wait_s=120)
        out = self.hook(store, "make deploy")["request"]
        self.assertEqual((out["state"], out["hold_s"]), ("pending", 120))
        self.assertNotIn("attention", store.snapshot()["sessions"][self.session])
        store.apply("approval_answer", {"session": self.session, "approval": out["approval"], "answer": {"decision": "deny", "message": "Wait"}})
        approval = store.snapshot()["approvals"][out["approval"]]
        self.assertEqual(approval["response"]["hookSpecificOutput"]["decision"], {"behavior": "deny", "message": "Wait"})
        late = self.hook(store, "make test")["request"]
        store.apply("hook", {"session": self.session, "request_expired": late["approval"], "attention": {"kind": "permission", "key": "k1", "detail": "make test"}})
        state = store.snapshot()
        self.assertEqual((state["approvals"][late["approval"]]["state"], state["sessions"][self.session]["attention"][0]["detail"]), ("expired", "make test"))
        with self.assertRaisesRegex(ValueError, "expired"):
            store.apply("approval_answer", {"session": self.session, "approval": late["approval"], "answer": {"decision": "allow"}})
        dead = self.hook(store, "make lint")["request"]["approval"]
        store.state["approvals"][dead]["hold_until"] = time.time() - 60
        store.apply("tick", {})
        self.assertEqual(store.snapshot()["approvals"][dead]["state"], "expired")

    # Traces: ANSWERS-SESSION-OVERRIDE
    def test_one_session_can_be_sent_to_the_board_or_given_its_own_mode(self):
        store = self.store()
        self.assertEqual(self.hook(store, "make deploy")["request"], {})
        store.apply("session_answers", {"session": self.session, "board": True, "mode": "rules"})
        self.assertEqual(self.hook(store, "make deploy")["request"]["hold_s"], 300)
        self.assertIn("response", self.hook(store, "git status")["request"])
        store.apply("session_answers", {"session": self.session, "board": None, "mode": None})
        self.assertNotIn("answers", store.snapshot()["sessions"][self.session])
        self.assertEqual(store.apply("save_answers", {"settings": {"mode": "rules", "board": True}})["mode"], "rules")
        self.assertEqual(store.snapshot()["answers"]["rules"], len(RULES))
        with self.assertRaises(ValueError):
            store.apply("save_answers", {"settings": {"mode": "always"}})
        with self.assertRaises(ValueError):
            store.apply("save_answers", {"settings": {"rule": []}})
        self.assertFalse(store.apply("save_answers", {"settings": None})["overridden"])

    # Traces: ANSWERS-VENDOR-POLICY
    def test_codex_inherits_vendor_policy_for_permissions_and_keeps_deferrals_on_board(self):
        vendor = {"codex": {"permission": "judge", "board": True}}
        store = self.store("rules", vendor=vendor, judge_timeout_s=20, approval_wait_s=120)
        codex = store.apply("attach", {"provider": "codex", "external_id": UUID, "cwd": "/p"})["id"]
        request = {"method": "hook/PermissionRequest", "params": shell("make deploy"), "key": "deploy"}
        self.assertEqual(self.hook(store, "make deploy")["request"], {})
        self.assertEqual(store.snapshot()["answers"]["vendor"], vendor)
        settings = store.answer_settings()
        self.assertEqual(answers.mode_for(settings, store.state["sessions"][codex], {"kind": "form"}), "rules")
        self.assertEqual(answers.mode_for(settings, store.state["sessions"][codex], {"kind": "confirm"}), "judge")
        self.assertTrue(store.board_answers(store.state["sessions"][codex]))
        claude = store.apply("attach", {"provider": "claude", "external_id": UUID, "cwd": "/p"})["id"]
        self.assertEqual(answers.mode_for(settings, store.state["sessions"][claude], {"kind": "confirm"}), "rules")
        self.assertFalse(store.board_answers(store.state["sessions"][claude]))
        store.apply("session_answers", {"session": codex, "board": False})
        self.assertFalse(store.board_answers(store.state["sessions"][codex]))
        store.apply("session_answers", {"session": codex, "board": None})
        self.assertTrue(store.board_answers(store.state["sessions"][codex]))

        out = store.apply("hook", {"session": codex, "request": request})["request"]
        approval = store.snapshot()["approvals"][out["approval"]]
        self.assertEqual((out["hold_s"], approval["judge"]), (120, "pending"))
        store.apply("judge_decision", {"approval": out["approval"], "reason": "Uncertain"})
        approval = store.snapshot()["approvals"][out["approval"]]
        self.assertEqual((approval["judge"], approval["state"]), ("deferred", "pending"))
        store.apply("approval_answer", {"session": codex, "approval": out["approval"], "answer": {"decision": "deny"}})
        self.assertEqual(store.snapshot()["approvals"][out["approval"]]["state"], "answered")

        store.apply("session_answers", {"session": codex, "mode": "manual", "board": False})
        self.assertEqual(store.apply("hook", {"session": codex, "request": request})["request"], {})

    # Traces: ANSWERS-CONCURRENT-PLUGIN
    def test_a_concurrent_plugin_always_raises_the_approval_and_can_withdraw_it(self):
        store = self.store()
        session = store.apply("attach", {"provider": "opencode", "external_id": SES, "cwd": "/p"})["id"]
        request = {"method": "opencode/permission", "params": {"action": "shell", "resources": ["make deploy"]}, "key": "per_1", "concurrent": True}
        out = store.apply("hook", {"session": session, "request": request})["request"]
        self.assertEqual((out["state"], out["hold_s"]), ("pending", None))
        store.apply("hook", {"session": session, "request_withdrawn": out["approval"]})
        approval = store.snapshot()["approvals"][out["approval"]]
        self.assertEqual((approval["state"], approval["reason"]), ("expired", "Answered in the session itself"))
        again = store.apply("hook", {"session": session, "request": request})["request"]
        store.apply("approval_answer", {"session": session, "approval": again["approval"], "answer": {"decision": "allow"}})
        self.assertEqual(store.snapshot()["approvals"][again["approval"]]["response"], {"decision": "once"})

    # Traces: ANSWERS-JUDGE
    def test_the_judge_answers_inside_its_budget_and_defers_otherwise(self):
        store = self.store("judge", judge_timeout_s=20)
        stopping = threading.Event()
        thread = threading.Thread(target=operator.judge, args=(store, stopping), daemon=True)
        thread.start()

        def settle(aid):
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                approval = store.snapshot()["approvals"][aid]
                if approval["state"] != "pending" or approval.get("judge") != "pending":
                    return approval
                time.sleep(.05)
            self.fail("the judge did not decide")

        try:
            asked = self.hook(store, "make test")["request"]
            self.assertEqual((asked["state"], asked["hold_s"]), ("pending", 20))
            allowed = settle(asked["approval"])
            self.assertEqual((allowed["state"], allowed["auto"]["by"], allowed["auto"]["reason"]), ("answered", "judge", "Judged"))
            self.assertEqual(allowed["response"]["hookSpecificOutput"]["decision"], {"behavior": "allow"})
            unsure = settle(self.hook(store, "make deploy")["request"]["approval"])
            self.assertEqual((unsure["state"], unsure["judge"], unsure["judge_reason"]), ("pending", "deferred", "Judged"))
            self.assertIn("response", self.hook(store, "git status")["request"])             # a rule answers before the judge is asked
            self.assertEqual(self.hook(store, "rm -rf build")["request"], {})               # a manual rule keeps the judge out
            decisions = [d for d in store.snapshot()["operator_decisions"] if d["action"] == "judge"]
            self.assertEqual([d["decision"] for d in decisions], ["allow", "defer"])
        finally:
            stopping.set()
            with store.changed:
                store.changed.notify_all()
            thread.join(5)
        late = self.hook(store, "make install")["request"]["approval"]
        store.state["approvals"][late]["judge_deadline"] = time.time() - 1
        store.apply("tick", {})
        self.assertEqual(store.snapshot()["approvals"][late]["judge"], "deferred")
        with self.assertRaisesRegex(ValueError, "no longer waiting"):
            store.apply("judge_decision", {"approval": late, "answer": {"decision": "allow"}, "reason": "Too late"})

    # Traces: ANSWERS-MANAGED
    def test_managed_approvals_carry_the_prompt_and_take_a_normalized_answer(self):
        store = self.store("rules")
        child = store.apply("register", {"name": "child", "kind": "codex", "capabilities": bindings.capabilities("codex")})["id"]
        asked = store.apply("approval_request", {"session": child, "method": "item/commandExecution/requestApproval", "params": {"command": "git status"}})
        self.assertEqual((asked["state"], asked["response"], asked["prompt"]["subject"]["tool"]), ("answered", {"decision": "accept"}, "shell"))
        manual = store.apply("approval_request", {"session": child, "method": "item/commandExecution/requestApproval", "params": {"command": "make deploy"}})
        self.assertEqual(manual["state"], "pending")
        store.apply("approval_answer", {"session": child, "approval": manual["id"], "answer": {"decision": "deny"}})
        self.assertEqual(store.snapshot()["approvals"][manual["id"]]["response"], {"decision": "decline"})
        raw = store.apply("approval_request", {"session": child, "method": "item/permissions/requestApproval", "params": {"permissions": {}}})
        self.assertEqual(raw["prompt"]["kind"], "external")
        with self.assertRaisesRegex(ValueError, "arbiter answer"):
            store.apply("approval_answer", {"session": child, "approval": raw["id"], "answer": {"decision": "allow"}})
        store.apply("approval_answer", {"session": child, "approval": raw["id"], "response": {"permissions": {}}})


class HookAnswerTests(unittest.TestCase):
    def run_hook(self, store, event, provider="claude", env=None, **data):
        payload = {"hook_event_name": event, "session_id": UUID, "cwd": "/p", **data}
        with patch("arbiter.system.agent_pid", return_value=100):
            return Hook(provider, payload, FakeClient(store), env={} if env is None else env).run()

    # Traces: ANSWERS-VENDOR-SHAPES
    def test_each_vendor_hook_prints_its_own_decision_shape(self):
        store = make_store(self, answers={"mode": "rules", "rule": RULES})
        for provider in ("claude", "codex"):
            allowed = self.run_hook(store, "PermissionRequest", provider, **shell("git status"))
            self.assertEqual(allowed, {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}})
            self.assertEqual(self.run_hook(store, "PermissionRequest", provider, **shell("git push"))["hookSpecificOutput"]["decision"]["behavior"], "deny")
            self.assertIsNone(self.run_hook(store, "PermissionRequest", provider, **shell("make deploy")))
        ask = {"tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Which?", "header": "H", "options": [{"label": "A"}]}]}}
        answered = self.run_hook(store, "PreToolUse", **ask)["hookSpecificOutput"]
        self.assertEqual((answered["permissionDecision"], answered["updatedInput"]["answers"]), ("allow", {"Which?": "A"}))
        self.assertIsNone(self.run_hook(store, "Elicitation", mcp_server_name="tracker", message="Key?", mode="form",
                                        requested_schema={"type": "object", "properties": {"k": {"type": "string"}}}))
        self.assertEqual(store.snapshot()["sessions"][store.apply("attach", {"provider": "claude", "external_id": UUID, "cwd": "/p"})["id"]]["attention"][-1]["kind"], "input")

    # Traces: ANSWERS-MANAGED
    def test_a_managed_child_leaves_prompts_to_its_supervisor(self):
        store = make_store(self, answers={"mode": "rules", "rule": RULES})
        sid = store.apply("register", {"name": "child", "kind": "claude"})["id"]
        self.assertIsNone(self.run_hook(store, "PermissionRequest", env={"ARBITER_SESSION": sid}, **shell("git status")))
        self.assertFalse(store.snapshot()["approvals"])

    # Traces: ANSWERS-HOOK-HOLD
    def test_a_held_prompt_is_answered_from_the_board_or_handed_back(self):
        store = make_store(self, answers={"board": True, "approval_wait_s": 30})

        def answer_soon(decision):
            def work():
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    pending = [a for a in store.snapshot()["approvals"].values() if a["state"] == "pending"]
                    if pending:
                        return store.apply("approval_answer", {"session": pending[0]["session"], "approval": pending[0]["id"], "answer": {"decision": decision}})
                    time.sleep(.02)
            thread = threading.Thread(target=work, daemon=True)
            thread.start()
            return thread

        thread = answer_soon("allow")
        self.assertEqual(self.run_hook(store, "PermissionRequest", **shell("make deploy"))["hookSpecificOutput"]["decision"], {"behavior": "allow"})
        thread.join(5)
        store.apply("save_answers", {"settings": {"board": True}})
        store.config.data["answers"]["approval_wait_s"] = .2
        self.assertIsNone(self.run_hook(store, "PermissionRequest", **shell("make install")))
        state = store.snapshot()
        self.assertEqual([a["state"] for a in state["approvals"].values()], ["answered", "expired"])
        self.assertTrue(next(iter(state["sessions"].values()))["attention"])

    # Traces: ANSWERS-NO-SELF-ANSWER, GUARD-NO-SELF-ANSWER
    def test_an_agents_own_shell_cannot_answer_approvals(self):
        self.assertTrue(guard.answers_approval("arbiter approve a_123"))
        self.assertTrue(guard.answers_approval("cd /tmp && arbiter answer a_1 '{}'"))
        self.assertFalse(guard.answers_approval("arbiter approvals"))
        self.assertFalse(guard.answers_approval("arbiter run gpu -- make"))
        store = make_store(self)
        sid = store.apply("attach", {"provider": "claude", "external_id": UUID, "cwd": "/p", "pid": 100})["id"]
        self.assertEqual(store.guard(store.state["sessions"][sid], "arbiter approve a_123")["decision"], "deny")
        for env in ({"CLAUDE_CODE_SESSION_ID": UUID}, {"CODEX_THREAD_ID": UUID}, {"ARBITER_SESSION": "s_1"}, {"ARBITER_AGENT": "opencode"}):
            self.assertTrue(identity.inside_agent(env), env)
        self.assertFalse(identity.inside_agent({"HOME": "/home/u"}))
        from arbiter.cli import dispatch, parser
        approval = store.apply("approval_request", {"session": sid, "method": "hook/PermissionRequest", "params": shell("make")})["id"]
        with patch("arbiter.cli.Client", return_value=FakeClient(store)):
            with patch.dict("os.environ", {"ARBITER_AGENT": "opencode"}), self.assertRaisesRegex(ValueError, "answered by the operator"):
                dispatch(parser().parse_args(["approve", approval]), [])
            with patch.dict("os.environ", {}, clear=True), patch("sys.stdout", io.StringIO()):
                dispatch(parser().parse_args(["approve", approval]), [])
        self.assertEqual(store.snapshot()["approvals"][approval]["state"], "answered")


if __name__ == "__main__":
    unittest.main()
