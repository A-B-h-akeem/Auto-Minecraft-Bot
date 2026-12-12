"""Programs for plan steps without the LLM (use_step_templates, CHANGELOG §40).

The planner already says exactly what a step is ("craft 4 stick", "mine 3 iron_ore"), and the primitives
in bot/src/primitives do the hard part, so the program for a step is nearly always the same one to five
lines. Building it here costs nothing; asking the model for it costs ~2,000 prompt tokens every time.

The model is still asked when a template keeps failing for a reason it might fix (Coder.solve).
"""

from __future__ import annotations

import re

from agent.mcdata import GameData, is_surface_step

# In the error of every template that searched and saw nothing. It isn't a mistake the model could fix:
# the answer is to keep searching, so Coder.solve never asks the model about it.
SEARCH_MISS = "none seen yet"

# Mining these also accepts the deep variant: below y 0 the same ore is deepslate_*_ore.
DEEP_VARIANTS = re.compile(r"^(coal|iron|copper|gold|redstone|lapis|diamond|emerald)_ore$")

# Any of these will do when the step wants wood: the planner then plans again with the wood it found.
LOGS = tuple(f"{w}_log" for w in ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "cherry", "mangrove"))

LEAVES = tuple(n.replace("_log", "_leaves") for n in LOGS)
FAR = 96  # how far the bot can see trees (bot/src/perception.js, horizonScan)

# Hungry: any of these will do (the drop then differs from the step's, and the planner plans again).
FOOD_ANIMALS = ("cow", "pig", "sheep", "chicken", "rabbit")
RAW_MEAT = {"beef", "porkchop", "mutton", "chicken", "rabbit"}

NAME = re.compile(r"^[a-z0-9_]+$")  # names end up inside generated code (a kill step's mob can come from the LLM)

DIRECTIONS = ("north", "east", "south", "west")


class Explorer:
    """Which way to search next on the surface. Walks an outward square spiral (1 program north, 1 east,
    2 south, 2 west, 3 north...; a program walks about 200 blocks), so it doesn't walk the same ground twice, and turns early when blocked.
    Kept for the whole run, so every search goes on where the last one stopped."""

    def __init__(self):
        self.turns = 0
        self.left = 1

    @property
    def direction(self) -> str:
        return DIRECTIONS[self.turns % 4]

    def progress(self, before: dict, after: dict) -> float:
        """Blocks moved in the current direction between two observations."""
        a, b = before.get("position"), after.get("position")
        if not a or not b:
            return 0.0
        dx, dz = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}[self.direction]
        return (b["x"] - a["x"]) * dx + (b["z"] - a["z"]) * dz

    def missed(self, blocked: bool) -> None:
        """A program searched in `direction` and found nothing (blocked: it barely moved)."""
        self.left -= 1
        if blocked or self.left <= 0:
            self.turns += 1
            self.left = self.turns // 2 + 1


def is_search_miss(result: dict | None) -> bool:
    return bool(result) and SEARCH_MISS in str((result.get("error") or {}).get("message") or "")


def is_unreachable(result: dict | None) -> bool:
    """mineBlock knows blocks of this type nearby but can't get to them: look for others further away."""
    return bool(result) and "found but unreachable" in str((result.get("error") or {}).get("message") or "")


def _search(find: str, what: str, direction: str, seconds: int, skip_near: bool) -> list[str]:
    """Lines that set `target`: what find() sees, or what exploring finds."""
    lines = [f"const find = () => {find}"]
    if skip_near:
        lines += ["const start = bot.entity.position.clone()",
                  "const far = () => bot.entity.position.distanceTo(start) > 12 && find()",
                  f"const target = await exploreUntil('{direction}', {seconds}, far)"]
    else:
        lines.append(f"const target = find() || await exploreUntil('{direction}', {seconds}, find)")
    lines.append(f"if (!target) throw new Error('explored {direction}: {SEARCH_MISS} ({what})')")
    return lines


def _wood(names: list[str], count: int, direction: str, seconds: int) -> str:
    """Wood: the kind asked for, else any. Trees seen far away (or just their leaves) are walked to first."""
    ids = lambda group: ", ".join(f"mcData.blocksByName.{n}.id" for n in group)
    return "\n".join([
        f"const near = () => bot.findBlock({{ matching: [{ids(names)}], maxDistance: 32 }}) || "
        f"bot.findBlock({{ matching: [{ids(LOGS)}], maxDistance: 32 }})",
        f"const far = () => bot.findBlock({{ matching: [{ids(LOGS)}], maxDistance: {FAR} }}) || "
        f"bot.findBlock({{ matching: [{ids(LEAVES)}], maxDistance: {FAR} }})",
        "let target = near()",
        "if (!target) {",
        f"  const seen = far() || await exploreUntil('{direction}', {seconds}, far)",
        f"  if (!seen) throw new Error('explored {direction}: {SEARCH_MISS} (trees)')",
        "  if (seen.position.distanceTo(bot.entity.position) > 6) {",
        "    log('walking to trees seen at', seen.position)",
        "    await moveTo(seen.position.x, seen.position.y, seen.position.z, 4)",
        "  }",
        "  target = near()",
        f"  if (!target) throw new Error('walked to the trees seen far away: {SEARCH_MISS} (logs)')",
        "}",
        f"await mineBlock(target.name, {count})",
    ])


def step_program(step, count: int, data: GameData, explorer: Explorer, seconds: int = 20,
                 skip_near: bool = False) -> str | None:
    """JavaScript for `step`, or None if it needs the model (e.g. "obtain": a whole task, planner: none).

    count: how many are still missing. seconds: the program's time limit. skip_near: ignore the blocks
    seen from here (they turned out to be unreachable) and look further away."""
    item, source = step.item, step.source or step.item
    if not all(NAME.match(n) for n in (item, source, step.fuel or "x")):
        return None
    count = max(1, count)
    explore_s = max(8, seconds - 10)  # leaves a few seconds to use what it finds

    if step.action == "craft" and item in data.items:
        return f"await craftItem('{item}', {count})"
    if step.action == "place" and item in data.items:
        return f"await placeItem('{item}')"
    if step.action == "smelt" and source in data.items and (step.fuel or "coal") in data.items:
        return f"await smeltItem('{source}', '{step.fuel or 'coal'}', {count})"
    if step.action == "mine" and source in data.blocks:
        names = [source] + ([f"deepslate_{source}"] if DEEP_VARIANTS.match(source) else [])
        direction = explorer.direction if is_surface_step(step) else "down"
        if source in LOGS and not skip_near:
            return _wood(names, count, direction, explore_s)
        any_of = [names] + ([list(LOGS)] if source in LOGS else [])  # the wood asked for first, else any wood
        find = " || ".join("bot.findBlock({ matching: [%s], maxDistance: 32 })" % ", ".join(
            f"mcData.blocksByName.{n}.id" for n in group) for group in any_of)
        return "\n".join(_search(find, source, direction, explore_s, skip_near) + [f"await mineBlock(target.name, {count})"])
    if step.action == "kill" and source in data.entities:
        near = "e.position.distanceTo(bot.entity.position) < 32"
        find = f"bot.nearestEntity(e => e.name === '{source}' && {near})"
        if item in RAW_MEAT:  # for food: a jungle has no cows, but chickens and pigs (§41)
            others = ", ".join(f"'{a}'" for a in FOOD_ANIMALS)
            find += f" || bot.nearestEntity(e => [{others}].includes(e.name) && {near})"
        return "\n".join(_search(find, source, explorer.direction, explore_s, False) + ["await killMob(target.name, 15)"])
    return None
