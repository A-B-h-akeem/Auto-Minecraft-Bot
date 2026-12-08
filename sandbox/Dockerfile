# Owner: A
# Container that runs the bot so LLM-generated code cannot touch the host.
#
# Build from the repo root (the context needs bot/):
#   docker build -f sandbox/Dockerfile -t craftmind-sandbox .
# Run with ./scripts/start_bot.sh, which adds the security flags and mounts.

# Node 22.23.1 (same as the dev machine), pinned by digest so the image never changes under us.
FROM node:22.23.1-bookworm-slim@sha256:6c74791e557ce11fc957704f6d4fe134a7bc8d6f5ca4403205b2966bd488f6b3

ENV NODE_ENV=production
WORKDIR /app/bot

# Exact dependency versions from the lockfile.
COPY bot/package.json bot/package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force

COPY bot/src ./src

# configs/game.yaml and skills/library/ are mounted read-only at run time.
RUN mkdir -p /app/configs /app/skills/library

# Unprivileged user (built into the node image). The code can't write to the image either:
# start_bot.sh runs it with --read-only.
USER node

EXPOSE 3000
CMD ["node", "src/index.js"]
