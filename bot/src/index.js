// Owner: A
// Entry point: connects the bot to the server and exposes the HTTP bridge
// for the Python agent (docs/interface.md §1).
//
// Usage: node src/index.js     (from bot/, or: npm start)
// Reads MC_HOST, MC_PORT, BOT_BRIDGE_PORT from ../.env and settings from ../configs/game.yaml.

const fs = require('node:fs')
const http = require('node:http')
const path = require('node:path')
const mineflayer = require('mineflayer')
const { pathfinder } = require('mineflayer-pathfinder')
const { observe } = require('./observe')
const { execute } = require('./execute')
const { setupMovements } = require('./primitives')
const { createPerception } = require('./perception')
const { createBody } = require('./body')

const ROOT = path.resolve(__dirname, '..', '..')

// --- config -----------------------------------------------------------------

const envFile = path.join(ROOT, '.env')
if (fs.existsSync(envFile)) process.loadEnvFile(envFile)

// Minimal reader for the flat "key: value" lines in configs/game.yaml.
function readGameConfig () {
  const cfg = {}
  const text = fs.readFileSync(path.join(ROOT, 'configs', 'game.yaml'), 'utf8')
  for (const line of text.split(/\r?\n/)) { // \r: a Windows checkout
    const m = line.match(/^([a-z_]+):\s*(.*?)\s*(#.*)?$/)
    if (m) cfg[m[1]] = m[2].replace(/^"(.*)"$/, '$1')
  }
  return cfg
}

const game = readGameConfig()
const MC_HOST = process.env.MC_HOST || 'localhost'
const MC_PORT = Number(process.env.MC_PORT || 25565)
const BRIDGE_PORT = Number(process.env.BOT_BRIDGE_PORT || 3000)
// 127.0.0.1 on the host. Inside the sandbox it is 0.0.0.0, and Docker publishes it on the host's 127.0.0.1 only.
const BRIDGE_HOST = process.env.BRIDGE_HOST || '127.0.0.1'
const OBSERVE_RADIUS = Number(game.observe_radius || 16)
const TIMEOUT_MS = Number(game.program_timeout_seconds || 60) * 1000
const USERNAME = process.env.BOT_USERNAME || 'CraftMindBot'
// Where perception memory is kept between bot restarts, and which world it belongs to.
const STATE_DIR = process.env.BOT_STATE_DIR || null
const WORLD_TAG = process.env.WORLD_TAG || null
const MEMORY_FILE = STATE_DIR && WORLD_TAG ? path.join(STATE_DIR, `memory-${WORLD_TAG}.json`) : null

// --- bot --------------------------------------------------------------------

let connected = false
let busy = false
let perception = null
let body = null

const bot = mineflayer.createBot({
  host: MC_HOST,
  port: MC_PORT,
  username: USERNAME,
  auth: 'offline',
  version: process.env.MC_VERSION || game.minecraft_version // MC_VERSION: scripts/play.py --mc-version
})
bot.loadPlugin(pathfinder)

// Mineflayer 4.39 bug: it sets bot.oxygenLevel from the air of ANY entity (entities.js, 'air_supply'),
// so a fish, squid, axolotl or drowning mob nearby made the bot "run out of air" on dry land: the swim
// reflex then took control (the bot couldn't walk) and programs were stopped. Track only the bot's own air
// (entity metadata index 1, in ticks: 300 = full) and ignore Mineflayer's writes.
let ownAir = 20
Object.defineProperty(bot, 'oxygenLevel', { get: () => ownAir, set: () => {}, configurable: true })
bot._client.on('entity_metadata', (packet) => {
  if (!bot.entity || packet.entityId !== bot.entity.id) return
  const air = packet.metadata.find((m) => m.key === 1)
  if (air && typeof air.value === 'number') ownAir = Math.round(air.value / 15)
})
bot.on('respawn', () => { ownAir = 20 })

bot.once('spawn', () => {
  connected = true
  setupMovements(bot)
  perception = createPerception(bot, { radius: OBSERVE_RADIUS })
  if (MEMORY_FILE) console.log(`[perception] loaded ${perception.load(MEMORY_FILE, WORLD_TAG)} remembered blocks for ${WORLD_TAG}`)
  perception.scan()
  body = createBody(bot, { perception })
  console.log(`[bot] spawned as ${USERNAME} on ${MC_HOST}:${MC_PORT} (Minecraft ${bot.version})`)
})
// Deaths and damage while no program runs (e.g. while the LLM is thinking) are reported
// at the start of the next Result, so the agent never misses them. The body keeps that queue.
let idleHealth = null
bot.on('health', () => {
  if (busy || !body) { idleHealth = bot.health; return }
  if (idleHealth !== null && bot.health < idleHealth) body.pushIdle('damage', `health ${Math.round(idleHealth)} -> ${Math.round(bot.health)}`)
  idleHealth = bot.health
})
bot.on('death', () => { if (!busy && body) body.pushIdle('death', 'Bot died') })
bot.on('messagestr', (msg, position) => { if (!busy && body && position !== 'game_info') body.pushIdle('chat', msg) })
bot.on('kicked', (reason) => { connected = false; console.error('[bot] kicked:', reason) })
bot.on('end', (reason) => { connected = false; console.error('[bot] disconnected:', reason) })
bot.on('error', (err) => console.error('[bot] error:', err.message))

// --- HTTP bridge ------------------------------------------------------------

const MAX_BODY = 1024 * 1024

function readJson (req) {
  return new Promise((resolve, reject) => {
    let size = 0
    const chunks = []
    req.on('data', (c) => {
      size += c.length
      if (size > MAX_BODY) { reject(new Error('Request body too large')); req.destroy() } else chunks.push(c)
    })
    req.on('end', () => {
      try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')) } catch { reject(new Error('Body is not valid JSON')) }
    })
    req.on('error', reject)
  })
}

async function handleExecute (req, res) {
  if (busy) return send(res, 409, { error: 'Another program is still running' })
  let action
  try { action = await readJson(req) } catch (err) { return send(res, 400, { error: err.message }) }
  if (typeof action.code !== 'string') return send(res, 400, { error: 'Body must have a "code" string' })
  busy = true
  try {
    console.log(`[execute] ${action.task || '(no task)'}`)
    const earlier = body ? body.takeIdleEvents() : []
    // The game's program_timeout_seconds is the most a program may run; the agent may ask for less.
    if (!(Number(action.timeout_ms) > 0) || Number(action.timeout_ms) > TIMEOUT_MS) action.timeout_ms = TIMEOUT_MS
    const { status, body: result } = await execute(bot, action, { timeoutMs: TIMEOUT_MS, radius: OBSERVE_RADIUS, earlierEvents: earlier, perception, body })
    console.log(`[execute] -> ${result.success ? 'success' : result.error.type} in ${result.duration_ms} ms`)
    return send(res, status, result)
  } finally {
    busy = false
    idleHealth = bot.health
  }
}

// POST /rest {until: 'day' | 'healed', max_ms}: the body digs in and waits (docs/interface.md §1).
// Not a program: it runs no generated code and uses no attempts.
async function handleRest (req, res) {
  if (busy) return send(res, 409, { error: 'Another program is still running' })
  let ask
  try { ask = await readJson(req) } catch (err) { return send(res, 400, { error: err.message }) }
  const until = ask.until === 'healed' ? 'healed' : 'day'
  const maxMs = Math.min(Math.max(Number(ask.max_ms) || 60000, 1000), 600000)
  busy = true
  try {
    console.log(`[rest] until ${until} (max ${Math.round(maxMs / 1000)} s)`)
    const out = await body.rest(until, maxMs)
    console.log(`[rest] -> ${out.reason}`)
    return send(res, 200, { ...out, events: body.takeIdleEvents(), observation: observe(bot, { radius: OBSERVE_RADIUS, perception }) })
  } finally {
    busy = false
    idleHealth = bot.health
  }
}

function send (res, status, body) {
  res.writeHead(status, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify(body))
}

const server = http.createServer(async (req, res) => {
  const url = req.url.split('?')[0]
  try {
    if (req.method === 'GET' && url === '/health') {
      return send(res, 200, { ok: true, connected, busy, body: body ? body.state() : null, body_enabled: body ? body.enabled() : null, known_blocks: perception ? perception.size() : 0, scan_ms: perception ? perception.lastScanMs() : null })
    }
    if (!connected) {
      return send(res, 503, { error: 'Bot is not connected to the Minecraft server' })
    }
    if (req.method === 'GET' && url === '/observe') {
      return send(res, 200, observe(bot, { radius: OBSERVE_RADIUS, perception }))
    }
    if (req.method === 'POST' && url === '/execute') {
      return await handleExecute(req, res)
    }
    if (req.method === 'POST' && url === '/rest') {
      return await handleRest(req, res)
    }
    if (req.method === 'POST' && url === '/body') {
      // {enabled: bool}: turn the reactive body on or off for this run (docs/interface.md §1).
      let ask
      try { ask = await readJson(req) } catch (err) { return send(res, 400, { error: err.message }) }
      if (!body) return send(res, 503, { error: 'The body is not ready yet' })
      body.setEnabled(ask.enabled !== false)
      console.log(`[body] ${body.enabled() ? 'on' : 'off'}`)
      return send(res, 200, { enabled: body.enabled() })
    }
    return send(res, 404, { error: `No route ${req.method} ${url}` })
  } catch (err) {
    console.error('[bridge] error:', err)
    return send(res, 500, { error: err.message })
  }
})

// Local only: generated code runs through this bridge, so never expose it beyond this machine.
server.listen(BRIDGE_PORT, BRIDGE_HOST, () => {
  console.log(`[bridge] listening on http://${BRIDGE_HOST}:${BRIDGE_PORT}`)
})

// Save memory every minute too, in case the bot is killed instead of stopped.
setInterval(() => { if (perception && MEMORY_FILE && !busy) perception.save(MEMORY_FILE, WORLD_TAG) }, 60000)

// Generated code can leave stray promises behind; log them instead of crashing the bridge.
process.on('unhandledRejection', (err) => console.error('[bridge] unhandled rejection:', err && err.message))

function shutdown () {
  if (perception && MEMORY_FILE) perception.save(MEMORY_FILE, WORLD_TAG)
  server.close()
  bot.quit()
  setTimeout(() => process.exit(0), 500)
}
process.on('SIGINT', shutdown)
process.on('SIGTERM', shutdown)
