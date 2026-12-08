"""Checks generated code before it runs, so common small-model mistakes get precise feedback
without wasting a game attempt."""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

from agent.mcdata import SMELTING, GameData

PRIMITIVES = ("mineBlock", "craftItem", "smeltItem", "placeItem", "moveTo", "equip", "killMob", "eat", "exploreUntil")

FORBIDDEN = [
    (r"\brequire\s*\(", "require() is not available"),
    (r"\bprocess\.", "process is not available"),
    (r"\bset(Timeout|Interval)\s*\(", "setTimeout/setInterval are not available; use await bot.waitForTicks(n) (20 ticks = 1 s)"),
    (r"^\s*import\s", "import is not available"),
    (r"\beval\s*\(|new\s+Function\s*\(", "eval/new Function are not available"),
]

# Things a small model invents. (pattern, message)
HALLUCINATIONS = [
    (r"\bbot\.nearby_?[bB]locks\b", "bot.nearby_blocks does not exist; nearby_blocks is only in the state text. "
                                    "In code use bot.findBlock({ matching: mcData.blocksByName.NAME.id, maxDistance: 32 })"),
    (r"\bbot\.position\b", "bot.position does not exist; use bot.entity.position"),
    (r"\bbot\.world\b", "bot.world is not available (the bot only knows blocks it has seen); use bot.findBlock or bot.blockAt"),
    (r"\bbot\.craftingTable\b|\bbot\.furnace\b", "there is no bot.craftingTable/bot.furnace API; use craftItem / smeltItem"),
    (r"\bbot\.inventory\.has\b", "bot.inventory.has does not exist; use bot.inventory.count(mcData.itemsByName.NAME.id)"),
    (r"\bbot\.inventory\[", "bot.inventory is not a dictionary; use bot.inventory.count(mcData.itemsByName.NAME.id)"),
    (r"\bbot\.health\s*\(", "bot.health is a number, not a function"),
    (r"\bmcData\.(items|blocks)ByName\[['\"]minecraft:", "names have no 'minecraft:' prefix"),
]
INVENTORY_OK = {"items", "count", "slots", "findInventoryItem", "emptySlotCount", "itemsRange"}

SURFACE_THINGS = r"\b\w*(_log|_leaves|_sapling)\b|['\"](sand|gravel|cow|pig|sheep|chicken|sugar_cane|pumpkin|melon)['\"]"

NAME_ARG = {"mineBlock": "block", "craftItem": "item", "smeltItem": "item", "placeItem": "item",
            "equip": "item", "eat": "item", "killMob": "mob"}


def _suggest(name: str, names) -> str:
    tokens = [t for t in name.split("_") if len(t) > 2]
    hits = sorted((n for n in names if any(t in n for t in tokens)), key=lambda n: (-sum(t in n for t in tokens), len(n)))[:4]
    return f" Did you mean: {', '.join(hits)}?" if hits else ""


def static_problems(code: str, data: GameData, skill_names: set[str] = frozenset()) -> list[str]:
    problems: list[str] = []
    if not code.strip():
        return ["the program is empty"]
    if re.search(r"```", code):
        problems.append("the code still contains ``` fences")
    for pattern, msg in FORBIDDEN + HALLUCINATIONS:
        if re.search(pattern, code, re.M):
            problems.append(msg)
    for m in re.finditer(r"\bbot\.inventory\.(\w+)", code):
        if m.group(1) not in INVENTORY_OK:
            problems.append(f"bot.inventory.{m.group(1)} does not exist; use bot.inventory.count(mcData.itemsByName.NAME.id)")
            break

    # Names passed to primitives must be real.
    for m in re.finditer(r"\b(mineBlock|craftItem|smeltItem|placeItem|equip|eat|killMob)\(\s*['\"]([^'\"]+)['\"]\s*(,\s*\{)?", code):
        fn, name, obj_arg = m.group(1), m.group(2), m.group(3)
        kind = NAME_ARG[fn]
        pool = data.blocks if kind == "block" else (data.entities if kind == "mob" else data.items)
        if name not in pool:
            problems.append(f"{fn}('{name}'): '{name}' is not a Minecraft {kind} name.{_suggest(name, pool)}")
        if fn == "craftItem" and name in SMELTING:
            problems.append(f"craftItem('{name}'): {name} is made by smelting {SMELTING[name]} in a furnace: use smeltItem('{SMELTING[name]}', fuel, count)")
        if obj_arg and fn in ("mineBlock", "craftItem"):
            problems.append(f"{fn} takes (name, count) where count is a number, not an object")

    # mcData.blocksByName.X / itemsByName.X must name a real block / item (a mob is neither).
    for m in re.finditer(r"\bmcData\.(blocksByName|itemsByName)\.(\w+)", code):
        table, name = m.group(1), m.group(2)
        pool = data.blocks if table == "blocksByName" else data.items
        if name in pool:
            continue
        if name in data.entities:
            problems.append(f"mcData.{table}.{name}: {name} is a mob, not a block or item. Find mobs with "
                            f"bot.nearestEntity(e => e.name === '{name}'), and fight them with killMob('{name}', seconds)")
        else:
            problems.append(f"mcData.{table}.{name} does not exist.{_suggest(name, pool)}")

    # exploreUntil: valid directions, and don't dig down for things that live on the surface.
    for m in re.finditer(r"\bexploreUntil\(\s*['\"](\w+)['\"]", code):
        if m.group(1) not in ("north", "south", "east", "west", "down"):
            problems.append(f"exploreUntil('{m.group(1)}'): direction must be 'north', 'south', 'east', 'west' or 'down'")
    if re.search(r"\bexploreUntil\(\s*['\"]down['\"]", code) and re.search(SURFACE_THINGS, code):
        problems.append("exploreUntil('down') digs underground, but logs/trees, sand, gravel and animals are on the surface: "
                        "explore with 'north', 'south', 'east' or 'west' instead")

    if re.search(r"\bexploreUntil\(\s*['\"](north|south|east|west)['\"]", code) and re.search(r"\b\w+_ore\b", code) \
            and not re.search(r"\bexploreUntil\(\s*['\"]down['\"]", code):
        problems.append("ores are underground: walking on the surface won't find them. Use exploreUntil('down', 15, checkFn), "
                        "which digs down to the heights where the ore is common and then tunnels like a player strip-mining")

    # Functions that are defined but never called, or called without await.
    for m in re.finditer(r"\basync\s+function\s+(\w+)\s*\(", code):
        name = m.group(1)
        calls = [c for c in re.finditer(rf"\b{name}\s*\(", code) if c.start() != m.start() + m.group(0).index(name)]
        calls = [c for c in calls if not code[max(0, c.start() - 15):c.start()].rstrip().endswith("function")]
        if not calls:
            problems.append(f"async function {name} is defined but never called; write the steps directly instead")
        elif all(not code[max(0, c.start() - 7):c.start()].rstrip().endswith("await") for c in calls):
            problems.append(f"{name}() is async: call it as `await {name}()`")
    return problems + syntax_problems(code)


def syntax_problems(code: str) -> list[str]:
    """Compile the program the way the bridge wraps it (`node --check`)."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "program.js"
        path.write_text(f"(async () => {{\n{code}\n}})()\n")
        try:
            r = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return []  # node missing: the bridge will report syntax errors anyway
    if r.returncode == 0:
        return []
    m = re.search(r"program\.js:(\d+)", r.stderr)
    line = int(m.group(1)) - 1 if m else None
    msg = next((l for l in r.stderr.splitlines() if "Error" in l), r.stderr.strip()[:200])
    return [f"syntax error{f' on line {line}' if line else ''}: {msg.strip()}"]
