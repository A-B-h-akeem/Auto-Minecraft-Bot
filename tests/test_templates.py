"""Step templates (CHANGELOG §40): programs without the LLM, and when the LLM is asked after all."""

from pathlib import Path

import pytest

from agent.codegen.checks import static_problems
from agent.codegen.codegen import MAX_SEARCH_LEGS, TEMPLATE_TRIES, Coder
from agent.codegen.templates import SEARCH_MISS, Explorer, step_program
from agent.config import load_config
from agent.curriculum.curriculum import TECH_TREE, Curriculum
from agent.mcdata import placed_stations
from agent.planner.planner import make_planner
from agent.planner.recipe import check_plan
from agent.planner.steps import Step
from tests.test_reactive import INTERRUPTED, FakeBridge, FakeLibrary, FakeLLM

ROOT = Path(__file__).resolve().parent.parent
FURNACE = {"furnace": [{"x": 1, "y": 64, "z": 0, "distance": 1.5}]}
START = {"inventory": {}, "position": {"x": 0, "y": 64, "z": 0}}
FAIL = {"type": "PrimitiveError", "message": "craftItem: the server did not confirm", "line": 1}
MISS = {"type": "RuntimeError", "message": f"explored north: {SEARCH_MISS} (oak_log)", "line": 3}


class Log:
    def __init__(self):
        self.sources = []

    def attempt(self, source="llm", **kw):
        self.sources.append(source)


class Bridge(FakeBridge):
    """Also remembers the programs it was asked to run."""

    def __init__(self, results):
        super().__init__(results)
        self.codes = []

    def execute(self, code, task="", timeout_ms=None):
        self.codes.append(code)
        return super().execute(code, task, timeout_ms)


def res(inv=None, error=None, x=0, **extra):
    return {"success": error is None, "duration_ms": 5000, "error": error, "events": [], "inventory_delta": {},
            "observation": {"inventory": inv or {}, "position": {"x": x, "y": 64, "z": 0}, **extra}}


def solve(step, results, data, start=START, budget=100, **kw):
    llm, bridge, log = FakeLLM(), Bridge(results), Log()
    c = Coder(llm, bridge, data, FakeLibrary(), log, max_attempts=4, templates=True)
    return c.solve(step, "task", start, [], lambda: budget, **kw), llm, bridge, log


# ---- the programs ----

def test_every_step_of_every_tech_tree_plan_has_a_valid_template(data):
    planner = make_planner("recipe", None, data)
    seen = 0
    for wood in ("oak", "jungle"):
        obs = {"inventory": {}, "nearby_blocks": {f"{wood}_log": {"count": 5}}}
        for item, count in TECH_TREE:
            for step in planner.plan(item.format(wood=wood), count, obs)[0]:
                code = step_program(step, step.count, data, Explorer())
                assert code, step.text()
                seen += 1
    assert seen > 100
    for step in (Step("craft", "stick", 4), Step("place", "furnace"), Step("smelt", "iron_ingot", 3, "raw_iron", "coal"),
                 Step("mine", "raw_iron", 3, "iron_ore"), Step("mine", "oak_log", 3, "oak_log"),
                 Step("mine", "cobblestone", 8, "stone"), Step("kill", "beef", 2, "cow")):
        for skip_near in (False, True):
            assert static_problems(step_program(step, step.count, data, Explorer(), skip_near=skip_near), data) == []


def test_templates_search_in_the_right_place(data):
    ore = step_program(Step("mine", "raw_iron", 3, "iron_ore"), 3, data, Explorer())
    assert "'down'" in ore and "deepslate_iron_ore" in ore
    log = step_program(Step("mine", "oak_log", 3, "oak_log"), 2, data, Explorer())
    assert "'north'" in log and "mineBlock(target.name, 2)" in log


def test_no_template_for_whole_tasks_or_odd_names(data):
    assert step_program(Step("obtain", "iron_pickaxe", 1), 1, data, Explorer()) is None
    # A kill step's mob can come from the LLM: it must not end up as code.
    assert step_program(Step("kill", "beef", 1, "cow'); log('x"), 1, data, Explorer()) is None
    assert step_program(Step("kill", "beef", 1, "moo_cow"), 1, data, Explorer()) is None


def test_the_search_spirals_outward_and_turns_when_blocked():
    e, walked = Explorer(), []
    for _ in range(12):
        walked.append(e.direction[0])
        e.missed(blocked=False)
    assert "".join(walked) == "nesswwnnneee"
    e = Explorer()
    e.missed(blocked=True)
    assert e.direction == "east"
    assert e.progress({"position": {"x": 0, "z": 0}}, {"position": {"x": 40, "z": 3}}) == 40


# ---- when the LLM is asked ----

def test_a_step_that_works_never_asks_the_llm(data):
    out, llm, bridge, log = solve(Step("craft", "stick", 4), [res({"stick": 4})], data)
    assert out.success and llm.calls == [] and log.sources == ["template"]
    assert bridge.codes == ["await craftItem('stick', 4)"]
    assert out.templates == out.attempts == 1 and not out.from_llm


def test_the_llm_fixes_what_the_template_cannot(data):
    results = [res(error=FAIL)] * TEMPLATE_TRIES + [res({"stick": 4})]
    out, llm, _, log = solve(Step("craft", "stick", 4), results, data)
    assert out.success and out.from_llm and len(llm.calls) == 1
    assert log.sources == ["template"] * TEMPLATE_TRIES + ["llm"]
    last = llm.calls[0]
    assert "craftItem('stick', 4)" in last[-2]["content"] and "did not confirm" in last[-1]["content"]


def test_searching_never_asks_the_llm(data):
    results = [res(error=MISS, x=15 * (i + 1)) for i in range(4 + MAX_SEARCH_LEGS)]
    out, llm, bridge, _ = solve(Step("mine", "oak_log", 3, "oak_log"), results, data)
    assert not out.success and llm.calls == [] and out.attempts == 4 + MAX_SEARCH_LEGS
    assert "'north'" in bridge.codes[0] and "'east'" in bridge.codes[1]


def test_underground_searches_leave_the_surface_spiral_alone(data):
    c = Coder(FakeLLM(), Bridge([res(error=MISS, x=15)] * 5), data, FakeLibrary(), Log(), max_attempts=4, templates=True)
    c.solve(Step("mine", "coal", 1, "coal_ore"), "t", START, [], lambda: 100)
    assert c.explorer.direction == "north" and c.explorer.left == 1


def test_progress_continues_with_what_is_missing(data):
    timeout = {"type": "Timeout", "message": "time", "line": None}
    out, llm, bridge, _ = solve(Step("mine", "cobblestone", 8, "stone"),
                                [res({"cobblestone": n}, timeout) for n in (2, 3, 4, 5, 6, 7)] + [res({"cobblestone": 8})], data)
    assert out.success and llm.calls == []
    assert [c.rsplit(", ", 1)[1] for c in bridge.codes] == ["8)", "6)", "5)", "4)", "3)", "2)", "1)"]


def test_unreachable_blocks_are_left_behind(data):
    err = {"type": "PrimitiveError", "message": "mineBlock: no oak_log seen within 32 blocks (3 found but unreachable).", "line": 4}
    out, llm, bridge, _ = solve(Step("mine", "oak_log", 1, "oak_log"), [res(error=err), res({"oak_log": 1})], data)
    assert out.success and llm.calls == []
    assert "const start" not in bridge.codes[0] and "const start" in bridge.codes[1]


def test_it_can_rest_between_programs(data):
    seen = []
    out, _, _, _ = solve(Step("mine", "oak_log", 3, "oak_log"), [res(error=MISS, x=15), res({"oak_log": 3})], data,
                         pause=lambda o: seen.append(o) or o)
    assert out.success and len(seen) == 1  # before the second program only


def test_interrupted_templates_run_again(data):
    out, llm, bridge, _ = solve(Step("craft", "stick", 4), [res(error=INTERRUPTED), res({"stick": 4})], data)
    assert out.success and llm.calls == [] and out.attempts == 1 and out.reruns == 1


def blocked(data):
    return lambda s, o: check_plan([s], o.get("inventory", {}), placed_stations(o), data) is not None


def test_a_step_that_lacks_something_goes_back_to_the_planner(data):
    out, llm, _, _ = solve(Step("craft", "stick", 4), [res({}, FAIL)], data, step_blocked=blocked(data))
    assert not out.success and out.attempts == 1 and llm.calls == []
    # The pickaxe broke.
    out, _, _, _ = solve(Step("mine", "cobblestone", 8, "stone"), [res({"cobblestone": 2}, FAIL)], data, step_blocked=blocked(data))
    assert not out.success and out.attempts == 1


def test_smelting_that_ran_out_of_time_is_finished_not_replanned(data):
    """The raw iron isn't missing, it is in the furnace."""
    start = {"inventory": {"raw_iron": 3, "coal": 2}, "position": START["position"], "known_places": FURNACE}
    timeout = {"type": "Timeout", "message": "time", "line": None}
    out, llm, bridge, _ = solve(Step("smelt", "iron_ingot", 3, "raw_iron", "coal"),
                                [res({"iron_ingot": 1, "coal": 1}, timeout, known_places=FURNACE), res({"iron_ingot": 3})],
                                data, start=start, step_blocked=blocked(data))
    assert out.success and llm.calls == []
    assert bridge.codes[1] == "await smeltItem('raw_iron', 'coal', 2)"


def test_templates_use_the_budget_and_are_off_by_default(data):
    out, _, _, _ = solve(Step("mine", "oak_log", 3, "oak_log"), [res(error=MISS, x=15 * i) for i in range(1, 9)], data, budget=3)
    assert out.attempts == 3
    llm = FakeLLM()
    Coder(llm, Bridge([res({"stick": 4})]), data, FakeLibrary(), Log(), max_attempts=4).solve(
        Step("craft", "stick", 4), "t", START, [], lambda: 10)
    assert len(llm.calls) == 1


# ---- task choice and settings ----

def test_tech_tree_order_without_the_llm(data):
    c = Curriculum(None, data, use_llm=True, seed=1, in_order=True)
    obs = {"inventory": {}, "nearby_blocks": {"oak_log": {"count": 5}}}
    assert c.next_task(obs) == ("oak_log", 4, {"source": "tech_tree"})
    c.record("oak_log", 4, True)
    assert c.next_task(obs)[0] == "crafting_table"
    for _ in range(2):
        c.record("crafting_table", 1, False)
    assert c.next_task(obs)[0] == "stick"  # failed twice: move on


@pytest.mark.parametrize("path", [None, "efficient"])
def test_efficient_settings(path):
    cfg = load_config(path and ROOT / "configs" / "experiments" / f"{path}.yaml")
    assert cfg.use_step_templates and cfg.planner == "recipe" and cfg.curriculum == "tech_tree"
    assert not cfg.use_skill_library and cfg.use_self_correction and cfg.use_body
    assert (cfg.num_ctx, cfg.num_predict, cfg.keep_alive) == (4096, 256, "5m")


@pytest.mark.parametrize("name", ["full", "baseline", "no_curriculum", "no_self_correction", "no_skill_library",
                                  "ext_no_body", "ext_no_body_20s", "ext_no_planner"])
def test_the_reported_experiments_are_unchanged(name):
    cfg = load_config(ROOT / "configs" / "experiments" / f"{name}.yaml")
    assert not cfg.use_step_templates and cfg.curriculum == "llm" and cfg.llm_output == "code"
    assert (cfg.num_ctx, cfg.num_predict, cfg.keep_alive) == (8192, 1536, "30m")


def test_it_packs_before_going_underground(data):
    c = Curriculum(None, data, use_llm=True, seed=1, in_order=True)
    c.completed = [f"{n} {i.format(wood='oak')}" for i, n in TECH_TREE[:TECH_TREE.index(("coal", 4))]]
    surface = {"position": {"y": 70}, "nearby_blocks": {"oak_log": {"count": 5}, "grass_block": {"count": 9}}}
    inv = {"stone_pickaxe": 1}
    assert c.next_task({"inventory": inv, **surface})[:2] == ("stone_pickaxe", 3)
    assert c.next_task({"inventory": {"stone_pickaxe": 3}, **surface})[:2] == ("oak_log", 8)
    assert c.next_task({"inventory": {"stone_pickaxe": 3, "birch_log": 8}, **surface})[:2] == ("coal", 4)
    mine = {"position": {"y": 20}, "nearby_blocks": {"stone": {"count": 50}}}
    assert c.next_task({"inventory": inv, **mine})[:2] == ("coal", 4)  # already down there


def test_any_tree_will_do(data):
    """The bot used to search a whole desert for oak and walk past jungle trees (§35)."""
    code = step_program(Step("mine", "oak_log", 3, "oak_log"), 3, data, Explorer())
    assert code.index("oak_log.id]") < code.index("jungle_log.id") and static_problems(code, data) == []
    assert "maxDistance: 96" in code and "jungle_leaves" in code and "moveTo(" in code
    out, llm, _, _ = solve(Step("mine", "oak_log", 3, "oak_log"), [res({"jungle_log": 3})], data, step_blocked=blocked(data))
    assert not out.success and out.attempts == 1 and llm.calls == []  # back to the planner, which uses jungle
    kill = step_program(Step("kill", "beef", 2, "cow"), 2, data, Explorer())
    assert "'pig'" in kill and "killMob(target.name" in kill
    out, _, _, _ = solve(Step("kill", "beef", 2, "cow"), [res({"porkchop": 1})], data, step_blocked=blocked(data))
    assert not out.success and out.attempts == 1
    assert "'pig'" not in step_program(Step("kill", "white_wool", 1, "sheep"), 1, data, Explorer())
    plan = make_planner("recipe", None, data).plan("wooden_pickaxe", 1, {"inventory": {"jungle_log": 3}})[0]
    assert "jungle_planks" in [s.item for s in plan]


def test_a_search_that_runs_out_of_time_is_not_a_failure(data):
    timeout = {"type": "Timeout", "message": "Program exceeded 60000 ms", "line": None}
    out, llm, _, _ = solve(Step("mine", "diamond", 1, "diamond_ore"), [res(error=timeout, x=20 * (i + 1)) for i in range(4 + MAX_SEARCH_LEGS)], data)
    assert llm.calls == [] and out.attempts == 4 + MAX_SEARCH_LEGS


def test_a_creeper_that_keeps_coming_back_is_not_the_programs_fault(data):
    out, llm, _, _ = solve(Step("mine", "coal", 1, "coal_ore"), [res(error=INTERRUPTED)] * 12, data)
    assert llm.calls == [] and out.attempts == 4
