#!/usr/bin/env bash
# Run on a disposable GitHub-hosted Ubuntu runner. The build and tests use
# the same stripped program. Only ccache objects survive across jobs.
set -euo pipefail
: "${DEBIAN_IMAGE:?}" "${DEBIAN_SNAPSHOT:?}" "${TARGET:?}" "${GITHUB_SHA:?}"
cache="${RUNNER_TEMP:?}/ccache"
mkdir -p "$cache" dist
builder=$(docker run -d -v "$cache:/ccache" -w /src \
  -e CCACHE_DIR=/ccache -e DEBIAN_IMAGE -e DEBIAN_SNAPSHOT -e TARGET -e GITHUB_SHA \
  "$DEBIAN_IMAGE" sleep infinity)
trap 'docker rm -f "$builder" >/dev/null' EXIT
git ls-files -z | tar cf - --null -T - | docker cp - "$builder:/src"
docker exec "$builder" bash .github/release.sh
docker cp "$builder:/src/dist/." dist/
docker network disconnect bridge "$builder"
bash .github/linux/smoke.sh "$builder"
