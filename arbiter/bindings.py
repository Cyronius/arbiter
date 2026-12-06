"""Vendor bindings: which agents Arbiter coordinates and what each one promises.

A vendor has up to two manifests. The managed one describes a child that `arbiter agent`
launches and supervises. The attached one describes a session the user started themselves,
reached through the vendor's hooks or plugin. Everything vendor-specific that the rest of
Arbiter needs to know is asked here, so core, the CLI and the board carry no vendor names.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from importlib import import_module

# Session kinds that are not vendors. A binding may not take one of these names.
RESERVED = frozenset({"external", "job", "hold", "demo"})

# The closed capability vocabulary. A token is "<namespace>.<name>".
VOCABULARY = {
    "transport": {"acp", "app-server", "stream-json", "json-lines", "plugin-rpc"},
    "input": {"steer", "queue", "one-at-a-time"},
    "pause": {"checkpoint", "input-boundary", "interrupt-only"},
    "session": {"resume", "load", "attach", "multi-conversation"},
    "request": {"permission", "elicitation", "attention"},
    "delivery": {"mcp", "cli", "plugin-event", "peer-socket"},
    "transcript": {"sqlite", "api", "log"},
    "terminal": {"interactive", "headless"},
}

# Tokens written before schema 4, and what they mean now.
LEGACY = {
    "stdio-json-rpc": ("transport.app-server", "terminal.headless"),
    "stream-json": ("transport.stream-json", "terminal.headless"),
    "json-lines": ("transport.json-lines", "terminal.headless"),
    "steer-active-turn": ("input.steer",),
    "queued-input": ("input.queue",),
    "cooperative-pause": ("pause.checkpoint",),
    "cooperative-pause-at-input-boundary": ("pause.input-boundary",),
    "resume-thread": ("session.resume",),
    "resume-session": ("session.resume",),
    "cli": ("delivery.cli",),
    "mcp": ("delivery.mcp",),
    "poll-inbox": ("delivery.mcp",),
    "hook": ("delivery.plugin-event", "session.attach"),
    "interactive-terminal": ("terminal.interactive",),
}

UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
MODES = ("managed", "attached")


@dataclass(frozen=True)
class Manifest:
    id: str                          # vendor name, which is also the session kind
    title: str                       # name shown on the board
    mode: str                        # "managed" or "attached"
    binding: str                     # the surface this manifest describes, e.g. "acp" or "hooks"
    capabilities: frozenset
    id_pattern: str                  # a full match validates a vendor conversation ID
    version_range: str = ""          # vendor versions this binding was checked against
    runtime: str = ""                # "module:Class" of the managed runtime
    resume: tuple = ()               # argv that reopens a conversation in the vendor's own UI
    session_meta: str = ""           # MCP request metadata key that names the calling conversation
    transcript: str = ""             # "module:object" for the local transcript reader
    peer_delivery: str = ""          # "module:callable" for immediate message delivery
    shared_host: str = ""             # "module:object" for shared process liveness polling
    coordination_delivery: str = ""  # "module:callable" for delivery attributed to an Arbiter peer

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", self.id) or self.id in RESERVED:
            raise ValueError(f"invalid binding ID {self.id!r}")
        if self.mode not in MODES:
            raise ValueError("a binding is managed or attached")
        unknown = sorted(t for t in self.capabilities if not known(t))
        if unknown:
            raise ValueError(f"unknown capabilities for {self.id}: {', '.join(unknown)}")
        re.compile(self.id_pattern)

    def valid_id(self, value) -> bool:
        return isinstance(value, str) and re.fullmatch(self.id_pattern, value) is not None


def known(token) -> bool:
    namespace, _, name = token.partition(".") if isinstance(token, str) else ("", "", "")
    return name in VOCABULARY.get(namespace, ())


_MANIFESTS: dict[tuple[str, str], Manifest] = {}


def register(manifest: Manifest) -> Manifest:
    other = next((m for m in _MANIFESTS.values() if m.id == manifest.id and m.mode != manifest.mode), None)
    if other and other.id_pattern != manifest.id_pattern:
        raise ValueError(f"{manifest.id} must use one conversation ID pattern in both modes")
    _MANIFESTS[(manifest.id, manifest.mode)] = manifest
    return manifest


def manifest(vendor, mode="managed") -> Manifest | None:
    return _MANIFESTS.get((vendor, mode))


def vendors() -> frozenset:
    return frozenset(vendor for vendor, _ in _MANIFESTS)


def kinds() -> frozenset:
    return RESERVED | vendors()


def managed() -> list[str]:
    return sorted(vendor for vendor, mode in _MANIFESTS if mode == "managed")


def attachable() -> list[str]:
    return sorted(vendor for vendor, mode in _MANIFESTS if mode == "attached")


def title(vendor) -> str:
    found = manifest(vendor) or manifest(vendor, "attached")
    return found.title if found else str(vendor)


def capabilities(vendor, mode="managed") -> list[str]:
    found = manifest(vendor, mode)
    return sorted(found.capabilities) if found else []


def valid_id(value, vendor) -> bool:
    found = manifest(vendor) or manifest(vendor, "attached")
    return bool(found) and found.valid_id(value)


def component(reference):
    if not reference:
        return None
    module, _, name = reference.partition(":")
    return getattr(import_module(module), name)


def peer_delivery(vendor, *, coordination=False):
    found = manifest(vendor, "attached")
    return component(found.coordination_delivery if coordination else found.peer_delivery) if found else None


def shared_hosts():
    return {vendor: component(found.shared_host) for vendor in attachable()
            if (found := manifest(vendor, "attached")).shared_host}


class DeliveryUnavailable(Exception):
    """Direct delivery failed; use the session's regular inbox."""


def runtime(vendor):
    """The class that runs a managed child of this vendor."""
    found = manifest(vendor)
    if not found or not found.runtime:
        raise ValueError(f"{vendor} has no managed binding")
    return component(found.runtime)


def upgrade(tokens) -> list[str]:
    """Rewrite capability tokens from before schema 4. Tokens of jobs and holds pass through."""
    out = []
    for token in tokens:
        for new in LEGACY.get(token, (token,)):
            if new not in out:
                out.append(new)
    return out


def mode_of(session: dict) -> str | None:
    """Whether a vendor session is managed or attached, from what it registered."""
    if session.get("kind") not in vendors():
        return None
    return "attached" if "session.attach" in session.get("capabilities", ()) else "managed"


def discover(allow=()) -> list[str]:
    """Load third-party bindings the operator allowlisted. A binding runs code in this process."""
    if not allow:
        return []
    from importlib.metadata import entry_points
    loaded = []
    for point in entry_points(group="arbiter.bindings"):
        if point.name in allow:
            for found in point.load():
                register(found)
            loaded.append(point.name)
    return loaded


register(Manifest(
    id="codex", title="Codex", mode="managed", binding="app-server", id_pattern=UUID, version_range="codex >=0.167",
    runtime="arbiter.adapters:Codex", transcript="arbiter.transcripts:CODEX",
    capabilities=frozenset({"transport.app-server", "input.steer", "pause.checkpoint", "session.resume", "delivery.mcp",
                            "request.permission", "request.elicitation", "transcript.log", "terminal.headless"})))
register(Manifest(
    id="codex", title="Codex", mode="attached", binding="hooks", id_pattern=UUID, version_range="codex >=0.167",
    resume=("codex", "resume", "{id}"), transcript="arbiter.transcripts:CODEX",
    peer_delivery="arbiter.codex_app:deliver_message", shared_host="arbiter.codex_app:SharedHost",
    coordination_delivery="arbiter.codex_app:deliver_coordination",
    capabilities=frozenset({"session.attach", "session.multi-conversation", "delivery.plugin-event", "delivery.cli",
                            "request.permission", "request.attention", "transcript.log"})))
register(Manifest(
    id="claude", title="Claude Code", mode="managed", binding="stream-json", id_pattern=UUID, version_range="claude >=2.1.319",
    runtime="arbiter.adapters:Claude", transcript="arbiter.transcripts:CLAUDE",
    capabilities=frozenset({"transport.stream-json", "input.queue", "pause.input-boundary", "session.resume", "delivery.mcp",
                            "request.permission", "request.elicitation", "transcript.log", "terminal.headless"})))
register(Manifest(
    id="claude", title="Claude Code", mode="attached", binding="hooks", id_pattern=UUID, version_range="claude >=2.1.319",
    resume=("claude", "--resume", "{id}"), transcript="arbiter.transcripts:CLAUDE",
    peer_delivery="arbiter.peer:deliver_message", coordination_delivery="arbiter.peer:deliver_coordination",
    capabilities=frozenset({"session.attach", "session.multi-conversation", "delivery.plugin-event", "delivery.cli",
                            "delivery.peer-socket", "request.permission", "request.elicitation", "request.attention",
                            "transcript.log"})))
register(Manifest(
    id="gaia", title="GAIA", mode="managed", binding="json-lines", id_pattern=r"[0-9a-f]{8,64}",
    runtime="arbiter.gaia:Gaia", transcript="arbiter.transcripts:GAIA",
    capabilities=frozenset({"transport.json-lines", "input.queue", "pause.input-boundary", "session.resume", "delivery.cli",
                            "request.permission", "transcript.sqlite", "terminal.headless"})))
# OpenCode's schema promises only the "ses" prefix; 2.4.2 issues "ses_" plus 26 alphanumerics.
OPENCODE_ID = r"ses_[0-9A-Za-z]{8,128}"
register(Manifest(
    id="opencode", title="OpenCode", mode="managed", binding="acp", id_pattern=OPENCODE_ID, version_range="opencode >=2.4,<3",
    runtime="arbiter.opencode:Acp", transcript="arbiter.transcripts:OPENCODE",
    capabilities=frozenset({"transport.acp", "input.queue", "input.one-at-a-time", "pause.input-boundary", "session.load",
                            "session.resume", "request.permission", "request.elicitation", "delivery.mcp",
                            "transcript.sqlite", "terminal.headless"})))
register(Manifest(
    id="opencode", title="OpenCode", mode="attached", binding="plugin", id_pattern=OPENCODE_ID, version_range="opencode >=2.4,<3",
    resume=("opencode", "--session", "{id}"), transcript="arbiter.transcripts:OPENCODE", session_meta="ai.opencode/sessionID",
    capabilities=frozenset({"transport.plugin-rpc", "input.steer", "input.queue", "pause.checkpoint", "session.attach",
                            "session.multi-conversation", "request.permission", "request.attention", "delivery.mcp",
                            "delivery.plugin-event", "transcript.sqlite"})))


class Runtime:
    """What the supervisor needs from a managed child, whatever its vendor speaks.

    A runtime also provides `t` (its Transport), `message(text)`, `handle(msg, report, approval)`
    and `answer(request_id, response)`.
    """
    vendor = ""
    thread = None   # the vendor's conversation ID, once known
    done = False    # the current turn has completed

    def start(self):
        """Send the first prompt, for a vendor whose handshake does not."""

    def exit_error(self, code):
        """Why the child's exit is a failure, or None for a clean end."""
        return f"{self.vendor} exited with code {code}" if code else None

    def cleanup(self):
        """Remove anything the runtime wrote outside the child process."""
