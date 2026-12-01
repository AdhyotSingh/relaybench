# RelayBench

**Reliable IPC performance comparisons through controlled experiments.**

Choosing an interprocess communication mechanism from a single latency
number can be misleading. CPU placement, synchronization, buffer capacity
and receiver-side memory operations all shape the result, and some of them
can change it more than the choice of mechanism does.

RelayBench addresses this with a C11 Linux benchmarking framework that
compares anonymous pipes, Unix domain sockets and shared memory under
explicitly defined workloads and controlled CPU placement. It combines
reproducible experiments, strict data validation and deterministic analysis
to expose the engineering trade-offs behind each measurement.

## Key findings

- **Up to 10.8× higher small-message latency.** Placing the two processes
  on different virtual CPUs instead of one multiplied 64-byte private-copy
  latency by 10.8× for pipes, 6.8× for shared memory and 5.7× for sockets.
  Each figure is the median of five matched ratios. 10.8× is the largest of
  these three medians, not the largest individual ratio observed (11.3×).
- **Approximately 73-fold latency difference between two buffer sizes.**
  Across vCPUs, a 1 MiB private-copy exchange took about 8.9 ms with a
  4 KiB shared-memory slot and 122 µs with a 1 MiB slot. The faster setting
  uses a slot 256 times larger.
- **10.7 GB/s effective payload throughput.** For 1 MiB private-copy
  exchanges on one vCPU, shared memory (256 KiB slot) achieved about twice
  the throughput of anonymous pipes (5.2 GB/s).
- **One additional byte, one additional chunk.** Growing a message from
  65,536 to 65,537 bytes, just past a 64 KiB slot, raised latency by
  about 33–35 µs across vCPUs. Each value in that range is one receiver
  workload's median matched increase.

These findings come from three controlled-placement campaigns (270
executions, 4.02 million timed round trips). The full published dataset has
7.11 million timed round trips from 495 validated benchmark executions in
nine campaigns. It is checksummed and publicly available, and the analysis
can be reproduced from it.

Measurements were collected in a virtualized ARM64 Linux guest under Docker
Desktop, **not on bare-metal hardware**. Comparisons use five independent
executions per configuration. They describe the tested environment, not
universal IPC performance.

## What RelayBench solves

| Engineering problem | Implemented approach | Practical benefit |
|---|---|---|
| CPU placement distorts IPC comparisons | CPU-affinity controls, with the effective masks read back and verified | Compare transports under the same controlled placement |
| Receivers do different amounts of work | Explicit handoff, private-copy and CRC workloads | Avoid treating unequal work as a transport difference |
| A fixed buffer size hides its effect on latency | Shared-memory slot capacity set at run time | Weigh latency against buffer memory |
| A dead or stalled peer can hang a benchmark | Process supervision, parent-death signals and robust mutexes for peer death; a separate runner timeout for live, stalled peers | Detect failures and reject incomplete runs |
| Benchmark results are hard to reproduce | Randomized, resumable campaigns with recorded seeds and checksummed data | Recompute the published statistics from raw data, or rerun the experiments |

## Selected results

Unless noted otherwise, each value is the median of five independent runs'
p50 latency for the `copy` (private-copy) workload with pinned placement.
Throughput, in parentheses, is calculated from total elapsed exchange time,
not from median latency. It is the effective synchronous payload throughput
with one outstanding request, not peak IPC or memory bandwidth. Observed
ranges and caveats are in [docs/results.md](docs/results.md).

### CPU placement

![Placement regimes](docs/figures/1-placement-regimes.svg)

Across all nine transport and workload combinations, every pinned 64 B run
had a p50 of 3.08–5.79 µs on one vCPU or 27.3–37.6 µs on different vCPUs.
Unpinned runs had latencies near one band or the other. Their actual
placement was not measured, so transport comparisons use only pinned runs.
The measurements do not establish what causes the gap.

### Transport comparison

Shared memory uses its default 256 KiB slot.

| | pipe | socket | shm |
|---|---|---|---|
| 64 B, same vCPU | 3.12 µs | 5.46 µs | 5.04 µs |
| 64 B, different vCPUs | 34.0 µs | 31.2 µs | 34.5 µs |
| 1 MiB, same vCPU | 199 µs (5.2 GB/s) | 135 µs (7.7 GB/s) | 96.3 µs (10.7 GB/s) |
| 1 MiB, different vCPUs | 809 µs (1.3 GB/s) | 257 µs (4.2 GB/s) | 222 µs (4.6 GB/s) |

No transport was fastest everywhere:
- **Same vCPU:** pipes ranked first in all five repetitions at every
  measured size through 16 KiB. From 32 KiB to 1 MiB, the order was always
  shm < socket < pipe. Only powers of two were measured, so the exact
  crossover size is not established.
- **Different vCPUs:** sockets ranked first in all five repetitions at
  every measured size through 4 KiB except 32 B, where pipes ranked first
  in one repetition. From 256 KiB to 1 MiB, the order was always
  shm < socket < pipe.

### Shared-memory slot capacity

![Shared-memory slot capacity](docs/figures/4-shm-capacity.svg)

These results are for a fixed 1 MiB message. They come from the
slot-capacity campaign, which is separate from the transport comparison
above.

| Slot capacity (chunks) | Same vCPU | Different vCPUs |
|---|---|---|
| 4 KiB (256) | 1,216 µs | 8,927 µs |
| 16 KiB (64) | 352 µs | 2,303 µs |
| 64 KiB (16) | 149 µs | 640 µs |
| 256 KiB (4) | 96.4 µs | 222 µs |
| 1 MiB (1) | 82.2 µs | 122 µs |

- **Trade-off:** larger slots use more shared memory, and the gains shrink.
  On one vCPU, going from 256 KiB to 1 MiB cuts latency by only 15%.
- **Chunk counts:** these follow from the protocol. They are not measured
  context switches or wakeups. Slot size also changes cache use and
  per-chunk work, so these results do not isolate synchronization cost.
- **Slot boundary:** with a 64 KiB slot, going from 65,536 to 65,537 B
  added 4.67–5.29 µs on one vCPU and 33.3–35.2 µs across vCPUs. These
  ranges span the three workloads' median matched increases, not every
  individual observation. The increase was positive in all five
  repetitions for every workload and placement. Other boundaries were not
  tested.

## Architecture

```
 client process                                      service process (forked)
 ┌──────────────────────────────────┐   pipe /      ┌────────────────────────────┐
 │ benchmark loop: time one          │   socket /    │ serve loop                 │
 │ transport_exchange() per sample   │──── shm ─────►│ workload: handoff|copy|crc │
 │                                   │◄── reply ─────│ PR_SET_PDEATHSIG(SIGKILL)  │
 │ supervisor thread: waitid() ──────┼── sole reaper─┘                            │
 └──────────────────────────────────┘                └────────────────────────────┘
```

- **Synchronous protocol:** there is one outstanding request at a time, so
  each sample times one complete round trip. Replies are verified after the
  clock stops.
- **Stream transports:** pipes and `socketpair(AF_UNIX, SOCK_STREAM)`
  sockets share the same message framing and handle short transfers and
  `EINTR`.
- **Shared memory:** a single slot (1 B–16 MiB), coordinated by a
  process-shared robust mutex and a condition variable. Messages larger
  than the slot are sent in chunks.
- **Experiment runner** (`tools/run_benchmarks.py`): randomizes run order,
  matches payload seeds, checks every run against its plan, and records
  binary and source hashes in each manifest.
- **Analysis** (`tools/analyze.py`): revalidates every run, recomputes the
  statistics from raw data, and regenerates every table and figure.

[docs/architecture.md](docs/architecture.md) covers the transport
lifecycle, framing, shared-memory state machine and payload movement.

## Workload semantics

| | handoff | copy | crc |
|---|---|---|---|
| pipe, socket | `read()` every byte into scratch | `read()` into a private buffer | `read()`, then CRC-32 |
| shm | receiver reads chunk metadata only (the sender still copies the payload into the slot) | `memcpy()` each chunk into a private buffer | CRC-32 directly from the slot |

- **copy** is the cross-transport comparison: an equivalent result
  (private delivery) reached through different operations.
- **handoff** is not equal work across transports.
- **crc** is equivalent computation over different data movement.

## Failure handling

A detected failure stops the run, and its results are not accepted. What
happens depends on which process fails:

- **Service dies, client survives:** a supervisor thread detects the exit
  without needing the shared-memory lock. Stream errors or the robust mutex
  may detect it first. The client reports the failure and exits with
  status 1. For regular-file output, it also removes its partial file.
- **Client is killed by SIGKILL:** it cannot print a diagnostic, return
  status 1 or clean up, and it may leave `OUTPUT.partial.PID` behind.
  `PR_SET_PDEATHSIG` kills the service. A parent-PID check covers a client
  that dies before that protection is active.
- **A process dies holding the shared-memory mutex:** the robust mutex
  reports `EOWNERDEAD` to a surviving process that next acquires it,
  including on return from a condition wait. This is always fatal; the
  state is never repaired. It backs up process supervision and the
  parent-death signal.
- **A process is alive but stalled:** `ipcbench` does not detect a stall
  during an exchange. Only its shutdown has a deadline (5 s). When runs are
  started by the experiment runner, a separate per-run timeout kills the
  process group and rejects the run. Running `ipcbench` directly has no
  such timeout.

**Output files:**
- **Regular files:** output is published by an atomic rename after the
  service exits cleanly. A failed run never replaces an existing `OUTPUT`.
  The rename is not crash-durable because there is no `fsync`.
- **Devices, FIFOs and symlinks:** these are written in place, so a failed
  run can leave incomplete output. Only the exit status shows whether the
  output is complete.

## Build and quick start

Linux, a C11 compiler and Python 3 (standard library only). On macOS,
use Docker.

```sh
make
./ipcbench socket copy 1000 100 /tmp/socket-copy.csv
./ipcbench --slot-size 64K --sizes 4096,1M --client-cpu 1 --service-cpu 1 shm copy 1000 100 /tmp/shm.csv
./ipcbench --help
```

```
ipcbench [OPTIONS] pipe|shm|socket handoff|copy|crc SAMPLES WARMUPS OUTPUT.csv
  --slot-size SIZE   --min-size SIZE   --max-size SIZE   --sizes LIST
  --seed N           --client-cpu N    --service-cpu N   -h, --help
```

- **Output:** a CSV with the columns
  `transport,workload,bytes,slot_bytes,sample,latency_ns`.
- **Exit status:**
  - 0 on success
  - 1 on a runtime failure the client detects, including service death
  - 2 on a usage error

  A client killed by a signal has no exit status of its own.

```sh
docker build -t relaybench-dev .                      # Debian 12, digest-pinned base
docker run --rm --init relaybench-dev make check        # strict + tests + self-tests + sanitizers
docker run --rm --init relaybench-dev python3 -B tests/analysis_test.py
```

## Reproducing the experiments

```sh
tools/campaign_docker.sh start benchmarks/configs/exp-a2.json       # new campaign
tools/campaign_docker.sh run benchmarks/results/<campaign-id>       # resume after interruption
tools/campaign_docker.sh validate benchmarks/results/<campaign-id>
docker run --rm -v "$PWD":/w -w /w relaybench-dev python3 -B tools/analyze.py
```

- **Configurations:** in `benchmarks/configs/`.
- **Curated data package:** `benchmarks/published/` holds the manifests,
  plans, summaries and per-run raw-data checksums.
- **Raw measurements:** not in Git. They are published as the
  `relaybench-m6-raw.tar.xz` asset of the
  [v1.0.0 release](https://github.com/AdhyotSingh/relaybench/releases/tag/v1.0.0)
  (17.2 MB; 7.1 M samples, about 205 MB extracted). Download, checksum,
  extraction and analysis steps are in
  [benchmarks/README.md](benchmarks/README.md).
- **Methodology:** [docs/methodology.md](docs/methodology.md).

## Testing and validation

`make check` runs:
- the strict build
- CRC-32 against `zlib.crc32` (2,917 cases)
- the end-to-end and CLI suite (155)
- `LD_PRELOAD` short-I/O/EINTR fault injection plus fault hooks (69)
- the copy-verification protocol (66 checks)
- optimized-copy evidence (2) and stale-buffer mutation tests (4)
- the deterministic peer-failure suite, with 32 scenarios:
  - 28 handled peer failures
  - 2 protection-layer isolation cases
  - 2 negative controls, where a protection is disabled and the test
    harness must catch the resulting hang or orphan

  18 separate positive controls inject no fault and must succeed.
- output integrity (15)
- runner validation (20)
- harness self-tests (12)
- the protocol, end-to-end, fault-hook, peer-failure and output suites
  again under ASan/UBSan, without the `LD_PRELOAD` cases

`python3 -B tests/analysis_test.py` validates the analysis (7 cases).
GitHub Actions runs the builds, these suites and the analysis tests on
native Linux amd64 and arm64 runners. Valgrind was run separately on
translated amd64 during development and is not part of CI.
[docs/validation.md](docs/validation.md) records the commands and results.
Sanitizers and stress tests do not establish formal concurrency
correctness.

## Limitations

- **Environment:** all measurements come from one virtualized environment.
  vCPU numbers say nothing about physical core placement. Host frequency,
  hypervisor scheduling and background load are not controlled.
- **Protocol:** there is one outstanding synchronous request, with no
  batching, pipelining, ring buffers or lock-free paths.
- **Statistics:** five independent runs per configuration support
  descriptive comparisons only. Samples within a run are sequential, not
  independent repetitions. Ranges are observed min–max, not confidence
  intervals.
- **Scope:** RelayBench measures IPC performance. It does not speed up
  applications, and it is not production messaging infrastructure.

## Academic provenance

RelayBench originated as a University of Wisconsin–Madison CS 537
(Operating Systems) project and was extended into a standalone project. It
includes course-provided CRC-32 code, unchanged. See
[PROVENANCE.md](PROVENANCE.md) for origins, attribution, publication
permission and licensing. There is no open-source license.
