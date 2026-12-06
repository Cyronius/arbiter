"""OpenCode: the managed ACP runtime, the installed plugin, hosted liveness and the transcript reader."""
import argparse
import base64
import json
import os
import queue
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from arbiter import bindings, identity, opencode, server, transcripts
from arbiter.config import Config
from arbiter.core import Store
from tests.test_features import FakeProbe

SES = "ses_dd78dae6affe2hv7VoPHc57pPt"
CHILD = "ses_dd78dae6affeCHILDCHILDCHIL"
ROOT = Path(__file__).resolve().parents[1]


class FakeTransport:
    def __init__(self, argv, cwd, env, track=None):
        self.argv, self.cwd, self.env = argv, cwd, env
        self.sent = []
        self.incoming = queue.Queue()

    def send(self, message):
        self.sent.append(message)


class AcpTests(unittest.TestCase):
    def setUp(self):
        self.args = argparse.Namespace(cwd="/work/app", model=None, resume=None, prompt="inspect project")
        self.env = {"ARBITER_SESSION": "s_test", "ARBITER_URL": "http://127.0.0.1:7483", "ARBITER_TOKEN": "secret-not-in-argv"}
        patcher = patch("arbiter.adapters.Transport", FakeTransport)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.reports, self.approvals = [], []

    def runtime(self, capabilities=None, **overrides):
        for key, value in overrides.items():
            setattr(self.args, key, value)
        runtime = opencode.Acp(self.args, self.env, Path("/project/arbiter/entry.py"))
        self.feed(runtime, {"id": 1, "result": {"protocolVersion": 1, "agentCapabilities": capabilities or {
            "loadSession": True, "sessionCapabilities": {"resume": {}, "fork": {}}}}})
        return runtime

    def feed(self, runtime, message):
        with patch("sys.stdout"):
            runtime.handle(message, self.reports.append, lambda *a: self.approvals.append(a))

    # Traces: AGENT-OPENCODE-ACP
    def test_handshake_supplies_the_scoped_mcp_server_and_keeps_the_token_out_of_argv(self):
        runtime = self.runtime()
        self.assertEqual(runtime.t.argv, ["opencode", "acp"])
        self.assertNotIn(self.env["ARBITER_TOKEN"], " ".join(runtime.t.argv))
        initialize, new = runtime.t.sent
        self.assertEqual((initialize["method"], initialize["params"]["protocolVersion"]), ("initialize", 1))
        self.assertEqual(new["method"], "session/new")
        mcp_server, = new["params"]["mcpServers"]
        self.assertEqual((mcp_server["name"], mcp_server["args"]), ("arbiter", ["/project/arbiter/entry.py", "mcp"]))
        self.assertIn({"name": "ARBITER_TOKEN", "value": "secret-not-in-argv"}, mcp_server["env"])
        self.feed(runtime, {"id": 2, "result": {"sessionId": SES}})
        self.assertEqual(runtime.thread, SES)
        self.assertTrue(bindings.valid_id(runtime.thread, "opencode"))
        prompt = runtime.t.sent[-1]
        self.assertEqual((prompt["method"], prompt["params"]["sessionId"]), ("session/prompt", SES))
        text = prompt["params"]["prompt"][0]["text"]
        self.assertTrue(text.startswith("inspect project"))
        self.assertIn("coordinated by Arbiter", text)
        self.assertIn(f"OpenCode conversation {SES}", self.reports)

    # Traces: AGENT-OPENCODE-ACP
    def test_one_prompt_at_a_time_queues_later_input_until_the_turn_ends(self):
        runtime = self.runtime()
        self.feed(runtime, {"id": 2, "result": {"sessionId": SES}})
        runtime.message("[Arbiter command c_1] report")
        runtime.message("[Arbiter peer message m_1]")
        self.assertEqual(sum(m.get("method") == "session/prompt" for m in runtime.t.sent), 1)
        update = lambda body: {"method": "session/update", "params": {"sessionId": SES, "update": body}}  # noqa: E731
        self.feed(runtime, update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Looked at "}}))
        self.feed(runtime, update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "the project."}}))
        self.feed(runtime, update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "subagent noise"},
                                   "_meta": {"opencode/child-session": {"id": CHILD, "parentID": SES}}}))
        self.assertFalse(runtime.done)
        self.feed(runtime, {"id": 3, "result": {"stopReason": "end_turn"}})
        self.assertIn("Looked at the project.", self.reports)
        self.assertNotIn("subagent noise", " ".join(self.reports))
        self.assertIn("Turn end_turn", self.reports)
        followup = runtime.t.sent[-1]["params"]["prompt"][0]["text"]
        self.assertEqual(followup, "[Arbiter command c_1] report\n\n[Arbiter peer message m_1]")
        self.assertNotIn("coordinated by Arbiter", followup)
        self.assertFalse(runtime.done)

    # Traces: AGENT-OPENCODE-ACP
    def test_permission_requests_reach_the_broker_and_lapse_with_the_turn(self):
        runtime = self.runtime()
        self.feed(runtime, {"id": 2, "result": {"sessionId": SES}})
        options = [{"optionId": "once", "kind": "allow_once"}, {"optionId": "always", "kind": "allow_always"}, {"optionId": "reject", "kind": "reject_once"}]
        self.feed(runtime, {"id": "p1", "method": "session/request_permission", "params": {"sessionId": SES, "toolCall": {"kind": "execute"}, "options": options}})
        self.feed(runtime, {"id": "p2", "method": "elicitation/create", "params": {"mode": "form", "message": "Which?"}})
        self.feed(runtime, {"id": "p3", "method": "fs/read_text_file", "params": {}})
        self.assertEqual([(a[0], a[1]) for a in self.approvals], [("p1", "acp/session/request_permission"), ("p2", "acp/elicitation/create")])
        self.assertEqual(runtime.t.sent[-1]["error"]["code"], -32601)
        runtime.answer("p1", {"outcome": {"outcome": "selected", "optionId": "once"}})
        self.assertEqual(runtime.t.sent[-1], {"jsonrpc": "2.0", "id": "p1", "result": {"outcome": {"outcome": "selected", "optionId": "once"}}})
        self.feed(runtime, {"id": 3, "result": {"stopReason": "cancelled"}})
        self.assertEqual(runtime.withdrawn, ["p2"])

    # Traces: AGENT-OPENCODE-ACP
    def test_resume_avoids_replay_and_a_load_ignores_what_it_replays(self):
        runtime = self.runtime(resume=SES)
        self.assertEqual((runtime.t.sent[-1]["method"], runtime.t.sent[-1]["params"]["sessionId"]), ("session/resume", SES))
        loaded = self.runtime(capabilities={"loadSession": True, "sessionCapabilities": {}}, resume=SES)
        self.assertEqual(loaded.t.sent[-1]["method"], "session/load")
        self.feed(loaded, {"method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "old turn"}}}})
        self.feed(loaded, {"id": 2, "result": {}})
        self.feed(loaded, {"id": 3, "result": {"stopReason": "end_turn"}})
        self.assertNotIn("old turn", " ".join(self.reports))
        with self.assertRaisesRegex(RuntimeError, "different conversation"):
            self.feed(self.runtime(resume=SES), {"id": 2, "result": {"sessionId": "ses_" + "9" * 26}})

    # Traces: AGENT-OPENCODE-ACP
    def test_a_failed_request_names_what_failed(self):
        runtime = self.runtime()
        with self.assertRaisesRegex(RuntimeError, r"OpenCode session: Authentication required \(auth_required\)"):
            self.feed(runtime, {"id": 2, "error": {"code": -32000, "message": "Authentication required", "data": {"errorName": "auth_required"}}})
        with self.assertRaisesRegex(RuntimeError, "not initialized"):
            opencode.Acp(self.args, self.env, Path("/x")).message("too early")


class InstallTests(unittest.TestCase):
    # Traces: INSTALL-OPENCODE-PLUGIN
    def test_install_writes_one_directory_and_no_opencode_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "opencode.jsonc"
            original = '{\n  // my settings\n  "permissions": [{ "action": "shell", "resource": "rm *", "effect": "deny" }],\n}\n'
            config.write_text(original)
            target = opencode.install_plugin(Path("/repo/arbiter/entry.py"), Path("/state"), directory)
            self.assertEqual(target, Path(directory) / "plugins" / "arbiter")
            self.assertEqual(sorted(p.name for p in target.iterdir()), [".arbiter-plugin", "arbiter.json", "index.js"])
            settings = json.loads((target / "arbiter.json").read_text())
            self.assertEqual((settings["entry"], settings["state_dir"], settings["python"]), ("/repo/arbiter/entry.py", "/state", sys.executable))
            self.assertEqual((target / "index.js").read_text(), (ROOT / "arbiter/opencode_plugin/index.js").read_text())
            opencode.install_plugin(Path("/repo/arbiter/entry.py"), Path("/state"), directory)  # an upgrade is another install
            self.assertEqual(config.read_text(), original)
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()), ["opencode.jsonc", "plugins"])
            self.assertEqual(opencode.remove_plugin(directory), target)
            self.assertFalse(target.exists())
            self.assertEqual(config.read_text(), original)

    # Traces: INSTALL-OPENCODE-FOREIGN
    def test_a_directory_arbiter_did_not_write_is_left_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            foreign = Path(directory) / "plugins" / "arbiter"
            foreign.mkdir(parents=True)
            (foreign / "index.js").write_text("// someone else's plugin\n")
            with self.assertRaisesRegex(RuntimeError, "not written by Arbiter"):
                opencode.install_plugin(Path("/e"), Path("/s"), directory)
            self.assertIsNone(opencode.remove_plugin(directory))
            self.assertEqual((foreign / "index.js").read_text(), "// someone else's plugin\n")

    # Traces: INSTALL-OPENCODE-PLUGIN-SHAPE
    def test_the_plugin_needs_no_build_and_adds_no_permission_rules(self):
        source = (ROOT / "arbiter/opencode_plugin/index.js").read_text()
        self.assertEqual(sorted(p.name for p in (ROOT / "arbiter/opencode_plugin").iterdir()), ["index.js"])
        imports = [line for line in source.splitlines() if line.startswith("import ")]
        self.assertTrue(all('from "node:' in line for line in imports), imports)
        for forbidden in ("session.update", '"always"', "process.execPath", "connection.json\")).token"):
            self.assertNotIn(forbidden, source.replace('never "always"', ""))


def session_db(path, sessions):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE session_v2 (id TEXT, directory TEXT, title TEXT, parent_id TEXT)")
    db.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, seq INTEGER, data TEXT)")
    db.execute("CREATE TABLE session_part (message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT, data TEXT)")
    for sid, directory, title, messages in sessions:
        db.execute("INSERT INTO session_v2 VALUES (?, ?, ?, NULL)", (sid, directory, title))
        for seq, (kind, data, parts) in enumerate(messages, 1):
            mid = f"msg_{sid[-4:]}{seq}"
            db.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?)", (mid, sid, kind, seq, json.dumps(data)))
            for ordinal, (part_kind, part) in enumerate(parts):
                db.execute("INSERT INTO session_part VALUES (?, ?, ?, ?, ?)", (mid, sid, ordinal, part_kind, json.dumps(part)))
    db.commit()
    db.close()


class TranscriptTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "opencode.db"
        tokens = {"input": 1200, "output": 300, "cache": {"read": 8000, "write": 500}}
        session_db(self.path, [(SES, "/work/app", "Fix the build", [
            ("user", {"text": "Fix the build"}, []),
            ("assistant", {"tokens": tokens}, [("reasoning", {"text": "private"}), ("text", {"text": "Running the tests."}),
                                               ("tool", {"name": "shell", "state": {"input": {"command": "make test"}}})]),
            ("idle", {"outcome": "succeeded"}, []),
            ("user", {"text": "[Arbiter command c_1] Report your status"}, []),
            ("assistant", {"tokens": {"input": 0, "output": 0, "cache": {"read": 0, "write": 0}}}, [("text", {"text": "Done."})]),
        ])])
        patcher = patch.dict("os.environ", {"OPENCODE_DB": str(self.path)})
        patcher.start()
        self.addCleanup(patcher.stop)
        opencode._db = None
        self.addCleanup(setattr, opencode, "_db", None)

    # Traces: AGENT-TRANSCRIPTS
    def test_conversation_page_shows_visible_turns_and_tool_activity(self):
        page = transcripts.conversation("opencode", SES)
        self.assertEqual(page["before"], None)
        self.assertEqual([(m["role"], m["text"]) for m in page["messages"]], [
            ("user", "Fix the build"), ("assistant", "Running the tests."), ("activity", "Run command"),
            ("activity", "[Arbiter command c_1] Report your status"), ("assistant", "Done.")])
        self.assertEqual(page["messages"][2]["detail"], "make test")
        self.assertNotIn("private", json.dumps(page))

    # Traces: AGENT-TRANSCRIPTS
    def test_usage_title_resume_and_directory_come_from_the_session_store(self):
        sample = transcripts.sample_context("opencode", SES)
        self.assertEqual((sample.usage, sample.title), ({"input_tokens": 9700}, "Fix the build"))
        self.assertTrue(transcripts.can_resume("opencode", SES))
        self.assertEqual(transcripts.initial_cwd("opencode", SES), "/work/app")
        missing = "ses_" + "0" * 26
        self.assertFalse(transcripts.can_resume("opencode", missing))
        self.assertIsNone(transcripts.conversation("opencode", missing))
        self.assertIsNone(transcripts.sample_context("opencode", missing))
        self.assertIsNone(transcripts.conversation("opencode", "ses_../../etc"))

    # Traces: AGENT-TRANSCRIPTS
    def test_a_missing_store_reads_as_no_transcript(self):
        self.path.unlink()
        opencode._db = None
        with patch("arbiter.opencode.run_path", return_value=None):
            self.assertIsNone(transcripts.conversation("opencode", SES))
            self.assertFalse(transcripts.can_resume("opencode", SES))


class HostedTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "state.db", cpu=4, memory_mb=4096, headroom_mb=100, probe=FakeProbe(),
                           config=Config(data={"guard": {"wait_inline_s": 0}}))
        self.addCleanup(self.store.db.close)

    def attach(self, external=SES, **extra):
        return self.store.apply("hook", {"provider": "opencode", "external_id": external, "cwd": "/work/app", **extra})

    def silence(self, sid):
        self.store.beats[sid] = time.monotonic() - 100
        self.store.apply("tick", {})
        return self.store.snapshot()["sessions"][sid]

    # Traces: SESSION-SHARED-HOST
    def test_an_attached_conversation_has_no_owner_process_and_no_terminal_claim(self):
        sid = self.attach()["session"]
        session = self.store.snapshot()["sessions"][sid]
        self.assertEqual((session["kind"], session["provider"], session["external_id"]), ("opencode", "opencode", SES))
        self.assertNotIn("pid", session)
        self.assertEqual((bindings.mode_of(session), session["terminal_mode"]), ("attached", "Terminal unknown"))

    # Traces: SESSION-SHARED-HOST
    def test_a_silent_host_ends_the_session_only_once_it_holds_nothing(self):
        idle = self.attach()["session"]
        self.assertEqual(self.silence(idle)["state"], "finished")
        busy = self.attach()["session"]
        self.assertNotEqual(busy, idle)  # attaching again after the end registers a new session
        reservation = self.store.apply("reserve", {"session": busy, "exclusive": ["gpu"], "eta": 600})
        stale = self.silence(busy)
        self.assertEqual((stale["state"], stale["stale_reason"]), ("stale", "its host stopped reporting; reservations retained"))
        self.assertEqual(self.store.snapshot()["reservations"][reservation["id"]]["state"], "granted")
        self.store.apply("heartbeat", {"session": busy})
        self.assertEqual(self.store.snapshot()["sessions"][busy]["state"], "running")
        self.assertEqual(self.attach()["session"], busy)  # the reloaded plugin finds the same session
        self.store.apply("release", {"session": busy, "reservation": reservation["id"]})
        self.assertEqual(self.silence(busy)["state"], "finished")
        self.assertEqual(self.attach(existing=True), {"session": None})

    # Traces: SESSION-SHARED-HOST
    def test_deleting_the_conversation_ends_it_and_a_subagent_acts_as_its_parent(self):
        root = self.attach(aliases=[CHILD])["session"]
        self.assertEqual(self.attach(CHILD)["session"], root)
        self.assertEqual(self.store.apply("attach", {"provider": "opencode", "external_id": CHILD, "cwd": "/work/app"})["id"], root)
        self.assertEqual(len(self.store.snapshot()["sessions"]), 1)
        self.attach(event="end", status="Conversation deleted")
        self.assertEqual(self.store.snapshot()["sessions"][root]["status"], "Conversation deleted")

    # Traces: AGENT-OPENCODE-PLUGIN
    def test_a_shell_named_by_the_plugin_acts_as_that_conversation(self):
        self.assertEqual(identity.provider({"ARBITER_CONVERSATION": f"opencode:{SES}"}), ("opencode", SES))
        for bad in ("opencode:../x", "opencode:", "job:" + SES, "nonsense"):
            self.assertIsNone(identity.provider({"ARBITER_CONVERSATION": bad}), bad)
        self.assertEqual(identity.provider({"ARBITER_CONVERSATION": f"opencode:{SES}", "CLAUDE_CODE_SESSION_ID": "c"}), ("claude", "c"))


@unittest.skipUnless(shutil.which("node"), "Node is needed to run the OpenCode plugin")
class PluginTests(unittest.TestCase):
    """The installed plugin file, run by Node against a real daemon over HTTP."""

    RULES = [{"name": "git reads", "tool": "shell", "command": r"^git status\b", "effect": "allow"},
             {"name": "no push", "tool": "shell", "command": r"\bgit push\b", "effect": "deny", "message": "Pushing needs a person"}]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state, self.project = root / "state", root / "project"
        self.state.mkdir(mode=0o700)
        self.project.mkdir()
        self.store = Store(self.state / "arbiter.sqlite3", cpu=4, memory_mb=4096, headroom_mb=100, probe=FakeProbe(), config=Config(data={
            "resource": {"gpu": {"match": r"\bllama-server\b"}}, "guard": {"wait_inline_s": 0, "pressure": False},
            "answers": {"mode": "rules", "rule": self.RULES}}))
        self.http = server.Server(("127.0.0.1", 0), self.store, "operator-token-" + "x" * 30)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        (self.state / "connection.json").write_text(json.dumps({"url": self.url, "token": self.http.token}))
        self.host_token = server.issue_host_token(self.http, self.state, "opencode")
        thread = threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        self.addCleanup(self.stop_server, thread)
        self.plugin = opencode.install_plugin(ROOT / "arbiter" / "entry.py", self.state, root / "config")

    def stop_server(self, thread):
        self.http.stopping.set()
        self.http.shutdown()
        self.http.server_close()
        thread.join(5)
        self.store.db.close()

    def drive(self, env=None):
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("ARBITER_", "CLAUDE", "CODEX"))}
        process = subprocess.Popen(["node", str(ROOT / "tests/opencode_plugin_driver.mjs"), str(self.plugin / "index.js"), str(self.project)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**clean, **(env or {})})
        self.addCleanup(self.reap, process)

        def step(**body):
            process.stdin.write(json.dumps(body) + "\n")
            process.stdin.flush()
            line = process.stdout.readline()
            if not line:
                self.fail("the plugin driver exited: " + process.stderr.read()[-2000:])
            result = json.loads(line)
            self.assertNotIn("error", result, result)
            return result
        return step

    @staticmethod
    def reap(process):
        process.kill()
        process.communicate()

    def sessions(self):
        return {s["external_id"]: s for s in self.store.snapshot()["sessions"].values() if s.get("provider") == "opencode"}

    # Traces: AGENT-OPENCODE-PLUGIN
    def test_heartbeat_delivers_messages_without_a_provider_event(self):
        step = self.drive({"FAKE_OPENCODE_HEARTBEAT_MS": "100"})
        step(do="event", type="session.created", data={"sessionID": SES})
        sid = self.sessions()[SES]["id"]
        broadcast = self.store.apply("operator_message", {"text": "For all sessions"})
        message = self.store.apply("operator_message", {"to": sid, "text": "For the idle session"})
        with self.store.changed:
            self.assertTrue(self.store.changed.wait_for(lambda: sid in self.store.state["messages"][message["id"]]["acks"], timeout=3))
        group_prompt, direct_prompt = step(do="record")["prompts"]
        self.assertIn("For all sessions", group_prompt["text"])
        self.assertIn("For the idle session", direct_prompt["text"])
        self.assertEqual(self.store.snapshot()["messages"][broadcast["id"]]["acks"], [sid])
        self.assertFalse(self.store.inbox(sid)["messages"])
        step(do="stop")

    def test_an_attached_conversation_is_guarded_brokered_and_ended(self):
        step = self.drive()
        record = step(do="record")
        self.assertEqual(record["id"], "arbiter")
        self.assertEqual(record["hooks"], ["permission.evaluate", "session.context", "session.prompt", "shell.create.before"])
        mcp_server = record["mcp"]["arbiter"]
        self.assertEqual(mcp_server["command"], [sys.executable, str(ROOT / "arbiter" / "entry.py"), "mcp"])
        self.assertEqual(mcp_server["environment"], {"ARBITER_URL": self.url, "ARBITER_TOKEN": self.host_token, "ARBITER_HOST": "opencode"})
        self.assertEqual((mcp_server["codemode"], mcp_server["protocol"]), (False, "legacy"))
        self.assertNotIn(self.http.token, json.dumps(record))

        step(do="event", type="session.created", data={"sessionID": SES, "location": {"directory": str(self.project)}})
        step(do="event", type="session.created", data={"sessionID": CHILD, "parentID": SES})
        step(do="event", type="session.created", directory="/somewhere/else", data={"sessionID": "ses_" + "e" * 26})
        attached = self.sessions()
        self.assertEqual(list(attached), [SES])
        session = attached[SES]
        self.assertEqual((session["cwd"], session["aliases"], bindings.mode_of(session)), (str(self.project), [CHILD], "attached"))

        system = step(do="hook", name="session.context", event={"sessionID": CHILD, "system": []})["event"]["system"]
        self.assertIn(f"This session is {session['name']} ({session['id']})", system[0]["text"])
        self.assertIn("arbiter checkpoint tool", system[0]["text"])

        # The guard: a free command is untouched; one that needs a held resource gets WAIT and how to wait.
        evaluate = lambda command: step(do="hook", name="permission.evaluate", event={  # noqa: E731
            "sessionID": SES, "action": "shell", "resources": [command], "effect": "allow"})["event"]
        self.assertEqual(evaluate("make test")["effect"], "allow")
        holder = self.store.apply("register", {"name": "trainer"})["id"]
        self.store.apply("reserve", {"session": holder, "exclusive": ["gpu"], "eta": 600})
        held = evaluate("llama-server --model x")
        self.assertEqual(held["effect"], "deny")
        self.assertIn("WAIT, not a refusal: gpu is held by trainer", held["message"])
        self.assertIn("arbiter wait gpu", held["message"])
        self.assertEqual(evaluate("arbiter approve a_123")["effect"], "deny")
        other = step(do="hook", name="permission.evaluate", event={"sessionID": SES, "action": "edit", "resources": ["llama-server.py"], "effect": "ask"})
        self.assertEqual(other["event"]["effect"], "ask")

        # A shell is marked as an agent's, and named for the one conversation just cleared to run it.
        env = step(do="hook", name="shell.create.before", event={"command": "make test", "cwd": "/", "env": {"CLAUDE_CODE_SESSION_ID": "leaked"}})["event"]["env"]
        self.assertEqual(env, {"ARBITER_AGENT": "opencode", "ARBITER_CONVERSATION": f"opencode:{SES}"})
        unknown = step(do="hook", name="shell.create.before", event={"command": "never evaluated", "cwd": "/", "env": {}})["event"]["env"]
        self.assertEqual(unknown, {"ARBITER_AGENT": "opencode"})

        # Prompts go to Arbiter: a rule answers at once, a person answers from the board, the TUI can answer first.
        ask = lambda rid, command: step(do="event", type="permission.asked", data={  # noqa: E731
            "id": rid, "sessionID": SES, "action": "shell", "resources": [command]})
        ask("per_allow", "git status")
        ask("per_deny", "git push origin main")
        replies = step(do="wait", count=2)["replies"]
        self.assertEqual([(r["requestID"], r["decision"], r["message"]) for r in replies],
                         [("per_allow", "once", None), ("per_deny", "reject", "Pushing needs a person")])
        ask("per_board", "make deploy")
        pending = [a for a in self.store.snapshot()["approvals"].values() if a["state"] == "pending"]
        self.assertEqual([(a["key"], a["prompt"]["subject"]["commands"], a.get("concurrent")) for a in pending], [("per_board", ["make deploy"], True)])
        self.store.apply("approval_answer", {"session": session["id"], "approval": pending[0]["id"], "answer": {"decision": "allow"}})
        self.assertEqual(step(do="wait", count=3)["replies"][-1], {"sessionID": SES, "requestID": "per_board", "decision": "once", "message": None})
        ask("per_tui", "make install")
        step(do="event", type="permission.replied", data={"sessionID": SES, "requestID": "per_tui", "reply": "once"})
        approvals = self.store.snapshot()["approvals"].values()
        tui = next(a for a in approvals if a.get("key") == "per_tui")
        self.assertEqual((tui["state"], tui["reason"]), ("expired", "Answered in the session itself"))
        self.assertEqual(len(step(do="wait", count=3)["replies"]), 3)
        self.assertTrue(all(r["decision"] in {"once", "reject"} for r in step(do="record")["replies"]))

        # A question is marked as waiting, and a request from the operator is delivered with the next prompt.
        step(do="event", type="form.created", data={"form": {"id": "frm_1", "sessionID": SES, "title": "Which package manager?"}})
        self.assertEqual(self.sessions()[SES]["attention"][-1]["detail"], "Which package manager?")
        step(do="event", type="form.replied", data={"id": "frm_1", "sessionID": SES, "answer": {}})
        self.assertNotIn("attention", self.sessions()[SES])
        command = self.store.apply("control", {"session": session["id"], "action": "status", "reason": "How is it going?"})
        prompt = step(do="hook", name="session.prompt", event={"sessionID": SES, "prompt": {"text": "continue"}})["event"]["prompt"]["text"]
        self.assertIn(f"Status request {command['id']}: How is it going?", prompt)
        self.assertIn("arbiter report tool", prompt)
        self.assertEqual(self.store.snapshot()["commands"][command["id"]]["state"], "delivered")

        for event, delivery in [("session.tool.success", "steer"), ("session.execution.succeeded", "queue")]:
            self.store.apply("operator_message", {"to": session["id"], "text": f"Test {delivery}"})
            step(do="event", type=event, data={"sessionID": SES})
            delivered = step(do="record")["prompts"][-1]
            self.assertEqual((delivered["sessionID"], delivered["delivery"]), (SES, delivery))
            self.assertIn(f"Test {delivery}", delivered["text"])

        self.store.apply("report", {"session": session["id"], "status": "Ready", "command": command["id"]})
        self.store.apply("completion_check", {"session": session["id"], "enabled": True})
        step(do="event", type="session.execution.succeeded", data={"sessionID": SES})
        prompts = step(do="record")["prompts"]
        check = prompts[-1]
        self.assertIn("authorized work remains", check["text"])
        step(do="hook", name="session.prompt", event={"sessionID": SES, "prompt": {"text": check["text"]}})
        step(do="event", type="session.execution.succeeded", data={"sessionID": SES})
        self.assertEqual(step(do="record")["prompts"], prompts)
        step(do="hook", name="session.prompt", event={"sessionID": SES, "prompt": {"text": "Next task"}})
        step(do="event", type="session.execution.succeeded", data={"sessionID": SES})
        self.assertEqual(step(do="record")["prompts"], [*prompts, check])

        step(do="event", type="session.deleted", data={"sessionID": SES})
        ended = self.store.snapshot()["sessions"][session["id"]]
        self.assertEqual((ended["state"], ended["status"]), ("finished", "Conversation deleted"))
        step(do="stop")

    # Traces: AGENT-OPENCODE-PLUGIN
    def test_attached_forms_reply_and_cancel_on_the_local_server(self):
        requests = queue.Queue()

        class FormServer(BaseHTTPRequestHandler):
            def respond(self):
                size = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(size)) if size else None
                requests.put((self.command, self.path, self.headers.get("Authorization"), body))
                self.send_response(204)
                self.end_headers()

            do_POST = do_DELETE = respond

            def log_message(self, *args):
                pass

        http = ThreadingHTTPServer(("127.0.0.1", 0), FormServer)
        self.addCleanup(http.server_close)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(http.shutdown)
        step = self.drive({"ARBITER_OPENCODE_URL": f"http://127.0.0.1:{http.server_port}", "OPENCODE_PASSWORD": "fixture"})
        auth = "Basic " + base64.b64encode(b"opencode:fixture").decode()
        fields = [{"key": "choice", "type": "string", "required": True, "default": "yes"}]
        for verb, decision, values, expected in [("POST", "allow", {"choice": "yes"}, {"answer": {"choice": "yes"}}),
                                                ("DELETE", "deny", {}, None)]:
            form_id = "frm_" + decision
            step(do="event", type="form.created", data={"form": {"sessionID": SES, "id": form_id, "title": "Question", "fields": fields}})
            approval = next(a for a in self.store.snapshot()["approvals"].values() if a.get("key") == form_id)
            self.assertEqual(approval["prompt"]["fields"][0]["default"], "yes")
            self.store.apply("approval_answer", {"session": approval["session"], "approval": approval["id"],
                                                "answer": {"decision": decision, "values": values}})
            path = f"/api/session/{SES}/form/{form_id}" + ("/reply" if decision == "allow" else "")
            self.assertEqual(requests.get(timeout=3), (verb, path, auth, expected))

        form_id = "frm_terminal"
        step(do="event", type="form.created", data={"form": {"sessionID": SES, "id": form_id, "title": "Question", "fields": fields}})
        step(do="event", type="form.replied", data={"sessionID": SES, "id": form_id})
        approval = next(a for a in self.store.snapshot()["approvals"].values() if a.get("key") == form_id)
        self.assertEqual(approval["state"], "expired")
        self.assertTrue(requests.empty())
        step(do="stop")

    # Traces: AGENT-OPENCODE-PLUGIN
    def test_under_a_supervisor_the_plugin_only_guards(self):
        child = self.store.apply("register", {"name": "child", "kind": "opencode", "capabilities": bindings.capabilities("opencode")})
        step = self.drive({"ARBITER_SESSION": child["id"], "ARBITER_URL": self.url, "ARBITER_TOKEN": child["token"]})
        record = step(do="record")
        self.assertEqual((record["hooks"], record["mcp"]), (["permission.evaluate", "shell.create.before"], {}))
        holder = self.store.apply("register", {"name": "trainer"})["id"]
        self.store.apply("reserve", {"session": holder, "exclusive": ["gpu"], "eta": 600})
        held = step(do="hook", name="permission.evaluate", event={"sessionID": SES, "action": "shell", "resources": ["llama-server"], "effect": "allow"})
        self.assertEqual(held["event"]["effect"], "deny")
        env = step(do="hook", name="shell.create.before", event={"command": "llama-server", "cwd": "/", "env": {}})["event"]["env"]
        self.assertEqual(env, {"ARBITER_AGENT": "opencode"})
        self.assertEqual(len(self.sessions()), 1)  # no second session for the managed conversation
        self.assertEqual(self.store.snapshot()["sessions"][child["id"]]["external_id"], SES)
        step(do="stop")

    # Traces: AGENT-OPENCODE-PLUGIN
    def test_without_the_daemon_or_outside_the_tested_range_nothing_is_blocked(self):
        step = self.drive({"FAKE_OPENCODE_VERSION": "3.0.0"})
        allowed = step(do="hook", name="permission.evaluate", event={"sessionID": SES, "action": "shell", "resources": ["git push"], "effect": "allow"})
        self.assertEqual(allowed["event"]["effect"], "allow")
        step(do="event", type="permission.asked", data={"id": "per_x", "sessionID": SES, "action": "shell", "resources": ["git push"]})
        self.assertEqual(step(do="wait", count=0)["replies"], [])
        self.assertEqual(list(self.sessions()), [SES])  # still attached and observed
        step(do="stop")
        self.http.shutdown()
        self.http.server_close()  # connections are refused, as they are when the daemon is not running
        down = self.drive()
        started = time.monotonic()
        free = down(do="hook", name="permission.evaluate", event={"sessionID": SES, "action": "shell", "resources": ["llama-server"], "effect": "allow"})
        self.assertEqual(free["event"]["effect"], "allow")
        self.assertLess(time.monotonic() - started, 5)
        down(do="stop")


if __name__ == "__main__":
    unittest.main()
