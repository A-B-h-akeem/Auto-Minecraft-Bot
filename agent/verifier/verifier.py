"""Owner: C

Checks task success by comparing inventory before/after. Never trusts the LLM's claim,
and never trusts `success` alone (that only means the code didn't crash).
"""

from __future__ import annotations


def died(result: dict | None) -> bool:
    """The bot died during (or just before) this program. Also look at the events: a death right after
    the body interrupted the program has error type "Interrupted", not "Death"."""
    if not result:
        return False
    if (result.get("error") or {}).get("type") == "Death":
        return True
    return any(e.get("type") == "death" for e in result.get("events", []))


def verify_step(step, start_obs: dict, obs: dict, result: dict | None = None) -> tuple[bool, str]:
    """Did the step happen? Compares the observation now to the one when the step started,
    so progress made across several attempts counts."""
    if died(result):
        return False, "the bot died, so the task failed"
    if step.action == "obtain":  # the whole task: what counts is having it
        return verify_task(step.item, step.count, obs)
    if step.action == "place":
        if step.item in obs.get("nearby_blocks", {}):
            return True, f"a {step.item} is placed nearby"
        return False, f"no {step.item} is placed within range"
    before = start_obs.get("inventory", {}).get(step.item, 0)
    now = obs.get("inventory", {}).get(step.item, 0)
    if now - before >= step.count:
        return True, f"{step.item}: {before} -> {now} (needed +{step.count})"
    return False, f"needed {step.count} more {step.item}, got {now - before} (now {now})"


def verify_task(item: str, count: int, obs: dict) -> tuple[bool, str]:
    have = obs.get("inventory", {}).get(item, 0)
    if have >= count:
        return True, f"has {have} {item} (needed {count})"
    return False, f"has {have} {item}, needed {count}"
