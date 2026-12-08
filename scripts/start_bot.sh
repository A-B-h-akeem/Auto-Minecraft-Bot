#!/usr/bin/env bash
# Owner: A — runs the bot + bridge inside the Docker sandbox.
#
# Usage: ./scripts/start_bot.sh [--build]
#   --build   rebuild the image first (do this after changing bot/src)
# Ports come from .env: MC_PORT (Minecraft server on this machine), BOT_BRIDGE_PORT (agent -> bridge).
# The bridge is published on 127.0.0.1 only. Stop with Ctrl+C or: docker stop craftmind-bot-<BOT_BRIDGE_PORT>
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE=craftmind-sandbox

envval() { [[ -f "$ROOT/.env" ]] && sed -n "s/^$1=\([^ #]*\).*/\1/p" "$ROOT/.env" || true; }
MC_PORT="$(envval MC_PORT)"; MC_PORT="${MC_PORT:-25565}"
BRIDGE_PORT="$(envval BOT_BRIDGE_PORT)"; BRIDGE_PORT="${BRIDGE_PORT:-3000}"
# The world the server is running (level-name), so remembered blocks are never reused in another world.
WORLD_TAG="$(sed -n 's/^level-name=//p' "$ROOT/server/server.properties" 2>/dev/null || true)"; WORLD_TAG="${WORLD_TAG:-unknown}"
STATE_DIR="$ROOT/logs/bot_state"; mkdir -p "$STATE_DIR"

if [[ "${1:-}" == "--build" ]] || ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  docker build -f "$ROOT/sandbox/Dockerfile" -t "$IMAGE" "$ROOT"
fi

echo "Bot sandbox: Minecraft on host port $MC_PORT, bridge on http://127.0.0.1:$BRIDGE_PORT"

# Security:
#   --read-only, tmpfs /tmp     generated code can't modify the image or persist files
#   --cap-drop ALL, no-new-privileges, non-root user (set in the Dockerfile)
#   --memory/--cpus/--pids-limit  a runaway program can't take down the laptop
#   mounts are read-only except logs/bot_state (the bot's remembered blocks); :z sets the SELinux label
#   host.docker.internal        reaches the Minecraft server running on this machine
# --stop-timeout so the bot has time to save its memory when stopped
exec docker run --rm --init --stop-timeout 10 \
  --name "craftmind-bot-$BRIDGE_PORT" \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=16m \
  --cap-drop ALL --security-opt no-new-privileges \
  --memory 1g --memory-swap 1g --cpus 2 --pids-limit 256 \
  --add-host host.docker.internal:host-gateway \
  -p "127.0.0.1:$BRIDGE_PORT:3000" \
  -e MC_HOST=host.docker.internal -e MC_PORT="$MC_PORT" \
  -e BOT_BRIDGE_PORT=3000 -e BRIDGE_HOST=0.0.0.0 \
  -e BOT_STATE_DIR=/app/state -e WORLD_TAG="$WORLD_TAG" -e BODY_DEBUG="${BODY_DEBUG:-}" \
  -v "$STATE_DIR:/app/state:rw,z" \
  -v "$ROOT/configs/game.yaml:/app/configs/game.yaml:ro,z" \
  -v "$ROOT/skills/library:/app/skills/library:ro,z" \
  "$IMAGE"
