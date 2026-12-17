#!/usr/bin/env bash
# ProofXiv Full for Debian x86-64. The final line runs only after the whole function is received.
set -euo pipefail
unset CDPATH TAR_OPTIONS GLOBIGNORE

choose_directory() {
    local choice name
    # With curl | bash, stdin contains the installer itself. Read answers from SSH.
    if [[ $- == *s* && ! -t 0 ]]; then
        if ! { exec 0</dev/tty; } 2>/dev/null; then
            echo 'Запусти установку в интерактивной SSH-сессии или выбери --extract-only.' >&2
            return 1
        fi
    fi
    printf 'Куда установить ProofXiv?\n  1) В текущую папку %s\n  2) В новую подпапку здесь\n' "$base"
    while true; do
        read -rp 'Выбери 1 или 2 > ' choice || return 1
        case "$choice" in
            1) target=$base; return 0 ;;
            2) break ;;
            *) echo 'Введи 1 или 2.' >&2 ;;
        esac
    done
    while true; do
        read -rp 'Имя новой папки [proofxiv-full] > ' name || return 1
        name=${name:-proofxiv-full}
        if [[ $name == . || $name == .. || $name == */* || $name == *[[:cntrl:]]* ]]; then
            echo 'Введи одно имя папки без пути.' >&2
        elif [[ $name == *[',:"']* ]]; then
            echo 'Для Docker выбери имя без запятых, двоеточий и двойных кавычек.' >&2
        elif [[ -e "$base/$name" || -L "$base/$name" ]]; then
            echo 'Такое имя уже занято. Введи другое.' >&2
        else
            target="${base%/}/$name"
            return 0
        fi
    done
}

# Verify the whole release in a private directory on the destination filesystem.
unpack_release() (
    local stage file name
    stage=$(mktemp -d -- "$base/.proofxiv-install.XXXXXXXX")
    trap 'rm -rf -- "$stage"' EXIT
    echo "Загружаю ProofXiv $version."
    curl -q --proto '=https' --proto-redir '=https' --fail --silent --show-error --location \
        --retry 3 --connect-timeout 20 --max-time 300 \
        "https://github.com/TrollFace324/proofxiv/releases/download/$version/proofxiv-full.tar.gz" \
        -o "$stage/archive.tar.gz"
    if [[ $(sha256sum <"$stage/archive.tar.gz" | cut -d' ' -f1) != "$expected" ]]; then
        echo 'Контрольная сумма SHA-256 не совпала. Установка отменена.' >&2
        exit 1
    fi
    tar --same-permissions --no-same-owner --strip-components=1 -C "$stage" -xzf "$stage/archive.tar.gz"
    rm -- "$stage/archive.tar.gz"
    (cd "$stage" && sha256sum --check --quiet files.sha256)

    if [[ $target != "$base" ]]; then
        mv -nT -- "$stage" "$target"
        [[ ! -d $stage ]] || { echo "Имя $target уже занято." >&2; exit 1; }
        trap - EXIT
        exit 0
    fi

    # A source checkout may already contain these three non-runtime files.
    for name in README.md LICENSE .gitignore; do
        if [[ -f $target/$name && ! -L $target/$name ]]; then
            mv -- "$stage/$name" "$stage/proofxiv-full.${name#.}"
        fi
    done
    shopt -s dotglob
    for file in "$stage"/*; do
        name=${file##*/}
        if [[ -e $target/$name || -L $target/$name ]]; then
            echo "Файл $name уже существует. Выбери новую подпапку." >&2
            exit 1
        fi
    done
    # All archive entries are regular files. Hard links never replace existing names.
    ln -t "$target" -- "$stage"/*
    if [[ -f $stage/proofxiv-full.gitignore ]]; then
        echo 'Твой .gitignore сохранён. Проверь правила из proofxiv-full.gitignore для .env и резервных копий.'
    fi
)

update_full() (
    local work
    [[ -s .env && -s .built && -s px.sh && -s compose.yaml ]] || {
        echo 'Перейди в каталог установленной сборки ProofXiv Full.' >&2
        exit 1
    }
    command -v python3 >/dev/null || { echo 'Для обновления нужен Python 3.11+.' >&2; exit 1; }
    base=$(pwd -P)
    work=$(mktemp -d -- "$base/.proofxiv-update.XXXXXXXX")
    trap 'rm -rf -- "$work"' EXIT
    target="$work/release"
    unpack_release
    python3 -I "$target/update.py" "$mode"
)

install_proofxiv() {
    local version=full-v1.1.0
    local expected=5a7ed548ad555f775313f55547bcfe3495eea9a4bffc61a6469f21f110f9083f
    local base target
    local mode=${1:---install}
    local prior='' binary name
    umask 077
    case "$mode" in
        --install|--extract-only) [[ $# -le 1 ]] || return 2 ;;
        --check-update|--update)
            [[ $# -eq 1 ]] || return 2
            update_full
            return ;;
        --rollback)
            [[ $# -eq 1 && -f .px-update/update.py ]] || { echo 'Нет сохранённого обновления Full.' >&2; return 2; }
            exec python3 -I .px-update/update.py --rollback ;;
        --upgrade)
            [[ $# -eq 2 && -d $2 ]] || { echo 'Укажи папку предыдущей установки.' >&2; return 2; }
            prior=$(cd -- "$2" && pwd -P) ;;
        *) echo "Usage: bash install.sh [--extract-only | --upgrade OLD_DIRECTORY | --check-update | --update | --rollback]" >&2; return 2 ;;
    esac
    if [[ $mode == --install ]]; then
        base=$(pwd -P)
        choose_directory
    else
        # Preserve the non-interactive destinations of existing automation.
        base=$HOME
        target="$base/proofxiv-full"
    fi
    if [[ $target == "$base" ]]; then
        for name in px.sh .env .built .previous .pending-upgrade .px.lock .use-slice; do
            if [[ -e $target/$name || -L $target/$name ]]; then
                echo "Найден $name. Для новой установки выбери подпапку." >&2
                echo 'Если ProofXiv уже распакован, используй bash px.sh status или bash px.sh install.' >&2
                return 1
            fi
        done
    elif [[ -e "$target" || -L "$target" ]]; then
        echo "Папка $target уже существует. Её содержимое сохранено." >&2
        echo 'Если установка уже началась, открой эту папку и выполни bash px.sh status или bash px.sh install.' >&2
        return 1
    fi
    for binary in curl sha256sum tar mktemp mv ln; do
        command -v "$binary" >/dev/null || { echo "Не найдена команда $binary." >&2; return 1; }
    done
    if [[ $mode != --extract-only ]]; then
        for binary in docker ss flock; do
            command -v "$binary" >/dev/null || { echo "Не найдена команда $binary." >&2; return 1; }
        done
        docker compose version >/dev/null
        docker info --format '{{.Architecture}}' >/dev/null
    fi

    unpack_release
    cd "$target"
    echo "Архив проверен. Каталог установки $target."
    case "$mode" in
        --extract-only) return 0 ;;
        --upgrade) exec bash ./px.sh upgrade "$prior" ;;
        --install) exec bash ./px.sh install ;;
    esac
}
install_proofxiv "$@"
