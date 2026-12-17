#!/usr/bin/env bash
# Standalone deployment or explicit upgrade of an earlier kit using the same upstream revision.
set -euo pipefail
cd "$(dirname "$0")"
umask 077
export PX_STACK=proofxivfull
unset PX_UPGRADE_FROM
die() { printf '%s\n' "$*" >&2; exit 1; }
source images.env
action=${1:-install}
exec 9>.px.lock
flock -n 9 || die 'В этой папке уже выполняется другая операция.'
project=$PX_STACK
if [[ -f .previous ]]; then
    project=$(cat .previous)
    [[ $project == proofxivcompact || $project == proofxiv1g ]] || die 'Неизвестный проект в .previous.'
fi
compose=(docker compose --project-name "$project" --env-file images.env --env-file .env -f compose.yaml)
if [[ -f compose.override.yaml ]]; then compose+=(-f compose.override.yaml); fi
parent=()
if [[ -f .use-slice ]]; then
    compose+=(-f slice.yaml)
    parent+=(--cgroup-parent=proofxiv.slice)
fi
dc() { "${compose[@]}" "$@"; }
env_value() { sed -n "s/^$1=//p" .env | tail -n 1; }
check_engine() {
    docker compose version
    local cg
    cg=$(docker info --format '{{.CgroupVersion}} {{.CgroupDriver}}')
    [[ $cg == "2 systemd" || $cg == "2 cgroupfs" ]] || die "Нужен Docker с cgroup v2 и поддержкой лимитов. Обнаружено $cg."
    if [[ -f .use-slice ]]; then
        local path=/sys/fs/cgroup/proofxiv.slice
        [[ $cg == '2 systemd' && $(cat "$path/memory.max") == 989855744 &&
           $(cat "$path/memory.swap.max") == 0 ]] || die 'Проверь системную группу proofxiv.slice.'
    fi
}
read_config() {
    [[ -s .env ]] || die 'Для первой установки выполни bash px.sh install.'
    PX_SITE=$(env_value PROOFXIV_DOMAIN)
    PX_FILES=$(env_value PROOFXIV_FILES_DOMAIN)
    export PX_SITE PX_FILES
    [[ -n "$PX_SITE" && -n "$PX_FILES" ]] || die 'Проверь домены в .env.'
    dc config -q
}
check_limits() {
    local svc cid mem swap cpu limit current peak oom restarts actual parent_name sum=0 cores=0 used=0
    printf '%-10s %10s %11s %11s %8s %8s\n' 'SERVICE' 'LIMIT MiB' 'NOW MiB' 'PEAK MiB' 'OOMkill' 'RESTART'
    for svc in postgres api jobs web caddy; do
        cid=$(dc ps -q "$svc")
        [[ -n $cid && $cid != *$'\n'* ]] || die "Ожидается один работающий контейнер $svc."
        read -r mem swap cpu restarts parent_name < <(docker inspect --format '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}} {{.HostConfig.NanoCpus}} {{.RestartCount}} {{.HostConfig.CgroupParent}}' "$cid")
        if [[ -f .use-slice && $parent_name != proofxiv.slice ]]; then die "Неверная группа $svc."; fi
        actual=$(docker exec "$cid" sh -ec '
            cd /sys/fs/cgroup
            cat memory.max memory.swap.max cpu.max memory.current memory.peak
            while read -r k v; do if [ "$k" = oom_kill ]; then echo "$v"; fi; done < memory.events') || die "Не удалось прочитать cgroup $svc."
        local q p sw
        read -r limit sw q p current peak oom <<<"${actual//$'\n'/ }"
        [[ $mem -gt 0 && $mem == "$swap" && $limit == "$mem" && $sw == 0 && $q != max && $cpu -gt 0 ]] \
            || die "Не применены лимиты $svc."
        (( q * 1000000000 == cpu * p )) || die "Не применена квота CPU для $svc."
        sum=$((sum+mem)); cores=$((cores+cpu)); used=$((used+current))
        printf '%-10s %10d %11d %11d %8d %8d\n' "$svc" "$((limit/1048576))" "$((current/1048576))" "$((peak/1048576))" "$oom" "$restarts"
        if (( oom > 0 || restarts > 0 )); then
            echo "Внимание! $svc уже перезапускался или исчерпал память. Проверь bash px.sh logs." >&2
        fi
    done
    printf 'Total limits: %d bytes (%d MiB), CPU %d/1000. Sample: %d MiB\n' "$sum" "$((sum/1048576))" "$((cores/1000000))" "$((used/1048576))"
    (( sum <= 973078528 && cores <= 1000000000 )) || die 'Суммарный лимит превышен.'
}
preflight() {
    [[ ! -f .previous ]] || die 'Эта папка уже связана с предыдущей установкой. Используй bash px.sh status.'
    check_engine
    [[ $(docker info --format '{{.Architecture}}') =~ ^(x86_64|amd64)$ ]] || die 'Этот архив собран для Linux x86-64.'
    sha256sum --check files.sha256 || die 'Нарушена целостность установочных файлов.'
    command -v ss >/dev/null || die 'Нужна команда ss из пакета iproute2.'
    local busy
    busy=$(ss -H -ltn '( sport = :80 or sport = :443 )')
    [[ -z "$busy" ]] || die 'На сервере занят порт 80 или 443. Существующие службы не изменены.'
    if [[ -n $(docker ps -aq --filter label=com.docker.compose.project=proofxiv) ||
          -n $(docker ps -aq --filter label=com.docker.compose.project=proofxiv1g) ||
          -n $(docker ps -aq --filter label=com.docker.compose.project=proofxivcompact) ]]; then
        die 'Найдены контейнеры предыдущей установки ProofXiv. Установка второго экземпляра отменена.'
    fi
    if [[ -n $(docker ps -aq --filter "label=com.docker.compose.project=$PX_STACK") ]]; then
        die 'Контейнеры уже созданы. Используй bash px.sh status или bash px.sh up.'
    fi
    if [[ ! -f .env ]] && docker volume ls -q | grep -E "^${PX_STACK}_(files|pgdata|tls|python|web)$" >/dev/null; then
        die 'Нашлись тома прежней установки. Верни её папку и .env перед запуском.'
    fi
    docker run --rm --name "$PX_STACK-build" "${parent[@]}" --network none --cpus=1 \
        --memory=48m --memory-swap=48m "$PX_CADDY" sh -ec '
            cd /sys/fs/cgroup
            test "$(cat memory.max)" = 50331648
            test "$(cat memory.swap.max)" = 0
            test -r memory.peak
            read -r q p < cpu.max
            test "$q" = "$p"
        ' || die 'Docker не подтвердил ограничения памяти, swap и CPU. Сборка не запущена.'
    echo 'Контрольный контейнер подтвердил ограничения.'
}
backup() {
    local dir
    dir="backup-$(date -u +%Y%m%dT%H%M%SZ)"
    mkdir -m 700 "$dir"
    dc exec -T postgres pg_dump -U proofxiv -Fc proofxiv > "$dir/proofxiv.dump"
    dc exec -T api tar -C /data -cf - . > "$dir/data.tar"
    test -s "$dir/proofxiv.dump" && test -s "$dir/data.tar" || die 'Резервная копия неполная.'
    echo "Копия в $dir. Перенеси её в защищённое хранилище. Отдельно сохрани .env."
}
start_services() {
    [[ -f .built && $(cat .built) == "$PX_SITE $PX_FILES" ]] || die 'Нет сборки для указанных доменов.'
    if docker inspect "$PX_STACK-build" >/dev/null 2>&1; then die 'Сборка ещё не завершена.'; fi
    if ! dc up -d --no-build --wait --wait-timeout 300; then
        dc stop --timeout 90 || die 'Ошибка запуска. Проверь состояние контейнеров через bash px.sh status.'
        die 'Ошибка запуска. Контейнеры остановлены. Проверь bash px.sh logs и повтори bash px.sh up.'
    fi
    ( set -e; check_limits ) || { dc stop --timeout 90; die 'Не удалось подтвердить ограничения. Сервисы остановлены.'; }
    echo "Адрес сайта https://$PX_SITE"
    dc logs --no-log-prefix api | grep 'public key:' | tail -1 || true
    echo 'Когда DNS и HTTPS готовы, выполни bash px.sh check.'
}
case "$action" in
    preflight) preflight ;;
    install)
        preflight
        bash configure.sh
        read_config
        if [[ ! -f .built ]]; then
            bash build.sh
            echo "$PX_SITE $PX_FILES" >.built
        fi
        start_services ;;
    upgrade) source ./upgrade.sh; upgrade "${2:-}" ;;
    up) check_engine; read_config; start_services ;;
    stop) read_config; dc stop --timeout 90 ;;
    status) read_config; dc ps; check_limits ;;
    check) read_config; check_limits; bash check.sh ;;
    logs) read_config; dc logs --tail 60 ;;
    backup) read_config; backup ;;
    server) shift; read_config; dc exec -T api proofxiv-server "$@" ;;
    *) die 'bash px.sh preflight|install|upgrade|status|check|logs|stop|up|backup|server' ;;
esac
