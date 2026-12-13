#!/bin/bash
# Installed on the server as /opt/florence-redeploy.sh by user-data.sh.
# git pull + uv sync + restart. Run as root on the box.
set -euo pipefail
sudo -u florence -H bash -c 'cd /opt/florence && git pull --ff-only && /usr/local/bin/uv sync --frozen --no-dev'
systemctl restart florence
sleep 2
curl -fsS http://127.0.0.1:8000/api/health && echo
