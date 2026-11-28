#!/usr/bin/env bash
# Deploy the latest code on the instance: pull, install what changed, restart. The databases, the GSSI index and
# data/ stay where they are (they are not in git), so a redeploy never touches them.
#     sudo -u coach bash /opt/oura-coach/deploy/aws/update.sh && sudo systemctl restart oura-coach
set -euo pipefail
cd /opt/oura-coach
git pull --ff-only
.venv/bin/pip install -q -r requirements.txt
bash scripts/install_usda_mcp.sh
echo "Updated to $(git rev-parse --short HEAD). Restart: sudo systemctl restart oura-coach"
