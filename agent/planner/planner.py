"""Owner: B

Breaks a task ("obtain N item") into steps. Two planners, chosen by `planner:` in the experiment config:

- recipe: RecipePlanner, computed from game recipes (no LLM).
- llm:    the LLM writes the plan. Its prompt includes recipe facts (ingredients, tools, table/furnace
          needs) from the same game data, because a 4B model doesn't reliably know Minecraft recipes.
          The plan is checked before use; an invalid plan gets the problems back and one more try.
"""

from __future__ import annotations

import json

from agent.llm.client import LLMClient, extract_json
from agent.mcdata import MOB_DROPS, SMELTING, GameData, fuel_value, local_wood, placed_stations
from agent.planner.recipe import PlanError, RecipePlanner, repair
from agent.planner.steps import ACTIONS, Step


class LLMPlanner:
    def __init__(self, llm: LLMClient, data: GameData, max_tries: int = 2):
        self._inventory = {}
        self.llm = llm
        self.data = data
        self.max_tries = max_tries

    def recipe_facts(self, item: str, observation: dict, depth: int = 4) -> list[str]:
        """Facts about how to make `item` and its ingredients, walking down the recipe tree."""
        inv = observation.get("inventory", {})
        wood = local_wood(inv, observation.get("nearby_blocks", {}))
        facts, seen, queue = [], set(), [(item, 0)]
        while queue:
            name, level = queue.pop(0)
            if name in seen or level > depth:
                continue
            seen.add(name)
            d = self.data
            if name in SMELTING:
                src = f"{wood}_log" if name == "charcoal" else SMELTING[name]
                facts.append(f"{name}: smelt {src} in a placed furnace (fuel: coal or planks).")
                queue.append((src, level + 1))
                queue.append(("furnace", level + 1))
                continue
            recipe = d.choose_recipe(name, inv, wood)
            source = d.mining_source(name)
            if source and (not recipe or name.endswith("_log") or name in ("cobblestone",) or name.startswith("raw_") or name == "coal"):
                tools = d.harvest_tools(source)
                need = f" (needs one of: {', '.join(tools[:2])})" if tools else " (by hand)"
                facts.append(f"{name}: mine {source}{need}.")
                for t in tools[:1]:
                    queue.append((t, level + 1))
                continue
            if recipe:
                ing = ", ".join(f"{n} {i}" for i, n in recipe.ingredients)
                table = " Needs a placed crafting_table." if recipe.needs_table else " Can be crafted in the inventory."
                facts.append(f"{name}: craft from {ing} -> makes {recipe.result_count}.{table}")
                for i, _ in recipe.ingredients:
                    queue.append((i, level + 1))
                if recipe.needs_table:
                    queue.append(("crafting_table", level + 1))
                continue
            if name in MOB_DROPS:
                facts.append(f"{name}: kill {MOB_DROPS[name]}.")
        return facts

    def _prompt(self, item: str, count: int, observation: dict, facts: list[str]) -> list[dict]:
        system = (
            "You plan steps for a Minecraft bot. Reply with JSON only: "
            '{"steps": [{"action": "...", "item": "...", "count": N, "source": "...", "fuel": "..."}]}\n'
            "Actions:\n"
            '- mine: {"action":"mine","item":<item you get>,"count":N,"source":<block to mine>}\n'
            '- craft: {"action":"craft","item":<item>,"count":<total items to make>}\n'
            '- smelt: {"action":"smelt","item":<output>,"count":N,"source":<input item>,"fuel":<fuel item>}\n'
            '- place: {"action":"place","item":"crafting_table" or "furnace","count":1}\n'
            '- kill: {"action":"kill","item":<drop>,"count":N,"source":<mob>}\n'
            "Rules: use exact Minecraft names. Include a step for every item you need that is not already "
            "in the inventory, including tools, crafting_table and furnace (craft them, then a place step). "
            "Get a tool before mining blocks that need it. Order steps so each one has what it needs. "
            "Don't worry about exact counts: they are computed for you from your steps."
        )
        state = {
            "inventory": observation.get("inventory", {}),
            "placed (usable)": sorted(placed_stations(observation)),
            "nearby blocks": list(observation.get("nearby_blocks", {}))[:15],
        }
        user = (f"Task: obtain {count} {item}.\nState: {json.dumps(state)}\n"
                "Recipe facts:\n- " + "\n- ".join(facts) + "\nWrite the plan.")
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _fuel(self, fuel) -> str:
        """A real fuel item. 'planks'/'wood'/'log' mean the bot's own wood; otherwise prefer a fuel it already has."""
        inv = self._inventory
        wood = local_wood(inv, {})
        if isinstance(fuel, str):
            fuel = fuel.strip().replace("minecraft:", "")
            if self.data.is_item(fuel) and fuel_value(fuel):
                return fuel
            for word, item in (("plank", f"{wood}_planks"), ("log", f"{wood}_log"), ("wood", f"{wood}_planks"), ("coal", "coal")):
                if word in fuel:
                    return item
        for candidate in ("coal", "charcoal", f"{wood}_planks", f"{wood}_log"):
            if inv.get(candidate, 0) > 0:
                return candidate
        return "coal"

    def _parse(self, reply: str) -> list[Step]:
        data = extract_json(reply)
        raw = data.get("steps", data) if isinstance(data, dict) else data
        if not isinstance(raw, list) or not raw:
            raise PlanError("the plan must be a non-empty list of steps")
        steps = []
        for i, s in enumerate(raw, 1):
            if not isinstance(s, dict):
                raise PlanError(f"step {i} is not an object")
            action, item = s.get("action"), s.get("item")
            if action not in ACTIONS:
                raise PlanError(f"step {i}: action must be one of {ACTIONS}, got {action!r}")
            if not isinstance(item, str) or not self.data.is_item(item):
                raise PlanError(f"step {i}: {item!r} is not a Minecraft item name")
            try:
                count = max(1, int(s.get("count", 1)))
            except (TypeError, ValueError):
                raise PlanError(f"step {i}: count must be a number")
            source, fuel = s.get("source"), s.get("fuel")
            if action == "mine":
                source = source if isinstance(source, str) and source in self.data.blocks else self.data.mining_source(item)
                if not source:
                    raise PlanError(f"step {i}: no block drops {item}; give a valid 'source' block")
                item = self.data.drop_of(source)  # what mining the block actually gives
            if action == "smelt":
                if item not in SMELTING:  # e.g. {"item": "raw_iron"} meaning "smelt raw_iron"
                    item = next((out for out, inp in SMELTING.items() if inp == item), item)
                if item not in SMELTING:
                    raise PlanError(f"step {i}: {item} is not something a furnace makes")
                source = source if isinstance(source, str) and self.data.is_item(source) else SMELTING.get(item)
                fuel = self._fuel(fuel)
                if not source:
                    raise PlanError(f"step {i}: {item} can't be smelted from anything known")
            if action == "kill":
                source = source or MOB_DROPS.get(item)
                if not source:
                    raise PlanError(f"step {i}: which mob drops {item}? give 'source'")
            steps.append(Step(action, item, count, source=source, fuel=fuel))
        return steps

    def plan(self, item: str, count: int, observation: dict) -> tuple[list[Step], dict]:
        """Ask the LLM for the plan (retrying only if the reply can't be read), then let the recipe
        planner fill in counts and insert any missing steps. `info` records how much was repaired."""
        self._inventory = observation.get("inventory", {})
        facts = self.recipe_facts(item, observation)
        messages = self._prompt(item, count, observation, facts)
        info = {"tries": 0, "parse_errors": [], "llm_steps": [], "fixes": []}
        steps = None
        for _ in range(self.max_tries):
            info["tries"] += 1
            reply = self.llm.chat(messages, purpose="plan", json_mode=True)
            try:
                steps = self._parse(reply)
                break
            except (PlanError, json.JSONDecodeError, AttributeError, TypeError) as e:
                info["parse_errors"].append(str(e))
                messages = messages + [{"role": "assistant", "content": reply},
                                       {"role": "user", "content": f"That plan can't be used: {e}. Write the corrected plan as JSON."}]
        steps = steps or []
        info["llm_steps"] = [s.text() for s in steps]
        try:
            steps, info["fixes"] = repair(steps, item, count, observation, self.data)
        except PlanError as e:
            # The LLM's plan couldn't be completed: use the recipe planner's plan (logged as a fallback).
            info["fixes"] = [f"repair failed ({e}); used the recipe planner's plan instead"]
            info["fallback"] = "recipe"
            steps = RecipePlanner(self.data).plan(item, count, observation)
            for s in steps:
                s.origin = "repair"
        info["valid_without_repair"] = not info["fixes"] and bool(info["llm_steps"])
        info["repaired_steps"] = sum(1 for s in steps if s.origin == "repair")
        return steps, info


class RecipeOnlyPlanner:
    def __init__(self, data: GameData):
        self.inner = RecipePlanner(data)

    def plan(self, item: str, count: int, observation: dict) -> tuple[list[Step], dict]:
        return self.inner.plan(item, count, observation), {"tries": 0, "fixes": [], "repaired_steps": 0}


class NoPlanner:
    """No plan, like Voyager: the whole task is one step and the code writer works out the rest.
    Used to measure what the recipe-checked planner adds (configs/experiments/ext_no_planner.yaml)."""

    def plan(self, item: str, count: int, observation: dict) -> tuple[list[Step], dict]:
        return [Step("obtain", item, count)], {"tries": 0, "fixes": [], "repaired_steps": 0, "planner": "none"}


def make_planner(kind: str, llm: LLMClient, data: GameData):
    if kind == "none":
        return NoPlanner()
    return LLMPlanner(llm, data) if kind == "llm" else RecipeOnlyPlanner(data)
