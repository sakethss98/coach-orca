#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu 24.04 EC2 instance (t3.small) for the coach. Run as the default `ubuntu` user:
#
#     (copy setup.sh up with scp; a private repo's raw URL needs a login)
#     DOMAIN=<domain or 1-2-3-4.sslip.io> REPO=git@github.com:<you>/<repo>.git bash setup.sh
#   A public repo can use REPO=https://github.com/<you>/<repo>.git instead (no deploy key).
#
# It adds a 2 GB swap file (kept across reboots), installs Python, Caddy (HTTPS), rclone (backups) and the AWS CLI, makes a `coach` user, clones the repo into
# /opt/oura-coach, installs the Python packages and the pinned USDA MCP server, and installs the systemd unit.
# It does NOT copy the databases or the GSSI index and does not start the coach: README "Host setup (AWS)".
set -euo pipefail
: "${DOMAIN:?set DOMAIN}"
: "${REPO:?set REPO}"

# 2 GB swap file: the t3.small has 2 GB of memory, and pip installs plus the two MCP servers can pass it.
if ! sudo swapon --show | grep -q '^/swapfile'; then
    sudo fallocate -l 2G /swapfile
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
    sudo swapon /swapfile
fi
grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null

sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip git sqlite3 rclone debian-keyring debian-archive-keyring \
    apt-transport-https curl unzip

# Caddy, from its official apt repository (https://caddyserver.com/docs/install#debian-ubuntu-raspbian)
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor --yes \
    -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt-get update && sudo apt-get install -y caddy

# AWS CLI v2 (reads SSM parameters with the instance's role; no key on the machine)
if ! command -v aws >/dev/null; then
    curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o /tmp/awscliv2.zip
    unzip -q /tmp/awscliv2.zip -d /tmp && sudo /tmp/aws/install && rm -rf /tmp/aws /tmp/awscliv2.zip
fi

sudo useradd --system --create-home --home-dir /home/coach --shell /usr/sbin/nologin coach || true
sudo mkdir -p /opt/oura-coach && sudo chown coach:coach /opt/oura-coach
# A private repo (REPO=git@github.com:<you>/<repo>.git): a read-only deploy key for the coach user. The first run
# prints the public key and stops; add it in GitHub (repo Settings -> Deploy keys, write access off), then run again.
if [[ "$REPO" == git@* ]]; then
    sudo -u coach mkdir -p -m 700 /home/coach/.ssh
    if ! sudo test -f /home/coach/.ssh/id_ed25519; then
        sudo -u coach ssh-keygen -q -t ed25519 -N "" -C oura-coach-ec2 -f /home/coach/.ssh/id_ed25519
        echo "Add this deploy key in GitHub (read-only), then run setup.sh again:"
        sudo cat /home/coach/.ssh/id_ed25519.pub
        exit 0
    fi
    ssh-keyscan -t ed25519 github.com 2>/dev/null | sudo -u coach tee /home/coach/.ssh/known_hosts >/dev/null
fi
sudo -u coach git clone "$REPO" /opt/oura-coach 2>/dev/null || sudo -u coach git -C /opt/oura-coach pull --ff-only
cd /opt/oura-coach
sudo -u coach python3 -m venv .venv
sudo -u coach .venv/bin/pip install --upgrade pip
sudo -u coach .venv/bin/pip install -r requirements.txt
sudo -u coach bash scripts/install_usda_mcp.sh
sudo chmod 755 deploy/aws/load_secrets.sh deploy/aws/update.sh

sed "s/{\$DOMAIN}/$DOMAIN/" deploy/aws/Caddyfile | sudo tee /etc/caddy/Caddyfile >/dev/null
sudo systemctl restart caddy

sudo cp deploy/aws/oura-coach.service /etc/systemd/system/oura-coach.service
sudo systemctl daemon-reload
sudo systemctl enable oura-coach
echo "Set up. Next: copy the databases and data/gssi_index/ (README), then: sudo systemctl start oura-coach"
