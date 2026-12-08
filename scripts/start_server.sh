#!/usr/bin/env bash
# Owner: A — starts the Minecraft server from server/ using settings in configs/game.yaml
#
# Usage: ./scripts/start_server.sh [seed_index]
#   seed_index picks one of world_seeds in configs/game.yaml (0 to 4; default 0).
#   Each seed gets its own world folder, so worlds never mix.
#   Port comes from MC_PORT in .env (default 25565).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONFIG="$ROOT/configs/game.yaml"
SEED_INDEX="${1:-0}"

# Read a top-level "key: value" from game.yaml (strips quotes and trailing comments).
cfg() {
  sed -n "s/^$1:[[:space:]]*//p" "$CONFIG" | sed 's/[[:space:]]*#.*$//; s/^"//; s/"$//'
}

VERSION="$(cfg minecraft_version)"
DIFFICULTY="$(cfg difficulty)"
GAMEMODE="$(cfg gamemode)"
ONLINE_MODE="$(cfg online_mode)"
SEEDS="$(cfg world_seeds | tr -d '[] ')"
IFS=',' read -r -a SEED_LIST <<< "$SEEDS"
if (( SEED_INDEX < 0 || SEED_INDEX >= ${#SEED_LIST[@]} )); then
  echo "seed_index must be 0..$(( ${#SEED_LIST[@]} - 1 ))" >&2
  exit 1
fi
SEED="${SEED_LIST[$SEED_INDEX]}"

MC_PORT=25565
if [[ -f "$ROOT/.env" ]]; then
  ENV_PORT="$(sed -n 's/^MC_PORT=\([0-9]*\).*/\1/p' "$ROOT/.env")"
  [[ -n "$ENV_PORT" ]] && MC_PORT="$ENV_PORT"
fi

JAR="$ROOT/server/server-$VERSION.jar"
if [[ ! -f "$JAR" ]]; then
  echo "Missing $JAR — download the $VERSION server jar into server/." >&2
  exit 1
fi

cd "$ROOT/server"

# You accept Mojang's EULA (https://aka.ms/MinecraftEULA) by running this server.
echo "eula=true" > eula.txt

# Regenerated on every start so it always matches configs/game.yaml.
cat > server.properties <<EOF
online-mode=$ONLINE_MODE
difficulty=$DIFFICULTY
gamemode=$GAMEMODE
level-seed=$SEED
level-name=world-seed$SEED
server-port=$MC_PORT
enable-command-block=false
spawn-protection=0
max-players=10
view-distance=8
simulation-distance=8
motd=CraftMind ($VERSION, seed $SEED)
EOF

echo "Starting Minecraft $VERSION | seed $SEED | difficulty $DIFFICULTY | port $MC_PORT"
exec java -Xms1G -Xmx2G -jar "$JAR" nogui
