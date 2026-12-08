# Fedora setup notes

## Packages
- Java (headless OpenJDK) for the Minecraft server — check which Java version your chosen Minecraft version needs.
- Node.js + npm for Mineflayer.
- Python 3 + venv for the agent.
- Docker Engine (`docker-ce`, from Docker's official repo) for the sandbox. `./scripts/start_bot.sh --build` builds and runs it
  (the build context is the repo root, so by hand it is `docker build -f sandbox/Dockerfile -t craftmind-sandbox .`).
  Don't install `podman-docker`: it swaps the `docker` command for Podman.

## Sandbox
- The bot runs as an unprivileged user in a read-only container with no capabilities, 1 GB RAM, 2 CPUs and 256 processes.
  It sees only the bot code, `configs/game.yaml` and `skills/library/` (both mounted read-only), never `.env` or your home folder.
- It reaches the Minecraft server through `host.docker.internal`, and the bridge is published on `127.0.0.1` only.
- Not blocked: network access. Code that escapes the bridge's restrictions could make outgoing connections, including to services on this
  laptop (e.g. Ollama on port 11434). That's acceptable for a single-laptop project. Tightening it needs firewall rules on the Docker bridge.

## Fedora-specific gotchas
- **SELinux:** when mounting folders into a Docker container, add `:Z` to the volume, e.g. `-v ./bot:/app:Z`, or the container may not be able to read them.
- **Docker permissions:** if `docker` says "permission denied" on `/var/run/docker.sock`, your user isn't in the `docker` group yet. Log out and back in after running the setup script.
- **Firewall:** if teammates' bots connect to a server on another laptop, open the port:
  `sudo firewall-cmd --add-port=25565/tcp --permanent && sudo firewall-cmd --reload`
- **Parallel runs:** each run needs its own server on its own port; set them in `.env`.
- **Viewing the bot:** use Mineflayer's browser viewer (prismarine-viewer); no Minecraft account needed.

## Local model (Ollama)
- The agent uses `qwen3:4b-instruct` (2.5 GB, fits the 4 GB laptop GPU; ~25 tokens/s). `qwen3:4b` (thinking) and
  `qwen2.5:7b` (too big for the GPU, ~8 tokens/s) were tested and are not usable for this.
- Run `ollama serve` **as your user**: the system `ollama.service` runs as the `ollama` user with its own model folder,
  so it doesn't see the models in `~/.ollama/models`. Stop it first if it's running (`sudo systemctl stop ollama`).
- The client keeps the model loaded for 30 minutes (`keep_alive`), so only the first call pays the ~10–30 s load time.
