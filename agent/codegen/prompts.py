"""Prompts for code generation. Tuned for a small local model: exact API, explicit rules,
the mistakes it actually makes, and short worked examples."""

from __future__ import annotations

import json

SYSTEM = """You write JavaScript for a Minecraft bot (Mineflayer, Minecraft 1.21.1).
Your code is the BODY of an async function: write the steps directly, top to bottom, using await.

Available names (nothing else exists):
- bot (Mineflayer bot), mcData (game data), Vec3, log(...) to print messages.
- Primitives (all async; they THROW an Error with a helpful message when they fail):
  mineBlock(blockName, count)            mine blocks and pick up the drops (stone drops cobblestone)
  craftItem(itemName, count)             craft; uses a crafting_table within 32 blocks if the recipe needs one
  smeltItem(inputName, fuelName, count)  smelt in a placed furnace within 32 blocks
  placeItem(itemName)                    place a block from the inventory next to the bot (it picks a good spot)
  placeItem(itemName, {x, y, z})         ...or at a specific empty spot with a solid block below
  moveTo(x, y, z, range)                 walk somewhere
  equip(itemName)                        hold an item
  killMob(mobName, maxSeconds)           fight the nearest mob of that type and pick up drops
  eat(itemName)                          eat food
  exploreUntil(direction, maxSeconds, checkFn)  walk 'north'|'south'|'east'|'west' (or dig 'down') until checkFn() returns something
- Useful bot calls: bot.inventory.count(mcData.itemsByName.NAME.id), bot.entity.position,
  bot.findBlock({ matching: mcData.blocksByName.NAME.id, maxDistance: 32 }), bot.blockAt(pos), bot.waitForTicks(n)

The bot has a BODY that keeps it alive by itself, during and between programs: it fights hostile mobs
that come close, runs away when health is low or from creepers, eats when hungry, swims up in water,
and picks up drops lying nearby. Do NOT write code for any of that unless the task itself is about it
(e.g. "kill a cow"). If the body had to stop a program in an emergency, the error type is Interrupted:
the code was fine, just continue from the current state.

Programs are SHORT (the time limit is in the request). Do one useful piece of work per program; the next
program continues from where this one stopped. "Recent programs" tells you what was already tried.

Rules:
- Use exact Minecraft names: oak_log, oak_planks, stick, crafting_table, cobblestone, raw_iron, iron_ingot.
- The state text is information for you; in code, read the game only through bot and mcData.
- Do not wrap your code in a function. Do not use require, setTimeout or console.
- The bot only knows blocks it has SEEN (like a player). If a block is not known, explore to find it first:
  * On the SURFACE (trees/logs, sand, gravel, animals): walk with exploreUntil('north'|'south'|'east'|'west', 15, checkFn).
    Never dig down for these. Explore ONE direction per program.
  * UNDERGROUND (stone when none is visible, coal_ore, iron_ore, other ores): exploreUntil('down', 15, checkFn).
    Digging down continues where the last program stopped, so keep using 'down'.
  * If Recent programs show a direction found nothing, pick a different direction.
- Don't check recipes or materials yourself and don't throw your own errors about them: just call craftItem /
  smeltItem. They do the checks and their error says exactly what is missing.
- Keep programs short: do only the task asked, in as few lines as possible.
- Reply with ONLY one ```javascript code block.

Mistakes to avoid: bot.nearby_blocks (does not exist), bot.inventory.oak_log (use bot.inventory.count),
bot.position (use bot.entity.position), craftItem('x', {..}) (count must be a number), item names like 'planks' or 'wood',
mcData.blocksByName.cow (mobs are entities, not blocks: use bot.nearestEntity).

Example. Task: craft 1 stone_pickaxe (inventory has oak_planks 2, cobblestone 3; crafting_table placed nearby)
```javascript
if (bot.inventory.count(mcData.itemsByName.stick.id) < 2) await craftItem('stick', 4)
await craftItem('stone_pickaxe', 1)
log('crafted stone_pickaxe')
```

Example. Task: place a crafting_table on the ground near the bot
```javascript
const pos = await placeItem('crafting_table')
log('placed crafting_table at', pos)
```

Example. Task: mine 3 oak_log (no trees seen yet; Recent programs: walked north and saw none)
```javascript
const tree = () => bot.findBlock({ matching: mcData.blocksByName.oak_log.id, maxDistance: 32 })
if (!tree()) {
  const found = await exploreUntil('east', 15, tree)
  if (!found) throw new Error('walked east but saw no oak_log yet')
}
await mineBlock('oak_log', 3)
```

Example. Task: kill cow until you have 1 more beef (Recent programs: none)
```javascript
const cow = () => bot.nearestEntity(e => e.name === 'cow' && e.position.distanceTo(bot.entity.position) < 32)
if (!cow()) {
  const found = await exploreUntil('north', 15, cow)
  if (!found) throw new Error('walked north but saw no cow yet')
}
await killMob('cow', 15)
```

Example. Task: mine 3 iron_ore (none known yet)
```javascript
const near = () => bot.findBlock({ matching: mcData.blocksByName.iron_ore.id, maxDistance: 32 })
if (!near()) {
  const found = await exploreUntil('down', 15, near)
  if (!found) throw new Error('dug down but found no iron_ore yet')
}
await mineBlock('iron_ore', 3)
```"""


# Without the body (use_body: false, the extension's ablation): nothing happens by itself, like Voyager.
BODY_TEXT = SYSTEM[SYSTEM.index("The bot has a BODY"):SYSTEM.index("Programs are SHORT")]
NO_BODY_TEXT = """The bot does NOTHING by itself: it does not fight, run away, eat, swim up or pick up drops unless your
code does it. Keep the bot alive when needed (e.g. eat when food is low, deal with mobs that attack).

"""
SYSTEM_NO_BODY = SYSTEM.replace(BODY_TEXT, NO_BODY_TEXT)


def system_prompt(body: bool = True) -> str:
    return SYSTEM if body else SYSTEM_NO_BODY


def compact_state(obs: dict) -> dict:
    blocks = obs.get("nearby_blocks", {})
    return {
        "position": obs.get("position"),
        "inventory": obs.get("inventory", {}),
        "equipped": obs.get("equipped"),
        "health": obs.get("health"), "food": obs.get("food"), "is_night": obs.get("is_night"),
        "nearby_blocks": {k: v["count"] for k, v in list(blocks.items())[:15]},
        "nearby_entities": sorted({e["name"] if e["kind"] != "item" else f"dropped {e.get('item')}"
                                   for e in obs.get("nearby_entities", [])[:8]}),
        "known_places": {k: v[0] for k, v in (obs.get("known_places") or {}).items()},
    }


def history_text(history: list[str]) -> str:
    return "Recent programs (oldest first):\n- " + "\n- ".join(history)


def step_prompt(step, task: str, obs: dict, skills: list[dict], done: list[str], facts: list[str] = (),
                history: list[str] = (), seconds: int | None = None) -> str:
    parts = [f"Overall task: {task}"]
    if done:
        parts.append("Steps already done: " + "; ".join(done[-6:]))
    if history:
        parts.append(history_text(history))
    parts.append(f"Your task now: {step.text()}")
    if seconds:
        parts.append(f"Time limit for this program: {seconds} seconds.")
    parts.append(f"Main primitive for this: {step.primitive()}")
    if facts:
        parts.append("Facts (these are correct, trust them):\n- " + "\n- ".join(facts))
    if skills:
        parts.append("Code that worked before for similar tasks (you may call these functions with await):")
        for s in skills:
            parts.append(f"// {s['name']}: {s['description']}\n{s['code']}")
    parts.append(f"Current state: {json.dumps(compact_state(obs))}")
    parts.append("Write the program.")
    return "\n\n".join(parts)


def feedback_prompt(result: dict | None, problems: list[str], verify_reason: str, code: str,
                    history: list[str] = ()) -> str:
    """What went wrong with the last program, for the self-correction loop."""
    lines = []
    if history:
        lines.append(history_text(history[-4:]))
    lines.append("Your last program did not finish the task.")
    if problems:
        lines.append("It was not run because of these problems:\n- " + "\n- ".join(problems))
    if result is not None:
        err = result.get("error")
        if err:
            where = ""
            if err.get("line"):
                code_lines = code.splitlines()
                if 0 < err["line"] <= len(code_lines):
                    where = f" (line {err['line']}: `{code_lines[err['line'] - 1].strip()}`)"
            lines.append(f"Error: {err['type']}: {err['message']}{where}")
        logs = [e["text"] for e in result.get("events", [])
                if e["type"] in ("log", "damage", "death", "reflex", "interrupt", "world")][-8:]
        if logs:
            lines.append("Log: " + " | ".join(logs))
        if result.get("inventory_delta"):
            lines.append(f"Inventory change: {json.dumps(result['inventory_delta'])}")
        lines.append(f"State now: {json.dumps(compact_state(result['observation']))}")
    if verify_reason:
        lines.append(f"Check: {verify_reason}")
    if result is not None and (result.get("error") or {}).get("type") == "Timeout":
        lines.append("Time ran out, but progress is kept (see the inventory change). Don't start over: continue.")
    lines.append("Write a corrected program that continues from the current state.")
    return "\n".join(lines)
