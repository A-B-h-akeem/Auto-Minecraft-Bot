"""Owner: B

Generates bot programs and fixes them using error messages (self-correction loop).

For one plan step: write code -> check it -> run it -> verify from the inventory. If it failed, show
the model what happened and ask for a fix, up to `max_attempts` times (1 when self-correction is off).
Code that fails the static checks counts as an attempt but is never sent to the game.

Programs are short (Config.program_seconds), so the agent sees the world often. Two things keep that
cheap and steerable:
- A program the bot's body INTERRUPTED (an emergency: low health, a creeper, drowning...) was not
  wrong, so the same code runs again once the body has dealt with it, without asking the LLM
  (up to MAX_RERUNS per step). Reruns are not generated programs, so they don't use the budget.
- The model sees a short history of the last programs (what each did and how it ended), so it can
  keep going where the last one stopped (e.g. explore a direction it hasn't tried yet).

With step templates on (use_step_templates), the program for a step comes from agent/codegen/templates.py and
the LLM is only asked after TEMPLATE_TRIES template programs failed for a reason it might fix. Searching,
partial progress and interruptions carry on with the template; a step that lacks something goes back to the
planner. A template program uses one attempt of the budget, like a generated one.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace

from agent.bridge import Bridge
from agent.codegen import actions
from agent.codegen.checks import static_problems
from agent.codegen.prompts import SYSTEM, feedback_prompt, step_prompt, system_prompt
from agent.codegen.templates import RAW_MEAT, Explorer, is_search_miss, is_unreachable, step_program
from agent.llm.client import LLMClient, extract_code
from agent.mcdata import GameData, is_surface_step, step_facts
from agent.verifier.verifier import died, verify_step

MAX_RERUNS = 2  # per step: re-run interrupted code without the LLM
MAX_SEARCH_LEGS = 6  # per step: failed programs that still explored new ground don't use up an attempt
SEARCH_DISTANCE = 12  # blocks moved for a program to count as a search leg
MAX_PROGRESS_LEGS = 30  # per whole-task step (planner: none): failed programs that still gained items
MAX_CLIMB_LEGS = 30  # per step: programs that climbed toward the surface (2+ blocks up); by hand ~2 blocks per program
HISTORY = 6  # programs shown to the model
LEG_PROGRESS = 30  # blocks a search leg must get in its direction, or the next one turns
TEMPLATE_TRIES = 2  # per step: template programs that may really fail before the LLM is asked


def interrupted(result: dict | None) -> bool:
    return bool(result) and (result.get("error") or {}).get("type") == "Interrupted"


def moved(before: dict, after: dict) -> float:
    a, b = before.get("position"), after.get("position")
    if not a or not b:
        return 0.0
    return max(((a["x"] - b["x"]) ** 2 + (a["z"] - b["z"]) ** 2) ** 0.5, abs(a["y"] - b["y"]) * 2)


def climbed(before: dict, result: dict | None) -> bool:
    """A program that climbed toward the surface (exploreUntil does that first when underground): progress."""
    if not result or (result.get("error") or {}).get("type") in ("SyntaxError", "Death", "Disconnected"):
        return False
    a, b = before.get("position"), (result.get("observation") or {}).get("position")
    rose = bool(a and b) and b["y"] - a["y"] >= 2
    return rose and any("climbing to the surface" in e.get("text", "") for e in result.get("events", []))


def progressed(result: dict | None) -> bool:
    """A program that failed but gained items. With no plan (planner: none) one step is a whole task,
    which takes many short programs: each one that gets something is progress, not a mistake."""
    if not result or (result.get("error") or {}).get("type") in ("SyntaxError", "Death", "Disconnected"):
        return False
    return any(v > 0 for v in (result.get("inventory_delta") or {}).values())


def searched(before: dict, result: dict | None) -> bool:
    """A program that failed but explored: it ran without a code error and moved the bot into new ground.
    Short programs search one leg at a time, so this is progress, not a mistake."""
    if not result or (result.get("error") or {}).get("type") in ("SyntaxError", "Death", "Disconnected"):
        return False
    return moved(before, result.get("observation") or {}) >= SEARCH_DISTANCE


def not_its_fault(result: dict | None) -> bool:
    """Stopped by the body (a creeper close by...), or its digging was cut short: the program wasn't wrong. A creeper
    that kept coming back made the LLM send the bot from y 111 up to the surface while looking for coal (§41)."""
    err = (result or {}).get("error") or {}
    msg = str(err.get("message", "")).lower()
    # ...or the animal ran faster than the bot: the next try starts from closer.
    return err.get("type") == "Interrupted" or "aborted" in msg or "could not kill" in msg


def gained(step, start_obs: dict, obs: dict) -> int:
    """How many of the step's item the bot has gained since the step started."""
    return obs.get("inventory", {}).get(step.item, 0) - start_obs.get("inventory", {}).get(step.item, 0)


def summarize(step_text: str, result: dict | None, problems: list[str], verified: bool, reason: str) -> str:
    """One line about one program, for the history the model sees."""
    if result is None:
        return f"[{step_text}] not run: {'; '.join(problems)[:160]}"
    secs = round(result.get("duration_ms", 0) / 1000)
    err = result.get("error")
    if verified:
        how = "done"
    elif err:
        how = f"{err['type']}: {err['message'][:160]}"
    else:
        how = f"finished but {reason[:120]}"
    parts = [f"[{step_text}] {secs}s, {how}"]
    if result.get("inventory_delta"):
        parts.append("inventory " + ", ".join(f"{k} {v:+d}" for k, v in result["inventory_delta"].items()))
    notes = [e["text"] for e in result.get("events", []) if e["type"] in ("reflex", "interrupt", "world")]
    explore = [e["text"] for e in result.get("events", []) if e["type"] == "log" and "exploreUntil" in e["text"]]
    if notes:
        parts.append("body: " + "; ".join(notes[-3:]))
    if explore:
        parts.append(explore[-1][:120])
    pos = (result.get("observation") or {}).get("position")
    if pos:
        parts.append(f"ended at ({round(pos['x'])}, {round(pos['y'])}, {round(pos['z'])})")
    return " | ".join(parts)


@dataclass
class StepOutcome:
    success: bool
    attempts: int = 0
    executions: int = 0
    reruns: int = 0
    search_legs: int = 0
    climb_legs: int = 0
    progress_legs: int = 0
    templates: int = 0       # programs that came from a template
    llm_programs: int = 0    # programs the LLM wrote
    code: str = ""
    from_llm: bool = False   # the last program (`code`) was written by the LLM
    reason: str = ""
    died: bool = False
    observation: dict = field(default_factory=dict)


class Coder:
    def __init__(self, llm: LLMClient, bridge: Bridge, data: GameData, library, logger, max_attempts: int,
                 program_seconds: int = 20, max_program_seconds: int = 60, body: bool = True,
                 templates: bool = False, llm_output: str = "code"):
        self.llm = llm
        self.bridge = bridge
        self.data = data
        self.library = library
        self.logger = logger
        self.max_attempts = max_attempts
        self.program_seconds = program_seconds
        self.max_program_seconds = max_program_seconds
        self.system = system_prompt(body)
        self.history: deque[str] = deque(maxlen=HISTORY)  # kept across steps and tasks
        self.templates = templates
        self.llm_output = llm_output  # code (JavaScript) | actions (a short JSON list, agent/codegen/actions.py)
        self.explorer = Explorer()  # kept across steps and tasks

    def step_timeout_s(self, step) -> int:
        """Short by default; steps that can't be done in that time get what they need."""
        base = self.program_seconds
        if step.action == "smelt":
            base = max(base, 15 + 11 * step.count)  # ~10 s per item in a furnace
        elif step.action == "mine" and step.count > 1:
            base = max(base, 12 + 5 * step.count)
        return min(base, self.max_program_seconds)

    def solve(self, step, task: str, obs: dict, done: list[str], budget_left, rest_can_run=None,
              step_blocked=None, pause=None) -> StepOutcome:
        """rest_can_run(obs) -> bool: whether the remaining plan steps can run from this state. An
        intermediate step that fell short of its count still counts as done if they can (e.g. a step
        that should add 4 planks added 2, but there are now enough planks for what comes next).
        step_blocked(step, obs) -> bool: the planner says the step can't run from this state (an ingredient
        or tool is missing). Then a template failure ends the step, so the caller can make a new plan.
        pause(obs) -> obs: called before every program after the first (e.g. to rest when weak at night)."""
        start_obs = obs
        before = obs
        timeout_s = self.step_timeout_s(step)
        if self.templates and step.action in ("mine", "kill"):
            # Programs are short so that the model can rethink often. A template has nothing to rethink, and
            # a search cut into 20 s pieces spends much of its time starting again.
            timeout_s = self.max_program_seconds
        skills = self.library.retrieve(step)
        messages = [{"role": "system", "content": self.system},
                    {"role": "user", "content": step_prompt(step, task, obs, skills, done, step_facts(step, obs, self.data),
                                                            history=list(self.history), seconds=timeout_s)}]
        out = StepOutcome(False, observation=obs)
        code, reply = "", ""
        rerun = False
        tries = 0  # counts toward max_attempts; out.attempts counts generated programs (the budget)
        attempt = 0
        template_fails = 0
        from_template = skip_near = False
        result, last_reason = None, ""
        while tries < self.max_attempts or rerun:
            if not rerun:
                if budget_left() - out.attempts <= 0:
                    out.reason = "attempt budget used up"
                    break
                if pause and attempt > 0:
                    obs = pause(obs)  # a starving bot hunted 9 programs through one night and was shot (§41)
                tries += 1
                attempt += 1
                out.attempts = attempt
                program = None
                if self.templates and template_fails < TEMPLATE_TRIES:
                    missing = step.count - max(0, gained(step, start_obs, obs))
                    program = step_program(step, missing, self.data, self.explorer, timeout_s, skip_near)
                from_template = program is not None
                out.from_llm = not from_template
                if from_template:
                    out.templates += 1
                    code, problems = program, []  # tests check every template, so no checks (and no node) here
                    reply = f"```javascript\n{code}\n```"
                else:
                    out.llm_programs += 1
                    if self.llm_output == "actions":
                        ask = actions.prompt(step, obs, step_facts(step, obs, self.data), last_reason, result, list(self.history))
                        reply = self.llm.chat(ask, purpose=f"actions:{step.text()}", schema=actions.SCHEMA)
                        missing = step.count - max(0, gained(step, start_obs, obs))
                        retry = step_program(step, missing, self.data, self.explorer, timeout_s, skip_near)
                        code, problems = actions.compile_reply(reply, self.data, timeout_s, retry)
                    else:
                        reply = self.llm.chat(messages, purpose=f"code:{step.text()}")
                        code = extract_code(reply)
                        problems = static_problems(code, self.data, self.library.names())
            else:
                problems = []  # same code as before: it already passed the checks
            result = None
            if problems:
                ok, reason = False, "not run: " + "; ".join(problems)
            else:
                before = obs
                result = self.bridge.execute(code, task=f"{task} / {step.text()}", timeout_ms=timeout_s * 1000)
                out.executions += 1
                obs = result["observation"]
                ok, reason = verify_step(step, start_obs, obs, result)
                if not ok and not died(result) and rest_can_run and rest_can_run(obs):
                    ok, reason = True, f"{reason}, but the rest of the plan can run with what the bot has now"
            self.logger.attempt(task=task, step=step, attempt=attempt, code=code, problems=problems,
                                result=result, verified=ok, reason=("(rerun after interruption) " if rerun else "") + reason,
                                source="template" if from_template else "llm")
            self.history.append(summarize(step.text(), result, problems, ok, reason))
            out.code, out.reason, out.observation = code, reason, obs
            last_reason = reason
            if ok:
                out.success = True
                return out
            if died(result):
                out.died = True
                return out  # death fails the task (docs/interface.md §4)
            # Interrupted by an emergency: the code wasn't wrong, run it again from the new state.
            rerun = interrupted(result) and out.reruns < MAX_RERUNS
            if rerun:
                out.reruns += 1
                continue
            got_some = from_template and gained(step, start_obs, obs) > gained(step, start_obs, before)
            if from_template:
                if step_blocked and self._blocked(step, start_obs, obs, result, step_blocked):
                    out.reason = f"{reason}; the step can't run with what the bot has now"
                    return out
                skip_near = is_unreachable(result)
                climbing = climbed(before, result)
                if is_search_miss(result):
                    # (while climbing out of a mine it hasn't searched in this direction yet)
                    if is_surface_step(step) and not climbing:
                        # Blocked unless it got somewhere that way: walking around a river or cliff for 50 s ended
                        # where it started three times in a row on a desert seed (§41).
                        self.explorer.missed(blocked=self.explorer.progress(before, obs) < LEG_PROGRESS)
                elif not (got_some or climbing or skip_near or searched(before, result)  # a search that ran out of time
                          or not_its_fault(result)):
                    template_fails += 1
            if got_some and self.max_attempts > 1 and out.progress_legs < MAX_PROGRESS_LEGS:
                out.progress_legs += 1  # capped: the body may eat what a hunt gets, so the count can go down again
                tries -= 1
            elif (self.max_attempts > 1 and step.action == "obtain" and out.progress_legs < MAX_PROGRESS_LEGS
                    and progressed(result)):
                out.progress_legs += 1
                tries -= 1  # still uses the budget (it was a generated program)
            elif self.max_attempts > 1 and out.climb_legs < MAX_CLIMB_LEGS and climbed(before, result):
                out.climb_legs += 1
                tries -= 1  # still uses the budget (it was a generated program)
            elif self.max_attempts > 1 and out.search_legs < MAX_SEARCH_LEGS and searched(before, result):
                out.search_legs += 1
                tries -= 1  # still uses the budget (it was a generated program)
            # Keep the conversation short for a small model: original request, last code, feedback.
            messages = messages[:2] + [{"role": "assistant", "content": reply},
                                       {"role": "user", "content": feedback_prompt(result, problems, reason, code,
                                                                                   history=list(self.history)[:-1])}]
        return out

    @staticmethod
    def _blocked(step, start_obs: dict, obs: dict, result: dict | None, step_blocked) -> bool:
        """The step can't run from here, so a new plan is needed, not another program."""
        if step.action == "smelt" and obs.get("inventory", {}).get(step.source, 0) < \
                start_obs.get("inventory", {}).get(step.source, 0):
            return False  # the missing input is in the furnace: smeltItem takes it back out
        # It found another kind of wood, or of meat: plan again with that.
        same_kind = RAW_MEAT if step.item in RAW_MEAT else None
        before, now = start_obs.get("inventory", {}), obs.get("inventory", {})
        for i, n in now.items():
            if i != step.item and n > before.get(i, 0) and (
                    (step.item.endswith("_log") and i.endswith("_log")) or (same_kind and i in same_kind)):
                return True
        missing = step.count - max(0, gained(step, start_obs, obs))
        return step_blocked(replace(step, count=max(1, missing)), obs)
