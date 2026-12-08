from agent.planner.steps import Step
from agent.skills.library import SkillLibrary
from agent.verifier.verifier import verify_step, verify_task


def test_verify_uses_inventory_not_success(fixture):
    ok = fixture("result_success.json")
    start = {"inventory": {}}
    assert verify_step(Step("mine", "oak_log", 3, source="oak_log"), start, ok["observation"], ok)[0]
    assert not verify_step(Step("mine", "oak_log", 4, source="oak_log"), start, ok["observation"], ok)[0]


def test_death_always_fails(fixture):
    dead = fixture("result_death.json")
    assert not verify_step(Step("craft", "stick", 1), {"inventory": {}}, {"inventory": {"stick": 9}}, dead)[0]


def test_place_is_checked_from_nearby_blocks():
    obs = {"nearby_blocks": {"crafting_table": {"count": 1}}}
    assert verify_step(Step("place", "crafting_table", 1), {}, obs)[0]
    assert not verify_step(Step("place", "furnace", 1), {}, obs)[0]


def test_verify_task():
    assert verify_task("stick", 4, {"inventory": {"stick": 4}})[0]
    assert not verify_task("stick", 4, {"inventory": {"stick": 3}})[0]


def test_skill_library_dedupes_and_retrieves(tmp_path):
    lib = SkillLibrary(tmp_path)
    step = Step("mine", "oak_log", 3, source="oak_log")
    assert lib.add(step, "await mineBlock('oak_log', 3)", "t") == "mineOakLog"
    lib.add(step, "await mineBlock('oak_log', 3)\nlog('v2')", "t")
    assert len(lib.skills) == 1 and lib.skills["mineOakLog"]["verified_count"] == 2
    assert "async function mineOakLog" in (tmp_path / "mineOakLog.js").read_text()
    lib.add(Step("craft", "stick", 4), "await craftItem('stick', 4)", "t")
    assert lib.retrieve(Step("mine", "birch_log", 2, source="birch_log"))[0]["name"] == "mineOakLog"
    assert SkillLibrary(tmp_path, enabled=False).retrieve(step) == []
