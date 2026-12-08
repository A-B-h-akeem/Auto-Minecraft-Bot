#!/usr/bin/env bash
# Installs system dependencies on Fedora. Review before running.
set -euo pipefail
sudo dnf install -y java-25-openjdk-headless nodejs npm python3 python3-pip git

# Docker Engine (docker-ce from Docker's official repo, not Podman)
if ! rpm -q docker-ce >/dev/null 2>&1; then
  # podman-docker provides a fake `docker` command and conflicts with docker-ce
  sudo dnf remove -y podman-docker || true
  sudo dnf install -y dnf-plugins-core
  sudo dnf config-manager addrepo --overwrite --from-repofile=https://download.docker.com/linux/fedora/docker-ce.repo
  sudo dnf install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
sudo systemctl enable --now docker
if ! id -nG "$USER" | grep -qw docker; then
  sudo usermod -aG docker "$USER"
  echo "Added $USER to the docker group. Log out and back in (or run: newgrp docker)."
fi

python3 -m venv .venv
echo "Done. Activate the venv with: source .venv/bin/activate"
echo "Check the Java version matches your pinned Minecraft version."
