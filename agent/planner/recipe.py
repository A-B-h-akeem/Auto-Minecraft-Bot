"""Recipe planner: turns "obtain N item" into steps using real game recipes (no LLM).

It simulates the inventory as it plans, so leftovers (e.g. spare planks) get reused,
tools are kept after use, and a crafting table / furnace is placed only once.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from agent.mcdata import MOB_DROPS, SMELTING, GameData, fuel_value, local_wood, placed_stations
from agent.planner.steps import Step, merge_adjacent


class PlanError(ValueError):
    pass


class RecipePlanner:
    def __init__(self, data: GameData):
        self.data = data

    def plan(self, item: str, count: int, observation: dict) -> list[Step]:
        if not self.data.is_item(item):
            raise PlanError(f"unknown item {item!r}")
        self.inv = dict(observation.get("inventory", {}))
        nearby = observation.get("nearby_blocks", {})
        self.placed = placed_stations(observation)
        self.wood = local_wood(self.inv, nearby)
        self.steps: list[Step] = []
        self._obtain(item, count, stack=())
        start_inv = dict(observation.get("inventory", {}))
        start_placed = placed_stations(observation)
        steps = consolidate(self.steps, start_inv, start_placed, self.data)
        return reserve_spare_tables(steps, start_inv, start_placed, self.data, self.wood)

    # Take `n` of item from the simulated inventory, making up the rest.
    def _obtain(self, item: str, n: int, stack: tuple[str, ...]) -> None:
        take = min(self.inv.get(item, 0), n)
        self.inv[item] = self.inv.get(item, 0) - take
        n -= take
        if n <= 0:
            return
        if item in stack or len(stack) > 12:
            raise PlanError(f"recipe loop while planning {item} (via {' -> '.join(stack)})")
        stack = stack + (item,)
        d = self.data

        source = d.mining_source(item)
        if source and (item.endswith("_log") or item in ("cobblestone", "dirt", "sand", "gravel")
                       or item.startswith("raw_") or item in ("coal", "diamond", "redstone", "flint", "clay_ball")):
            self._mine(item, source, n, stack)
            return
        if item in SMELTING:  # before recipes: iron_ingot also has a (nugget) crafting recipe
            self._smelt(item, n, stack)
            return
        recipe = d.choose_recipe(item, self.inv, self.wood)
        if recipe:
            self._craft(recipe, n, stack)
            return
        if item in MOB_DROPS:
            self.steps.append(Step("kill", item, n, source=MOB_DROPS[item]))
            return
        if source:
            self._mine(item, source, n, stack)
            return
        raise PlanError(f"don't know how to obtain {item}")

    def _mine(self, item: str, block: str, n: int, stack) -> None:
        tools = self.data.harvest_tools(block)
        if tools:
            self._ensure_tool(tools, stack)
        self.steps.append(Step("mine", item, n, source=block))

    def _ensure_tool(self, tools: list[str], stack) -> None:
        if any(self.inv.get(t, 0) > 0 for t in tools):
            return
        tool = tools[0]  # cheapest that works
        self._obtain(tool, 1, stack)
        self.inv[tool] = self.inv.get(tool, 0) + 1  # tools are kept, not used up

    def _craft(self, recipe, n: int, stack) -> None:
        batches = math.ceil(n / recipe.result_count)
        for ingredient, per in recipe.ingredients:
            self._obtain(ingredient, per * batches, stack)
        if recipe.needs_table:
            self._ensure_placed("crafting_table", stack)
        made = batches * recipe.result_count
        self.steps.append(Step("craft", recipe.result, made))
        self.inv[recipe.result] = self.inv.get(recipe.result, 0) + made - n

    def _smelt(self, item: str, n: int, stack) -> None:
        source = f"{self.wood}_log" if item == "charcoal" else SMELTING[item]
        self._obtain(source, n, stack)
        fuel = "coal" if self.inv.get("coal", 0) >= math.ceil(n / 8) else f"{self.wood}_planks"
        self._obtain(fuel, math.ceil(n / fuel_value(fuel)), stack)
        self._ensure_placed("furnace", stack)
        self.steps.append(Step("smelt", item, n, source=source, fuel=fuel))

    def _ensure_placed(self, block: str, stack) -> None:
        if block in self.placed:
            return
        self._obtain(block, 1, stack)
        self.steps.append(Step("place", block, 1))
        self.placed.add(block)


# ---- consolidation ------------------------------------------------------------

def _consumption_before(steps: list[Step], inv: dict, data: GameData, wood: str) -> list[dict]:
    """For each step index, how much of each item the steps before it consume (with their current counts)."""
    used: dict[str, int] = {}
    out = []
    for s in steps:
        out.append(dict(used))
        if s.action == "craft":
            r = data.choose_recipe(s.item, inv, wood)
            if r:
                batches = math.ceil(s.count / r.result_count)
                for ing, per in r.ingredients:
                    used[ing] = used.get(ing, 0) + per * batches
        elif s.action == "smelt":
            used[s.source] = used.get(s.source, 0) + s.count
            if s.fuel:
                used[s.fuel] = used.get(s.fuel, 0) + math.ceil(s.count / (fuel_value(s.fuel) or 1))
        elif s.action == "place":
            used[s.item] = used.get(s.item, 0) + 1
    return out


def fill_counts(steps: list[Step], item: str, count: int, inv: dict, data: GameData, wood: str | None = None) -> list[Step]:
    """Set every step's count from what later steps need (working backwards from the goal),
    using the inventory first. Steps nothing needs are dropped. The order is kept as given."""
    avail = dict(inv)
    wood = wood or local_wood(inv, {})
    demand: dict[str, int] = {item: count}
    # Inventory is used by the EARLIEST steps that consume it (that's how the plan runs), so a later
    # step may only count on what is left after the steps before it.
    used_before = _consumption_before(steps, inv, data, wood)

    def take_from_inventory(x: str, i: int) -> int:
        free = max(0, inv.get(x, 0) - used_before[i].get(x, 0))
        use = min(avail.get(x, 0), demand.get(x, 0), free)
        avail[x] = avail.get(x, 0) - use
        demand[x] = demand.get(x, 0) - use
        return demand[x]

    out: list[Step] = []
    for i in range(len(steps) - 1, -1, -1):
        s = Step(**steps[i].to_dict())
        if s.action == "place":
            demand[s.item] = demand.get(s.item, 0) + 1
            out.append(s)
            continue
        need = take_from_inventory(s.item, i)
        if need <= 0:
            continue  # nothing later needs this step
        if s.action == "craft":
            recipe = data.choose_recipe(s.item, avail, wood)
            if not recipe:
                out.append(s)
                continue
            batches = math.ceil(need / recipe.result_count)
            s.count = batches * recipe.result_count
            for ing, per in recipe.ingredients:
                demand[ing] = demand.get(ing, 0) + per * batches
        elif s.action == "smelt":
            s.count = need
            demand[s.source] = demand.get(s.source, 0) + need
            fuel = s.fuel or "coal"
            demand[fuel] = demand.get(fuel, 0) + math.ceil(need / (fuel_value(fuel) or 1))
        else:  # mine, kill
            s.count = need
            if s.action == "mine":
                # Tools aren't used up: one is enough for all mining that needs it.
                tools = data.harvest_tools(s.source or s.item)
                if tools and not any(inv.get(t, 0) > 0 for t in tools):
                    planned = [x.item for x in steps if x.action == "craft" and x.item in tools]
                    tool = planned[0] if planned else tools[0]
                    demand[tool] = max(demand.get(tool, 0), 1)
        demand[s.item] = 0
        out.append(s)
    out.reverse()
    return out


@dataclass
class Problem:
    index: int              # step that can't run
    need: str | None        # item it is missing (None: the step itself is invalid)
    count: int
    message: str
    inv: dict               # inventory just before that step
    placed: set


# Blocks made from 9 of an item: they are (almost) never found in the world, so a plan can't mine them.
STORAGE_BLOCKS = {f"{m}_block" for m in ("raw_iron", "raw_copper", "raw_gold", "coal", "iron", "gold", "copper",
                                           "diamond", "emerald", "lapis", "redstone")}


def find_problem(steps: list[Step], inv: dict, placed: set, data: GameData, wood: str = "oak") -> Problem | None:
    """None if every step has what it needs when it runs; otherwise the first problem."""
    inv = dict(inv)
    placed = set(placed)
    for n, s in enumerate(steps):
        where = f"step {n + 1} ({s.text()})"
        fail = lambda need, cnt, msg: Problem(n, need, cnt, f"{where} {msg}", dict(inv), set(placed))
        if s.action == "mine":
            if (s.source or s.item) in STORAGE_BLOCKS:
                # §24: "mine 1 raw_iron_block | craft 9 raw_iron" failed 4 times: the block is crafted, not found.
                return fail(None, 0, f"is invalid: {s.source or s.item} is a crafted storage block, not found in the world; "
                                     f"mine the ore instead")
            tools = data.harvest_tools(s.source or s.item)
            if tools and not any(inv.get(t, 0) > 0 for t in tools):
                return fail(tools[0], 1, f"needs a {tools[0]} first")
            inv[s.item] = inv.get(s.item, 0) + s.count
        elif s.action == "craft":
            if s.item in SMELTING:
                # e.g. "craft 3 iron_ingot": the nugget recipe would turn ingots into nuggets and back.
                return fail(None, 0, f"is invalid: {s.item} is made by smelting {SMELTING[s.item]}, not by crafting")
            recipe = data.choose_recipe(s.item, inv, wood)
            if not recipe:
                return fail(None, 0, f"is invalid: {s.item} has no crafting recipe")
            batches = math.ceil(s.count / recipe.result_count)
            if recipe.needs_table and "crafting_table" not in placed:
                return fail("crafting_table", 1, "needs a placed crafting_table first (craft one, then a place step)")
            for ing, per in recipe.ingredients:
                if inv.get(ing, 0) < per * batches:
                    return fail(ing, per * batches - inv.get(ing, 0),
                                f"needs {per * batches} {ing} but there will only be {inv.get(ing, 0)}")
            for ing, per in recipe.ingredients:
                inv[ing] -= per * batches
            inv[s.item] = inv.get(s.item, 0) + batches * recipe.result_count
        elif s.action == "smelt":
            need_fuel = math.ceil(s.count / (fuel_value(s.fuel) or 1))
            if not fuel_value(s.fuel or ""):
                return fail(None, 0, f"is invalid: {s.fuel} is not a fuel")
            if "furnace" not in placed:
                return fail("furnace", 1, "needs a placed furnace first")
            if inv.get(s.source, 0) < s.count:
                return fail(s.source, s.count - inv.get(s.source, 0),
                            f"needs {s.count} {s.source} but there will only be {inv.get(s.source, 0)}")
            if inv.get(s.fuel, 0) < need_fuel:
                return fail(s.fuel, need_fuel - inv.get(s.fuel, 0),
                            f"needs {need_fuel} {s.fuel} as fuel but there will only be {inv.get(s.fuel, 0)}")
            inv[s.source] -= s.count
            inv[s.fuel] -= need_fuel
            inv[s.item] = inv.get(s.item, 0) + s.count
        elif s.action == "place":
            if s.item in placed:
                return fail(None, 0, f"is not needed: a {s.item} is already placed")
            if inv.get(s.item, 0) < 1:
                return fail(s.item, 1, f"needs a {s.item} in the inventory; craft it in an earlier step")
            inv[s.item] -= 1
            placed.add(s.item)
        elif s.action == "kill":
            inv[s.item] = inv.get(s.item, 0) + s.count
    return None


def check_plan(steps, inv, placed, data, wood: str = "oak") -> str | None:
    p = find_problem(steps, inv, placed, data, wood)
    return p.message if p else None


def simulate(steps, inv, placed, data, wood: str | None = None) -> bool:
    return find_problem(steps, inv, placed, data, wood or local_wood(inv, {})) is None


def repair(steps: list[Step], item: str, count: int, observation: dict, data: GameData,
           max_fixes: int = 30) -> tuple[list[Step], list[str]]:
    """Complete a plan: wherever a step lacks something, insert the recipe planner's steps for it
    just before that step. Returns (steps, list of what was fixed). Each step keeps `origin`."""
    inv0 = observation.get("inventory", {})
    nearby = observation.get("nearby_blocks", {})
    placed0 = placed_stations(observation)
    wood = local_wood(inv0, nearby)
    planner = RecipePlanner(data)
    fixes: list[str] = []
    steps = fill_counts(steps, item, count, inv0, data, wood)
    for _ in range(max_fixes):
        if not any(s.item == item for s in steps):
            sub = planner.plan(item, count, _state(observation, steps, inv0, placed0, data, wood))
            steps = steps + _mark(sub)
            fixes.append(f"added steps for the goal {item}")
            steps = fill_counts(steps, item, count, inv0, data, wood)
            continue
        p = find_problem(steps, inv0, placed0, data, wood)
        if p is None:
            done = consolidate(steps, inv0, placed0, data)
            spare = reserve_spare_tables(done, inv0, placed0, data, wood)
            if spare is not done:
                fixes.append(f"added wood for {spare_tables_needed(done, data, wood)} spare crafting table(s)")
            return spare, fixes
        if p.need is None:  # the step itself is invalid: drop it
            fixes.append(f"removed: {p.message}")
            steps = steps[:p.index] + steps[p.index + 1:]
        else:
            fake_obs = {"inventory": p.inv, "nearby_blocks": {b: {"count": 1} for b in p.placed} | {
                k: v for k, v in nearby.items() if k.endswith("_log")}}
            if p.need in ("crafting_table", "furnace") and p.inv.get(p.need, 0) > 0:
                sub = [Step("place", p.need, 1)]
            elif p.need in ("crafting_table", "furnace") and "needs a placed" in p.message:
                sub = planner.plan(p.need, 1, fake_obs) + [Step("place", p.need, 1)]
            else:
                sub = planner.plan(p.need, p.count, fake_obs)
            fixes.append(f"inserted {len(sub)} step(s) because {p.message}")
            steps = steps[:p.index] + _mark(sub) + steps[p.index:]
        steps = fill_counts(steps, item, count, inv0, data, wood)
    raise PlanError(f"could not repair the plan for {item}")


def _mark(steps: list[Step]) -> list[Step]:
    for s in steps:
        s.origin = "repair"
    return steps


def _state(observation, steps, inv0, placed0, data, wood):
    """Observation-like dict after running `steps` (used to plan steps appended at the end)."""
    inv, placed = dict(inv0), set(placed0)
    p = find_problem(steps + [Step("place", "__end__", 1)], inv, placed, data, wood)
    inv = p.inv if p else inv
    placed = p.placed if p else placed
    nearby = {b: {"count": 1} for b in placed} | {k: v for k, v in observation.get("nearby_blocks", {}).items() if k.endswith("_log")}
    return {"inventory": inv, "nearby_blocks": nearby}


MAX_SPARE_TABLES = 2


def spare_tables_needed(steps: list[Step], data: GameData, wood: str) -> int:
    """How many extra crafting tables the bot may make on the way. craftItem sets up a new table when
    the known one is far away (e.g. deep in a mine), so table recipes after going underground may each
    need one: count them, up to MAX_SPARE_TABLES."""
    underground = next((i for i, s in enumerate(steps) if s.action == "mine"
                        and any(t.endswith("_pickaxe") for t in data.harvest_tools(s.source or s.item))), None)
    if underground is None:
        return 0
    later = 0
    for s in steps[underground + 1:]:
        if s.action == "craft":
            r = data.choose_recipe(s.item, {}, wood)
            if r and r.needs_table:
                later += 1
    return min(MAX_SPARE_TABLES, later)


def reserve_spare_tables(steps: list[Step], inv: dict, placed: set, data: GameData, wood: str) -> list[Step]:
    """Add the wood for spare crafting tables to the plan's first log and planks steps, so a table
    made on the spot doesn't eat what the plan needs later (e.g. planks kept as furnace fuel).
    Spare planks that aren't needed are still useful: they burn as fuel. If the plan has no log and
    planks steps to add to (the wood is already in the inventory), it is left as it is."""
    n = spare_tables_needed(steps, data, wood)
    if n == 0:
        return steps
    log, planks = f"{wood}_log", f"{wood}_planks"
    i_log = next((i for i, s in enumerate(steps) if s.action == "mine" and s.item == log), None)
    i_planks = next((i for i, s in enumerate(steps) if s.action == "craft" and s.item == planks), None)
    if i_log is None or i_planks is None or i_log > i_planks:
        return steps
    trial = [Step(**s.to_dict()) for s in steps]
    trial[i_log].count += n
    trial[i_planks].count += 4 * n
    return trial if simulate(trial, inv, placed, data, wood) else steps


def consolidate(steps: list[Step], inv: dict, placed: set, data: GameData) -> list[Step]:
    """Merge repeated mine/craft/kill steps into their first occurrence when the plan stays valid,
    e.g. three separate 'mine 1 oak_log' become one 'mine 3 oak_log' at the start."""
    steps = [Step(**s.to_dict()) for s in steps]
    changed = True
    while changed:
        changed = False
        for i in range(len(steps)):
            s = steps[i]
            if s.action not in ("mine", "craft", "kill"):
                continue
            for j in range(i):
                t = steps[j]
                if (t.action, t.item, t.source) != (s.action, s.item, s.source):
                    continue
                trial = [Step(**x.to_dict()) for x in steps]
                trial[j].count += s.count
                del trial[i]
                if simulate(trial, inv, placed, data):
                    steps = trial
                    changed = True
                break
            if changed:
                break
    return merge_adjacent(steps)
