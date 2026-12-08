"""How the skill library is used: what is saved, what is retrieved, and whether it changes the code or the outcome.

Usage: python -m eval.skill_usage [eval/results/<experiment> ...] [--out eval/results/analysis/skill_usage.md]

Reads, for every run of the given experiments, logs/<run_id>/{attempts.jsonl, llm.jsonl, skills/*.js}.
Each code-generation LLM call is matched to the attempt it produced (reruns of interrupted code have
no LLM call). A step "has an exact skill" when the prompt showed the skill saved for the same step type
(skill_name(step), e.g. mineIronOre); "repeat step" means that step type already succeeded earlier in the
run, so with the library on an exact skill would exist. That gives a counterfactual for no_skill_library.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

from agent.llm.client import extract_code
from agent.skills.library import skill_name

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ["20261203-184859_full", "20261207-150926_full", "20261206-091055_baseline", "20261207-223126_baseline",
           "20261206-112224_no_curriculum", "20261208-004925_no_curriculum",
           "20261206-141450_no_self_correction", "20261208-122706_no_self_correction",
           "20261206-165654_no_skill_library", "20261208-062517_no_skill_library",
           "20261206-194726_ext_no_body", "20261208-085056_ext_no_body",
           "20261206-224606_ext_no_planner", "20261208-103501_ext_no_planner", "20261207-174941_ext_no_body_20s"]
PRIMITIVE_CALL = re.compile(r"await\s+([A-Za-z_]\w*)\s*\(")
SKILL_HEADER = re.compile(r"^// (\w+): ", re.M)


def norm(code: str) -> str:
    """Code without blank lines, comments and log() lines, whitespace collapsed: for 'same code' checks."""
    keep = []
    for line in code.splitlines():
        s = line.strip()
        if not s or s.startswith("//") or s.startswith("log("):
            continue
        keep.append(re.sub(r"\s+", " ", s))
    return "\n".join(keep)


def skill_code(js: str) -> str:
    m = re.search(r"\{\n(.*)\n\}\s*$", js, re.S)
    return m.group(1) if m else js


def load_run(run_id: str) -> dict | None:
    d = ROOT / "logs" / run_id
    if not (d / "attempts.jsonl").exists():
        return None
    attempts = [json.loads(l) for l in open(d / "attempts.jsonl")]
    calls = [json.loads(l) for l in open(d / "llm.jsonl")]
    calls = [c for c in calls if c["purpose"].startswith("code")]
    skills = {p.stem: norm(skill_code(p.read_text())) for p in sorted((d / "skills").glob("*.js"))} \
        if (d / "skills").exists() else {}
    # match each attempt to the code call that produced it, in order; unmatched attempts are reruns
    ci = 0
    for a in attempts:
        a["prompt"] = None
        if ci < len(calls):
            c = calls[ci]
            user = c["messages"][1]["content"] if len(c["messages"]) > 1 else ""
            if f"Your task now: {a['step_text']}" in user and extract_code(c["response"]).strip() == a["code"].strip():
                a["prompt"] = user
                ci += 1
    return {"run_id": run_id, "attempts": attempts, "skills": skills, "unmatched_calls": len(calls) - ci}


def analyze_run(run: dict) -> dict:
    out = defaultdict(int)
    out["skills_saved"] = len(run["skills"])
    sizes = [len(c.splitlines()) for c in run["skills"].values()]
    out["skill_lines"] = sizes
    out["skills_one_call"] = sum(1 for c in run["skills"].values() if len(PRIMITIVE_CALL.findall(c)) <= 1)
    succeeded_before: dict[str, str] = {}  # step type -> normalized code of its last success
    seen_step = set()  # (task, step_text, step index) already counted for first-attempt stats
    for a in run["attempts"]:
        st = a["step"]
        name = skill_name(SimpleNamespace(action=st["action"], item=st["item"], source=st.get("source")))
        code = norm(a["code"])
        repeat = name in succeeded_before
        first = a["attempt"] == 1
        if a["prompt"] is not None:
            out["code_prompts"] += 1
            shown = SKILL_HEADER.findall(a["prompt"].split("Current state:")[0])
            exact = name in shown
            out["prompts_with_skill"] += bool(shown)
            out["prompts_with_exact"] += exact
            calls = set(PRIMITIVE_CALL.findall(a["code"]))
            out["calls_a_skill"] += bool(calls & set(shown))
            if exact:
                out["exact_code_same_as_skill"] += code == run["skills"].get(name, None) or \
                    code == succeeded_before.get(name)
            if repeat:
                out["repeat_prompts"] += 1
                out["repeat_same_as_last_success"] += code == succeeded_before[name]
        if first and a["prompt"] is not None:
            key = "rep" if repeat else "new"
            out[f"first_{key}"] += 1
            out[f"first_{key}_ok"] += bool(a.get("success"))
            if repeat:
                same = "same" if code == succeeded_before[name] else "diff"
                out[f"first_rep_{same}"] += 1
                out[f"first_rep_{same}_ok"] += bool(a.get("success"))
        if a.get("success"):
            succeeded_before[name] = code
    return out


def pct(a, b):
    return f"{100 * a / b:.0f}%" if b else "–"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("experiments", nargs="*")
    ap.add_argument("--out", default=str(ROOT / "eval/results/analysis/skill_usage.md"))
    args = ap.parse_args()
    exps = [Path(e) for e in args.experiments] or [ROOT / "eval/results" / e for e in DEFAULT]
    per_config: dict[str, list[dict]] = defaultdict(list)
    missing = []
    for e in exps:
        for line in open(e / "runs.jsonl"):
            r = json.loads(line)
            run = load_run(r["run_id"])
            if run is None:
                missing.append(r["run_id"])
                continue
            res = analyze_run(run)
            res["unmatched"] = run["unmatched_calls"]
            per_config[e.name.split("_", 1)[1]].append(res)

    def tot(rs, k):
        return sum(r[k] for r in rs)

    L = ["# Skill library usage", "", "Generated by `python -m eval.skill_usage`. Totals over each config's runs.", "",
         "## What is saved", "",
         "| Config | Runs | Skills saved per run | Lines per skill (mean) | Skills that are one primitive call |",
         "|---|---|---|---|---|"]
    for c, rs in per_config.items():
        lines = [x for r in rs for x in r["skill_lines"]]
        L.append(f"| {c} | {len(rs)} | {statistics.mean(r['skills_saved'] for r in rs):.1f} | "
                 f"{statistics.mean(lines) if lines else 0:.1f} | {pct(tot(rs, 'skills_one_call'), tot(rs, 'skills_saved'))} |")
    L += ["", "## What is retrieved and used", "",
          "| Config | Code prompts | With any skill | With the exact skill | Code calls a shown skill | "
          "Exact skill shown: code same as before |",
          "|---|---|---|---|---|---|"]
    for c, rs in per_config.items():
        n = tot(rs, "code_prompts")
        L.append(f"| {c} | {n} | {pct(tot(rs, 'prompts_with_skill'), n)} | {pct(tot(rs, 'prompts_with_exact'), n)} | "
                 f"{pct(tot(rs, 'calls_a_skill'), tot(rs, 'prompts_with_skill'))} | "
                 f"{pct(tot(rs, 'exact_code_same_as_skill'), tot(rs, 'prompts_with_exact'))} |")
    L += ["", "## Does it change the outcome?", "",
          "A **repeat step** is a step type that already succeeded earlier in the run (with the library on, its skill "
          "is in the prompt). **Same code as last success**: the program is the same (ignoring log lines and "
          "comments) as the last program that solved that step type.", "",
          "| Config | First attempts, new steps: success | First attempts, repeat steps: success | "
          "Repeat steps: same code as last success |",
          "|---|---|---|---|"]
    for c, rs in per_config.items():
        L.append(f"| {c} | {pct(tot(rs, 'first_new_ok'), tot(rs, 'first_new'))} ({tot(rs, 'first_new')}) | "
                 f"{pct(tot(rs, 'first_rep_ok'), tot(rs, 'first_rep'))} ({tot(rs, 'first_rep')}) | "
                 f"{pct(tot(rs, 'repeat_same_as_last_success'), tot(rs, 'repeat_prompts'))} ({tot(rs, 'repeat_prompts')}) |")
    L += ["", "## First attempts on repeat steps: reused code vs new code", "",
          "Without the library the model often writes the same program again on its own, since most programs are "
          "one primitive call.", "",
          "| Config | Same code as last success | its success | Different code | its success |",
          "|---|---|---|---|---|"]
    for c, rs in per_config.items():
        n = tot(rs, "first_rep")
        L.append(f"| {c} | {pct(tot(rs, 'first_rep_same'), n)} ({tot(rs, 'first_rep_same')}) | "
                 f"{pct(tot(rs, 'first_rep_same_ok'), tot(rs, 'first_rep_same'))} | "
                 f"{pct(tot(rs, 'first_rep_diff'), n)} ({tot(rs, 'first_rep_diff')}) | "
                 f"{pct(tot(rs, 'first_rep_diff_ok'), tot(rs, 'first_rep_diff'))} |")
    unmatched = sum(r["unmatched"] for rs in per_config.values() for r in rs)
    L += ["", f"Unmatched code calls (should be 0): {unmatched}."]
    if missing:
        L.append(f"Runs without logs: {', '.join(missing)}.")
    Path(args.out).write_text("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
