// Owner: A
// Low-level helpers that generated programs may call (docs/interface.md §3).
// Every primitive throws PrimitiveError with a message written for the LLM:
// it says what went wrong and, where possible, what to do about it.

const { goals, Movements } = require('mineflayer-pathfinder')
const { Vec3 } = require('vec3')

const SEARCH_RADIUS = 32
// Crafting tables and furnaces the bot remembers placing/seeing: it walks back to them like a player.
const STATION_MEMORY_RADIUS = 256
// Strip-mining depth for exploreUntil('down'): iron is common around here and well above lava level.
const MINE_LEVEL = 16
// Where each ore is common (Minecraft 1.18+ ore distribution), as a band of heights to strip-mine in.
// exploreUntil('down') used to go to y 16 for everything: one run spent 22 programs looking for coal
// there, where coal is scarce (it is most common higher up).
const ORE_BANDS = {
  // Coal is most common around y 96 (and everywhere above 136, in mountains). The old band, 40 to 72, sat
  // where copper is more common: §24 tunnels at y 55 found copper 6 times and coal never.
  coal: [48, 112], copper: [32, 64], iron: [8, 24], lapis: [-8, 8], gold: [-24, -8],
  redstone: [-58, -40], diamond: [-56, -50], emerald: [8, 24]
}
const DEFAULT_BAND = [MINE_LEVEL - 8, MINE_LEVEL + 8]
// The ore the current step is about, from the step text the agent sends ("... / mine 3 iron_ore (drops raw_iron)").
function oreBand (task) {
  const m = /\bmine \d+ (?:deepslate_)?([a-z]+)_ore\b/.exec(task || '')
  return (m && ORE_BANDS[m[1]]) || DEFAULT_BAND
}
const TUNNEL_DIRS = [{ x: 0, z: -1 }, { x: 1, z: 0 }, { x: 0, z: 1 }, { x: -1, z: 0 }]
let tunnelDir = 0 // kept between programs so a tunnel continues in the same direction

class PrimitiveError extends Error {
  constructor (message) {
    super(message)
    this.name = 'PrimitiveError'
  }
}

// Thrown into the program when it is stopped (timeout, death, disconnect).
class ProgramStopped extends Error {
  constructor (reason) {
    super(`Program stopped: ${reason}`)
    this.name = 'ProgramStopped'
  }
}

// Fuel value in "items smelted per fuel item".
const FUEL_VALUE = {
  coal: 8, charcoal: 8, coal_block: 80, lava_bucket: 100, blaze_rod: 12, stick: 0.5
}
function fuelValue (name) {
  if (FUEL_VALUE[name]) return FUEL_VALUE[name]
  if (name.endsWith('_planks') || name.endsWith('_log') || name.endsWith('_wood')) return 1.5
  return null
}

const WEAPONS = ['netherite_sword', 'diamond_sword', 'iron_sword', 'stone_sword', 'golden_sword', 'wooden_sword',
  'netherite_axe', 'diamond_axe', 'iron_axe', 'stone_axe', 'golden_axe', 'wooden_axe',
  // No sword or axe: a pickaxe or shovel still hits harder than a fist (stone pickaxe 3, fist 1)
  'netherite_pickaxe', 'diamond_pickaxe', 'iron_pickaxe', 'stone_pickaxe', 'golden_pickaxe', 'wooden_pickaxe',
  'netherite_shovel', 'diamond_shovel', 'iron_shovel', 'stone_shovel', 'golden_shovel', 'wooden_shovel']

const FOOD_ANIMALS = new Set(['cow', 'pig', 'sheep', 'chicken', 'rabbit', 'mooshroom'])
const POOR_FOOD = new Set(['rotten_flesh', 'spider_eye', 'poisonous_potato', 'pufferfish'])

// Blocks over the bot's head that don't mean it is underground: trees, and things players build.
const NOT_A_ROOF = /leaves|_log$|_wood$|_planks$|glass|crafting_table|furnace|_slab$|_stairs$|vine|snow$|ice$/

const DIRECTIONS = {
  north: { x: 0, z: -1 }, south: { x: 0, z: 1 }, east: { x: 1, z: 0 }, west: { x: -1, z: 0 }
}

// Ores a player grabs when they see them in the tunnel wall.
const VALUABLE_ORES = ['coal_ore', 'iron_ore', 'copper_ore', 'gold_ore', 'redstone_ore', 'lapis_ore', 'diamond_ore', 'emerald_ore',
  'deepslate_coal_ore', 'deepslate_iron_ore', 'deepslate_copper_ore', 'deepslate_gold_ore', 'deepslate_redstone_ore',
  'deepslate_lapis_ore', 'deepslate_diamond_ore', 'deepslate_emerald_ore']

const ORE_DROPS = {
  coal_ore: 'coal', iron_ore: 'raw_iron', copper_ore: 'raw_copper', gold_ore: 'raw_gold', redstone_ore: 'redstone',
  lapis_ore: 'lapis_lazuli', diamond_ore: 'diamond', emerald_ore: 'emerald'
}

function makePrimitives (bot, ctx, perception = null) {
  const registry = bot.registry
  // Searches go through perception (only seen blocks) when it is available.
  const findBlocks = (o) => (perception ? perception.findBlocks(o) : bot.findBlocks(o))
  const findBlock = (o) => (perception ? perception.findBlock(o) : bot.findBlock(o))
  const check = () => { if (ctx.aborted) throw new ProgramStopped(ctx.reason) }
  const body = ctx.body || null

  // The body (../body.js) can take over in the middle of a program (fight, flee, eat). Wait while it
  // has control, and retry an action it cut short (its movement or digging was stopped).
  const takeovers = () => (body ? body.takeovers() : 0)
  async function yielding (action) {
    for (let tries = 0; ; tries++) {
      if (body) await body.whenFree(check)
      check()
      const seen = takeovers()
      try {
        return await action()
      } catch (err) {
        if (err instanceof ProgramStopped || ctx.aborted) throw err
        if (takeovers() !== seen && tries < 5) continue
        throw err
      }
    }
  }

  // Seconds this program has left (programs have a time limit; see execute.js).
  const secondsLeft = () => (ctx.deadline ? (ctx.deadline - Date.now()) / 1000 : Infinity)

  // Equip the best tool and dig `block` if it is still there and in reach. Returns true if dug.
  async function digBlock (block) {
    return yielding(async () => {
      const fresh = bot.blockAt(block.position)
      if (!fresh || fresh.type !== block.type || !bot.canDigBlock(fresh)) return false
      const tool = bot.pathfinder.bestHarvestTool(fresh)
      if (tool) await bot.equip(tool, 'hand')
      await bot.dig(fresh, true)
      return true
    })
  }

  // ---- helpers ---------------------------------------------------------------

  function suggest (name, names) {
    const tokens = String(name).toLowerCase().split(/[_\s]+/).filter((t) => t.length > 2)
    const scored = names
      .map((n) => [n, tokens.filter((t) => n.includes(t)).length])
      .filter(([, s]) => s > 0)
      .sort((a, b) => b[1] - a[1] || a[0].length - b[0].length)
      .slice(0, 5)
      .map(([n]) => n)
    return scored.length ? ` Did you mean: ${scored.join(', ')}?` : ''
  }

  // Nearest crafting_table / furnace: close by first, else one the bot remembers further away.
  function findStation (name) {
    const id = registry.blocksByName[name].id
    return findBlock({ matching: id, maxDistance: SEARCH_RADIUS }) ||
      (perception ? findBlock({ matching: id, maxDistance: STATION_MEMORY_RADIUS }) : null)
  }

  // Walk until the station is in reach and in sight (that is all crafting/smelting needs). Gives up early, so the
  // caller's fallback (a new table or furnace here) still fits in the program's time: with a 45 s walk and 20 s
  // programs, a close but unreachable table (2 blocks up in a dark forest) cost 12 timed-out programs in §24.
  async function walkToStation (fn, station, name) {
    const close = distanceTo(station) <= 8
    const maxMs = Math.max(3000, Math.min(close ? 8000 : 45000, (secondsLeft() - 6) * 1000))
    try {
      await goTo(fn, new goals.GoalLookAtBlock(station.position, bot.world, { reach: 4 }), maxMs)
    } catch (err) {
      if (err instanceof ProgramStopped) throw err
      throw new PrimitiveError(`${fn}: can't reach the ${name} at ${fmt(station.position)} (${err.message}). ` +
        `Move closer first (moveTo), or craft and place a new ${name} next to the bot.`)
    }
  }

  const FAR_STATION = 24 // a known station further than this: make a new one here if possible

  const planksInInventory = () => bot.inventory.items().filter((i) => i.name.endsWith('_planks')).reduce((n, i) => n + i.count, 0)

  // Craft 2x2 recipes without a table (planks from logs, then the crafting table itself).
  async function craftInInventory (name, count) {
    const item = registry.itemsByName[name]
    for (let made = 0; made < count;) {
      check()
      const r = bot.recipesFor(item.id, null, 1, null)[0]
      if (!r) return false
      const before = countOf(name)
      await bot.craft(r, 1, null)
      if (!await waitForInventory(() => countOf(name) > before)) return false
      made += countOf(name) - before
    }
    return true
  }

  const tableFailed = (err) => {
    if (err instanceof ProgramStopped) throw err
    if (ctx.log) ctx.log(`couldn't set up a new crafting_table here: ${err.message}`)
    return null
  }

  // Make and place a crafting_table next to the bot, if it has (or can make) the planks. Returns the block or null.
  async function makeTableHere () {
    const carried = Boolean(findItem('crafting_table'))
    if (!carried) {
      if (planksInInventory() < 4) {
        const log = bot.inventory.items().find((i) => i.name.endsWith('_log'))
        if (!log) return null
        const planks = log.name.replace(/_log$/, '_planks')
        if (!registry.itemsByName[planks] || !await craftInInventory(planks, 4 - planksInInventory())) return null
      }
      if (!await craftInInventory('crafting_table', 1)) return null
    }
    const pos = await placeItem('crafting_table')
    if (ctx.log) ctx.log(`no crafting_table close by: ${carried ? 'placed the one it carries' : 'made and placed a new one'} at ${fmt(pos)}`)
    return bot.blockAt(new Vec3(pos.x, pos.y, pos.z))
  }

  // Like a player leaving base: take the crafting_table along (if it isn't carrying one), so it can craft
  // wherever it ends up. A table left behind cost one run 43 timed-out programs: crafting in a cave
  // with the only table 93 blocks above and no wood for a new one.
  async function takeTableAlong () {
    if (findItem('crafting_table')) return
    const id = registry.blocksByName.crafting_table.id
    const table = findBlock({ matching: id, maxDistance: 6 })
    if (!table) return
    try {
      await goTo('exploreUntil', new goals.GoalLookAtBlock(table.position, bot.world, { reach: 4 }), 5000)
      if (!await digBlock(table)) return
      await collectDrops(table.position, 4)
      if (findItem('crafting_table') && ctx.log) ctx.log('took the crafting_table along (picked it up)')
    } catch (err) {
      if (err instanceof ProgramStopped) throw err
    }
  }

  const distanceTo = (block) => block.position.offset(0.5, 0.5, 0.5).distanceTo(bot.entity.position)

  function itemByName (fn, name) {
    const item = registry.itemsByName[name]
    if (!item) throw new PrimitiveError(`${fn}: unknown item '${name}'.${suggest(name, Object.keys(registry.itemsByName))}`)
    return item
  }

  function blockByName (fn, name) {
    const block = registry.blocksByName[name]
    if (!block) throw new PrimitiveError(`${fn}: unknown block '${name}'.${suggest(name, Object.keys(registry.blocksByName))}`)
    return block
  }

  const countOf = (name) => bot.inventory.items().filter((i) => i.name === name).reduce((s, i) => s + i.count, 0)
  const findItem = (name) => bot.inventory.items().find((i) => i.name === name)

  function toVec3 (fn, p) {
    if (!p || typeof p.x !== 'number' || typeof p.y !== 'number' || typeof p.z !== 'number') {
      throw new PrimitiveError(`${fn}: position must be {x, y, z} numbers, got ${JSON.stringify(p)}`)
    }
    return new Vec3(Math.floor(p.x), Math.floor(p.y), Math.floor(p.z))
  }

  // The client applies inventory changes before the server confirms them. Wait until the
  // inventory satisfies `cond` (or maxTicks pass) so the next action starts from real state.
  async function waitForInventory (cond, maxTicks = 40) {
    for (let i = 0; i < maxTicks; i += 2) {
      if (cond()) break
      await bot.waitForTicks(2)
    }
    await bot.waitForTicks(2)
    return cond()
  }

  const fmt = (v) => `(${Math.floor(v.x)}, ${Math.floor(v.y)}, ${Math.floor(v.z)})`

  // Pathfind to a goal; optionally give up after maxMs. Throws PrimitiveError on no path.
  // pathfinder.stop() only sets a flag, acted on at the next path node, or at the NEXT setGoal, which it then
  // cancels. So the next move or dig after a timed-out walk often failed: "Path was stopped before it could be
  // completed" (placing a new crafting_table, live test §28) or "Digging aborted" (27 errors in §24).
  // setGoal(null) makes the stop happen now.
  function stopPathfinder () {
    try { bot.pathfinder.stop(); bot.pathfinder.setGoal(null) } catch {}
  }

  async function goTo (fn, goal, maxMs) {
    check()
    return yielding(async () => {
      refreshScaffolding(bot)
      let timer
      const move = bot.pathfinder.goto(goal)
      move.catch(() => {})
      try {
        if (!maxMs) return await move
        return await Promise.race([
          move,
          new Promise((resolve, reject) => {
            timer = setTimeout(() => { stopPathfinder(); reject(new PrimitiveError(`${fn}: took too long to get there`)) }, maxMs)
          })
        ])
      } catch (err) {
        check()
        if (err instanceof PrimitiveError) throw err
        throw new PrimitiveError(`${fn}: could not get there (${err.message})`)
      } finally {
        clearTimeout(timer)
      }
    })
  }

  // Walk over dropped items near a position so they get picked up. Never throws for pickup failures.
  async function collectDrops (near, radius = 6) {
    const nearbyDrops = () => Object.values(bot.entities)
      .filter((e) => e.name === 'item' && e.position.distanceTo(near) <= radius)
    // Drops spawn, pop up and fall (sometimes several blocks): wait until they stop moving.
    for (let i = 0; i < 30; i++) {
      await bot.waitForTicks(2)
      const moving = nearbyDrops().some((e) => e.velocity && Math.abs(e.velocity.y) > 0.01)
      if (i >= 3 && !moving) break
    }
    // A few passes: walking to one drop can knock others around or reveal more.
    for (let pass = 0; pass < 3; pass++) {
      const drops = nearbyDrops()
      if (drops.length === 0) break
      for (const drop of drops) {
        check()
        if (!bot.entities[drop.id]) continue
        try {
          await goTo('collect', new goals.GoalNear(drop.position.x, drop.position.y, drop.position.z, 0.5), 5000)
        } catch (err) {
          if (err instanceof ProgramStopped) throw err
        }
        for (let i = 0; i < 10 && bot.entities[drop.id]; i++) await bot.waitForTicks(2)
      }
    }
    await bot.waitForTicks(2)
  }

  // ---- primitives ------------------------------------------------------------

  // Mine `count` blocks of `name` (e.g. 'oak_log') and pick up the drops.
  async function mineBlock (name, count = 1) {
    const fn = 'mineBlock'
    const block = blockByName(fn, name)
    let mined = 0
    const unreachable = new Set()
    while (mined < count) {
      check()
      // Like a player, prefer blocks at about the bot's level over digging straight down into a pit.
      const feetY = Math.floor(bot.entity.position.y)
      const here = bot.entity.position
      const positions = findBlocks({ matching: block.id, maxDistance: SEARCH_RADIUS, count: 64 })
        .filter((p) => !unreachable.has(p.toString()))
        .sort((a, b) => (a.distanceTo(here) + 3 * Math.max(0, feetY - 1 - a.y)) - (b.distanceTo(here) + 3 * Math.max(0, feetY - 1 - b.y)))
      if (positions.length === 0) {
        const got = mined ? `mined ${mined}/${count} ${name}; ` : ''
        const why = unreachable.size ? ` (${unreachable.size} found but unreachable)` : ''
        const underground = /(_ore$|^stone$|^deepslate$|^cobblestone$|^andesite$|^diorite$|^granite$|^tuff$)/.test(name)
        const hint = underground
          ? `${name} is underground: dig down with exploreUntil('down', 15, checkFn) to find it.`
          : `${name} is found on the surface: walk and look with exploreUntil('north' | 'south' | 'east' | 'west', 15, checkFn). Do not dig down for it.`
        throw new PrimitiveError(`${fn}: ${got}no ${mined ? 'more ' : ''}${name} seen within ${SEARCH_RADIUS} blocks${why}. The bot only knows blocks it has seen. ${hint}`)
      }
      const target = bot.blockAt(positions[0])
      if (!target) { unreachable.add(positions[0].toString()); continue }

      if (target.harvestTools) {
        const tool = bot.inventory.items().find((i) => target.harvestTools[i.type])
        if (!tool) {
          const tools = Object.keys(target.harvestTools).map((id) => registry.items[id].name)
          throw new PrimitiveError(`${fn}: ${name} needs a tool to drop anything. Have none of: ${tools.join(', ')} (tools wear out and break with use). Craft one first.`)
        }
      }

      const seen = takeovers()
      try {
        await goTo(fn, new goals.GoalLookAtBlock(target.position, bot.world, { reach: 4 }), 20000)
      } catch (err) {
        if (err instanceof ProgramStopped) throw err
        unreachable.add(target.position.toString())
        continue
      }
      check()
      const fresh = bot.blockAt(target.position)
      if (!fresh || fresh.name !== name) continue // someone else broke it, or it changed
      if (!await digBlock(fresh)) {
        // Out of reach: the body may have moved the bot away (fight/flee); then just walk back.
        if (takeovers() === seen) unreachable.add(target.position.toString())
        continue
      }
      mined++
      // Drops next to the bot are picked up as it goes; walk over them every few blocks, not after each one.
      const next = mined < count && mined % 4 !== 0 &&
        findBlocks({ matching: block.id, maxDistance: 4, count: 1 }).length > 0
      if (!next) await collectDrops(target.position)
    }
    return mined
  }

  // Craft `count` of `name`. Uses a crafting_table within 32 blocks when the recipe needs one.
  async function craftItem (name, count = 1) {
    const fn = 'craftItem'
    const item = itemByName(fn, name)
    check()
    let table = null
    let recipe = bot.recipesFor(item.id, null, 1, null)[0]
    if (!recipe) {
      let tableBlock = findStation('crafting_table')
      if (!tableBlock && findItem('crafting_table')) {
        // It carries one: put it down here.
        tableBlock = await makeTableHere().catch(tableFailed)
      }
      if (tableBlock) {
        recipe = bot.recipesFor(item.id, null, 1, tableBlock)[0]
        if (recipe) table = tableBlock
      }
      if (!recipe) {
        const all = bot.recipesAll(item.id, null, true)
        if (all.length === 0) throw new PrimitiveError(`${fn}: ${name} cannot be crafted (no recipe). It may need smelting or another method.`)
        const needsTable = bot.recipesAll(item.id, null, null).length === 0
        // Explain what is missing for the recipe variant closest to what the bot has.
        const missing = (r) => r.delta.filter((d) => d.count < 0)
          .reduce((m, d) => m + Math.max(0, -d.count - countOf(registry.items[d.id].name)), 0)
        // Tie-break: prefer variants whose ingredients share a wood/material prefix with the inventory (oak_log -> oak_planks).
        const have = new Set(bot.inventory.items().map((i) => i.name.split('_')[0]))
        const related = (r) => r.delta.filter((d) => d.count < 0 && have.has(registry.items[d.id].name.split('_')[0])).length
        const closest = all.slice().sort((a, b) => missing(a) - missing(b) || related(b) - related(a))[0]
        const need = closest.delta.filter((d) => d.count < 0)
          .map((d) => `${-d.count} ${registry.items[d.id].name} (have ${countOf(registry.items[d.id].name)})`)
        let msg = `${fn}: not enough materials for ${name}. One recipe needs: ${need.join(', ')}.`
        if (needsTable && !tableBlock) msg += ' This recipe also needs a crafting_table (the bot knows none): craft one and place it with placeItem.'
        throw new PrimitiveError(msg)
      }
    }
    // A table 8+ blocks away and 3+ up or down (the bot is in a pit or a mine) is a hard walk: 4 programs in a row
    // ran out of time climbing out of a pit to a table 23 blocks away (§41). With planks to spare, make one here.
    const awkward = (t) => distanceTo(t) > 8 && Math.abs(t.position.y - bot.entity.position.y) >= 3
    const plankNeed = (recipe ? recipe.delta : []).filter((d) => d.count < 0 && registry.items[d.id].name.endsWith('_planks'))
      .reduce((n, d) => n - d.count, 0)
    const spareTable = Boolean(findItem('crafting_table')) || planksInInventory() - plankNeed >= 4
    if (table && (distanceTo(table) > FAR_STATION || (awkward(table) && spareTable))) {
      // Like a player far from base: set up a new crafting table here instead of walking back.
      const here = await makeTableHere().catch(tableFailed)
      if (here) table = here
    }
    if (table) {
      try {
        await walkToStation(fn, table, 'crafting_table')
      } catch (err) {
        if (err instanceof ProgramStopped || !(err instanceof PrimitiveError)) throw err
        const here = await makeTableHere().catch(tableFailed)
        if (!here) throw err
        table = here
        await walkToStation(fn, table, 'crafting_table')
      }
      recipe = bot.recipesFor(item.id, null, 1, table)[0] || recipe
    }
    const times = Math.ceil(count / recipe.result.count)
    const before = countOf(name)
    // One batch per craft call: on 1.21.1, bot.craft(recipe, n > 1) only completes one batch.
    for (let i = 0; i < times; i++) {
      check()
      await bot.waitForTicks(2)
      const expected = countOf(name) + recipe.result.count
      const batch = (table ? bot.recipesFor(item.id, null, 1, table) : bot.recipesFor(item.id, null, 1, null))[0]
      if (!batch) {
        const need = recipe.delta.filter((d) => d.count < 0)
          .map((d) => `${-d.count} ${registry.items[d.id].name} (have ${countOf(registry.items[d.id].name)})`)
        const made = countOf(name) - before
        throw new PrimitiveError(`${fn}: not enough materials for ${made ? 'more ' : ''}${name}` +
          `${made ? ` after crafting ${made}/${count}` : ''}. One batch needs: ${need.join(', ')}.`)
      }
      try {
        await bot.craft(batch, 1, table)
      } catch (err) {
        check()
        throw new PrimitiveError(`${fn}: crafting ${name} failed after ${countOf(name) - before}/${count} (${err.message}).`)
      }
      if (!await waitForInventory(() => countOf(name) >= expected)) {
        throw new PrimitiveError(`${fn}: the server did not confirm crafting ${name} (got ${countOf(name) - before}/${count}).`)
      }
    }
    return countOf(name) - before
  }

  // Smelt `count` of input item `name` (e.g. 'raw_iron') with `fuel` in a furnace within 32 blocks.
  // Fuel like a player: the named fuel first, then the best other fuel in the inventory (coal, planks,
  // logs, sticks), never the item being smelted. Returns [{name, count}] or null if there isn't enough.
  function chooseFuel (fuel, count, inputName) {
    const others = [...new Set(bot.inventory.items().map((i) => i.name))]
      .filter((n) => n !== inputName && n !== fuel && fuelValue(n))
      .sort((a, b) => fuelValue(b) - fuelValue(a))
    const order = (fuelValue(fuel) && countOf(fuel) > 0 && fuel !== inputName ? [fuel] : []).concat(others)
    const chosen = []
    let left = count
    for (const n of order) {
      if (left <= 0) break
      const k = Math.min(countOf(n), Math.ceil(left / fuelValue(n)))
      if (k > 0) { chosen.push({ name: n, count: k }); left -= k * fuelValue(n) }
    }
    return left > 0 ? null : chosen
  }

  async function smeltItem (name, fuel = 'coal', count = 1) {
    const fn = 'smeltItem'
    const input = itemByName(fn, name)
    itemByName(fn, fuel)
    // Short of input: still go on if a furnace is known, since an earlier program that ran out of time may
    // have left some of it (and finished items) inside. Checked again once the furnace is open.
    if (countOf(name) < count && !findStation('furnace')) throw new PrimitiveError(`${fn}: need ${count} ${name}, have ${countOf(name)}.`)
    let fuels = chooseFuel(fuel, count, name)
    if (!fuels) {
      const have = [...new Set(bot.inventory.items().map((i) => i.name))].filter((n) => n !== name && fuelValue(n))
        .map((n) => `${countOf(n)} ${n}`).join(', ') || 'none'
      throw new PrimitiveError(`${fn}: not enough fuel to smelt ${count} ${name} (coal smelts 8, planks or logs 1.5, a stick 0.5). ` +
        `Fuel in the inventory: ${have}. Get more (e.g. mine a log and craft planks), or smelt fewer.`)
    }
    let furnaceBlock = findStation('furnace')
    if ((!furnaceBlock || distanceTo(furnaceBlock) > FAR_STATION) && (findItem('furnace') || countOf('cobblestone') >= 8)) {
      // Far from any furnace but carrying cobblestone: build one here, like a player would.
      try {
        if (!findItem('furnace')) await craftItem('furnace', 1)
        const pos = await placeItem('furnace')
        if (ctx.log) ctx.log(`no furnace close by: made and placed a new one at ${fmt(pos)}`)
        furnaceBlock = bot.blockAt(new Vec3(pos.x, pos.y, pos.z))
      } catch (err) {
        if (err instanceof ProgramStopped) throw err
        if (!furnaceBlock) throw err
      }
    }
    if (!furnaceBlock) throw new PrimitiveError(`${fn}: the bot knows no furnace. Craft one (8 cobblestone, needs a crafting_table) and place it with placeItem.`)
    try {
      await walkToStation(fn, furnaceBlock, 'furnace')
    } catch (err) {
      // Close but unreachable furnace: build a new one here if it can (same fallback as craftItem's table).
      if (err instanceof ProgramStopped || !(err instanceof PrimitiveError)) throw err
      if (!findItem('furnace') && countOf('cobblestone') < 8) throw err
      try {
        if (!findItem('furnace')) await craftItem('furnace', 1)
        const pos = await placeItem('furnace')
        if (ctx.log) ctx.log(`${fn}: the furnace at ${fmt(furnaceBlock.position)} is out of reach: made and placed a new one at ${fmt(pos)}`)
        furnaceBlock = bot.blockAt(new Vec3(pos.x, pos.y, pos.z))
      } catch (e) {
        if (e instanceof ProgramStopped) throw e
        throw err
      }
      await walkToStation(fn, furnaceBlock, 'furnace')
    }
    check()
    const furnace = await bot.openFurnace(furnaceBlock)
    ctx.openWindow = furnace
    try {
      // Leftovers from an earlier program that ran out of time: take them back. Finished items count
      // toward this call. In §24, "smelt 8" timed out 5 times and the ingots stayed in the furnace.
      // (the registry has no smelting table, so: if anything came out, smelt only the input that is left).
      // bot.inventory doesn't update while the furnace window is open (live test §28), so count the input here.
      let haveInput = countOf(name)
      const leftOut = furnace.outputItem()
      if (leftOut) {
        await furnace.takeOutput()
        if (ctx.log) ctx.log(`${fn}: took ${leftOut.count} ${leftOut.name} left in the furnace`)
      }
      const leftIn = furnace.inputItem()
      if (leftIn && leftIn.name === name) {
        await furnace.takeInput()
        haveInput += leftIn.count
        if (ctx.log) ctx.log(`${fn}: took back ${leftIn.count} ${name} left in the furnace`)
      }
      if (leftOut && leftOut.name !== name) {
        count = Math.min(count, haveInput)
        if (count === 0) return { item: leftOut.name, count: leftOut.count }
      }
      if (haveInput < count) throw new PrimitiveError(`${fn}: need ${count} ${name}, have ${haveInput}.`)
      // Placing a new furnace may have used up wood: choose the fuel again from what is left now.
      fuels = chooseFuel(fuel, count, name)
      if (!fuels) throw new PrimitiveError(`${fn}: not enough fuel left to smelt ${count} ${name} after making the furnace.`)
      if (fuels.length > 1 || fuels[0].name !== fuel) ctx.log && ctx.log(`${fn}: fuel used: ${fuels.map((f) => `${f.count} ${f.name}`).join(' + ')}`)
      // The fuel slot holds one kind at a time: the next kind goes in when the slot empties.
      const putNextFuel = async () => {
        const f = fuels.shift()
        if (f) await furnace.putFuel(registry.itemsByName[f.name].id, null, f.count)
      }
      await furnace.putInput(input.id, null, count)
      await putNextFuel()
      let taken = 0
      let lastProgress = Date.now()
      let lastOut = 0
      let outName = null
      while (taken < count) {
        check()
        await bot.waitForTicks(20)
        if (fuels.length && !furnace.fuelItem()) await putNextFuel()
        const out = furnace.outputItem()
        const outCount = out ? out.count : 0
        if (outCount > lastOut) { lastProgress = Date.now(); lastOut = outCount }
        // Take finished items out as they come, so a program that runs out of time keeps them.
        if (out) {
          outName = out.name
          await furnace.takeOutput()
          taken += outCount
          lastOut = 0
        }
        if (Date.now() - lastProgress > 15000) {
          throw new PrimitiveError(`${fn}: furnace stopped making progress after ${taken}/${count} (out of fuel, or ${name} can't be smelted?).`)
        }
      }
      await waitForInventory(() => outName && countOf(outName) >= taken, 20)
      return { item: outName, count: taken }
    } finally {
      furnace.close()
      ctx.openWindow = null
    }
  }

  // Blocks that do something when right-clicked: placing against them opens/uses them instead.
  const USABLE = /(crafting_table|furnace|chest|barrel|door|trapdoor|gate|button|lever|bed|anvil|table|smoker|hopper|dispenser|dropper|shulker|loom|stonecutter|grindstone|lectern|bell|composter|cauldron|note_block|jukebox|beacon|brewing_stand|enchanting_table|sign)$/
  const PLACE_FACES = [new Vec3(0, 1, 0), new Vec3(1, 0, 0), new Vec3(-1, 0, 0), new Vec3(0, 0, 1), new Vec3(0, 0, -1), new Vec3(0, -1, 0)]

  const isFree = (pos) => { const b = bot.blockAt(pos); return b && b.boundingBox === 'empty' && !b.name.includes('water') && !b.name.includes('lava') }
  const standing = (pos) => {
    const feet = bot.entity.position.floored()
    return feet.equals(pos) || feet.offset(0, 1, 0).equals(pos)
  }

  // A free spot next to the bot with plain solid ground under it (what a player would pick).
  function findPlaceSpot () {
    const feet = bot.entity.position.floored()
    const offsets = [[1, 0], [-1, 0], [0, 1], [0, -1], [1, 1], [-1, -1], [1, -1], [-1, 1], [2, 0], [-2, 0], [0, 2], [0, -2]]
    for (const dy of [0, -1, 1]) {
      for (const [dx, dz] of offsets) {
        const pos = feet.offset(dx, dy, dz)
        const below = bot.blockAt(pos.offset(0, -1, 0))
        if (isFree(pos) && isFree(pos.offset(0, 1, 0)) && !standing(pos) && below && below.boundingBox === 'block' && !USABLE.test(below.name)) return pos
      }
    }
    return null
  }

  // In a tight space (e.g. a 1x1 shaft) there is no free spot: dig one out of the wall at foot level,
  // keeping solid ground under it, like a player making room to put a block down.
  async function digPlaceSpot () {
    const feet = bot.entity.position.floored()
    for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const pos = feet.offset(dx, 0, dz)
      const block = bot.blockAt(pos)
      const below = bot.blockAt(pos.offset(0, -1, 0))
      if (!block || !below || below.boundingBox !== 'block' || USABLE.test(below.name)) continue
      if (block.boundingBox === 'empty') return pos
      if (!block.diggable || /lava|water|bedrock|_ore$/.test(block.name)) continue
      // Don't open a wall that has water or lava behind it.
      const behind = bot.blockAt(pos.offset(dx, 0, dz))
      if (behind && /lava|water/.test(behind.name)) continue
      check()
      await digBlock(block)
      if (isFree(pos)) return pos
    }
    return null
  }

  // Place block `name` from the inventory. `position` {x, y, z} is optional: without it the bot picks a spot.
  async function placeItem (name, position) {
    const fn = 'placeItem'
    itemByName(fn, name)
    if (!findItem(name)) throw new PrimitiveError(`${fn}: no ${name} in inventory.`)
    let target
    if (position === undefined || position === null) {
      target = findPlaceSpot() || await digPlaceSpot()
      if (!target) throw new PrimitiveError(`${fn}: no free spot with solid ground next to the bot. Move a few blocks (moveTo) and try again.`)
    } else {
      target = toVec3(fn, position)
    }
    const current = bot.blockAt(target)
    if (current && current.boundingBox !== 'empty') {
      throw new PrimitiveError(`${fn}: ${fmt(target)} is not empty (it is ${current.name}). Pick an air block next to a solid one, or call placeItem('${name}') without a position.`)
    }
    await goTo(fn, new goals.GoalNear(target.x, target.y, target.z, 3), 20000)
    check()
    if (standing(target)) {
      throw new PrimitiveError(`${fn}: the bot is standing in ${fmt(target)}. Choose a position next to the bot, or call placeItem('${name}') without a position.`)
    }
    // Prefer placing against a plain block; usable blocks (crafting_table, furnace, ...) only while sneaking.
    const refs = PLACE_FACES
      .map((f) => ({ face: f, ref: bot.blockAt(target.minus(f)) }))
      .filter(({ ref }) => ref && ref.boundingBox === 'block')
      .sort((a, b) => USABLE.test(a.ref.name) - USABLE.test(b.ref.name))
    if (!refs.length) throw new PrimitiveError(`${fn}: nothing solid next to ${fmt(target)} to place against.`)
    const { face, ref } = refs[0]
    const sneak = USABLE.test(ref.name)
    try {
      await yielding(async () => {
        if (!findItem(name)) throw new PrimitiveError(`${fn}: no ${name} in inventory.`)
        await bot.equip(findItem(name), 'hand')
        if (sneak) { bot.setControlState('sneak', true); await bot.waitForTicks(2) }
        await bot.placeBlock(ref, face)
      })
    } catch (err) {
      if (err instanceof ProgramStopped) throw err
      check()
      const after = bot.blockAt(target)
      if (!after || after.name !== name) {
        throw new PrimitiveError(`${fn}: placing ${name} at ${fmt(target)} failed (${err.message}). Try a different spot, or call placeItem('${name}') without a position.`)
      }
    } finally {
      if (sneak) bot.setControlState('sneak', false)
    }
    await waitForInventory(() => { const b = bot.blockAt(target); return b && b.name === name }, 20)
    if (perception) perception.remember(target, name) // the bot just placed it, so it knows it
    return { x: target.x, y: target.y, z: target.z }
  }

  // Walk to within `range` blocks of (x, y, z).
  async function moveTo (x, y, z, range = 1) {
    const fn = 'moveTo'
    const p = toVec3(fn, { x, y, z })
    await goTo(fn, new goals.GoalNear(p.x, p.y, p.z, range))
    const pos = bot.entity.position
    return { x: Math.round(pos.x * 10) / 10, y: Math.round(pos.y * 10) / 10, z: Math.round(pos.z * 10) / 10 }
  }

  // Hold an inventory item. destination: 'hand' | 'off-hand' | 'head' | 'torso' | 'legs' | 'feet'
  async function equip (name, destination = 'hand') {
    const fn = 'equip'
    itemByName(fn, name)
    const item = findItem(name)
    if (!item) throw new PrimitiveError(`${fn}: no ${name} in inventory.`)
    check()
    await bot.equip(item, destination)
  }

  // Fight the nearest mob called `name` until it dies (gives up after maxSeconds).
  async function killMob (name, maxSeconds = 60) {
    const fn = 'killMob'
    if (!registry.entitiesByName[name]) {
      throw new PrimitiveError(`${fn}: unknown mob '${name}'.${suggest(name, Object.keys(registry.entitiesByName))}`)
    }
    const target = bot.nearestEntity((e) => e.name === name && e.position.distanceTo(bot.entity.position) <= SEARCH_RADIUS)
    if (!target) throw new PrimitiveError(`${fn}: no ${name} within ${SEARCH_RADIUS} blocks. Try exploreUntil to find one.`)
    const weapon = WEAPONS.map(findItem).find(Boolean)
    if (weapon) await bot.equip(weapon, 'hand')
    const deadline = Date.now() + maxSeconds * 1000
    let lastPos = target.position.clone()
    try {
      while (bot.entities[target.id] && target.isValid !== false) {
        if (body && body.isActive()) {
          await body.whenFree(check)
          const w = WEAPONS.map(findItem).find(Boolean)
          if (w) await bot.equip(w, 'hand')
        }
        check()
        if (Date.now() > deadline) throw new PrimitiveError(`${fn}: could not kill ${name} within ${maxSeconds}s.`)
        lastPos = target.position.clone()
        if (target.position.distanceTo(bot.entity.position) > 3) {
          bot.pathfinder.setGoal(new goals.GoalFollow(target, 2), true)
          await bot.waitForTicks(5)
        } else {
          bot.pathfinder.setGoal(null)
          await bot.lookAt(target.position.offset(0, (target.height || 1) * 0.6, 0), true)
          bot.attack(target)
          await bot.waitForTicks(12) // attack cooldown
        }
      }
    } finally {
      bot.pathfinder.setGoal(null)
    }
    await collectDrops(lastPos, 6)
  }

  // Eat a food item from the inventory.
  async function eat (name) {
    const fn = 'eat'
    const item = itemByName(fn, name)
    if (!registry.foodsByName[name]) throw new PrimitiveError(`${fn}: ${name} is not food.`)
    if (!findItem(item.name)) throw new PrimitiveError(`${fn}: no ${name} in inventory.`)
    if (bot.food >= 20) throw new PrimitiveError(`${fn}: not hungry (food ${bot.food}/20), so the bot cannot eat.`)
    await bot.equip(findItem(name), 'hand')
    check()
    await bot.consume()
  }

  // Searching ends a few seconds before the program's time limit, so the program can still finish
  // (and its own code after exploreUntil runs). The search continues in the next program.
  function exploreDeadline (fn, maxSeconds) {
    const want = Number(maxSeconds) > 0 ? Number(maxSeconds) : 60
    const allowed = Math.max(1, Math.min(want, secondsLeft() - 3))
    if (allowed < want && ctx.log) ctx.log(`${fn}: searching for ${Math.round(allowed)} s only (the program's time limit); a later program can continue from here`)
    return Date.now() + allowed * 1000
  }

  // Walk in `direction` ('north'|'south'|'east'|'west' or {x, z}) until checkFn() returns
  // something truthy (which is returned), or until maxSeconds pass (returns null).
  async function exploreUntil (direction, maxSeconds = 60, checkFn = () => null) {
    const fn = 'exploreUntil'
    await takeTableAlong()
    if (typeof direction === 'string' && direction.toLowerCase() === 'down') return digDown(maxSeconds, checkFn)
    let dir = typeof direction === 'string' ? DIRECTIONS[direction.toLowerCase()] : direction
    if (!dir || typeof dir.x !== 'number' || typeof dir.z !== 'number' || (dir.x === 0 && dir.z === 0)) {
      throw new PrimitiveError(`${fn}: direction must be 'north', 'south', 'east', 'west', 'down' or {x, z}, got ${JSON.stringify(direction)}.`)
    }
    const len = Math.hypot(dir.x, dir.z)
    dir = { x: dir.x / len, z: dir.z / len }
    const deadline = exploreDeadline(fn, maxSeconds)
    // Walking around is for things on the surface (trees, animals, sand). A player in a mine goes up first:
    // searching a tunnel for trees found nothing for 50 programs in one run.
    if (underground()) {
      // With a few seconds left (code that tries 'down' first, then 'east'), starting a climb only gets one
      // dig in before the program ends, and the abort left "Digging aborted" errors (§24). The next program
      // can climb with its full time.
      if (deadline - Date.now() < 5000) {
        if (ctx.log) ctx.log(`${fn}: underground, and too little time left to climb to the surface; returning null`)
        return null
      }
      const found = await climbToSurface(deadline, checkFn)
      if (found) return found
      if (underground() && Date.now() >= deadline - 1000) return null // still climbing: the next program continues
      // Reached the surface, or stuck climbing: walk with the time left.
    }
    let stuck = 0
    const triedPrey = new Set()
    const watch = async () => (await checkFn()) || (preyOnTheWay(triedPrey) ? PREY : null)
    while (Date.now() < deadline) {
      check()
      const found = await watch()
      if (found === PREY) { await huntOnTheWay(triedPrey); continue }
      if (found) return found
      const start = bot.entity.position.clone()
      const goal = new goals.GoalXZ(start.x + dir.x * 16, start.z + dir.z * 16)
      const seen = await goToWatching(fn, goal, Math.min(10000, Math.max(1000, deadline - Date.now())), watch)
      if (seen === PREY) { await huntOnTheWay(triedPrey); continue }
      if (seen) return seen
      stuck = bot.entity.position.distanceTo(start) < 2 ? stuck + 1 : 0
      if (stuck >= 3) {
        // Not an error: code can try another direction (it often loops over all four).
        if (ctx.log) ctx.log(`${fn}: stuck, could not move ${typeof direction === 'string' ? direction : 'that way'}; returning null`)
        return null
      }
    }
    const found = await checkFn()
    return found || null
  }

  // Hungry with nothing (good) to eat: any food animal it walks past, like a player would. Searching for
  // cows only cost one run 43 failed search programs; between programs the body already hunts this way.
  const PREY = Symbol('prey')
  function preyOnTheWay (tried) {
    if (!body || !body.enabled()) return null // a hunger reflex: part of the body
    const foods = registry.foodsByName
    if (bot.inventory.items().some((i) => foods[i.name] && !POOR_FOOD.has(i.name))) return null
    if (!(bot.food <= 14 || (bot.health <= 12 && bot.food < 18))) return null
    return bot.nearestEntity((e) => FOOD_ANIMALS.has(e.name) && !tried.has(e.id) && e.position &&
      e.position.distanceTo(bot.entity.position) < 16 && Math.abs(e.position.y - bot.entity.position.y) < 4 &&
      (!perception || perception.canSee(e)))
  }

  async function huntOnTheWay (tried) {
    const prey = preyOnTheWay(tried)
    if (!prey) return
    tried.add(prey.id)
    try {
      await killMob(prey.name, 20)
      if (ctx.log) ctx.log(`exploreUntil: hungry with no food: hunted a ${prey.name} on the way`)
    } catch (err) {
      if (err instanceof ProgramStopped) throw err
      if (ctx.log) ctx.log(`exploreUntil: tried to hunt a ${prey.name} on the way: ${err.message}`)
    }
  }

  // Natural ground over the bot's head (not leaves, logs or something it built), or the bottom of a narrow
  // shaft (solid walls on all sides for 4 blocks up): it is underground. The shaft case matters because the
  // bot digs its own 1x1 shaft down: with the sky showing through it, digDown thought it was still on the
  // surface, kept "descending" to the height it was already at, and gave up as stuck: 19 programs in §24.
  function underground () {
    return roofOverHead() || inShaft()
  }

  function inShaft () {
    const feet = bot.entity.position.floored()
    for (let dy = 1; dy <= 4; dy++) {
      for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
        const b = bot.blockAt(feet.offset(dx, dy, dz))
        if (!b || b.boundingBox !== 'block') return false
      }
    }
    return true
  }

  function roofOverHead () {
    const head = bot.entity.position.floored().offset(0, 2, 0)
    for (let dy = 0; dy < 64; dy++) {
      const b = bot.blockAt(head.offset(0, dy, 0))
      if (!b) return false // above the loaded world
      if (b.boundingBox === 'block' && !NOT_A_ROOF.test(b.name)) return true
    }
    return false
  }

  // Go up until there is open sky above, like a player stuck in a mine: pillar straight up (clear the block
  // over the head, jump, put a block underneath). The pathfinder's own towers stalled in tunnels ("stuck"
  // resets, never digging). Each call continues from where the bot is, so a long climb spans several programs.
  async function climbToSurface (deadline, checkFn) {
    const fn = 'exploreUntil'
    if (ctx.log) ctx.log(`${fn}: underground at y=${Math.floor(bot.entity.position.y)}: climbing to the surface first`)
    let blocked = 0
    while (Date.now() < deadline && underground()) {
      check()
      const found = await checkFn()
      if (found) return found
      const why = await pillarStep()
      if (!why) { blocked = 0; continue }
      blocked++
      if (blocked === 1 && /could not place/.test(why)) continue // often works the second time
      // Sand or gravel overhead is usually near the surface: walking out (the caller does that) works better than
      // climbing. Trying columns to the side for it kept a desert bot "climbing" for 80 programs (§41).
      if (blocked > 2 || /sand or gravel/.test(why)) {
        if (ctx.log) ctx.log(`${fn}: can't climb further at y=${Math.floor(bot.entity.position.y)}: ${why}`)
        return null
      }
      // This column is blocked (water, gravel...): tunnel a few blocks sideways and climb there. Without this
      // a bot under a lake stayed at the same height for 10 programs (§41).
      const here = bot.entity.position.floored()
      const d = TUNNEL_DIRS[tunnelDir++ % 4]
      if (ctx.log) ctx.log(`${fn}: blocked at y=${here.y} (${why}): trying a few blocks to the side`)
      try {
        await goTo(fn, new goals.GoalNearXZ(here.x + d.x * 5, here.z + d.z * 5, 1), Math.min(6000, Math.max(1000, deadline - Date.now())))
      } catch (err) {
        if (err instanceof ProgramStopped) throw err
      }
    }
    if (!underground() && ctx.log) ctx.log(`${fn}: reached the surface at y=${Math.floor(bot.entity.position.y)}`)
    return null
  }

  const SCAFFOLD = ['dirt', 'cobblestone', 'cobbled_deepslate', 'netherrack', 'andesite', 'diorite', 'granite', 'tuff', 'stone']
  const wet = (b) => b && (movements().liquids.has(b.type) || /water|lava/.test(b.name))
  const movements = () => bot.pathfinder.movements

  // A falling sand/gravel entity right above the bot's column.
  function fallingBlockAbove (feet) {
    return Object.values(bot.entities).some((e) => e.name === 'falling_block' && e.position &&
      Math.abs(e.position.x - (feet.x + 0.5)) < 1 && Math.abs(e.position.z - (feet.z + 0.5)) < 1 &&
      e.position.y > feet.y && e.position.y < feet.y + 12)
  }

  const FALLS = /^(gravel|sand|red_sand|suspicious_sand|suspicious_gravel|\w+_concrete_powder)$/
  const falls = (b) => Boolean(b && FALLS.test(b.name))

  // Sand or gravel over the bot's head can't be dug from below: it falls through the bot and lands at its
  // feet, burying it. That killed the bot in §24 (seed 12345), and waiting for it to land didn't help (live
  // test §28). A player steps aside and climbs next to it: dig a 1x2 space beside the bot whose own column
  // is clear, and step in. Returns true if it moved.
  async function stepAside (feet) {
    for (const [dx, dz] of [[1, 0], [0, 1], [-1, 0], [0, -1]]) {
      const side = feet.offset(dx, 0, dz)
      const ground = bot.blockAt(side.offset(0, -1, 0))
      const column = [0, 1, 2, 3].map((dy) => bot.blockAt(side.offset(0, dy, 0)))
      if (!ground || ground.boundingBox !== 'block' || column.some((b) => !b || wet(b) || falls(b))) continue
      if (column.slice(0, 2).some((b) => b.boundingBox !== 'empty' && !b.diggable)) continue
      for (const b of [column[1], column[0]]) {
        if (b.boundingBox === 'empty') continue
        const tool = bot.pathfinder.bestHarvestTool(b)
        if (tool) await bot.equip(tool, 'hand')
        await bot.dig(b, true)
      }
      try {
        await goTo('exploreUntil', new goals.GoalBlock(side.x, side.y, side.z), 4000)
      } catch (err) {
        if (err instanceof ProgramStopped) throw err
      }
      if (!bot.entity.position.floored().equals(feet)) {
        if (ctx.log) ctx.log(`exploreUntil: sand or gravel above: stepped aside to climb next to it`)
        return true
      }
    }
    return false
  }

  // One block up. Returns null on success, or why it can't.
  async function pillarStep () {
    return yielding(async () => {
      const feet = bot.entity.position.floored()
      const above = feet.offset(0, 2, 0)
      if (falls(bot.blockAt(above)) || (bot.blockAt(above)?.boundingBox === 'block' && falls(bot.blockAt(above.offset(0, 1, 0))))) {
        return (await stepAside(feet)) ? null : 'sand or gravel above, and no clear column next to it'
      }
      // Falling sand/gravel refills the spot. Wait for each falling block to land before looking again: after
      // only 4 ticks the spot still read empty, the bot jumped, and the gravel landed on its head. It
      // suffocated (§24, seed 12345) and lost its iron pickaxe.
      for (let tries = 0; tries < 12; tries++) {
        const b = bot.blockAt(above)
        if (!b || b.boundingBox === 'empty') {
          if (!fallingBlockAbove(feet)) break
          await bot.waitForTicks(5)
          continue
        }
        if (wet(b)) return `${b.name} above`
        for (const d of [[0, 1, 0], [1, 0, 0], [-1, 0, 0], [0, 0, 1], [0, 0, -1]]) {
          if (wet(bot.blockAt(above.offset(...d)))) return 'water or lava behind the block above'
        }
        if (!bot.canDigBlock(b) && !b.diggable) return `can't dig ${b.name}`
        const tool = bot.pathfinder.bestHarvestTool(b)
        if (tool) await bot.equip(tool, 'hand')
        try {
          await bot.dig(b, true)
        } catch (err) {
          // "Digging aborted": the pathfinder (stopping after the last walk) or a body reflex cancelled it.
          // It cost 27 programs on seed 24680 in §24. Dig again on the next try.
          if (err instanceof ProgramStopped || ctx.aborted || !/aborted/i.test(err.message)) throw err
        }
        await bot.waitForTicks(4)
      }
      if (fallingBlockAbove(feet)) return 'sand or gravel is still falling from above'
      const head = bot.blockAt(above)
      if (head && head.boundingBox !== 'empty') return `${head.name} keeps refilling the space above`
      if (wet(head)) return 'water above'
      const block = SCAFFOLD.map(findItem).find(Boolean)
      if (!block) return 'no block to stand on (dirt or cobblestone)'
      const ground = bot.blockAt(feet.offset(0, -1, 0))
      if (!ground || ground.boundingBox !== 'block') return 'nothing solid to build on'
      await bot.equip(block, 'hand')
      await bot.look(bot.entity.yaw, -Math.PI / 2, true)
      bot.setControlState('jump', true)
      try {
        // Place near the top of the jump (about +1.25). At +1.0 the server often still had the bot inside the
        // block's space and refused it ("the block is still air"): no climbing at all on 2026-12-02 (§23).
        for (let t = 0; t < 20 && bot.entity.position.y < feet.y + 1.15; t++) await bot.waitForTicks(1)
        await bot.placeBlock(ground, new Vec3(0, 1, 0))
      } catch (err) {
        if (err instanceof ProgramStopped) throw err
      } finally {
        bot.setControlState('jump', false)
      }
      for (let t = 0; t < 20 && !bot.entity.onGround; t++) await bot.waitForTicks(1)
      if (Math.floor(bot.entity.position.y) <= feet.y) return 'could not place a block underneath'
      return null
    })
  }

  const valuableIds = VALUABLE_ORES.map((n) => registry.blocksByName[n]).filter(Boolean).map((b) => b.id)

  // Mine any valuable ore the bot can see within reach (and has the tool for). Returns how many it mined.
  async function grabOresInReach () {
    let mined = 0
    for (const pos of findBlocks({ matching: valuableIds, maxDistance: 4.5, count: 8 })) {
      check()
      // Each ore can take a walk of up to 8 s: §24 had 16 timeouts right after grabbing ores in the walls.
      if (secondsLeft() < 6) break
      const block = bot.blockAt(pos)
      if (!block || !valuableIds.includes(block.type)) continue
      // Nothing the bot makes needs copper or lapis (the bots ended §24 with 33 to 93 raw_copper, and each one
      // costs seconds of searching). Enough of the others too; iron is always worth taking, coal up to 16.
      const drop = ORE_DROPS[block.name.replace(/^deepslate_/, '')]
      if (drop && /copper|lapis/.test(drop) && !(ctx.task || '').includes(drop)) continue
      if (drop && !/coal|iron/.test(drop) && countOf(drop) >= 8) continue
      if (drop === 'coal' && countOf('coal') >= 16 && !(ctx.task || '').includes('coal')) continue // plenty to smelt with
      if (block.harvestTools && !bot.inventory.items().some((i) => block.harvestTools[i.type])) continue
      try {
        await goTo('exploreUntil', new goals.GoalLookAtBlock(block.position, bot.world, { reach: 4 }), 8000)
        if (!await digBlock(block)) continue
        mined++
        if (ctx.log) ctx.log(`exploreUntil: mined ${block.name} seen in the tunnel wall`)
        await collectDrops(block.position)
      } catch (err) {
        if (err instanceof ProgramStopped) throw err
      }
    }
    return mined
  }

  // Move toward `goal`, calling checkFn() every 10 ticks on the way; stop as soon as it returns something.
  async function goToWatching (fn, goal, maxMs, checkFn) {
    let found = null
    let done = false
    const watcher = (async () => {
      while (!done) {
        await bot.waitForTicks(10)
        if (done || ctx.aborted) return
        try { found = await checkFn() } catch { found = null }
        if (found) { done = true; stopPathfinder() }
      }
    })()
    try {
      await goTo(fn, goal, maxMs)
    } catch (err) {
      if (err instanceof ProgramStopped) throw err
    } finally {
      done = true
      await watcher
    }
    return found
  }

  // One block of a 1x2 tunnel toward `d`, dug directly. Returns false (and digs nothing) when anything but plain
  // rock is ahead: a drop, water or lava next to it, sand or gravel. The pathfinder plans every stretch anew
  // and took ~2.5 s per block; digging ore tunnels is most of a run's time (§41).
  async function tunnelStep (d) {
    check()
    return yielding(async () => {
      const p = bot.entity.position
      const feet = new Vec3(Math.floor(p.x), Math.floor(p.y + 0.1), Math.floor(p.z))
      const cells = [feet.offset(d.x, 1, d.z), feet.offset(d.x, 0, d.z)]
      const ground = bot.blockAt(feet.offset(d.x, -1, d.z))
      const roof = bot.blockAt(feet.offset(d.x, 2, d.z))
      if (!ground || ground.boundingBox !== 'block' || !roof || falls(roof)) return false
      for (const c of cells) {
        const b = bot.blockAt(c)
        if (!b || wet(b) || falls(b) || (b.boundingBox !== 'empty' && !b.diggable)) return false
        for (const f of PLACE_FACES) if (wet(bot.blockAt(c.plus(f)))) return false
      }
      for (const c of cells) {
        const b = bot.blockAt(c)
        if (b.boundingBox === 'empty') continue
        const tool = bot.pathfinder.bestHarvestTool(b)
        if (tool && (!bot.heldItem || bot.heldItem.type !== tool.type)) await bot.equip(tool, 'hand')
        await bot.dig(b, true)
        check()
      }
      const to = cells[1].offset(0.5, 0, 0.5)
      const away = () => Math.hypot(to.x - bot.entity.position.x, to.z - bot.entity.position.z)
      await bot.lookAt(to.offset(0, 1.6, 0), true)
      bot.setControlState('forward', true)
      try {
        for (let t = 0; t < 15 && away() > 0.35; t++) await bot.waitForTicks(1)
      } finally {
        bot.setControlState('forward', false)
      }
      return away() < 0.8
    })
  }

  // The last pickaxe wore out while mining: make another here if it can (cobblestone is everywhere; sticks must
  // have been brought along). Without one it stops: digging on by hand is slow and drops no ore.
  async function replacePickaxe () {
    if (bot.inventory.items().some((i) => i.name.endsWith('_pickaxe'))) return
    try {
      if (countOf('stick') < 2 && planksInInventory() >= 2) await craftItem('stick', 4)
      await craftItem('stone_pickaxe', 1)
      if (ctx.log) ctx.log('the pickaxe wore out: made a new stone_pickaxe')
    } catch (err) {
      if (err instanceof ProgramStopped) throw err
      throw new PrimitiveError(`exploreUntil: the bot has no pickaxe to dig down with (it wore out). Craft one first. (${err.message})`)
    }
  }

  // Look for ore like a player: go to the height where that ore is common (oreBand: from the step text),
  // then strip-mine (tunnel sideways) there. Above the band it digs down, below it climbs up. It checks
  // checkFn() continuously and mines other valuable ores it passes in the walls. The pathfinder digs a
  // safe path (avoids lava, big drops and deep water). Each call continues from where the bot is, so a
  // long search can span several programs. Returns checkFn's value, or null after maxSeconds / when stuck.
  async function digDown (maxSeconds, checkFn) {
    const fn = 'exploreUntil'
    const deadline = exploreDeadline(fn, maxSeconds)
    const left = () => Math.max(1000, deadline - Date.now())
    const [low, high] = oreBand(ctx.task)
    const mid = Math.round((low + high) / 2)
    let stuck = 0
    let said = false
    const stats = { dug: 0, ms: 0, paths: 0 }
    const report = (found) => {
      if (ctx.log && (stats.dug || stats.paths)) ctx.log(`${fn}: tunnelled ${stats.dug} blocks in ${Math.round(stats.ms / 1000)} s, pathfinder ${stats.paths}x`)
      return found
    }
    while (Date.now() < deadline) {
      check()
      let found = await checkFn()
      if (found) return report(found)
      await replacePickaxe()
      await grabOresInReach()
      found = await checkFn()
      if (found) return found
      const pos = bot.entity.position
      const y = Math.floor(pos.y)
      const before = pos.clone()
      if (y < low) {
        // Too deep for this ore (e.g. coal from a tunnel at y 16): climb to the band.
        if (!said && ctx.log) { ctx.log(`${fn}: at y=${y}, below where this ore is common (y ${low} to ${high}): climbing up`); said = true }
        const why = await pillarStep()
        if (why) { stuck++; tunnelDir++ } else stuck = 0
        if (stuck >= 3) return report(null)
        continue
      }
      let goal
      if (y > high || !underground()) {
        if (!said && ctx.log) { ctx.log(`${fn}: digging down to where this ore is common (y ${low} to ${high})`); said = true }
        // Descend (always at least a few blocks: GoalY(y) when already at mid did nothing and looked "stuck").
        goal = new goals.GoalY(y > mid ? Math.max(mid, y - 4) : y - 3)
      } else {
        const d = TUNNEL_DIRS[tunnelDir % 4] // strip-mine at this height
        let steps = 0
        const t0 = Date.now()
        try {
          stopPathfinder()
          while (steps < 6 && Date.now() < deadline && await tunnelStep(d)) {
            steps++
            stats.dug++
            found = await checkFn()
            if (found) { stats.ms += Date.now() - t0; return report(found) }
            if (steps % 2 === 0) await grabOresInReach()
          }
        } catch (err) {
          if (err instanceof ProgramStopped) throw err
        }
        stats.ms += Date.now() - t0
        if (steps > 0) { stuck = 0; continue }
        stats.paths++
        // A cave, water or gravel ahead: let the pathfinder find a safe way.
        goal = new goals.GoalBlock(Math.floor(pos.x) + d.x * 6, y, Math.floor(pos.z) + d.z * 6)
      }
      found = await goToWatching(fn, goal, Math.min(15000, left()), checkFn)
      if (found) return report(found)
      if (bot.entity.position.distanceTo(before) < 1.5) {
        stuck++
        tunnelDir++ // blocked (water, lava, bedrock...): turn
        if (goal instanceof goals.GoalY) {
          // Can't dig down here (water below, a cave the pathfinder won't drop into): try a few blocks away.
          // It retried the same spot for 7 programs on a desert seed (§41).
          const d = TUNNEL_DIRS[tunnelDir % 4]
          try {
            await goTo(fn, new goals.GoalNearXZ(Math.floor(pos.x) + d.x * 8, Math.floor(pos.z) + d.z * 8, 2), Math.min(8000, left()))
          } catch (err) {
            if (err instanceof ProgramStopped) throw err
          }
        }
      } else stuck = 0
      if (stuck >= 4) {
        if (ctx.log) ctx.log(`${fn}: stuck digging at y=${y}; returning null`)
        return report(null)
      }
    }
    const found = await checkFn()
    return report(found || null)
  }

  return { mineBlock, craftItem, smeltItem, placeItem, moveTo, equip, killMob, eat, exploreUntil }
}

// Blocks the pathfinder may build steps/towers with (e.g. to climb out of a pit), like a player would.
// Cobblestone only above a reserve, so it doesn't eat what a furnace (8) or stone tools (3) need.
const FREE_SCAFFOLD = ['dirt', 'netherrack', 'andesite', 'diorite', 'granite', 'tuff', 'cobbled_deepslate']
const COBBLE_RESERVE = 16

function refreshScaffolding (bot) {
  const movements = bot.pathfinder.movements
  if (!movements) return
  const names = [...FREE_SCAFFOLD]
  const cobble = bot.inventory.items().filter((i) => i.name === 'cobblestone').reduce((n, i) => n + i.count, 0)
  if (cobble > COBBLE_RESERVE) names.push('cobblestone')
  movements.scafoldingBlocks = names.map((n) => bot.registry.itemsByName[n]).filter(Boolean).map((i) => i.id)
}

// Iron pickaxes dig stone fastest, so they were worn out on stone and a second one had to be made for diamonds
// (§41). Keep the last PICKAXE_RESERVE uses of one for ores a stone pickaxe can't mine.
const PICKAXE_RESERVE = 40
function saveGoodPickaxe (bot) {
  const best = bot.pathfinder.bestHarvestTool
  if (best.saves) return
  const wrapped = (block) => {
    const tool = best(block)
    if (!tool || !/^(iron|diamond)_pickaxe$/.test(tool.name)) return tool
    let left = Infinity
    try { left = tool.maxDurability - (tool.durabilityUsed || 0) } catch {}
    if (!(left <= PICKAXE_RESERVE)) return tool
    const plain = bot.inventory.items().find((i) => i.name === 'stone_pickaxe')
    return plain && (!block.harvestTools || block.harvestTools[plain.type]) ? plain : tool
  }
  wrapped.saves = true
  bot.pathfinder.bestHarvestTool = wrapped
}

function setupMovements (bot) {
  const movements = new Movements(bot)
  bot.pathfinder.setMovements(movements)
  // Swimming costs extra, so routes go around lakes when they can: the bot ran out of air (and met
  // drowned) a lot when water cost the same as walking (default liquidCost 1).
  movements.liquidCost = 6
  // Kelp, seagrass and bubble columns are water too: don't break blocks next to them (it floods the tunnel).
  for (const n of ['kelp', 'kelp_plant', 'seagrass', 'tall_seagrass', 'bubble_column']) {
    const b = bot.registry.blocksByName[n]
    if (b) movements.liquids.add(b.id)
  }
  // Never drop or dig down into water deeper than 1 block. The default lands in water of any depth, and
  // digging down for ore kept dropping the bot into flooded caves: 62 low-air stops and 3 drownings in one run.
  const landing = movements.getLandingBlock.bind(movements)
  movements.getLandingBlock = (node, dir) => {
    const block = landing(node, dir)
    if (block && block.liquid && movements.getBlock(block.position, 0, -1, 0).liquid) return null
    return block
  }
  saveGoodPickaxe(bot)
  // Default is 5 s, too short to plan long routes through rock (e.g. back up to base from a mine).
  bot.pathfinder.thinkTimeout = 20000
  refreshScaffolding(bot)
}

module.exports = { makePrimitives, setupMovements, PrimitiveError, ProgramStopped, VALUABLE_ORES }
