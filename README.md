# RelayBench

**Linux IPC Performance Laboratory**

> Provisional README for the foundation milestone (M1). It describes what is
> implemented today. Planned features are listed separately and are not yet
> available.

RelayBench measures request/response round trips between a client process and
a forked service process over Linux IPC. It is written in C11 and builds a
single executable, `ipcbench`.

## Current capabilities

The client sends a 4-byte length followed by the payload. The service replies
with a 4-byte value. A length of zero tells the service to shut down, and gets
no reply.

**Transports**

- `pipe`: two anonymous pipes (request and reply), created before `fork()`.
  Short reads and writes and `EINTR` are retried. EOF or a write error in the
  middle of a message is fatal.
- `shm`: an anonymous `MAP_SHARED` mapping containing a process-shared
  pthread mutex and condition variable, header/full/replied state flags, and
  one fixed 256 KiB data slot. Messages larger than the slot are sent in
  consecutive slot-sized chunks. All waits are predicate loops around
  `pthread_cond_wait`, with no spinning or sleeping.

**Modes**

- `crc`: the service computes CRC-32 (IEEE 802.3) incrementally as bytes
  arrive and returns it.
- `transfer`: the service returns the number of payload bytes it received.

**The two `transfer` modes do different receiver-side work, so they are not
directly comparable.** The pipe service `read()`s every payload byte into a
private buffer (a kernel-to-user copy). The shared-memory service only reads
chunk metadata and never accesses the payload bytes. Only the client's copy
into the shared slot happens. In `crc` mode both services read every byte.

**Measurement.** Each run sweeps every power of two from 1 B to 1 MiB.
- Untimed setup: the payload is filled from `/dev/urandom` once, and the
  expected values are precomputed.
- Correctness checks run first: the canonical CRC vector and six chunk-boundary
  sizes.
- Then, for each size: untimed warmups, followed by timed round trips
  measured with `CLOCK_MONOTONIC`.
- Every reply, warmup or timed, is verified outside the timed interval.
- Raw per-sample latencies are written to CSV.

## Requirements

Linux only: the code uses `F_GETPIPE_SZ` and process-shared condition
variables. You need a C11 compiler (GCC is what has been tested), GNU make,
and Python 3 for the tests. Docker can provide all of these on macOS or
Windows.

## Build and run on Linux

```sh
make                     # cc -O2 -std=c11 -Wall -Wextra -Wpedantic ... -pthread
./ipcbench pipe crc 100 10 /tmp/pipe-crc.csv
```

```
ipcbench pipe|shm crc|transfer SAMPLES WARMUPS OUTPUT.csv
```

- `SAMPLES`: 1 to 1,000,000 timed round trips per message size.
- `WARMUPS`: 0 to 1,000,000 untimed round trips per message size.
- The CSV has the columns `service,mode,bytes,sample,latency_ns`.
- A summary line goes to stderr.

## Docker

The image is based on `debian:bookworm-slim`, pinned by digest. The apt
package versions installed on top of it are recorded in
[docs/validation.md](docs/validation.md) but not pinned. The Dockerfile is
written to build natively for `linux/arm64` (Apple Silicon) and `linux/amd64`.
Only the arm64 build has been verified so far.

```sh
docker build --platform linux/arm64 -t relaybench-dev .
docker run --rm --init relaybench-dev                    # make test
docker run --rm --init relaybench-dev make sanitize
docker run --rm --init relaybench-dev ./ipcbench shm crc 100 10 /tmp/shm-crc.csv
```

Pass `--init` so that orphaned processes are reaped inside the container.

On macOS, Docker Desktop runs containers inside a Linux virtual machine.
Results obtained there come from a virtualized Linux environment, not from
bare-metal Linux.

## Testing

| Command | What it checks |
|---|---|
| `make test` | CRC reference test, end-to-end tests, and short-I/O fault injection |
| `make crc-test` | The CRC-32 code against Python's `zlib.crc32` (fixed seed) |
| `make strict` | The default build with `-Werror` added |
| `make sanitize` | End-to-end tests under AddressSanitizer + UndefinedBehaviorSanitizer |

Each test invocation has a time limit and runs in its own process group. If a
process outlives the client, the test fails.

See [docs/validation.md](docs/validation.md) for the commands and results from
the most recent validation.

## Current limitations

- **Shared-memory peer death:** if either shared-memory process dies
  unexpectedly, the other can block forever. Killing the client with SIGKILL
  leaves the service orphaned and blocked. The pipe transport does not have
  this problem, because the survivor sees EOF or `EPIPE`.
- **Fixed slot size:** the shared-memory slot is fixed at 256 KiB at compile
  time.
- **Fixed sizes:** the message sizes are fixed to powers of two from 1 B to
  1 MiB.
- **Transfer modes not comparable:** see the asymmetry described above.
- **No experiment tooling yet:** there is no CPU affinity control, no
  repeated-run harness, no statistical analysis and no plotting.
- **No published results:** no performance results are published yet.
  Timings from the test suite are only correctness exercises.

## Planned work (not implemented)

- A Unix domain stream socket transport.
- A runtime-configurable shared-memory slot.
- A receiver private-copy workload, so the transports can be compared on
  equal terms.
- Lifecycle hardening against peer death.
- Controlled repeated experiments with environment metadata and CPU affinity.
- Statistical analysis and reporting.

## Provenance

RelayBench grew out of a university operating systems course project. It
includes course-provided CRC-32 code, and it was developed with AI
assistance. See [PROVENANCE.md](PROVENANCE.md). There is no open-source
license.
