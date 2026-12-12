// Owner: A
// What the bot can know about the world, like a human player.
//
// The server sends full chunk data (including ore buried in solid stone), the same as it does to a normal
// game client. A player never sees those blocks, and reading them would be x-ray. So the bot only knows a
// block when it has SEEN it:
//   - the block is exposed (one of its faces touches air/water/plants), and
//   - a straight line from the bot's eyes to that face isn't blocked by another block.
// Seen blocks are remembered (players remember where things are) and the memory follows block changes.
// The observation, the primitives and the code's bot.findBlock / bot.findBlocks all use only this memory.
//
// Not hidden: the pathfinder still plans walking routes with the real terrain (see docs/interface.md).

const { Vec3 } = require('vec3')

const FACES = [
  new Vec3(1, 0, 0), new Vec3(-1, 0, 0), new Vec3(0, 1, 0),
  new Vec3(0, -1, 0), new Vec3(0, 0, 1), new Vec3(0, 0, -1)
]
const IGNORED = new Set(['air', 'cave_air', 'void_air'])
const SCAN_EVERY_TICKS = 10
const MAX_MEMORY = 300000
const HORIZON = 96 // blocks; the server sends chunks to about 128 (view-distance 8)
const HORIZON_RAYS = 48 // around the bot
const HORIZON_PITCHES = [-0.3, -0.15, -0.05, 0.04, 0.12, 0.25] // radians, from looking down a little to up a little
const HORIZON_EVERY_TICKS = 40
const HORIZON_KEEP = /(_log|_leaves)$/


const key = (p) => `${p.x},${p.y},${p.z}`

function createPerception (bot, { radius = 16, scanRadius = 24 } = {}) {
  const memory = new Map() // "x,y,z" -> { name, x, y, z }
  let lastScanTick = -Infinity
  let tick = 0
  let lastScanMs = 0

  const eye = () => bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0)
  const byState = bot.registry.blocksByStateId

  // Cheap block lookups by state id (no Block objects): this runs ~50k times per scan.
  function infoAt (pos) {
    const id = bot.world.getBlockStateId(pos)
    return id === undefined ? null : byState[id] || null
  }
  // Light passes through these (so blocks behind them can be seen).
  function seeThrough (info) {
    return !info || info.boundingBox === 'empty' || info.name.endsWith('glass') || info.name.endsWith('glass_pane')
  }

  function remember (pos, name) {
    const k = key(pos)
    if (!name || IGNORED.has(name)) { memory.delete(k); return }
    if (memory.size >= MAX_MEMORY && !memory.has(k)) forgetFarthest()
    memory.set(k, { name, x: pos.x, y: pos.y, z: pos.z })
  }

  // Memory full: forget the farthest quarter (never crafting tables or furnaces). It used to stop remembering
  // anything new, so on a long desert run a crafting table the bot had just placed was "not there" (§41).
  function forgetFarthest () {
    const me = bot.entity ? bot.entity.position : new Vec3(0, 0, 0)
    const far = [...memory.entries()]
      .filter(([, e]) => e.name !== 'crafting_table' && e.name !== 'furnace')
      .map(([k, e]) => [(e.x - me.x) ** 2 + (e.y - me.y) ** 2 + (e.z - me.z) ** 2, k])
      .sort((a, b) => b[0] - a[0])
    for (const [, k] of far.slice(0, Math.floor(MAX_MEMORY / 4))) memory.delete(k)
  }

  // Is any exposed face of the block at `pos` visible from the eye?
  function visible (pos, from) {
    for (const f of FACES) {
      if (!seeThrough(infoAt(pos.plus(f)))) continue
      const faceCenter = pos.offset(0.5 + f.x * 0.501, 0.5 + f.y * 0.501, 0.5 + f.z * 0.501)
      const toEye = from.minus(faceCenter)
      if (toEye.x * f.x + toEye.y * f.y + toEye.z * f.z <= 0) continue // face points away from the bot
      const dist = toEye.norm()
      if (dist < 0.01) return true
      const dir = faceCenter.minus(from).scaled(1 / dist)
      const hit = bot.world.raycast(from, dir, dist + 0.6)
      if (!hit || hit.position.equals(pos)) return true
    }
    return false
  }

  // Look around: add every visible block within scanRadius to memory.
  function scan () {
    if (!bot.entity) return
    lastScanTick = tick
    const t0 = Date.now()
    const from = eye()
    const center = bot.entity.position.floored()
    const r = scanRadius
    const r2 = r * r
    for (let dx = -r; dx <= r; dx++) {
      for (let dy = -r; dy <= r; dy++) {
        for (let dz = -r; dz <= r; dz++) {
          if (dx * dx + dy * dy + dz * dz > r2) continue
          const pos = center.offset(dx, dy, dz)
          const info = infoAt(pos)
          if (!info) continue // not loaded
          if (IGNORED.has(info.name)) {
            if (memory.size) memory.delete(key(pos))
            continue
          }
          if (memory.get(key(pos))?.name === info.name) continue // already known
          if (visible(pos, from)) remember(pos, info.name)
        }
      }
    }
    lastScanMs = Date.now() - t0
  }

  // Look at the horizon, like a player in a desert who sees a tree 80 blocks away: cast rays outward and remember
  // the first block each one hits (only what is in plain sight, so still no x-ray). The scan above only reaches
  // scanRadius blocks; without this the bot walked past a forest 30 blocks off its path (§41).
  function horizonScan () {
    if (!bot.entity) return
    const from = eye()
    for (let i = 0; i < HORIZON_RAYS; i++) {
      const yaw = (i / HORIZON_RAYS) * 2 * Math.PI
      for (const pitch of HORIZON_PITCHES) {
        const dir = new Vec3(-Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch), -Math.cos(yaw) * Math.cos(pitch))
        let hit = null
        try { hit = bot.world.raycast(from, dir, HORIZON) } catch {}
        // Only trees: that is what it looks for, and remembering every far block filled the memory (§41).
        if (hit && hit.position && HORIZON_KEEP.test(hit.name || '') && hit.position.distanceTo(from) > scanRadius) remember(hit.position, hit.name)
      }
    }
  }

  function ensureFresh () {
    if (tick - lastScanTick >= 5) scan()
  }

  // Keep the memory in step with the world: mined blocks disappear, placed ones appear.
  bot.on('blockUpdate', (oldBlock, newBlock) => {
    if (!newBlock) return
    const k = key(newBlock.position)
    if (memory.has(k)) remember(newBlock.position, newBlock.name)
  })
  bot.on('physicsTick', () => {
    tick++
    if (tick - lastScanTick >= SCAN_EVERY_TICKS) scan()
    if (tick % HORIZON_EVERY_TICKS === 0) horizonScan()
  })

  function toMatcher (matching) {
    if (typeof matching === 'function') return (entry) => { const b = bot.blockAt(new Vec3(entry.x, entry.y, entry.z)); return b && matching(b) }
    const ids = new Set(Array.isArray(matching) ? matching : (matching instanceof Set ? [...matching] : [matching]))
    const names = new Set([...ids].map((id) => bot.registry.blocks[id] && bot.registry.blocks[id].name).filter(Boolean))
    return (entry) => names.has(entry.name)
  }

  // Same options as Mineflayer's bot.findBlocks, but only over seen/remembered blocks.
  function findBlocks ({ matching, maxDistance = 16, count = 1, point = null } = {}) {
    ensureFresh()
    const match = toMatcher(matching)
    const origin = point || bot.entity.position
    const md2 = maxDistance * maxDistance
    const found = []
    for (const entry of memory.values()) {
      const dx = entry.x + 0.5 - origin.x; const dy = entry.y + 0.5 - origin.y; const dz = entry.z + 0.5 - origin.z
      const d2 = dx * dx + dy * dy + dz * dz
      if (d2 <= md2 && match(entry)) found.push([d2, entry])
    }
    found.sort((a, b) => a[0] - b[0])
    return found.slice(0, count).map(([, e]) => new Vec3(e.x, e.y, e.z))
  }

  function findBlock (options = {}) {
    const [pos] = findBlocks({ ...options, count: 1 })
    return pos ? bot.blockAt(pos) : null
  }

  // Known blocks within radius, for the observation.
  function knownBlocksNear (r = radius) {
    ensureFresh()
    const origin = bot.entity.position
    const r2 = r * r
    const out = []
    for (const e of memory.values()) {
      const dx = e.x + 0.5 - origin.x; const dy = e.y + 0.5 - origin.y; const dz = e.z + 0.5 - origin.z
      const d2 = dx * dx + dy * dy + dz * dz
      if (d2 <= r2) out.push([d2, e])
    }
    return out
  }

  // Can the bot see this entity (no block between its eyes and the entity)?
  function canSee (entity) {
    const from = eye()
    const target = entity.position.offset(0, (entity.height || 1) * 0.6, 0)
    const dist = target.distanceTo(from)
    if (dist < 0.5) return true
    const hit = bot.world.raycast(from, target.minus(from).scaled(1 / dist), dist)
    return !hit || hit.position.distanceTo(from) >= dist - 0.5
  }

  const knows = (pos) => memory.has(key(pos.floored ? pos.floored() : pos))

  // Memory survives bot restarts within the same world (state dir + world tag), never across worlds.
  function save (file, world) {
    try { require('node:fs').writeFileSync(file, JSON.stringify({ world, blocks: [...memory.values()] })) } catch (err) {
      console.error('[perception] could not save memory:', err.message)
    }
  }
  function load (file, world) {
    try {
      const data = JSON.parse(require('node:fs').readFileSync(file, 'utf8'))
      if (data.world !== world) return 0
      for (const e of data.blocks) memory.set(key(e), e)
      return data.blocks.length
    } catch { return 0 }
  }

  return { scan, findBlocks, findBlock, knownBlocksNear, canSee, remember, knows, save, load, size: () => memory.size, lastScanMs: () => lastScanMs }
}

module.exports = { createPerception }
