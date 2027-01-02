#!/usr/bin/env bash
# Exercise the lifecycle without opening a bus or starting Podman.
set -euo pipefail
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export trace=$tmp/log
cat > "$tmp/podman" <<'STUB'
#!/usr/bin/env bash
echo "${*//$'\n'/ }" >>"$trace"
case "$1" in
    create)
        [[ $scenario != collision ]] || exit 1
        echo owned > "$3"
        [[ $scenario != partial ]] ;;
    start)
        if [[ $scenario == cancel ]]; then kill -TERM "$fixture_pid"; fi ;;
    inspect)
        [[ $scenario != isolation ]] || { echo "false host true host 0 unconfined"; exit; }
        echo 'true private false private 0 system_u:system_r:container_init_t:s0' ;;
    exec)
        [[ $scenario != readiness ]] || exit 1
        if [[ $* == *scope-reporter.service* ]]; then
            if [[ $scenario == skipped ]]; then
                echo '==== 1 passed, 1 skipped in 0.1s ===='
            else
                echo '==== 2 passed in 0.1s ===='
            fi
        fi ;;
    rm) [[ $scenario != leaked ]] ;;
esac
STUB
chmod +x "$tmp/podman"
ln -s /usr/bin/true "$tmp/sleep"
export PATH="$tmp:$PATH"
for scenario in collision partial cancel isolation readiness skipped leaked success; do
    export scenario
    : > "$trace"
    mkdir "$tmp/$scenario"
    status=0
    bash -c 'export fixture_pid=$$; source scripts/scopes/fixture.sh; lifecycle "$1" fake' _ "$tmp/$scenario" || status=$?
    case "$scenario" in
        success) [[ $status == 0 ]] ;;
        cancel) [[ $status == 143 ]] ;;
        *) [[ $status != 0 ]] ;;
    esac
    if [[ $scenario == collision ]]; then
        ! grep -q '^rm ' "$trace" || exit 1
    else
        grep -q '^logs .*owned$' "$trace"
        [[ $(grep '^rm ' "$trace") == 'rm -f --time 5 owned' ]]
    fi
done
