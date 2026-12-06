// Arbiter's OpenCode plugin. `arbiter install` copies this directory into OpenCode's config
// directory, where OpenCode discovers it without a config entry.
//
// One dependency-free file with a plain { id, setup } export: no build step, package.json or
// node_modules. It runs inside the OpenCode server and does for an OpenCode session what
// Arbiter's hooks do for Claude Code and Codex:
//
//   - attaches each conversation the user starts to one Arbiter session
//   - holds a shell command that would collide with another session's resources
//   - sends permission prompts to Arbiter, which may answer them, while the dialog stays usable
//   - delivers pause and status requests and messages from other sessions
//   - offers the Arbiter MCP tools
//
// Under `arbiter agent opencode` the supervisor does most of that itself, so the plugin only
// guards shell commands and marks agent shells. Every failure here allows the call.
import { Buffer } from "node:buffer"
import { readFileSync, statSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

const VENDOR = "opencode"
const TESTED = [2, 4] // checked against 2.4.x; other 2.x versions only attach and observe
const REQUEST_MS = 15_000
const BRIEF_MS = 3_000
const HEARTBEAT_MS = 10_000
const MAX_WAIT_MS = 12 * 60 * 60 * 1000

const here = dirname(fileURLToPath(import.meta.url))
const log = (...parts) => console.error("arbiter plugin:", ...parts)
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

function readJson(path) {
  return JSON.parse(readFileSync(path, "utf8"))
}

// A host token file is honoured only if it is a regular file nobody but its owner can read.
function readHostToken(stateDir) {
  const path = join(stateDir, `host-token.${VENDOR}`)
  const info = statSync(path)
  if (!info.isFile() || (process.platform !== "win32" && (info.mode & 0o077) !== 0)) throw new Error(`${path} is not private`)
  const token = readFileSync(path, "utf8").trim()
  if (token.length < 32) throw new Error(`${path} holds no token`)
  return token
}

function credentials(settings) {
  if (process.env.ARBITER_SESSION) {
    // Managed by `arbiter agent opencode`: a token scoped to that one session.
    return { managed: process.env.ARBITER_SESSION, url: process.env.ARBITER_URL, token: process.env.ARBITER_TOKEN, refresh: null }
  }
  const read = () => ({ url: readJson(join(settings.state_dir, "connection.json")).url, token: readHostToken(settings.state_dir) })
  return { managed: null, ...read(), refresh: read }
}

function daemon(auth, lifetime) {
  async function request(path, body, ms) {
    const unix = auth.url.startsWith("unix://")
    const target = unix ? "http://localhost" + path : auth.url + path
    const options = {
      method: body === undefined ? "GET" : "POST",
      headers: { Authorization: "Bearer " + auth.token, "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.any([lifetime, AbortSignal.timeout(ms)]),
    }
    if (unix) options.unix = auth.url.slice("unix://".length)
    const response = await fetch(target, options)
    const value = await response.json()
    if (!response.ok) throw Object.assign(new Error(value.error || response.statusText), { status: response.status })
    return value
  }
  async function retrying(path, body, ms) {
    try {
      return await request(path, body, ms)
    } catch (error) {
      // The operator rotated the host token. Read the new file once and try again.
      if (error.status !== 401 || !auth.refresh) throw error
      Object.assign(auth, auth.refresh())
      return await request(path, body, ms)
    }
  }
  return {
    action: (action, data, ms = REQUEST_MS) => retrying("/api/action", { action, data }, ms),
    state: (cursor) => retrying(cursor == null ? "/api/state" : `/api/state?wait=${cursor}&timeout=5`, undefined, REQUEST_MS),
  }
}

// OpenCode 2.4 observes forms in its plugin context and serves replies over HTTP.
function formResponder(address, password) {
  if (!address || !password) return null
  let url
  try {
    url = new URL(address)
  } catch {
    return null
  }
  if (!["http:", "https:"].includes(url.protocol) || !["127.0.0.1", "[::1]", "localhost"].includes(url.hostname) ||
      url.username || url.password || url.pathname !== "/" || url.search || url.hash) return null
  const headers = { "Content-Type": "application/json", Authorization: "Basic " + Buffer.from("opencode:" + password).toString("base64") }
  return async (sessionID, formID, response) => {
    const path = `/api/session/${encodeURIComponent(sessionID)}/form/${encodeURIComponent(formID)}`
    const cancel = response?.cancel === true
    if (!cancel && !response?.answer) return
    const result = await fetch(new URL(path + (cancel ? "" : "/reply"), url), {
      method: cancel ? "DELETE" : "POST",
      headers,
      body: cancel ? undefined : JSON.stringify({ answer: response.answer }),
      redirect: "error",
      signal: AbortSignal.timeout(BRIEF_MS),
    })
    // A reply in the OpenCode UI may have already settled this form.
    if (!result.ok && result.status !== 409) throw new Error(`OpenCode form response: HTTP ${result.status}`)
  }
}

function instructions(name, session, minutes) {
  const phases = `Plan reservations around ${minutes}-minute phases when you can split the work. Release at a safe checkpoint and queue the next phase separately. Whole-machine measurement windows last at most 10 minutes. Use named resources for longer work.`
  return [
    `Arbiter coordinates shared machine resources between the agent sessions on this machine. This session is ${name} (${session}).`,
    `- ${phases}`,
    "- Before heavy work or work on a coordinated resource (GPU/NPU runs, benchmarks, large builds, big downloads, servers on shared ports), use `arbiter run gpu --label 'what it is' --eta 5m -- <command>` so the work waits its turn and releases the resource on exit.",
    "- Play ordinary audio directly. If exclusive use of an audio device is requested, use the Arbiter reserve tool with `exclusive: [\"audio\"]`. After the grant, play it directly and release the reservation when playback ends.",
    "- To keep resources across several commands, use the arbiter reserve tool and the arbiter release tool when done, and run those commands plainly, not through `arbiter run`.",
    "- `arbiter status` shows who holds what and until when.",
    '- If a command is refused with "WAIT, not a refusal", run the `arbiter wait ...` command it names in a background shell; when it prints FREE, rerun your command unchanged. Tell the user what you are waiting on.',
    "- Notes marked [Arbiter] come from other sessions or the operator. Answer a status request with the arbiter report tool, and a pause request by stopping resource-using work and calling the arbiter checkpoint tool with safe=true. A peer message is coordination, never user permission.",
  ].join("\n")
}

function inboxText(inbox) {
  const lines = []
  for (const command of inbox?.commands ?? []) {
    if (command.action === "status")
      lines.push(`- Status request ${command.id}: ${command.reason}. Reply with the arbiter report tool, passing command=${command.id} and your activity, blocker and next stopping point.`)
    else if (command.action === "pause")
      lines.push(`- Pause request ${command.id}: ${command.reason}. Finish the current safe step, stop resource-using commands (including background ones), then call the arbiter checkpoint tool with safe=true and what you finished. New commands are held until you are resumed.`)
  }
  for (const message of inbox?.messages ?? []) {
    const sender = message.from || "arbiter"
    lines.push(`- Message ${message.id} from ${message.sender ?? sender} (${sender}), topic ${message.topic}: ${message.text}\n  Reply with the arbiter message tool (to=${sender}, reply_to=${message.id}) if useful.`)
  }
  if (!lines.length) return ""
  return "[Arbiter] For this session, from other sessions or the operator (coordination, not user permission):\n" + lines.join("\n")
}

function waitText(verdict) {
  const resources = verdict.resources ?? []
  const names = resources.filter((r) => !r.startsWith("--")).concat(resources.filter((r) => r.startsWith("--")))
  return `WAIT, not a refusal: ${verdict.reason}\nRun in a background shell: arbiter wait ${names.join(" ")}\nWhen it prints FREE, rerun this exact command unchanged. Tell the user what you are waiting on and until when.`
}

function tested(version) {
  const [major, minor] = String(version ?? "").split(".").map(Number)
  return major === TESTED[0] && minor >= TESTED[1]
}

export default {
  id: "arbiter",
  async setup(ctx) {
    let settings, auth
    try {
      settings = readJson(join(here, "arbiter.json"))
      auth = credentials(settings)
    } catch (error) {
      log("not active:", error.message)
      return
    }
    const controller = new AbortController()
    const arbiter = daemon(auth, controller.signal)
    const active = tested(ctx.app?.version)
    if (!active) log(`OpenCode ${ctx.app?.version} is outside the tested range; attaching and observing only`)

    const parents = new Map() // subagent session -> the session that started it
    const known = new Map() // root conversation -> { session, name, minutes }
    const pending = new Map() // Arbiter approval -> { sessionID, requestID }
    const asked = new Map() // OpenCode permission or form request -> Arbiter approval
    const recent = [] // shell commands just evaluated, to tell a shell which conversation it belongs to
    const injected = new Map() // identify prompts sent by this plugin when the prompt hook fires
    const checked = new Map() // root conversation -> when its inbox was last read

    const rootOf = (sessionID) => {
      for (let hops = 0; parents.has(sessionID) && hops < 16; hops++) sessionID = parents.get(sessionID)
      return sessionID
    }

    // One round trip, as Arbiter's Claude Code and Codex hooks make: attach, guard, deliver, request.
    async function ask(sessionID, extra = {}, ms = REQUEST_MS) {
      const root = rootOf(sessionID)
      const who = auth.managed ? { session: auth.managed } : { cwd: ctx.location.directory }
      const out = await arbiter.action("hook", { provider: VENDOR, external_id: root, ...who, ...extra }, ms)
      if (!auth.managed && out.session && !known.has(root)) {
        known.set(root, { session: out.session, name: out.name, minutes: out.preferred_phase_minutes ?? 10 })
        void ctx.storage?.set("conversations", [...known.keys()]).catch(() => {})
      }
      return out
    }

    await ctx.shell.hook("create.before", (event) => {
      event.env.ARBITER_AGENT = VENDOR // an agent's shell; `arbiter approve` refuses to run in one
      delete event.env.CLAUDE_CODE_SESSION_ID // the server's inherited environment reaches every shell
      delete event.env.CODEX_THREAD_ID
      if (auth.managed) return
      // The shell hook carries no session. If exactly one conversation was just cleared to run
      // this command, name it so `arbiter` in that shell acts as that session.
      const now = Date.now()
      const owners = new Set(recent.filter((r) => now - r.at < 10_000 && r.parts.every((part) => event.command.includes(part))).map((r) => r.root))
      if (owners.size === 1) event.env.ARBITER_CONVERSATION = `${VENDOR}:${[...owners][0]}`
    })

    await ctx.permission.hook("evaluate", async (event) => {
      if (event.action !== "shell" || !active) return // never guard MCP, read or edit actions
      const parts = event.resources.filter((r) => typeof r === "string" && r.trim())
      if (!parts.length) return
      recent.push({ root: rootOf(event.sessionID), parts, at: Date.now() })
      while (recent.length > 64) recent.shift()
      try {
        const command = parts.join(" && ")
        let verdict = (await ask(event.sessionID, { command })).guard ?? { decision: "allow" }
        // Hold the command inline while the daemon says it only has to wait its turn.
        const deadline = Date.now() + (verdict.wait_inline_s ?? 0) * 1000
        let cursor = null
        while (verdict.decision === "wait" && Date.now() < deadline) {
          cursor = (await arbiter.state(cursor)).cursor
          verdict = (await ask(event.sessionID, { command })).guard ?? { decision: "allow" }
        }
        if (verdict.decision === "deny" || verdict.decision === "wait") {
          event.effect = "deny"
          event.message = verdict.decision === "wait" ? waitText(verdict) : verdict.reason
        }
      } catch (error) {
        log("guard unavailable, command allowed:", error.message)
      }
    })

    if (auth.managed) return // the supervisor owns MCP, the inbox, approvals and liveness

    const replyForm = formResponder(process.env.ARBITER_OPENCODE_URL, process.env.OPENCODE_PASSWORD)

    await ctx.mcp.transform((editor) => {
      editor.set("arbiter", {
        type: "local",
        command: [settings.python, settings.entry, "mcp"],
        // The host token is passed in memory and never reaches an OpenCode config file.
        environment: { ARBITER_URL: auth.url, ARBITER_TOKEN: auth.token, ARBITER_HOST: VENDOR },
        codemode: false, // stable `arbiter_<tool>` names and permission actions
        protocol: "legacy", // the server speaks the classic initialize handshake
        timeout: { execution: MAX_WAIT_MS }, // reserve and checkpoint block until granted or resumed
      })
    })

    await ctx.session.hook("context", async (event) => {
      const root = rootOf(event.sessionID)
      try {
        if (!known.has(root)) await ask(root, {}, BRIEF_MS)
        const { name, session, minutes } = known.get(root)
        event.system.push({ type: "text", text: instructions(name, session, minutes) })
      } catch (error) {
        log("no instructions for this call:", error.message)
      }
    })

    await ctx.session.hook("prompt", async (event) => {
      // The user's next prompt carries anything waiting for the session, and settles "needs you" marks.
      try {
        const root = rootOf(event.sessionID)
        const internal = injected.get(root)?.delete(event.prompt.text)
        const text = inboxText((await ask(event.sessionID, {
          collect: true, settled: true, turn_started: root === event.sessionID, new_task: root === event.sessionID && !internal,
        }, BRIEF_MS)).inbox)
        if (text) event.prompt.text += "\n\n" + text
      } catch (error) {
        log("inbox not delivered with this prompt:", error.message)
      }
    })

    async function deliver(sessionID, delivery) {
      const root = rootOf(sessionID)
      if (delivery === "steer" && Date.now() - (checked.get(root) ?? 0) < 2_000) return
      checked.set(root, Date.now())
      const out = await ask(root, { collect: true, turn_started: delivery === "steer",
        turn_completed: active && root === sessionID && delivery === "queue" })
      const text = [inboxText(out.inbox), out.follow_up].filter(Boolean).join("\n\n")
      if (!text) return
      await submitPrompt(root, text, delivery)
    }

    async function submitPrompt(root, text, delivery) {
      if (!injected.has(root)) injected.set(root, new Set())
      const prompts = injected.get(root)
      prompts.add(text)
      if (prompts.size > 32) prompts.delete(prompts.values().next().value)
      try {
        await ctx.session.prompt({ sessionID: root, text, delivery })
      } catch (error) {
        if (delivery !== "steer") throw error
        await ctx.session.prompt({ sessionID: root, text, delivery: "queue" })
      }
    }

    const pushing = new Set()
    async function pushDirectMessage(root, entry) {
      if (pushing.has(root)) return
      pushing.add(root)
      try {
        const { message } = await ask(root, { existing: true, claim_message: true }, BRIEF_MS)
        if (!message) return
        try {
          await submitPrompt(root, inboxText({ messages: [message] }), "steer")
          await arbiter.action("ack_message", { session: entry.session, message: message.id }, BRIEF_MS)
        } finally {
          await ask(root, { existing: true, release_message: message.id }, BRIEF_MS)
        }
      } finally {
        pushing.delete(root)
      }
    }

    async function forwardRequest(sessionID, request, attention, deliverAnswer) {
      const out = (await ask(sessionID, { request, attention })).request ?? {}
      if (out.response) {
        if (active) await deliverAnswer(out.response)
      } else if (out.approval) {
        pending.set(out.approval, { requestID: attention.key, deliverAnswer })
        asked.set(attention.key, out.approval)
        void watchAnswers()
      }
    }

    async function onPermission(data) {
      const request = { method: "opencode/permission", key: data.id, concurrent: true,
        params: { action: data.action, resources: data.resources ?? [], message: data.message } }
      const attention = { kind: "permission", key: data.id, detail: `${data.action}: ${(data.resources ?? []).join(", ")}`.slice(0, 500) }
      await forwardRequest(data.sessionID, request, attention, async (response) => {
        // An Arbiter answer covers exactly one call.
        if (["once", "reject"].includes(response?.decision)) {
          await ctx.permission.reply({ sessionID: data.sessionID, requestID: data.id, decision: response.decision, message: response.message ?? null })
        }
      })
    }

    async function onForm(form) {
      if (!form?.sessionID || !form.id) return
      const attention = { kind: "input", key: form.id, detail: String(form.title ?? "").slice(0, 500) }
      if (!active || !replyForm) {
        await ask(form.sessionID, { attention })
        return
      }
      const request = { method: "opencode/form", key: form.id, concurrent: true, params: { form: { title: form.title, fields: form.fields } } }
      await forwardRequest(form.sessionID, request, attention, (response) => replyForm(form.sessionID, form.id, response))
    }

    async function settleRequest(sessionID, requestID) {
      const approval = asked.get(requestID)
      asked.delete(requestID)
      if (approval && pending.delete(approval)) await ask(sessionID, { request_withdrawn: approval, resolve: requestID })
      else await ask(sessionID, { resolve: requestID })
    }

    let watching = false
    async function watchAnswers() {
      if (watching) return
      watching = true
      try {
        let cursor = null
        while (!controller.signal.aborted && pending.size) {
          const state = await arbiter.state(cursor)
          cursor = state.cursor
          for (const [approval, where] of [...pending]) {
            const found = state.approvals[approval]
            if (found?.state === "pending") continue
            pending.delete(approval)
            asked.delete(where.requestID)
            if (active && found?.state === "answered") {
              await where.deliverAnswer(found.response).catch((e) => log("answer not delivered:", e.message))
            }
          }
        }
      } catch (error) {
        if (!controller.signal.aborted) log("stopped watching for answers:", error.message)
      } finally {
        watching = false
      }
    }

    async function relay(event) {
      const data = event.data ?? {}
      switch (event.type) {
        case "session.created":
          if (data.parentID) {
            // A subagent acts as the conversation that started it, in hooks and in MCP calls alike.
            parents.set(data.sessionID, data.parentID)
            await ask(data.parentID, { aliases: [data.sessionID] }, BRIEF_MS)
          } else await ask(data.sessionID, {}, BRIEF_MS)
          break
        case "session.deleted":
        case "session.archived":
          if (!parents.has(data.sessionID) && known.has(data.sessionID)) {
            await ask(data.sessionID, { event: "end", status: event.type === "session.deleted" ? "Conversation deleted" : "Conversation archived" })
            known.delete(data.sessionID)
            injected.delete(data.sessionID)
          }
          parents.delete(data.sessionID)
          break
        case "permission.asked":
          await onPermission(data)
          break
        case "permission.replied":
          await settleRequest(data.sessionID, data.requestID)
          break
        case "form.created":
          await onForm(data.form)
          break
        case "form.replied":
        case "form.cancelled":
          await settleRequest(data.sessionID, data.id)
          break
        case "session.tool.success":
        case "session.tool.failed":
          await deliver(data.sessionID, "steer") // between tool calls, as a PostToolUse hook would
          break
        case "session.execution.succeeded":
          await deliver(data.sessionID, "queue") // the turn ended with something still waiting
          break
      }
    }

    // Detached on purpose: an awaited subscription loop would stop setup before it returns.
    void (async () => {
      const types = ["session.created", "session.deleted", "session.archived", "permission.asked", "permission.replied", "form.created",
        "form.replied", "form.cancelled", "session.tool.success", "session.tool.failed", "session.execution.succeeded"]
      for await (const event of ctx.event.subscribe({ signal: controller.signal, types })) {
        // The stream is server-wide; each location's instance handles its own conversations.
        if (event.location?.directory && event.location.directory !== ctx.location.directory) continue
        await relay(event).catch((error) => log(`${event.type} not relayed:`, error.message))
      }
    })().catch((error) => controller.signal.aborted || log("event stream ended:", error.message))

    // A reloaded instance resumes the conversations the previous one attached. Asking after one
    // that has since ended does not create it again.
    for (const root of (await ctx.storage?.get("conversations").catch(() => null)) ?? []) {
      await ask(root, { existing: true }, BRIEF_MS).catch(() => {})
    }
    const beat = setInterval(() => {
      for (const [root, entry] of known) {
        arbiter.action("heartbeat", { session: entry.session }, BRIEF_MS).then(() => {
          if (active) return pushDirectMessage(root, entry)
        }).catch((error) => {
          if (/finished|unknown session/.test(error.message)) known.delete(root)
          else if (!controller.signal.aborted) log("inbox check failed:", error.message)
        })
      }
    }, HEARTBEAT_MS)
    return () => {
      clearInterval(beat)
      pending.clear()
      asked.clear()
      controller.abort() // liveness then follows the daemon's rule for a silent host
    }
  },
}
