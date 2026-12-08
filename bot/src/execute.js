// Owner: A
// Runs generated programs with a timeout and returns result + new observation
// (docs/interface.md §3 and §4).
//
// NOTE: node:vm limits which names the code can see, but it is NOT a security
// boundary. Real isolation comes from running the bot inside the Docker sandbox.

const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const { Vec3 } = require('vec3')
const { observe, inventoryCounts, SCHEMA_VERSION } = require('./observe')
const { makePrimitives, PrimitiveError, ProgramStopped } = require('./primitives')

const MAX_EVENTS = 200
const SKILLS_DIR = path.resolve(__dirname, '..', '..', 'skills', 'library')

function inventoryDelta (before, after) {
  const delta = {}
  for (const name of new Set([...Object.keys(before), ...Object.keys(after)])) {
    const d = (after[name] || 0) - (before[name] || 0)
    if (d !== 0) delta[name] = d
  }
  return delta
}

// Line numbers in the stack refer to the `code` string because of filename/lineOffset below.
function describeError (err, reason) {
  if (reason === 'Timeout' || reason === 'Death' || reason === 'Disconnected' || reason === 'Interrupted') {
    const message = {
      Timeout: null, // filled in by caller
      Interrupted: null, // filled in by caller
      Death: 'The bot died during the program. The task counts as failed.',
      Disconnected: 'The bot lost its connection to the server.'
    }[reason]
    return { type: reason, message, line: null, stack: null }
  }
  if (!(err instanceof Error) && !(err && err.stack)) {
    return { type: 'RuntimeError', message: `Program threw a non-Error value: ${String(err)}`, line: null, stack: null }
  }
  const stack = String(err.stack || '')
  const match = stack.match(/code:(\d+)/)
  const codeFrames = stack.split('\n').filter((l) => l.includes('code:'))
  let type = 'RuntimeError'
  if (err instanceof PrimitiveError || err.name === 'PrimitiveError') type = 'PrimitiveError'
  else if (err.name === 'SyntaxError') type = 'SyntaxError'
  return {
    type,
    message: err.message,
    line: match ? Number(match[1]) : null,
    stack: [`${err.name}: ${err.message}`, ...codeFrames].join('\n')
  }
}

function loadSkills (context, log) {
  if (!fs.existsSync(SKILLS_DIR)) return
  for (const file of fs.readdirSync(SKILLS_DIR).filter((f) => f.endsWith('.js')).sort()) {
    const src = fs.readFileSync(path.join(SKILLS_DIR, file), 'utf8')
    try {
      new vm.Script(src, { filename: `skill:${file}` }).runInContext(context, { timeout: 1000 })
    } catch (err) {
      log(`skill ${file} failed to load: ${err.message}`)
    }
  }
}

/**
 * Run one Action. Returns { status, body } where body is a Result (§4).
 * opts: { timeoutMs, radius }
 */
async function execute (bot, action, opts) {
  const started = Date.now()
  // Events from before this program (deaths/damage while idle) come first, at t_ms 0.
  const events = (opts.earlierEvents || []).map((e) => ({ t_ms: 0, type: e.type, text: e.text }))
  const diedBefore = events.some((e) => e.type === 'death')
  const pushEvent = (type, text) => {
    if (events.length < MAX_EVENTS) events.push({ t_ms: Date.now() - started, type, text: String(text).slice(0, 500) })
  }
  const log = (...args) => pushEvent('log', args.map((a) => (typeof a === 'string' ? a : JSON.stringify(a))).join(' '))

  const timeoutMs = Number(action.timeout_ms) > 0 ? Number(action.timeout_ms) : opts.timeoutMs
  const body = opts.body || null
  const ctx = { aborted: false, reason: null, openWindow: null, log, body, deadline: started + timeoutMs, interruptText: null, task: String(action.task || '') }
  let abortProgram
  const aborted = new Promise((resolve, reject) => { abortProgram = reject })
  aborted.catch(() => {})

  function abort (reason) {
    if (ctx.aborted) return
    ctx.aborted = true
    ctx.reason = reason
    // Stop everything the bot might be doing.
    try { bot.pathfinder.stop(); bot.pathfinder.setGoal(null) } catch {}
    try { bot.stopDigging() } catch {}
    try { bot.clearControlStates() } catch {}
    try { bot.deactivateItem() } catch {}
    try { if (ctx.openWindow) ctx.openWindow.close() } catch {}
    abortProgram(new ProgramStopped(reason))
  }

  // ---- the body: survives alongside the program, and stops it in an emergency (body.js) ----
  if (body) {
    await body.programStarting()
    body.setProgram({
      event: pushEvent,
      interrupt: (why) => { ctx.interruptText = why; pushEvent('interrupt', `program stopped: ${why}`); abort('Interrupted') }
    })
  }

  // ---- event listeners for the duration of the program ---------------------
  let lastHealth = bot.health
  const onMessage = (msg, position) => { if (position !== 'game_info') pushEvent('chat', msg) }
  const onHealth = () => {
    if (bot.health < lastHealth) pushEvent('damage', `health ${Math.round(lastHealth)} -> ${Math.round(bot.health)}`)
    lastHealth = bot.health
  }
  let respawned = null
  const onDeath = () => {
    pushEvent('death', 'Bot died')
    respawned = new Promise((resolve) => {
      const t = setTimeout(resolve, 15000)
      bot.once('spawn', () => { clearTimeout(t); pushEvent('respawn', 'Bot respawned'); resolve() })
    })
    abort('Death')
  }
  const onKicked = (reason) => { pushEvent('kicked', typeof reason === 'string' ? reason : JSON.stringify(reason)); abort('Disconnected') }
  const onEnd = () => abort('Disconnected')
  bot.on('messagestr', onMessage)
  bot.on('health', onHealth)
  bot.on('death', onDeath)
  bot.on('kicked', onKicked)
  bot.on('end', onEnd)

  const before = inventoryCounts(bot)
  let error = null
  let timer

  try {
    // ---- build the program's world: only the names in docs/interface.md §3 ----
    const P = opts.perception
    // Like a player: block searches only see blocks the bot has seen, and blockAt only answers for
    // remembered blocks or blocks within reach (~4.5 blocks of the eyes).
    const seenBlockAt = (pos, extra) => {
      if (!pos) return null
      const b = bot.blockAt(pos, extra)
      if (!b) return null
      const eye = bot.entity.position.offset(0, 1.62, 0)
      if (b.position.offset(0.5, 0.5, 0.5).distanceTo(eye) <= 4.5) return b
      return P.knows(b.position) ? b : null
    }
    // bot.world is the raw chunk data (x-ray), so generated code can't use it.
    const overrides = P ? { findBlock: P.findBlock, findBlocks: P.findBlocks, blockAt: seenBlockAt, world: undefined } : {}
    const guardedBot = new Proxy(bot, {
      get (target, prop) {
        if (ctx.aborted) throw new ProgramStopped(ctx.reason)
        if (prop in overrides) return overrides[prop]
        const value = Reflect.get(target, prop)
        return typeof value === 'function' ? value.bind(target) : value
      }
    })
    const context = vm.createContext({
      bot: guardedBot,
      mcData: bot.registry,
      Vec3,
      log,
      console: { log, info: log, warn: log, error: log },
      ...makePrimitives(bot, ctx, opts.perception)
    }, { codeGeneration: { strings: false, wasm: false } })
    loadSkills(context, log)

    const code = String(action.code || '')
    // lineOffset -1 so line 1 of `code` is reported as code:1.
    const script = new vm.Script(`(async () => {\n${code}\n})()`, { filename: 'code', lineOffset: -1 })
    timer = setTimeout(() => abort('Timeout'), timeoutMs)
    const program = script.runInContext(context, { timeout: Math.min(timeoutMs, 5000) })
    program.catch(() => {}) // it may reject after we stop waiting
    await Promise.race([program, aborted])
  } catch (err) {
    if (err instanceof ProgramStopped || ctx.aborted) {
      error = describeError(err, ctx.reason)
      if (ctx.reason === 'Timeout') error.message = `Program exceeded ${timeoutMs} ms and was stopped. Progress so far is kept; continue from the current state.`
      if (ctx.reason === 'Interrupted') {
        error.message = `Program stopped early because ${ctx.interruptText}. The bot's body dealt with it ` +
          '(fought, ran away or swam up; see the reflex events). The code was not wrong: continue from the current state.'
      }
    } else if (err && err.code === 'ERR_SCRIPT_EXECUTION_TIMEOUT') {
      // A synchronous loop (e.g. while(true){}) before the first await.
      error = { type: 'Timeout', message: 'Program ran a blocking loop without await and was stopped.', line: null, stack: null }
      ctx.aborted = true
      ctx.reason = 'Timeout'
    } else {
      error = describeError(err, null)
    }
  } finally {
    clearTimeout(timer)
    if (!ctx.aborted) {
      ctx.aborted = true // anything the program left running now stops at its next bot access
      ctx.reason = 'finished'
      try { bot.pathfinder.setGoal(null) } catch {}
    }
  }

  if (body) body.setProgram(null)
  // After an emergency, let the body finish dealing with it, so the observation shows how it ended.
  if (ctx.reason === 'Interrupted' && body) await body.settle(15000)

  // After a death the bot respawns automatically; wait for it before observing.
  if (ctx.reason === 'Death') {
    await respawned
    await bot.waitForTicks(5).catch(() => {})
  }

  bot.off('messagestr', onMessage)
  bot.off('health', onHealth)
  bot.off('death', onDeath)
  bot.off('kicked', onKicked)
  bot.off('end', onEnd)

  if (!error && diedBefore) {
    // The bot died between programs; the task can't be trusted (inventory was dropped).
    error = { type: 'Death', message: 'The bot died before this program started (while idle). The task counts as failed.', line: null, stack: null }
  }
  const result = {
    schema_version: SCHEMA_VERSION,
    success: error === null,
    timed_out: ctx.reason === 'Timeout',
    duration_ms: Date.now() - started,
    error,
    events,
    inventory_delta: {},
    observation: null
  }
  if (ctx.reason === 'Disconnected') return { status: 503, body: result }
  await bot.waitForTicks(4).catch(() => {}) // let the server's inventory/world updates arrive
  result.inventory_delta = inventoryDelta(before, inventoryCounts(bot))
  result.observation = observe(bot, { radius: opts.radius, perception: opts.perception })
  return { status: 200, body: result }
}

module.exports = { execute }
