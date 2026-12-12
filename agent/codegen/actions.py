"""The LLM's help as a short list of actions instead of a JavaScript program (llm_output: actions, CHANGELOG §41).

When a step template keeps failing, the model picks one or two actions from a fixed menu and this module turns
them into a program that ends by trying the step again. Compared with writing JavaScript (codegen/prompts.py) the prompt and the reply are several
times shorter, the reply can't have syntax errors or invented functions (Ollama holds it to SCHEMA), and no
text the model writes ends up as code: names are checked against the game data.
"""

from __future__ import annotations

import json

from agent.codegen.templates import DIRECTIONS, Explorer, step_program
from agent.llm.client import extract_json
from agent.mcdata import PREFERRED_SOURCE, SMELTING, GameData
from agent.planner.steps import Step

MAX_ACTIONS = 2

SCHEMA = {
    "type": "object", "required": ["actions"],
    "properties": {"actions": {"type": "array", "minItems": 1, "maxItems": MAX_ACTIONS, "items": {
        "type": "object", "required": ["do", "name", "count"],
        "properties": {
            "do": {"type": "string", "enum": ["mine", "craft", "smelt", "place", "kill", "explore"]},
            "name": {"type": "string", "maxLength": 40},
            "count": {"type": "integer", "minimum": 1, "maximum": 64},
            "fuel": {"type": "string", "maxLength": 40},
        }}}},
}

SYSTEM = f"""A Minecraft 1.21.1 bot is stuck on a step. Choose 1 or {MAX_ACTIONS} actions that get around the problem.
After them the bot tries the step again by itself, so don't repeat the step.
Reply with JSON only: {{"actions": [{{"do": "...", "name": "...", "count": 1}}]}}
- mine: name = block. craft, place: name = item. kill: name = mob. smelt: name = input item, plus "fuel".
- explore: name = north, south, east, west (on the surface) or down (for stone and ores). count = 1.
Use exact Minecraft names (oak_log, raw_iron). The bot walks, picks tools and fights by itself.
If something is missing, get it. If a place does not work or nothing was found, explore. Fuel: coal, or any planks or log."""


def prompt(step, obs: dict, facts: list[str], reason: str, result: dict | None, history: list[str]) -> list[dict]:
    err = ((result or {}).get("error") or {}).get("message") or ""
    inv = obs.get("inventory", {})
    user = [f"Step: {step.text()}", f"What went wrong: {err[:300] or reason[:200]}"]
    if history:
        user.append("Last tries:\n- " + "\n- ".join(h[:160] for h in history[-3:]))
    if facts:
        user.append("Facts: " + " ".join(facts)[:500])
    user.append("Inventory: " + json.dumps(inv))
    user.append("Blocks in sight: " + (", ".join(list(obs.get("nearby_blocks", {}))[:15]) or "none"))
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "\n".join(user)}]


def compile_reply(reply: str, data: GameData, seconds: int, retry: str | None = None) -> tuple[str, list[str]]:
    """(program, problems) for the model's reply. A name that isn't in the game data is a problem, never code.
    retry: the step's own program, run after the actions."""
    try:
        raw = extract_json(reply)
        raw = raw["actions"] if isinstance(raw, dict) else raw
        assert isinstance(raw, list) and raw
    except (ValueError, KeyError, TypeError, AssertionError):
        return "", ["the reply was not a JSON list of actions"]
    parts, problems = [], []
    for a in raw[:MAX_ACTIONS]:
        code = _action(a, data, seconds) if isinstance(a, dict) else None
        if code:
            parts.append("{\n" + code + "\n}")
        else:
            problems.append(f"can't do {json.dumps(a)[:120]}: not an action with an exact Minecraft name")
    if not parts:
        return "", problems
    if retry:
        parts.append("{\n" + retry + "\n}")
    return "\n".join(parts), []


def _action(a: dict, data: GameData, seconds: int) -> str | None:
    do, name = str(a.get("do")), str(a.get("name", "")).strip().lower().replace("minecraft:", "").replace(" ", "_")
    try:
        count = max(1, min(64, int(a.get("count", 1))))
    except (TypeError, ValueError):
        count = 1
    if do == "explore":
        if name not in DIRECTIONS + ("down",):
            return None
        return f"await exploreUntil('{name}', {max(8, min(15, seconds - 5))}, () => null)"
    fuel = a.get("fuel")
    step = None
    if do == "mine":
        block = name if name in data.blocks else None
        if name in data.items and (block is None or name in ("cobblestone",)):
            block = data.mining_source(name)  # it named the item, e.g. raw_iron
        step = block and Step("mine", data.drop_of(block), count, source=block)
    elif do == "smelt":
        step = Step("smelt", name, count, source=name, fuel=str(fuel) if fuel in data.items else "coal")
    elif do == "kill":
        step = Step("kill", name, count, source=name)
    elif do == "craft" and name in data.recipes and name not in SMELTING and name not in PREFERRED_SOURCE:  # not "craft coal"
        step = Step(do, name, count)
    elif do == "place" and name in data.blocks:
        step = Step(do, name, count)
    return step_program(step, count, data, Explorer(), seconds) if step else None
