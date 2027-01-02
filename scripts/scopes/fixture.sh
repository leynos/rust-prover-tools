#!/usr/bin/env bash
# shellcheck disable=SC2016 # Quoted commands expand only inside the container.
# Adapted from guildmaster-rpm d0751f6 and df12-ansible ae9f0b2.
set -euo pipefail
selection=tests/scopes/host_probe.py::test_retention
expected=2

preflight() {
    [[ $EUID != 0 && -z ${CONTAINER_HOST:-} && -z ${CONTAINER_CONNECTION:-} ]]
    [[ $(podman info --format '{{.Host.Security.Rootless}} {{.Host.CgroupsVersion}} {{.Host.CgroupManager}} {{.Host.Security.SELinuxEnabled}}') == 'true v2 systemd true' ]]
    local file controller
    for file in /etc/subuid /etc/subgid; do
        awk -F: -v name="$(id -un)" -v uid="$EUID" \
            '($1 == name || $1 == uid) && $3 >= 65536 { ok=1 } END { exit !ok }' "$file"
    done
    for controller in cpu memory pids; do
        grep -qw "$controller" "/sys/fs/cgroup/user.slice/user-$EUID.slice/user@$EUID.service/cgroup.controllers"
    done
}

cleanup() {
    local status=$? cid
    trap - EXIT
    trap '' TERM INT
    if [[ -s $work/cid ]]; then
        cid=$(<"$work/cid")
        timeout 10 podman logs --tail 60 "$cid" || true
        timeout 10 podman exec "$cid" journalctl -b -n 80 --no-pager || true
        timeout 10 podman exec "$cid" systemctl --failed || true
        timeout 20 podman rm -f --time 5 "$cid" || status=1
    fi
    rm -rf "$work"
    exit "$status"
}

bootstrap() {
    # All provisioning commands execute in the private PID and cgroup namespaces.
    timeout 60 podman exec "$cid" bash -ec '
        test "$(cat /proc/1/comm)" = systemd
        systemd-run --version
        test "$(systemd-run --version | head -1 | cut -d" " -f2)" -ge 254
        cat /etc/machine-id
        systemctl is-system-running --wait
        systemctl unmask systemd-logind
        systemctl start systemd-logind
        mkdir -p /run/systemd/system/user@1000.service.d
        printf "[Service]\nDelegate=cpu memory pids\n" > /run/systemd/system/user@1000.service.d/controllers.conf
        systemctl daemon-reload
        systemctl start user@1000.service
        for d in /sys/fs/cgroup{,/user.slice,/user.slice/user-1000.slice}; do echo "$d"; cat "$d"/cgroup.{controllers,subtree_control}; done
        cat /sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/cgroup.controllers
        loginctl enable-linger fixture
        test "$(stat -c %u /run/user/1000)" = 1000
        test -S /run/user/1000/systemd/private
        test -S /run/user/1000/bus
    '
}

report() {
    local user=(podman exec --user 1000 --env XDG_RUNTIME_DIR=/run/user/1000
        --env DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus "$cid")
    timeout 30 "${user[@]}" bash -ec '
        test "$(id -u)" = 1000
        systemctl --user is-system-running --wait
        until busctl --user call org.freedesktop.DBus /org/freedesktop/DBus \
            org.freedesktop.DBus GetNameOwner s org.freedesktop.systemd1 | \
            grep -E "^s \":1[.][0-9]+\"$"; do sleep 0.1; done
        journalctl -b -u user@1000.service -n 2 -o json | grep -q MESSAGE
    '
    timeout 130 "${user[@]}" systemd-run --user --wait --pipe \
        --unit=scope-reporter.service --working-directory=/probe \
        --setenv=SCOPE_FIXTURE=1 --setenv=SELECTION="$selection" -p TasksMax=128 -p CPUQuota=100% -p MemoryMax=1G \
        bash -ec '
            set -o pipefail
            cg=$(cut -d: -f3 /proc/self/cgroup)
            echo "$cg"
            [[ $cg == */user@1000.service/app.slice/scope-reporter.service ]]
            dir=/sys/fs/cgroup$cg
            cat "$dir"/{cpu.max,memory.max,pids.max}
            grep -q "^100000 100000$" "$dir/cpu.max"
            grep -qx 1073741824 "$dir/memory.max"
            grep -qx 128 "$dir/pids.max"
            /probe/.venv/bin/python -V
            exec /probe/.venv/bin/python -m pytest -x -p no:cacheprovider -s -v "$SELECTION"
        ' | tee "$work/results"
    grep -Eq "^=+ $expected passed in .* =+$" "$work/results"
}

lifecycle() {
    work=$1
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    local name settings
    name="scope-$(cat /proc/sys/kernel/random/uuid)"
    timeout 30 podman create --cidfile "$work/cid" --name "$name" \
        --cpus=2 --memory=2g --pids-limit=512 --network=none --user=0 --systemd=always --cgroupns=private --pid=private "$2"
    cid=$(<"$work/cid")
    timeout 30 podman cp "$work/scopes" "$cid:/probe/tests/scopes"
    timeout 30 podman cp "$work/rust_prover_tools" "$cid:/probe/"
    timeout 30 podman start "$cid"
    settings=$(timeout 10 podman inspect --format \
        '{{.Config.SystemdMode}} {{.HostConfig.CgroupMode}} {{.HostConfig.Privileged}} {{.HostConfig.PidMode}} {{.Config.User}} {{.ProcessLabel}}' "$cid")
    echo "$settings"
    [[ $settings == 'true private false private 0 '*:container_init_t:* ]]
    # Let PID 1 leave the root cgroup before any exec joins the container.
    sleep 3
    bootstrap
    report
}

main() {
    preflight
    work=$(mktemp -d "$HOME/scope-probe.XXXXXXXX")
    trap cleanup EXIT
    mkdir "$work/scopes" "$work/context"
    cp scripts/scopes/Containerfile pyproject.toml uv.lock "$(command -v uv)" "$work/context"
    cp tests/scopes/{__init__,barrier,waiting,retention_support,host_probe}.py "$work/scopes"
    mkdir -p "$work/rust_prover_tools"/{supervision,scopes}
    cp rust_prover_tools/{__init__,pure,commands,errors,observability}.py "$work/rust_prover_tools"
    for package in supervision scopes; do
        cp rust_prover_tools/"$package"/*.py "$work/rust_prover_tools/$package"
    done
    timeout 600 podman build --pull=missing --iidfile "$work/image" "$work/context"
    echo "image=$(cat "$work/image")"
    lifecycle "$work" "$(<"$work/image")"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    if [[ ${1:-} == library ]]; then
        selection=tests/scopes/host_probe.py
        expected=6
    fi
    main
fi
