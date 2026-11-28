#!/bin/sh
# Run tools/run_benchmarks.py inside the RelayBench container, with results
# persisted to ./benchmarks/results on the host. Run from the repository root.
#   tools/campaign_docker.sh start benchmarks/configs/exp-a.json
#   tools/campaign_docker.sh run benchmarks/results/<campaign-id> [--retry-failed]
#   tools/campaign_docker.sh summarize|status|validate benchmarks/results/<campaign-id>
# The source tree is copied into the container (read-only mount) and ipcbench
# is rebuilt there; the runner refuses to resume if the binary or the source
# hashes differ from the campaign manifest.
set -eu
IMAGE=${RB_IMAGE:-relaybench-dev}   # build with: docker build -t relaybench-dev .
PLATFORM=${RB_PLATFORM:-linux/arm64}
DIRTY=no
[ -n "$(git status --porcelain)" ] && DIRTY="yes (uncommitted changes; see source_sha256)"
mkdir -p benchmarks/results
exec docker run --rm --init --network none --platform "$PLATFORM" \
  -v "$PWD":/ro:ro -v "$PWD/benchmarks/results":/tmp/w/benchmarks/results \
  -e RB_GIT_SHA="$(git rev-parse HEAD)" -e RB_GIT_DIRTY="$DIRTY" \
  -e RB_IMAGE="$IMAGE" -e RB_IMAGE_ID="$(docker image inspect "$IMAGE" -f '{{.Id}}')" \
  -e RB_BASE_DIGEST="$(sed -n 's/^FROM //p' Dockerfile)" -e RB_HOST_ARCH="$(uname -m)" \
  -e RB_ENV_DESCRIPTION="native $PLATFORM Linux guest under Docker Desktop virtualization on an Apple Silicon host (not bare-metal Linux)" \
  "$IMAGE" sh -c 'cd /ro && tar --exclude=./benchmarks/results --exclude=./logs --exclude=./.git -cf - . | (cd /tmp/w && tar -xf -) && cd /tmp/w && make -s CC=gcc ipcbench >/dev/null && exec python3 -B tools/run_benchmarks.py "$@"' sh "$@"
