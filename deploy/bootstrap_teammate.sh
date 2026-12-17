#!/usr/bin/env bash
# Prepare a fresh teammate VM. The owner configures their identity before starting the service.
set -euo pipefail

repo=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
modules=(agent.py team_coordination.py course_discourse.py provider_routing.py public_fetch.py sandbox.py task_tracking.py requirements.txt)
files=("${modules[@]}" .env.example sandbox_test.py deploy/setup_isolated.sh deploy/setup_work_volume.sh deploy/configure_teammate.py)
for file in "${files[@]}"; do
    if [[ ! -f "$repo/$file" || -L "$repo/$file" ]]; then
        echo "Missing or unsafe release file: $file" >&2
        exit 1
    fi
done
if [[ ${1:-} == --check ]]; then
    [[ $# == 1 ]] || exit 2
    bash -n "$repo/deploy/setup_isolated.sh"
    bash -n "$repo/deploy/setup_work_volume.sh"
    echo "Teammate release files verified."
    exit 0
fi
if [[ $# != 0 || $(id -u) != 0 ]]; then
    echo 'Run sudo bash deploy/bootstrap_teammate.sh on the teammate VM.' >&2
    exit 2
fi
. /etc/os-release
if [[ $ID != ubuntu || $VERSION_ID != 24.04 ]]; then
    echo 'This bootstrap is for Ubuntu 24.04 with systemd.' >&2
    exit 2
fi

app=/opt/tds-agent
if [[ -e "$app/.env" || -e "$app/agent.py" ]] || systemctl cat tds-agent.service >/dev/null 2>&1; then
    echo 'Existing installation found. Use the guarded upgrade runbook.' >&2
    exit 1
fi

stage=$(mktemp -d /var/tmp/tds-teammate.XXXXXX)
trap 'rm -f -- "$stage"/* "$stage/.env.example"; rmdir -- "$stage"' EXIT
for file in "${files[@]}"; do
    install -m 0600 "$repo/$file" "$stage/${file##*/}"
done
bash "$stage/setup_isolated.sh" "$stage"
install -o root -g tdsagent -m 0640 "$stage/.env.example" "$stage/configure_teammate.py" "$app/"
install -o tdsagent -g tdsagent -m 0600 "$stage/sandbox_test.py" "$app/"

# Ubuntu may ship an active Bubblewrap profile already. Load the distro's scoped profile when needed.
if ! sudo -u tdsagent -H bash -c "cd '$app' && setpriv --no-new-privs .venv/bin/python -m unittest -q sandbox_test"; then
    apt-get install -y -q --no-install-recommends apparmor-profiles
    profile=/usr/share/apparmor/extra-profiles/bwrap-userns-restrict
    test -s "$profile"
    install -o root -g root -m 0644 "$profile" /etc/apparmor.d/bwrap-userns-restrict
    apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
    sudo -u tdsagent -H bash -c "cd '$app' && setpriv --no-new-privs .venv/bin/python -m unittest -q sandbox_test"
fi
echo 'Bootstrap finished. Continue with README.md in a private SSH terminal.'
