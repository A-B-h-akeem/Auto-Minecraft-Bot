# CraftMind

A Voyager-style Minecraft agent that runs on a **small local model** (`qwen3:4b-instruct`, 4 billion parameters) on one laptop, and an ablation study of what each of its parts is worth.

A language model writes JavaScript programs that control a Mineflayer bot. A curriculum picks the next task, a recipe-checked planner splits it into steps, self-correction repairs failed programs, a verifier checks success from the inventory (not the model's opinion), and a skill library stores programs that worked. The bot sees only what a player could see: no x-ray, no server commands. Every run starts in a fresh world with an empty inventory.

Agentic AI class project: a team of 3, 4 weeks.

## Results

40 runs: 8 configurations × 5 world seeds, 150 attempts per run, Minecraft 1.21.1 on easy, survival. Full tables are in [`eval/results/analysis-final/`](eval/results/analysis-final/), and the write-up is in [`docs/report/report.md`](docs/report/report.md).

| Config | What's off | Tasks succeeded | Success rate | Iron pickaxe (seeds) | Deaths |
|---|---|---|---|---|---|
| **full** | nothing | **15.4** | **56%** | 3 / 5 | 1.4 |
| baseline | curriculum, self-correction, skill library | 10.4 | 28% | 3 / 5 | 0.8 |
| no_curriculum | curriculum (random tasks) | 9.8 | 53% | 3 / 5 | 1.6 |
| no_self_correction | self-correction | 15.0 | 31% | 3 / 5 | 1.4 |
| no_skill_library | skill library | 14.2 | 57% | 3 / 5 | 1.6 |
| ext_no_body | reactive body (60 s programs) | 12.6 | 43% | 3 / 5 | 3.2 |
| ext_no_body_20s | reactive body (20 s programs) | 14.4 | 45% | 4 / 5 | 4.0 |
| ext_no_planner | recipe-checked planner | 6.4 | 26% | 0 / 5 | 4.2 |

Means across the 5 seeds. In short:

- **The planner matters most:** without it, there's no iron pickaxe on any seed.
- **Self-correction doubles the success rate.**
- **The curriculum probably helps,** but the results are noisy.
- **The skill library adds nothing:** skills are one line long, and the model never calls them.
- **With 5 runs per config, no difference is statistically significant.**
- **The world matters more than any part of the agent:** two seeds spawn in a desert, where `full` drops from 21.7 tasks to 6.0.

[`docs/report/project_history.pdf`](docs/report/project_history.pdf) tells how the project and its results developed.

## How it works

```
 curriculum ──► planner ──► code writer ──► static checks ──► bot runs the program ──► verifier
 (next task)   (steps, from  (LLM writes JS   (syntax, known    (Mineflayer, in a       (inventory
                recipes)     for one step)    primitives)       Docker sandbox)         changed?)
                                  ▲                                                       │
                                  └──────────── self-correction: error + state ◄──────────┘
                                                (up to 4 attempts per step)
 skill library: programs that passed are saved per step and shown in later prompts
 reactive body: reflexes (fight, flee, eat, swim, dig free) run in the bot during and between programs
```

The agent (Python) talks to the bot (Node.js) over HTTP: observations go one way, programs and results the other. The contract is in [`docs/interface.md`](docs/interface.md). Generated code runs only inside the bot's Docker sandbox: read-only, no capabilities, limited memory, CPU and processes.

The two parts CraftMind adds over Voyager are switchable, so they can be ablated:

- **A. The reactive body** (`use_body`): reflexes and emergency stops, so 20 s programs are enough.
- **B. The recipe-checked planner** (`planner: llm`): the LLM proposes steps and code fills in and repairs counts from the game's recipes.

## Repository layout

| Path | What's there |
|---|---|
| `agent/` | Python agent: `curriculum/`, `planner/`, `codegen/` (prompts, checks, self-correction), `verifier/`, `skills/`, `llm/` (Ollama client), `bridge.py`, `main.py` |
| `bot/` | Node.js Mineflayer bot: perception, the bridge server, the reactive body (`body.js`), primitives (`src/primitives/`) |
| `sandbox/` | Dockerfile for the bot's sandbox |
| `configs/` | `game.yaml` (version, difficulty, seeds, timeouts; fixed) and one file per experiment in `experiments/` |
| `eval/` | Experiment runner, metrics, analysis, significance tests, skill-usage analysis |
| `eval/results/` | One folder per experiment (`runs.jsonl` and the runner's logs), plus analysis folders. `superseded-*` folders are replaced runs, kept for the record. |
| `scripts/` | Start the server, the bot, an experiment or a queue of experiments; Fedora setup |
| `tests/` | Unit tests (no game needed) |
| `docs/` | Interface contract, setup guides, report draft, project history |
| `server/` | The local Minecraft server (jar and worlds are git-ignored; see `server/README.md`) |
| `logs/` | Per-run logs: every prompt, response, program, result and saved skill (git-ignored; 160 MB for this project so far) |
| `CHANGELOG.md` | Every change, why it was made, and what it did to the results |

## Requirements

- Linux (developed on Fedora). On Windows use WSL2: see [`docs/setup_windows_wsl.md`](docs/setup_windows_wsl.md).
- Java 21+ (Minecraft server), Node.js 22, Python 3.14, Docker Engine.
- [Ollama](https://ollama.com) with `qwen3:4b-instruct`. An Nvidia GPU with 4 GB or more is enough (about 25 tokens/s on an RTX 3050).
- About 14 GB of RAM, and the Minecraft Java Edition **1.21.1** server jar in `server/server-1.21.1.jar`.

## Setup

```bash
./scripts/setup_fedora.sh                 # Java, Node, Python venv, Docker (Fedora; review it first)
cp .env.example .env                      # ports; no API key needed (the model is local)
.venv/bin/pip install -r agent/requirements.txt
ollama pull qwen3:4b-instruct
ollama serve                              # as your user (see docs/setup_fedora.md)
.venv/bin/python -m pytest tests          # unit tests
```

Details and troubleshooting: [`docs/setup_fedora.md`](docs/setup_fedora.md) (Fedora), [`docs/setup_windows_wsl.md`](docs/setup_windows_wsl.md) (Windows).

## Running

**An experiment** (all seeds of one config; the runner starts and stops the server and the bot itself, so only Ollama needs to be running):

```bash
./scripts/run.sh configs/experiments/full.yaml --dry-run                      # show what it would reset
./scripts/run.sh configs/experiments/full.yaml                                # 5 seeds × 150 attempts → eval/results/<time>_full/
./scripts/run.sh configs/experiments/full.yaml --seeds 12345 --budget 10      # a quick check
./scripts/run_queue.sh baseline no_curriculum                                 # several configs in a row
```

Each run takes about an hour. For long runs, detach them from the terminal, or closing it kills the run:
`setsid nohup ./scripts/run_queue.sh > queue.log 2>&1 < /dev/null &`

**With as few model calls as possible** (the model only writes code when a ready-made program keeps failing; CHANGELOG §40):

```bash
.venv/bin/python -m agent.main --budget 40                                    # by hand: the default without --config
./scripts/run.sh configs/experiments/efficient.yaml --seeds 12345             # as an experiment
```

**On Windows, no WSL needed** (`scripts/play.py`: Mojang's server, the bot in Docker, the agent; CHANGELOG §41). It needs Docker Desktop, Ollama, the server jar in `server/` and Java 21 (the Minecraft launcher's own Java is found by itself):

```bash
python scripts/play.py --seed-index 2 --fresh --budget 150          # one world, the default (efficient) settings
python scripts/play.py --mc-version 1.21.11 --task "1 iron_pickaxe" # a newer version, e.g. to watch from your own client
```

To watch, join `localhost:25575` from Minecraft of the same version (any launcher; the server is offline-mode and only listens on this PC). Each world gets its own folder, so several can run at once with different `--seed-index`, `--port` and `--bridge-port`.

To make each remaining call cheaper, start Ollama with `OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0 OLLAMA_NUM_PARALLEL=1 ollama serve` (less GPU memory).

**Analysis:**

```bash
python -m eval.analyze eval/results/<exp1> eval/results/<exp2> ... --out eval/results/analysis-x   # tables + charts
python -m eval.significance eval/results/analysis-x/runs.csv                                        # exact tests vs full
python -m eval.skill_usage                                                                          # how skills are used
```

`eval.analyze` and `eval.skill_usage` read the per-run logs in `logs/`, so they need the logs of the runs they analyze.

**By hand** (for development, in 3 terminals):

```bash
./scripts/start_server.sh 0                                 # Minecraft server, seed index 0..4
./scripts/start_bot.sh                                      # bot + bridge in the sandbox (--build after changing bot/src)
.venv/bin/python -m agent.main --task "1 wooden_pickaxe"    # one task; or --config configs/experiments/full.yaml --budget 40
```

`cd bot && npm start` runs the bot without Docker, for bot development only. It has no isolation, so never run LLM-generated code this way.

## Reproducibility rules

- The Minecraft version, game settings and world seeds in `configs/game.yaml` are fixed. Seeds 13579 and 97531 were added later (CHANGELOG §31); the first three are unchanged.
- The runner records a **code fingerprint** (a hash of `agent/`, `bot/src/` and `configs/game.yaml`) with every experiment. Configurations are only comparable at the same fingerprint, so any code change means rerunning the experiments it affects. The final results use `5d25f973fde7` (3 original seeds) and `9df38159e570` (the 2 added seeds; the only difference is the seed list).
- Every run logs its model, settings, seed and every LLM call.
- Document every change, with its reason and its effect on results, in `CHANGELOG.md`.
