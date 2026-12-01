# Architecture

RelayBench has two parts:
- `ipcbench`, a C11 program that measures synchronous request/response round
  trips between a client process and a forked service process.
- A Python experiment and analysis toolchain around it.

## Process structure

```
                 client process                                service process
 ┌───────────────────────────────────────────┐      ┌─────────────────────────────────┐
 │ main thread                               │      │ (forked; PR_SET_PDEATHSIG=SIGKILL)│
 │  benchmark.c: pre-flight, timed loop,     │      │  transport serve loop            │
 │  reply verification, CSV                  │ IPC  │  workload.c: handoff/copy/crc    │
 │  transport_exchange() ────────────────────┼─────►│  reply ◄─────────────────────────│
 │                                           │      └─────────────────────────────────┘
 │ supervisor thread (proc.c)                │              ▲
 │  waitid(WEXITED|WNOWAIT) on the service   │──────────────┘ sole reaper
 └───────────────────────────────────────────┘
```

| Module | Responsibility |
|---|---|
| `src/main.c` | CLI parsing and validation, configuration |
| `src/benchmark.c` | Untimed pre-flight checks, timed loop, reply verification, all-or-nothing CSV output |
| `src/transport.c` | Common lifecycle: initialize, fork, protect the service, supervise, exchange, bounded shutdown |
| `src/transport_fd.c` | `pipe` (two anonymous pipes) and `socket` (`socketpair(AF_UNIX, SOCK_STREAM)`) |
| `src/transport_shm.c` | Single-slot shared-memory transport |
| `src/io.c` | Exact-length I/O and the stream framing shared by `pipe` and `socket` |
| `src/workload.c` | Receiver workloads, copy verification, deterministic payload |
| `src/proc.c` | Fail-stop errors, supervisor thread, parent-death protection, CPU affinity |
| `src/fault.c` | Test-only fault sites (compiled only with `-DRELAYBENCH_FAULTS`) |
| `src/crc32.c` | Course-provided CRC-32, unchanged (see PROVENANCE.md) |

## Transport lifecycle

1. **Initialize** (before `fork()`):
   - Pipes: create two pipes and record `F_GETPIPE_SZ`.
   - Socket: create the socket pair and record `SO_SNDBUF`/`SO_RCVBUF` for
     both ends.
   - Shared memory: map the slot and initialize the process-shared
     synchronization objects.
   - If `--client-cpu` is given, pin the client.
2. **Fork.** The service then, before anything else:
   - requests `PR_SET_PDEATHSIG(SIGKILL)`
   - checks `getppid()` against the PID captured before the fork, which
     closes the race where the client dies before registration
   - applies its own affinity
   - closes the client's descriptors
   - allocates its workload buffers

   The client, after the fork:
   - closes the service's descriptors
   - starts the supervisor thread
3. **Exchange.** One synchronous request and one reply. There is never more
   than one outstanding request.
4. **Shutdown:**
   - The client announces the expected exit to the supervisor, then sends
     a zero-length request.
   - One 5 s CLOCK_MONOTONIC deadline covers both delivering the request
     and the service's exit. For `shm`, the mutex is taken with
     `pthread_mutex_clocklock`.
   - At the deadline the service is SIGKILLed and the run fails.
5. **Cleanup:**
   - The descriptors are closed.
   - Shared-memory synchronization objects are destroyed only after a
     clean service exit. Otherwise they are only unmapped, because they may
     have been abandoned mid-operation.

## Stream framing (`pipe`, `socket`)

```
request: u32 length | length payload bytes        reply: u32 value
length = 0           -> shutdown (no reply)
length = 0xFFFFFFFF  -> copy-verification control request (no payload, one reply)
```

- **I/O loops:** every read and write loops over short transfers and
  `EINTR`.
- **Fatal conditions:** EOF or an error inside a value. A partial integer
  is never accepted.
- **Broken peers:** `SIGPIPE` is ignored, so a broken peer surfaces as
  `EPIPE`.
- **Testing:** an `LD_PRELOAD` shim fragments every header into 1-byte
  transfers and injects `EINTR`.

## Shared-memory state machine

One `MAP_SHARED | MAP_ANONYMOUS` mapping holds:
- a robust, process-shared mutex
- one process-shared condition variable
- the flags `header`, `full` and `replied`
- the values `length`, `used` and `reply`
- one data slot of `--slot-size` bytes (1 B–16 MiB, fixed before `fork()`)

```
client                                         service
lock; length=L; header=1; replied=0; signal    wait until header; header=0
for each chunk (<= capacity):                  for each chunk:
  wait until !full                               wait until full
  memcpy into slot; used=n; full=1; signal       validate used; consume; full=0; signal
wait until replied; read reply; unlock         reply=...; replied=1; signal
```

- **Predicate waits:** every wait is a predicate loop around
  `pthread_cond_wait`, with no spinning or sleeping.
- **Slot ownership:** the client never overwrites a full slot.
- **Capacity:** each side uses its own private copy of the capacity and
  rejects a chunk that is empty, oversized, or longer than the bytes
  remaining.
- **Chunk count:** a message of L bytes takes `ceil(L / capacity)` slot
  handoffs. This is a protocol quantity, not a measured number of wakeups
  or context switches.

## Payload movement and receiver workloads

| | handoff | copy | crc |
|---|---|---|---|
| `pipe`, `socket` | `read()` every byte into a reusable 256 KiB scratch buffer (a kernel copy) | `read()` directly into the right offset of a private buffer | `read()` into scratch, then CRC |
| `shm` | Receiver reads chunk metadata only; the sender still copies the payload into the slot | `memcpy()` each chunk from the slot into the private buffer | CRC read directly from the slot |

- **copy:** every transport ends with the message in receiver-private
  memory. This is an *equivalent result* reached through different
  operations: a kernel copy versus a user-space copy.
- **handoff:** not equivalent work across transports, and reported
  separately.
- **crc:** equivalent checksum computation over different data movement.
- **Copy optimization prevention:** the private buffer is reachable from
  workload state that the verification path reads later. An empty
  `asm volatile` with a `"memory"` clobber follows each copy. A test checks
  that `-O2`/`-O3` object code keeps the `memcpy`.
- **Copy verification:** an untimed control request makes the service
  compare its private copy with bytes regenerated from the payload seed,
  then poison the buffer. A stale-buffer mutation test shows that the
  poisoning is necessary.

## Failure handling (fail-stop)

| Failure | Detection | Lock-independent |
|---|---|---|
| Service dies, client survives | Supervisor thread: `waitid(WNOWAIT)` sees an unannounced exit, deletes any registered partial output, writes one diagnostic and calls `_exit(1)`. Another mechanism below may end the client first. | yes |
| Client is killed by SIGKILL | `PR_SET_PDEATHSIG(SIGKILL)` in the service, plus the `getppid()` race check. The client cannot print a diagnostic, return status 1 or clean up its partial output. | yes |
| Peer dies holding the shm mutex | Robust mutex: `EOWNERDEAD`/`ENOTRECOVERABLE` from a lock or `cond_wait` is fatal. `pthread_mutex_consistent` is never called. | no (defense in depth) |
| Stream peer gone | EOF / `EPIPE` / `ECONNRESET` | yes |

- **Single reaper:** only the supervisor reaps the service, under its own
  mutex, after `WNOWAIT` has shown the exit. Every `kill()` is issued under
  that mutex while the service is unreaped, so a recycled PID is never
  signaled.
- **Why the mutex is not the bound:** condition variables are not robust.
  The supervisor and PDEATHSIG provide the bound on detection.
- **Live but stalled peer:** one that stalls *during an exchange* is not
  detected by `ipcbench`. Only shutdown has a deadline. When runs are
  started by the experiment runner, its per-run timeout covers this case.
- **Tests** (`tests/peer_failure.py`): 32 deterministic scenarios, made up
  of 28 handled peer failures, 2 protection-layer isolation cases and 2
  negative controls. The negative controls disable a protection and check
  that the harness catches the resulting hang or orphan. 18 separate
  positive controls inject no fault.

## Output publication

- **Regular files:** rows are written to `OUTPUT.partial.PID`, created with
  `O_EXCL`. After a clean service exit and a successful `fclose()`, the file
  is renamed to `OUTPUT`.
- **Failures (regular files):** an existing `OUTPUT` is never replaced.
  The partial file is removed when the client can clean up; see SIGKILL
  below.
- **Durability:** the rename is atomic within the file system but not
  crash-durable (no `fsync`).
- **Other outputs:** devices, FIFOs and symlinks are written in place; for
  them the exit status is the only completeness signal.
- **SIGKILL:** a client killed by SIGKILL may leave the `.partial.PID`
  file, but it never creates or replaces `OUTPUT`.

## CPU affinity

All affinity calls happen before any timed exchange:
- `--client-cpu`: the client's main thread is pinned before `fork()`. The
  supervisor thread, created afterwards, inherits the mask and sleeps in
  `waitid()` throughout.
- `--service-cpu`: the service pins itself after `fork()`, or resets to
  the full allowed set if only the client is pinned.
- Requested CPUs must be in the allowed set.
- The effective masks are read back and printed, and the experiment runner
  verifies them.

## Experiment and analysis toolchain

```
benchmarks/configs/*.json ──► tools/run_benchmarks.py plan ──► manifest.json + plan.json
                                         │ run (sequential, per-run process group + timeout)
                                         ▼
                      runs/<run-id>/{output.csv, stderr.txt, meta.json, summary.json}
                                         │ validate / summarize
                                         ▼
          tools/analyze.py ──► docs/results/{generated.md, data/*.csv}, docs/figures/*.svg,
                               benchmarks/published/ (curated package with checksums)
```

- **`tools/run_benchmarks.py`:** creates a new campaign directory, records
  a randomized order and matched payload seeds, and captures environment
  and hash metadata. A run is accepted only on exit 0, an exact CSV/plan
  match, verified affinity and no surviving processes. It resumes safely
  and archives failed or interrupted attempts.
- **`tools/campaign_docker.sh`:** runs the runner inside the Docker image.
- **`tools/analyze.py`:**
  - re-validates every run
  - requires one binary and source tree across all analyzed campaigns
  - recomputes every statistic from the raw CSVs and cross-checks it
    against the runner's summaries
  - writes every table and figure
