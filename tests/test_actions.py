"""The LLM's help as a JSON list of actions (CHANGELOG §41): short prompts, and nothing it writes becomes code."""

import json

from agent.codegen.actions import SCHEMA, compile_reply, prompt
from agent.codegen.checks import syntax_problems
from agent.codegen.codegen import TEMPLATE_TRIES, Coder
from agent.codegen.prompts import SYSTEM
from agent.planner.steps import Step
from tests.test_reactive import FakeBridge, FakeLibrary, FakeLog
from tests.test_templates import FAIL, START, res


def reply(*actions):
    return json.dumps({"actions": list(actions)})


def test_actions_become_a_valid_program(data):
    code, problems = compile_reply(reply({"do": "explore", "name": "west", "count": 1},
                                         {"do": "mine", "name": "raw_iron", "count": 1}), data, 20)
    assert problems == [] and syntax_problems(code) == []
    assert "exploreUntil('west'" in code and "mcData.blocksByName.iron_ore.id" in code  # it named the item, not the block


def test_names_the_model_makes_up_never_become_code(data):
    for name in ("cow'); process.exit(); ('", "unobtainium", "", "../x"):
        for do in ("mine", "craft", "smelt", "place", "kill", "explore"):
            code, problems = compile_reply(reply({"do": do, "name": name, "count": 1}), data, 20)
            assert code == "" and problems
    assert compile_reply("sorry, I can't", data, 20)[1]
    code, _ = compile_reply(reply({"do": "smelt", "name": "raw_iron", "count": 1, "fuel": "x'); evil('"}), data, 20)
    assert "evil" not in code


def test_the_coder_asks_for_actions_and_the_prompt_is_short(data):
    class LLM:
        def chat(self, messages, purpose="", schema=None):
            self.messages, self.schema = messages, schema
            return reply({"do": "craft", "name": "stick", "count": 4})

    llm = LLM()
    c = Coder(llm, FakeBridge([res(error=FAIL)] * TEMPLATE_TRIES + [res({"stick": 4})]), data, FakeLibrary(), FakeLog(),
              max_attempts=4, templates=True, llm_output="actions")
    out = c.solve(Step("craft", "stick", 4), "t", START, [], lambda: 10)
    assert out.success and out.llm_programs == 1 and llm.schema == SCHEMA
    text = "".join(m["content"] for m in llm.messages)
    assert "did not confirm" in text and len(text) < len(SYSTEM) / 2


def test_prompt_without_a_result(data):
    assert "Step: craft 4 stick" in prompt(Step("craft", "stick", 4), START, [], "why", None, [])[1]["content"]


def test_the_step_is_tried_again_and_nonsense_is_refused(data):
    code, problems = compile_reply(reply({"do": "explore", "name": "west", "count": 1}), data, 20, "await craftItem('stick', 4)")
    assert problems == [] and code.index("exploreUntil") < code.index("craftItem('stick', 4)") and syntax_problems(code) == []
    for bad in ({"do": "craft", "name": "coal"}, {"do": "craft", "name": "iron_ingot"}, {"do": "place", "name": "coal"}):
        assert compile_reply(reply({**bad, "count": 1}), data, 20, "await craftItem('stick', 4)")[0] == ""
