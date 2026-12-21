#!/usr/bin/env bash
# Resolve the rolling Debian 13 tag once per run. Do not commit a digest.
set -euo pipefail
docker pull debian:13 >&2
image=$(docker image inspect debian:13 --format '{{index .RepoDigests 0}}')
[[ "$image" =~ ^(docker.io/library/)?debian@sha256:[a-f0-9]{64}$ ]]
echo "image=$image"
# A complete UTC day allows the Debian snapshot mirror time to ingest updates.
echo "snapshot=$(date -u -d yesterday +%Y%m%dT000000Z)"
echo "matrix=$(python3 -B .github/release_info.py matrix)"
