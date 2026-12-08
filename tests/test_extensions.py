"""The two extension switches (CHANGELOG §22): use_body (the reactive body) and planner: none (no plan)."""

from pathlib import Path

from agent.codegen.codegen import MAX_PROGRESS_LEGS, Coder
from agent.codegen.prompts import SYSTEM, system_prompt
from agent.config import load_config
from agent.curriculum.curriculum import Curriculum
from agent.planner.planner import make_planner
from agent.planner.steps import Step
from agent.verifier.verifier import verify_step
from tests.test_reactive import FakeBridge, FakeLibrary, FakeLLM, FakeLog

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "configs" / "experiments"


def test_extension_configs_differ_from_full_in_one_switch():
    full = load_config(EXP / "full.yaml")
    no_body = load_config(EXP / "ext_no_body.yaml")
    no_planner = load_config(EXP / "ext_no_planner.yaml")
    assert full.use_body and full.planner == "llm"
    assert not no_body.use_body and no_body.planner == "llm" and no_body.program_seconds == 60
    assert no_planner.use_body and no_planner.planner == "none" and no_planner.program_seconds == full.program_seconds
    for cfg in (no_body, no_planner):
        assert (cfg.use_curriculum, cfg.use_skill_library, cfg.use_self_correction, cfg.attempt_budget) == \
            (full.use_curriculum, full.use_skill_library, full.use_self_correction, full.attempt_budget)


def test_no_planner_makes_the_whole_task_one_step(data):
    steps, info = make_planner("none", None, data).plan("iron_pickaxe", 1, {"inventory": {}})
    assert [s.text() for s in steps] == ["obtain 1 iron_pickaxe"]
    assert "whole task" in steps[0].primitive()
    # Done when the bot has it (absolute, so leftovers count), not "gained N".
    have = {"inventory": {"iron_pickaxe": 1}}
    assert verify_step(steps[0], have, have)[0]
    assert not verify_step(steps[0], {"inventory": {}}, {"inventory": {"stick": 4}})[0]


def gained(item, n):
    return {"success": False, "duration_ms": 20000, "error": {"type": "Timeout", "message": "time", "line": None},
            "events": [], "inventory_delta": {item: n} if n else {},
            "observation": {"inventory": {item: n}, "position": {"x": 0, "y": 64, "z": 0}}}


def test_whole_task_programs_that_gain_items_are_progress(data):
    """With no plan, a task takes many short programs: those that get something don't use up attempts."""
    step = Step("obtain", "iron_pickaxe", 1)
    bridge = FakeBridge([gained("oak_log", 2)] * 10 + [gained("stick", 0)] * 4)
    c = Coder(FakeLLM(), bridge, data, FakeLibrary(), FakeLog(), max_attempts=4)
    out = c.solve(step, "obtain 1 iron_pickaxe", {"inventory": {}}, [], lambda: 100)
    assert not out.success and out.progress_legs == 10 and out.attempts == 14
    # Capped, and only for whole-task steps.
    bridge = FakeBridge([gained("oak_log", 2)] * (MAX_PROGRESS_LEGS + 4))
    out = Coder(FakeLLM(), bridge, data, FakeLibrary(), FakeLog(), max_attempts=4).solve(
        step, "t", {"inventory": {}}, [], lambda: 500)
    assert out.progress_legs == MAX_PROGRESS_LEGS and out.attempts == MAX_PROGRESS_LEGS + 4
    out = Coder(FakeLLM(), FakeBridge([gained("oak_log", 1)] * 4), data, FakeLibrary(), FakeLog(), max_attempts=4).solve(
        Step("mine", "oak_log", 5, source="oak_log"), "t", {"inventory": {}}, [], lambda: 100)
    assert out.progress_legs == 0 and out.attempts == 4


def test_without_the_body_the_prompt_says_nothing_happens_by_itself(data):
    assert system_prompt(True) == SYSTEM
    no_body = system_prompt(False)
    assert "keeps it alive by itself" not in no_body and "does NOTHING by itself" in no_body
    llm = FakeLLM()
    Coder(llm, FakeBridge([gained("oak_log", 3)]), data, FakeLibrary(), FakeLog(), max_attempts=4, body=False).solve(
        Step("mine", "oak_log", 3, source="oak_log"), "t", {"inventory": {}}, [], lambda: 10)
    assert llm.calls[0][0]["content"] == no_body


def test_without_the_body_no_survival_tasks(data):
    hungry = {"inventory": {}, "food": 4, "health": 8}
    on = Curriculum(None, data, use_llm=False, seed=1)
    off = Curriculum(None, data, use_llm=False, seed=1, survival=False)
    assert on.next_task(hungry)[2]["source"] == "survival"
    assert off.next_task(hungry)[2]["source"] != "survival"
