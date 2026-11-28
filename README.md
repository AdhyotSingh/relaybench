# RelayBench

**Linux IPC Performance Laboratory**

> Provisional README (milestones M2–M5). It describes what is implemented
> today. Planned features are listed separately and are not yet available.
> No performance results are published yet.

RelayBench measures synchronous request/response round trips between a
client process and a forked service process over Linux IPC. It is written in
C11 and builds a single executable, `ipcbench`. Three transports are
combined with three receiver workloads, giving nine configurations.

## Transports

| Transport | Mechanism | Payload path |
|---|---|---|
| `pipe` | Two anonymous pipes (request, reply), created before `fork()` | Client `write()` → kernel pipe buffer → service `read()` |
| `socket` | `socketpair(AF_UNIX, SOCK_STREAM, 0)`, one full-duplex descriptor per side | Client `write()` → kernel socket buffer → service `read()` |
| `shm` | One anonymous `MAP_SHARED` mapping: process-shared mutex and condition variable, protocol flags and one data slot of run-time capacity; the mutex is robust (see Failure handling) | Client `memcpy()` into the slot; the service consumes the slot in place |

`pipe` and `socket` share the same stream framing and exact-length I/O code
(`src/io.c`). A request is a 4-byte length followed by the payload, and the
reply is a 4-byte value. A length of zero means shutdown and gets no reply.
Short reads and writes and `EINTR` are retried. EOF or an error in the middle
of a value is fatal. `SIGPIPE` is ignored, so a broken peer shows up as
`EPIPE` or EOF and the client exits with an error. Each process closes the
other side's descriptors after `fork()`.

For `socket`, the actual `SO_SNDBUF` and `SO_RCVBUF` values of both ends are
printed to stderr. These are kernel accounting limits that include
bookkeeping overhead. They are not the number of payload bytes a write can
buffer.

**Shared-memory slot.** The slot capacity is chosen with `--slot-size`
(default 256 KiB, range 1 B to 16 MiB). It is validated, the mapping length
is computed with an overflow check, and the capacity is fixed before
`fork()`. Each side keeps its own private copy of the capacity and never
trusts the value stored in shared memory. A message of `L` bytes is sent as
`ceil(L / capacity)` consecutive slot handoffs, and the last one may be
shorter. The client never overwrites a full slot. Every wait is a predicate
loop around `pthread_cond_wait()`, with no spinning or sleeping. The service
rejects any chunk that is empty, larger than the capacity, or larger than
the bytes remaining in the message. There is one slot only, with no ring
buffer and no lock-free path.

## Receiver workloads

| Workload | Service action | Reply |
|---|---|---|
| `handoff` (legacy alias: `transfer`) | Acknowledges receipt through the transport's natural receive path | Bytes received |
| `copy` | Materializes the whole message in receiver-owned private memory | Bytes received |
| `crc` | Computes IEEE CRC-32 incrementally over every byte, across arbitrary chunk boundaries | CRC-32 |

**Receiver-side memory movement per message:**

| | `handoff` | `copy` | `crc` |
|---|---|---|---|
| `pipe`, `socket` | Kernel copies every byte into a reusable 256 KiB scratch buffer (`read()`), and the payload is then discarded | Kernel copies every byte directly into the right offset of the private buffer (`read()`), with no intermediate user-space copy | `read()` into scratch, then CRC over the scratch bytes |
| `shm` | **Payload bytes are never accessed.** Only chunk metadata is read. | `memcpy()` of each chunk from the slot into the right offset of the private buffer | CRC read directly from the slot |

`handoff` is therefore **asymmetric** across transports: a stream transport's
handoff includes a kernel-to-user copy, and shared memory's does not. `copy`
gives every transport an **equivalent result**: every byte ends up in
receiver-owned private memory. The underlying operations still differ: a
kernel copy through `read()` for streams, a user-space `memcpy()` from the
slot for `shm`. `crc` reads every byte on every transport.

**Copy workload details.**
- The private buffer is allocated and pre-faulted in the service before the
  first message, never inside a timed exchange.
- **Optimization prevention:** stores into the buffer are kept alive in two
  ways. The buffer is heap memory reachable from the workload state, which
  the separate verification path reads later. After each copy an empty
  `__asm__ volatile` statement with a `"memory"` clobber also takes the
  buffer address, which still holds under whole-program optimization. It
  emits no instructions. The `-O2` object code was inspected: the `memcpy`
  call is present.
- **Correctness validation is separate from measurement:** timed and warmup
  copy exchanges do no checksum or buffer comparison. During the untimed
  pre-flight, each copy exchange is followed by a control request
  (`length = 0xFFFFFFFF`, no payload). On that request the service compares
  its private copy byte by byte against payload bytes it regenerates
  independently from the seed, without ever seeing the client's buffer. It
  replies 0 on success or `1 + offset` of the first mismatch, then poisons
  the compared range so that stale content cannot pass a later check.
  - The request covers exactly the last completed message.
  - It is rejected, with a distinct reply `0xFFFFFFFF`, in these cases:
    before any message, when repeated, or in a non-copy workload. A
    rejected request never counts as a vacuous success.
  - `0xFFFFFFFF` cannot collide with a data length (at most 16 MiB) or a
    mismatch reply, which is enforced by a static assertion.

**Payload.** Message bytes are a deterministic function of `--seed` and the
byte offset (splitmix64), so runs and failures are reproducible. The
coursework version read the payload from `/dev/urandom`.

## Measurement

- **Untimed setup:** start the service, fill the payload, precompute the
  expected reply for every size, and open the CSV.
- **Untimed pre-flight correctness checks:** the canonical CRC vector
  `123456789`, then sizes around the transport's chunking boundaries:
  1, u−1, u, u+1, 2u−1, 2u+1, 3u+7, largest−1 and largest. Here u is the slot
  capacity for `shm`, and both 64 KiB and 256 KiB for the stream transports.
  For `copy` the private copy is verified after each one.
- **For each size:** untimed warmups, then timed round trips measured with
  `CLOCK_MONOTONIC`. Each timed interval covers exactly one
  `transport_exchange()` call, which includes the receiver's workload. Every
  reply, warmup or timed, is compared with the precomputed value after the
  clock stops. A mismatch is fatal.
- Raw per-sample latencies go to the CSV, and a summary goes to stderr.

## Failure handling (fail-stop)

If either process terminates unexpectedly, or shared state can no longer be
trusted, the benchmark **stops**:
- It prints a diagnostic.
- It exits with status 1.
- It leaves no service process behind.
- It produces no `OUTPUT.csv`.

Nothing is recovered, repaired or continued. This is not production fault
tolerance, and there is no automatic state recovery. Three independent
mechanisms provide this behavior:

| Failure | Mechanism | Depends on shared-memory locks? |
|---|---|---|
| Service dies (any transport, any protocol state) | **Supervisor thread** in the client (`src/proc.c`), started right after `fork()`. It is the only code that reaps the service. It blocks in `waitid(WEXITED \| WNOWAIT)`, so an exit the client did not announce aborts the client with `_exit(1)` even while the main thread is stuck in a shared-memory wait. | No |
| Client dies (any transport) | **`PR_SET_PDEATHSIG(SIGKILL)`** requested by the service before it enters the protocol. The parent PID is captured before `fork()`. If `getppid()` no longer matches after registration, the client died in the fork/registration window and the service exits. | No |
| Peer dies holding the shm mutex | **Robust process-shared mutex.** A lock, or the re-lock inside `pthread_cond_wait`, that returns `EOWNERDEAD` or `ENOTRECOVERABLE` is fatal. `pthread_mutex_consistent()` is never called, because no invariant of the half-updated slot state can be restored. Nothing is unlocked that was not owned. | Yes (defense in depth) |

Additional rules:
- **Layering:** condition variables are not robust. A waiter whose peer dies
  *without* holding the mutex is never woken, so the bound on detection comes
  from the first two mechanisms, not from the robust mutex. The tests switch
  each layer off in turn to show this.
- **Stream transports:** they also see EOF, `EPIPE` or `ECONNRESET`, and
  whichever detection happens first ends the run. `SIGPIPE` stays ignored.
- **Single reaper:** the supervisor alone reaps the service. It reaps only
  while holding its own (process-private) mutex, after `WNOWAIT` has shown
  the exit. Any `kill()` of the service is issued under that mutex while the
  service is unreaped, so a recycled PID is never signaled.
- **Normal shutdown:** one 5 s deadline (CLOCK_MONOTONIC) starts *before*
  the shutdown request and covers both delivering the request and the
  service's exit. The client announces the exit to the supervisor first.
  - For `shm`, the request takes the shared mutex with
    `pthread_mutex_clocklock` against that deadline.
  - For streams, the request is a 4-byte write into a kernel buffer that the
    synchronous protocol guarantees is empty.
  - At the deadline the service is SIGKILLed and the run fails.
- **Other client exits:** a client error after `fork()` runs an exit hook that
  SIGKILLs the service and waits up to 5 s for it to be reaped.
- **Cleanup after abnormal exit:** shared-memory synchronization objects are
  destroyed only after a normal service exit. After an abnormal one they are
  only unmapped, because destroying an object abandoned mid-operation is not
  safe.
- **Output is all-or-nothing** for regular files. Rows are written to
  `OUTPUT.csv.partial.PID` in the same directory, which is renamed to
  `OUTPUT.csv` only after the service has exited cleanly. Failure paths
  remove the partial file.
  - Non-regular outputs (devices, FIFOs, symlinks) are written in place; for
    those, the exit status is the only completeness signal.
  - A client killed by SIGKILL cannot remove its partial file, but it never
    creates or replaces `OUTPUT.csv`.
  - A failed run never replaces an existing `OUTPUT.csv`.
  - The temporary file is created with `O_EXCL`, so it never reuses an
    existing file.
  - A failed `rename()` exits 1.
  - Publication is atomic within the file system but not crash-durable:
    there is no `fsync`.
- **Diagnostics:** the supervisor removes the partial output *before*
  writing its one-line diagnostic. If stderr were a pipe that nobody drains,
  that write could block. The runner and tests send stderr to regular files.

**Bounds and limits.**
- **What is bounded:** detection of a peer's *death*. It is driven by the
  kernel's exit notification, with no polling and no per-message timeouts.
  The test suite asserts a 2 s bound. Observed injection-to-cleanup times
  were milliseconds; see [docs/validation.md](docs/validation.md). This is
  not a hard real-time guarantee.
- **What is not bounded:** a peer that is alive but stalls *during an
  ordinary exchange* (stopped, deadlocked, or descheduled indefinitely). It
  is not detected, and the external test-harness or runner timeout is the
  safeguard. Only shutdown has a deadline (5 s).
- **Platform:** `PR_SET_PDEATHSIG` is Linux-specific. It fires when the
  thread that called `fork()` (the client's main thread) exits.

## Build and run (Linux)

```sh
make                      # cc -Iinclude -O2 -std=c11 -Wall -Wextra -Wpedantic ... -pthread
./ipcbench socket copy 100 10 /tmp/socket-copy.csv
```

### Command line

```
ipcbench [OPTIONS] TRANSPORT WORKLOAD SAMPLES WARMUPS OUTPUT.csv

  TRANSPORT   pipe | shm | socket
  WORKLOAD    handoff | copy | crc   ("transfer" = legacy alias for handoff)
  SAMPLES     timed round trips per message size, 1..1000000
  WARMUPS     untimed round trips per message size, 0..1000000
  OUTPUT.csv  raw per-sample latencies

options (SIZE = bytes, optionally suffixed K, KiB, M or MiB; binary units):
  --slot-size SIZE  shared-memory slot capacity, 1..16MiB (default 256KiB; shm only)
  --min-size SIZE   first sweep size (default 1)
  --max-size SIZE   last sweep size, at most 16MiB (default 1MiB)
                    the sweep doubles from --min-size and ends with --max-size
  --sizes LIST      explicit comma-separated sizes instead of a sweep
  --seed N          payload seed, 0..2^64-1 (default 20261128)
  --client-cpu N    pin the client (and its supervisor thread) to allowed CPU N
  --service-cpu N   pin the service to allowed CPU N (default: unpinned)
  -h, --help        show this help
```

- Options come before the positional arguments.
- The default sweep is unchanged from the coursework: every power of two from
  1 B to 1 MiB (21 sizes).
- With `--min-size A --max-size B` the sweep is A, 2A, 4A, … ≤ B, and B itself
  is appended if the doubling does not reach it exactly. For example,
  `--min-size 3 --max-size 100` gives 3, 6, 12, 24, 48, 96, 100.
- `--sizes` takes up to 4,096 sizes of 1 B to 16 MiB each, measured in the
  given order.
- The following exit with status 2 and print the usage text, before any
  process is forked or any file is created:
  - unknown or repeated options
  - out-of-range or overflowing numbers, or numbers with signs, whitespace or
    a base prefix
  - lowercase or unknown suffixes
  - empty `--sizes` entries
  - `--slot-size` with a transport other than `shm`
  - `--sizes` combined with `--min-size` or `--max-size`
  - `--min-size` greater than `--max-size`
- Runtime failures exit with status 1.
- Backward compatible: `ipcbench pipe|shm crc|transfer SAMPLES WARMUPS OUT.csv`
  still works. `transfer` is recorded as `handoff`.

### Output

CSV columns: `transport,workload,bytes,slot_bytes,sample,latency_ns`.
`workload` is always the canonical name. `slot_bytes` holds the effective
slot capacity for `shm` and is empty for `pipe` and `socket`.

> **Schema change (M2):** the coursework CSV was
> `service,mode,bytes,sample,latency_ns`. `service` was renamed `transport`,
> `mode` was renamed `workload`, and `slot_bytes` was added.

stderr reports transport facts (`request_pipe_bytes=…`,
`socket_*_so_sndbuf/so_rcvbuf=…`, or `shm_slot_bytes=… shm_mapping_bytes=…`)
and a final summary line with the seed.

## Experiments (M5)

`tools/run_benchmarks.py` (Python standard library only) runs reproducible
campaigns of repeated, independent `ipcbench` executions. Each campaign
gets:
- a new campaign directory
- a recorded randomized execution order and matched payload seeds
- environment and hash metadata
- per-run timeouts with process-group cleanup
- strict CSV validation
- safe resumption and failure records
- per-run and cross-run summaries

`tools/campaign_docker.sh` runs the runner inside the Docker image and keeps
the results in `benchmarks/results/`, which Git ignores. Configurations are
in `benchmarks/configs/`. See [docs/methodology.md](docs/methodology.md).

```sh
tools/campaign_docker.sh start benchmarks/configs/exp-a.json
tools/campaign_docker.sh run benchmarks/results/<campaign-id> [--retry-failed]
tools/campaign_docker.sh summarize benchmarks/results/<campaign-id>
```

No performance results or conclusions are published yet; that is M6.

## Source layout

```
src/main.c           CLI parsing and configuration
src/benchmark.c      pre-flight checks, timing loop, reply verification, CSV
src/transport.c      common lifecycle: start (init, fork), exchange, stop
src/transport_fd.c   pipe and Unix-socket transports
src/transport_shm.c  single-slot shared-memory transport
src/workload.c       handoff/copy/crc receivers, copy verification, payload
src/io.c             exact-length I/O and stream framing
src/proc.c           fail-stop errors, SIGPIPE, supervisor thread, PDEATHSIG
src/fault.c          test-only fault sites (empty unless -DRELAYBENCH_FAULTS)
src/crc32.c, include/crc32.h   course-provided CRC-32, unchanged
include/*.h          module interfaces
tests/               see Testing
tools/run_benchmarks.py, tools/campaign_docker.sh   experiment runner (M5)
benchmarks/configs/  experiment definitions; results/ is local and ignored
```

## Docker

The image is based on `debian:bookworm-slim`, pinned by digest. The apt
packages are not pinned. See [docs/validation.md](docs/validation.md).

```sh
docker build --platform linux/arm64 -t relaybench-dev .
docker run --rm --init relaybench-dev                    # make test
docker run --rm --init relaybench-dev make check         # strict + test + selftest + sanitize
```

Pass `--init` so that orphaned processes are reaped inside the container. On
macOS, Docker Desktop runs containers in a Linux virtual machine, not on
bare-metal Linux.

## Testing

| Command | What it checks |
|---|---|
| `make test` | CRC reference test, end-to-end suite (`tests/test.py`), fault injection (`tests/faults.py`), copy-verification protocol test (`tests/protocol_test.c`), optimized-copy evidence (`tests/copy_evidence.py`), stale-buffer mutation test (`tests/stale_mutation.py`), deterministic peer-failure suite (`tests/peer_failure.py`) |
| `make crc-test` | `crc32.c` against Python's `zlib.crc32` (fixed seed) |
| `make strict` | Benchmark and fault-hook builds with `-Werror` |
| `make selftest` | Negative controls for the test harness itself |
| (in `make test`) `tests/runner_test.py` | Experiment-runner validation against a synthetic benchmark (`tests/fake_ipcbench.py`) |
| `make sanitize` | Protocol, end-to-end, fault-hook and peer-failure suites under ASan + UBSan |
| `make check` | All of the above |

- **End-to-end suite:**
  - all nine combinations
  - the legacy alias
  - explicit sizes, size suffixes and sweep bounds
  - 16 MiB messages
  - shared-memory slot boundaries for nine capacities (including 1, 7, 4093
    and 65537) × three workloads
  - 24 seeded random stress configurations
  - help output
  - 51 rejected configurations
  - output failures
- **Fault injection:**
  - An `LD_PRELOAD` shim forces short reads and writes, 1-byte header
    fragments and periodic `EINTR` on `pipe` and `socket`.
  - The `ipcbench-fault` build, compiled with `-DRELAYBENCH_FAULTS`, adds
    test-only hooks: corrupted replies, corrupted private copies, and abrupt
    service exit. The benchmark binary contains none of these hooks.
- **Peer failure:** deterministic fault sites SIGKILL the service or the
  client at precise protocol states, on every transport and workload, with
  no sleeps. The tests confirm that the fault fired, the survivor's status
  and diagnostic, the latency, that no live process remains, and that no
  output file was produced. Layer-isolation and negative controls are
  included.
- **Harness protection:** every invocation runs in its own process group,
  under a time limit, with leftover-process and sanitizer-report detection.

See [docs/validation.md](docs/validation.md) for the exact commands, case
counts and results.

## Current limitations

- **Live but stalled peers are not detected** during the run (see Failure
  handling). Only peer *death* is bounded.
- **ENOTRECOVERABLE handling is untested.** It is handled in code, but the
  two-process protocol never unlocks an owner-dead mutex, so no test can
  reach it.
- **Linux-only** lifecycle protection (`PR_SET_PDEATHSIG`, `waitid`).
- **`handoff` is asymmetric across transports** (see above). Do not compare
  `shm` and stream `handoff` latencies as equivalent work.
- **No overlap:** one slot, one outstanding request, no batching or
  pipelining.
- **Experiment tooling is preliminary:** per-run and cross-run summaries
  only. There is no plotting or statistical inference yet (M6).
- **Virtualized environment:** measurements come from a Linux guest under
  Docker Desktop. vCPU affinity does not correspond to known physical
  cores.
- **No published results:** timings from the test suite are correctness
  exercises only.
- Stress tests exercise many interleavings, but they do not prove the
  absence of concurrency bugs.

## Planned work (not implemented)

- Statistical analysis and reporting (M6).

## Provenance

RelayBench grew out of a university operating systems course project. It
includes course-provided CRC-32 code, and it was developed with AI
assistance. See [PROVENANCE.md](PROVENANCE.md). There is no open-source
license.
