// Owner: A
// The bot's "body": an always-on layer that keeps it alive and busy, like a player on autopilot.
// The LLM decides WHAT to do (programs); the body handles staying alive WHILE doing it.
//
// Runs every 4 ticks, during programs AND between them:
//   0. Low on air: swim up and head for dry land (a takeover, before anything else).
//   1. Emergencies (lava, drowning, a creeper close, low health in a fight, surrounded, a fight that
//      drags on): if a program runs, it is INTERRUPTED (stopped) so the agent can rethink.
//   2. Danger: fight a visible hostile mob close by (chasing it if needed), or run away when health
//      is low, it is a creeper, or there are too many. During a program this is a TAKEOVER: the
//      program's movement/digging pauses, and primitives retry their action once the body hands back.
//      Creepers are noticed at 10 blocks; within 7 the bot SPRINTS straight away (no route planning).
//      With health 10 or less it doesn't fight: it runs, then digs in and covers up (hides).
//   3. Hunger: eat the best food in the inventory when food is low, and whenever hurt with food under 18
//      (health only regenerates at food 18+), also a short takeover.
//   4. Between programs only (while the LLM thinks):
//      - float in water (holding jump),
//      - hide (dig a 3-deep hole and cover it): at night on the surface when in danger, when weak with
//        mobs around (any time), and while the agent asks it to rest (rest(): wait for day or to heal),
//      - small chores: hunt a visible animal when hungry with no food, pick up dropped items close by,
//        mine valuable ore within reach, look at mobs.
//   5. World events for the agent: night/day, a tool broke, inventory full.
// Uses only what the bot can see (perception.canSee), never mobs behind walls.

const { goals } = require('mineflayer-pathfinder')
const { Vec3 } = require('vec3')
const { VALUABLE_ORES } = require('./primitives')

const WEAPONS = ['netherite_sword', 'diamond_sword', 'iron_sword', 'stone_sword', 'golden_sword', 'wooden_sword',
  'netherite_axe', 'diamond_axe', 'iron_axe', 'stone_axe', 'golden_axe', 'wooden_axe',
  // No sword or axe: a pickaxe or shovel still hits harder than a fist (stone pickaxe 3, fist 1)
  'netherite_pickaxe', 'diamond_pickaxe', 'iron_pickaxe', 'stone_pickaxe', 'golden_pickaxe', 'wooden_pickaxe',
  'netherite_shovel', 'diamond_shovel', 'iron_shovel', 'stone_shovel', 'golden_shovel', 'wooden_shovel']
const RANGED = new Set(['skeleton', 'stray', 'bogged', 'pillager', 'witch', 'blaze', 'drowned'])
const BAD_FOOD = new Set(['rotten_flesh', 'spider_eye', 'poisonous_potato', 'pufferfish', 'suspicious_stew', 'chorus_fruit', 'chicken'])
const FOOD_ANIMALS = new Set(['cow', 'pig', 'sheep', 'chicken', 'rabbit', 'mooshroom'])
const TOOL = /_(pickaxe|axe|shovel|hoe|sword)$|^(shears|flint_and_steel|fishing_rod)$/
const COVER_BLOCKS = ['dirt', 'cobblestone', 'cobbled_deepslate', 'andesite', 'diorite', 'granite', 'tuff', 'netherrack', 'stone', 'sand', 'gravel']
const FALLING = /(^sand$|^red_sand$|^gravel$|concrete_powder$)/

const REACH = 3.2
const NOTICE = 6 // melee mobs this close get fought
const FLEE_RADIUS = 12 // keep running until threats are this far
const WEAK_HEALTH = 10 // at or below: don't fight, run and hide
const CREEPER_NOTICE = 10 // creepers matter from this far
const CREEPER_SPRINT = 7 // closer than this: sprint straight away, and stop a program
const HIDE_GAP_MELEE = 8 // weak: dig in only with a melee mob at least this far (sprint away first)
const CLOSE_SPRINT = 6 // any mob this close when fleeing: sprint straight away (zombies outrun a walking, route-planning bot)
const HUNGRY = 14 // eat at or below this food level
const REGEN_FOOD = 18 // health only regenerates at this food level or more
const LONG_FIGHT_TICKS = 300 // 15 s
const GIVE_UP_FIGHT_TICKS = 400 // 20 s: stop chasing, ignore that mob for a while

function createBody (bot, { perception }) {
  let program = null // while a program runs: { interrupt(why), event(type, text) }
  let interrupted = false
  let active = null // null | 'unstuck' | 'swim' | 'fight' | 'flee' | 'eat' | 'shelter' | 'chore'
  let takeovers = 0 // counts takeovers of a program, so primitives can tell their action was cut short
  let freeWaiters = []
  let job = null // promise of a running async action (eat / shelter / chore)
  let tick = 0
  let lastAttack = -100
  let target = null
  let fightSince = 0
  let lastHurt = -1000
  let lastHealth = bot.health
  let lastChore = 0
  let lastAte = -1000
  let wasDay = null
  let fullReported = false
  let shelter = null // { pos, tick } after hiding
  let shelterTried = -10000
  let resting = null // { until: 'day' | 'healed' } while the agent waits (rest())
  let sprinting = false
  const ignore = new Map() // entity id -> tick until which it is ignored (gave up on it)
  let idleEvents = []

  const hp = () => Math.round(bot.health)
  const valuableIds = VALUABLE_ORES.map((n) => bot.registry.blocksByName[n]).filter(Boolean).map((b) => b.id)

  // ---- reporting ---------------------------------------------------------------

  function pushIdle (type, text) {
    idleEvents.push({ type, text: `(between programs) ${text}` })
    if (idleEvents.length > 50) idleEvents.shift()
  }
  function report (type, text) {
    if (program) program.event(type, text)
    else pushIdle(type, text)
  }
  function takeIdleEvents () { const out = idleEvents; idleEvents = []; return out }

  // ---- control: who moves the bot ------------------------------------------------

  function stopMoving () {
    try { bot.pathfinder.setGoal(null) } catch {}
    try { bot.stopDigging() } catch {}
  }

  // The body takes control from whatever runs (program or chore).
  function take (what) {
    if (active === what) return
    if (program && (!active || active === 'chore')) takeovers++
    active = what
    stopMoving()
    bot.setControlState('jump', false)
  }

  function stopSprint () {
    if (!sprinting) return
    sprinting = false
    for (const c of ['forward', 'sprint', 'jump']) bot.setControlState(c, false)
  }

  function release () {
    if (!active) return
    if (active === 'swim') bot.setControlState('jump', false)
    stopSprint()
    active = null
    target = null
    stopMoving()
    const waiting = freeWaiters
    freeWaiters = []
    for (const resolve of waiting) resolve()
  }

  // For primitives: wait while the body has control. `check` throws if the program was stopped meanwhile.
  async function whenFree (check) {
    while (active && active !== 'chore') {
      await new Promise((resolve) => { freeWaiters.push(resolve); setTimeout(resolve, 250) })
      if (check) check()
    }
  }

  // Run an async body action; only one at a time.
  function run (what, fn) {
    if (job) return
    if (what !== 'chore') take(what)
    else active = 'chore'
    job = (async () => {
      try { await fn() } catch (err) {
        if (process.env.BODY_DEBUG || !/aborted|interrupt|goal (was )?changed|stopped/i.test(err.message || '')) console.error(`[body] ${what}:`, err.message)
      } finally {
        job = null
        if (active === what) release()
      }
    })()
  }

  async function cancelJob (maxMs = 2000) {
    if (!job) return
    stopMoving()
    try { bot.deactivateItem() } catch {}
    const j = job
    await Promise.race([j, new Promise((resolve) => setTimeout(resolve, maxMs))])
  }

  // ---- program lifecycle (called by execute.js) --------------------------------

  async function programStarting () {
    if (active === 'chore' || active === 'shelter') { await cancelJob(); if (active === 'chore' || active === 'shelter') active = null }
    bot.setControlState('jump', false)
  }

  function setProgram (p) {
    program = p
    interrupted = false
    if (!p) bot.setControlState('jump', false)
  }

  // After an interruption: wait until the body has dealt with the danger (or maxMs pass).
  async function settle (maxMs) {
    const until = Date.now() + maxMs
    while (Date.now() < until && active && active !== 'chore') await bot.waitForTicks(5).catch(() => {})
  }

  // ---- senses ------------------------------------------------------------------

  function hostiles (radius) {
    const me = bot.entity.position
    const out = []
    for (const e of Object.values(bot.entities)) {
      if (e === bot.entity || e.type !== 'hostile' || !e.position) continue
      const d = e.position.distanceTo(me)
      // An ignored mob (the bot gave up chasing it) that is hurting the bot right now counts again: a drowned the
      // bot had given up on killed it from 14 health while it stood still (§41).
      if ((ignore.get(e.id) || 0) > tick && !(tick - lastHurt < 30 && d < 4)) continue
      if (d > radius || (perception && !perception.canSee(e))) continue
      out.push({ e, d })
    }
    return out.sort((a, b) => a.d - b.d)
  }

  const recentlyHurt = () => tick - lastHurt < 60

  // Mobs that matter now: melee mobs close by, and ranged mobs that are shooting at us.
  function threats () {
    const radius = active === 'flee' ? FLEE_RADIUS : NOTICE
    return hostiles(16).filter(({ e, d }) => {
      // An Enderman is calm until provoked (looking at it, hitting it): only a threat once it hurts the bot.
      if (e.name === 'enderman') return recentlyHurt() && d <= radius
      return d <= radius || (e.name === 'creeper' && d <= CREEPER_NOTICE) || (RANGED.has(e.name) && recentlyHurt() && d <= 16)
    })
  }

  function emergency (near) {
    if (bot.entity.isInLava) return 'the bot is in lava'
    const air = bot.oxygenLevel ?? 20
    if (air < 8) return `running out of air under water (${air}/20)`
    const creeper = near.find((t) => t.e.name === 'creeper' && t.d < CREEPER_SPRINT)
    if (creeper) return `a creeper is ${creeper.d.toFixed(1)} blocks away`
    if (near.length && bot.health <= WEAK_HEALTH) return `health is ${hp()}/20 with a ${near[0].e.name} close`
    if (near.length >= 3) return `${near.length} hostile mobs close (${[...new Set(near.map((t) => t.e.name))].join(', ')})`
    if (active === 'fight' && tick - fightSince > LONG_FIGHT_TICKS) return `still fighting after ${Math.round((tick - fightSince) / 20)} s`
    return null
  }

  // ---- fighting ----------------------------------------------------------------

  async function equipWeapon () {
    if (bot.currentWindow) return
    const held = bot.heldItem && bot.heldItem.name
    // The best weapon it has (a sword beats the pickaxe it may be mining with).
    const w = WEAPONS.map((n) => bot.inventory.items().find((i) => i.name === n)).find(Boolean)
    if (w && w.name !== held) await bot.equip(w, 'hand').catch(() => {})
  }

  function lavaNear () {
    const feet = bot.entity.position.floored()
    for (let dx = -2; dx <= 2; dx++) {
      for (let dz = -2; dz <= 2; dz++) {
        for (let dy = -1; dy <= 1; dy++) {
          const b = bot.blockAt(feet.offset(dx, dy, dz))
          if (b && b.name === 'lava') return true
        }
      }
    }
    return false
  }

  function fight ({ e, d }) {
    if (tick - fightSince > GIVE_UP_FIGHT_TICKS) {
      ignore.set(e.id, tick + 600)
      report('reflex', `gave up chasing ${e.name}`)
      release()
      return
    }
    if (d > REACH) {
      const g = bot.pathfinder.goal
      if (!g || g.entity !== e) bot.pathfinder.setGoal(new goals.GoalFollow(e, 2), true)
      return
    }
    // A hit knocks the bot back: next to lava, step away from it first (a zombie knocked it into lava, §41).
    if (lavaNear()) { flee({ e, d }); return }
    if (bot.pathfinder.goal) bot.pathfinder.setGoal(null)
    if (tick - lastAttack < 12) return // attack cooldown
    lastAttack = tick
    bot.lookAt(e.position.offset(0, (e.height || 1.8) * 0.8, 0), true).then(() => bot.attack(e)).catch(() => {})
  }

  // Is it safe to sprint 4 blocks toward `yaw`? No lava or fire near the way, and ground within 3 blocks below it.
  function safeRunway (yaw) {
    const me = bot.entity.position
    for (let s = 1; s <= 4; s++) {
      const p = me.offset(-Math.sin(yaw) * s, 0, -Math.cos(yaw) * s).floored()
      for (let dy = -2; dy <= 1; dy++) {
        const b = bot.blockAt(p.offset(0, dy, 0))
        if (!b || /lava|fire|magma/.test(b.name)) return false
      }
      if ([1, 2, 3].every((k) => { const b = bot.blockAt(p.offset(0, -k, 0)); return b && b.boundingBox === 'empty' })) return false
    }
    return true
  }

  function flee (from) {
    // A creeper explodes ~1.5 s after it gets close, and a zombie is faster than a walking bot that re-plans its
    // route as the mob moves: no time to plan. Sprint straight away, jumping over 1-block steps.
    const me = bot.entity.position
    const away = me.minus(from.e.position)
    const straight = Math.atan2(-away.x, -away.z)
    // Never sprint into lava or off a drop: it ran into lava fleeing a zombie in a mine (§41). Turn a little if
    // straight away isn't safe; if no way is, let the pathfinder plan the escape (it avoids lava).
    const yaw = [0, Math.PI / 4, -Math.PI / 4, Math.PI / 2, -Math.PI / 2].map((t) => straight + t).find(safeRunway)
    if (yaw !== undefined && ((from.e.name === 'creeper' && from.d < CREEPER_SPRINT) || from.d < CLOSE_SPRINT)) {
      if (bot.pathfinder.goal) bot.pathfinder.setGoal(null)
      bot.look(yaw, 0, true).catch(() => {})
      const ahead = bot.blockAt(me.offset(-Math.sin(yaw), 0, -Math.cos(yaw)).floored())
      sprinting = true
      bot.setControlState('forward', true)
      bot.setControlState('sprint', true)
      bot.setControlState('jump', Boolean(ahead && ahead.boundingBox === 'block'))
      return
    }
    stopSprint()
    const g = bot.pathfinder.goal
    if (!g || !(g instanceof goals.GoalInvert)) bot.pathfinder.setGoal(new goals.GoalInvert(new goals.GoalFollow(from.e, FLEE_RADIUS + 4)), true)
  }

  // ---- breathing ---------------------------------------------------------------

  const LOW_AIR = 14

  // Nearest dry spot to climb out on: a solid block with two free, dry blocks above it.
  function findLand () {
    const dry = (b) => b && b.boundingBox === 'empty' && !/water|lava/.test(b.name)
    return bot.findBlock({
      maxDistance: 16,
      useExtraInfo: true,
      matching: (b) => b.boundingBox === 'block' && !/lava|magma/.test(b.name) &&
        dry(bot.blockAt(b.position.offset(0, 1, 0))) && dry(bot.blockAt(b.position.offset(0, 2, 0)))
    })
  }

  // Low on air: swim up and head for dry land, keeping control until the bot can breathe again.
  // Returns true while it is swimming (nothing else happens meanwhile).
  function breathe () {
    const air = bot.oxygenLevel ?? 20
    const wet = bot.entity.isInWater
    if (active !== 'swim') {
      // Air only drops with the head under water. Don't rely on isInWater: it misses some water (kelp, seagrass...).
      if (air >= LOW_AIR) return false
      if (job) cancelJob(200)
      take('swim')
      report('reflex', `low on air (${air}/20): swimming up and out of the water`)
    }
    if (air >= 20 && (!wet || bot.entity.onGround)) {
      report('reflex', 'can breathe again')
      release()
      return false
    }
    bot.setControlState('jump', true)
    if (!bot.pathfinder.goal) {
      const land = findLand()
      if (land) bot.pathfinder.setGoal(new goals.GoalBlock(land.position.x, land.position.y + 1, land.position.z))
    }
    return true
  }

  // ---- stuck in a block (gravel or sand fell on the bot) -------------------------

  // Head or feet inside a solid block: dig it out. Returns true while doing that.
  function unstuck () {
    const feet = bot.entity.position.floored()
    const inside = [feet.offset(0, 1, 0), feet].map((p) => bot.blockAt(p))
      .filter((b) => b && b.boundingBox === 'block' && b.diggable)
    if (!inside.length) {
      if (active === 'unstuck' && !job) { report('reflex', 'dug free'); release() }
      return active === 'unstuck'
    }
    if (active !== 'unstuck') {
      if (job) cancelJob(200)
      take('unstuck')
      report('reflex', `stuck inside ${inside[0].name}: digging out`)
    }
    if (!job) {
      const block = inside[0]
      job = (async () => {
        try {
          const tool = bot.pathfinder.bestHarvestTool(block)
          if (tool) await bot.equip(tool, 'hand')
          await bot.dig(block, true)
        } catch (err) {
          if (process.env.BODY_DEBUG) console.error('[body] unstuck:', err.message)
        } finally { job = null }
      })()
    }
    return true
  }

  // ---- eating ------------------------------------------------------------------

  function bestFood () {
    const foods = bot.registry.foodsByName
    const starving = bot.food <= 6
    return bot.inventory.items()
      .filter((i) => foods[i.name] && (starving || !BAD_FOOD.has(i.name)))
      .sort((a, b) => (foods[b.name].foodPoints || 0) - (foods[a.name].foodPoints || 0))[0] || null
  }

  // Eat when hungry, and whenever hurt with food under 18: health only regenerates at food 18 or more.
  const wantsFood = () => tick - lastAte > 60 && bot.food < 20 && (bot.food <= HUNGRY || (bot.health < 20 && bot.food < REGEN_FOOD))

  function eat () {
    const food = bestFood()
    if (!food) return
    run('eat', async () => {
      const before = bot.food
      await bot.equip(food, 'hand')
      await Promise.race([bot.consume(), new Promise((resolve, reject) => setTimeout(() => reject(new Error('eating took too long')), 5000))])
      // The server's food update arrives a moment later; wait for it so the body doesn't eat again.
      for (let i = 0; i < 20 && bot.food <= before; i++) await bot.waitForTicks(1)
      lastAte = tick
      if (bot.food > before) report('reflex', `ate ${food.name} (food ${Math.round(before)} -> ${Math.round(bot.food)})`)
    })
  }

  // ---- hiding at night ---------------------------------------------------------

  // Open sky above the bot (nothing solid in the 48 blocks over its head). Mineflayer doesn't fill in
  // sky light on 1.21.1, so look up the column instead.
  function onSurface () {
    const head = bot.entity.position.floored().offset(0, 2, 0)
    for (let dy = 0; dy < 48; dy++) {
      const b = bot.blockAt(head.offset(0, dy, 0))
      if (!b) return true // above the loaded world
      if (b.boundingBox === 'block') return false
    }
    return true
  }

  // Why the bot should dig in now, or null.
  function hideReason () {
    if (bot.entity.isInWater || shelter || tick - shelterTried < 1200) return null
    const seen = hostiles(16)
    const n = seen.length
    // A melee mob closer than HIDE_GAP_MELEE would reach the bot before the cover is on: don't start digging.
    const meleeClose = seen.some(({ e, d }) => !RANGED.has(e.name) && d <= HIDE_GAP_MELEE)
    if (meleeClose) return null // the threat reflexes deal with it (fight, or sprint away when weak)
    if (bot.health <= WEAK_HEALTH && n) return `health ${hp()}/20 with ${n} hostile mob(s) in sight`
    if (resting && (onSurface() || n)) return resting.until === 'day' ? 'waiting for morning' : 'resting to heal'
    if (bot.time.isDay || !onSurface()) return null
    if (process.env.BODY_DEBUG) console.log(`[body] night: health ${hp()}, ${n} hostiles in sight`)
    return bot.health <= WEAK_HEALTH || n >= 2 ? 'night and in danger on the surface' : null
  }

  // Can the bot dig a 3-deep hole right here?
  function canHideHere () {
    const feet = bot.entity.position.floored()
    const column = [1, 2, 3].map((dy) => bot.blockAt(feet.offset(0, -dy, 0)))
    const floor = bot.blockAt(feet.offset(0, -4, 0))
    return column.every((b) => b && b.boundingBox === 'block' && b.diggable && !FALLING.test(b.name) && !/_ore$|chest|furnace|crafting_table/.test(b.name)) &&
      floor && floor.boundingBox === 'block' && !/lava|water/.test(floor.name)
  }

  // Nudge the bot to the middle of its block so it drops straight into the hole it digs.
  async function centerOnBlock () {
    const p = bot.entity.position
    const c = new Vec3(Math.floor(p.x) + 0.5, p.y, Math.floor(p.z) + 0.5)
    for (let i = 0; i < 20 && Math.hypot(bot.entity.position.x - c.x, bot.entity.position.z - c.z) > 0.15; i++) {
      await bot.lookAt(c.offset(0, 1.6, 0), true)
      bot.setControlState('forward', true)
      await bot.waitForTicks(1)
      bot.setControlState('forward', false)
    }
    bot.setControlState('forward', false)
  }

  // Like a player caught out at night or badly hurt: dig 3 blocks straight down and put a block over the hole.
  // shelterTried: retry after 5 s if danger cut the digging short, after 60 s if the ground is unsuitable.
  function hide (why) {
    shelterTried = tick - 1100
    const feet = bot.entity.position.floored()
    if (!canHideHere()) {
      shelterTried = tick
      if (process.env.BODY_DEBUG) console.log("[body] can't hide here")
      return
    }
    run('shelter', async () => {
      await centerOnBlock()
      for (let i = 0; i < 3; i++) {
        for (let t = 0; t < 20 && !bot.entity.onGround; t++) await bot.waitForTicks(1) // still falling
        const b = bot.blockAt(feet.offset(0, -1 - i, 0))
        if (!b || b.boundingBox === 'empty') continue
        const tool = bot.pathfinder.bestHarvestTool(b)
        if (tool) await bot.equip(tool, 'hand')
        if (bot.digTime(b) > 2500) { shelterTried = tick; console.log(`[body] can't hide: ${b.name} is too slow to dig`); return }
        await bot.dig(b, true)
        for (let t = 0; t < 20 && bot.entity.position.y > feet.y - i - 0.5; t++) await bot.waitForTicks(1)
      }
      for (let t = 0; t < 20 && !bot.entity.onGround; t++) await bot.waitForTicks(1)
      await bot.waitForTicks(10) // let the drops get picked up
      const now = bot.entity.position.floored()
      if (now.y > feet.y - 3) return // didn't drop into the hole
      const coverPos = now.offset(0, 2, 0)
      const block = COVER_BLOCKS.map((n) => bot.inventory.items().find((i) => i.name === n)).find(Boolean)
      if (!block) { shelterTried = tick; return }
      const sides = [new Vec3(1, 0, 0), new Vec3(-1, 0, 0), new Vec3(0, 0, 1), new Vec3(0, 0, -1)]
      const ref = sides.map((s) => bot.blockAt(coverPos.plus(s))).find((b) => b && b.boundingBox === 'block')
      if (!ref) return
      await bot.equip(block, 'hand')
      await bot.placeBlock(ref, coverPos.minus(ref.position))
      shelter = { pos: now, tick }
      report('reflex', `${why}: dug a 3-deep hole at (${now.x}, ${now.y}, ${now.z}) and covered it to hide`)
    })
  }

  // ---- chores while the LLM thinks ----------------------------------------------

  function nearestDrop () {
    const me = bot.entity.position
    let best = null
    for (const e of Object.values(bot.entities)) {
      if (e.name !== 'item' || !e.position) continue
      const d = e.position.distanceTo(me)
      if (d > 8 || Math.abs(e.position.y - me.y) > 3 || (perception && !perception.canSee(e))) continue
      if ((ignore.get(e.id) || 0) > tick) continue
      if (!best || d < best.d) best = { e, d }
    }
    return best
  }

  function oreInReach () {
    const finder = perception ? perception.findBlocks : (o) => bot.findBlocks(o)
    for (const pos of finder({ matching: valuableIds, maxDistance: 4.5, count: 4 })) {
      const b = bot.blockAt(pos)
      if (!b || !valuableIds.includes(b.type)) continue
      if (b.harvestTools && !bot.inventory.items().some((i) => b.harvestTools[i.type])) continue
      if (!bot.canDigBlock(b)) continue
      return b
    }
    return null
  }

  async function walk (goal, maxMs) {
    const move = bot.pathfinder.goto(goal)
    move.catch(() => {})
    let timer
    try {
      await Promise.race([move, new Promise((resolve) => { timer = setTimeout(() => { bot.pathfinder.stop(); bot.pathfinder.setGoal(null); resolve() }, maxMs) })])
    } finally { clearTimeout(timer) }
  }

  const inventoryCounts = () => {
    const c = {}
    for (const i of bot.inventory.items()) c[i.name] = (c[i.name] || 0) + i.count
    return c
  }
  const gained = (before) => Object.entries(inventoryCounts())
    .map(([n, c]) => [n, c - (before[n] || 0)]).filter(([, d]) => d > 0).map(([n, d]) => `${d} ${n}`).join(', ')

  // Hungry and no food: the nearest visible food animal, if any.
  function preyInSight () {
    if (bestFood() || !(bot.food <= 16 || (bot.health < 20 && bot.food < REGEN_FOOD))) return null
    const me = bot.entity.position
    let best = null
    for (const e of Object.values(bot.entities)) {
      if (!FOOD_ANIMALS.has(e.name) || !e.position || (ignore.get(e.id) || 0) > tick) continue
      const d = e.position.distanceTo(me)
      if (d > 16 || Math.abs(e.position.y - me.y) > 4 || (perception && !perception.canSee(e))) continue
      if (!best || d < best.d) best = { e, d }
    }
    return best
  }

  // Like a hungry player: chase the animal, kill it, pick up the meat (the body eats it next tick).
  function hunt ({ e }) {
    run('chore', async () => {
      const before = inventoryCounts()
      await equipWeapon()
      const until = Date.now() + 15000
      let last = e.position.clone()
      while (bot.entities[e.id] && Date.now() < until) {
        last = e.position.clone()
        if (e.position.distanceTo(bot.entity.position) > 3) {
          const g = bot.pathfinder.goal
          if (!g || g.entity !== e) bot.pathfinder.setGoal(new goals.GoalFollow(e, 1.5), true)
          await bot.waitForTicks(4)
        } else {
          if (bot.pathfinder.goal) bot.pathfinder.setGoal(null)
          await bot.lookAt(e.position.offset(0, (e.height || 1) * 0.6, 0), true)
          bot.attack(e)
          await bot.waitForTicks(12)
        }
      }
      bot.pathfinder.setGoal(null)
      if (bot.entities[e.id]) { ignore.set(e.id, tick + 600); return }
      await bot.waitForTicks(10)
      await walk(new goals.GoalNear(last.x, last.y, last.z, 1), 4000)
      await bot.waitForTicks(10)
      const got = gained(before)
      report('reflex', `hungry with no food: hunted a ${e.name}${got ? ` and picked up ${got}` : ''}`)
    })
  }

  function chore () {
    lastChore = tick
    if (bot.inventory.emptySlotCount() === 0) return
    const prey = preyInSight()
    if (prey) { hunt(prey); return }
    const drop = nearestDrop()
    const ore = drop ? null : oreInReach()
    if (!drop && !ore) {
      // Nothing to do: look at the nearest mob or player, like a player glancing around.
      // Never at an Enderman: looking at one provokes it.
      const e = bot.nearestEntity((x) => x !== bot.entity && x.position && x.name !== 'item' && x.name !== 'enderman' && x.position.distanceTo(bot.entity.position) < 12)
      if (e) bot.lookAt(e.position.offset(0, (e.height || 1.6) * 0.9, 0)).catch(() => {})
      return
    }
    run('chore', async () => {
      const before = inventoryCounts()
      if (drop) {
        await walk(new goals.GoalNear(drop.e.position.x, drop.e.position.y, drop.e.position.z, 0.5), 4000)
        for (let i = 0; i < 10 && bot.entities[drop.e.id]; i++) await bot.waitForTicks(2)
        if (bot.entities[drop.e.id]) ignore.set(drop.e.id, tick + 600) // couldn't get it
      } else {
        const tool = bot.pathfinder.bestHarvestTool(ore)
        if (tool) await bot.equip(tool, 'hand')
        await bot.dig(ore, true)
        await bot.waitForTicks(10)
      }
      const got = gained(before)
      if (got) report('reflex', `${ore ? `mined ${ore.name} in reach and ` : ''}picked up ${got}`)
    })
  }

  // ---- world events ------------------------------------------------------------

  function watchWorld () {
    const day = bot.time.isDay
    if (wasDay === null) wasDay = day
    else if (day !== wasDay) {
      wasDay = day
      report('world', day ? 'the sun came up' : 'night has fallen: hostile mobs spawn on the surface now')
      if (day) shelter = null
    }
    const full = bot.inventory.emptySlotCount() === 0
    if (full && !fullReported) report('world', 'inventory is full: new items cannot be picked up')
    fullReported = full
    if (shelter && bot.entity.position.distanceTo(shelter.pos) > 2) shelter = null
  }

  bot.on('health', () => {
    if (bot.health < lastHealth) lastHurt = tick
    lastHealth = bot.health
  })
  bot.inventory.on('updateSlot', (slot, oldItem, newItem) => {
    if (!oldItem || newItem || !TOOL.test(oldItem.name)) return
    const max = oldItem.maxDurability
    const used = oldItem.durabilityUsed
    if (max && typeof used === 'number' && max - used > 3) return // not worn out: moved or used up, not broken
    if (bot.inventory.items().some((i) => i.name === oldItem.name)) return
    report('world', `${oldItem.name} broke (worn out)`)
  })
  bot.on('death', () => { active = null; target = null; job = null; shelter = null; const w = freeWaiters; freeWaiters = []; w.forEach((r) => r()) })

  // ---- the loop ----------------------------------------------------------------

  function think () {
    watchWorld()
    const near = threats()
    if (process.env.BODY_DEBUG && tick % 100 === 0) {
      console.log(`[body] state: active=${active} job=${Boolean(job)} shelter=${Boolean(shelter)} resting=${Boolean(resting)} program=${Boolean(program)} near=${near.length} hp=${hp()} food=${Math.round(bot.food)} prey=${Boolean(preyInSight())} sinceChore=${tick - lastChore}`)
    }

    // 1. Emergencies stop the program, so the agent can rethink with fresh information.
    if (program && !interrupted) {
      const why = emergency(near)
      if (why) { interrupted = true; program.interrupt(why) }
    }

    // 2. Air comes first: drowning or suffocating kills faster than most mobs.
    if (unstuck()) return
    if (breathe()) return

    // 3. Danger: flee or fight (takes control from a program or chore).
    if (near.length) {
      const first = near[0]
      // Digging in: keep going unless a mob is right next to the bot or a creeper is close.
      // A melee mob within 4 blocks would hit the bot in its half-dug hole: stop and run instead.
      if (active === 'shelter' && first.d > (RANGED.has(first.e.name) ? 2.5 : 4) && !(first.e.name === 'creeper' && first.d < CREEPER_SPRINT)) return
      const weak = bot.health <= WEAK_HEALTH
      // Never run from an Enderman: it teleports next to the bot. Fight it (3 deaths in one run while fleeing).
      const mustFlee = bot.entity.isInLava || (first.e.name !== 'enderman' && (weak || first.e.name === 'creeper' || (near.length >= 3 && bot.health <= 12)))
      // Weak and no mob right on top of it: dig in (skeletons can't shoot through blocks; running doesn't help).
      // Digging takes ~3 s, so a melee mob must be far enough behind that it can't arrive before the cover is on.
      if (weak && !program && !job && first.d > (RANGED.has(first.e.name) ? 4 : HIDE_GAP_MELEE) && !(first.e.name === 'creeper' && first.d < CREEPER_SPRINT) &&
          !bot.entity.isInWater && tick - shelterTried >= 100 && canHideHere()) {
        stopSprint()
        hide(`health ${hp()}/20 with a ${first.e.name} near`)
        return
      }
      if (mustFlee) {
        if (active !== 'flee') {
          if (job) cancelJob(200) // stop eating / chores / digging a shelter: running comes first
          take('flee')
          report('reflex', `ran away from ${first.e.name} (health ${hp()})`)
        }
        flee(first)
        return
      }
      if (active !== 'fight') {
        if (job) cancelJob(200)
        take('fight')
        fightSince = tick
      }
      if (target !== first.e.id) {
        target = first.e.id
        report('reflex', `fought ${first.e.name}${program ? ' (the program waits)' : ''}`)
        equipWeapon()
      }
      fight(first)
      return
    }
    if (active === 'fight' || active === 'flee') {
      if (active === 'fight') report('reflex', 'no more threats close by')
      release()
    }

    // 4. Hunger: also during programs, but never with a window (crafting table, furnace) open.
    // With nothing to eat, fall through so the chores below can hunt.
    if (!active && !job && wantsFood() && !bot.currentWindow && bestFood()) { eat(); return }

    // 5. Between programs only.
    if (program) return
    const inWater = bot.entity.isInWater || (bot.oxygenLevel !== undefined && bot.oxygenLevel < 20)
    if (!active) bot.setControlState('jump', Boolean(inWater))
    if (inWater || active || job) return
    const why = hideReason()
    if (why) { hide(why); return }
    if (!shelter && !resting && tick - lastChore >= 20) chore()
  }

  // ---- resting (asked for by the agent through POST /rest) -------------------------

  // Wait in a covered hole until it is day (until: 'day') or the bot has healed (until: 'healed').
  // Healing needs food 18+: with no food and food under 18 it returns at once. Uses no attempts.
  async function rest (until, maxMs) {
    if (!enabled) return { rested_ms: 0, reason: 'the body is off' }
    const started = Date.now()
    const healed = () => bot.health >= 16
    const cantHeal = () => bot.food < REGEN_FOOD && !bestFood()
    const done = () => (until === 'day' ? bot.time.isDay : healed())
    if (done()) return { rested_ms: 0, reason: until === 'day' ? 'it is already day' : 'already healed' }
    if (until === 'healed' && cantHeal()) return { rested_ms: 0, reason: `can't heal: food ${Math.round(bot.food)}/20 and no food to eat` }
    resting = { until }
    report('reflex', until === 'day' ? 'resting until morning' : `resting to heal (health ${hp()})`)
    let reason = `stopped after ${Math.round(maxMs / 1000)} s`
    try {
      while (Date.now() - started < maxMs) {
        if (done()) { reason = until === 'day' ? 'morning came' : `healed to ${hp()}`; break }
        if (until === 'healed' && cantHeal() && !job) { reason = `stopped healing at ${hp()}: no food left`; break }
        await bot.waitForTicks(10)
      }
    } finally { resting = null }
    report('reflex', `rested ${Math.round((Date.now() - started) / 1000)} s: ${reason}`)
    return { rested_ms: Date.now() - started, reason }
  }

  // Off (POST /body {enabled: false}, the extension's ablation): nothing happens by itself, like Voyager's bot.
  let enabled = true
  function setEnabled (on) {
    enabled = Boolean(on)
    if (!enabled) {
      if (job) cancelJob(200)
      release()
      for (const c of ['forward', 'back', 'left', 'right', 'jump', 'sprint', 'sneak']) bot.setControlState(c, false)
      try { bot.pathfinder.setGoal(null) } catch {}
    }
  }

  bot.on('physicsTick', () => {
    tick++
    if (!enabled || tick % 4 !== 0 || !bot.entity || bot.health <= 0) return
    try { think() } catch (err) { console.error('[body] error:', err.message) }
  })

  return {
    rest,
    programStarting,
    setProgram,
    settle,
    whenFree,
    takeovers: () => takeovers,
    isActive: () => Boolean(enabled && active && active !== 'chore'),
    setEnabled,
    enabled: () => enabled,
    state: () => active,
    pushIdle,
    takeIdleEvents
  }
}

module.exports = { createBody }
