#!/usr/bin/env bash
# Runs inside a newly allocated cloud sandbox, before any agent code.
set -euo pipefail
df -Pk .
if [[ -S /var/run/docker.sock ]] && docker --host unix:///var/run/docker.sock info >/dev/null 2>&1; then
    exit 0
fi
if [[ $EUID -ne 0 ]]; then
    exec sudo -n bash "$0" "$(id -u)"
fi
owner=${1:-0}
if ! command -v docker >/dev/null || { [[ ! -S /var/run/docker.sock ]] && ! command -v dockerd >/dev/null; }; then
    command -v apt-get >/dev/null || { echo "No Docker runtime or apt-get"; exit 1; }
    export DEBIAN_FRONTEND=noninteractive
    apt-get -o Acquire::Retries=0 update -qq
    packages=(docker.io)
    # Debian trixie splits the client from docker.io. Bookworm includes it.
    if apt-cache show docker-cli >/dev/null 2>&1; then packages+=(docker-cli); fi
    apt-get -o Acquire::Retries=0 install -y --no-install-recommends "${packages[@]}"
    apt-get clean
fi
command -v docker
if [[ ! -S /var/run/docker.sock ]]; then
    # Some base VMs have no daemon. Only install in this disposable VM.
    if ! unshare --net true; then
        echo "Cloud sandbox cannot create an isolated network namespace" >&2
        exit 1
    fi
    if [[ ! -S /var/run/docker.sock ]]; then
        nohup dockerd --host unix:///var/run/docker.sock --bridge=none --iptables=false \
            --ip-forward=false --ip-masq=false > /tmp/swerpg-dockerd.log 2>&1 </dev/null &
        for i in {1..30}; do
            if docker --host unix:///var/run/docker.sock info >/dev/null 2>&1; then break; fi
            sleep 1
        done
    fi
fi
if ! docker --host unix:///var/run/docker.sock info >/dev/null; then
    if [[ -f /tmp/swerpg-dockerd.log ]]; then tail -n 10 /tmp/swerpg-dockerd.log; fi
    exit 1
fi
# Use sudo only in the outer VM. Never mount its socket in a task container.
if [[ $owner != 0 ]]; then echo 'SWERPG_DOCKER_SUDO'; fi
