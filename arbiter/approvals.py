"""Vendor request shapes, and the one normalized form the board and the answer policy use.

`prompt(method, params)` turns what a vendor asks its user into

    {kind, title, detail, subject, fields?, url?}

where kind is "confirm" (allow or deny one call), "form" (fields to fill in) or "external" (only the
session's own UI, or the operator's raw `arbiter answer`, can respond). `response(approval, answer)`
turns the normalized answer {decision: "allow" | "deny", values?, message?} back into what that
vendor expects. Nothing else in Arbiter knows these shapes. Every answer covers one request and
never grants anything that outlives it.
"""
import shlex

DENIED = "Denied from Arbiter"
SHELL = {"Bash", "PowerShell", "shell", "local_shell", "execute"}
EDIT = {"Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch", "edit", "write", "patch", "delete", "move"}
READ = {"Read", "Glob", "Grep", "LS", "read", "glob", "grep", "search"}
WEB = {"WebFetch", "WebSearch", "webfetch", "websearch", "fetch"}


def clip(value, limit=2000):
    value = "" if value is None else str(value)
    return value if len(value) <= limit else value[:limit - 1] + "…"


def command_of(data):
    value = data.get("command", data.get("cmd")) if isinstance(data, dict) else None
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return shlex.join(value)
    return value if isinstance(value, str) else None


def tool_subject(name, data=None, commands=None, paths=None):
    """What a tool call acts on, in the vocabulary rules match: shell, edit, read, web, mcp or other."""
    name, data = str(name or ""), data if isinstance(data, dict) else {}
    if name.startswith("mcp__"):
        server, _, tool = name[5:].partition("__")
        return {"tool": "mcp", "name": name, "server": server, "mcp_tool": tool}
    if name in SHELL:
        command = command_of(data)
        return {"tool": "shell", "name": name, "commands": commands if commands is not None else [command] if command else []}
    found = paths if paths is not None else [v for v in (data.get(k) for k in ("file_path", "notebook_path", "path")) if isinstance(v, str)]
    if name in EDIT:
        return {"tool": "edit", "name": name, "paths": found}
    if name in READ:
        return {"tool": "read", "name": name, "paths": found}
    if name in WEB:
        return {"tool": "web", "name": name}
    return {"tool": "other", "name": name}


def describe(subject, fallback=""):
    if subject["tool"] == "shell" and subject.get("commands"):
        return clip("\n".join(subject["commands"]))
    if subject.get("paths"):
        return clip(", ".join(subject["paths"]))
    if subject["tool"] == "mcp":
        return clip(f"{subject['server']}: {subject['mcp_tool']}")
    return clip(fallback)


def confirm(title, subject, detail=""):
    return {"kind": "confirm", "title": clip(title, 200), "detail": describe(subject, detail), "subject": subject}


def external(title, detail="", url=None, subject=None):
    out = {"kind": "external", "title": clip(title, 200), "detail": clip(detail), "subject": subject or {"tool": "other", "name": ""}}
    if isinstance(url, str) and url:
        out["url"] = clip(url)
    return out


def form(title, fields, detail="", subject=None):
    if not fields:
        return external(title, detail, subject=subject)
    return {"kind": "form", "title": clip(title, 200), "detail": clip(detail), "fields": fields,
            "subject": subject or {"tool": "question", "name": ""}}


def options_of(values):
    """Choices as [{value, label}], or None unless every entry is one Arbiter can show."""
    out = []
    for value in values if isinstance(values, list) else [None]:
        if isinstance(value, dict) and "const" in value:
            value, label = value["const"], value.get("title", value["const"])
        elif isinstance(value, dict) and "value" in value:
            value, label = value["value"], value.get("label", value["value"])
        elif isinstance(value, dict) and "label" in value:
            value, label = value["label"], value["label"]
        else:
            label = value
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            return None
        out.append({"value": value, "label": clip(label, 200)})
    return out or None


def schema_fields(schema):
    """Fields of a flat JSON-schema form, or None for anything Arbiter does not fully understand."""
    props = schema.get("properties") if isinstance(schema, dict) and schema.get("type") == "object" else None
    if not isinstance(props, dict):
        return None
    required = schema.get("required") if isinstance(schema.get("required"), list) else []
    custom = {key for key in props if key.endswith("_custom") and key[:-7] in props}
    fields = []
    for key, spec in props.items():
        if key in custom:
            continue
        if not isinstance(spec, dict) or spec.get("writeOnly") or spec.get("format") == "password":
            return None
        field = {"key": key, "title": clip(spec.get("title") or key, 200), "required": key in required}
        if spec.get("description"):
            field["description"] = clip(spec["description"], 500)
        kind, choices = spec.get("type"), spec.get("oneOf", spec.get("enum"))
        if kind == "array":
            items = spec.get("items") if isinstance(spec.get("items"), dict) else {}
            field.update(type="multiselect", options=options_of(items.get("anyOf", items.get("oneOf", items.get("enum")))))
            if field["options"] is None:
                return None
        elif choices is not None:
            field.update(type="select", options=options_of(choices))
            if field["options"] is None:
                return None
        elif kind in {"string", "number", "integer", "boolean"}:
            field["type"] = kind
        else:
            return None
        if key + "_custom" in custom:
            field["custom"] = True
        if "default" in spec:
            field["default"] = spec["default"]
        fields.append(field)
    return fields


def check_values(fields, values):
    """Validate a form answer against its fields and return the cleaned values."""
    if not isinstance(values, dict):
        raise ValueError("This form needs an answer for its fields")
    out = {}
    for field in fields:
        key, kind = field["key"], field["type"]
        value = values.get(key)
        if value is None or value == "" or value == []:
            if field.get("required"):
                raise ValueError(f"{field['title']} needs an answer")
            continue
        allowed = [o["value"] for o in field.get("options", [])]
        if kind == "multiselect":
            if not isinstance(value, list) or (not field.get("custom") and any(v not in allowed for v in value)):
                raise ValueError(f"{field['title']} takes a list of its options")
        elif kind == "select":
            if value not in allowed and not (field.get("custom") and isinstance(value, str)):
                raise ValueError(f"{field['title']} takes one of its options")
        elif kind == "boolean":
            if type(value) is not bool:
                raise ValueError(f"{field['title']} takes true or false")
        elif kind in {"number", "integer"}:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or (kind == "integer" and int(value) != value):
                raise ValueError(f"{field['title']} takes a number")
        elif not isinstance(value, str) or len(value) > 8000:
            raise ValueError(f"{field['title']} takes text")
        out[key] = value
    unknown = sorted(set(values) - {f["key"] for f in fields})
    if unknown:
        raise ValueError("Unknown form field: " + ", ".join(map(str, unknown)))
    return out


def with_custom(fields, values):
    """Schema content for a form whose free-text answers travel in `<key>_custom` properties."""
    content = {}
    for field in fields:
        if field["key"] not in values:
            continue
        value, allowed = values[field["key"]], [o["value"] for o in field.get("options", [])]
        if field["type"] == "select" and field.get("custom") and value not in allowed:
            content[field["key"] + "_custom"] = value
        elif field["type"] == "multiselect" and field.get("custom"):
            content[field["key"]] = [v for v in value if v in allowed]
            extra = [v for v in value if v not in allowed]
            if extra:
                content[field["key"] + "_custom"] = ", ".join(map(str, extra))
        else:
            content[field["key"]] = value
    return content


# -- prompts -------------------------------------------------------------------

def elicitation(params, message_key="message", schema_key="requestedSchema", server_key="serverName"):
    message, server = params.get(message_key) or "Input needed", params.get(server_key) or ""
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    if params.get("mode") in {"form", "openai/form", None}:
        fields = schema_fields(params.get(schema_key))
        if meta.get("codex_approval_kind") == "mcp_tool_call" and fields == []:
            # Codex asks permission for an MCP tool through an empty form.
            return confirm(message, {"tool": "mcp", "name": str(meta.get("tool_name") or ""), "server": server,
                                     "mcp_tool": str(meta.get("tool_name") or "")}, message)
        if fields == []:
            return confirm(message, {"tool": "other", "name": server}, message)
        if fields:
            return form(message, fields, f"From the {server} MCP server" if server else "")
    return external(message, f"From the {server} MCP server" if server else "", params.get("url"))


def questions(items, key, title, option_label="label", multi="multiSelect", other=None, secret=None):
    """Fields for a list of multiple-choice questions, or None if one cannot be shown."""
    fields = []
    for item in items if isinstance(items, list) else [None]:
        if not isinstance(item, dict) or not isinstance(item.get(key), str) or (secret and item.get(secret)):
            return None
        field = {"key": item[key], "title": clip(item.get(title) or item[key], 200), "required": True}
        if isinstance(item.get("question"), str) and item["question"] != field["title"]:
            field["description"] = clip(item["question"], 500)
        choices = options_of(item.get("options")) if item.get("options") else None
        if choices:
            field.update(type="multiselect" if multi and item.get(multi) else "select", options=choices,
                         custom=bool(item.get(other)) if other else True)
        else:
            field["type"] = "string"
        fields.append(field)
    return fields or None


def tool_prompt(name, data, title=None):
    if name == "AskUserQuestion":
        fields = questions(data.get("questions") if isinstance(data, dict) else None, "question", "header")
        return form("The agent has a question", fields) if fields else external("The agent has a question")
    if name == "ExitPlanMode":
        plan = data.get("plan") if isinstance(data, dict) else ""
        return confirm("Approve the plan", {"tool": "plan", "name": name}, plan or "The agent proposes a plan.")
    return confirm(title or f"Allow {name or 'this tool'}", tool_subject(name, data), (data or {}).get("description", "") if isinstance(data, dict) else "")


def opencode_permission(params):
    action = str(params.get("action") or "")
    resources = params.get("resources")
    if not isinstance(resources, list) or not all(isinstance(r, str) for r in resources):
        resources = []
    if action == "shell":
        subject = tool_subject("shell", commands=resources)
    elif action in EDIT or action in READ:
        subject = tool_subject(action, paths=resources)
    else:
        subject = tool_subject(action)
    return confirm(params.get("message") or f"Allow {action or 'this action'}", subject, ", ".join(resources))


def opencode_form(params):
    data = params.get("form") if isinstance(params.get("form"), dict) else {}
    fields = []
    for item in data.get("fields") if isinstance(data.get("fields"), list) else [None]:
        kind = item.get("type") if isinstance(item, dict) else None
        if kind not in {"string", "number", "integer", "boolean", "multiselect"} or item.get("when") or item.get("hidden") \
                or item.get("format") == "password" or not isinstance(item.get("key"), str):
            return external(data.get("title") or "Input needed", "Answer this in the OpenCode session.")
        field = {"key": item["key"], "title": clip(item.get("title") or item["key"], 200), "required": bool(item.get("required")), "type": kind}
        if item.get("description"):
            field["description"] = clip(item["description"], 500)
        if item.get("options"):
            field["options"] = options_of(item["options"])
            if field["options"] is None:
                return external(data.get("title") or "Input needed", "Answer this in the OpenCode session.")
            field["custom"] = bool(item.get("custom"))
            if kind == "string":
                field["type"] = "select"
        if "default" in item:
            field["default"] = item["default"]
        fields.append(field)
    return form(data.get("title") or "The agent has a question", fields)


def acp_permission(params):
    call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
    raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    kind = str(call.get("kind") or "other")
    paths = [loc["path"] for loc in call.get("locations", []) if isinstance(loc, dict) and isinstance(loc.get("path"), str)] \
        if isinstance(call.get("locations"), list) else []
    subject = tool_subject(kind if kind in SHELL | EDIT | READ | WEB else "other", raw, paths=paths or None)
    return confirm(call.get("title") or "Allow this tool call", subject, call.get("title") or "")


def codex_input(params):
    fields = questions(params.get("questions"), "id", "header", other="isOther", secret="isSecret", multi=None)
    return form("The agent has a question", fields) if fields else external("The agent has a question", "Answer this in the Codex session.")


PROMPTS = {
    "item/commandExecution/requestApproval": lambda p: confirm(p.get("reason") or "Run a command", tool_subject("shell", p), p.get("reason") or ""),
    "item/fileChange/requestApproval": lambda p: confirm(p.get("reason") or "Change files", tool_subject("apply_patch", p), p.get("reason") or ""),
    "item/tool/requestUserInput": codex_input,
    "mcpServer/elicitation/request": elicitation,
    "claude/can_use_tool": lambda p: tool_prompt(p.get("tool_name"), p.get("input")),
    "gaia/needs_confirmation": lambda p: confirm(p.get("summary") or "Confirm a tool call", {"tool": "other", "name": str(p.get("tool") or "")},
                                                  p.get("summary") or ""),
    "hook/PermissionRequest": lambda p: tool_prompt(p.get("tool_name"), p.get("tool_input")),
    "hook/PreToolUse": lambda p: tool_prompt(p.get("tool_name"), p.get("tool_input")),
    "hook/Elicitation": lambda p: elicitation(p, schema_key="requested_schema", server_key="mcp_server_name"),
    "opencode/permission": opencode_permission,
    "opencode/form": opencode_form,
    "acp/session/request_permission": acp_permission,
    "acp/elicitation/create": lambda p: elicitation(p, server_key="_none"),
}


def prompt(method, params):
    build = PROMPTS.get(method)
    params = params if isinstance(params, dict) else {}
    if not build:
        return external("Input needed", f"Answer with `arbiter answer` and the {method} response JSON.")
    try:
        return build(params)
    except (TypeError, ValueError, KeyError, AttributeError):
        return external("Input needed", f"Arbiter could not read this {method} request.")


# -- responses -----------------------------------------------------------------

def hook_output(event, **fields):
    return {"hookSpecificOutput": {"hookEventName": event, **fields}}


def response(approval, answer):
    """The vendor's wire response for a normalized answer. Raises ValueError for one Arbiter cannot give."""
    method, params = approval["method"], approval.get("params") or {}
    shown = approval.get("prompt") or prompt(method, params)
    if shown["kind"] == "external":
        raise ValueError("Unsupported confirmation; use `arbiter answer` with the provider response JSON")
    if answer.get("decision") not in {"allow", "deny"}:
        raise ValueError("an answer allows or denies")
    allow = answer["decision"] == "allow"
    message = clip(answer.get("message") or DENIED, 1000)
    values = None
    if shown["kind"] == "form" and allow:
        if answer.get("values") is None:
            raise ValueError("This form needs input; use `arbiter answer` with the requested content")
        values = check_values(shown["fields"], answer["values"])

    if method in {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}:
        return {"decision": "accept" if allow else "decline"}
    if method == "item/tool/requestUserInput":
        if not allow:
            return {"answers": {}}
        return {"answers": {key: {"answers": [str(v) for v in (value if isinstance(value, list) else [value])]} for key, value in values.items()}}
    if method == "gaia/needs_confirmation":
        return {"decision": "allow" if allow else "deny"}
    if method in {"mcpServer/elicitation/request", "acp/elicitation/create"}:
        if not allow:
            return {"action": "decline", "content": None} if method.startswith("mcpServer") else {"action": "decline"}
        return {"action": "accept", "content": with_custom(shown["fields"], values) if values is not None else {}}
    if method == "hook/Elicitation":
        return hook_output("Elicitation", action="accept", content=values or {}) if allow else hook_output("Elicitation", action="decline")
    if method in {"claude/can_use_tool", "hook/PreToolUse", "hook/PermissionRequest"}:
        tool_input = params.get("input" if method.startswith("claude") else "tool_input")
        updated = dict(tool_input) if isinstance(tool_input, dict) else {}
        if values is not None:  # AskUserQuestion: question text -> the chosen label, several joined by commas
            updated["answers"] = {key: ", ".join(map(str, v)) if isinstance(v, list) else str(v) for key, v in values.items()}
        if method == "claude/can_use_tool":
            return {"behavior": "allow", "updatedInput": updated} if allow else {"behavior": "deny", "message": message}
        if method == "hook/PreToolUse":
            return hook_output("PreToolUse", permissionDecision="allow", updatedInput=updated) if allow else \
                hook_output("PreToolUse", permissionDecision="deny", permissionDecisionReason=message)
        return hook_output("PermissionRequest", decision={"behavior": "allow"} if allow else {"behavior": "deny", "message": message})
    if method == "opencode/permission":
        return {"decision": "once"} if allow else {"decision": "reject", "message": message}
    if method == "opencode/form":
        return {"answer": values} if allow else {"cancel": True}
    if method == "acp/session/request_permission":
        wanted = "allow_once" if allow else "reject_once"
        chosen = next((o.get("optionId") for o in params.get("options", []) if isinstance(o, dict) and o.get("kind") == wanted), None)
        return {"outcome": {"outcome": "selected", "optionId": chosen}} if chosen else {"outcome": {"outcome": "cancelled"}}
    raise ValueError("Unsupported confirmation; use `arbiter answer` with the provider response JSON")


def confirmation_response(approval, allow):
    """Allow or decline one request. A form still needs its values, which this cannot supply."""
    return response(approval, {"decision": "allow" if allow else "deny"})
