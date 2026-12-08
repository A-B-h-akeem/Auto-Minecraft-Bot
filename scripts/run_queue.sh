#!/usr/bin/env bash
# Runs experiment configs one after another. A config that fails is logged and the queue goes on.
#
# Usage: ./scripts/run_queue.sh [--seeds 13579,97531] [config ...]
#   With no configs: the 6 ablation/extension configs of §30 (about 18 h).
#   --seeds is passed to every run (a subset of world_seeds in configs/game.yaml).
#   A config written as name@seeds (e.g. ext_no_body_20s@12345,67890) uses those seeds instead.
#
# Launch so that closing a terminal can't stop it:
#   setsid nohup ./scripts/run_queue.sh ... > queue-$(date +%Y%m%d).log 2>&1 < /dev/null &
# Needs Ollama running (ollama serve).
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

SEEDS=""
if [[ "${1:-}" == "--seeds" ]]; then SEEDS="$2"; shift 2; fi
CONFIGS=("$@")
(( ${#CONFIGS[@]} )) || CONFIGS=(baseline no_curriculum no_self_correction no_skill_library ext_no_body ext_no_planner)

for item in "${CONFIGS[@]}"; do
  name="${item%%@*}"
  seeds="$SEEDS"; [[ "$item" == *@* ]] && seeds="${item#*@}"
  args=("configs/experiments/$name.yaml")
  [[ -n "$seeds" ]] && args+=(--seeds "$seeds")
  echo "[queue $(date +%H:%M:%S)] start $name${seeds:+ (seeds $seeds)}"
  if "$ROOT/scripts/run.sh" "${args[@]}"; then
    echo "[queue $(date +%H:%M:%S)] done $name"
  else
    echo "[queue $(date +%H:%M:%S)] FAILED $name (exit $?), going on"
  fi
done
echo "[queue $(date +%H:%M:%S)] all done"
