# Primitives (Owner: A)

Helpers that generated programs call (`index.js`). All are `async`. On failure they throw a
`PrimitiveError` whose message is written for the LLM: what went wrong and what to do next.
Search radius for blocks, tables, furnaces and mobs is 32 blocks. Block searches only find blocks the bot has **seen** (`../perception.js`); buried ore must be found by digging (`exploreUntil('down', ...)`).

| Primitive | Returns | Notes |
|---|---|---|
| `mineBlock(name, count = 1)` | blocks mined | Picks the best tool, walks to each block, collects drops. Errors if the block needs a tool the bot doesn't have. Drops may differ from the block (`stone` gives `cobblestone`). |
| `craftItem(name, count = 1)` | items gained | Uses a `crafting_table` within 32 blocks if the recipe needs one. The error lists the missing ingredients. Crafts one batch at a time (a 1.21.1 workaround). |
| `smeltItem(name, fuel = 'coal', count = 1)` | `{item, count}` | `name` is the input (`raw_iron`). Needs a placed `furnace` within 32 blocks. Uses `fuel` first, then tops up with other fuel in the inventory (coal, planks, logs, sticks) if it runs short. About 10 s per item, so keep `count` small under the 60 s timeout. |
| `placeItem(name, position?)` | `{x, y, z}` | Without `position` the bot picks a free spot next to it on plain solid ground. With one, it must be an empty block with a solid neighbour, not where the bot stands. Never places against usable blocks (crafting table, furnace, chest…) unless it has to, and then sneaks, like a player. |
| `moveTo(x, y, z, range = 1)` | final position | Uses the pathfinder. It may dig or build steps with blocks from the inventory to get there. Swimming costs 6× a normal step, so routes go around water when they can. |
| `equip(name, destination = 'hand')` | — | `destination`: `hand`, `off-hand`, `head`, `torso`, `legs`, `feet`. |
| `killMob(name, maxSeconds = 60)` | — | Equips the best sword or axe, chases and hits the nearest mob called `name`, collects the drops. |
| `eat(name)` | — | Errors if the item isn't food, or if food is already 20/20 (Minecraft won't let the bot eat). |
| `exploreUntil(direction, maxSeconds = 60, checkFn)` (use ~15 s: programs are short) | `checkFn`'s value, or `null` | `direction`: `'north' \| 'south' \| 'east' \| 'west'`, `{x, z}`, or `'down'` (like a player looking for ore: digs down to y = 16, then strip-mines sideways, mining any valuable ore it sees in the walls on the way; continues from where the bot is, so a search can span several programs). `checkFn` is checked every 10 ticks while moving, so it stops right when the target is seen. Walks 16 blocks at a time and calls `checkFn()` between steps. Returns `null` (and logs it) if stuck 3 times in a row, so code can try another direction. |

When a program is stopped (timeout or death), any primitive still running throws at its next step, and the bot's movement, digging and open windows are cancelled.
