import pytest

from agent.planner.planner import LLMPlanner
from agent.planner.recipe import RecipePlanner, fill_counts, repair, simulate
from agent.planner.steps import Step

GOALS = ["wooden_pickaxe", "stone_pickaxe", "iron_pickaxe", "furnace", "torch", "bucket", "shield", "cooked_beef"]


@pytest.mark.parametrize("item", GOALS)
def test_recipe_plans_are_valid(item, data, fixture):
    obs = fixture("observation_spawn.json")
    steps = RecipePlanner(data).plan(item, 1, obs)
    assert simulate(steps, obs["inventory"], set(), data, "dark_oak")
    assert any(s.item == item for s in steps)


def test_wood_follows_the_area(data, fixture):
    steps = RecipePlanner(data).plan("wooden_pickaxe", 1, fixture("observation_spawn.json"))
    assert steps[0].text() == "mine 3 dark_oak_log"  # spawn is a dark forest


def test_inventory_is_used(data, fixture):
    obs = fixture("observation_night_mobs.json")  # has wooden_pickaxe, oak_log 3, stick 2
    steps = RecipePlanner(data).plan("wooden_pickaxe", 1, obs)
    assert steps == []


def test_iron_is_smelted_not_crafted_from_nuggets(data, fixture):
    steps = RecipePlanner(data).plan("iron_ingot", 2, fixture("observation_spawn.json"))
    assert [s.action for s in steps if s.item == "iron_ingot"] == ["smelt"]


def test_fill_counts_works_backwards(data):
    llm_steps = [Step("mine", "oak_log", 1, source="oak_log"), Step("craft", "oak_planks", 4),
                 Step("craft", "stick", 4), Step("craft", "crafting_table", 1), Step("place", "crafting_table", 1),
                 Step("craft", "wooden_pickaxe", 1)]
    steps = fill_counts(llm_steps, "wooden_pickaxe", 1, {}, data, "oak")
    assert [s.count for s in steps] == [3, 12, 4, 1, 1, 1]
    assert simulate(steps, {}, set(), data, "oak")


def test_repair_inserts_missing_tool_chain(data, fixture):
    obs = fixture("observation_spawn.json")
    llm_steps = [Step("mine", "cobblestone", 3, source="stone"), Step("craft", "stone_pickaxe", 1)]
    steps, fixes = repair(llm_steps, "stone_pickaxe", 1, obs, data)
    assert fixes and simulate(steps, {}, set(), data, "dark_oak")
    assert any(s.item == "wooden_pickaxe" and s.origin == "repair" for s in steps)
    assert [s.origin for s in steps if s.item == "cobblestone"] == ["plan"]


def test_llm_plan_parsing(data):
    p = LLMPlanner(llm=None, data=data)
    steps = p._parse('{"steps": [{"action": "mine", "item": "dark_oak_planks", "source": "dark_oak_log"},'
                     ' {"action": "smelt", "item": "raw_iron", "count": 2}]}')
    assert steps[0].item == "dark_oak_log"  # a mine step gives the block's drop
    assert (steps[1].item, steps[1].source) == ("iron_ingot", "raw_iron")  # "smelt raw_iron" means the input
    with pytest.raises(Exception):
        p._parse('{"steps": [{"action": "craft", "item": "planks"}]}')


def test_short_step_is_fine_when_rest_can_run(data):
    from agent.planner.recipe import check_plan
    rest = [Step("craft", "crafting_table", 1)]
    assert check_plan(rest, {"oak_planks": 5}, set(), data, "oak") is None   # 5 planks: table can be made
    assert check_plan(rest, {"oak_planks": 3}, set(), data, "oak") is not None


def test_inventory_goes_to_the_earliest_consumer(data):
    # 2 sticks in the inventory are used by the wooden pickaxe first, so the iron pickaxe needs new sticks.
    from agent.planner.recipe import check_plan
    steps = [Step("craft", "wooden_pickaxe", 1), Step("craft", "stick", 4), Step("craft", "iron_pickaxe", 1)]
    inv = {"stick": 2, "oak_planks": 9, "iron_ingot": 3}
    filled = fill_counts(steps, "iron_pickaxe", 1, inv, data, "oak")
    assert any(s.item == "stick" for s in filled)
    assert check_plan(filled, inv, {"crafting_table"}, data, "oak") is None


DARK_FOREST = {"inventory": {}, "nearby_blocks": {"dark_oak_log": {"count": 20}}}


def test_craft_step_for_a_smelted_item_is_replaced(data):
    """The LLM wrote 'craft 3 iron_ingot' (the nugget recipe): it must become smelting, with no nuggets."""
    llm = [Step("mine", "dark_oak_log", 1, "dark_oak_log"), Step("craft", "dark_oak_planks", 4),
           Step("craft", "crafting_table", 1), Step("place", "crafting_table", 1), Step("craft", "stick", 4),
           Step("smelt", "iron_ingot", 3, "iron_ore", "coal"), Step("craft", "iron_ingot", 3),
           Step("craft", "stone_pickaxe", 1), Step("mine", "cobblestone", 1, "stone"), Step("craft", "furnace", 1),
           Step("place", "furnace", 1), Step("craft", "iron_pickaxe", 1)]
    steps, fixes = repair(llm, "iron_pickaxe", 1, DARK_FOREST, data)
    assert not any(s.item == "iron_nugget" for s in steps)
    assert not any(s.action == "craft" and s.item == "iron_ingot" for s in steps)
    assert any(s.action == "smelt" and s.item == "iron_ingot" and s.source == "raw_iron" for s in steps)
    assert simulate(steps, {}, set(), data, "dark_oak")


def test_wood_for_spare_tables_is_reserved(data):
    """Tables made on the spot deep in a mine must not eat the planks kept as furnace fuel."""
    for steps in (RecipePlanner(data).plan("iron_pickaxe", 1, DARK_FOREST),
                  repair([Step("craft", "iron_pickaxe", 1)], "iron_pickaxe", 1, DARK_FOREST, data)[0]):
        planks = next(s for s in steps if s.action == "craft" and s.item == "dark_oak_planks")
        logs = next(s for s in steps if s.action == "mine" and s.item == "dark_oak_log")
        # table 4 + sticks 4 + wooden pickaxe 3 + fuel 2 = 13 -> 16, plus 2 spare tables (8) = 24
        assert planks.count == 24 and logs.count == 6
        assert simulate(steps, {}, set(), data, "dark_oak")


def test_no_spare_tables_without_going_underground(data):
    steps = RecipePlanner(data).plan("wooden_pickaxe", 1, DARK_FOREST)
    planks = next(s for s in steps if s.action == "craft" and s.item == "dark_oak_planks")
    assert planks.count == 12  # table 4 + sticks 2 (makes 4) + pickaxe 3 = 9 -> 3 batches


def test_mining_a_storage_block_is_invalid(data):
    from agent.planner.recipe import check_plan
    steps = [Step("mine", "raw_iron_block", 1, source="raw_iron_block"), Step("craft", "raw_iron", 9)]
    assert "storage block" in check_plan(steps, {"stone_pickaxe": 1}, set(), data)


def test_big_smelt_steps_are_split():
    from agent.planner.steps import MAX_SMELT_PER_STEP, split_long_steps
    steps = split_long_steps([Step("smelt", "iron_ingot", 9, source="raw_iron", fuel="coal"), Step("craft", "iron_chestplate", 1)])
    assert [s.count for s in steps] == [4, 4, 1, 1]
    assert all(s.count <= MAX_SMELT_PER_STEP for s in steps if s.action == "smelt")
