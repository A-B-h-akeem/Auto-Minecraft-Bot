"""Owner: B

Proposes the next task. Only 'obtain N item' tasks, so success can be checked from the inventory.

- With use_curriculum: the LLM picks the next task from the bot's progress, guided by a tech tree.
- With curriculum: tech_tree (CHANGELOG §40): the next unfinished task of the tech tree, in order, without the
  LLM. It is only asked once the tree has nothing left to try.
- Without (ablation): a random task from the tech tree that isn't done yet (seeded).

In every mode, survival needs come first (survival_task), so the ablations stay comparable:
- food: hungry or hurt with nothing to eat -> get food (cooked if a furnace is possible, else raw meat);
- after losing its tools (a death drops the inventory) -> rebuild a wooden, then a stone pickaxe.
"""

from __future__ import annotations

import json
import random

from agent.llm.client import LLMClient, extract_json
from agent.mcdata import GameData, local_wood

# Rough progression. "{wood}" becomes the local wood type (oak, dark_oak, birch, ...).
TECH_TREE = [
    ("{wood}_log", 4), ("crafting_table", 1), ("stick", 4), ("wooden_pickaxe", 1), ("wooden_sword", 1),
    ("cobblestone", 8), ("stone_pickaxe", 1), ("stone_axe", 1), ("stone_sword", 1), ("furnace", 1),
    ("coal", 4), ("torch", 4), ("raw_iron", 3), ("iron_ingot", 3), ("iron_pickaxe", 1), ("iron_sword", 1),
    ("bucket", 1), ("shield", 1), ("iron_axe", 1), ("iron_helmet", 1), ("iron_boots", 1),
    ("iron_chestplate", 1), ("iron_leggings", 1), ("diamond", 1),
]

MAX_FAILS_PER_TASK = 2

# What a player packs before going mining (in_order mode): spare pickaxes, and wood for more. In the first real
# run (§41) the only pickaxe wore out 40 blocks underground with no wood, and the bot never got out.
KIT = (("stone_pickaxe", 3), ("{wood}_log", 8))


def is_underground_task(item: str) -> bool:
    return item in ("coal", "raw_iron", "bucket", "shield", "diamond") or item.startswith(("iron_", "diamond_"))

# Things the bot can eat (enough for "does it have food?").
FOODS = {"bread", "apple", "golden_apple", "carrot", "potato", "baked_potato", "beetroot", "melon_slice", "sweet_berries",
         "glow_berries", "cookie", "pumpkin_pie", "beef", "cooked_beef", "porkchop", "cooked_porkchop", "mutton",
         "cooked_mutton", "chicken", "cooked_chicken", "rabbit", "cooked_rabbit", "cod", "cooked_cod", "salmon",
         "cooked_salmon", "dried_kelp", "mushroom_stew", "rabbit_stew", "beetroot_soup"}
def needs_food(obs: dict) -> bool:
    """Hungry (or hurt and not full enough to heal) with nothing to eat."""
    inv = obs.get("inventory", {})
    health, food = obs.get("health", 20), obs.get("food", 20)
    has_food = any(inv.get(f, 0) > 0 for f in FOODS)
    return not has_food and (food <= 12 or (health <= 12 and food < 18))


# Animal -> (raw meat, cooked meat). Cow first: the default when no animal is in sight.
MEAT = {"cow": ("beef", "cooked_beef"), "pig": ("porkchop", "cooked_porkchop"), "sheep": ("mutton", "cooked_mutton"),
        "chicken": ("chicken", "cooked_chicken")}  # only animals the planner knows (mcdata.MOB_DROPS, SMELTING)
PICKAXES = ("wooden_pickaxe", "stone_pickaxe", "iron_pickaxe", "diamond_pickaxe", "netherite_pickaxe")


class Curriculum:
    def __init__(self, llm: LLMClient, data: GameData, use_llm: bool, seed: int, survival: bool = True,
                 in_order: bool = False):
        self.llm = llm
        self.data = data
        self.use_llm = use_llm
        self.in_order = in_order  # follow the tech tree instead of asking the LLM
        self.survival = survival  # food first and rebuilding tools: part of the body (off with use_body: false)
        self.rng = random.Random(seed)
        self.completed: list[str] = []
        self.failed: dict[str, int] = {}
        self.had_pickaxe = False

    def record(self, item: str, count: int, success: bool) -> None:
        key = f"{count} {item}"
        if success:
            self.completed.append(key)
        else:
            self.failed[key] = self.failed.get(key, 0) + 1

    def _candidates(self, obs: dict) -> list[tuple[str, int]]:
        wood = local_wood(obs.get("inventory", {}), obs.get("nearby_blocks", {}))
        inv = obs.get("inventory", {})
        out = []
        for item, count in TECH_TREE:
            item = item.format(wood=wood)
            if inv.get(item, 0) >= count or f"{count} {item}" in self.completed:
                continue
            if self.failed.get(f"{count} {item}", 0) >= MAX_FAILS_PER_TASK:
                continue
            out.append((item, count))
        return out

    def _usable(self, item: str, count: int) -> bool:
        return self.failed.get(f"{count} {item}", 0) < MAX_FAILS_PER_TASK

    def survival_task(self, obs: dict) -> tuple[str, int, dict] | None:
        """Needs that come before progress: food, and rebuilding tools after a death."""
        inv = obs.get("inventory", {})
        health, food = obs.get("health", 20), obs.get("food", 20)
        if needs_food(obs):
            seen = [e["name"] for e in obs.get("nearby_entities", []) if e.get("name") in MEAT]
            raw, cooked = MEAT[seen[0] if seen else "cow"]
            can_cook = inv.get("furnace", 0) or "furnace" in (obs.get("known_places") or {}) or inv.get("cobblestone", 0) >= 8
            item = cooked if can_cook else raw
            if self._usable(item, 2):
                return item, 2, {"source": "survival", "kind": "food",
                                 "reason": f"food {food}/20, health {health}/20 and nothing to eat"}
        has_pickaxe = any(inv.get(p, 0) > 0 for p in PICKAXES)
        if has_pickaxe:
            self.had_pickaxe = True
        elif self.had_pickaxe:
            # It had a pickaxe and has none now (a death drops everything, or the last one wore out): rebuild the basics first.
            for item in ("wooden_pickaxe", "stone_pickaxe"):
                if self._usable(item, 1):
                    return item, 1, {"source": "survival", "reason": "has no pickaxe any more (died, or it wore out): rebuilding the basics"}
        return None

    def kit_task(self, obs: dict, item: str) -> tuple[str, int, dict] | None:
        """Pack before going underground for `item`, if it is on the surface where there is wood."""
        nearby = obs.get("nearby_blocks", {})
        on_surface = (obs.get("position") or {}).get("y", 64) >= 55 and any(b == "grass_block" or b.endswith("_log") for b in nearby)
        if not is_underground_task(item) or not on_surface:
            return None
        inv = obs.get("inventory", {})
        wood = local_wood(inv, nearby)
        for thing, count in KIT:
            thing = thing.format(wood=wood)
            have = sum(n for i, n in inv.items() if i.endswith("_log")) if thing.endswith("_log") else inv.get(thing, 0)
            if have < count and self._usable(thing, count):
                return thing, count, {"source": "tech_tree", "kind": "kit", "reason": f"packing for a trip underground ({item})"}
        return None

    def next_task(self, obs: dict) -> tuple[str, int, dict] | None:
        urgent = self.survival_task(obs) if self.survival else None
        if urgent:
            return urgent
        candidates = self._candidates(obs)
        if not self.use_llm:
            if not candidates:
                return None
            item, count = self.rng.choice(candidates)
            return item, count, {"source": "random"}
        if self.in_order and candidates:
            item, count = candidates[0]
            return self.kit_task(obs, item) or (item, count, {"source": "tech_tree"})
        return self._llm_task(obs, candidates)

    def _llm_task(self, obs: dict, candidates) -> tuple[str, int, dict] | None:
        system = ("You choose the next task for a Minecraft bot that is learning to survive and progress "
                  "(wood -> stone tools -> iron tools -> diamonds). Pick ONE task that is a sensible next step "
                  "given the inventory: not too hard, not already done. Reply with JSON only: "
                  '{"item": "<exact Minecraft item name>", "count": N, "reason": "<short>"}')
        state = {
            "inventory": obs.get("inventory", {}),
            "nearby_blocks": list(obs.get("nearby_blocks", {}))[:15],
            "nearby_mobs": sorted({e["name"] for e in obs.get("nearby_entities", []) if e["kind"] in ("passive", "hostile")}),
            "is_night": obs.get("is_night"), "health": obs.get("health"), "food": obs.get("food"),
        }
        user = (f"State: {json.dumps(state)}\nCompleted tasks: {self.completed[-15:] or 'none'}\n"
                f"Failed tasks (avoid repeating): {[k for k in self.failed] or 'none'}\n"
                f"Suggested next tasks: {[f'{c} {i}' for i, c in candidates[:6]]}\nChoose the next task.")
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        problem = None
        for _ in range(2):
            reply = self.llm.chat(messages, purpose="curriculum", json_mode=True)
            try:
                data = extract_json(reply)
                item, count = str(data["item"]).strip().replace("minecraft:", ""), max(1, min(64, int(data.get("count", 1))))
                if not self.data.is_item(item):
                    problem = f"'{item}' is not a Minecraft item name"
                elif obs.get("inventory", {}).get(item, 0) >= count:
                    problem = f"the bot already has {count} {item}"
                elif self.failed.get(f"{count} {item}", 0) >= MAX_FAILS_PER_TASK:
                    problem = f"'{count} {item}' already failed {MAX_FAILS_PER_TASK} times"
                else:
                    return item, count, {"source": "llm", "reason": data.get("reason", "")}
            except (ValueError, KeyError, TypeError) as e:
                problem = f"the reply was not valid JSON with item and count ({e})"
            messages = messages + [{"role": "assistant", "content": reply},
                                   {"role": "user", "content": f"Not usable: {problem}. Choose again."}]
        # The LLM couldn't produce a usable task: take the first suggestion (logged as a fallback).
        if candidates:
            item, count = candidates[0]
            return item, count, {"source": "fallback", "problem": problem}
        return None
