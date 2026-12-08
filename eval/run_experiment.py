"""Owner: C

Runs one experiment config across its seeds with a fixed attempt budget.

  ./scripts/run.sh configs/experiments/full.yaml --budget 150
  ./scripts/run.sh configs/experiments/full.yaml --budget 150 --seeds 12345 --max-minutes 60
  ./scripts/run.sh configs/experiments/full.yaml --budget 150 --dry-run       # print what it would do

For every seed (one "run"):
  1. stop the bot and the Minecraft server,
  2. reset: delete server/world-seed<seed>/ (a world this runner did not create is moved to backups/
     instead), empty skills/library/, delete the bot's memory of that world,
  3. start the server (fresh world from the seed) and the bot sandbox, and wait until both are ready,
  4. run the agent (python -m agent.main) with the budget, stopping it after --max-minutes,
  5. save the skills it learned in its log folder and append a row to eval/results/<experiment>/runs.jsonl.

reset_world (docs/interface.md §6):
  per_run   one fresh world per seed; the curriculum (or a --task) runs in it from an empty inventory.
  per_task  every task in its own fresh world. Needs a task list: `tasks:` in the config or --task.

Ollama must already be running (`ollama serve`). The runner manages the server and the bot itself, and
refuses to start if they are already running (stop them first, or pass --takeover).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SERVER_DIR = ROOT / "server"
SKILLS_DIR = ROOT / "skills" / "library"
BOT_STATE = ROOT / "logs" / "bot_state"
RESULTS = ROOT / "eval" / "results"
MARKER = ".craftmind_runner"  # in every world the runner creates, so it knows it may delete it
PY = sys.executable


# ---- helpers -------------------------------------------------------------------

def env_value(key: str, default: str) -> str:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].split("#")[0].strip() or default
    return os.environ.get(key, default)


MC_PORT = int(env_value("MC_PORT", "25565"))
BRIDGE_PORT = int(env_value("BOT_BRIDGE_PORT", "3000"))
BOT_CONTAINER = f"craftmind-bot-{BRIDGE_PORT}"


def log(msg: str) -> None:
    print(f"[runner {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def http_json(url: str, timeout: float = 3):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def code_fingerprint() -> str:
    """Hash of the code and settings that decide behaviour, so results can be matched to a code version."""
    h = hashlib.sha256()
    paths = sorted(p for d in ("agent", "bot/src") for p in (ROOT / d).rglob("*")
                   if p.is_file() and p.suffix in (".py", ".js")) + [ROOT / "configs" / "game.yaml"]
    for p in paths:
        h.update(str(p.relative_to(ROOT)).encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


# ---- server and bot ------------------------------------------------------------

class Server:
    """The Minecraft server, started with scripts/start_server.sh; its console is our stdin pipe."""

    def __init__(self, seed_index: int, log_path: Path):
        self.seed_index = seed_index
        self.log_path = log_path
        self.proc: subprocess.Popen | None = None
        self.ready = threading.Event()

    def start(self, timeout: float = 180) -> None:
        out = open(self.log_path, "a")
        self.proc = subprocess.Popen([str(ROOT / "scripts" / "start_server.sh"), str(self.seed_index)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, cwd=ROOT)

        def pump():
            for line in self.proc.stdout:
                out.write(line)
                out.flush()
                if "Done (" in line and "For help" in line:
                    self.ready.set()
        threading.Thread(target=pump, daemon=True).start()
        if not self.ready.wait(timeout):
            raise RuntimeError(f"server did not start within {timeout}s (see {self.log_path})")

    def command(self, cmd: str) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.stdin.write(cmd + "\n")
            self.proc.stdin.flush()

    def stop(self, timeout: float = 60) -> None:
        if not self.proc:
            return
        if self.proc.poll() is None:
            self.command("stop")
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc = None


class Bot:
    """The bot sandbox (scripts/start_bot.sh). The world tag comes from server.properties, so start it after the server."""

    def __init__(self, log_path: Path):
        self.log_path = log_path
        self.proc: subprocess.Popen | None = None

    def start(self, build: bool, timeout: float = 240) -> None:
        cmd = [str(ROOT / "scripts" / "start_bot.sh")] + (["--build"] if build else [])
        self.proc = subprocess.Popen(cmd, stdout=open(self.log_path, "a"), stderr=subprocess.STDOUT, cwd=ROOT)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"bot sandbox exited early (see {self.log_path})")
            try:
                if http_json(f"http://127.0.0.1:{BRIDGE_PORT}/health").get("connected"):
                    return
            except Exception:
                pass
            time.sleep(2)
        raise RuntimeError(f"bot did not connect within {timeout}s (see {self.log_path})")

    def stop(self) -> None:
        subprocess.run(["docker", "stop", "-t", "10", BOT_CONTAINER], capture_output=True)
        if self.proc:
            try:
                self.proc.wait(30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None


# ---- resets --------------------------------------------------------------------

def reset_world(seed: int, exp_id: str, dry: bool) -> str:
    world = SERVER_DIR / f"world-seed{seed}"
    what = []
    if world.exists():
        if (world / MARKER).exists():
            what.append(f"delete {world.relative_to(ROOT)}")
            if not dry:
                shutil.rmtree(world)
        else:
            dest = ROOT / "backups" / f"before-{exp_id}" / world.name
            what.append(f"move {world.relative_to(ROOT)} (not made by the runner) to {dest.relative_to(ROOT)}")
            if not dry:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(world), dest)
    memory = BOT_STATE / f"memory-world-seed{seed}.json"
    if memory.exists():
        what.append(f"delete {memory.relative_to(ROOT)}")
        if not dry:
            memory.unlink()
    return "; ".join(what) or "nothing to reset"


def clear_skills(exp_id: str, dry: bool) -> str:
    files = [p for p in SKILLS_DIR.glob("*") if p.name != "index.json"]
    index = SKILLS_DIR / "index.json"
    has_skills = files or (index.exists() and json.loads(index.read_text() or "{}"))
    if not has_skills:
        return "skill library already empty"
    dest = ROOT / "backups" / f"before-{exp_id}" / "skills"
    if not dry:
        dest.mkdir(parents=True, exist_ok=True)
        for p in SKILLS_DIR.glob("*"):
            shutil.move(str(p), dest / p.name)
        index.write_text("{}\n")
    return f"moved {len(files)} skill files to {dest.relative_to(ROOT)}"


def reset_skills_between_runs(dry: bool) -> None:
    """Between runs of the same experiment the previous run's skills were already saved in its log folder."""
    if dry:
        return
    for p in SKILLS_DIR.glob("*"):
        p.unlink()
    (SKILLS_DIR / "index.json").write_text("{}\n")


def mark_world(seed: int) -> None:
    world = SERVER_DIR / f"world-seed{seed}"
    if world.exists():
        (world / MARKER).write_text(f"created by eval/run_experiment.py at {time.strftime('%Y-%m-%dT%H:%M:%S')}\n")


# ---- one agent run ----------------------------------------------------------------

def run_agent(config: Path, seed: int, budget: int, run_id: str, task: str | None, max_minutes: float,
              console: Path) -> dict:
    cmd = [PY, "-u", "-m", "agent.main", "--config", str(config), "--seed", str(seed),
           "--budget", str(budget), "--run-id", run_id]
    if task:
        cmd += ["--task", task]
    started = time.time()
    with open(console, "a") as out:
        proc = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, cwd=ROOT)
        stopped = False
        try:
            proc.wait(max_minutes * 60)
        except subprocess.TimeoutExpired:
            # Graceful: the agent stops after the program that is running and writes its summary.
            log(f"  time limit ({max_minutes} min): asking the agent to stop")
            stopped = True
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(180)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    summary_path = ROOT / "logs" / run_id / "summary.json"
    summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    return {"exit_code": proc.returncode, "time_limited": stopped, "minutes": round((time.time() - started) / 60, 1),
            "summary": summary}


def save_skills(run_id: str) -> int:
    dest = ROOT / "logs" / run_id / "skills"
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    for p in SKILLS_DIR.glob("*"):
        shutil.copy2(p, dest / p.name)
        n += p.suffix == ".js"
    return n


# ---- main ----------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run one experiment config across seeds.")
    ap.add_argument("config", help="configs/experiments/<name>.yaml")
    ap.add_argument("--budget", type=int, help="attempt budget per run (default: attempt_budget in the config)")
    ap.add_argument("--seeds", help="comma-separated subset of the config's seeds")
    ap.add_argument("--task", help="run this task instead of the curriculum, e.g. '1 iron_pickaxe'")
    ap.add_argument("--max-minutes", type=float, default=90, help="wall-clock limit per run (default 90)")
    ap.add_argument("--name", help="experiment folder name (default: <time>_<config name>)")
    ap.add_argument("--no-build", action="store_true", help="don't rebuild the bot image first")
    ap.add_argument("--takeover", action="store_true", help="stop a server/bot that is already running")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    args = ap.parse_args(argv)

    config = Path(args.config).resolve()
    cfg = yaml.safe_load(config.read_text())
    game = yaml.safe_load((ROOT / "configs" / "game.yaml").read_text())
    game_seeds = [int(s) for s in game["world_seeds"]]
    seeds = [int(s) for s in (args.seeds.split(",") if args.seeds else cfg.get("seeds", game_seeds))]
    unknown = [s for s in seeds if s not in game_seeds]
    if unknown:
        ap.error(f"seeds {unknown} are not in configs/game.yaml world_seeds {game_seeds}")
    budget = args.budget or (None if cfg.get("attempt_budget") in (None, "TODO") else int(cfg["attempt_budget"]))
    if not budget:
        ap.error("no attempt budget: set attempt_budget in the config or pass --budget")
    todo = [k for k, v in cfg.items() if v == "TODO" and k != "attempt_budget"]
    if todo:
        ap.error(f"the config still has TODO values: {todo}")
    reset_mode = cfg.get("reset_world", "per_run")
    tasks = [args.task] if args.task else list(cfg.get("tasks") or [])
    if reset_mode == "per_task" and not tasks:
        ap.error("reset_world: per_task needs a task list (tasks: in the config, or --task)")
    jobs = [(seed, t) for seed in seeds for t in (tasks if reset_mode == "per_task" else [args.task])]

    exp_id = args.name or f"{time.strftime('%Y%m%d-%H%M%S')}_{cfg.get('name', config.stem)}"
    out_dir = RESULTS / exp_id
    fingerprint = code_fingerprint()
    log(f"experiment {exp_id}: {config.relative_to(ROOT)}, seeds {seeds}, budget {budget}, reset {reset_mode}, "
        f"{len(jobs)} run(s), max {args.max_minutes} min each, code {fingerprint}")

    if args.dry_run:
        log("dry run: " + clear_skills(exp_id, dry=True))
        for i, (seed, task) in enumerate(jobs, 1):
            log(f"run {i}: seed {seed}{' task ' + task if task else ' curriculum'}: " + reset_world(seed, exp_id, dry=True))
        return 0

    try:
        tags = http_json("http://127.0.0.1:11434/api/tags")
    except Exception:
        log("Ollama is not reachable on localhost:11434: start it with `ollama serve`")
        return 2
    if port_open(MC_PORT) or port_open(BRIDGE_PORT):
        if not args.takeover:
            log(f"a server (port {MC_PORT}) or bot (port {BRIDGE_PORT}) is already running. Stop it, or pass --takeover.")
            return 2
        log("taking over: stopping the running bot and server")
        subprocess.run(["docker", "stop", "-t", "10", BOT_CONTAINER], capture_output=True)
        subprocess.run(["pkill", "-f", "server-.*\\.jar nogui"], capture_output=True)
        for _ in range(60):
            if not port_open(MC_PORT):
                break
            time.sleep(1)

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "experiment.json").write_text(json.dumps({
        "experiment": exp_id, "config_file": str(config.relative_to(ROOT)), "config": cfg, "game": game,
        "seeds": seeds, "budget": budget, "reset_world": reset_mode, "tasks": tasks, "max_minutes": args.max_minutes,
        "code_fingerprint": fingerprint, "models": [m["name"] for m in tags.get("models", [])],
        "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }, indent=2))
    log(clear_skills(exp_id, dry=False))

    built = args.no_build
    for i, (seed, task) in enumerate(jobs, 1):
        label = f"seed{seed}" + (f"_task{tasks.index(task) + 1}" if reset_mode == "per_task" else "")
        run_id = f"{exp_id}_{label}"
        log(f"run {i}/{len(jobs)}: {run_id}" + (f" ({task})" if task else ""))
        reset_skills_between_runs(dry=False)
        log("  reset: " + reset_world(seed, exp_id, dry=False))
        server = Server(game_seeds.index(seed), out_dir / f"{label}_server.log")
        bot = Bot(out_dir / f"{label}_bot.log")
        row = {"run": i, "run_id": run_id, "seed": seed, "task": task, "budget": budget}
        try:
            server.start()
            mark_world(seed)
            bot.start(build=not built)
            built = True
            obs = http_json(f"http://127.0.0.1:{BRIDGE_PORT}/observe", timeout=15)
            row["start"] = {"position": obs.get("position"), "inventory": obs.get("inventory"), "biome": obs.get("biome")}
            if obs.get("inventory"):
                raise RuntimeError(f"the bot did not start with an empty inventory: {obs['inventory']}")
            log(f"  ready: spawned at {obs.get('position')} in {obs.get('biome')}; agent running")
            res = run_agent(config, seed, budget, run_id, task, args.max_minutes, out_dir / f"{label}_agent.log")
            row |= res
            row["skills_saved"] = save_skills(run_id)
            s = res["summary"]
            log(f"  done: {s.get('tasks_succeeded', '?')}/{s.get('tasks', '?')} tasks, "
                f"{s.get('attempts_used', '?')}/{budget} attempts, {res['minutes']} min, "
                f"stop: {s.get('stop_reason', 'agent exited with code ' + str(res['exit_code']))}")
        except Exception as e:  # one broken run must not stop the experiment
            row["error"] = str(e)
            log(f"  run failed: {e}")
        finally:
            bot.stop()
            server.stop()
            with open(out_dir / "runs.jsonl", "a") as f:
                f.write(json.dumps(row, default=str) + "\n")
    reset_skills_between_runs(dry=False)  # each run's skills are saved in its log folder
    log(f"experiment finished: results in {out_dir.relative_to(ROOT)}/runs.jsonl")
    return 0


if __name__ == "__main__":
    sys.exit(main())
