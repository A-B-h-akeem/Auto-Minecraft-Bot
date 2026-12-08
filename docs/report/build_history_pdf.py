"""Builds docs/report/project_history.pdf: how CraftMind started, what changed, and how the results moved.

Needs reportlab and matplotlib, which are NOT in the project's .venv (they aren't needed by the agent):
  python3 -m venv /tmp/pdfenv && /tmp/pdfenv/bin/pip install reportlab matplotlib
  /tmp/pdfenv/bin/python docs/report/build_history_pdf.py
Numbers come from eval/results/*/ (via configs.csv files made by `python -m eval.analyze`) and CHANGELOG.md.
"""
from __future__ import annotations

import csv
import subprocess
import sys
import tempfile
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "report" / "project_history.pdf"
# Same inks and single hue as eval/analyze.py (validated palette, dataviz skill)
INK = {"primary": "#0b0b0b", "secondary": "#52514e", "muted": "#898781", "grid": "#e1e0d9",
       "axis": "#c3c2b7", "surface": "#fcfcfb"}
SINGLE = "#2a78d6"

# The five versions of the `full` config, oldest first (CHANGELOG §18, §19, §21, §24, §29)
VERSIONS = [
    ("superseded-20261123-194343_full", "23 Nov\nfirst run", "§18"),
    ("20261130-114948_full", "30 Nov\nsurvival fixes", "§19"),
    ("20261130-163602_full", "30 Nov\nattempt sinks", "§21"),
    ("20261202-203428_full", "2 Dec\nextensions A+B", "§24"),
    ("20261203-184859_full", "3 Dec\nofficial", "§29"),
]
ABLATIONS = ["full", "baseline", "no_curriculum", "no_self_correction", "no_skill_library", "ext_no_body",
             "ext_no_planner"]
ABLATIONS_5 = ABLATIONS[:6] + ["ext_no_body_20s", "ext_no_planner"]
# 3-seed ablations (CHANGELOG §30) and the final 5-seed set (§35): each config's 3-seed folder plus its 2-seed folder
EXPS_3 = ["20261203-184859_full", "20261206-091055_baseline", "20261206-112224_no_curriculum",
          "20261206-141450_no_self_correction", "20261206-165654_no_skill_library",
          "20261206-194726_ext_no_body", "20261206-224606_ext_no_planner"]
EXPS_5 = EXPS_3 + ["20261207-150926_full", "20261207-223126_baseline", "20261208-004925_no_curriculum",
                   "20261208-122706_no_self_correction", "20261208-062517_no_skill_library",
                   "20261208-085056_ext_no_body", "20261208-103501_ext_no_planner", "20261207-174941_ext_no_body_20s"]


def analyze(exps: list[str], out: Path) -> dict[str, dict]:
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run([str(ROOT / ".venv/bin/python"), "-m", "eval.analyze", *[str(ROOT / "eval/results" / e) for e in exps],
                    "--out", str(out)], cwd=ROOT, check=True, capture_output=True)
    return {r["config"]: r for r in csv.DictReader(open(out / "configs.csv"))}


def style_axes(ax, title):
    ax.set_facecolor("white")
    ax.set_title(title, loc="left", fontsize=10, color=INK["primary"], pad=8)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(INK["axis"])
    ax.tick_params(colors=INK["secondary"], labelsize=8)
    ax.grid(axis="y", color=INK["grid"], linewidth=0.8)
    ax.set_axisbelow(True)


def progress_chart(rows: list[dict], path: Path) -> None:
    metrics = [("tasks_succeeded", "Tasks succeeded per run", 1, "{:.1f}"),
               ("success_rate", "Task success rate", 100, "{:.0f}%"),
               ("deaths", "Deaths per run", 1, "{:.1f}"),
               ("timeouts", "Timed-out programs per run", 1, "{:.0f}")]
    fig, axes = plt.subplots(2, 2, figsize=(7.2, 5.4), dpi=200)
    x = list(range(len(rows)))
    labels = [v[1] for v in VERSIONS]
    for ax, (m, title, scale, fmt) in zip(axes.flat, metrics):
        mean = [float(r[f"{m}_mean"]) * scale for r in rows]
        lo = [float(r[f"{m}_min"]) * scale for r in rows]
        hi = [float(r[f"{m}_max"]) * scale for r in rows]
        style_axes(ax, title)
        ax.fill_between(x, lo, hi, color=SINGLE, alpha=0.12, linewidth=0)
        ax.plot(x, mean, color=SINGLE, linewidth=2, marker="o", markersize=5,
                markeredgecolor="white", markeredgewidth=1.5)
        for i in (0, len(x) - 1):
            ax.annotate(fmt.format(mean[i]), (x[i], mean[i]), textcoords="offset points", xytext=(0, 8),
                        ha="center", fontsize=8, color=INK["primary"])
        ax.set_xticks(x, labels, fontsize=6.5)
        ax.set_ylim(bottom=0, top=max(hi) * 1.25)
    fig.text(0.01, 0.005, "Line: mean across seeds. Band: min–max. 23 Nov had 2 complete seeds, the others 3.",
             fontsize=7, color=INK["muted"])
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def ablation_chart(rows: dict[str, dict], path: Path, names: list[str], nseeds: int) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 3.2 + 0.25 * (len(names) - 7)), dpi=200, sharey=True)
    names = names[::-1]
    y = list(range(len(names)))
    for ax, (m, title, scale, fmt) in zip(axes, [("tasks_succeeded", "Tasks succeeded per run", 1, "{:.1f}"),
                                                 ("success_rate", "Task success rate", 100, "{:.0f}%")]):
        mean = [float(rows[n][f"{m}_mean"]) * scale for n in names]
        lo = [float(rows[n][f"{m}_min"]) * scale for n in names]
        hi = [float(rows[n][f"{m}_max"]) * scale for n in names]
        style_axes(ax, title)
        ax.grid(axis="y", visible=False)
        ax.grid(axis="x", color=INK["grid"], linewidth=0.8)
        ax.barh(y, mean, height=0.6, color=SINGLE)
        ax.hlines(y, lo, hi, color=INK["secondary"], linewidth=1)
        for yi, v, h in zip(y, mean, hi):
            ax.text(h + max(hi) * 0.03, yi, fmt.format(v), va="center", fontsize=7.5, color=INK["primary"])
        ax.set_xlim(0, max(hi) * 1.2)
        ax.set_yticks(y, names, fontsize=8)
    fig.text(0.01, 0.01, f"Bar: mean of {nseeds} seeds. Line: min–max.", fontsize=7, color=INK["muted"])
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(path, facecolor="white")
    plt.close(fig)


# ---- document -----------------------------------------------------------------------------

ss = getSampleStyleSheet()
H1 = ParagraphStyle("H1", parent=ss["Heading1"], fontSize=17, spaceBefore=4, spaceAfter=8, textColor=colors.HexColor(INK["primary"]))
H2 = ParagraphStyle("H2", parent=ss["Heading2"], fontSize=12.5, spaceBefore=10, spaceAfter=5, textColor=colors.HexColor(INK["primary"]))
BODY = ParagraphStyle("B", parent=ss["BodyText"], fontSize=9.5, leading=13.5, alignment=TA_LEFT, spaceAfter=5)
SMALL = ParagraphStyle("S", parent=BODY, fontSize=8, leading=10.5, textColor=colors.HexColor(INK["secondary"]))
CELL = ParagraphStyle("C", parent=BODY, fontSize=8, leading=10.5, spaceAfter=0)
CELLB = ParagraphStyle("CB", parent=CELL, fontName="Helvetica-Bold")
BUL = ParagraphStyle("BL", parent=BODY, leftIndent=12, bulletIndent=2, spaceAfter=2)


def P(text, style=BODY):
    return Paragraph(text, style)


def bullets(items):
    return [Paragraph(t, BUL, bulletText="•") for t in items]


def table(rows, widths, header=True):
    data = [[P(c, CELLB if (header and i == 0) else CELL) for c in r] for i, r in enumerate(rows)]
    t = Table(data, colWidths=widths, repeatRows=1 if header else 0)
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.HexColor(INK["axis"])),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, colors.HexColor(INK["grid"])),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t


def footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(colors.HexColor(INK["muted"]))
    canvas.drawString(2 * cm, 1.2 * cm, "CraftMind: project history, 18 Nov – 8 Dec 2026")
    canvas.drawRightString(A4[0] - 2 * cm, 1.2 * cm, f"{doc.page}")
    canvas.restoreState()


def build() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="craftmind-history-"))
    vrows_by = {}
    for exp, _, _ in VERSIONS:
        vrows_by[exp] = next(iter(analyze([exp], tmp / exp).values()))
    vrows = [vrows_by[e] for e, _, _ in VERSIONS]
    abl = analyze(EXPS_3, tmp / "ablations")
    abl5 = analyze(EXPS_5, tmp / "ablations5")
    progress_chart(vrows, tmp / "progress.png")
    ablation_chart(abl, tmp / "ablation.png", ABLATIONS, 3)
    ablation_chart(abl5, tmp / "ablation5.png", ABLATIONS_5, 5)
    W = A4[0] - 4 * cm

    s = []
    # ---- title + summary
    s += [Spacer(1, 1.2 * cm), P("CraftMind: how the project developed", ParagraphStyle("T", parent=H1, fontSize=22, leading=26)),
          P("From an empty repository to an agent that makes iron tools from nothing, what each change did to the results, and what each part turned out to be worth. "
            "18 November – 8 December 2026.", ParagraphStyle("Sub", parent=BODY, fontSize=11, leading=15, textColor=colors.HexColor(INK["secondary"]))),
          Spacer(1, 0.4 * cm),
          P("In short", H2),
          P("CraftMind is a Voyager-style Minecraft agent: a language model writes JavaScript programs that control a bot, a curriculum "
            "picks tasks, a self-correction loop repairs failed programs, and a skill library stores the ones that worked. Unlike Voyager, "
            "it runs on a small local model (qwen3:4b-instruct, 4 billion parameters) on one laptop, and the bot sees only what a player could see."),
          P("The project went through seven phases. The first five each ran the agent, read the logs to find where attempts and lives were lost, "
            "fixed the biggest causes, and ran it again. Over the five versions of the full system, tasks completed per run rose from 16.5 to 21.7, "
            "success rate from 64% to 74%, and deaths fell from 2 to 1 per run. The iron pickaxe went from 1 of 2 seeds to 3 of 3."),
          P("Then the parts were measured: 8 configurations × 5 world seeds, 40 runs. The recipe-checked planner matters most, "
            "self-correction doubles the success rate, the curriculum likely helps, and the skill library adds nothing. But with 5 runs each "
            "no difference is statistically significant, and the world itself matters more than any part: two of the five seeds spawn the bot "
            "in a desert, where every configuration struggles to find its first tree."),
          table([["Phase", "Dates", "What happened", "Result"],
                 ["1. Foundations", "18 Nov", "Server, bot, sandbox, agent; model chosen; x-ray found and removed", "First iron pickaxe, after ~12 runs with fixes in between"],
                 ["2. A body, and the first experiment", "23 Nov", "Reactive body; experiment runner and metrics; first full run", "Clean iron pickaxe in 22 attempts; full run showed deaths from never healing"],
                 ["3. Survival and attempt sinks", "30 Nov", "Survival fixes tested live; where 450 attempts went; fixes", "Deaths 9 → 2 across 3 seeds"],
                 ["4. Extensions", "2 Dec", "Extensions A (body) and B (planner) as switchable parts; LLM reply cap", "Iron pickaxe on all 3 seeds for the first time"],
                 ["5. Last round of fixes", "3 Dec", "Station walks, coal depth, gravel, smelting, a pathfinder race", "Official full run: 21.7 tasks, iron pickaxe 24 attempts sooner"],
                 ["6. Ablations", "6–7 Dec", "6 configs × 3 seeds overnight; skill-library analysis", "Planner and self-correction matter most; skill library adds nothing"],
                 ["7. Five seeds", "7–8 Dec", "2 more seeds for every config, a clean body ablation, significance tests", "Same directions, none significant; deserts dominate"]],
                [3.3 * cm, 1.5 * cm, 6.2 * cm, W - 11 * cm]),
          PageBreak()]

    # ---- phase 1
    s += [P("Phase 1 — Foundations (18 November)", H1),
          P("<b>Day 1 decisions</b>, fixed after the first week: Minecraft 1.21.1, easy difficulty, survival, world seeds 12345, 67890 and 24680, "
            "a 60 s program limit, 4 attempts per step, and a local model through Ollama. Three models were compared on the same task (a wooden pickaxe):"),
          table([["Model", "Speed", "Verdict"],
                 ["qwen3:4b-instruct", "~25 tokens/s, 6–12 s per program", "Usable once the prompt had worked examples. Chosen."],
                 ["qwen3:4b (thinking)", "~5 min per answer", "Unusable: the 'don't think' setting was ignored"],
                 ["qwen2.5:7b", "~8 tokens/s", "Too slow (doesn't fit in the 4 GB GPU) and invented APIs"]],
                [3.6 * cm, 5 * cm, W - 8.6 * cm]),
          Spacer(1, 6),
          P("<b>What was built:</b> the Minecraft server scripts; an HTTP contract between bot and agent (<i>docs/interface.md</i>); the bot and its 9 "
            "primitives (Node.js, Mineflayer); a locked-down Docker sandbox for generated code, tested by escaping it on purpose; and the Python agent "
            "with the curriculum, planner, code writer, static checks, verifier and skill library. 30 unit tests."),
          P("<b>The x-ray problem.</b> The server sends the bot full chunk data, including ore buried in stone. From one spot the bot could "
            "\"see\" 22 iron ore and 63 coal ore, all buried. The early results (wooden pickaxe in 4 attempts; iron pickaxe in 9) were unfair. "
            "Perception was rewritten so the bot knows a block only once it has seen it with a clear line of sight. Afterwards it knew 0 of those ores."),
          P("<b>Fair runs.</b> With no x-ray, no server commands and fresh worlds, the iron pickaxe took about 12 runs, each ending on a problem that was fixed before the next:"),
          ] + bullets([
              "Dug down to look for trees → teaching surface vs underground search.",
              "Wrong furnace recipe (\"8 planks\") → recipe facts for every step.",
              "Killed by zombies 5 times while idle at night → reflexes.",
              "Walked 600 blocks looking for iron on the surface, then drowned → strip-mining and a swim reflex.",
              "Trapped in a 9-block pit it dug → climbing with spare cobblestone.",
              "Furnace 50 blocks up, route planning gave up after 5 s → remembered stations and 20 s planning.",
              "The 4B model's plans had wrong counts (0 of 6 valid) → code fills in counts, recipe planner repairs (6 of 6 valid).",
          ]) + [
          P("<b>Result:</b> the first fair iron pickaxe. Honest caveats were recorded: one test program helped once, and skills were kept between runs.", BODY),
          ]

    # ---- phase 2
    s += [P("Phase 2 — A body, and the first experiment (23 November)", H1),
          P("<b>Problem:</b> the bot was slow to react. The model thought for ~10 s, the program ran blind for up to 60 s, and reflexes were off while it ran. "
            "Zombies, low air, or an ore it walked past went unnoticed until the program ended."),
          P("<b>The reactive body</b> (later extension A): reflexes run during programs too (fight, flee, eat, swim, dig free); emergencies stop a program "
            "and the same code is re-run without asking the model; programs became short (20 s); and the model sees a history of its last 6 programs."),
          P("<b>Result:</b> the first clean iron pickaxe in one go, from an empty inventory in a fresh world: <b>22 attempts, 5.4 minutes</b>, no help. "
            "Hunting tasks (cooked beef, cooked porkchop), never tried before, succeeded first time."),
          P("<b>Tooling:</b> an experiment runner (fresh world per seed, code fingerprint, logs) and metrics and charts. The attempt budget was fixed at 150."),
          P("<b>The first full experiment</b> (3 seeds, one cut short by low memory): seed 12345 reached an iron pickaxe at attempt 41, seed 67890 only a stone "
            "pickaxe with 3 deaths. Reading the deaths showed the bot <b>never healed</b>: health regenerates only with a nearly full food bar, and it had no "
            "food at any death. 3 of 4 deaths were at night; fleeing by route-planning was too slow; and after a death the curriculum aimed too high."),
          P("<b>Seven survival fixes followed:</b> eat to heal and hunt when there's no food; rest at night and to heal (no attempts used); sprint from creepers; "
            "dig in when weak; avoid water when walking; rebuild tools after a death; and count deaths after an interruption."),
          ]

    # ---- phase 3
    s += [P("Phase 3 — Survival tested, and where the attempts went (30 November)", H1),
          P("<b>Live tests</b> of the survival fixes, with scenes built by server commands. Three body bugs were found: hunting could never fire; running "
            "from a zombie by route-planning got the bot killed (it now sprints in a straight line); and digging in with a zombie close was a trap."),
          P("<b>The full rerun</b> (all 3 seeds, 150 attempts each): iron pickaxe on 2 of 3 seeds, but <b>9 deaths</b> (3 drowned, 3 Endermen, 3 zombies) "
            "and only 50% task success. An analysis of all 450 attempts found the sinks:"),
          table([["Sink", "Cost", "Fix"],
                 ["Searching a tunnel for trees", "~50 attempts", "Climb to the surface first (pillar up)"],
                 ["Low air on dry land", "62 of 76 interruptions", "A Mineflayer bug: air was read from any nearby fish or squid. Fixed."],
                 ["A far crafting table", "43 timeouts", "Carry the table along"],
                 ["Food searches for cows only", "43 failures", "Hunt any food animal on the way"],
                 ["Endermen", "3 deaths", "Never look at one; fight, don't flee"]],
                [4.4 * cm, 3.4 * cm, W - 7.8 * cm]),
          Spacer(1, 6),
          P("<b>Result of the fixes:</b> deaths 9 → 2, success rate 50% → 79%, and seed 24680 reached an iron pickaxe for the first time. But one run "
            "stopped early: a model reply looped for 10 minutes until it filled the context. Replies were then capped at 1536 tokens (twice the longest real one)."),
          ]

    # ---- phase 4
    s += [P("Phase 4 — Extensions (2 December)", H1),
          P("The two parts CraftMind has and Voyager doesn't became switchable, so their value could be measured:"),
          ] + bullets([
              "<b>A. The reactive body</b> can be turned off (<i>ext_no_body</i>): no reflexes, no emergency stops, no rests, 60 s programs, like Voyager's bot.",
              "<b>B. The recipe-checked planner</b> can be turned off (<i>ext_no_planner</i>): the whole task is one step and the code writer works out the rest, like Voyager.",
          ]) + [
          P("Live tests found one more bug (the server refused blocks placed too early in a jump, so climbing failed) and moved ore searches to the "
            "heights where each ore is common. <b>The full run with everything:</b> iron pickaxe on <b>all 3 seeds</b> for the first time, 1 death, "
            "0 interruptions, 72% success. But the iron pickaxe came late (attempts 66, 68, 122), and seven issues were listed: a crafting table close but "
            "unreachable (12 timeouts on one step), coal searches failing on every seed, a death under falling gravel, and more."),
          ]

    # ---- phase 5
    s += [P("Phase 5 — The last round of fixes, and the official run (3 December)", H1),
          P("Each issue was traced in the per-attempt logs and fixed:"),
          ] + bullets([
              "<b>Station walks:</b> the walk to a table or furnace could take 45 s inside a 20 s program, so the fallback never ran. It now gives up in time and builds a new one.",
              "<b>Coal:</b> the bot couldn't tell it was underground at the bottom of its own shaft (\"stuck at y=56\", 19 programs), and the coal depth band was too low. Both fixed.",
              "<b>Gravel:</b> gravel falls through the bot; it now steps aside before climbing.",
              "<b>Smelting:</b> big smelts never fit in one program; they are split, and finished items are kept across timeouts.",
              "<b>A pathfinder race</b> (\"Digging aborted\"): a stop request cancelled the next action. Fixed by stopping at once.",
          ]) + [
          P("<b>The official full run</b> (code fingerprint 5d25f973fde7, then frozen): <b>21.7 tasks per run</b> (was 16.7), iron pickaxe on all seeds at attempt "
            "<b>61</b> (was 85), timeouts 18 (was 28), coal on every seed. Worse: 3 deaths, and cow searches in a dark forest cost 17% of the budget. "
            "These were left as findings: any change now would mean rerunning everything."),
          PageBreak()]

    # ---- progress chart
    s += [P("How the results moved", H1),
          P("The full system across its five versions. Each version is one experiment on the same seeds and the same 150-attempt budget, "
            "with the code changes described above between them."),
          Image(str(tmp / "progress.png"), width=W, height=W * 5.4 / 7.2),
          Spacer(1, 6),
          table([["Version", "Changes before it", "Iron pickaxe (seeds)", "Iron pickaxe (mean attempt)", "Unique items"],
                 ["23 Nov, first run", "reactive body", "1 of 2", "41", f"{float(vrows[0]['unique_items_mean']):.1f}"],
                 ["30 Nov, survival fixes", "healing, rest, fleeing, water", "2 of 3", "30", f"{float(vrows[1]['unique_items_mean']):.1f}"],
                 ["30 Nov, attempt sinks", "climbing, oxygen bug, table, hunting", "2 of 3 (one run cut short)", "40", f"{float(vrows[2]['unique_items_mean']):.1f}"],
                 ["2 Dec, extensions", "ore depths, climbing fix, reply cap", "3 of 3", "85", f"{float(vrows[3]['unique_items_mean']):.1f}"],
                 ["3 Dec, official", "station walks, coal, gravel, smelting", "3 of 3", "61", f"{float(vrows[4]['unique_items_mean']):.1f}"]],
                [3.4 * cm, 4.6 * cm, 3 * cm, 2.8 * cm, W - 13.8 * cm]),
          P("Each version had one run per seed, so part of the change between neighbouring versions is run-to-run variance. "
            "The 30 Nov rerun stopped one seed after 59 attempts (a looping model reply), which inflates its success rate.", SMALL),
          PageBreak()]

    # ---- phase 6
    s += [P("Phase 6 — Ablations (6–7 December)", H1),
          P("With the code frozen, six more configurations ran overnight on the same 3 seeds (16 hours, no crashes). Each turns one part off:"),
          Image(str(tmp / "ablation.png"), width=W, height=W * 3.2 / 7.2),
          Spacer(1, 4),
          ] + bullets([
              "<b>Planner (extension B): the largest effect.</b> Without it, 8.7 tasks, no seed got a furnace or iron, and deaths rose to 4.3 per run. One seed never made a wooden pickaxe and spent 127 attempts stuck.",
              "<b>Self-correction: large.</b> Without it, success drops from 74% to 39%, the same as the baseline.",
              "<b>Full vs baseline:</b> +8 tasks per run, iron pickaxe 19 attempts sooner.",
              "<b>Curriculum: likely helps, but noisy</b> (7, 17 and 22 tasks without it).",
              "<b>Skill library: no measurable effect.</b> A log analysis explains why: the planner splits tasks into one-primitive steps, so 82% of saved skills are a single call like <i>craftItem('stick', 8)</i>. The model never calls them (0% of programs) and writes the same line without them.",
              "<b>Reactive body (extension A): mixed.</b> Slightly more tasks and success with it, but the iron pickaxe came sooner without it, because that config also ran 60 s programs. The two can't be separated yet.",
          ]) + [
          PageBreak()]

    # ---- phase 7
    f = lambda c, m, k=1: float(abl5[c][f"{m}_mean"]) * k
    s += [P("Phase 7 — Five seeds, and what holds up (7–8 December)", H1),
          P("Three seeds can't support a significance test, so every configuration ran on two more seeds (13579 and 97531), and a new config, "
            "<i>ext_no_body_20s</i> (body off, 20 s programs), separated the body from program length. 18 runs, about 23 hours, with the code unchanged. "
            "Two <i>no_self_correction</i> runs hit the 90-minute limit in the desert and were rerun with 150 minutes."),
          P("<b>Both new seeds spawn in a desert.</b> Seed 13579 gave <i>full</i> 0 tasks: it spent 51 attempts looking for oak logs and 29 on a crafting table. "
            "The seeds were kept, since replacing a seed after seeing its result would be cherry-picking."),
          Image(str(tmp / "ablation5.png"), width=W, height=W * (3.2 + 0.25) / 7.2),
          Spacer(1, 4),
          table([["Config", "Tasks, 3 original seeds", "Tasks, 2 desert seeds", "Success (5 seeds)", "Deaths", "Worse than full on"],
                 ["full", "21.7", "6.0", "56%", "1.4", "–"],
                 ["baseline", "13.7", "5.5", "28%", "0.8", "4 of 5 seeds"],
                 ["no_curriculum", "15.3", "1.5", "53%", "1.6", "3 of 5"],
                 ["no_self_correction", "18.3", "10.0", "31%", "1.4", "3 of 5"],
                 ["no_skill_library", "21.0", "4.0", "57%", "1.6", "3 of 5"],
                 ["ext_no_body", "20.3", "1.0", "43%", "3.2", "3 of 5"],
                 ["ext_no_body_20s", "18.0", "9.0", "45%", "4.0", "3 of 5"],
                 ["ext_no_planner", "8.7", "3.0", "26%", "4.2", "4 of 5"]],
                [3.4 * cm, 2.6 * cm, 2.6 * cm, 2.4 * cm, 1.6 * cm, W - 12.6 * cm]),
          P("\"Worse than full on\": seeds where the config completed fewer tasks than <i>full</i>.", SMALL),
          ] + bullets([
              f"<b>Nothing is significant at p &lt; 0.05.</b> Exact tests (Mann–Whitney, and a test paired by seed) give at best p = 0.056 "
              f"(the planner ablation's deaths). With 5 runs, only very large effects could pass. The findings are directions that hold on most seeds.",
              "<b>The world matters more than any part.</b> <i>full</i> drops from 21.7 tasks on the original seeds to 6.0 in the deserts, a bigger gap than between any two configurations.",
              "<b>The ranking of phase 6 holds.</b> Without the planner: no iron pickaxe on any seed and 3× the deaths. Without self-correction: half the success rate, "
              "but as many tasks, because it drops failed tasks and tries twice as many. Skill library: still no effect (0% of programs call a skill).",
              "<b>Self-correction can be stubborn.</b> In the desert, dropping a task after one failure helped: <i>no_self_correction</i> tried 56 tasks on seed 13579, "
              "one of them \"obtain 4 jungle_log\", the only wood near that spawn, and finished 13 tasks where <i>full</i> finished 0.",
              "<b>The body:</b> with it off, deaths go up 2.3–2.9× (not significant). With 60 s programs, the agent does well on easy worlds but collapses in the desert; "
              "with 20 s programs it does worse on easy worlds, better in the desert, and times out most often.",
          ]) + [
          ]

    # ---- lessons
    s += [P("What the project taught us", H1)] + bullets([
        "<b>A small model needs scaffolding, and the scaffolding is where the gains came from.</b> Recipe facts, static checks, a planner and good primitives turned a model that got 0 of 6 plans right into one that reaches iron tools.",
        "<b>Read the logs before fixing.</b> Every round started by counting where attempts and lives went. The biggest sinks were rarely the expected ones: a library bug reading a fish's air as the bot's, a bot that thought it was on the surface at the bottom of its own shaft.",
        "<b>Survival is half the problem.</b> Most early failures were deaths, not bad code. A bot that never eats never heals.",
        "<b>Fair perception matters.</b> Removing x-ray made every task harder, and made the results honest.",
        "<b>Test live, with scenes built by server commands.</b> Many fixes that passed unit tests failed in the game (timing, falling gravel, the server refusing blocks).",
        "<b>Freeze, then measure.</b> Ablations only mean something when every configuration runs the same code. The fingerprint made that checkable.",
        "<b>One run per seed is noisy.</b> Neighbouring versions sometimes moved in opposite directions on different seeds; only large effects are trustworthy with 3 seeds.",
        "<b>Seeds are not interchangeable.</b> Two deserts moved the means more than any component did. Record the biome of each seed, and report results per kind of world.",
        "<b>Report directions honestly.</b> With 5 runs per configuration nothing reached significance. Saying on how many seeds an effect holds is more honest than a bare mean.",
    ]) + [Spacer(1, 8), P("Sources: CHANGELOG.md §1–35 and eval/results/ in the CraftMind repository. Charts made by docs/report/build_history_pdf.py.", SMALL)]

    doc = SimpleDocTemplate(str(OUT), pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=1.8 * cm,
                            bottomMargin=2 * cm, title="CraftMind: project history", author="CraftMind team")
    doc.build(s, onFirstPage=footer, onLaterPages=footer)
    print(OUT)


if __name__ == "__main__":
    sys.exit(build())
