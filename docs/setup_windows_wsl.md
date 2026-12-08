# Windows setup (WSL2)

CraftMind runs on Windows inside **WSL2** (a real Linux, Ubuntu, running in Windows), with **no code changes**. Everything (the Minecraft server, Docker, Ollama and the agent) runs inside Ubuntu, exactly as on the Fedora laptop (`docs/setup_fedora.md`).

Native Windows (PowerShell, no WSL) is **not supported**. The scripts are bash, the runner calls `scripts/*.sh`, `.venv/bin/python` and `pkill`, and it stops the agent with SIGTERM.

Not yet tested on a Windows machine: if a step fails, note it here.

## What you need

- Windows 10 22H2 or Windows 11, with virtualization on in the BIOS (it usually is).
- An Nvidia GPU with at least 4 GB of memory and a current **Windows** Nvidia driver (the model runs on the GPU). Don't install a Linux Nvidia driver inside WSL: the Windows driver provides the GPU to WSL.
- 16 GB RAM recommended. A run uses about 2 GB for Minecraft, 1 GB for the bot container, about 3 GB for Ollama, plus the agent.
- About 15 GB of free disk space.

## 1. Install WSL2 and Ubuntu

In PowerShell **as administrator**:

```powershell
wsl --install -d Ubuntu-24.04
```

Restart when asked, open "Ubuntu" from the Start menu and create a Linux user. Check that it's WSL **2**:

```powershell
wsl -l -v        # VERSION must be 2
```

**Give WSL enough memory.** By default it gets half of Windows' RAM. Create `C:\Users\<you>\.wslconfig`:

```ini
[wsl2]
memory=10GB
swap=4GB
```

Then run `wsl --shutdown` in PowerShell and open Ubuntu again.

**Turn on systemd** (Docker and Ollama run as services). In Ubuntu, check that `/etc/wsl.conf` contains:

```ini
[boot]
systemd=true
```

It's on by default in new Ubuntu installs. If you add it, run `wsl --shutdown` again.

## 2. Put the project in the Linux filesystem

Work in your Linux home folder (`~/craftmind`), **not** under `/mnt/c/...`. Files on the Windows drive are very slow from WSL, and every run deletes and regenerates a Minecraft world.

```bash
cd ~
git clone <repo-url> craftmind     # or copy the folder in: cp -r /mnt/c/Users/<you>/craftmind ~/craftmind
cd ~/craftmind
```

Windows can still open these files at `\\wsl$\Ubuntu-24.04\home\<user>\craftmind` (e.g. in VS Code with the WSL extension).

## 3. Packages

The Fedora script (`scripts/setup_fedora.sh`) uses `dnf` and won't work on Ubuntu. Install the same packages with `apt`:

```bash
sudo apt update
sudo apt install -y git curl ca-certificates openjdk-21-jre-headless
```

- **Java:** Minecraft 1.21.1 needs Java 21 or newer (the Fedora laptop uses 25; 21 is fine). Check with `java -version`.

- **Node.js 22** (the dev machine has 22.23.1). The agent runs `node --check` on every generated program. If `node` is missing, that check is **skipped silently**, so runs would differ from ours. Ubuntu's own `nodejs` package is too old, so use NodeSource:

  ```bash
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
  sudo apt install -y nodejs
  node -v     # v22.x
  ```

- **Python 3.14** (the versions in `agent/requirements.txt` are pinned for it; Ubuntu 24.04 ships 3.12). Use the deadsnakes PPA:

  ```bash
  sudo add-apt-repository -y ppa:deadsnakes/ppa
  sudo apt install -y python3.14 python3.14-venv
  python3.14 -m venv .venv
  .venv/bin/pip install -r agent/requirements.txt
  ```

  `uv` works too: `uv venv --python 3.14 .venv && uv pip install -r agent/requirements.txt`. The scripts only need `.venv/bin/python` to exist.

## 4. Docker (inside Ubuntu)

Install **Docker Engine inside Ubuntu**, from Docker's official repo. It then behaves exactly as on Fedora (`--add-host host.docker.internal:host-gateway`, ports on `127.0.0.1`).

```bash
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin
sudo usermod -aG docker $USER
```

Close Ubuntu, run `wsl --shutdown` in PowerShell, reopen Ubuntu, then check with `docker run --rm hello-world`.

**Using Docker Desktop instead** (turn on Settings → Resources → WSL integration for Ubuntu) should also work, but it's less tested. Don't install both: Docker Desktop replaces the `docker` command inside WSL. If the bot can't reach the server with Docker Desktop, it's `host.docker.internal`: with Docker Desktop that name points at Windows, not at Ubuntu.

The `:z` on the mounts in `scripts/start_bot.sh` is for SELinux on Fedora; Ubuntu doesn't use SELinux, and Docker ignores it there.

## 5. Ollama (inside Ubuntu, on the GPU)

```bash
nvidia-smi            # must show the GPU (it comes from the Windows driver)
curl -fsSL https://ollama.com/install.sh | sh
```

The installer creates an `ollama` systemd service that runs as the `ollama` user. That's fine here: pull the model with the service running.

```bash
ollama pull qwen3:4b-instruct
ollama run qwen3:4b-instruct "say hi"      # first answer takes ~10–30 s (loading)
ollama ps                                  # PROCESSOR should say GPU
```

If `ollama ps` shows CPU, the model isn't on the GPU and runs will be several times slower: check `nvidia-smi` and the Windows driver.

Don't use the Windows Ollama app at the same time. With WSL's default networking, `localhost:11434` inside Ubuntu doesn't reach Windows, and two Ollamas would fight over the GPU's 4 GB.

## 6. Project files that aren't in git

- **The server jar:** download the Minecraft **1.21.1** server jar from minecraft.net (Java Edition server) into `server/` as `server/server-1.21.1.jar`. Running the server accepts Mojang's EULA (`start_server.sh` writes `eula.txt`).
- **`.env`:** `cp .env.example .env`. On Fedora we use `BOT_BRIDGE_PORT=3100`, because 3000 was taken; any free port works.

## 7. Check that it works

```bash
.venv/bin/python -m pytest -q                                         # unit tests
./scripts/run.sh configs/experiments/full.yaml --seeds 12345 --budget 5
```

The second command builds the bot image the first time (a few minutes), starts the server and the bot, runs 5 attempts and stops everything. Results go in `eval/results/<timestamp>_full/` and logs in `logs/`.

## Long runs on Windows

- **Windows sleep stops everything.** Set Power → Sleep to "Never" while running (plugged in), or the run freezes mid-attempt.
- **Keep an Ubuntu window open.** WSL can shut its Linux down a little while after the last window closes, which kills background runs, even ones started with `setsid nohup`. Start long runs as on Fedora, but leave the window open:

  ```bash
  setsid nohup ./scripts/run_queue.sh > queue.log 2>&1 < /dev/null &
  ```

- **Windows Update restarts** will kill a run. Pause updates for the run's duration.
- **Antivirus:** if Defender scans the WSL disk heavily, world generation slows down. Usually not needed, but excluding the WSL distro folder helps if runs are much slower than expected.

## Results won't match ours exactly

Same code, but a different machine (GPU, CPU, Ollama version) changes LLM timing and, a little, the model's outputs. Runs on Windows are new runs, not copies of the 40 in `eval/results/analysis-final/`. That's fine for a demo. For the report, keep all configurations on one machine, and note it in CHANGELOG.md if you add runs from another one.
