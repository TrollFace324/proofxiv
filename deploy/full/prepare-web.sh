#!/usr/bin/env bash
# On a build machine: bash deploy/full/prepare-web.sh .dev/web-release
# The runtime installer restores the platform-specific @img packages from the lockfile.
set -euo pipefail
if [[ $# != 1 || -z $1 ]]; then
    echo "Usage: bash deploy/full/prepare-web.sh OUTPUT_DIRECTORY" >&2
    exit 2
fi
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
root=$(cd "$here/../.." && pwd -P)
source "$here/images.env"
[[ $PX_NODE == *@sha256:* ]] || { echo 'PX_NODE must be pinned by digest.' >&2; exit 1; }
mkdir -p -- "$1" "$root/.dev"
out=$(cd -- "$1" && pwd -P)
stage=$(mktemp -d "$root/.dev/pxforkweb.XXXXXXXX")
trap 'rm -f -- "$stage/standalone.tar.gz" "$stage/WEB-NOTICES.txt"; rmdir -- "$stage"' EXIT

# Pipe only the checked-in web sources. No host paths, secrets or Docker
# socket are mounted. Keep stdout binary-clean for the result tar stream.
inputs=(package.json package-lock.json next.config.ts postcss.config.mjs tsconfig.json src)
if [[ -d "$root/web/public" ]]; then inputs+=(public); fi
build=$(cat <<'CONTAINER'
exec 3>&1 1>&2
mkdir -p .dev/cache web result
export TMPDIR="$PWD/.dev" npm_config_cache="$PWD/.dev/cache"
cd web
tar -xf -
export NEXT_TELEMETRY_DISABLED=1 API_INTERNAL_URL=http://api:8000
export NEXT_PUBLIC_API_URL=https://pxsite-3f22268.invalid
export NEXT_PUBLIC_SITE_URL="$NEXT_PUBLIC_API_URL"
export NEXT_PUBLIC_FILES_URL=https://pxfiles-3f22268.invalid
export NODE_OPTIONS=--max-old-space-size=440 RAYON_NUM_THREADS=1 UV_THREADPOOL_SIZE=2
npm ci --no-audit --no-fund --maxsockets=4
grep -qF 'const nextConfig: NextConfig = {' next.config.ts
sed -i '/const nextConfig: NextConfig = {/a\  output: "standalone", experimental: {cpus: 1, webpackMemoryOptimizations: true},' next.config.ts
npm run build -- --webpack
test -s .next/standalone/server.js
cp -a .next/static .next/standalone/.next/
if [ -d public ]; then cp -a public .next/standalone/; fi

# Include license texts from all installed packages, including client bundles
# that Next.js no longer exposes as separate server-side dependencies.
node <<'NODE'
const fs = require("node:fs");
const notices = fs.openSync("../result/WEB-NOTICES.txt", "w");
function collect(dir) {
  for (const name of fs.readdirSync(dir).sort()) {
    const path = dir + "/" + name;
    const info = fs.lstatSync(path);
    if (info.isDirectory()) collect(path);
    else if (info.isFile() && /^(?:licen[cs]es?|copying|notices?|third[-_ ]?party[-_ ]?notices?)(?:$|[._ -])/i.test(name)) {
      fs.writeFileSync(notices, "\n\n==== " + path + " ====\n\n");
      fs.writeFileSync(notices, fs.readFileSync(path));
    }
  }
}
collect("node_modules");
fs.closeSync(notices);
NODE
test -s ../result/WEB-NOTICES.txt
cd .next/standalone
test -d .next/static
grep -rqF 'pxsite-3f22268.invalid' .next/static
grep -rqF 'pxfiles-3f22268.invalid' .next
# BusyBox tar matches exclusions against the full path, including "./".
tar --exclude='./node_modules/@img/sharp-*' -czf ../../../result/standalone.tar.gz .
cd ../../../result
tar -tzf standalone.tar.gz > ../.dev/archive-list
if grep -Fq 'node_modules/@img/sharp-' ../.dev/archive-list; then
    echo 'Unexpected native sharp dependencies in standalone archive.' >&2
    exit 1
fi
tar -cf - standalone.tar.gz WEB-NOTICES.txt >&3
CONTAINER
)

tar -C "$root/web" -cf - "${inputs[@]}" |
    MSYS_NO_PATHCONV=1 docker run --rm -i --name "pxforkweb-$$-$RANDOM" \
        --platform linux/amd64 --user node --workdir /home/node \
        --cpus=1 --memory=896m --memory-swap=896m --pids-limit=160 \
        --security-opt no-new-privileges --cap-drop=ALL \
        "$PX_NODE" sh -euc "$build" |
    tar -C "$stage" -xf - standalone.tar.gz WEB-NOTICES.txt
for file in standalone.tar.gz WEB-NOTICES.txt; do
    test -s "$stage/$file"
    mv -f -- "$stage/$file" "$out/$file"
done
(cd "$out" && sha256sum standalone.tar.gz WEB-NOTICES.txt)
