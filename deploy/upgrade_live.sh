#!/usr/bin/env bash
# Install a validated candidate on the dedicated TDS VM, restoring it if startup fails.
set -euo pipefail

stage=$(realpath -- "${1:?usage: upgrade_live.sh candidate-directory}")
[[ $stage =~ ^/tmp/tds-agent-candidate\.[A-Za-z0-9]+$ ]]
base=/opt/tds-agent
modules=(agent.py course_discourse.py provider_routing.py public_fetch.py sandbox.py task_tracking.py team_coordination.py)
exec 9>/run/lock/tds-agent-deploy.lock
flock -n 9
mountpoint -q "$base/task-work"
for module in "${modules[@]}"; do
    test -f "$stage/$module"
    test ! -L "$stage/$module"
done

install -d -m 700 -o root -g root "$base/backups"
backup=$(mktemp -d "$base/backups/upgrade-$(date -u +%Y%m%dT%H%M%SZ).XXXXXX")
for module in "${modules[@]}"; do
    if [ -e "$base/$module" ]; then
        cp -a -- "$base/$module" "$backup/$module"
    fi
done
echo "Backup $backup"

old_pid=$(systemctl show tds-agent -p MainPID --value)
started=0
rollback() {
    local status=$?
    if [ "$status" -ne 0 ]; then
        if [ "$started" -eq 1 ]; then
            systemctl stop tds-agent
        fi
        for module in "${modules[@]}"; do
            if [ -f "$backup/$module" ]; then
                cp -a -- "$backup/$module" "$base/$module"
            else
                rm -f -- "$base/$module"
            fi
        done
        if [ "$started" -eq 1 ]; then
            # Keep sends and verdicts recorded by the candidate while restoring the old tracker schema.
            if [ -f "$backup/task_tracking.py" ] && [ -f "$base/logs/open_tasks.json" ]; then
                python3 - "$backup/task_tracking.py" "$base/logs/open_tasks.json" "$backup" <<'PY'
import ast
import json
import os
from pathlib import Path
import sys
import tempfile

source, state, backup = map(Path, sys.argv[1:])
tree = ast.parse(source.read_text(encoding="utf-8"))
tracker = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "TrackedTask")
fields = {node.target.id for node in tracker.body if isinstance(node, ast.AnnAssign)}
snapshot = state.read_bytes()
tasks = json.loads(snapshot)
if any(set(task) - fields for task in tasks.values()):
    (backup / "candidate-task-state.json").write_bytes(snapshot)
    owner = state.stat()
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=state.parent, delete=False) as target:
        os.fchown(target.fileno(), owner.st_uid, owner.st_gid)
        json.dump({slug: {key: value for key, value in task.items() if key in fields}
                   for slug, task in tasks.items()}, target)
    os.replace(target.name, state)
PY
            fi
            systemctl restart tds-agent
        fi
        echo "Restored $backup after failed upgrade" >&2
    fi
}
trap rollback EXIT

for module in "${modules[@]}"; do
    install -o tdsagent -g tdsagent -m 600 "$stage/$module" "$base/.$module.new"
    mv -T -- "$base/.$module.new" "$base/$module"
done
start_time=$(date +%s)
started=1
systemctl restart tds-agent
for _ in {1..20}; do
    new_pid=$(systemctl show tds-agent -p MainPID --value)
    heartbeat=$(stat -c %Y "$base/logs/heartbeat.txt" 2>/dev/null || true)
    if systemctl is-active -q tds-agent && [ "$new_pid" -gt 0 ] && [ "$new_pid" != "$old_pid" ] &&
        [ "${heartbeat:-0}" -ge "$start_time" ]; then
        echo "Verified new PID $new_pid and fresh heartbeat"
        exit 0
    fi
    sleep 2
done
exit 1
