// Owner: A
// Builds the observation described in docs/interface.md §2.

const SCHEMA_VERSION = 2

// Left out of nearby_blocks to keep prompts short (docs/interface.md §2).
const IGNORED_BLOCKS = new Set(['air', 'cave_air', 'void_air', 'water', 'lava', 'bedrock'])

const PASSIVE_TYPES = new Set(['animal', 'passive', 'water_creature', 'ambient'])

const round1 = (n) => Math.round(n * 10) / 10
const stripNs = (s) => (typeof s === 'string' ? s.replace(/^minecraft:/, '') : s)

function inventoryCounts (bot) {
  const counts = {}
  for (const item of bot.inventory.items()) {
    counts[item.name] = (counts[item.name] || 0) + item.count
  }
  return counts
}

// Seen/remembered blocks only (see perception.js), not everything the server sent.
function knownNearbyBlocks (perception, radius) {
  const found = {}
  for (const [d2, e] of perception.knownBlocksNear(radius)) {
    if (IGNORED_BLOCKS.has(e.name)) continue
    const entry = found[e.name]
    if (!entry) found[e.name] = { count: 1, d2, nearest: e }
    else {
      entry.count++
      if (d2 < entry.d2) { entry.d2 = d2; entry.nearest = e }
    }
  }
  const out = {}
  for (const [name, e] of Object.entries(found).sort((a, b) => b[1].count - a[1].count)) {
    out[name] = { count: e.count, nearest: { x: e.nearest.x, y: e.nearest.y, z: e.nearest.z } }
  }
  return out
}

// All loaded blocks (x-ray). Only used when no perception is given (tests/debugging).
function nearbyBlocks (bot, radius) {
  const center = bot.entity.position.floored()
  const r2 = radius * radius
  const found = {}
  for (let dx = -radius; dx <= radius; dx++) {
    for (let dy = -radius; dy <= radius; dy++) {
      for (let dz = -radius; dz <= radius; dz++) {
        const d2 = dx * dx + dy * dy + dz * dz
        if (d2 > r2) continue
        const block = bot.blockAt(center.offset(dx, dy, dz), false)
        if (!block || IGNORED_BLOCKS.has(block.name)) continue
        const entry = found[block.name]
        if (!entry) {
          found[block.name] = { count: 1, d2, nearest: block.position }
        } else {
          entry.count++
          if (d2 < entry.d2) { entry.d2 = d2; entry.nearest = block.position }
        }
      }
    }
  }
  // Most common first, so the biggest features of the area lead the prompt.
  const out = {}
  for (const [name, e] of Object.entries(found).sort((a, b) => b[1].count - a[1].count)) {
    out[name] = { count: e.count, nearest: { x: e.nearest.x, y: e.nearest.y, z: e.nearest.z } }
  }
  return out
}

function entityKind (entity) {
  if (entity.type === 'player') return 'player'
  if (entity.name === 'item') return 'item'
  if (entity.type === 'hostile') return 'hostile'
  if (PASSIVE_TYPES.has(entity.type)) return 'passive'
  return 'other'
}

function nearbyEntities (bot, radius, perception) {
  const me = bot.entity.position
  const list = []
  for (const entity of Object.values(bot.entities)) {
    if (entity === bot.entity || !entity.position) continue
    const distance = entity.position.distanceTo(me)
    if (distance > radius) continue
    if (perception && !perception.canSee(entity)) continue // behind a wall
    const e = {
      name: entity.name || entity.username || 'unknown',
      kind: entityKind(entity),
      distance: round1(distance),
      position: { x: round1(entity.position.x), y: round1(entity.position.y), z: round1(entity.position.z) }
    }
    if (e.kind === 'player' && entity.username) e.name = entity.username
    if (e.kind === 'item') {
      const dropped = entity.getDroppedItem && entity.getDroppedItem()
      if (dropped) { e.item = dropped.name; e.count = dropped.count }
    }
    list.push(e)
  }
  return list.sort((a, b) => a.distance - b.distance)
}

function biomeName (bot) {
  const block = bot.blockAt(bot.entity.position.floored())
  if (!block || !block.biome) return null
  // On 1.21.1 the block's biome object often has only an id; look the name up in the server's registry.
  const name = block.biome.name || (bot.registry.biomes[block.biome.id] || {}).name
  return name ? stripNs(name) : null
}

// Remembered crafting tables / furnaces at any distance (the bot walks back to them like a player).
function knownPlaces (bot, perception) {
  if (!perception) return {}
  const out = {}
  for (const name of ['crafting_table', 'furnace']) {
    const id = bot.registry.blocksByName[name].id
    const found = perception.findBlocks({ matching: id, maxDistance: 256, count: 3 })
    if (found.length) {
      out[name] = found.map((p) => ({ x: p.x, y: p.y, z: p.z, distance: round1(p.offset(0.5, 0.5, 0.5).distanceTo(bot.entity.position)) }))
    }
  }
  return out
}

function observe (bot, { radius = 16, perception = null } = {}) {
  const pos = bot.entity.position
  return {
    schema_version: SCHEMA_VERSION,
    tick: Number(bot.time.age),
    position: { x: round1(pos.x), y: round1(pos.y), z: round1(pos.z) },
    dimension: stripNs(bot.game.dimension),
    biome: biomeName(bot),
    health: Math.round(bot.health),
    food: Math.round(bot.food),
    time_of_day: bot.time.timeOfDay,
    is_night: !bot.time.isDay,
    inventory: inventoryCounts(bot),
    equipped: bot.heldItem ? bot.heldItem.name : null,
    nearby_blocks: perception ? knownNearbyBlocks(perception, radius) : nearbyBlocks(bot, radius),
    nearby_entities: nearbyEntities(bot, radius, perception),
    known_places: knownPlaces(bot, perception)
  }
}

module.exports = { observe, inventoryCounts, SCHEMA_VERSION }
