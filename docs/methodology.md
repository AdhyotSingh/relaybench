# Experiment methodology

This document describes how RelayBench experiments are defined, executed,
validated and analyzed. The results themselves are in
[results.md](results.md).

## Experimental questions

1. How much does CPU placement affect round-trip latency, and how should
   unpinned measurements be interpreted? (A, A2, C)
2. How do pipes, Unix sockets and shared memory compare when each delivers
   the message into receiver-private memory (`copy`)? (A2)
3. How does shared-memory slot capacity affect a fixed 1 MiB transfer, under
   both placements? (B, B2)
4. Does crossing a slot boundary produce a repeatable step? (boundary, B3)
5. How do the three receiver workloads differ? (A2)
6. What do the within-run tails look like, and how stable are they across
   runs? (tail, tail2)

## Environment

The primary environment is **native ARM64 Linux inside a virtualized guest**
(Docker Desktop on an Apple Silicon Mac). It is not bare-metal Linux:
- vCPUs are scheduled by the host hypervisor.
- vCPU numbers do not identify physical performance or efficiency cores.
- Other host activity can perturb measurements.

Each campaign manifest records what the guest reports, and marks any value it
could not obtain as `unavailable`:
- kernel, distribution, compiler, packages and build flags
- the CPU topology and allowed CPU set
- cgroup CPU and memory limits
- the clock source and relevant sysctls

Values the guest cannot observe are supplied by the host wrapper
(`tools/campaign_docker.sh`) and recorded separately under
`supplied_by_caller`:
- the Git commit and whether the working tree had uncommitted changes
- the Docker image and image ID
- the base-image digest
- the host architecture

No hostnames or host paths are recorded.

## Build

- **Compiler:** gcc 12.2.0 (Debian 12), `-O2 -std=c11 -Wall -Wextra
  -Wpedantic`, linked with `-pthread`.
- **Recorded:** the exact flags are in each manifest (`build_flags`).
- **One binary for everything:** every analyzed campaign used the same
  binary (SHA-256 `702fdb0d…8495`), built from the source published in
  commit `086f01c`.
- **Reproducible build:** rebuilding that source in the same image
  reproduces the binary byte for byte.

## What one measurement is

- **One timed sample:** one synchronous request/response round trip, i.e. one
  `transport_exchange()` call, timed with `CLOCK_MONOTONIC`.
- **Included in the sample:** the receiver's workload. Replies are verified
  after the clock stops.
- **Per message size and run:** `WARMUPS` untimed exchanges, then `SAMPLES`
  timed ones.
- **Outside the timed loop:** untimed correctness checks before it, and copy
  verification. Neither is ever timed.

Receiver workloads differ in what memory they touch, so they are compared
with care:
- **copy:** every transport delivers the whole message into receiver-private
  memory. This is the primary cross-transport comparison: an *equivalent
  result* reached through different operations. The stream transports use a
  kernel copy in `read()`; `shm` uses a user-space `memcpy()` from the slot.
- **handoff:** stream receivers drain every byte (a kernel copy), while the
  `shm` receiver touches only chunk metadata. Report it separately; it is
  not equivalent work.
- **crc:** every byte is checksummed. This is equivalent application-level
  computation, not identical memory movement.

## Campaigns, repetitions and randomization

A **campaign** is one configuration file executed by `tools/run_benchmarks.py`
into a new directory `benchmarks/results/<name>-<UTC>-<random>/`. Directories
are never reused.

- **Configuration:** one transport, workload, slot capacity (`shm` only),
  affinity placement, size list, sample count and warmup count. A run is
  one `ipcbench` process executing one configuration.
- **Repetition:** one execution of every configuration. Each campaign uses
  5 independent repetitions. Within repetition *r*, configuration order is
  shuffled with `random.Random("<order_seed>:<r>")`, and every configuration
  uses the same payload seed (`payload_seed_base + r`). Comparisons within a
  repetition are therefore made on identical payload bytes.
- **Recorded plan:** the complete planned order, with run IDs and exact
  argument vectors, is in `plan.json` before anything runs.
- **Sequential execution:** runs execute one at a time, never concurrently.
- **Independence:** the unit of independent replication is the run. The
  thousands of samples inside one run are sequential, possibly correlated
  observations, not independent repetitions. Within-run distributions and
  between-run variation are summarized separately.

## Run acceptance

A run is accepted only if all of the following hold:
- `ipcbench` exited 0 within the runner's timeout. The timeout is
  independent of ipcbench's own peer-failure handling. On expiry the
  process group is SIGKILLed and the run fails.
- No process of the run's process group outlived the client.
- No `*.partial.*` output remains.
- `output.csv` matches the plan exactly:
  - the header
  - transport, canonical workload, slot capacity
  - every planned size, in order, with sample indices `0..SAMPLES-1`
  - no missing or duplicate rows
  - positive integer latencies
  - a final newline
- The effective client, supervisor and service CPU masks reported by
  ipcbench equal the requested placement.
- When resuming, the binary SHA-256, the source hashes and each completed
  run's `meta.json` agree with the manifest and plan, and the CSV checksum
  matches.

**Failures are never discarded:**
- A failed run keeps its `meta.json` (with error messages) and
  `stderr.txt`.
- A failed run is re-executed only with `--retry-failed`, after the failed
  attempt has been archived as `<run>.failed-N`.
- An interrupted attempt (started, never finished) is archived as
  `<run>.interrupted-N` and re-run.

## CPU affinity

`ipcbench --client-cpu N --service-cpu M` pins the processes with
`sched_setaffinity`, before any timed exchange:
- The client's main thread is pinned before `fork()`. The supervisor thread
  is created later and inherits the client's mask; it sleeps in `waitid()`
  for the whole run.
- The service pins itself after `fork()`. If only the client is pinned, the
  service resets itself to the full allowed set.
- Requested CPUs must be in the process's allowed set (exit 2 otherwise).
- The effective masks are read back and printed, and the runner verifies
  them.

Runner placements:
- `unpinned`: no affinity calls.
- `same:auto`: both processes on the second allowed CPU.
- `diff:auto`: the second and third allowed CPUs.

A placement that the allowed set cannot satisfy is skipped and recorded in
the manifest. Explicit CPUs outside the set are configuration errors.

## Runner summaries

`summarize` writes two files:
- **`summary.csv`:** one row per accepted run and size. It contains n, mean,
  min, p50, p90, p99, p99.9, max, the number of observations at or above the
  p99.9 rank, synchronous payload throughput, and (for `shm`) the
  theoretical chunk count `ceil(bytes / slot_bytes)`.
- **`aggregate.csv`:** one row per configuration and size. It gives the
  median and range, across runs, of the per-run p50, p99 and throughput.

Definitions:
- **Percentiles (nearest rank):** the value at 1-based rank ceil(p/100 · n)
  of the sorted run sample.
- **p99.9 support:** with n = 2,000, p99.9 is the 1,998th of 2,000 values
  and rests on 3 observations. Only the 10,000-sample tail campaign
  (11 observations at or above the rank) gives it more support, and even
  that is not a stable tail characterization.
- **Throughput (decimal MB/s)** = `bytes · n · 1000 / Σ latency_ns`. This is
  effective synchronous throughput for one outstanding request. It is never
  derived from the median.
- **Chunk count:** a protocol quantity. It is not a measured number of
  context switches, wakeups or mutex acquisitions. Changing the slot
  capacity also changes cache footprint and per-chunk processing, so
  capacity effects do not isolate synchronization cost.

## Experiments

| Campaign | Configurations | Sizes | Samples / warmups per size | Runs (5 reps) | Timed observations |
|---|---|---|---|---|---|
| `exp-a` | pipe, socket, shm × handoff, copy, crc; shm slot 256 KiB; unpinned | 21 powers of two, 1 B–1 MiB | 2,000 / 100 | 45 | 1,890,000 |
| `exp-b` | shm × 3 workloads × slots 4, 16, 64, 256, 1024 KiB; unpinned | 1 MiB | 1,000 / 100 | 75 | 75,000 |
| `exp-b-boundary` (optional) | shm, slot 64 KiB, 3 workloads | 65,535, 65,536, 65,537 B | 1,000 / 100 | 15 | 45,000 |
| `exp-c` | pipe, socket, shm × copy × unpinned, same vCPU, different vCPUs | 64 B, 4 KiB, 64 KiB, 1 MiB | 1,000 / 100 | 45 | 180,000 |
| `exp-tail` (optional) | pipe, socket, shm × copy; unpinned | 64 B, 64 KiB | 10,000 / 100 | 15 | 300,000 |
| `exp-a2` (pinned) | Experiment A at same vCPU 1 and at different vCPUs 1, 2 | 21 sizes | 2,000 / 100 | 90 | 3,780,000 |
| `exp-b2` (pinned) | Experiment B under both placements | 1 MiB | 1,000 / 100 | 150 | 150,000 |
| `exp-b3` (pinned) | boundary experiment under both placements | 65,535–65,537 B | 1,000 / 100 | 30 | 90,000 |
| `exp-tail2` (pinned) | tail subset under both placements | 64 B, 64 KiB | 10,000 / 100 | 30 | 600,000 |

**Cost estimate for the pinned follow-up campaigns** (`exp-a2`, `exp-b2`,
`exp-b3`, `exp-tail2`): made from existing run durations before they
started (about 15 minutes in total). It showed the specified
sample counts were affordable, so they were not reduced.

A one-repetition pilot (`benchmarks/configs/pilot.json`, 200 samples and 20
warmups) measured the execution cost before the final campaigns. It showed
the planned sample counts were affordable, so the initial targets were kept
unchanged. Pilot data is kept in its own campaign and is never mixed into
the final datasets.

## Reproduction

```sh
docker build -t relaybench-dev .                                    # once
tools/campaign_docker.sh start benchmarks/configs/exp-a.json        # new campaign
tools/campaign_docker.sh run benchmarks/results/<campaign-id>       # resume
tools/campaign_docker.sh run benchmarks/results/<campaign-id> --retry-failed
tools/campaign_docker.sh summarize benchmarks/results/<campaign-id>
tools/campaign_docker.sh validate benchmarks/results/<campaign-id>
```

Run these from the repository root. A campaign can be resumed only with the
same binary and source tree. A different build always starts a new
campaign, so data from different builds never mixes.

## Analysis (`tools/analyze.py`)

**Campaign selection and checks:**
- Exactly one campaign per registered experiment is analyzed. The pilot and
  any unregistered campaign are ignored.
- Every run is re-validated (exit status, CSV checksum, exact plan match).
  Its recorded binary must equal its campaign's, and all campaigns must
  share one binary and source tree. Otherwise the analysis stops with an
  error and produces nothing.
- Statistics are recomputed from the raw CSVs and must equal the runner's
  per-run summaries.

**Aggregation:**
- Per-run statistics follow the definitions above.
- Across runs, the analysis reports the median of the 5 run-level values
  together with the observed min–max.
- No confidence intervals or significance tests are computed. Five
  independent runs support descriptive comparisons only.

**Matched comparisons:**
- Within one campaign and repetition, all configurations share a payload
  seed. Placement ratios (T2) and boundary steps (T7) are therefore
  computed per repetition, and the median and range of those 5 values are
  reported.

**Regime labels:**
- An unpinned run is called *fast* or *slow* depending on whether its
  per-run p50 is closer, on a log scale, to the same-vCPU or the
  different-vCPU median of the same configuration.
- This labels observed latency only. Where the scheduler actually placed
  the unpinned processes was not measured.

**Tail and derived quantities:**
- p99.9 is reported only for runs with at least 10,000 samples.
- The per-chunk slope (T10) is arithmetic over the T6 medians, not a
  measured per-chunk cost.

**Outputs:** `docs/results/generated.md` (tables T1–T10),
`docs/results/data/*.csv`, `docs/figures/*.svg` and `benchmarks/published/`.
All are regenerated deterministically by one command.

## Threats to validity

- **Virtualization:**
  - The guest runs under a hypervisor on a host with heterogeneous cores
    and power management.
  - vCPU pinning constrains only the guest scheduler. The host may move
    vCPUs between physical cores.
  - None of this was controlled or observed.
- **Unmeasured placement:** where the guest scheduler put unpinned
  processes was not recorded, so placement is not known for any unpinned
  run.
- **Temporal drift:**
  - Campaigns ran back to back over about 30 minutes. Randomized order
    within each repetition spreads drift across configurations but does
    not remove it.
  - Different campaigns (for example A and A2) ran at different times. The
    cross-check (T9) shows Experiments C and A2 agreeing.
- **Timer overhead:** each sample includes two `CLOCK_MONOTONIC` reads.
- **Correlated samples:** samples within a run are sequential and may be
  correlated, so within-run percentiles describe that run only.
- **Small replication:** five runs per configuration. Large effects (such
  as placement) are clear. Small differences (for example shm vs socket at
  1 KiB) are not resolved, and the rank tables mark them as inconsistent.
- **Two vCPUs only:** placement experiments used vCPU 1 and vCPUs 1 + 2.
  Other vCPU pairs were not measured.

## Limitations

- A virtualized guest with no control over host frequency scaling,
  hypervisor scheduling or background load. vCPU pinning constrains Linux
  scheduling only.
- Campaigns run back to back. Slow drift (thermal, background activity)
  is mitigated by randomized order within each repetition, but it is not
  measured.
- `CLOCK_MONOTONIC` reads add a small, roughly constant overhead to every
  sample.
- Results describe one outstanding synchronous request. There is no
  batching or pipelining.
