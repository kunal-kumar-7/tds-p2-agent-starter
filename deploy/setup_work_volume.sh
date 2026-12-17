#!/usr/bin/env bash
# Give model-generated files a bounded filesystem separate from service state.
set -euo pipefail

store=/var/lib/tds-agent
image=$store/work.ext4
work=/opt/tds-agent/task-work
unit=$(systemd-escape --path --suffix=mount "$work")
install -d -m 700 -o root -g root "$store"
if [ ! -d "$work" ]; then
    install -d -m 700 -o root -g root "$work"
fi
if [ ! -e "$image" ]; then
    temporary=$(mktemp "$store/.work.XXXXXX")
    trap 'rm -f -- "$temporary"' EXIT
    fallocate -l 512M "$temporary"
    mkfs.ext4 -q -F -m 0 -N 16384 -E nodiscard "$temporary"
    mv -T -- "$temporary" "$image"
fi

cat >"/etc/systemd/system/$unit" <<EOF
[Unit]
Description=TDS agent bounded task workspace

[Mount]
What=$image
Where=$work
Type=ext4
Options=loop,nosuid,nodev

[Install]
WantedBy=local-fs.target
EOF
systemctl daemon-reload
systemctl enable --now "$unit"
mountpoint -q "$work"
chown tdsagent:tdsagent "$work"
chmod 700 "$work"

install -d -m 755 /etc/systemd/system/tds-agent.service.d
cat >/etc/systemd/system/tds-agent.service.d/work-volume.conf <<EOF
[Unit]
RequiresMountsFor=$work

[Service]
Environment=WORKDIR=$work
EOF
systemctl daemon-reload
