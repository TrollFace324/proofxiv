#!/usr/bin/env bash
# ProofXiv Full for Debian x86-64. The final line runs only after the whole function is received.
set -euo pipefail

install_proofxiv() {
    local version=full-v1.0.0
    local expected=301e25c98fd07cb3cc3eb25c6d08394a12a5508ad7de21050ba0c6d09b68c361
    local target="$HOME/proofxiv-full"
    local mode=${1:---install}
    local prior='' binary
    umask 077
    case "$mode" in
        --install|--extract-only) [[ $# -le 1 ]] || return 2 ;;
        --upgrade)
            [[ $# -eq 2 && -d $2 ]] || { echo 'Укажи папку предыдущей установки.' >&2; return 2; }
            prior=$(cd -- "$2" && pwd -P) ;;
        *) echo "Usage: bash install.sh [--extract-only | --upgrade OLD_DIRECTORY]" >&2; return 2 ;;
    esac
    if [[ -e "$target" || -L "$target" ]]; then
        echo "Папка $target уже существует. Её содержимое сохранено." >&2
        echo 'Если установка уже началась, открой эту папку и выполни bash px.sh status или bash px.sh install.' >&2
        return 1
    fi
    for binary in curl sha256sum tar mktemp; do
        command -v "$binary" >/dev/null || { echo "Не найдена команда $binary." >&2; return 1; }
    done
    if [[ $mode != --extract-only ]]; then
        for binary in docker ss flock; do
            command -v "$binary" >/dev/null || { echo "Не найдена команда $binary." >&2; return 1; }
        done
        docker compose version >/dev/null
        docker info --format '{{.Architecture}}' >/dev/null
        if [[ $mode == --install && ! -t 0 ]]; then
            if ! { exec 3</dev/tty; } 2>/dev/null; then
                echo 'Запусти установку в интерактивной SSH-сессии или выбери --extract-only.' >&2
                return 1
            fi
            exec 0<&3 3<&-
        fi
    fi

    download=$(mktemp "$HOME/.proofxiv-download.XXXXXXXX")
    trap 'rm -f -- "$download"' EXIT
    echo "Загружаю ProofXiv $version."
    curl --proto '=https' --proto-redir '=https' --fail --silent --show-error --location \
        --retry 3 --connect-timeout 20 --max-time 300 \
        "https://github.com/TrollFace324/proofxiv/releases/download/$version/proofxiv-full.tar.gz" \
        -o "$download"
    if [[ $(sha256sum <"$download" | cut -d' ' -f1) != "$expected" ]]; then
        echo 'Контрольная сумма SHA-256 не совпала. Установка отменена.' >&2
        return 1
    fi
    mkdir -m 700 -- "$target"
    tar --same-permissions --no-same-owner --strip-components=1 -C "$target" -xzf "$download"
    rm -f -- "$download"
    trap - EXIT
    cd "$target"
    sha256sum --check --quiet files.sha256
    echo "Архив проверен. Каталог установки $target."
    case "$mode" in
        --extract-only) return 0 ;;
        --upgrade) exec bash ./px.sh upgrade "$prior" ;;
        --install) exec bash ./px.sh install ;;
    esac
}
install_proofxiv "$@"
