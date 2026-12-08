# CraftMind: a small-model, Voyager-style agent for Minecraft, and what each of its parts is worth

*Draft of sections 1–7: sections 1–5 written 2026-12-07, sections 6–7 on 2026-12-08 from the final 40 runs (CHANGELOG §35). Items marked **[TODO]** need the team's input.*

**Authors:** [TODO: the 3 team members]

---

## 1. Introduction and problem statement

Large language models (LLMs) can write programs that control an agent in an open world. Voyager (Wang et al., 2023) showed this in Minecraft: GPT-4 writes JavaScript against the Mineflayer bot API, an automatic curriculum chooses what to learn next, a self-correction loop repairs failing code from execution feedback, and a skill library keeps the programs that worked. Together these let the agent climb Minecraft's tech tree (wood, stone, iron, diamond) without human help.

Voyager relies on a very large hosted model. We ask what happens when that model is replaced by a **small local one**: `qwen3:4b-instruct` (4 billion parameters), running on a laptop with a 4 GB GPU. A model this size writes much less reliable code. It invents API calls, gets recipes wrong and over-applies examples. So the components around the model must do more of the work.

This report has three goals:

1. **Build** a Voyager-style agent, CraftMind, that works with a 4B model, under fair conditions: the bot only knows blocks it has actually seen (no "x-ray" view of buried ores), it uses no server commands, and every run starts from an empty inventory in a freshly generated world.
2. **Extend** it with two components Voyager does not have, both aimed at the weaknesses of a small model:
   - **A. A reactive body:** an always-on layer that keeps the bot alive (fighting, fleeing, eating, swimming, digging in) while the LLM-written programs run, and stops a program in an emergency.
   - **B. A recipe-checked planner:** the LLM breaks each task into small steps (mine, craft, smelt, place, kill), and a planner built from Minecraft's real recipes checks and repairs that plan before any code is written.
3. **Measure** what each component adds, with ablations: the full system against versions with one component turned off, on the same worlds and the same attempt budget.

**The task.** The agent's goal is open-ended progress: obtain as many items, and as far up the tech tree, as it can within a fixed budget of 150 LLM-written programs ("attempts"). The main measures are the number of tasks completed, the task success rate, the number of distinct items obtained, and the attempt at which key tech-tree items (crafting table, stone pickaxe, furnace, iron pickaxe, diamond) were first held.

**Contributions.**
- A working Voyager-style agent on a 4B local model that reaches an iron pickaxe from an empty inventory in every evaluated world (sections 3 and 6).
- Two extensions, a reactive body and a recipe-checked planner, with an ablation for each (section 4).
- Ablations of the three Voyager components (curriculum, self-correction, skill library) under the same conditions, including an analysis of why the skill library has no measurable effect in our design (section 6).

## 2. Related work

**Voyager** (Wang et al., 2023) is the system we build on. It has three parts: an *automatic curriculum* (GPT-4 proposes the next task from the agent's state and progress), an *iterative prompting mechanism* (the generated program is run, and execution errors, environment feedback and a GPT-4 self-verification step are fed back to repair it), and a *skill library* (verified programs are stored, indexed by an embedding of their description, and retrieved for similar later tasks). Voyager reports many more unique items and much faster tech-tree progress than ReAct, Reflexion and AutoGPT adapted to Minecraft. Its ablations found that removing the curriculum, the skill library or self-verification each hurt performance, and that GPT-3.5 instead of GPT-4 for code writing performed far worse. That last point is what makes a 4B model an interesting test.

**ReAct** (Yao et al., 2023) interleaves reasoning traces and actions in one LLM loop, so the model can update its plan from what each action returns. Our loop is closer to Voyager's: the model writes a whole program per step rather than one action per call, and feedback arrives after each program. But the self-correction prompt (what the program did, the error, the inventory change, the last few programs) plays the same role as ReAct's observations.

**Reflexion** (Shinn et al., 2023) has the agent write a verbal reflection on a failed attempt and keep it in memory for the next try. Our self-correction loop is a short version of this: after a failed program the model sees why it failed (from the verifier and the bot's error message) and writes a new program, up to 4 times per step. We keep the conversation short because a 4B model loses track in long contexts.

**Other Minecraft agents.** [TODO: decide whether to include; verify the references before citing.] MineDojo (Fan et al., 2022) provides a Minecraft benchmark and internet-scale knowledge. DEPS (Wang et al., 2023) and Ghost in the Minecraft (Zhu et al., 2023) also use LLM planners that decompose goals into sub-goals; GITM in particular grounds plans in structured game knowledge (recipes), which is close to our extension B.

**What is different here.** Earlier systems use hosted frontier models. We use a 4B model locally, which forces more of the reliability into code around the model: game facts in the prompt, static checks before running, a recipe planner, and a reactive body. We also restrict perception to what a player could see, which Voyager-style setups do not enforce (section 3.2).

## 3. Method

### 3.1 Overview

CraftMind has two halves that talk over a small HTTP interface (`docs/interface.md`):

- **The bot** (Node.js, Mineflayer 4.39), inside a locked-down Docker container. It observes the world, runs the generated JavaScript in a restricted `vm` context, and hosts the reactive body.
- **The agent** (Python). It runs the loop below and calls the LLM through Ollama.

The loop (`agent/main.py`):

```
observe -> curriculum proposes a task -> planner makes a step plan
  for each step: write code -> static checks -> run -> verify from the inventory
                 -> on failure: feedback to the model, retry (self-correction)
                 -> on success: save the code as a skill
  on a failed step: replan from the current state (up to 2 times per task)
-> verify the task from the inventory -> next task
```

The **attempt budget** counts LLM-written programs (run, or rejected by the static checks). Re-running the same code after the body interrupted it does not use an attempt.

### 3.2 Perception and the bot's interface

The bot reports an **observation**: position, biome, health, food, time of day, inventory, the held item, nearby block types (count and nearest position), visible mobs, and remembered crafting tables and furnaces.

**No x-ray.** A Minecraft server sends the client full chunk data, including ore buried inside stone. Used directly, this lets a bot "see" through rock. From one spot in a test world, the raw data showed 22 iron ore and 63 coal ore within 16 blocks, all buried. CraftMind knows a block only once it has been **seen**: the block is exposed to air and a ray from the bot's eyes reaches that face. Seen blocks are remembered and updated as they change. Everything uses this view: the observation, the block search in the primitives and in generated code, and mob visibility (mobs behind walls are hidden). Raw world access is blocked in generated code. From the same spot, the bot knows 0 of the buried ores.

**Primitives.** Generated code calls 9 high-level primitives (`bot/src/primitives/`): `mineBlock`, `craftItem`, `smeltItem`, `placeItem`, `moveTo`, `equip`, `killMob`, `eat` and `exploreUntil`. They hide the mechanical details: choosing the right tool, collecting drops, finding or building a crafting table or furnace, digging to the depth where an ore is common and strip-mining there, and climbing back to the surface for things that live there (trees, animals). Every primitive fails with a message written for the model, e.g. "One recipe needs: 8 cobblestone (have 7)" or "iron_ore is underground: dig down".

**Sandbox.** Generated code runs in a `vm` context that only exposes the bot, the game data, the primitives and a `log` function. The container runs read-only, as an unprivileged user, with no Linux capabilities and memory and process limits. We tested it by escaping the `vm` on purpose: the escaped code could not write to the bot's code or the skill library, could not run files, and could not see the host's files or keys. Network access is not isolated (a known limitation).

### 3.3 Curriculum

Tasks are always "obtain N item", so success can be checked from the inventory. The curriculum (`agent/curriculum/curriculum.py`) gives the LLM the bot's state, what it has done and failed, and a list of candidate tasks from a fixed tech tree (logs, crafting table, sticks, wooden and stone tools, furnace, coal, iron ingots, iron tools and armour, diamond). The LLM picks one and gives a reason. Invalid or unreachable proposals are rejected, and a task is dropped after 2 failures.

Survival needs come first, in every configuration: when the bot is hungry or hurt with nothing to eat, the next task is food; after losing its pickaxe (to death or wear), it rebuilds a wooden and then a stone pickaxe.

**Ablation (`use_curriculum: false`):** a random, not-yet-done task from the same tech tree (seeded).

### 3.4 Planning

The LLM planner (`agent/planner/planner.py`) writes the steps for a task, given recipe facts from the game data. Steps have five types: `mine`, `craft`, `smelt`, `place`, `kill`. The 4B model's plans were rarely valid as written: in early tests, 0 of 6 had the right counts. So code fills in the counts, working backwards from the goal and allocating the current inventory to the earliest step that needs it, and the recipe planner inserts missing steps (tools needed to mine something, fuel, a furnace). After this repair, 6 of 6 test plans were valid. If repair fails, the plan falls back to the recipe planner alone. The planner also adds spare wood when the plan goes underground (the bot may need a second crafting table there) and splits large smelts into chunks that fit in one program.

This recipe-checked planner is extension B (section 4.2).

### 3.5 Code generation, checks and self-correction

For each step the model gets (`agent/codegen/prompts.py`):
- a system prompt with the exact API, rules, the mistakes this model is known to make, and 4 worked examples;
- the task and the step, the main primitive to use, and **facts** for this step (the recipe and what the bot has, where the ore is common, whether a target is a mob or a block);
- up to 2 retrieved skills (section 3.7);
- a history of the last 6 programs: what each did, how it ended, what the body did, where the bot ended up;
- the current state.

**Static checks** (`agent/codegen/checks.py`) run before the code does: forbidden names, invented APIs, unknown item names (with suggestions), wrong arguments, functions that are defined but never called or not awaited, the wrong search direction (digging down for trees, walking for ore), crafting an item that must be smelted, and a syntax check with the line number. Code that fails a check is not run, uses an attempt, and goes back to the model with the reason.

**Self-correction.** When a program fails, the model sees the error (type, message and line), the bot's log, the inventory change and the recent programs, and writes a new program. Up to 4 attempts per step. A failed program that still made progress does not use one of the 4: a search leg (moved 12+ blocks), a climb toward the surface, or, without the planner, a program that gained items. These still use the overall budget.

**Ablation (`use_self_correction: false`):** one attempt per step, no feedback and no progress legs. A failed step still triggers replanning.

### 3.6 Verification

Success is judged from the inventory, never from the program's own claim (`agent/verifier/verifier.py`). A step succeeds when the item count went up by the needed amount, or a placed station is nearby. A step that falls short still passes if the rest of the plan can run with what the bot has. A death always fails the step. The task succeeds when the inventory holds the target count.

### 3.7 Skill library

When a step's program is verified, it is saved as a named JavaScript function (`agent/skills/library.py`), one per step type (e.g. `mineIronOre`, `smeltIronIngot`), keeping the newest working version. For a new step, the 2 most relevant skills are retrieved (same action and item first, then shared words) and shown in the prompt as code the model may call. Retrieval uses this simple matching rather than Voyager's embeddings: our step types are exact (action plus item), so a lexical match finds the right skill.

**Ablation (`use_skill_library: false`):** nothing is saved or retrieved.

## 4. Extensions

Both extensions target the weaknesses of a small model. Each is evaluated by turning it off (section 5.3).

### 4.1 Extension A: the reactive body

**Problem.** In Voyager's design the bot does nothing on its own: it acts only through the programs the LLM writes, and a program runs blind until it ends. With a small model, programs take 6–12 s to write and their code rarely handles danger. Early runs showed what this means in practice: the bot stood still at night while zombies killed it, drowned while a program walked it through a lake, and never ate, so it never healed (health only regenerates with a nearly full food bar).

**Design (`bot/src/body.js`).** An always-on layer in the bot, active both between and during programs:
- **Reflexes:** fights visible hostile mobs with its best weapon, sprints straight away from creepers and from any close mob when weak, digs a covered hole to hide when weak or at night, eats when hurt or hungry, hunts a nearby animal when it has no food, swims to dry land when low on air, and digs itself out of fallen gravel. While a reflex acts, the program's walking and digging pause and resume afterwards.
- **Emergency stops:** in lava, low on air, a creeper within 7 blocks, low health with a mob close, 3 or more mobs close, or a fight lasting over 15 s, the running program is stopped with an `Interrupted` error. After the body has dealt with the danger, the agent re-runs the same code without asking the LLM (up to 2 times per step, using no attempts).
- **Rest:** before surface work at night, and when badly hurt, the agent asks the body to dig in and wait. This costs real time but no attempts.
- **Short programs:** because the body handles danger, programs can be short and steerable: 20 s by default (more for smelting and multi-block mining) instead of the game's 60 s maximum.
- **Survival tasks** in the curriculum (food first, rebuild tools) belong to the body extension and are turned off with it.

Several of the body's rules came from deaths seen in experiments: for example, fleeing by path-planning is too slow against a zombie (it now sprints in a straight line), digging in with a zombie close is a trap (it only digs in when the nearest melee mob is more than 8 blocks away), and looking at an Enderman provokes it (the body never glances at one).

**Ablation (`ext_no_body`):** `POST /body {"enabled": false}` at the start of each run turns off all of the above. As in Voyager, programs run up to 60 s and the prompt tells the model its code must keep the bot alive. Because this changes two things at once (no body, and longer programs), we add `ext_no_body_20s`: no body, with the same 20 s programs as the full system (section 5.3).

### 4.2 Extension B: the recipe-checked planner

**Problem.** Voyager gives the code writer a whole task ("obtain 1 iron_pickaxe") and lets it work out the steps. A 4B model cannot reliably do that: it confuses recipes (e.g. a furnace from planks), skips prerequisites, and loses track of counts.

**Design.** The planner of section 3.4: the LLM proposes the steps and their order, and code checks them against Minecraft's real recipes, fills in counts, and inserts what is missing. The code writer then solves one small, well-defined step at a time, with facts specific to that step.

**Ablation (`ext_no_planner`, `planner: none`):** as in Voyager, the whole task is one `obtain` step, and the code writer must work out what to gather, craft and smelt. So that short programs can still finish a long task, a failed program that gained items counts as progress (up to 30 per task) instead of using one of the step's 4 attempts.

## 5. Experimental setup

### 5.1 Game and hardware

| Setting | Value |
|---|---|
| Game | Minecraft Java Edition 1.21.1, official server |
| Bot | Mineflayer 4.39.0, mineflayer-pathfinder 2.4.5 |
| Difficulty and mode | easy, survival (hostile mobs, hunger, death) |
| World seeds | 12345, 67890, 24680, 13579, 97531 |
| World | freshly generated for every run, empty inventory, no bot memory, no skills |
| Model | `qwen3:4b-instruct` through Ollama, temperature 0.2, seed = world seed, 8192-token context, replies capped at 1536 tokens |
| Hardware | one laptop: RTX 3050 (4 GB), 14 GB RAM, Fedora Linux |

**Model choice.** We compared three local models on the same task (a wooden pickaxe). `qwen3:4b-instruct` was usable once the prompt had worked examples (about 25 tokens/s, 6–12 s per program). The thinking variant `qwen3:4b` took about 5 minutes per answer, and `qwen2.5:7b` did not fit in the GPU's memory (about 8 tokens/s) and invented APIs.

### 5.2 Protocol

- **Budget:** 150 attempts per run, the same for every configuration. A run also stops after 90 minutes of wall-clock time. Only two runs reached that limit (`no_self_correction` on the two desert seeds); they were rerun with a 150-minute limit (section 7.1). Every other run took at most 85 minutes.
- **Runs:** one run per configuration per seed. Each run starts from a freshly generated world, so runs are independent.
- **Code freeze:** every run used the same code. The runner records a fingerprint (a hash of `agent/`, `bot/src/` and `configs/game.yaml`) with each experiment. The 3-seed runs have fingerprint `5d25f973fde7`. The 2 seeds added later have `9df38159e570`: the only change is the two new seeds in `game.yaml`.
- **Runner:** `eval/run_experiment.py` resets the world, the bot's memory and the skill library, starts the server and the bot, runs the agent, and collects the logs. Every LLM call, program, result and saved skill is logged.

### 5.3 Configurations

| Config | Curriculum | Self-correction | Skill library | Body (A) | Planner (B) | Program length |
|---|---|---|---|---|---|---|
| **full** | LLM | yes | yes | on | LLM + recipes | 20 s |
| **baseline** | random | no | no | on | LLM + recipes | 20 s |
| no_curriculum | random | yes | yes | on | LLM + recipes | 20 s |
| no_self_correction | LLM | no | yes | on | LLM + recipes | 20 s |
| no_skill_library | LLM | yes | no | on | LLM + recipes | 20 s |
| ext_no_body | LLM | yes | yes | **off** | LLM + recipes | **60 s** |
| ext_no_body_20s | LLM | yes | yes | **off** | LLM + recipes | 20 s |
| ext_no_planner | LLM | yes | yes | on | **none** | 20 s |

The baseline turns off the three Voyager components but keeps both extensions; it measures what the Voyager components add on top of our bot, not a bare LLM.

### 5.4 Metrics

Computed by `eval/metrics.py` from each run's logs, and aggregated across seeds (mean, min and max) by `eval/analyze.py`:

- **Tasks succeeded** and **success rate** (succeeded / tried). A task stopped by the time limit counts as neither.
- **Unique items:** every item the bot held at any point in the run, including mined blocks.
- **Tech-tree milestones:** the attempt at which the bot first held a crafting table, wooden, stone and iron pickaxe, furnace, iron ingot, diamond and diamond pickaxe, and how many runs reached each.
- **Where the attempts went:** programs run, rejected by checks, timeouts, interrupted by the body, re-runs, rests, deaths.
- **Cost:** LLM calls, tokens, LLM time and wall-clock minutes.
- **Skill usage** (`eval/skill_usage.py`): skill size, how often skills are retrieved and called, and whether reused code succeeds.

- **Significance** (`eval/significance.py`): exact two-sided Mann–Whitney U tests of each configuration against `full`, and a paired sign-flip permutation test with runs paired by seed (section 6.2).

## 6. Results and ablations

All numbers are from 40 runs: 8 configurations × 5 world seeds, one run each, 150 attempts per run. Tables and charts are in `eval/results/analysis-final/` (`summary.md`, `significance.md`, `skill_usage.md`), made by `python -m eval.analyze`, `eval.significance` and `eval.skill_usage`.

### 6.1 Main results

| Config | Tasks succeeded | Success rate | Unique items | Iron pickaxe (seeds) | Deaths | LLM calls |
|---|---|---|---|---|---|---|
| **full** | **15.4** (0–23) | **56%** (0–82%) | 26.0 (9–33) | 3 / 5 | **1.4** (0–3) | 216 |
| baseline | 10.4 (5–15) | 28% (10–46%) | 28.8 (24–33) | 3 / 5 | 0.8 (0–2) | 208 |
| no_curriculum | 9.8 (1–22) | 53% (10–92%) | 24.6 (7–37) | 3 / 5 | 1.6 (1–3) | 179 |
| no_self_correction | 15.0 (7–25) | 31% (12–42%) | 32.4 (28–39) | 3 / 5 | 1.4 (0–3) | 306 |
| no_skill_library | 14.2 (1–26) | 57% (10–81%) | 26.4 (5–37) | 3 / 5 | 1.6 (0–3) | 206 |
| ext_no_body | 12.6 (1–23) | 43% (4–85%) | 19.2 (4–30) | 3 / 5 | 3.2 (0–8) | 223 |
| ext_no_body_20s | 14.4 (1–20) | 45% (6–61%) | 22.4 (3–29) | **4 / 5** | 4.0 (0–9) | 231 |
| ext_no_planner | 6.4 (2–17) | 26% (10–63%) | 16.4 (8–30) | **0 / 5** | 4.2 (1–7) | 176 |

Mean (min–max) across the 5 seeds. No run reached a diamond. `baseline` and `no_self_correction` sometimes ended before 150 attempts because the curriculum had no new task left (80–135 attempts used); every other run used the full budget.

Tasks succeeded, per seed:

| Config | 12345 | 67890 | 24680 | 13579 (desert) | 97531 (desert) |
|---|---|---|---|---|---|
| full | 23 | 22 | 20 | 0 | 12 |
| baseline | 15 | 14 | 12 | 5 | 6 |
| no_curriculum | 17 | 22 | 7 | 1 | 2 |
| no_self_correction | 16 | 25 | 14 | 13 | 7 |
| no_skill_library | 20 | 26 | 17 | 1 | 7 |
| ext_no_body | 19 | 19 | 23 | 1 | 1 |
| ext_no_body_20s | 16 | 20 | 18 | 1 | 17 |
| ext_no_planner | 17 | 4 | 5 | 2 | 4 |

### 6.2 Statistical tests

With 5 runs per configuration we use exact tests (no approximation): a two-sided Mann–Whitney U test of each configuration against `full`, and a paired sign-flip permutation test with runs paired by seed. The paired test is the better design here, because the seed moves results more than any configuration does, but with 5 pairs its smallest possible p is 0.0625. We report it as a consistency check: on how many seeds a configuration was worse than `full`.

**No difference from `full` is significant at p < 0.05.** The strongest are:

- `ext_no_planner`: fewer unique items on 5 of 5 seeds (paired p = 0.062), fewer tasks on 4 of 5 (MW p = 0.20), and more deaths (4.2 vs 1.4, MW p = 0.056).
- `baseline` and `no_self_correction`: success rate about half of `full`'s (28% and 31% vs 56%), lower on 4 of 5 seeds (MW p = 0.15 each).
- `ext_no_body`: fewer unique items on 5 of 5 seeds (paired p = 0.062).

The results below are therefore stated as **consistent directions**, not established effects. Only very large effects could reach significance with 5 runs and this much variance between worlds.

### 6.3 The world matters more than any component

Both seeds added for the 5-seed runs (13579 and 97531) spawn the bot in a desert, with no oak trees near spawn. On the 3 original seeds `full` succeeds at 21.7 tasks per run; on the 2 desert seeds, 6.0 (0 on seed 13579). Every configuration drops in the desert, and the drop is larger than the gap between any two configurations on the same world.

| Config | Tasks, 3 original seeds | Success | Tasks, 2 desert seeds | Success |
|---|---|---|---|---|
| full | 21.7 | 74% | 6.0 | 29% |
| baseline | 13.7 | 39% | 5.5 | 11% |
| no_curriculum | 15.3 | 75% | 1.5 | 19% |
| no_self_correction | 18.3 | 39% | 10.0 | 18% |
| no_skill_library | 21.0 | 78% | 4.0 | 27% |
| ext_no_body | 20.3 | 67% | 1.0 | 6% |
| ext_no_body_20s | 18.0 | 57% | 9.0 | 29% |
| ext_no_planner | 8.7 | 32% | 3.0 | 17% |

The failure in the desert is at the first step of the tech tree. On seed 13579, `full` spent 51 of its 150 attempts on oak-log tasks and 29 on a crafting table, and succeeded at none of its 11 tasks. The configurations that did best there got past the wood step by luck of the curriculum: `no_self_correction` drops a task after one failed attempt and tried 56 tasks, one of which was "obtain 4 jungle_log", the only wood near that spawn. This exposes a design weakness: the curriculum and the planner name a specific wood (`oak_log`), and neither switches to another wood when that one isn't nearby.

On the 3 original seeds alone, the 3-seed ranking of CHANGELOG §30 holds: `full` and `no_skill_library` succeed at about 21 tasks, then `ext_no_body` (20.3), `no_self_correction` (18.3), `ext_no_body_20s` (18.0), `no_curriculum` (15.3), `baseline` (13.7) and `ext_no_planner` (8.7).

### 6.4 What each component is worth

**Planner (extension B): the largest effect.** Without the recipe-checked planner the agent completes the fewest tasks (6.4), never makes an iron pickaxe (0 of 5 seeds; `full` 3 of 5, and all 3 of the original seeds), only once makes a stone pickaxe, and dies three times as often (4.2 vs 1.4 per run). The 4B model can't work out a multi-step recipe chain inside one program; the planner does that part in code. It is the only component whose removal hurts on 4 or more seeds in every metric we track.

**Self-correction: halves the success rate, not the task count.** Without it, success drops from 56% to 31%, lower on 4 of 5 seeds. But the task count barely changes (15.0 vs 15.4): a task that fails once is dropped, so the agent tries twice as many tasks (50.6 vs 24.2 per run), and costs more LLM calls (306 vs 216), because each new task needs a new plan. In the desert this broad, shallow search actually helped (6.3). Self-correction makes the agent finish what it starts, which is what the success rate measures, but it also makes it stubborn when a task can't be done in this world.

**Curriculum: likely helps, but noisy.** With random tasks the agent completes 9.8 tasks (vs 15.4), lower on 3 of 5 seeds, with the widest range of any configuration (1–22). The success rate is about the same (53%): random tasks aren't harder to do, but many are not useful next steps, so fewer of them build toward the tech tree.

**Skill library: no effect, and we can explain why.** `no_skill_library` matches `full` on every metric (14.2 vs 15.4 tasks, 57% vs 56%, MW p ≥ 0.5). The skill log analysis (`eval/skill_usage.py`, all 40 runs) shows why. Because the planner splits each task into steps of one primitive each, the saved skills are tiny: 2.0 lines on average, and 81% are a single primitive call like `await craftItem('stick', 8)`. A skill is shown in 61% of code prompts (the exact one for the step in 35%), but **0% of the generated programs call a skill function**: the model always writes the primitive call inline. Without the library it writes the same one-line program anyway. On a repeat step, its first attempt reuses the code of the last success 44% of the time with no library, vs 58% with it, and first attempts on repeat steps succeed equally often (64% in both). Only `ext_no_planner` saves Voyager-like skills (6.6 lines, 16% single calls), and there the model still never calls them. This is a design finding, not a bug: with a planner and strong primitives, a per-step skill library is redundant.

**Reactive body (extension A): fewer deaths and a more robust agent, not more tasks on easy worlds.** With the body off and 60 s programs (`ext_no_body`), the agent completes almost as many tasks as `full` on the original seeds (20.3 vs 21.7) and makes its iron pickaxe sooner there (attempt 46 vs 61). But it collapses in the desert (1.0 task vs 6.0), dies more (3.2 vs 1.4), and has fewer unique items on all 5 seeds. With the body off and 20 s programs (`ext_no_body_20s`), the program-length confound is removed: it does worse than `full` on the original seeds (18.0 tasks, 57% vs 74%), better in the desert (9.0, and the only iron pickaxe on a desert seed, at attempt 134), and dies more often than any configuration except `ext_no_planner` (4.0 per run). It also has the most timed-out programs (30.6 per run vs 23.8): without reflexes and rests, more 20 s programs run out of time while fighting or fleeing. Across 5 seeds, the body's clearest effect is on deaths (2.3–2.9 times fewer with it), which point the same way on 3 of 5 seeds but are not significant.

**The baseline.** With the three Voyager components off (but both extensions on), the agent completes 10.4 tasks at 28% success, against `full`'s 15.4 at 56%: lower on 4 of 5 seeds. It still reaches an iron pickaxe on the 3 original seeds, because the planner and the body do most of the work. It has the most unique items (28.8), because a random curriculum asks for many different things.

### 6.5 Cost

A run takes 50–65 minutes on the laptop and 180–310 LLM calls. The model's own time is 13.5–23 minutes per run; the rest is the bot acting in the game. `no_self_correction` is the most expensive (306 calls), because every new task needs a new curriculum proposal and plan. All 40 runs took about 40 hours of machine time.

## 7. Limitations and future work

### 7.1 Limitations

- **Few runs.** One run per configuration per seed, 5 seeds. No difference reaches p < 0.05; our conclusions are directions that hold on most seeds, not established effects. The run-to-run variance of a single seed (the same world and configuration run twice) was not measured.
- **The seeds are unbalanced.** Both added seeds turned out to be deserts. We kept them, because replacing a seed after seeing its result would be cherry-picking, but it means the 5-seed means mix two kinds of world, and the desert results are near the floor for every configuration. Results on the 3 original seeds and on the 2 desert seeds are reported separately (6.3).
- **Two code fingerprints.** The 3 original seeds ran with fingerprint `5d25f973fde7` and the 2 added seeds with `9df38159e570`; the only difference is the seed list in `game.yaml`, so agent and bot code are identical.
- **A run-time limit.** Runs stop after 90 minutes. Two `no_self_correction` runs on the desert seeds hit it (CHANGELOG §34) and were rerun with a 150-minute limit; one of the reruns took 104 minutes. Every other run finished within 85 minutes, ending by budget or by running out of tasks.
- **The baseline keeps both extensions.** It measures what the Voyager components add on top of our planner and body, not a bare LLM agent. A configuration with everything off was not run.
- **One small model, one game setup.** All results are for `qwen3:4b-instruct` on Minecraft 1.21.1, easy difficulty. Whether the planner still matters most with a larger model is untested; a larger model might plan recipe chains itself, which would change the ranking.
- **The skill library's null result is specific to our design.** It shows that per-step skills are redundant with a planner and strong primitives, not that skill libraries don't help in general.
- **The baseline's metric favours breadth.** Unique items counts every block the bot ever held, so a random curriculum scores well on it without making progress.

### 7.2 Future work

- **More runs:** 2–3 runs per seed and more seeds (with the biome recorded), so that the effects of 6.4 can be tested properly, and seed-to-seed variance separated from run-to-run variance.
- **Any wood:** let the curriculum and the planner accept any log type (oak, birch, jungle...). The desert failures (6.3) were almost all at this step.
- **Know when to give up:** self-correction helps on reachable tasks and hurts on impossible ones. A rule to abandon a task after repeated failures of the same kind (for example "saw no oak_log") would combine the two behaviours.
- **Task-level skills:** save a skill per task, as Voyager does, instead of per step, and test whether a library of multi-step programs helps when the planner is on, or with weaker primitives.
- **A larger model:** repeat the planner ablation with a 7–8B model on a bigger GPU, to see if the planner's value comes from the model's size.
- **Longer runs** to reach diamonds, which no run reached within 150 attempts.

---

## References

[TODO: verify every entry, especially venues, before submitting.]

- Wang, G., Xie, Y., Jiang, Y., Mandlekar, A., Xiao, C., Zhu, Y., Fan, L., & Anandkumar, A. (2023). Voyager: An Open-Ended Embodied Agent with Large Language Models. arXiv:2305.16291.
- Yao, S., Zhao, J., Yu, D., Du, N., Shafran, I., Narasimhan, K., & Cao, Y. (2023). ReAct: Synergizing Reasoning and Acting in Language Models. ICLR 2023. arXiv:2210.03629.
- Shinn, N., Cassano, F., Berman, E., Gopinath, A., Narasimhan, K., & Yao, S. (2023). Reflexion: Language Agents with Verbal Reinforcement Learning. NeurIPS 2023. arXiv:2303.11366.
- Fan, L., et al. (2022). MineDojo: Building Open-Ended Embodied Agents with Internet-Scale Knowledge. NeurIPS 2022 Datasets and Benchmarks.
- Wang, Z., et al. (2023). Describe, Explain, Plan and Select: Interactive Planning with Large Language Models Enables Open-World Multi-Task Agents. arXiv:2302.01560.
- Zhu, X., et al. (2023). Ghost in the Minecraft: Generally Capable Agents for Open-World Environments via Large Language Models with Text-based Knowledge and Memory. arXiv:2305.17144.
- PrismarineJS. Mineflayer. https://github.com/PrismarineJS/mineflayer
