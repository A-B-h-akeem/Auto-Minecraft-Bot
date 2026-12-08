# Bot <-> Agent interface contract

**Status: v2 (2026-11-23). v1 was agreed on Day 1.** v2 adds the bot's body: the `Interrupted` error, the `interrupt` and `world` event types, reflexes during programs, and the agent choosing a shorter `timeout_ms`. The shapes are unchanged, so the v1 fixtures still parse.
Any change after that bumps `schema_version` and needs all three owners to agree.

Sample messages are in `tests/fixtures/`. B and C build and test against those, while A makes the bot produce exactly the same shapes.

---

## 1. Transport

The bot (Node, Owner A) runs a small HTTP server on `localhost:$BOT_BRIDGE_PORT` (default `3000`).
The agent (Python, Owners B/C) is the client. All bodies are JSON (UTF-8).

| Method | Path       | Body              | Returns                       | Use |
|--------|------------|-------------------|-------------------------------|-----|
| GET    | `/health`  | none              | `{"ok": true, "connected": bool, "body_enabled": bool}` | Is the bot up and in the game? |
| GET    | `/observe` | none              | **Observation** (§2)          | Read state without acting |
| POST   | `/execute` | **Action** (§3)   | **Result** (§4)               | Run one generated program |
| POST   | `/rest`    | `{"until": "day" \| "healed", "max_ms": N}` | `{"rested_ms", "reason", "events", "observation"}` | The body digs in and waits (v2.1). No generated code, no attempt used |
| POST   | `/body`    | `{"enabled": bool}`  | `{"enabled": bool}`           | Turn the reactive body on or off for the run (v2.2). Off: no reflexes, interrupts, chores or rests, like Voyager's bot. The agent sends it at the start of every run (`use_body`) |

- One `/execute` (or `/rest`) at a time. A second call while one is running gets HTTP `409`.
- `/rest` (added 2026-11-23): the body digs a covered 3-deep hole (when on the surface or with mobs in sight) and waits until morning (`until: "day"`) or until health is 16+ (`until: "healed"`), at most `max_ms` (capped at 600 000). Healing needs food 18+: with no food to eat it returns at once, saying why. The agent rests before surface work at night (trees, animals) and when health is 10 or less (`agent/main.py`, `rest_if_needed`).
- HTTP `200` means the bridge worked, **even if the program failed**. A program failure shows up as `"success": false` inside the Result.
- HTTP `5xx` means the bridge itself broke (for example, the bot disconnected). The agent should stop the run and log it, not retry the task.

## 2. Observation (bot -> agent)

Fixture: `tests/fixtures/observation_spawn.json`

```jsonc
{
  "schema_version": 1,
  "tick": 1840,                      // server game time, increases monotonically
  "position": {"x": 105.5, "y": 144.0, "z": -23.5},
  "dimension": "overworld",
  "biome": "forest",                 // biome at the bot's feet
  "health": 20,                      // 0–20
  "food": 20,                        // 0–20
  "time_of_day": 1840,               // 0–24000 (0 = sunrise, 6000 = noon, 13000 = night)
  "is_night": false,
  "inventory": {"oak_log": 3, "stick": 2},   // item name -> total count; {} when empty
  "equipped": "wooden_pickaxe",      // item in main hand, or null
  "nearby_blocks": {                 // within observe_radius (16) blocks
    "oak_log": {"count": 14, "nearest": {"x": 108, "y": 144, "z": -21}},
    "stone":   {"count": 230, "nearest": {"x": 104, "y": 140, "z": -23}}
  },
  "nearby_entities": [               // within observe_radius (16) blocks, sorted nearest first
    {"name": "cow", "kind": "passive", "distance": 7.2,
     "position": {"x": 111.3, "y": 143.0, "z": -26.8}}
  ],
  "known_places": {                  // remembered crafting tables / furnaces at ANY distance (nearest 3 each)
    "furnace": [{"x": 27, "y": 68, "z": 12, "distance": 54.3}]
  }
}
```

Rules:
- **Names are Minecraft IDs without the `minecraft:` prefix** (`oak_log`, not "Oak Log"). The same names are used in tasks, the verifier and the skill library.
- **Perception is like a player's, no x-ray** (`bot/src/perception.js`). `nearby_blocks` lists only blocks the bot has **seen**: exposed to air and in line of sight from its eyes. Seen blocks are remembered, and memory updates when blocks change. Ore buried in stone is unknown until the bot digs near it. `nearby_entities` leaves out mobs behind walls.
- `known_places` lists crafting tables and furnaces the bot remembers, up to 256 blocks away. `craftItem` and `smeltItem` walk back to the nearest one when none is within 32 blocks, like a player returning to base.
- `observe_radius` is 16 blocks for both blocks and entities, set in `configs/game.yaml`.
- `nearby_blocks` leaves out `air`, `cave_air`, `void_air`, `water`, `lava` and `bedrock`. That's to keep the prompt short; ask A if you need them.
- `kind` is one of `"hostile" | "passive" | "player" | "item" | "other"`. Dropped items appear as `{"name": "item", "item": "oak_log", "count": 1, ...}`.
- Numbers: block positions are integers, entity positions and `distance` are rounded to 1 decimal place.

## 3. Action (agent -> bot)

Fixture: `tests/fixtures/action_mine_logs.json`

```jsonc
{
  "task": "Mine 3 oak logs",         // for logging; also a hint: exploreUntil('down') reads "mine N <ore>_ore" from it to pick the mining height
  "code": "await mineBlock('oak_log', 3)\nlog('done')",
  "timeout_ms": 20000                // optional; default and maximum = program_timeout_seconds from configs/game.yaml (60 s)
}
```

How `code` runs:
- `code` is the **body of an async function**. The bot wraps it as `async () => { <code> }` and awaits it. Top-level `await` works. Defining helper functions inside the code works.
- These names are in scope. Nothing else is: no `require`, `process` or file system.
  - `bot`: the Mineflayer bot
  - `mcData`: minecraft-data for 1.21.1
  - `Vec3`
  - `log(...args)`: writes a line to the Result's `events` (use this instead of `console.log`)
  - **primitives** (Owner A; signatures, defaults and return values in `bot/src/primitives/README.md`):
    `mineBlock(name, count)`, `craftItem(name, count)`, `smeltItem(name, fuel, count)`,
    `placeItem(name, position?)`, `moveTo(x, y, z, range)`, `equip(name, destination)`,
    `killMob(name, maxSeconds)`, `eat(name)`, `exploreUntil(direction, maxSeconds, checkFn)` (direction may be `'down'`: dig down looking for ore)
  - **stored skills**: before each program, every `skills/library/*.js` file is run in the same scope, so the functions it declares can be called directly. Provisional format until Owner C fixes it: one file per skill, `<name>.js`, holding one `async function <name>(...) { ... }` that uses only the names above. A file that fails to load is skipped and reported as a `log` event.
- `setTimeout`, `require`, `process`, `eval` and `new Function` are **not** available. Wait with `await bot.waitForTicks(n)` (20 ticks = 1 second).
- Primitives **throw** on failure with a readable message (for example `"No oak_log within 32 blocks"`). The agent feeds that message back to the LLM for self-correction.

- Perception applies to generated code too: `bot.findBlock` / `bot.findBlocks` search only seen blocks. `bot.blockAt` answers only for remembered blocks or blocks within reach (4.5 blocks), and `bot.world` is not available.

### Known limitations (agent side must handle)
- The pathfinder (`moveTo`, and walking inside primitives) still plans routes with the real terrain, including unseen caves. Only *finding things* is limited to what was seen.
- A blocking loop **before** the first `await` (e.g. `while (true) {}`) is caught and reported as a `Timeout`. A blocking loop **after** an `await` freezes the whole bridge, and no reply ever comes. So the agent must give every `/execute` an HTTP timeout of `timeout_ms + 15 s`. If it fires, treat it as a bridge failure: restart the bot process and log the task as failed.
- `node:vm` limits which names the code can see, but it is not a security boundary. Isolation comes from running the bot in the Docker sandbox (`sandbox/`).

## 4. Result (bot -> agent)

Fixtures (real captures): `result_success.json`, `result_error.json`, `result_timeout.json`, `result_death.json`

```jsonc
{
  "schema_version": 1,
  "success": false,                  // true only if the code finished without throwing
  "timed_out": false,
  "duration_ms": 4210,
  "error": {                         // null when success == true
    "type": "PrimitiveError",        // "PrimitiveError" | "SyntaxError" | "RuntimeError" | "Timeout" | "Interrupted" | "Death" | "Disconnected"
    "message": "No oak_log within 32 blocks",
    "line": 1,                       // line in `code`, or null if unknown
    "stack": "..."                   // trimmed to frames inside `code`
  },
  "events": [                        // in time order, capped at 200 entries
    {"t_ms": 12,   "type": "log",    "text": "starting"},
    {"t_ms": 900,  "type": "chat",   "text": "<Steve> hi"},
    {"t_ms": 3100, "type": "damage", "text": "health 20 -> 17"},
    {"t_ms": 3500, "type": "death",  "text": "Bot died"}
  ],
  "inventory_delta": {"oak_log": 2}, // after minus before; items that didn't change are left out
  "observation": { /* full Observation (§2) after the program ended */ }
}
```

Rules:
- `success` means "the code didn't crash", **not** "the task was done". The verifier (Owner C) decides task success from `observation.inventory` and `inventory_delta`, never from the LLM's opinion and never from `success` alone.
- On timeout the bot stops the program (cancels pathfinding, digging and other actions), returns `timed_out: true` and `error.type: "Timeout"`, and still returns a fresh `observation`.
- **Death fails the task.** If the bot dies, the program stops right away and the Result has `success: false`, `error.type: "Death"`, and a `death` event. The verifier counts the task as failed, whatever the inventory says. The bot respawns before returning, so `observation` is the state after respawn.
- **Deaths and damage while idle** (between two `/execute` calls, e.g. while the LLM is thinking) are put at the start of the next Result's `events` with `t_ms: 0` and text starting `(between programs)`. If the bot died while idle, that Result has `success: false` and `error.type: "Death"`, even if the program itself worked.
- **The body** (`bot/src/body.js`) runs all the time, **during programs too**, and reports what it does as `reflex` events:
  - **Danger:** it fights a visible hostile mob within 6 blocks (or a skeleton that is shooting at it), chasing it if needed. **Creepers** count from 10 blocks; within 7 it **sprints** straight away from them (no route planning). It runs away when health is **10** or less, from a creeper, or from 3+ mobs at 12 health or less. During a program this is a **takeover**: the program's walking and digging pause, and primitives retry the action once the body hands control back. The program's clock keeps running.
  - **Hunger:** it eats the best food it has when food is 14 or less, and **whenever it is hurt and food is under 18**, because health only regenerates at food 18+. Raw chicken only when starving. Never with a crafting table or furnace window open.
  - **Between programs only:** it swims up in water. It **digs a 3-deep hole and covers it** when: health is 10 or less with mobs in sight (any time of day); at night on the surface with 2+ hostile mobs in sight; or while resting (`/rest`). Otherwise: **hungry with no food, it hunts** a visible cow, pig, sheep or chicken; it picks up visible drops within 8 blocks, mines valuable ore within reach (if it has the tool), and looks at nearby mobs.
- **Interrupted:** in an emergency the body stops the program right away: in lava, air below 8/20, a creeper within 7 blocks, health 10 or less with a hostile close, 3+ hostiles close, or a fight lasting over 15 s. The Result has `error.type: "Interrupted"`, an `interrupt` event saying why, and the observation is taken after the body dealt with it (up to 15 s). The code wasn't wrong; the agent re-runs it without asking the LLM (up to 2 times per step).
- **World events** (`world`): night fell or the sun came up, a tool broke, the inventory is full.
- Event `type` is one of `"log" | "chat" | "damage" | "death" | "respawn" | "kicked" | "reflex" | "interrupt" | "world"`.
- **Time limits:** `exploreUntil` stops searching 3 s before the program's time limit and returns `null` (with a `log` event saying so), so the program can still finish. The next program continues the search.

## 5. Logging

The agent logs every Action and Result as-is to `logs/<run_id>/step_<n>.json`, together with the prompt, the LLM response, the model name and the seed (see README rules).

## 6. World resets

Set per experiment in `configs/experiments/<name>.yaml`:

```yaml
reset_world: per_run     # per_run (default) | per_task
```

- `per_run`: each run starts from a fresh world generated from its seed. Within a run the world and inventory carry over, so later tasks build on earlier ones (lifelong learning).
- `per_task`: every task starts from a fresh world and an empty inventory. Use this for controlled single-task benchmarks.
- A reset deletes `server/world-seed<seed>/` and restarts the server, so the world is regenerated from the same seed. The experiment runner (Owner C) does this. The bridge doesn't need a reset endpoint.
- Every run logs which `reset_world` mode it used.

## 7. Decisions (Day 1)

1. Observation radius: 16 blocks for both blocks and entities.
2. The bot dying is a task failure (`error.type: "Death"`).
3. World reset is chosen per experiment, defaulting to `per_run` (§6).
4. Primitives: the Week 1 set is listed in §3. Anything added later must also be added there.
5. (2026-11-23, v2) The bot has an always-on body (§4). Programs are short: the agent asks for `program_seconds` (20 s by default, set per experiment), with more time for smelting and for mining several blocks.
6. (2026-11-23, v2.1) `/rest` route; survival changes to the body (§4). Shapes unchanged, so `schema_version` stays 2.
