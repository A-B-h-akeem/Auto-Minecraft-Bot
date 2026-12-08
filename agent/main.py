"""Owner: B

Main agent loop: observe -> propose task -> plan -> generate -> execute -> verify -> store skill.

Usage (from the repo root, with the server and the bot sandbox running):
  .venv/bin/python -m agent.main --config configs/experiments/full.yaml --seed 12345 --budget 40
  .venv/bin/python -m agent.main --task "1 wooden_pickaxe"          # one task, no curriculum

The attempt budget counts generated programs (each LLM-written program, run or rejected by the checks).
"""

from __future__ import annotations

import argparse
import signal
import sys
import time

from agent.bridge import Bridge, BridgeError
from agent.codegen.codegen import Coder
from agent.config import load_config
from agent.curriculum.curriculum import Curriculum, needs_food
from agent.llm.client import LLMClient, LLMError
from agent.logger import RunLogger
from agent.planner.planner import make_planner
from agent.mcdata import game_data, is_surface_step, local_wood, placed_stations
from agent.planner.recipe import PlanError, check_plan
from agent.planner.steps import split_long_steps
from agent.skills.library import SkillLibrary
from agent.verifier.verifier import verify_task

MAX_REPLANS = 2  # per task
NIGHT_REST_MS = 480_000  # a Minecraft night lasts about 7 minutes
HEAL_REST_MS = 120_000
WEAK_HEALTH = 10


def rest_if_needed(bridge: Bridge, step, obs: dict, log_rows: list) -> dict:
    """Like a player: don't do surface work at night, and heal before carrying on when badly hurt.
    The body digs in and waits (POST /rest). It runs no generated code and uses no attempts."""
    ask = None
    if obs.get("health", 20) <= WEAK_HEALTH:
        ask = ("healed", HEAL_REST_MS)
    elif obs.get("is_night") and is_surface_step(step):
        ask = ("day", NIGHT_REST_MS)
    if not ask or _stop["requested"]:
        return obs
    r = bridge.rest(*ask)
    log_rows.append({"before": step.text(), "until": ask[0], "seconds": round(r.get("rested_ms", 0) / 1000),
                     "reason": r.get("reason"), "health": r["observation"].get("health")})
    print(f"    rest ({ask[0]}): {round(r.get('rested_ms', 0) / 1000)} s, {r.get('reason')}", flush=True)
    return r["observation"]

# Set by SIGTERM (the experiment runner's time limit): the run stops after the program that is running,
# and still writes its summary.
_stop = {"requested": False}


def _request_stop(signum, frame):
    _stop["requested"] = True


def parse_task(text: str) -> tuple[str, int]:
    parts = text.replace("obtain", "").split()
    if len(parts) == 2 and parts[0].isdigit():
        return parts[1], int(parts[0])
    if len(parts) == 1:
        return parts[0], 1
    raise SystemExit(f"--task must look like '1 wooden_pickaxe', got {text!r}")


def run(args) -> dict:
    cfg = load_config(args.config)
    seed = args.seed if args.seed is not None else cfg.world_seeds[0]
    budget = args.budget or cfg.attempt_budget or 40
    run_id = args.run_id or f"{time.strftime('%Y%m%d-%H%M%S')}_{cfg.name}_seed{seed}"
    log = RunLogger(run_id)
    llm = LLMClient(cfg.llm_url, cfg.model, log_path=log.llm_path, temperature=cfg.temperature,
                    num_ctx=cfg.num_ctx, seed=seed)
    bridge = Bridge(cfg.bridge_url, cfg.program_timeout_seconds)
    data = game_data(cfg.minecraft_version)
    library = SkillLibrary(enabled=cfg.use_skill_library)
    planner = make_planner(cfg.planner, llm, data)
    coder = Coder(llm, bridge, data, library, log,
                  max_attempts=cfg.max_retries_per_task if cfg.use_self_correction else 1,
                  program_seconds=cfg.program_seconds, max_program_seconds=cfg.program_timeout_seconds,
                  body=cfg.use_body)
    curriculum = Curriculum(llm, data, use_llm=cfg.use_curriculum, seed=seed, survival=cfg.use_body)

    health = bridge.health()
    if not health.get("connected"):
        raise BridgeError("bot is not connected to the server (start ./scripts/start_bot.sh)")
    bridge.set_body(cfg.use_body)  # always sent, so a bot left over from another run can't keep the wrong setting
    log.write_json("run.json", {
        "run_id": run_id, "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "seed": seed, "budget": budget,
        "model": cfg.model, "planner": cfg.planner, "use_curriculum": cfg.use_curriculum,
        "use_skill_library": cfg.use_skill_library, "use_self_correction": cfg.use_self_correction,
        "use_body": cfg.use_body,
        "max_attempts_per_step": coder.max_attempts, "reset_world": cfg.reset_world,
        "program_seconds": cfg.program_seconds,
        "llm_options": llm.options, "config": cfg.raw, "single_task": args.task,
    })
    print(f"Run {run_id}: model={cfg.model} planner={cfg.planner} body={'on' if cfg.use_body else 'off'} "
          f"budget={budget} -> {log.dir}")

    used = 0
    budget_left = lambda: 0 if _stop["requested"] else budget - used
    tasks_done, task_rows, stop_reason = 0, [], "budget used up"
    obs = bridge.observe()
    single = parse_task(args.task) if args.task else None

    while budget_left() > 0:
        if args.max_tasks and len(task_rows) >= args.max_tasks:
            stop_reason = "max tasks reached"
            break
        if single:
            if task_rows:
                stop_reason = "single task finished"
                break
            item, count, why = *single, {"source": "cli"}
        else:
            picked = curriculum.next_task(obs)
            if picked is None:
                stop_reason = "no tasks left"
                break
            item, count, why = picked
        task = f"obtain {count} {item}"
        print(f"\n== Task {len(task_rows) + 1}: {task} ({why.get('source')}{': ' + why['reason'] if why.get('reason') else ''})")
        row = {"n": len(task_rows) + 1, "task": task, "item": item, "count": count, "chosen_by": why,
               "start_inventory": obs.get("inventory", {}), "t_start": time.time()}
        try:
            steps, plan_info = planner.plan(item, count, obs)
            steps = split_long_steps(steps)
        except PlanError as e:
            steps, plan_info = [], {"error": str(e)}
        row |= {"plan": [s.to_dict() for s in steps], "plan_info": plan_info}
        print("   plan: " + (" | ".join(("*" if s.origin == "repair" else "") + s.text() for s in steps) or f"FAILED ({plan_info.get('error')})"))

        success, failed_step, died, attempts = bool(steps), None, False, 0
        done: list[str] = []
        replans = []
        rests: list[dict] = []
        wood = local_wood(obs.get("inventory", {}), obs.get("nearby_blocks", {}))
        queue = list(steps)
        # A food task is about not being hungry: any food will do (the body may have hunted a pig and eaten it).
        food_task = why.get("kind") == "food"
        while queue:
            if verify_task(item, count, obs)[0] or (food_task and not needs_food(obs)):
                break  # goal reached early (e.g. leftovers)
            step = queue.pop(0)
            rest = list(queue)

            def rest_can_run(o, rest=rest):
                if not rest:
                    return False  # the last step must really produce the goal
                return check_plan(rest, o.get("inventory", {}), placed_stations(o), data, wood) is None

            print(f"  - {step.text()}")
            if cfg.use_body:
                obs = rest_if_needed(bridge, step, obs, rests)
            outcome = coder.solve(step, task, obs, done, budget_left, rest_can_run)
            used += outcome.attempts
            attempts += outcome.attempts
            obs = outcome.observation
            if outcome.success:
                done.append(step.text())
                name = library.add(step, outcome.code, task)
                if name:
                    print(f"    saved skill {name}")
                continue
            failed_step, died = step.text(), outcome.died
            # Like a player: if something changed (a tool broke, items were used up), make a new plan
            # from the current state and keep going. Not after a death (that fails the task).
            if died or len(replans) >= MAX_REPLANS or budget_left() <= 0:
                success = False
                break
            try:
                new_steps, new_info = planner.plan(item, count, obs)
                new_steps = split_long_steps(new_steps)
            except PlanError as e:
                success = False
                replans.append({"after": step.text(), "error": str(e)})
                break
            replans.append({"after": step.text(), "plan": [s.to_dict() for s in new_steps], "plan_info": new_info})
            print("   replan: " + " | ".join(("*" if s.origin == "repair" else "") + s.text() for s in new_steps))
            if [s.to_dict() for s in new_steps] == [s.to_dict() for s in [step] + rest]:
                success = False  # nothing new to try
                break
            queue = list(new_steps)
            failed_step = None
        row["replans"] = replans
        row["rests"] = rests
        row["cut_off"] = _stop["requested"]  # stopped by the time limit, not a real failure
        ok, reason = verify_task(item, count, obs)
        if not ok and food_task and not needs_food(obs):
            ok, reason = True, f"no longer hungry (food {obs.get('food')}/20), though {reason}"
        success = ok  # the inventory decides, not the steps
        curriculum.record(item, count, success)
        tasks_done += success
        row |= {"success": success, "verify": reason, "failed_step": failed_step, "died": died,
                "attempts": attempts, "end_inventory": obs.get("inventory", {}),
                "seconds": round(time.time() - row.pop("t_start"), 1)}
        log.task(row)
        task_rows.append(row)
        print(f"   => {'SUCCESS' if success else 'FAILED'}: {reason} ({attempts} attempts, {row['seconds']}s, budget left {budget_left()})")

    summary = {
        "run_id": run_id, "stop_reason": stop_reason, "tasks": len(task_rows), "tasks_succeeded": tasks_done,
        "attempts_used": used, "budget": budget, "final_inventory": obs.get("inventory", {}),
        "unique_items": sorted(obs.get("inventory", {})), "skills": sorted(library.names()),
        "llm": llm.stats(), "finished": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if _stop["requested"]:
        summary["stop_reason"] = "stopped by request (time limit)"
    log.write_json("summary.json", summary)
    print(f"\nDone: {tasks_done}/{len(task_rows)} tasks, {used}/{budget} attempts, "
          f"LLM {llm.stats()['calls']} calls / {llm.stats()['seconds']}s. Logs: {log.dir}")
    return summary


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="CraftMind agent")
    p.add_argument("--config", help="experiment config, e.g. configs/experiments/full.yaml (default: dev settings)")
    p.add_argument("--seed", type=int, help="world seed being played (for logging and LLM sampling)")
    p.add_argument("--budget", type=int, help="attempt budget (default: attempt_budget from the config, else 40)")
    p.add_argument("--task", help="run one task instead of the curriculum, e.g. '1 wooden_pickaxe'")
    p.add_argument("--max-tasks", type=int, help="stop after this many tasks")
    p.add_argument("--run-id", help="name of the log folder (default: <time>_<config>_seed<seed>)")
    args = p.parse_args(argv)
    signal.signal(signal.SIGTERM, _request_stop)
    try:
        run(args)
    except (BridgeError, LLMError) as e:
        print(f"\nStopped: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
