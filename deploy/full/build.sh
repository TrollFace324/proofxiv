#!/usr/bin/env bash
# Helper for the installer. Only one container runs at a time.
set -euo pipefail
cd "$(dirname "$0")"
: "${PX_STACK:?}" "${PX_SITE:?}" "${PX_FILES:?}"
source images.env
base=(--rm --name "${PX_STACK}-build" --network bridge --cpus=1 --pids-limit=160
      --cap-drop=ALL --security-opt no-new-privileges
      --mount "type=bind,src=$PWD/proofxiv-src.tar.gz,dst=/input/proofxiv-src.tar.gz,readonly")
if [[ -f .use-slice ]]; then base+=(--cgroup-parent=proofxiv.slice); fi
if [[ -n $(docker ps -aq --filter "label=com.docker.compose.project=$PX_STACK") ]]; then
    echo "Сборка остановлена. Для этого проекта уже созданы контейнеры." >&2
    exit 1
fi
echo "1/2. Установка зависимостей API"
data=(-v "${PX_STACK}_files:/data")
if [[ -n ${PX_UPGRADE_FROM:-} ]]; then data=(--tmpfs /data:size=1m); fi
docker run -i "${base[@]}" --memory=400m --memory-swap=400m --cap-add=CHOWN --cap-add=FOWNER \
  --mount "type=bind,src=$PWD/requirements.txt,dst=/input/requirements.txt,readonly" \
  -v "${PX_STACK}_python:/opt/px" "${data[@]}" \
  "$PX_PYTHON" sh -eu <build-api.sh
echo "2/2. Установка готового Next.js"
docker run -i "${base[@]}" --memory=160m --memory-swap=160m \
  --mount "type=bind,src=$PWD/install-native.cjs,dst=/input/install-native.cjs,readonly" \
  --mount "type=bind,src=$PWD/standalone.tar.gz,dst=/input/standalone.tar.gz,readonly" \
  -v "${PX_STACK}_web:/out" -e PX_SITE -e PX_FILES \
  "$PX_NODE" sh -eu <build-web.sh
