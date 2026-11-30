# RelayBench

**A Linux IPC performance laboratory in C11.** RelayBench measures
synchronous request/response latency between two processes over anonymous
pipes, Unix domain stream sockets and a single-slot shared-memory buffer.
The receiver performs one of three explicitly defined workloads. Every
measurement is produced by a reproducible, validated experiment campaign.

The central methodological finding: **in the tested virtualized Linux
guest, vCPU placement changed small-message latency more than the choice of
transport did.**
- Pinned 64 B round trips fell into two separate bands: 3–6 µs with both
  processes on one vCPU, and 27–38 µs across vCPUs.
- Unpinned runs landed in either band from run to run. Their actual
  placement was not measured.

RelayBench therefore bases its transport comparisons on controlled
placement, and reports unpinned data only as observed latency regimes.

## What it contains

- **Three transports:**
  - two anonymous pipes
  - `socketpair(AF_UNIX, SOCK_STREAM)`
  - a process-shared mutex/condition-variable shared-memory slot, with
    capacity configurable at run time (1 B–16 MiB)
- **Three receiver workloads**, with documented memory semantics:
  - `handoff`: acknowledge receipt through the natural receive path
  - `copy`: equivalent private-buffer delivery on every transport
  - `crc`: CRC-32 over every byte
- **Fail-stop process supervision:**
  - a client supervisor thread that is the only reaper of the service
    (`waitid`)
  - `PR_SET_PDEATHSIG` with a fork-race check
  - robust process-shared mutexes
  - a bounded shutdown
  - all-or-nothing CSV publication

  These are exercised by a deterministic 32-scenario peer-failure suite: 28
  handled failures, 2 layer-isolation cases and 2 negative controls.
- **Controlled CPU placement** (`--client-cpu`, `--service-cpu`): the
  effective client, supervisor and service masks are read back and
  verified.
- **Reproducible campaigns** (`tools/run_benchmarks.py`):
  - randomized execution order with a recorded seed
  - matched payload seeds
  - per-run process-group timeouts
  - strict CSV and metadata validation
  - safe resumption
  - binary and source hashes in every manifest
- **Analysis** (`tools/analyze.py`): re-validates every run, recomputes every
  statistic from raw data, and regenerates every table and figure.

## Selected results

Native ARM64 Linux guest (Docker Desktop on an Apple Silicon Mac, **not bare
metal**; vCPUs are not physical cores).
- Each value is the median of 5 independent runs' p50 latency, using the
  copy workload and pinned placement.
- Throughput in parentheses is effective synchronous payload throughput with
  one outstanding request, not maximum IPC bandwidth.
- Full tables, observed ranges and caveats are in
  [docs/results.md](docs/results.md).

| | pipe | socket | shm (256 KiB slot) |
|---|---|---|---|
| 64 B, same vCPU | 3.12 µs | 5.46 µs | 5.04 µs |
| 64 B, different vCPUs | 34.0 µs | 31.2 µs | 34.5 µs |
| 1 MiB, same vCPU | 199 µs (5.2 GB/s) | 135 µs (7.7 GB/s) | 96.3 µs (10.7 GB/s) |
| 1 MiB, different vCPUs | 809 µs (1.3 GB/s) | 257 µs (4.2 GB/s) | 222 µs (4.6 GB/s) |

- **Placement:** moving the two processes to different vCPUs multiplies
  64 B latency by 5.7–10.8×, depending on the transport.
- **Transport order** (same in all 5 repetitions, same vCPU): pipe is
  fastest at small sizes (64 B, 4 KiB); from 64 KiB up the order is
  shm < socket < pipe.
- **Slot capacity:** shrinking the shared-memory slot from 1 MiB to 4 KiB
  raises the 1 MiB copy latency from 82 µs to 1.2 ms on one vCPU, and from
  122 µs to 8.9 ms across vCPUs.
  - The *inferred* latency per additional chunk (≈4.5 µs and ≈34.5 µs) is
    close to one small-message round trip in each placement.
  - This is arithmetic over medians, not a measured wakeup or
    context-switch cost.
- **Slot boundary:** crossing a 64 KiB slot boundary (65,536 → 65,537 B)
  adds about one round trip: +4.7 µs on one vCPU, +33–35 µs across vCPUs,
  in 5/5 runs.

![Placement regimes](docs/figures/1-placement-regimes.svg)
![Shared-memory slot capacity](docs/figures/4-shm-capacity.svg)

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

See [docs/architecture.md](docs/architecture.md) for the transport
lifecycle, stream framing, the shared-memory state machine, payload
movement and failure handling.

## Workload semantics

| | handoff | copy | crc |
|---|---|---|---|
| pipe, socket | `read()` every byte into scratch | `read()` into a private buffer | `read()`, then CRC-32 |
| shm | receiver reads chunk metadata only (the sender still copies the payload into the slot) | `memcpy()` each chunk into a private buffer | CRC-32 directly from the slot |

- **copy** is the cross-transport comparison: an equivalent result
  (private delivery) reached through different operations.
- **handoff** is not equal work across transports.
- **crc** is equivalent computation over different data movement.

## Build and run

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
  - 1 on any runtime failure, including peer death
  - 2 on a usage error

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

## Failure handling

If either process dies, the run stops: one diagnostic, exit status 1, no
surviving service and no output file.
- **Service death:** detected by the supervisor thread, independently of
  any shared-memory lock.
- **Client death:** the service is killed by `PR_SET_PDEATHSIG`.
- **Death while holding the shm mutex:** reported through the robust mutex
  (`EOWNERDEAD` is fatal and is never marked consistent).
- **Bounded:** peer *death*, and shutdown (5 s).
- **Not bounded:** a peer that is alive but stalls during an exchange is
  not detected. The runner's per-run timeout covers that case.

## Testing and validation

`make check` runs:
- the strict build
- CRC-32 against `zlib.crc32` (2,917 cases)
- the end-to-end and CLI suite (155)
- `LD_PRELOAD` short-I/O/EINTR fault injection plus fault hooks (69)
- the copy-verification protocol (66 checks)
- optimized-copy evidence and stale-buffer mutation tests
- peer failure (32 scenarios + 18 positive controls)
- output integrity (15)
- runner validation (19)
- harness self-tests (12)
- the main suites again under ASan/UBSan

`python3 -B tests/analysis_test.py` validates the analysis (7 cases).
GitHub Actions runs the builds, these suites and the analysis tests on
native Linux amd64 and arm64 runners. Valgrind runs on translated amd64.
Commands and results are recorded in
[docs/validation.md](docs/validation.md). Sanitizers and stress tests do
not establish formal concurrency correctness.

## Limitations

- **Virtualized environment:** one virtualized environment, not bare metal.
  vCPU numbers say nothing about physical core placement. Host frequency,
  hypervisor scheduling and background load are not controlled.
- **Protocol:** one outstanding synchronous request; no batching,
  pipelining, ring buffers or lock-free paths.
- **Statistics:** five independent runs per configuration support
  descriptive comparisons only. Ranges are observed min–max, not
  confidence intervals.
- **Unmeasured placement:** where the scheduler put unpinned processes was
  not recorded.
- **Not production-ready:** RelayBench is a measurement tool, not
  production messaging infrastructure.

## Provenance

RelayBench began as a University of Wisconsin–Madison CS 537 (Operating
Systems) project and continues as a standalone portfolio project. It
includes course-provided CRC-32 code (unchanged). See
[PROVENANCE.md](PROVENANCE.md) for origins, attribution and development
tools. There is no open-source license.
