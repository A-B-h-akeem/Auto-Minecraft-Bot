"""Metrics and analysis on small synthetic run folders (the same files agent/logger.py writes)."""

import json

from eval import analyze
from eval.metrics import run_metrics


def make_run(root, run_id, config, seed, inventories, tasks, rerun_at=None):
    d = root / run_id
    (d / "attempts").mkdir(parents=True)
    (d / "run.json").write_text(json.dumps({"run_id": run_id, "seed": seed, "budget": 10, "model": "m",
                                            "config": {"experiment": {"name": config}}}))
    rows = []
    for n, inv in enumerate(inventories, 1):
        reason = "(rerun after interruption) x" if n == rerun_at else "ok"
        error = {"type": "Interrupted"} if rerun_at and n == rerun_at - 1 else None
        rows.append({"n": n, "executed": True, "reason": reason, "error": error})
        (d / "attempts" / f"{n:04d}.json").write_text(json.dumps({"result": {"observation": {"inventory": inv}}}))
    (d / "attempts.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    (d / "tasks.jsonl").write_text("\n".join(json.dumps(t) for t in tasks) + "\n")
    (d / "summary.json").write_text(json.dumps({"final_inventory": inventories[-1], "skills": ["a"],
                                                "llm": {"calls": 3}, "stop_reason": "budget used up"}))
    return d


def test_curve_milestones_and_reruns(tmp_path):
    inv = [{"oak_log": 2}, {"oak_log": 1, "crafting_table": 1}, {"crafting_table": 1, "wooden_pickaxe": 1},
           {"crafting_table": 1, "wooden_pickaxe": 1, "cobblestone": 3}]
    tasks = [{"task": "obtain 1 wooden_pickaxe", "success": True, "start_inventory": {}},
             {"task": "obtain 8 cobblestone", "success": False, "cut_off": True}]
    m = run_metrics(make_run(tmp_path, "r1", "full", 1, inv, tasks, rerun_at=4))
    assert m["attempts_used"] == 3  # the 4th program was a rerun, not an attempt
    assert m["reruns"] == 1 and m["interrupted"] == 1
    assert m["curve"] == [1, 2, 4]  # the rerun's cobblestone counts toward attempt 3
    assert m["milestones"]["crafting_table"] == 2 and m["milestones"]["wooden_pickaxe"] == 3
    assert m["best_tool"] == "wooden_pickaxe"
    assert m["tasks_tried"] == 1 and m["tasks_cut_off"] == 1 and m["success_rate"] == 1.0


def test_analysis_groups_by_config_and_writes_outputs(tmp_path):
    runs = []
    for seed, n in ((1, 2), (2, 4)):
        inv = [{f"item{i}": 1 for i in range(k + 1)} for k in range(n)]
        runs.append(run_metrics(make_run(tmp_path, f"full_{seed}", "full", seed, inv,
                                         [{"task": "t", "success": True, "start_inventory": {}}])))
    runs.append(run_metrics(make_run(tmp_path, "base_1", "baseline", 1, [{"a": 1}],
                                     [{"task": "t", "success": False, "start_inventory": {}}])))
    groups = analyze.by_config(runs)
    assert list(groups) == ["full", "baseline"]  # fixed config order, not by results
    agg = analyze.aggregate(groups)
    assert agg["full"]["unique_items"] == {"mean": 3, "min": 2, "max": 4, "n": 2}
    assert agg["baseline"]["success_rate"]["mean"] == 0
    out = tmp_path / "out"
    out.mkdir()
    analyze.write_csvs(runs, agg, out)
    analyze.write_markdown(runs, agg, out, ["test"])
    made = analyze.charts(groups, agg, out)
    assert set(made) == {"unique_items.png", "final_items.png", "success_rate.png"}
    assert "| full | 2 | 3 (2–4) |" in (out / "summary.md").read_text()


def test_colors_follow_the_config_not_the_rank():
    assert analyze.color_for("full", []) == analyze.PALETTE[0]
    assert analyze.color_for("no_skill_library", []) == analyze.PALETTE[3]
    assert analyze.num(10, 0) == "10" and analyze.num(2.5) == "2.5" and analyze.num(4.0) == "4"


def test_death_after_an_interruption_is_counted(tmp_path):
    d = make_run(tmp_path, "r", "full", 1, [{"dirt": 1}, {}], [{"task": "t", "success": False, "start_inventory": {}}])
    detail = d / "attempts" / "0002.json"
    detail.write_text(json.dumps({"result": {"error": {"type": "Interrupted"}, "observation": {"inventory": {}},
                                             "events": [{"type": "interrupt", "text": "health is 6/20"},
                                                        {"type": "death", "text": "Bot died"}]}}))
    rows = [json.loads(line) for line in (d / "attempts.jsonl").read_text().splitlines()]
    rows[1]["error"] = {"type": "Interrupted"}
    (d / "attempts.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    assert run_metrics(d)["deaths"] == 1
