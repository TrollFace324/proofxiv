#!/bin/sh
set -eu
mkdir -p /src /opt/px/app
cd /src
tar -xzf /input/proofxiv-src.tar.gz server protocol
python -m venv /opt/px
export PATH=/opt/px/bin:$PATH PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
pip install -q --require-hashes --only-binary=:all: -r /input/requirements.txt
pip install -q --no-deps ./protocol ./server
pip check
cp -r server/alembic.ini server/migrations /opt/px/app/
proofxiv-server --help >/dev/null
chown 65532:65532 /data
chmod 700 /data
printf 'API build peak (bytes) '
cat /sys/fs/cgroup/memory.peak
touch /opt/px/.ready
