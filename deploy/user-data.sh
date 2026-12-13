#!/bin/bash
# EC2 user-data (runs once as root on first boot, Ubuntu 24.04).
# create.sh replaces __HOST__ with <static-ip-with-dashes>.sslip.io before launch.
set -euxo pipefail
exec > /var/log/florence-setup.log 2>&1
HOST_NAME="__HOST__"
REPO="https://github.com/hammy229/florence-care-log.git"
export DEBIAN_FRONTEND=noninteractive

# 1 GB swap so uv sync and python installs never OOM on a small box
if [ ! -f /swapfile ]; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

apt-get update -y
apt-get install -y git curl debian-keyring debian-archive-keyring apt-transport-https gpg

# uv (system-wide binary)
curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh

# app user + code
id florence >/dev/null 2>&1 || useradd --system --create-home --home-dir /home/florence --shell /usr/sbin/nologin florence
[ -d /opt/florence/.git ] || git clone --branch main "$REPO" /opt/florence
mkdir -p /opt/florence/data
chown -R florence:florence /opt/florence
sudo -u florence -H bash -c 'cd /opt/florence && /usr/local/bin/uv sync --frozen --no-dev'

cat > /etc/systemd/system/florence.service <<UNIT
[Unit]
Description=florence care log
After=network-online.target
Wants=network-online.target

[Service]
User=florence
Group=florence
WorkingDirectory=/opt/florence
Environment=HOST=127.0.0.1
Environment=PORT=8000
Environment=FLORENCE_ADMIN=1
EnvironmentFile=-/etc/florence.env
ExecStart=/opt/florence/.venv/bin/florence
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT
touch /etc/florence.env && chmod 600 /etc/florence.env
systemctl daemon-reload
systemctl enable --now florence

# redeploy helper
cat > /opt/florence-redeploy.sh <<'SCRIPT'
#!/bin/bash
# git pull + uv sync + restart. Run as root on the box.
set -euo pipefail
sudo -u florence -H bash -c 'cd /opt/florence && git pull --ff-only && /usr/local/bin/uv sync --frozen --no-dev'
systemctl restart florence
sleep 2
curl -fsS http://127.0.0.1:8000/api/health && echo
SCRIPT
chmod 755 /opt/florence-redeploy.sh

# auto-pull: every 60s, if origin/main moved, reset to it, sync deps, restart
cat > /opt/florence-autopull.sh <<'SCRIPT'
#!/bin/bash
# Runs as root from florence-autopull.timer. Git and uv run as the florence user (owner of the checkout).
set -euo pipefail
export PATH=/usr/local/bin:/usr/bin:/bin
as_app() { sudo -u florence -H env PATH=/usr/local/bin:/usr/bin:/bin bash -c "cd /opt/florence && $1"; }
as_app 'git fetch -q origin main'
if [ "$(as_app 'git rev-parse HEAD')" != "$(as_app 'git rev-parse origin/main')" ]; then
  as_app 'git reset -q --hard origin/main && uv sync --frozen --no-dev'
  systemctl restart florence
  echo "deployed $(as_app 'git rev-parse --short HEAD')"
fi
SCRIPT
chmod 755 /opt/florence-autopull.sh
cat > /etc/systemd/system/florence-autopull.service <<UNIT
[Unit]
Description=florence: pull origin/main and restart if it changed
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/opt/florence-autopull.sh
UNIT
cat > /etc/systemd/system/florence-autopull.timer <<UNIT
[Unit]
Description=florence: auto-pull every 60s

[Timer]
OnBootSec=60
OnUnitActiveSec=60
AccuracySec=5

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now florence-autopull.timer

# Caddy with automatic HTTPS
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y
apt-get install -y caddy
cat > /etc/caddy/Caddyfile <<CADDY
${HOST_NAME} {
	encode gzip
	reverse_proxy 127.0.0.1:8000
}
CADDY
systemctl enable caddy
systemctl restart caddy
echo "florence setup done"
