"""Owner: C

Aggregates runs across seeds, per config, and makes the tables and charts for the report.

  python -m eval.analyze eval/results/<exp1> eval/results/<exp2> ...   # experiments from the runner
  python -m eval.analyze --all                                          # every experiment in eval/results/
  python -m eval.analyze --runs logs/<run_a> logs/<run_b>                # any run folders
  options: --out eval/results/analysis   --include-tests (keep experiments named test-* and superseded-*)

Writes to --out (default eval/results/analysis/):
  runs.csv          one row per run (every metric in eval/metrics.py)
  configs.csv       one row per config: mean, min and max across its seeds
  summary.md        the same as Markdown tables, plus milestones and notes, ready for the report
  unique_items.png  unique items vs attempts, one line per config (mean across seeds, min-max band)
  final_items.png   unique items at the end of the budget, per config
  success_rate.png  task success rate, per config
Charts follow the dataviz rules: one fixed color per config (never by rank), 2px lines, direct labels,
recessive grid, one y-axis; every chart has its numbers in summary.md / configs.csv (the table view).
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path

from eval.metrics import MILESTONES, run_metrics

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "eval" / "results"

# Fixed color per config, in the order of the validated categorical palette (light mode;
# validated with the dataviz skill's validate_palette.js: all hard checks pass). Color follows the
# config, so a chart with fewer configs never repaints the others.
CONFIG_ORDER = ["full", "baseline", "no_curriculum", "no_skill_library", "no_self_correction", "ext_no_body", "ext_no_planner"]
PALETTE = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
INK = {"primary": "#0b0b0b", "secondary": "#52514e", "muted": "#898781", "grid": "#e1e0d9",
       "axis": "#c3c2b7", "surface": "#fcfcfb"}
SINGLE = "#2a78d6"  # bars that compare configs: one hue, the config named on the axis


def color_for(config: str, extra: list[str]) -> str:
    if config in CONFIG_ORDER:
        return PALETTE[CONFIG_ORDER.index(config)]
    return PALETTE[(len(CONFIG_ORDER) + extra.index(config)) % len(PALETTE)]


# ---- collecting runs ---------------------------------------------------------------

def runs_from_experiment(exp_dir: Path) -> list[Path]:
    rows = [json.loads(line) for line in (exp_dir / "runs.jsonl").read_text().splitlines() if line.strip()]
    out = []
    for r in rows:
        d = ROOT / "logs" / r["run_id"]
        if (d / "run.json").exists():
            out.append(d)
        else:
            print(f"skipping {r['run_id']}: no log folder ({r.get('error', 'run did not start')})", file=sys.stderr)
    return out


def collect(args) -> list[dict]:
    dirs: list[Path] = []
    if args.runs:
        dirs = [Path(p) for p in args.runs]
    else:
        exps = [Path(p) for p in args.experiments]
        if args.all:
            exps = sorted(p for p in RESULTS.iterdir() if (p / "runs.jsonl").exists()
                          and (args.include_tests or not p.name.startswith(("test-", "superseded-"))))
        for e in exps:
            dirs += runs_from_experiment(e)
    return [run_metrics(d) for d in dirs]


# ---- aggregation ------------------------------------------------------------------

def stats(values: list) -> dict:
    v = [x for x in values if x is not None]
    if not v:
        return {"mean": None, "min": None, "max": None, "n": 0}
    return {"mean": round(statistics.mean(v), 2), "min": min(v), "max": max(v), "n": len(v)}


def mean_curve(curves: list[list[int]], length: int) -> tuple[list[float], list[int], list[int]]:
    """Mean/min/max unique items at each attempt. A run that stopped early keeps its last value."""
    padded = [(c + [c[-1]] * (length - len(c)))[:length] if c else [0] * length for c in curves]
    cols = list(zip(*padded))
    return [statistics.mean(c) for c in cols], [min(c) for c in cols], [max(c) for c in cols]


METRICS = ["unique_items", "tasks_succeeded", "tasks_tried", "success_rate", "attempts_used", "deaths",
           "interrupted", "timeouts", "rejected", "reruns", "skills", "rests", "rest_minutes", "llm_calls", "prompt_tokens",
           "completion_tokens", "llm_seconds", "task_minutes"]


def by_config(runs: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for r in runs:
        groups.setdefault(r["config"], []).append(r)
    known = [c for c in CONFIG_ORDER if c in groups]
    return {c: groups[c] for c in known + sorted(set(groups) - set(known))}


def aggregate(groups: dict[str, list[dict]]) -> dict[str, dict]:
    out = {}
    for config, runs in groups.items():
        row = {"runs": len(runs), "seeds": sorted(r["seed"] for r in runs),
               "budgets": sorted({r["budget"] for r in runs})}
        for m in METRICS:
            row[m] = stats([r[m] for r in runs])
        row["milestones"] = {m: stats([r["milestones"][m] for r in runs]) | {
            "reached": sum(r["milestones"][m] is not None for r in runs)} for m in MILESTONES}
        out[config] = row
    return out


# ---- outputs ------------------------------------------------------------------------

def write_csvs(runs: list[dict], agg: dict, out: Path) -> None:
    cols = ["config", "seed", "run_id", "budget", "model", *METRICS, "best_tool", "stop_reason"] + \
        [f"first_{m}" for m in MILESTONES]
    with open(out / "runs.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in runs:
            w.writerow([r.get(c) for c in cols[:-len(MILESTONES)]] + [r["milestones"][m] for m in MILESTONES])
    with open(out / "configs.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["config", "runs", "seeds"] + [f"{m}_{s}" for m in METRICS for s in ("mean", "min", "max")])
        for config, a in agg.items():
            w.writerow([config, a["runs"], " ".join(map(str, a["seeds"]))] +
                       [a[m][s] for m in METRICS for s in ("mean", "min", "max")])


def num(x: float, digits: int = 1) -> str:
    """1 decimal at most, no trailing zeros: 4 -> '4', 2.50 -> '2.5', 10 -> '10'."""
    text = f"{x:.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def fmt(s: dict, digits: int = 1, pct: bool = False) -> str:
    if s["mean"] is None:
        return "–"
    f = (lambda x: f"{x * 100:.0f}%") if pct else (lambda x: num(x, digits))
    if s["n"] == 1 or s["min"] == s["max"]:
        return f(s["mean"])
    return f"{f(s['mean'])} ({f(s['min'])}–{f(s['max'])})"


def write_markdown(runs: list[dict], agg: dict, out: Path, sources: list[str]) -> None:
    lines = ["# Results", "", "Generated by `python -m eval.analyze`. Values are **mean (min–max) across seeds**.", ""]
    budgets = sorted({b for a in agg.values() for b in a["budgets"]})
    if len(budgets) > 1:
        lines += [f"> **Warning:** runs have different attempt budgets ({budgets}). Compare with care.", ""]
    timed = [r["run_id"] for r in runs if "time limit" in str(r["stop_reason"])]
    if timed:
        lines += [f"> **Warning:** {len(timed)} of {len(runs)} runs were stopped by the **time limit**, not the attempt budget. "
                  "Configs then get different numbers of attempts, so the comparison is unfair. Raise `--max-minutes` "
                  "so the budget runs out first.", ""]
    lines += ["## Main results", "",
              "| Config | Runs | Unique items | Tasks succeeded | Success rate | Attempts used | Deaths | LLM calls | Minutes |",
              "|---|---|---|---|---|---|---|---|---|"]
    for c, a in agg.items():
        lines.append(f"| {c} | {a['runs']} | {fmt(a['unique_items'])} | {fmt(a['tasks_succeeded'])} | "
                     f"{fmt(a['success_rate'], pct=True)} | {fmt(a['attempts_used'])} | {fmt(a['deaths'])} | "
                     f"{fmt(a['llm_calls'])} | {fmt(a['task_minutes'])} |")
    lines += ["", "## Tech tree: attempt at which each item was first held", "",
              "Mean (min–max) over the runs that reached it; **reached** = runs that got there out of all runs.", "",
              "| Config | " + " | ".join(MILESTONES) + " |", "|---|" + "---|" * len(MILESTONES)]
    for c, a in agg.items():
        cells = []
        for m in MILESTONES:
            s = a["milestones"][m]
            cells.append(f"{fmt(s, 0)} ({s['reached']}/{a['runs']})" if s["reached"] else f"– (0/{a['runs']})")
        lines.append(f"| {c} | " + " | ".join(cells) + " |")
    lines += ["", "## Where the attempts went", "",
              "| Config | Programs run | Rejected by checks | Timeouts | Interrupted by the body | Reruns (no LLM) | Rests (minutes) | Skills saved |",
              "|---|---|---|---|---|---|---|---|"]
    for c, a in agg.items():
        lines.append(f"| {c} | {fmt(a['attempts_used'])} | {fmt(a['rejected'])} | {fmt(a['timeouts'])} | "
                     f"{fmt(a['interrupted'])} | {fmt(a['reruns'])} | {fmt(a['rests'])} ({fmt(a['rest_minutes'])}) | {fmt(a['skills'])} |")
    lines += ["", "## Every run", "",
              "| Config | Seed | Unique items | Best tool | Tasks | Attempts | Stop reason | Run |", "|---|---|---|---|---|---|---|---|"]
    for r in sorted(runs, key=lambda r: (list(agg).index(r["config"]), r["seed"])):
        lines.append(f"| {r['config']} | {r['seed']} | {r['unique_items']} | {r['best_tool'] or '–'} | "
                     f"{r['tasks_succeeded']}/{r['tasks_tried']}{' (+' + str(r['tasks_cut_off']) + ' cut off)' if r['tasks_cut_off'] else ''} | "
                     f"{r['attempts_used']}/{r['budget']} | {r['stop_reason']} | `{r['run_id']}` |")
    lines += ["", "## Notes", "",
              "- An **attempt** is one LLM-generated program (the unit of the budget). Reruns of interrupted code are not attempts.",
              "- **Unique items** counts every item the bot held at any point, including blocks it mined (dirt, granite...).",
              "- A task stopped by the run's time limit is **cut off**: counted neither as a success nor a failure.",
              "- In the unique-items chart, a run that ended before the budget keeps its last value to the end.",
              "", "Sources: " + ", ".join(f"`{s}`" for s in sources), ""]
    (out / "summary.md").write_text("\n".join(lines))


def style(ax, plt) -> None:
    ax.set_facecolor(INK["surface"])
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(INK["axis"])
    ax.tick_params(colors=INK["muted"], labelsize=9, length=0)
    ax.grid(axis="y", color=INK["grid"], linewidth=0.8)
    ax.set_axisbelow(True)


def charts(groups: dict[str, list[dict]], agg: dict, out: Path) -> list[str]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": "sans-serif", "font.size": 10, "text.color": INK["primary"],
                         "axes.labelcolor": INK["secondary"], "figure.facecolor": INK["surface"]})
    extra = [c for c in groups if c not in CONFIG_ORDER]
    made = []

    # 1. Unique items vs attempts.
    fig, ax = plt.subplots(figsize=(8, 4.6), dpi=150)
    style(ax, plt)
    # The x-axis ends at the most attempts any run used; each config's line at its own longest run.
    length = max(max(len(r["curve"]) for r in runs) for runs in groups.values()) or 1
    ends = []
    for config, runs in groups.items():
        color = color_for(config, extra)
        n = max(len(r["curve"]) for r in runs) or 1
        mean, lo, hi = mean_curve([r["curve"] for r in runs], n)
        xs = list(range(1, n + 1))
        if len(runs) > 1:
            ax.fill_between(xs, lo, hi, color=color, alpha=0.12, linewidth=0)
        ax.plot(xs, mean, color=color, linewidth=2, solid_capstyle="round", label=f"{config} (n={len(runs)})")
        ends.append([mean[-1], config, color, n])
    # Direct labels at the line ends, nudged apart so they don't collide.
    ends.sort()
    gap = max(1.0, (ax.get_ylim()[1] - ax.get_ylim()[0]) * 0.045)
    for i in range(1, len(ends)):
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + gap)
    for y, config, color, n in ends:
        ax.annotate(config, (n, y), xytext=(6, 0), textcoords="offset points", va="center",
                    fontsize=9, color=INK["secondary"])
    from matplotlib.ticker import MaxNLocator
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax.set_xlim(1, length)
    ax.set_ylim(bottom=0)
    ax.set_xlabel("Attempts (LLM-generated programs)")
    ax.set_ylabel("Unique items held")
    ax.set_title("Unique items over the attempt budget", loc="left", fontsize=12, color=INK["primary"], pad=12)
    if len(groups) >= 2:
        ax.legend(frameon=False, fontsize=9, loc="upper left", labelcolor=INK["secondary"])
    fig.text(0.01, 0.01, "Line: mean across seeds. Band: min–max. A run that ended early keeps its last value.",
             fontsize=8, color=INK["muted"])
    fig.tight_layout(rect=(0, 0.03, 0.93, 1))
    fig.savefig(out / "unique_items.png", facecolor=INK["surface"])
    plt.close(fig)
    made.append("unique_items.png")

    # 2 and 3. One value per config: horizontal bars, one hue, config named on the axis.
    def bars(metric: str, title: str, xlabel: str, filename: str, pct: bool = False) -> None:
        configs = [c for c in groups if agg[c][metric]["mean"] is not None]
        if not configs:
            return
        fig, ax = plt.subplots(figsize=(7, 0.55 * len(configs) + 1.4), dpi=150)
        style(ax, plt)
        ax.grid(axis="y", visible=False)
        ax.grid(axis="x", color=INK["grid"], linewidth=0.8)
        ax.spines["bottom"].set_visible(False)
        ax.spines["left"].set_visible(True)
        ax.spines["left"].set_color(INK["axis"])
        scale = 100 if pct else 1
        ys = list(range(len(configs)))[::-1]
        for y, c in zip(ys, configs):
            s = agg[c][metric]
            ax.barh(y, s["mean"] * scale, height=0.56, color=SINGLE, edgecolor=INK["surface"], linewidth=2)
            if s["n"] > 1 and s["min"] != s["max"]:
                ax.plot([s["min"] * scale, s["max"] * scale], [y, y], color=INK["primary"], linewidth=1.2)
            label = f"{s['mean'] * scale:.0f}%" if pct else num(s["mean"])
            ax.annotate(label, (max(s["mean"], s["max"]) * scale, y), xytext=(6, 0), textcoords="offset points",
                        va="center", fontsize=9, color=INK["secondary"])
        ax.set_yticks(ys, [f"{c} (n={agg[c]['runs']})" for c in configs], color=INK["secondary"])
        ax.set_xlim(0, (112 if pct else max(agg[c][metric]["max"] for c in configs) * 1.18 or 1))
        if pct:
            ax.set_xticks([0, 20, 40, 60, 80, 100])
        ax.set_xlabel(xlabel)
        ax.set_title(title, loc="left", fontsize=12, color=INK["primary"], pad=12)
        fig.text(0.01, 0.01, "Bar: mean across seeds. Line: min–max.", fontsize=8, color=INK["muted"])
        fig.tight_layout(rect=(0, 0.04, 1, 1))
        fig.savefig(out / filename, facecolor=INK["surface"])
        plt.close(fig)
        made.append(filename)

    bars("unique_items", "Unique items at the end of the run", "Unique items held", "final_items.png")
    bars("success_rate", "Task success rate", "Tasks succeeded / tasks tried", "success_rate.png", pct=True)
    return made


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Aggregate runs and make the report's tables and charts.")
    ap.add_argument("experiments", nargs="*", help="eval/results/<experiment> folders")
    ap.add_argument("--all", action="store_true", help="every experiment in eval/results/")
    ap.add_argument("--include-tests", action="store_true", help="with --all, keep experiments named test-*")
    ap.add_argument("--runs", nargs="+", help="log folders (logs/<run_id>) instead of experiments")
    ap.add_argument("--out", default=str(RESULTS / "analysis"), help="output folder")
    args = ap.parse_args(argv)
    if not (args.experiments or args.all or args.runs):
        ap.error("give experiment folders, --all, or --runs")
    runs = collect(args)
    if not runs:
        print("no runs found", file=sys.stderr)
        return 1
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    groups = by_config(runs)
    agg = aggregate(groups)
    write_csvs(runs, agg, out)
    sources = args.runs or ([str(p) for p in args.experiments] if not args.all else ["--all"])
    write_markdown(runs, agg, out, sources)
    made = charts(groups, agg, out)
    print(f"{len(runs)} run(s), {len(groups)} config(s) -> {out}: runs.csv, configs.csv, summary.md, " + ", ".join(made))
    return 0


if __name__ == "__main__":
    sys.exit(main())
