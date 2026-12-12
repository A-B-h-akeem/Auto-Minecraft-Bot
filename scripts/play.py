"""One command to play on Windows (or anywhere with Docker): Minecraft server + bot sandbox + agent.

  python scripts/play.py                                   # continue in seed 0's world, 40 programs
  python scripts/play.py --task "1 stone_pickaxe" --fresh  # one task in a fresh world
  python scripts/play.py --config configs/experiments/efficient.yaml --budget 150 --seed-index 2

Needs: server/server-<version>.jar, Docker running, Ollama running, and `pip install PyYAML`.
Java 21+: from --java, JAVA_HOME, or the runtime the Minecraft launcher (also TLauncher) installed.
The server only listens on this PC (127.0.0.1). To watch, join localhost from Minecraft <version>.
Running it starts a Minecraft server, so you accept Mojang's EULA (https://aka.ms/MinecraftEULA).

Each world has its own folder, server/play-<version>-seed<seed>/, apart from the experiment runner's; --fresh only
deletes that. Several can run at once: give each its own --seed-index, --port and --bridge-port.
Everything it started is stopped at the end (or on Ctrl+C).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "server"
STATE = ROOT / "logs" / "bot_state"
IMAGE = "craftmind-sandbox"


def say(msg: str) -> None:
    print(f"[play {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def find_java(given: str | None) -> str:
    exe = "java.exe" if os.name == "nt" else "java"
    places = [given, os.environ.get("JAVA_HOME") and str(Path(os.environ["JAVA_HOME"]) / "bin" / exe)]
    launcher = Path(os.environ.get("APPDATA", "")) / ".minecraft" / "runtime"
    if launcher.is_dir():
        places += sorted(map(str, launcher.rglob(exe)))
    places.append(shutil.which("java"))
    for p in filter(None, places):
        try:
            text = subprocess.run([p, "-version"], capture_output=True, text=True).stderr
            if int(text.split('"')[1].split(".")[0]) >= 21:
                return p
        except (OSError, IndexError, ValueError):
            continue
    raise SystemExit("No Java 21+ found: install it, or pass --java <path to java>")


def wait_for(what: str, check, seconds: float, proc: subprocess.Popen) -> None:
    end = time.time() + seconds
    while time.time() < end:
        if proc.poll() is not None:
            raise SystemExit(f"{what} stopped early (exit code {proc.returncode}); see logs/play/")
        try:
            if check():
                return
        except Exception:
            pass
        time.sleep(1)
    raise SystemExit(f"{what} was not ready within {seconds:.0f} s; see logs/play/")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed-index", type=int, default=0, help="which of configs/game.yaml's world_seeds")
    ap.add_argument("--fresh", action="store_true", help="delete this seed's play world first")
    ap.add_argument("--port", type=int, default=25575, help="Minecraft port (not 25565, so it can't clash with your own world)")
    ap.add_argument("--bridge-port", type=int, default=3055)
    ap.add_argument("--memory", default="1536M", help="server memory")
    ap.add_argument("--java")
    ap.add_argument("--mc-version", help="another Minecraft version, e.g. 1.21.11 to watch from a client of that version")
    ap.add_argument("--build", action="store_true", help="rebuild the bot image (after changing bot/src)")
    ap.add_argument("--watch-seconds", type=int, default=0, help="keep the world open this long after the agent ends")
    ap.add_argument("agent", nargs=argparse.REMAINDER, help="the rest goes to agent.main")
    args, rest = ap.parse_known_args()
    agent_args = rest + args.agent

    game = yaml.safe_load((ROOT / "configs" / "game.yaml").read_text(encoding="utf-8"))
    version = args.mc_version or str(game["minecraft_version"])
    seed = int(game["world_seeds"][args.seed_index])
    jar = SERVER / f"server-{version}.jar"
    if not jar.exists():
        raise SystemExit(f"Missing {jar}: download the {version} server jar first")
    java = find_java(args.java)
    container = f"craftmind-bot-play-{args.bridge_port}"
    STATE.mkdir(parents=True, exist_ok=True)
    (ROOT / "skills" / "library").mkdir(parents=True, exist_ok=True)

    world = f"play-{version}-seed{seed}"
    out = ROOT / "logs" / "play" / world  # server.log and bot.log
    out.mkdir(parents=True, exist_ok=True)
    if args.fresh:
        shutil.rmtree(SERVER / world, ignore_errors=True)
        (STATE / f"memory-{world}.json").unlink(missing_ok=True)
    home = SERVER / world
    home.mkdir(exist_ok=True)
    (home / "eula.txt").write_text("eula=true\n")
    (home / "server.properties").write_text("\n".join([
        f"online-mode={str(game['online_mode']).lower()}", f"difficulty={game['difficulty']}", f"gamemode={game['gamemode']}",
        f"level-seed={seed}", "level-name=world", f"server-port={args.port}", "server-ip=127.0.0.1",
        "spawn-protection=0", "max-players=5", "view-distance=8", "simulation-distance=8",
        f"motd=CraftMind ({version}, seed {seed})"]) + "\n")

    server = bot = None
    ready = threading.Event()
    try:
        say(f"server {version}, seed {seed}, port {args.port}")
        server = subprocess.Popen([java, "-Xms512M", f"-Xmx{args.memory}", f"-DbundlerRepoDir={SERVER}", "-jar", str(jar), "nogui"], cwd=home,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                  encoding="utf-8", errors="replace")

        def pump():
            with open(out / "server.log", "w", encoding="utf-8") as f:
                for line in server.stdout:
                    f.write(line)
                    f.flush()
                    if "Done (" in line:
                        ready.set()
        threading.Thread(target=pump, daemon=True).start()
        wait_for("the server", ready.is_set, 240, server)

        if args.build or subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode:
            say("building the bot image")
            subprocess.run(["docker", "build", "-q", "-f", "sandbox/Dockerfile", "-t", IMAGE, "."], cwd=ROOT, check=True)
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        # The same sandbox as scripts/start_bot.sh: LLM-written code only ever runs in here.
        bot = subprocess.Popen(
            ["docker", "run", "--rm", "--init", "--stop-timeout", "10", "--name", container, "--read-only",
             "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
             "--memory", "1g", "--memory-swap", "1g", "--cpus", "2", "--pids-limit", "256",
             "--add-host", "host.docker.internal:host-gateway", "-p", f"127.0.0.1:{args.bridge_port}:3000",
             "-e", "MC_HOST=host.docker.internal", "-e", f"MC_PORT={args.port}", "-e", "BOT_BRIDGE_PORT=3000",
             "-e", "BRIDGE_HOST=0.0.0.0", "-e", "BOT_STATE_DIR=/app/state", "-e", f"WORLD_TAG={world}", "-e", f"MC_VERSION={version}",
             "-v", f"{STATE}:/app/state:rw", "-v", f"{ROOT / 'configs' / 'game.yaml'}:/app/configs/game.yaml:ro",
             "-v", f"{ROOT / 'skills' / 'library'}:/app/skills/library:ro", IMAGE],
            stdout=open(out / "bot.log", "w", encoding="utf-8"), stderr=subprocess.STDOUT)

        def connected():
            with urllib.request.urlopen(f"http://127.0.0.1:{args.bridge_port}/health", timeout=3) as r:
                return json.load(r).get("connected")
        wait_for("the bot", connected, 120, bot)
        say("the bot is in the world; starting the agent")
        env = {**os.environ, "BOT_BRIDGE_PORT": str(args.bridge_port), "MC_VERSION": version, "PYTHONUTF8": "1"}
        code = subprocess.run([sys.executable, "-u", "-m", "agent.main", "--seed", str(seed), *agent_args], cwd=ROOT, env=env).returncode
        if args.watch_seconds:
            say(f"keeping the world open for {args.watch_seconds} s")
            time.sleep(args.watch_seconds)
        return code
    except KeyboardInterrupt:
        say("stopping")
        return 130
    finally:
        if bot:
            subprocess.run(["docker", "stop", "-t", "10", container], capture_output=True)
        if server and server.poll() is None:
            try:
                server.stdin.write("stop\n")
                server.stdin.flush()
                server.wait(60)
            except (OSError, subprocess.TimeoutExpired):
                server.kill()


if __name__ == "__main__":
    sys.exit(main())
