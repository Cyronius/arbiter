"""OpenCode: the managed ACP runtime, where its sessions live on disk, and the plugin Arbiter installs.

A managed session is one `opencode acp` child. OpenCode attaches client-supplied MCP servers to the
session's directory for the life of that process, and a same-named server replaces the earlier one,
so one child serves one managed conversation and its subagent sessions.

A session the user started themselves is reached by the plugin in `opencode_plugin/`, which runs
inside the OpenCode server and talks to the daemon with a host token.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .bindings import Runtime
from .config import AUDIO_GUIDANCE, phase_guidance

PLUGIN_NAME = "arbiter"
MARKER = ".arbiter-plugin"          # names the directory as one Arbiter wrote, so uninstall removes only that
REQUESTS = {"session/request_permission", "elicitation/create"}


class Acp(Runtime):
    vendor = "opencode"

    def __init__(self, args, env, entry, minutes=10):
        from .adapters import INSTRUCTIONS, Transport

        self.args = args
        self.instructions = INSTRUCTIONS.format(phase=phase_guidance(minutes), audio=AUDIO_GUIDANCE)
        # The scoped token travels in the ACP message on the child's stdin, never in argv.
        self.mcp = {"name": "arbiter", "command": sys.executable, "args": [str(entry), "mcp"],
                    "env": [{"name": key, "value": env[key]} for key in ("ARBITER_SESSION", "ARBITER_URL", "ARBITER_TOKEN")]}
        self.t = Transport(["opencode", "acp"], args.cwd, env, getattr(args, "track", None))
        self.next_id, self.pending = 0, {}
        self.active, self.queued, self.first = False, [], True
        self.text, self.requests, self.withdrawn, self.replaying = [], set(), [], False
        self.call("initialize", {"protocolVersion": 1, "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False, "elicitation": {"form": {}}}})

    def call(self, method, params, purpose=None):
        self.next_id += 1
        self.pending[self.next_id] = purpose or method
        self.t.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})

    def message(self, text):
        if not self.thread:
            raise RuntimeError("OpenCode is not initialized yet")
        if self.active:
            # A session runs one prompt at a time. Later input waits for the turn to end.
            self.queued.append(text)
            return
        if self.first:
            self.first = False
            if not text.startswith("/"):
                text += "\n\n" + self.instructions
        self.active, self.done = True, False
        self.call("session/prompt", {"sessionId": self.thread, "prompt": [{"type": "text", "text": text}]}, "prompt")

    def flush(self, report):
        content = "".join(self.text).strip()
        self.text = []
        if content:
            print(content, flush=True)
            report(content[:7900])

    def handle(self, msg, report, approval):
        if "method" in msg and "id" in msg:
            if msg["method"] in REQUESTS:
                self.requests.add(msg["id"])
                approval(msg["id"], "acp/" + msg["method"], msg.get("params") or {})
            else:
                self.t.send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "Arbiter does not provide this"}})
            return
        if "id" in msg:
            purpose = self.pending.pop(msg["id"], None)
            if "error" in msg:
                error = msg["error"] if isinstance(msg["error"], dict) else {"message": str(msg["error"])}
                name = (error.get("data") or {}).get("errorName") if isinstance(error.get("data"), dict) else None
                raise RuntimeError(f"OpenCode {purpose}: {error.get('message')}" + (f" ({name})" if name else ""))
            result = msg.get("result") or {}
            if purpose == "initialize":
                params = {"cwd": self.args.cwd, "mcpServers": [self.mcp]}
                if self.args.resume:
                    # `session/load` replays the saved messages; `session/resume` does not.
                    resume = "resume" in ((result.get("agentCapabilities") or {}).get("sessionCapabilities") or {})
                    self.replaying = not resume
                    self.call("session/resume" if resume else "session/load", {**params, "sessionId": self.args.resume}, "session")
                else:
                    self.call("session/new", params, "session")
            elif purpose == "session":
                self.replaying = False
                self.thread = result.get("sessionId") or self.args.resume
                if self.args.resume and self.thread != self.args.resume:
                    raise RuntimeError("OpenCode returned a different conversation ID for the resumed session")
                report(f"OpenCode conversation {self.thread}")
                if self.args.model:
                    self.call("session/set_config_option", {"sessionId": self.thread, "configId": "model", "value": self.args.model}, "model")
                self.message(self.args.prompt)
            elif purpose == "prompt":
                self.flush(report)
                self.active, self.done = False, True
                # OpenCode rejects permission requests still open when the prompt ends.
                self.withdrawn.extend(self.requests)
                self.requests.clear()
                report("Turn " + str(result.get("stopReason") or "complete"))
                if self.queued:
                    queued, self.queued = self.queued, []
                    self.message("\n\n".join(queued))
            return
        if msg.get("method") != "session/update" or self.replaying:
            return
        update = (msg.get("params") or {}).get("update") or {}
        if (update.get("_meta") or {}).get("opencode/child-session"):
            return  # a subagent's stream belongs to this conversation's session, not to its report
        kind, content = update.get("sessionUpdate"), update.get("content")
        if kind == "agent_message_chunk" and isinstance(content, dict) and isinstance(content.get("text"), str):
            self.text.append(content["text"])
        elif kind == "tool_call":
            self.flush(report)

    def answer(self, request_id, response):
        self.requests.discard(request_id)
        self.t.send({"jsonrpc": "2.0", "id": request_id, "result": response})


# -- where OpenCode keeps things ------------------------------------------------

def run_path(selector):
    """A path from `opencode debug paths`, which neither starts a server nor opens the database."""
    executable = shutil.which("opencode")
    if not executable:
        return None
    try:
        out = subprocess.run([executable, "debug", "paths", selector], capture_output=True, text=True, timeout=15, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(out) if out and os.path.isabs(out) else None


def config_dir():
    return run_path("config") or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode"


_db = None


def db_path():
    """The session database. The usual location is tried first so the daemon rarely starts a process."""
    global _db
    if _db is None or not _db.is_file():
        override = os.environ.get("OPENCODE_DB")
        usual = Path(override) if override and os.path.isabs(override) else \
            Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode" / "opencode.db"
        _db = usual if usual.is_file() else run_path("db") or usual
    return _db


# -- the plugin -----------------------------------------------------------------

def plugin_source():
    return Path(__file__).resolve().parent / "opencode_plugin"


def plugin_target(directory=None):
    return Path(directory or config_dir()) / "plugins" / PLUGIN_NAME


def ours(target):
    return (target / MARKER).is_file()


def install_plugin(entry, state_dir, directory=None):
    """Copy the plugin into OpenCode's config directory, which it watches and reloads. Returns the target.

    No OpenCode config file is read or written: plugin directories there load without an entry.
    """
    target = plugin_target(directory)
    if target.exists() and not ours(target):
        raise RuntimeError(f"{target} exists and was not written by Arbiter; move it aside to install the plugin")
    target.mkdir(parents=True, exist_ok=True)
    for name in ("index.js",):
        shutil.copyfile(plugin_source() / name, target / name)
    from . import __version__
    # The plugin reads this instead of guessing paths: how to start the MCP server, and where the daemon's files are.
    settings = {"version": __version__, "python": sys.executable, "entry": str(entry), "state_dir": str(state_dir)}
    import json
    (target / "arbiter.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    (target / MARKER).write_text("Written by `arbiter install`. `arbiter uninstall` removes this directory.\n", encoding="utf-8")
    return target


def remove_plugin(directory=None):
    target = plugin_target(directory)
    if target.is_dir() and ours(target):
        shutil.rmtree(target)
        return target
    return None
