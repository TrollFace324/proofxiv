#!/usr/bin/env bash
# Sourced by px.sh only for a deliberate in-place switch. The project keeps its
# own pgdata, files, tls and the old release volumes for a manual rollback.
upgrade() {
    local old prev svc cid mount target old_path old_env stage
    local -a legacy
    [[ -n $1 && -d $1 ]] || die 'Укажи папку работающей предыдущей сборки.'
    old=$(cd "$1" && pwd -P)
    [[ ! -e .env && ! -e .built && ! -e .previous ]] || die 'Для перехода нужна новая папка proofxiv-full.'
    [[ -f $old/px.sh && -s $old/.env && -f $old/.built &&
       -f $old/compose.yaml && -f $old/images.env ]] || die 'Не найдена установленная сборка.'
    prev=$(sed -n 's/^export PX_STACK=//p' "$old/px.sh")
    [[ $prev == proofxivcompact || $prev == proofxiv1g ]] || die 'Поддерживаются только сборки proofxiv-compact и proofxiv-1gb.'
    exec 8>"$old/.px.lock"
    flock -n 8 || die 'Предыдущая сборка сейчас занята.'
    sha256sum --check files.sha256 || die 'Повреждён комплект.'
    [[ $(sha256sum < "$old/proofxiv-src.tar.gz" | cut -d' ' -f1) == a7ad8b731b1e9c7919b2b0fea67b10aa409c15ad0e483da01e55824af7b3ae17 ]] &&
        cmp -s images.env "$old/images.env" ||
        die 'Версия исходников или образов отличается. Автоматический переход отменён.'
    [[ ! -f $old/.use-slice || -f .use-slice ]] || die 'Сначала обнови proofxiv.slice по инструкции README.md.'
    check_engine
    [[ $(docker info --format '{{.Architecture}}') =~ ^(x86_64|amd64)$ ]] || die 'Нужна архитектура x86-64.'
    if [[ -n $(docker ps -aq --filter "label=com.docker.compose.project=$PX_STACK") ]] ||
       docker volume ls -q | grep -E "^${PX_STACK}_(files|pgdata|tls)$" >/dev/null; then
        die 'У новой сборки уже есть контейнеры или тома. Существующие данные не изменены.'
    fi
    if docker volume ls -q | grep -E "^${PX_STACK}_(python|web)$" >/dev/null; then
        [[ -s .pending-upgrade && $(cat .pending-upgrade) == "$old" ]] ||
            die 'Обнаружены незнакомые тома кода новой сборки. Переход отменён.'
    fi
    legacy=(docker compose --project-name "$prev" --env-file "$old/images.env" --env-file "$old/.env" -f "$old/compose.yaml")
    if [[ -f $old/.use-slice ]]; then legacy+=(-f "$old/slice.yaml"); fi
    for svc in postgres api jobs web caddy; do
        cid=$("${legacy[@]}" ps -q "$svc")
        [[ -n "$cid" && $cid != *$'\n'* ]] || die "Ожидается работающий контейнер $svc."
        old_path=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$cid")
        [[ $old_path == "$old" ]] || die "Контейнер $svc создан из другой папки."
        case $svc in
            postgres) mount=pgdata; target=/var/lib/postgresql/data ;;
            api|jobs) mount=files; target=/data ;;
            caddy) mount=tls; target=/data ;;
            *) continue ;;
        esac
        docker inspect -f '{{range .Mounts}}{{println .Name .Destination}}{{end}}' "$cid" |
            grep -Fx "${prev}_$mount $target" >/dev/null || die "Нестандартные тома $svc. Переход отменён."
    done
    old_env="$old/.env"
    PX_SITE=$(sed -n 's/^PROOFXIV_DOMAIN=//p' "$old_env")
    PX_FILES=$(sed -n 's/^PROOFXIV_FILES_DOMAIN=//p' "$old_env")
    [[ -n $PX_SITE && -n $PX_FILES && $(cat "$old/.built") == "$PX_SITE $PX_FILES" ]] ||
        die 'Проверь домены старого экземпляра.'
    export PX_SITE PX_FILES
    stage=$(mktemp .env.XXXXXX)
    grep -vE '^PROOFXIV_(WATCH_ENABLED|FEDERATION_ENABLED|MAX_SUBMISSION_MB|MAX_FILE_MB|MCP_MAX_INLINE_MB|PUBLIC_CACHE_SECONDS)=' "$old_env" > "$stage"
    printf '\n' >> "$stage"
    grep -E '^PROOFXIV_(WATCH_ENABLED|FEDERATION_ENABLED|MAX_SUBMISSION_MB|MAX_FILE_MB|MCP_MAX_INLINE_MB|PUBLIC_CACHE_SECONDS)=' .env.example >> "$stage"
    echo 'Приостанавливаю запись и создаю резервную копию перед сменой сборки.'
    # Passing arguments keeps the old .env out of the shell. Refuse to
    # start a second DB container on a volume managed by another project.
    if ! "${legacy[@]}" stop --timeout 15 caddy web jobs; then
        die "Не удалось приостановить сервисы. Проверь bash $old/px.sh status."
    fi
    local snapshot="backup-$(date -u +%Y%m%dT%H%M%SZ)"
    if ! mkdir -m 700 "$snapshot" ||
       ! "${legacy[@]}" exec -T postgres pg_dump -U proofxiv -Fc proofxiv > "$snapshot/proofxiv.dump" ||
       ! "${legacy[@]}" exec -T api tar -C /data -cf - . > "$snapshot/data.tar" ||
       [[ ! -s "$snapshot/proofxiv.dump" || ! -s "$snapshot/data.tar" ]]; then
        "${legacy[@]}" start || true
        die 'Сбой резервного копирования. Переход отменён.'
    fi
    echo "Копия сохранена в $snapshot. Сохрани также старый .env."
    printf '%s\n' "$old" >.pending-upgrade
    "${legacy[@]}" stop --timeout 90 api postgres || die "Не удалось остановить старую сборку. Проверь bash $old/px.sh status."
    if ! PX_UPGRADE_FROM="$prev" bash build.sh; then
        "${legacy[@]}" start || true
        die 'Подготовка не удалась. Проверь предыдущую сборку. Затем повтори команду перехода из той же папки.'
    fi
    printf '%s\n' "$prev" > .previous
    ln "$stage" .env
    rm -f -- "$stage" .pending-upgrade
    echo "$PX_SITE $PX_FILES" > .built
    echo "При ошибке запуска верни старую сборку командой bash \"$old/px.sh\" up."
    compose=(docker compose --project-name "$prev" --env-file images.env --env-file .env -f compose.yaml)
    if [[ -f compose.override.yaml ]]; then compose+=(-f compose.override.yaml); fi
    if [[ -f .use-slice ]]; then compose+=(-f slice.yaml); fi
    read_config
    start_services
}
