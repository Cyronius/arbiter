// Drives Arbiter's OpenCode plugin against a real Arbiter daemon with a stand-in for the plugin
// context. Usage: node opencode_plugin_driver.mjs <plugin index.js> <project directory>
// Reads one JSON scenario step per line on stdin and prints one JSON result per line.
import { createInterface } from "node:readline"
import { pathToFileURL } from "node:url"

const [pluginPath, directory] = process.argv.slice(2)
const plugin = (await import(pathToFileURL(pluginPath).href)).default

if (process.env.FAKE_OPENCODE_HEARTBEAT_MS) {
  const interval = globalThis.setInterval
  globalThis.setInterval = (callback, delay) => interval(callback, Math.min(delay, Number(process.env.FAKE_OPENCODE_HEARTBEAT_MS)))
}

const hooks = {}
const record = { replies: [], prompts: [], mcp: {}, storage: {} }
const queue = []
let wake = null

const register = (name) => async (event, callback) => {
  hooks[`${name}.${event}`] = callback
  return { dispose: async () => {} }
}

const ctx = {
  app: { version: process.env.FAKE_OPENCODE_VERSION ?? "2.4.2" },
  location: { directory },
  session: {
    hook: register("session"),
    prompt: async (input) => void record.prompts.push(input),
  },
  permission: {
    hook: register("permission"),
    reply: async (input) => void record.replies.push(input),
  },
  shell: { hook: register("shell") },
  tool: { hook: register("tool") },
  mcp: { transform: async (callback) => callback({ set: (name, config) => (record.mcp[name] = config) }) },
  storage: {
    get: async (key) => record.storage[key],
    set: async (key, value) => void (record.storage[key] = value),
  },
  event: {
    subscribe: ({ signal }) => ({
      async *[Symbol.asyncIterator]() {
        while (!signal.aborted) {
          if (queue.length) yield queue.shift()
          else await new Promise((resolve) => (wake = resolve))
        }
      },
    }),
  },
}

const cleanup = await plugin.setup(ctx)
const settle = () => new Promise((resolve) => setTimeout(resolve, 150))

async function step(input) {
  if (input.do === "event") {
    queue.push({ type: input.type, location: { directory: input.directory ?? directory }, data: input.data })
    wake?.()
    await settle()
    return { ok: true }
  }
  if (input.do === "hook") {
    const callback = hooks[input.name]
    if (!callback) return { missing: input.name }
    const event = structuredClone(input.event)
    await callback(event)
    return { event }
  }
  if (input.do === "wait") {
    // Until the plugin has delivered `count` permission replies, or two seconds pass.
    for (let i = 0; i < 40 && record.replies.length < input.count; i++) await new Promise((resolve) => setTimeout(resolve, 50))
    return { replies: record.replies }
  }
  if (input.do === "record") return { ...record, hooks: Object.keys(hooks).sort(), id: plugin.id }
  if (input.do === "stop") {
    cleanup?.()
    wake?.()
    return { stopped: true }
  }
  return { unknown: input.do }
}

for await (const line of createInterface({ input: process.stdin })) {
  if (!line.trim()) continue
  const input = JSON.parse(line)
  let result
  try {
    result = await step(input)
  } catch (error) {
    result = { error: String(error?.message ?? error) }
  }
  console.log(JSON.stringify(result))
  if (input.do === "stop") break
}
process.exit(0)
