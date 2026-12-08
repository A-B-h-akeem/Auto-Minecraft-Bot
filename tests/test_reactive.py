"""The reactive loop: interrupted programs re-run without the LLM, time limits per step, history."""

from agent.codegen.codegen import MAX_RERUNS, Coder, climbed, summarize
from agent.planner.steps import Step


class FakeLLM:
    def __init__(self):
        self.calls = []

    def chat(self, messages, purpose=""):
        self.calls.append(messages)
        return "```javascript\nawait mineBlock('oak_log', 3)\n```"


class FakeBridge:
    """Returns the given results in order, recording the timeouts it was asked for."""

    def __init__(self, results):
        self.results = list(results)
        self.timeouts = []

    def execute(self, code, task="", timeout_ms=None):
        self.timeouts.append(timeout_ms)
        return self.results.pop(0)


class FakeLibrary:
    def retrieve(self, step):
        return []

    def names(self):
        return set()


class FakeLog:
    def attempt(self, **kw):
        pass


def result(logs, error=None):
    return {"success": error is None, "duration_ms": 5000, "error": error, "events": [],
            "inventory_delta": {"oak_log": logs} if logs else {},
            "observation": {"inventory": {"oak_log": logs}, "position": {"x": 0, "y": 64, "z": 0}}}


INTERRUPTED = {"type": "Interrupted", "message": "Program stopped early because a creeper is 3 blocks away.", "line": None}


def coder(bridge, llm, data):
    return Coder(llm, bridge, data, FakeLibrary(), FakeLog(), max_attempts=4, program_seconds=20, max_program_seconds=60)


def test_interrupted_program_reruns_without_llm(data):
    llm, bridge = FakeLLM(), FakeBridge([result(1, INTERRUPTED), result(3)])
    out = coder(bridge, llm, data).solve(Step("mine", "oak_log", 3), "obtain 3 oak_log", {"inventory": {}}, [], lambda: 10)
    assert out.success
    assert len(llm.calls) == 1  # the rerun reused the code
    assert out.attempts == 1 and out.reruns == 1 and out.executions == 2


def test_reruns_are_capped(data):
    llm = FakeLLM()
    bridge = FakeBridge([result(0, INTERRUPTED)] * (MAX_RERUNS + 1) + [result(3)])
    out = coder(bridge, llm, data).solve(Step("mine", "oak_log", 3), "obtain 3 oak_log", {"inventory": {}}, [], lambda: 10)
    assert out.success
    assert out.reruns == MAX_RERUNS
    assert len(llm.calls) == 2  # after the cap, the model is asked again


def test_step_time_limits(data):
    c = coder(None, None, data)
    assert c.step_timeout_s(Step("craft", "stick", 4)) == 20
    assert c.step_timeout_s(Step("smelt", "iron_ingot", 3, "raw_iron", "coal")) == 48
    assert c.step_timeout_s(Step("smelt", "iron_ingot", 8, "raw_iron", "coal")) == 60  # capped by the game setting
    bridge = FakeBridge([result(3)])
    coder(bridge, FakeLLM(), data).solve(Step("mine", "oak_log", 3), "t", {"inventory": {}}, [], lambda: 10)
    assert bridge.timeouts == [27000]


def test_history_is_shown_to_the_model(data):
    llm = FakeLLM()
    c = coder(FakeBridge([result(1, {"type": "PrimitiveError", "message": "walked north, saw no oak_log", "line": 2}), result(3)]), llm, data)
    c.solve(Step("mine", "oak_log", 3), "t", {"inventory": {}}, [], lambda: 10)
    feedback = llm.calls[1][-1]["content"]
    assert "Recent programs" in feedback or len(c.history) == 2
    assert "walked north" in c.history[0]
    nxt = FakeLLM()
    c.llm = nxt
    c.bridge = FakeBridge([result(3)])
    c.solve(Step("mine", "oak_log", 3), "t", {"inventory": {}}, [], lambda: 10)
    assert "Recent programs" in nxt.calls[0][1]["content"]


def test_summary_mentions_body_events():
    r = result(2, INTERRUPTED)
    r["events"] = [{"type": "reflex", "text": "ran away from creeper (health 18)"}]
    line = summarize("mine 3 oak_log", r, [], False, "got 2/3")
    assert "Interrupted" in line and "ran away from creeper" in line and "oak_log +2" in line


def test_mob_used_as_block_is_caught(data):
    from agent.codegen.checks import static_problems
    code = "const cow = () => bot.findBlock({ matching: mcData.blocksByName.cow.id, maxDistance: 32 })\nawait killMob('cow', 10)"
    problems = static_problems(code, data)
    assert any("is a mob" in p and "nearestEntity" in p for p in problems)
    ok = "const cow = () => bot.nearestEntity(e => e.name === 'cow')\nawait killMob('cow', 15)"
    assert not any("mob" in p for p in static_problems(ok, data))


def moved_result(x, error):
    r = result(0, error)
    r["observation"]["position"] = {"x": x, "y": 64, "z": 0}
    return r


def test_search_legs_dont_use_up_attempts(data):
    from agent.codegen.codegen import MAX_SEARCH_LEGS
    not_found = {"type": "RuntimeError", "message": "walked north but saw no cow yet", "line": 4}
    # Each program walks 15 more blocks and finds nothing: more programs than max_attempts are allowed.
    results = [moved_result(15 * (i + 1), not_found) for i in range(4 + MAX_SEARCH_LEGS)]
    bridge = FakeBridge(results)
    out = coder(bridge, FakeLLM(), data).solve(Step("kill", "beef", 1, "cow"), "t", {"inventory": {}, "position": {"x": 0, "y": 64, "z": 0}}, [], lambda: 30)
    assert out.search_legs == MAX_SEARCH_LEGS
    assert out.attempts == 4 + MAX_SEARCH_LEGS  # every one counts toward the budget
    # Standing still (a real failure) uses attempts as before.
    still = FakeBridge([moved_result(0, not_found)] * 4)
    out = coder(still, FakeLLM(), data).solve(Step("kill", "beef", 1, "cow"), "t", {"inventory": {}, "position": {"x": 0, "y": 64, "z": 0}}, [], lambda: 30)
    assert out.attempts == 4 and out.search_legs == 0


def test_budget_is_respected_inside_a_step(data):
    not_found = {"type": "RuntimeError", "message": "saw no cow", "line": 4}
    bridge = FakeBridge([moved_result(15 * (i + 1), not_found) for i in range(10)])
    out = coder(bridge, FakeLLM(), data).solve(Step("kill", "beef", 1, "cow"), "t", {"inventory": {}, "position": {"x": 0, "y": 64, "z": 0}}, [], lambda: 3)
    assert out.attempts == 3


def test_climbing_out_counts_as_progress():
    """exploreUntil climbs to the surface first when underground: 2+ blocks up while climbing is progress."""
    before = {"position": {"x": 0, "y": 16, "z": 0}}
    ev = [{"type": "log", "text": "exploreUntil: underground at y=16: climbing to the surface first"}]
    up = {"error": {"type": "RuntimeError"}, "events": ev, "observation": {"position": {"x": 0, "y": 18, "z": 0}}}
    assert climbed(before, up)
    stuck = {**up, "observation": {"position": {"x": 0, "y": 17, "z": 0}}}
    assert not climbed(before, stuck)
    no_climb = {**up, "events": []}  # rising for another reason (e.g. swimming up) is not a climb
    assert not climbed(before, no_climb)
    assert not climbed(before, {**up, "error": {"type": "Death"}})
