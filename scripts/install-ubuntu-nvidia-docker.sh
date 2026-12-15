#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "[error] Please run as root: sudo $0"
  exit 1
fi

echo "[step] Updating apt metadata..."
apt-get update

echo "[step] Installing prerequisites..."
apt-get install -y --no-install-recommends \
  ca-certificates \
  curl \
  gnupg \
  lsb-release

echo "[step] Installing Docker CE repository key..."
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
chmod a+r /etc/apt/keyrings/docker.gpg

echo "[step] Configuring Docker CE apt repository..."
cat >/etc/apt/sources.list.d/docker.list <<REPO
deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu \
$(. /etc/os-release && echo "$VERSION_CODENAME") stable
REPO

echo "[step] Installing Docker Engine + Compose plugin..."
apt-get update
apt-get install -y --no-install-recommends \
  docker-ce \
  docker-ce-cli \
  containerd.io \
  docker-buildx-plugin \
  docker-compose-plugin

echo "[step] Enabling Docker service..."
systemctl enable docker
systemctl restart docker

echo "[step] Installing NVIDIA Container Toolkit repository key..."
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg

echo "[step] Configuring NVIDIA Container Toolkit apt repository..."
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  > /etc/apt/sources.list.d/nvidia-container-toolkit.list

echo "[step] Installing NVIDIA Container Toolkit..."
apt-get update
apt-get install -y --no-install-recommends nvidia-container-toolkit

echo "[step] Configuring NVIDIA runtime for Docker..."
nvidia-ctk runtime configure --runtime=docker
systemctl restart docker

TARGET_USER="${SUDO_USER:-<your-ubuntu-user>}"

echo "[done] Docker + NVIDIA toolkit installation complete."
echo "[next] Optional non-root Docker usage: sudo usermod -aG docker \"${TARGET_USER}\""
echo "[next] Validate GPU runtime with: docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi"
