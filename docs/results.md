# Results

Every number on this page comes from
[`results/generated.md`](results/generated.md) (tables T1–T10). That file is
produced by `tools/analyze.py` from 9 validated campaigns: 495 independent
runs and 7,110,000 timed round trips, all from one binary (SHA-256
`702fdb0d…8495`). Per-run statistics are in
[`results/data/run_stats.csv`](results/data/run_stats.csv); cross-run
statistics are in [`results/data/config_stats.csv`](results/data/config_stats.csv).

**How to read the numbers:**
- Unless stated otherwise, a value is the **median across 5 independent
  runs** of a per-run statistic (usually the per-run p50).
- Brackets give the **observed min–max across those runs**. They are not
  confidence intervals.
- The thousands of samples inside one run are sequential and are not
  treated as independent.
- Five runs support descriptive comparisons, not significance tests.
- All measurements come from a native ARM64 Linux guest under Docker Desktop
  on an Apple Silicon Mac. That is not bare metal, and vCPU numbers do not
  identify physical cores. See [methodology.md](methodology.md).

## 1. CPU placement strongly affects small-message latency

![Placement regimes](figures/1-placement-regimes.svg)

- **Pinned runs:** in Experiment A2, every pinned 64 B run fell into one of
  two separate bands:
  - **3.08–5.79 µs** with both processes on the same vCPU
  - **27.3–37.6 µs** on different vCPUs

  These are per-run p50 ranges over all 9 transport × workload
  combinations (`key_numbers.json`).
- **Unpinned runs:** the 5 runs of each configuration in Experiment A
  landed in one band or the other. In 31 of 45 unpinned runs, the 64 B
  median was closer to the same-vCPU reference ("fast regime"). The split
  per configuration ranged from 2/5 (pipe handoff) to 4/5 (T1).
- **Effect on comparisons:** without placement control, the median of 5
  unpinned runs can land in either regime. In Experiment A, the unpinned
  pipe handoff median is 34.0 µs while pipe copy is 4.29 µs, even though
  the two workloads perform the same receive at 64 B. Unpinned
  cross-configuration comparisons are therefore unreliable. All transport
  comparisons below use pinned data.
- **Size of the effect** (T2, copy workload, ratio of different-vCPU to
  same-vCPU per-run p50 within each repetition):

  | size | pipe | socket | shm |
  |---|---|---|---|
  | 64 B | 10.83× [7.76–11.30] | 5.71× [5.52–6.07] | 6.83× [6.73–7.01] |
  | 1 MiB | 4.08× [3.85–4.10] | 1.91× [1.87–1.92] | 2.31× [2.26–2.37] |

- **Consistency check:** Experiment C (placement chosen by `auto`) and
  Experiment A2 (explicit vCPU 1 / vCPUs 1+2) agree within run-to-run
  variation (T9).

**Interpretation.** The association between placement and latency is
strong and repeatable. These measurements do not establish the mechanism.
A plausible hypothesis is the cost of waking a peer on another vCPU through
the guest scheduler and the hypervisor, versus a direct handoff on one vCPU.
Testing it would require scheduler tracing, which is outside this project's
scope. Unpinned placement was never measured, so individual unpinned runs
are described only by the latency regime they fell into.

## 2. Transport comparison (copy workload, pinned)

![Copy latency](figures/2-copy-latency.svg)
![Copy throughput](figures/3-copy-throughput.svg)

`copy` is the primary comparison: every transport ends with the whole
message in receiver-private memory (T3).

| | pipe | socket | shm |
|---|---|---|---|
| same vCPU, 64 B | 3.12 µs | 5.46 µs | 5.04 µs |
| same vCPU, 64 KiB | 15.8 µs | 12.8 µs | 9.62 µs |
| same vCPU, 1 MiB | 199 µs · 5,180 MB/s | 135 µs · 7,669 MB/s | 96.3 µs · 10,699 MB/s |
| different vCPUs, 64 B | 34.0 µs | 31.2 µs | 34.5 µs |
| different vCPUs, 1 MiB | 809 µs · 1,258 MB/s | 257 µs · 4,162 MB/s | 222 µs · 4,649 MB/s |

**Transport orderings across the 5 repetitions** (by per-run p50). T4 lists
every other power of two; the rest are in `results/data/run_stats.csv`:
- **Same vCPU:**
  - pipe < shm < socket at 1 B, 64 B, 256 B, 4 KiB and 16 KiB. At 4 B,
    16 B and 1 KiB, pipe was fastest in all runs, but shm and socket
    swapped places between runs.
  - shm < socket < pipe in all 5 repetitions at every measured size from
    32 KiB to 1 MiB.
- **Different vCPUs:**
  - socket was first in all 5 repetitions at every measured size up to
    4 KiB except 32 B, where pipe was first in one run. The pipe/shm order
    was not always stable (for example at 1 B and 64 B).
  - shm < socket < pipe at 256 KiB and 1 MiB.
  - At 16 KiB and 64 KiB, shm and socket traded places between runs.

**Between the measured points.** The order reverses between 16 KiB and
32 KiB on the same vCPU. Only powers of two were measured, so the exact
crossover size is not established.

**Throughput.** Effective synchronous payload throughput (not maximum IPC
bandwidth) is
bytes · n · 1000 / Σ latency, for one outstanding request. It is not a
streaming bandwidth. Per run, throughput is computed from all samples,
never from the median.

## 3. Shared-memory slot capacity (1 MiB message)

![Slot capacity](figures/4-shm-capacity.svg)

Latency rises steadily as the slot shrinks and the protocol needs more chunk
handoffs. This holds in both placements and for all three workloads (T6):

| slot (chunks) | copy, same vCPU | copy, different vCPUs |
|---|---|---|
| 4 KiB (256) | 1,216 µs | 8,927 µs |
| 16 KiB (64) | 352 µs | 2,303 µs |
| 64 KiB (16) | 149 µs | 640 µs |
| 256 KiB (4) | 96.4 µs | 222 µs |
| 1 MiB (1) | 82.2 µs | 122 µs |

- **Diminishing returns:**
  - Going from 4 KiB to 16 KiB cuts the same-vCPU copy p50 by 3.5×.
  - Going from 256 KiB to 1 MiB cuts it by 15%.
  - For crc, latency changes little once the slot is 64 KiB or larger
    (840 → 771 µs). Most of its latency is spent elsewhere than in chunk
    handoffs.
- **Per-chunk slope** (T10, derived arithmetic): (p50 at 4 KiB slot −
  p50 at 1 MiB slot) / 255 extra chunks.
  - Same vCPU: about 4.5–4.8 µs per extra chunk, against a 5.04 µs shm
    round trip at 64 B.
  - Different vCPUs: about 34.3–34.8 µs per extra chunk, against a
    34.5 µs round trip.
- **Unpinned Experiment B** matches the same-vCPU column of B2 within run
  ranges (T6). All 75 unpinned B runs fell in the fast regime.

**Interpretation.** The per-chunk slope roughly equals a small-message round
trip in each placement. That is consistent with each extra chunk costing
about one producer/consumer handoff. The chunk count is a protocol quantity,
not a measured count of wakeups, context switches or mutex acquisitions. The
slot size also changes the cache footprint and the per-chunk processing, so
these measurements do not isolate synchronization cost.

## 4. Slot-boundary discontinuity (64 KiB slot)

![Slot boundary](figures/5-shm-boundary.svg)

65,537 B needs two slot handoffs, while 65,535 and 65,536 B need one. The
p50 change from 65,536 to 65,537 B was matched within each repetition, and
it was positive in **5/5 runs for every workload and placement** (T7):

| | handoff | copy | crc |
|---|---|---|---|
| same vCPU | +4.67 µs [4.54–4.75] | +4.75 µs [4.54–4.96] | +5.29 µs [5.12–5.46] |
| different vCPUs | +35.2 µs [34.4–35.9] | +33.3 µs [15.5–34.7] | +34.0 µs [33.5–35.8] |

Each step again roughly equals one round trip in that placement. Going from
65,535 to 65,536 B produced no comparable change. This is one boundary at
one slot size; it is not generalized to other sizes.

## 5. Receiver workloads

At the same vCPU (T5), stream handoff and copy are nearly identical, while
shm handoff is clearly faster than shm copy:

| | handoff | copy | crc |
|---|---|---|---|
| pipe, 1 MiB | 198 µs | 199 µs | 924 µs |
| socket, 1 MiB | 135 µs | 135 µs | 861 µs |
| shm, 1 MiB | 58.8 µs | 96.3 µs | 784 µs |

Why the workloads differ:
- **handoff:**
  - Stream receivers drain every byte through `read()` in both handoff and
    copy. The measured latencies were nearly identical. The memory
    footprints still differ: handoff reuses a 256 KiB scratch buffer, while
    copy fills a private buffer the size of the message.
  - The shm handoff receiver reads only chunk metadata. The sender still
    copies every payload byte into the slot, but the receiver performs no
    copy, so shm handoff is **not an equal comparison** with stream handoff.
- **copy:** every transport delivers the same result, a private copy of the
  message, through different operations: a kernel copy versus a user-space
  `memcpy`.
- **crc:** equivalent checksum computation over different data movement. At
  1 MiB it costs 0.69–0.73 ms more than copy on every transport (T5), and it
  accounts for most of the large-message latency.

## 6. Tail latency

![Tail CCDF](figures/6-tail-ccdf.svg)

The `exp-tail2` campaign took 10,000 samples per run, so p99.9 is the
9,990th value and rests on 11 observations (T8).
- **Same vCPU, 64 B:** p99.9 medians of 15.5–18.5 µs.
- **Different vCPUs, 64 B:** p99.9 medians of 69.6–138 µs, with wide ranges
  across runs. For example, socket ranged from 49.4 to 621 µs.
- **Maxima:** from tens of µs up to 21.9 ms in one different-vCPU run.

Between-run tail variation is large, especially across vCPUs. Experiment A
used n = 2,000, where p99.9 rests on 3 observations, so it is not reported
there. These data do not identify what causes the tail events (scheduling,
interrupts, hypervisor activity or cache effects); no direct evidence was
collected.

## Data sources

| Experiment | Campaign | Purpose |
|---|---|---|
| A | `exp-a-20261128T211255Z-1f770e` | unpinned transport × workload × 21 sizes |
| A2 | `exp-a2-20261128T213104Z-374b77` | A at same vCPU (1) and different vCPUs (1, 2) |
| B | `exp-b-20261128T211511Z-fd6dee` | unpinned slot capacity, 1 MiB |
| B2 | `exp-b2-20261128T213522Z-1b32a0` | B under both placements |
| boundary | `exp-b-boundary-20261128T211606Z-0ee940` | unpinned 64 KiB slot boundary |
| B3 | `exp-b3-20261128T214011Z-e95576` | boundary under both placements |
| C | `exp-c-20261128T211609Z-c75c16` | placement (auto), copy, 4 sizes |
| tail | `exp-tail-20261128T211629Z-daa372` | unpinned, 10,000 samples |
| tail2 | `exp-tail2-20261128T214018Z-c6fc90` | pinned, 10,000 samples |

Manifests, plans, summaries and checksums are in
[`benchmarks/published/`](../benchmarks/published/).
