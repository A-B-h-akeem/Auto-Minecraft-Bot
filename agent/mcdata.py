"""Minecraft game facts (recipes, block drops, tools) from the minecraft-data JSON that ships with Mineflayer.

Used by the recipe planner, by the LLM planner's prompt (as facts, not a plan), and by the curriculum
to check item names.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from agent.config import ROOT

DATA_DIR = ROOT / "bot" / "node_modules" / "minecraft-data" / "minecraft-data" / "data"

# minecraft-data has no furnace recipes: output -> input.
SMELTING = {
    "iron_ingot": "raw_iron", "gold_ingot": "raw_gold", "copper_ingot": "raw_copper",
    "stone": "cobblestone", "smooth_stone": "stone", "glass": "sand", "charcoal": "oak_log",
    "brick": "clay_ball", "cooked_beef": "beef", "cooked_porkchop": "porkchop",
    "cooked_chicken": "chicken", "cooked_mutton": "mutton", "cooked_cod": "cod", "cooked_salmon": "salmon",
}

# Item -> preferred block to mine for it (when several blocks drop it).
PREFERRED_SOURCE = {
    "cobblestone": "stone", "raw_iron": "iron_ore", "coal": "coal_ore", "raw_gold": "gold_ore",
    "raw_copper": "copper_ore", "diamond": "diamond_ore", "redstone": "redstone_ore",
    "lapis_lazuli": "lapis_ore", "emerald": "emerald_ore", "flint": "gravel", "clay_ball": "clay",
    "dirt": "dirt", "sand": "sand", "gravel": "gravel",
}

# Item -> mob that drops it.
MOB_DROPS = {
    "beef": "cow", "leather": "cow", "porkchop": "pig", "mutton": "sheep", "white_wool": "sheep",
    "chicken": "chicken", "feather": "chicken", "string": "spider", "bone": "skeleton",
    "arrow": "skeleton", "rotten_flesh": "zombie", "gunpowder": "creeper",
}

PICKAXE_TIERS = ["wooden_pickaxe", "stone_pickaxe", "iron_pickaxe", "diamond_pickaxe", "netherite_pickaxe"]
TOOL_ORDER = {name: i for i, name in enumerate(
    PICKAXE_TIERS + [f"{m}_{t}" for t in ("shovel", "axe", "hoe", "sword") for m in
                     ("wooden", "stone", "iron", "golden", "diamond", "netherite")])}

# Ingredient variants that are rare near spawn; recipes using them are picked last.
EXOTIC = ("bamboo", "crimson", "warped", "deepslate", "blackstone", "charcoal", "cherry", "mangrove", "pale_oak")

FUEL_VALUE = {"coal": 8, "charcoal": 8, "coal_block": 80, "stick": 0.5}


def fuel_value(name: str) -> float | None:
    if name in FUEL_VALUE:
        return FUEL_VALUE[name]
    if name.endswith(("_planks", "_log", "_wood")):
        return 1.5
    return None


@dataclass(frozen=True)
class Recipe:
    result: str
    result_count: int
    ingredients: tuple[tuple[str, int], ...]  # (item, count) per craft
    needs_table: bool

    def as_dict(self) -> dict[str, int]:
        return dict(self.ingredients)


class GameData:
    def __init__(self, version: str = "1.21.1"):
        paths = json.loads((DATA_DIR / "dataPaths.json").read_text())["pc"][version]
        load = lambda key: json.loads((DATA_DIR / paths[key] / f"{key}.json").read_text())
        self.items = {i["name"]: i for i in load("items")}
        self.item_by_id = {i["id"]: i["name"] for i in self.items.values()}
        self.blocks = {b["name"]: b for b in load("blocks")}
        self.foods = {f["name"] for f in load("foods")}
        self.entities = {e["name"] for e in load("entities")}
        raw = load("recipes")
        self.recipes: dict[str, list[Recipe]] = {}
        for out_id, variants in raw.items():
            name = self.item_by_id.get(int(out_id))
            if name:
                self.recipes[name] = [self._parse(name, v) for v in variants]
        self.drops_from: dict[str, list[str]] = {}
        for b in self.blocks.values():
            for d in b.get("drops", []):
                item = self.item_by_id.get(d if isinstance(d, int) else d.get("drop", -1))
                if item:
                    self.drops_from.setdefault(item, []).append(b["name"])

    def _parse(self, name: str, v: dict) -> Recipe:
        counts: dict[str, int] = {}
        if "inShape" in v:
            rows = v["inShape"]
            cells = [c for row in rows for c in row if c is not None]
            needs_table = len(rows) > 2 or any(len(r) > 2 for r in rows)
        else:
            cells = [c for c in v.get("ingredients", []) if c is not None]
            needs_table = len(cells) > 4
        for c in cells:
            cid = c if isinstance(c, int) else c.get("id")
            n = self.item_by_id.get(cid)
            if n:
                counts[n] = counts.get(n, 0) + 1
        return Recipe(name, v["result"]["count"], tuple(sorted(counts.items())), needs_table)

    # ---- queries ---------------------------------------------------------------

    def is_item(self, name: str) -> bool:
        return name in self.items

    def mining_source(self, item: str) -> str | None:
        """Block to mine to get `item`."""
        if item in PREFERRED_SOURCE:
            return PREFERRED_SOURCE[item]
        if item in self.blocks and item in self.drops_from.get(item, []):
            return item
        sources = [b for b in self.drops_from.get(item, []) if "deepslate" not in b and "infested" not in b]
        return sources[0] if sources else None

    def harvest_tools(self, block: str) -> list[str]:
        """Tools that can harvest `block` (empty list = hand is fine), cheapest first."""
        tools = self.blocks[block].get("harvestTools")
        if not tools:
            return []
        names = [self.item_by_id[int(t)] for t in tools]
        return sorted(names, key=lambda n: TOOL_ORDER.get(n, 99))

    def drop_of(self, block: str) -> str:
        drops = self.blocks[block].get("drops", [])
        return self.item_by_id.get(drops[0], block) if drops and isinstance(drops[0], int) else block

    def choose_recipe(self, item: str, inventory: dict[str, int], wood: str = "oak") -> Recipe | None:
        """Pick the recipe variant that best fits what the bot has (and its local wood type)."""
        variants = self.recipes.get(item)
        if not variants:
            return None

        def score(r: Recipe):
            have = sum(min(inventory.get(i, 0), n) for i, n in r.ingredients)
            wood_match = sum(1 for i, _ in r.ingredients if i.startswith(wood + "_"))
            exotic = sum(1 for i, _ in r.ingredients if any(x in i for x in EXOTIC))
            return (-have, -wood_match, exotic, len(r.ingredients))

        return sorted(variants, key=score)[0]


@lru_cache(maxsize=1)
def game_data(version: str = "1.21.1") -> GameData:
    return GameData(version)


def local_wood(inventory: dict, nearby_blocks: dict) -> str:
    """Wood type to prefer: the log type the bot has or that is most common nearby."""
    logs = {k[:-4]: v for k, v in inventory.items() if k.endswith("_log")}
    if not logs:
        logs = {k[:-4]: v["count"] for k, v in nearby_blocks.items() if k.endswith("_log")}
    return max(logs, key=logs.get) if logs else "oak"


UNDERGROUND_BLOCKS = ("stone", "deepslate", "andesite", "diorite", "granite", "tuff", "cobblestone")


def is_surface_step(step) -> bool:
    """Work that happens on the surface (trees, sand, animals), where hostile mobs spawn at night.
    Mining stone and ore happens underground; crafting, smelting and placing happen where the bot is."""
    if step.action == "kill":
        return True
    if step.action == "mine":
        block = step.source or step.item
        return not (block.endswith("_ore") or block in UNDERGROUND_BLOCKS)
    return False


def step_facts(step, observation: dict, data: GameData) -> list[str]:
    """What a player would know for this step (recipe book, which tool, where things are)."""
    inv = observation.get("inventory", {})
    nearby = observation.get("nearby_blocks", {})
    wood = local_wood(inv, nearby)
    facts = []
    have = lambda n: inv.get(n, 0)
    if step.action == "craft":
        r = data.choose_recipe(step.item, inv, wood)
        if r:
            batches = -(-step.count // r.result_count)
            need = ", ".join(f"{n * batches} {i} (have {have(i)})" for i, n in r.ingredients)
            facts.append(f"Recipe: {step.count} {step.item} needs {need}.")
            if r.needs_table:
                t = (observation.get("known_places") or {}).get("crafting_table")
                facts.append("Needs a crafting_table: " + (f"the nearest known one is at {t[0]} ({t[0]['distance']} blocks away; "
                             "craftItem walks there)." if t else "the bot knows none; craft one and place it first."))
            else:
                facts.append("Can be crafted in the inventory (no crafting_table needed).")
    elif step.action == "smelt":
        f = (observation.get("known_places") or {}).get("furnace")
        facts.append(f"Smelt {step.count} {step.source} (have {have(step.source)}) with {step.fuel} (have {have(step.fuel or '')}) "
                     "in a furnace: " + (f"the nearest known one is at {f[0]} ({f[0]['distance']} blocks away; smeltItem walks there)."
                                         if f else "the bot knows none; craft one (8 cobblestone, at a crafting_table) and place it."))
    elif step.action == "mine":
        block = step.source or step.item
        tools = data.harvest_tools(block) if block in data.blocks else []
        if tools:
            facts.append(f"Needs one of: {', '.join(tools[:3])} (have: {', '.join(t for t in tools if have(t)) or 'none'}).")
        seen = nearby.get(block)
        underground = block.endswith("_ore") or block in ("stone", "deepslate", "andesite", "diorite", "granite", "tuff")
        where = ("It is UNDERGROUND: dig down with exploreUntil('down', 15, checkFn) (digs down to the heights where this ore is common, then tunnels; continues where the last program stopped). "
                 "Walking on the surface will not find it.") if underground else \
                ("It is on the SURFACE: walk with exploreUntil('north'|'east'|'south'|'west', 15, checkFn), one direction per program. Do not dig down.")
        facts.append(f"{block} seen nearby: {seen['count']}, nearest at {seen['nearest']}." if seen else
                     f"No {block} seen yet. {where}")
    elif step.action == "place":
        facts.append(f"Have {have(step.item)} {step.item}. Use placeItem('{step.item}') with no position.")
    elif step.action == "kill":
        mob = step.source
        seen = [e for e in observation.get("nearby_entities", []) if e.get("name") == mob]
        facts.append(f"{mob} is a MOB (an entity), not a block: find it with bot.nearestEntity(e => e.name === '{mob}'), "
                     f"then killMob('{mob}', 15). Mobs live on the surface: explore 'north'|'east'|'south'|'west', never 'down'.")
        facts.append(f"A {mob} is in sight, {seen[0]['distance']} blocks away." if seen else f"No {mob} in sight right now.")
    return facts


def placed_stations(observation: dict) -> set[str]:
    """Crafting table / furnace the bot can use: seen nearby or remembered (known_places)."""
    known = set(observation.get("known_places") or {})
    return known | {b for b in ("crafting_table", "furnace") if b in observation.get("nearby_blocks", {})}
