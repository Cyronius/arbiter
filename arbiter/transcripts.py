"""Read visible messages and context measurements from local provider logs."""

import json
import os
import re
import sqlite3
import stat
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import bindings, gaia, opencode

CONVERSATION_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
PAGE_BYTES = 2 * 1024 * 1024
PAGE_MESSAGES = 50


def valid_id(value, provider=None):
    if provider is None:
        return any(bindings.valid_id(value, vendor) for vendor in bindings.vendors())
    return bindings.valid_id(value, provider)


def reader(provider):
    for mode in bindings.MODES:
        binding = bindings.manifest(provider, mode)
        if binding and binding.transcript:
            return bindings.component(binding.transcript)


def claude_paths(conversation_id):
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    yield from paths_under(root, f"*/{conversation_id}.jsonl")


def codex_paths(conversation_id):
    root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    yield from paths_under(root / "sessions", f"*/*/*/rollout-*-{conversation_id}.jsonl")
    yield from paths_under(root / "archived_sessions", f"rollout-*-{conversation_id}.jsonl")


def gaia_paths(conversation_id):
    yield from paths_under(gaia.history_dir(), f"{conversation_id}.jsonl")


def paths_under(root, pattern):
    root = root.resolve()
    for path in root.glob(pattern):
        try:
            if not path.is_symlink() and path.resolve().is_relative_to(root):
                yield path
        except (OSError, RuntimeError):
            continue


# These provider envelopes are injected alongside the user's text.
CONTEXT_BLOCK = re.compile(
    r"<(system-reminder|environment_context|codex_internal_context|local-command-caveat|"
    r"task-notification|local-command-stdout)(?:\s[^>]*)?>.*?</\1>", re.DOTALL)
SETUP = re.compile(r"^# AGENTS\.md instructions[^\n]*\s+<INSTRUCTIONS>.*?</INSTRUCTIONS>", re.DOTALL)


def chat_message(role, value):
    if role not in ("user", "assistant") or not isinstance(value, str):
        return []
    if role == "user":
        value = CONTEXT_BLOCK.sub("", SETUP.sub("", value)).strip()
        if value.startswith(("[Arbiter peer message ", "[Arbiter command ", "[Recorded tool result:", "[check:")):
            return [{"role": "activity", "text": value.splitlines()[0][:200]}]
        if value.startswith("<command-name>"):
            command = re.search(r"<command-name>(.*?)</command-name>", value, re.DOTALL)
            if command:
                return [{"role": "activity", "text": command[1]}]
    if not value.strip():
        return []
    if value.lstrip().startswith("{"):
        try:
            body = json.loads(value)
        except (ValueError, RecursionError):
            body = None
        if isinstance(body, dict):
            if {"risk_level", "outcome", "rationale"} <= body.keys():
                return [{"role": "activity", "text": f"Approval review · {body['outcome']}", "detail": str(body["rationale"])}]
            if {"tool", "sandbox_permissions", "command"} <= body.keys():
                return [{"role": "activity", "text": "Approval requested", "detail": str(body["command"])}]
    return [{"role": role, "text": value}]


def tool_call(name, args):
    if not isinstance(name, str) or not name:
        return []
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (ValueError, RecursionError):
            args = {}
    detail = next((args[key] for key in ("cmd", "command", "file_path", "path", "pattern", "query")
                   if isinstance(args.get(key), str)), "") if isinstance(args, dict) else ""
    labels = {"exec_command": "Run command", "Bash": "Run command", "Read": "Read file", "Write": "Write file",
              "Edit": "Edit file", "Grep": "Search files", "apply_patch": "Apply patch",
              "shell": "Run command", "read": "Read file", "write": "Write file", "edit": "Edit file",
              "grep": "Search files", "glob": "Find files", "patch": "Apply patch"}
    return [{"role": "activity", "text": labels.get(name.rsplit(".", 1)[-1], name), **({"detail": detail[:4000]} if detail else {})}]


def codex_messages(row):
    item = row.get("payload")
    if row.get("type") != "response_item" or not isinstance(item, dict):
        return []
    if item.get("type") in ("function_call", "custom_tool_call"):
        return tool_call(item.get("name"), item.get("arguments"))
    role = item.get("role")
    if item.get("type") != "message" or role not in ("assistant", "user"):
        return []
    content = item.get("content")
    if isinstance(content, list):
        content = "\n".join(b["text"] for b in content if isinstance(b, dict)
                            and b.get("type") in ("input_text", "output_text") and isinstance(b.get("text"), str))
    return chat_message(role, content)


def claude_messages(row):
    origin = row.get("origin")
    if row.get("type") == "user" and isinstance(origin, dict) and origin.get("kind") == "peer" and not row.get("isSidechain"):
        # A cross-session message (from another session or the Arbiter board) starts a turn of its own.
        body = origin.get("body")
        if isinstance(body, str) and body.strip():
            name = origin.get("name") if isinstance(origin.get("name"), str) else "Another session"
            return [{"role": "peer", "text": body, "from": name[:100]}]
    if row.get("type") not in ("assistant", "user") or any(row.get(k) for k in (
            "isMeta", "isSidechain", "isCompactSummary", "isVisibleInTranscriptOnly")):
        return []
    message = row.get("message")
    if not isinstance(message, dict):
        return []
    role, blocks = message.get("role"), message.get("content")
    if not isinstance(blocks, list):
        return chat_message(role, blocks)
    result, parts = [], []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif block.get("type") == "tool_use":
            result.extend(chat_message(role, "\n".join(parts)))
            parts.clear()
            result.extend(tool_call(block.get("name"), block.get("input")))
        elif block.get("type") == "tool_result" and block.get("is_error"):
            result.append({"role": "activity", "text": "Tool returned an error"})
    return result + chat_message(role, "\n".join(parts))


def gaia_messages(row):
    return [message for key, role in (("user", "user"), ("error", "assistant"), ("answer", "assistant"))
            for message in chat_message(role, row.get(key))]


def read_page(file, messages_from, before):
    size = os.fstat(file.fileno()).st_size
    end = size if before is None else min(before, size)
    start = max(0, end - PAGE_BYTES)
    # Check if the window already starts on a record boundary.
    file.seek(max(0, start - 1))
    aligned = not start or file.read(1) == b"\n"
    data = file.read(end - start)
    lines = data.split(b"\n")
    # Ignore the last fragment of a log entry that might still be getting written.
    offset = start + len(data) - len(lines[-1])
    messages = []
    oldest = start
    if not aligned and len(lines) > 1:
        boundary = start + len(lines[0]) + 1
        if boundary < end:
            oldest = boundary
    for index in range(len(lines) - 2, -1, -1):
        line = lines[index]
        offset -= len(line) + 1
        if index == 0 and not aligned:
            break
        try:
            row = json.loads(line)
            batch = messages_from(row) if isinstance(row, dict) else []
        except (ValueError, TypeError, RecursionError):
            continue
        if batch:
            messages.extend(reversed(batch))
            if len(messages) >= PAGE_MESSAGES:
                oldest = offset
                break
    return {"messages": list(reversed(messages)), "before": oldest or None}


@contextmanager
def open_transcript(source, conversation_id):
    for path in source.paths(conversation_id) if source.paths else ():
        try:
            # Open only regular provider logs. Avoid following a symlink or blocking on a FIFO.
            if os.name == "nt":
                from .win32 import open_shared_file
                file = open_shared_file(path)
            else:
                file = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
        except OSError:
            continue
        with file:
            if stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                yield file
                return
    yield None


def can_resume(provider, guid):
    source = reader(provider)
    if source is None or not valid_id(guid, provider):
        return False
    if source.resume:
        return source.resume(guid)
    with open_transcript(source, guid) as file:
        return file is not None


def codex_cwd(row, guid):
    meta = row.get("payload")
    if row.get("type") == "session_meta" and isinstance(meta, dict) and meta.get("id") == guid:
        return meta.get("cwd")


def claude_cwd(row, guid):
    if row.get("sessionId") == guid and not row.get("isSidechain"):
        return row.get("cwd")


def opencode_cwd(guid):
    session = opencode_session(guid)
    return session["directory"] if session else None


def initial_cwd(provider, guid):
    """Recover an old relative --cwd from the matching provider's session metadata."""
    source = reader(provider)
    if source is None or not valid_id(guid, provider):
        return None
    if source.cwd:
        cwd = source.cwd(guid)
        return cwd if isinstance(cwd, str) and os.path.isabs(cwd) else None
    if not source.row_cwd:
        return None
    with open_transcript(source, guid) as file:
        if file is None:
            return None
        for line in file.read(PAGE_BYTES).splitlines():
            try:
                row = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            if isinstance(row, dict):
                cwd = source.row_cwd(row, guid)
                if isinstance(cwd, str) and os.path.isabs(cwd):
                    return cwd
    return None


def gaia_history_page(guid, before):
    if not valid_id(guid, "gaia"):
        return None
    path = gaia.history_path(guid)
    if path.is_symlink() or not path.is_file():
        return None
    result = []
    limit = before if before is not None else 2**63 - 1
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        rows = db.execute("SELECT id, CASE WHEN length(CAST(messages AS blob)) <= ? THEN messages END "
                          "FROM turns WHERE id < ? ORDER BY id DESC LIMIT 51", (PAGE_BYTES, limit))
        oldest = None
        for index, (row_id, raw) in enumerate(rows):
            if oldest is not None and (len(result) >= PAGE_MESSAGES or index == 50):
                return {"messages": list(reversed(result)), "before": oldest}
            oldest = row_id
            if raw is None:
                result.append({"role": "activity", "text": "Turn exceeds the conversation preview limit"})
                continue
            try:
                turn = json.loads(raw)
            except (TypeError, ValueError, RecursionError):
                continue
            if not isinstance(turn, list):
                continue
            entries = []
            for message in turn:
                if not isinstance(message, dict):
                    continue
                entries.extend(chat_message(message.get("role"), message.get("content")))
                calls = message.get("tool_calls")
                for call in calls if isinstance(calls, list) else []:
                    fn = call.get("function") if isinstance(call, dict) else None
                    if isinstance(fn, dict):
                        entries.extend(tool_call(fn.get("name"), fn.get("arguments")))
            result.extend(reversed(entries))
    return {"messages": list(reversed(result)), "before": None}


@contextmanager
def opencode_db():
    """OpenCode's session database, opened read-only, or None. Its schema is OpenCode's own and may change."""
    path = opencode.db_path()
    if path.is_symlink() or not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        yield db


def opencode_session(session_id):
    if not valid_id(session_id, "opencode"):
        return None
    try:
        with opencode_db() as db:
            row = db and db.execute("SELECT directory, title FROM session_v2 WHERE id=?", (session_id,)).fetchone()
    except (OSError, sqlite3.Error):
        return None
    return {"directory": row[0], "title": row[1]} if row else None


def opencode_page(session_id, before):
    if not valid_id(session_id, "opencode"):
        return None
    limit = before if before is not None else 2**63 - 1
    with opencode_db() as db:
        if db is None or not db.execute("SELECT 1 FROM session_v2 WHERE id=?", (session_id,)).fetchone():
            return None
        rows = db.execute("SELECT id, type, seq, CASE WHEN length(CAST(data AS blob)) <= ? THEN data END FROM session_message "
                          "WHERE session_id=? AND seq<? AND type IN ('user', 'assistant') ORDER BY seq DESC LIMIT 200",
                          (PAGE_BYTES, session_id, limit)).fetchall()
        result, oldest = [], None
        for message_id, kind, seq, raw in rows:
            if oldest is not None and len(result) >= PAGE_MESSAGES:
                return {"messages": list(reversed(result)), "before": oldest}
            oldest = seq
            entries = []
            try:
                data = json.loads(raw) if raw is not None else {}
            except (TypeError, ValueError, RecursionError):
                continue
            if kind == "user":
                entries.extend(chat_message("user", data.get("text") if isinstance(data, dict) else None))
            else:
                parts = db.execute("SELECT type, CASE WHEN length(CAST(data AS blob)) <= ? THEN data END FROM session_part "
                                   "WHERE message_id=? ORDER BY ordinal", (PAGE_BYTES, message_id))
                for part_kind, part_raw in parts:
                    try:
                        part = json.loads(part_raw) if part_raw is not None else {}
                    except (TypeError, ValueError, RecursionError):
                        continue
                    if not isinstance(part, dict):
                        continue
                    if part_kind == "text":
                        entries.extend(chat_message("assistant", part.get("text")))
                    elif part_kind == "tool":
                        state = part.get("state") if isinstance(part.get("state"), dict) else {}
                        entries.extend(tool_call(part.get("name"), state.get("input")))
            result.extend(reversed(entries))
    return {"messages": list(reversed(result)), "before": oldest if len(rows) == 200 else None}


def opencode_sample(session_id):
    """The last measured prompt size and the title of an OpenCode session."""
    path = opencode.db_path()
    with opencode_db() as db:
        if db is None:
            return None
        row = db.execute("SELECT title FROM session_v2 WHERE id=?", (session_id,)).fetchone()
        if not row:
            return None
        usage = None
        # The newest reply that reached the model; one that failed before sending counts nothing.
        for (raw,) in db.execute("SELECT data FROM session_message WHERE session_id=? AND type='assistant' ORDER BY seq DESC LIMIT 8", (session_id,)):
            try:
                tokens = json.loads(raw).get("tokens")
            except (TypeError, ValueError, AttributeError):
                continue
            cache = tokens.get("cache") if isinstance(tokens, dict) and isinstance(tokens.get("cache"), dict) else {}
            counts = (tokens.get("input"), cache.get("read", 0), cache.get("write", 0)) if isinstance(tokens, dict) else (None,)
            if all(token_count(n) for n in counts) and sum(counts):
                usage = {"input_tokens": sum(counts)}
                break
        return ContextSample(os.stat(path), 0, usage, {"custom": row[0]} if isinstance(row[0], str) and row[0] else None)


def conversation(provider, conversation_id, before=None):
    source = reader(provider)
    if source is None or not valid_id(conversation_id, provider):
        return None
    try:
        with open_transcript(source, conversation_id) as file:
            if file is not None:
                return read_page(file, source.row_messages, before)
        if source.page:
            return source.page(conversation_id, before)
    except (OSError, sqlite3.Error):
        return None


def token_count(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def codex_usage(row):
    payload = row.get("payload")
    if row.get("type") != "event_msg" or not isinstance(payload, dict) or payload.get("type") != "token_count":
        return None
    info = payload.get("info")
    if not isinstance(info, dict) or not isinstance(info.get("last_token_usage"), dict):
        return None
    used = info["last_token_usage"].get("input_tokens")
    if not token_count(used):
        return None
    usage = {"input_tokens": used}
    window = info.get("model_context_window")
    if token_count(window) and window:
        usage["window_tokens"] = window
    return usage


def claude_usage(row):
    if row.get("type") != "assistant" or row.get("isSidechain"):
        return None
    message = row.get("message")
    if not isinstance(message, dict) or message.get("model") == "<synthetic>":
        return None
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return None
    counts = (usage.get("input_tokens"), usage.get("cache_read_input_tokens", 0),
              usage.get("cache_creation_input_tokens", 0))
    if all(token_count(n) for n in counts) and token_count(sum(counts)):
        return {"input_tokens": sum(counts)}


@dataclass
class ContextSample:
    stat: os.stat_result
    offset: int
    usage: dict | None
    titles: dict | None = None  # Claude Code: {"custom": ..., "ai": ...}

    @property
    def title(self):
        return (self.titles or {}).get("custom") or (self.titles or {}).get("ai")


# Claude Code appends these whenever a conversation is titled (/rename) or auto-titled.
TITLE_FIELDS = ((b'"customTitle"', "custom-title", "customTitle", "custom"), (b'"aiTitle"', "ai-title", "aiTitle", "ai"))


def scan_titles(lines, titles):
    """Update titles from complete transcript lines, keeping the latest of each kind."""
    for line in lines:
        for marker, kind, field, key in TITLE_FIELDS:
            if marker not in line:
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            value = row.get(field) if isinstance(row, dict) and row.get("type") == kind else None
            if isinstance(value, str) and value.strip():
                titles[key] = " ".join(value.split())[:120]
    return titles


_codex_index = (None, {})


def codex_title(conversation_id):
    """Codex records thread names in session_index.jsonl (the last entry for an id wins)."""
    global _codex_index
    path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "session_index.jsonl"
    try:
        st = path.stat()
        key = (st.st_ino, st.st_size, st.st_mtime_ns)
        if key != _codex_index[0]:
            names = {}
            with open(path, "rb") as file:
                for line in file:
                    try:
                        row = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(row, dict) and isinstance(row.get("thread_name"), str) and row["thread_name"].strip():
                        names[row.get("id")] = " ".join(row["thread_name"].split())[:120]
            _codex_index = (key, names)
    except OSError:
        return None
    return _codex_index[1].get(conversation_id)


def sample_context(provider, conversation_id, previous=None):
    """Read new complete records, bounding work on first observation or after a large append."""
    source = reader(provider)
    if source is None or not valid_id(conversation_id, provider):
        return None
    if source.sample:
        try:
            return source.sample(conversation_id)
        except sqlite3.Error:
            return None
    with open_transcript(source, conversation_id) as file:
        if file is None:
            return None
        current = os.fstat(file.fileno())
        start, usage, titles = 0, None, None
        if previous and os.path.samestat(current, previous.stat):
            if current.st_size == previous.stat.st_size and current.st_mtime_ns == previous.stat.st_mtime_ns:
                return previous
            if current.st_size > previous.stat.st_size:
                start, usage, titles = previous.offset, previous.usage, previous.titles
        start = max(start, current.st_size - PAGE_BYTES)
        file.seek(max(0, start - 1))
        aligned = start == 0 or file.read(1) == b"\n"
        lines = file.read(current.st_size - start).split(b"\n")
        offset = current.st_size - len(lines.pop())
        if not aligned and lines:
            lines.pop(0)
        if source.row_usage:
            for line in reversed(lines):
                if source.usage_marker not in line:
                    continue
                try:
                    row = json.loads(line)
                    reading = source.row_usage(row) if isinstance(row, dict) else None
                except (ValueError, RecursionError):
                    continue
                if reading is not None:
                    usage = reading
                    break
        if source.scan_titles:
            fresh = titles is None
            titles = source.scan_titles(lines, dict(titles or {}))
            if fresh and not titles and start > 0:
                # First look at a long conversation: its title may predate the tail just read.
                file.seek(0)
                titles = source.scan_titles(iter(file.readline, b""), titles)
        return ContextSample(current, offset, usage, titles)



def lookup_title(provider, guid):
    source = reader(provider)
    if source and source.lookup_title:
        return source.lookup_title(guid)


@dataclass(frozen=True)
class Reader:
    paths: Callable | None = None
    row_messages: Callable | None = None
    row_cwd: Callable | None = None
    row_usage: Callable | None = None
    usage_marker: bytes = b""
    scan_titles: Callable | None = None
    lookup_title: Callable | None = None
    page: Callable | None = None
    resume: Callable | None = None
    cwd: Callable | None = None
    sample: Callable | None = None


CODEX = Reader(paths=codex_paths, row_messages=codex_messages, row_cwd=codex_cwd,
               row_usage=codex_usage, usage_marker=b'"token_count"', lookup_title=codex_title)
CLAUDE = Reader(paths=claude_paths, row_messages=claude_messages, row_cwd=claude_cwd,
                row_usage=claude_usage, usage_marker=b'"usage"', scan_titles=scan_titles)
GAIA = Reader(paths=gaia_paths, row_messages=gaia_messages, page=gaia_history_page, resume=gaia.has_history)
OPENCODE = Reader(page=opencode_page, resume=lambda guid: opencode_session(guid) is not None,
                  cwd=opencode_cwd, sample=opencode_sample)
