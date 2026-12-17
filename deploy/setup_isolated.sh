#!/usr/bin/env bash
# Run with sudo on a fresh Ubuntu VM. An optional argument points to the staged release.
# The agent runs as its own user without sudo (it executes code, so it gets no root).
# Does NOT start the agent: that happens after .env is in place.
set -euo pipefail

source_dir=$(realpath -e -- "${1:-/tmp/tds}")
modules=(agent.py team_coordination.py course_discourse.py provider_routing.py public_fetch.py sandbox.py task_tracking.py requirements.txt)
for module in "${modules[@]}" setup_work_volume.sh; do
    [[ -f "$source_dir/$module" && ! -L "$source_dir/$module" ]] || {
        echo "Missing or unsafe staged release file: $module" >&2
        exit 1
    }
done

if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -y -q
apt-get install -y -q --no-install-recommends python3-venv python3-pip git bubblewrap sqlite3 unzip tesseract-ocr nodejs ffmpeg

id tdsagent >/dev/null 2>&1 || useradd --system --create-home --home-dir /opt/tds-agent --shell /usr/sbin/nologin tdsagent
install -d -o tdsagent -g tdsagent -m 700 /opt/tds-agent /opt/tds-agent/logs /opt/tds-agent/work
for module in "${modules[@]}"; do
  install -o tdsagent -g tdsagent -m 600 "$source_dir/$module" /opt/tds-agent/
done

cd /opt/tds-agent
[ -d .venv ] || sudo -u tdsagent python3 -m venv .venv
sudo -u tdsagent .venv/bin/pip install -q --no-cache-dir --upgrade pip
sudo -u tdsagent .venv/bin/pip install -q --no-cache-dir -r requirements.txt

cat >/etc/systemd/system/tds-agent.service <<'EOF'
[Unit]
Description=TDS Project 2 Telegram agent
After=network-online.target
Wants=network-online.target

[Service]
User=tdsagent
WorkingDirectory=/opt/tds-agent
ExecStart=/opt/tds-agent/.venv/bin/python /opt/tds-agent/agent.py
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF

# Restart the agent if it is running but its heartbeat is older than 10 minutes.
# A script file, because systemd would expand "$" variables written directly in ExecStart.
cat >/usr/local/bin/tds-watchdog <<'EOF'
#!/bin/sh
systemctl is-active -q tds-agent || exit 0
start=$(systemctl show tds-agent -p ActiveEnterTimestampMonotonic --value)
up=$(($(cut -d. -f1 /proc/uptime) - start / 1000000))
[ "$up" -gt "${MIN_UP:-600}" ] || exit 0
find /opt/tds-agent/logs/heartbeat.txt -mmin -10 2>/dev/null | grep -q . && exit 0
echo "heartbeat stale, restarting tds-agent"
systemctl restart tds-agent
EOF
chmod 755 /usr/local/bin/tds-watchdog

cat >/etc/systemd/system/tds-watchdog.service <<'EOF'
[Unit]
Description=Restart TDS agent if hung

[Service]
Type=oneshot
ExecStart=/usr/local/bin/tds-watchdog
EOF

cat >/etc/systemd/system/tds-watchdog.timer <<'EOF'
[Unit]
Description=Check TDS agent every 5 minutes

[Timer]
OnBootSec=5min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
bash "$source_dir/setup_work_volume.sh"
# On Ubuntu 24.04 load the scoped AppArmor profile documented in docs/SANDBOX.md before starting.
systemctl enable --now tds-watchdog.timer
echo SETUP-OK
