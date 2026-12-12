"""Survival rules: food and rebuilding in the curriculum, resting in the agent loop, deaths in the verifier."""

from agent import main
from agent.curriculum.curriculum import Curriculum, needs_food
from agent.mcdata import is_surface_step
from agent.planner.steps import Step
from agent.verifier.verifier import died


def obs(inventory=None, health=20, food=20, night=False, mobs=(), places=None):
    return {"inventory": inventory or {}, "health": health, "food": food, "is_night": night,
            "nearby_entities": [{"name": m, "kind": "passive"} for m in mobs], "known_places": places or {},
            "nearby_blocks": {"oak_log": {"count": 5}}}


def curriculum(data):
    return Curriculum(llm=None, data=data, use_llm=False, seed=1)


def test_hungry_with_no_food_gets_food_first(data):
    c = curriculum(data)
    item, count, why = c.next_task(obs({"cobblestone": 10}, food=10, mobs=["pig"]))
    assert (item, count, why["source"]) == ("cooked_porkchop", 2, "survival")
    item, _, _ = c.next_task(obs({}, food=10))  # no furnace possible, no animal in sight: raw beef
    assert item == "beef"


def test_food_in_the_inventory_is_enough(data):
    c = curriculum(data)
    _, _, why = c.next_task(obs({"bread": 3}, food=10))
    assert why["source"] != "survival"


def test_a_failed_food_task_is_not_repeated_forever(data):
    c = curriculum(data)
    for _ in range(2):
        c.record("beef", 2, False)
    _, _, why = c.next_task(obs({}, food=10))
    assert why["source"] != "survival"


def test_after_losing_its_tools_it_rebuilds_the_basics(data):
    c = curriculum(data)
    c.next_task(obs({"stone_pickaxe": 1, "iron_ingot": 3}))  # it had a pickaxe...
    item, _, why = c.next_task(obs({}))  # ...then died
    assert (item, why["source"]) == ("wooden_pickaxe", "survival")
    item, _, _ = c.next_task(obs({"wooden_pickaxe": 1}))
    assert item != "wooden_pickaxe"


def test_surface_steps():
    assert is_surface_step(Step("mine", "oak_log", 3, "oak_log"))
    assert is_surface_step(Step("kill", "beef", 1, "cow"))
    assert not is_surface_step(Step("mine", "raw_iron", 3, "iron_ore"))
    assert not is_surface_step(Step("mine", "cobblestone", 3, "stone"))
    assert not is_surface_step(Step("craft", "stick", 4))


class FakeBridge:
    def __init__(self):
        self.calls = []

    def rest(self, until, max_ms):
        self.calls.append(until)
        return {"rested_ms": 5000, "reason": "ok", "observation": {"health": 18, "is_night": False}}


def test_rest_policy():
    logs_step = Step("mine", "oak_log", 3, "oak_log")
    b, rows = FakeBridge(), []
    main.rest_if_needed(b, logs_step, obs(night=True), rows)
    main.rest_if_needed(b, Step("mine", "raw_iron", 3, "iron_ore"), obs(night=True), rows)  # underground: no rest
    main.rest_if_needed(b, Step("craft", "stick", 4), obs(health=8), rows)  # hurt: heal first
    main.rest_if_needed(b, logs_step, obs(), rows)  # day and healthy: no rest
    assert b.calls == ["day", "healed"]
    assert len(rows) == 2 and rows[0]["until"] == "day"


class StarvingBridge(FakeBridge):
    def rest(self, until, max_ms):
        self.calls.append(until)
        return {"rested_ms": 0, "reason": "can't heal", "observation": {"health": 3, "is_night": True}}


def test_too_weak_to_heal_at_night_waits_for_day():
    logs_step = Step("mine", "oak_log", 3, "oak_log")
    b = StarvingBridge()
    main.rest_if_needed(b, logs_step, obs(health=3, night=True), [], cautious=True)
    assert b.calls == ["healed", "day"]
    b = StarvingBridge()
    main.rest_if_needed(b, logs_step, obs(health=3, night=True), [])  # the reported configs: as before
    assert b.calls == ["healed"]


def test_death_after_an_interruption_is_a_death():
    assert died({"error": {"type": "Interrupted"}, "events": [{"type": "death", "text": "Bot died"}]})
    assert died({"error": {"type": "Death"}, "events": []})
    assert not died({"error": {"type": "Interrupted"}, "events": [{"type": "interrupt", "text": "creeper"}]})


def test_needs_food_ends_when_fed_by_any_food():
    """A food task is about hunger: eating a hunted pig (no food left over) still ends it."""
    hungry = {"inventory": {}, "food": 8, "health": 20}
    assert needs_food(hungry)
    assert not needs_food({"inventory": {}, "food": 17, "health": 20})        # fed, nothing left over
    assert not needs_food({"inventory": {"porkchop": 1}, "food": 8, "health": 20})  # other meat counts
    assert needs_food({"inventory": {}, "food": 16, "health": 10})             # hurt: needs 18+ to heal
    task = Curriculum.__new__(Curriculum)
    task.failed, task.had_pickaxe = {}, False
    picked = Curriculum.survival_task(task, hungry)
    assert picked and picked[2]["kind"] == "food"
