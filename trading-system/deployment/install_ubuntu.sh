#!/usr/bin/env bash
# One-time VPS preparation (Ubuntu 22.04/24.04), run as root:
#   curl -fsSL https://raw.githubusercontent.com/<you>/<repo>/<branch>/trading-system/deployment/install_ubuntu.sh | bash
# or copy it to the server and run: sudo bash install_ubuntu.sh
set -euo pipefail

apt-get update
apt-get -y upgrade
apt-get install -y ca-certificates curl git ufw fail2ban unattended-upgrades

# Docker Engine + compose plugin from Docker's official repository
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker            # containers with restart: unless-stopped come back after reboot

# Firewall: SSH + HTTP(S) only. Postgres/Redis/API are never published.
ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 443/udp
ufw --force enable

# Automatic security updates (no automatic reboot: a reboot would interrupt trading)
dpkg-reconfigure -f noninteractive unattended-upgrades
systemctl enable --now fail2ban

# Keep the clock in sync: exchanges reject requests with skewed timestamps
timedatectl set-ntp true

echo "Done. Next: create a non-root user, disable SSH password login, clone the repo, see docs/DEPLOYMENT.md"
