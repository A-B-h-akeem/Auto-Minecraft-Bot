#!/usr/bin/env bash
# Owner: C — runs an experiment across its seeds (eval/run_experiment.py has all the options).
#
# Usage: ./scripts/run.sh configs/experiments/full.yaml --budget 150 [--seeds 12345] [--max-minutes 90] [--dry-run]
# Needs Ollama running (ollama serve). Starts and stops the Minecraft server and the bot itself.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
exec "$ROOT/.venv/bin/python" -u -m eval.run_experiment "$@"
