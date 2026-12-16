#!/usr/bin/env bash
# Offline smoke test. Put the exact archive pinned by install.sh in .dev/release/ first.
set -euo pipefail
unset CDPATH
root=$(cd "$(dirname "$0")/../.." && pwd -P)
export archive="$root/.dev/release/proofxiv-full.tar.gz"
[[ -s $archive ]] || { echo "Missing $archive" >&2; exit 1; }
tmp=$(mktemp -d "$root/.dev/test-install.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
export HOME="$tmp/home" TMPDIR="$tmp"
mkdir -p "$HOME" "$tmp/tests/work"
cd "$tmp/tests/work"

curl() {
    while (( $# )); do
        if [[ $1 == -o || $1 == --output ]]; then cp -- "$archive" "$2"; return; fi
        shift
    done
    return 2
}
ss() { :; }
docker() {
    case "$*" in
        info*Architecture*) echo x86_64 ;;
        info*CgroupVersion*) echo '2 cgroupfs' ;;
        'compose version'|ps\ *|volume\ ls*) : ;;
        run\ *) touch .preflight ;;
        *) return 2 ;;
    esac
}
export -f curl ss docker

fail() { cat "$tmp/log" >&2; echo "FAIL $*" >&2; exit 1; }
# Valid choices reach the preflight probe, then EOF stops the domain prompt.
attempt() {
    if printf '%b' "$1" | bash "$root/install.sh" >"$tmp/log" 2>&1; then
        fail "unexpected success for $1"
    fi
}
installed() {
    [[ -f $1/.preflight && ! -e $1/.env ]] || fail "preflight in $1"
    (cd "$1" && sha256sum --quiet --check files.sha256) || fail "contents of $1"
}
snapshot() {
    find "$tmp/tests" "$HOME" -printf '%p %y %l\n' -type f -exec sha256sum {} + | LC_ALL=C sort
}
reject() {
    local before
    before=$(snapshot)
    attempt "$1"
    [[ $(snapshot) == "$before" ]] || fail "changed files for $1"
}

mkdir existing
ln -s existing link
ln -s missing dangling
for name in ../escape existing link dangling . .. /root name,comma; do reject "2\n$name\n"; done
for name in compose.yaml .env.example .env .built .previous .pending-upgrade .px.lock .use-slice; do
    echo keep >"$name"
    reject '1\n'
    rm -- "$name"
done
ln -s missing px.sh
reject '1\n'
rm -- px.sh
archive=/dev/null reject '2\nbad-checksum\n'
for name in README.md .gitignore LICENSE; do echo "$name" >"$name"; done
attempt '1\n'
installed .
reject '1\n'
for name in README.md .gitignore LICENSE; do
    [[ $(cat "$name") == "$name" ]] || fail "overwrote $name"
done
attempt '2\ncustom\n'
installed custom
attempt '2\n\n'
installed proofxiv-full
# The common curl | bash path needs a controlling terminal for both prompts.
export installer="$root/install.sh" SHELL=/bin/bash
if printf 'bad\n2\n../escape\nmy site\ninvalid\n\nowner\ninvalid\n\n' |
    timeout 15 script -qec 'cat "$installer" | bash' /dev/null >"$tmp/log" 2>&1; then
    fail 'accepted invalid configuration'
fi
installed 'my site'
grep -q 'Нужны два разных домена' "$tmp/log" || fail 'missing domain validation'
bash "$root/install.sh" --extract-only </dev/null >"$tmp/log" 2>&1 || fail --extract-only
[[ -f $HOME/proofxiv-full/px.sh && ! -e $HOME/proofxiv-full/.preflight ]] || fail --extract-only
mkdir "$tmp/upgrade"
if HOME="$tmp/upgrade" bash "$root/install.sh" --upgrade existing </dev/null >"$tmp/log" 2>&1; then
    fail 'accepted empty upgrade source'
fi
[[ -f $tmp/upgrade/proofxiv-full/px.sh ]] || fail 'upgrade destination'
grep -q 'Не найдена установленная сборка' "$tmp/log" || fail 'upgrade validation'
echo 'PASS install.sh'
