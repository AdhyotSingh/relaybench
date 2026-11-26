# RelayBench development and test environment (Linux; arm64 or amd64).
#
# Base: Debian 12 "bookworm" slim, pinned by multi-arch index digest
# (resolved 2026-11-26). Docker selects the platform-specific image, so the
# same file builds natively on Apple Silicon (linux/arm64) and on x86-64.
# apt package versions are not pinned; docs/validation.md records the
# versions that were actually installed when this milestone was validated.
FROM debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e

# gcc provides cc, libasan/libubsan and binutils (readelf); libc6-dev provides
# headers, libpthread and libdl; python3 runs the test harness.
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc libc6-dev make python3 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY . .
RUN make CC=gcc

# Run with --init so orphaned processes are reaped (see README).
CMD ["make", "test"]
