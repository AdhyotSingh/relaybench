# Validation record

This is a chronological record for the v1.0.0 release. Each section
describes the code at the time it was run, and later sections supersede
earlier ones. Section 17 is the final release validation:
- Sections 1–12 cover the transport architecture and receiver workloads,
  run on 2026-11-28 and re-run after the fixes in section 12. Section 10
  summarizes the earlier standalone-build validation.
- Sections 13–14 cover process lifecycle and peer-failure handling.
- Section 15 covers the reproducible experiment infrastructure.
- Section 16 covers the controlled-placement experiments and analysis.
- Section 17 covers release validation and cross-architecture CI.

Each section below is marked with one of these labels:
- **[NEW]**: executed for the code that the section covers.
- **[COURSEWORK]**: executed against the coursework code during the
  standalone-build validation and not repeated.
- **[SRC]**: a finding from source inspection.
- **[OPEN]**: not done at that point. Section 11 gives the outcome.

Timings produced by the test suites and smoke checks are correctness
exercises only. **They are not performance results.** No benchmark campaign
had been run when sections 1–14 were recorded. Sections 15 and 16 record
the campaigns.

## 1. Environment [NEW]

| | Primary (native) | Compatibility (translated) |
|---|---|---|
| Host | Apple Silicon Mac, Docker Desktop 29.8.2 (Linux VM, **not bare-metal Linux**) | same |
| Kernel | 7.0.14-linuxkit `aarch64` | 7.0.14-linuxkit, run as `linux/amd64` under **x86-64 binary translation** |
| Image | `relaybench-dev:arm64-m3`, rebuilt from this repository's Dockerfile with `--no-cache` (section 12). Earlier runs for these sections used the image built for the standalone-build validation, with the same package versions. | Pre-existing local Ubuntu 22.04 course image (`cs537:latest`), not the RelayBench Dockerfile |
| Toolchain | gcc 12.2.0, Python 3.11.2 | gcc 11.4.0, Python 3.10.12, Valgrind 3.18.1 |
| Executable | `readelf`: `Machine: AArch64` | `Machine: Advanced Micro Devices X86-64` |

Method:
- The source is mounted read-only, copied to `/tmp` in the container, and
  built from clean. The containers run with `--network none` and `--init`.
- The Dockerfile was rebuilt from scratch for `linux/arm64` as part of the
  re-validation in section 12.

## 2. Build flags

| Build | Flags |
|---|---|
| Benchmark (`make`) | `-Iinclude -O2 -std=c11 -Wall -Wextra -Wpedantic`, links `-pthread` |
| Strict (`make strict`) | Benchmark flags plus `-Werror`, for both the benchmark build and the fault-hook build |
| Fault hooks (`ipcbench-fault`) | Benchmark flags plus `-DRELAYBENCH_FAULTS` (test-only) |
| Sanitizer (`ipcbench-asan`, `ipcbench-fault-asan`) | `-O1 -g -std=c11 -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer` |
| Sanitizer runtime | `ASAN_OPTIONS=detect_leaks=1:exitcode=99`, `UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1:exitcode=99` |

`nm` confirms the builds differ as intended:
- Only `ipcbench-asan` contains `__asan_init` and the `__ubsan_handle_*`
  symbols.
- Only `ipcbench-fault` contains the `RELAYBENCH_FAULT` hook strings.
- The benchmark binary contains neither.

## 3. Commands and results [NEW]

Each step is run by one container command, and its exit status is recorded
separately (no pipes mask the status):

```sh
docker run --rm --init --network none -v "$PWD":/ro:ro -v "$PWD/logs/m3/arm64":/logs \
  relaybench-dev:arm64 sh -c 'cp -r /ro /tmp/w && cd /tmp/w && \
  make clean && make CC=gcc && make CC=gcc strict && make CC=gcc crc-test && \
  make CC=gcc test && make CC=gcc selftest && make CC=gcc sanitize'
# amd64: the same steps in cs537:latest with --platform linux/amd64
```

| Step | Command | Executed cases | arm64 exit | amd64 exit | Result |
|---|---|---|---|---|---|
| Default build | `make` | — | 0 | 0 | No warnings |
| Strict warnings | `make strict` | 2 builds | 0 | 0 | Clean with `-Werror` |
| CRC reference | `make crc-test` | 2,917 | 0 | 0 | All match `zlib.crc32` |
| End-to-end | `tests/test.py` (in `make test`) | 136 | 0 | 0 | PASS |
| Fault injection | `tests/faults.py` (in `make test`) | 69 | 0 | 0 | PASS |
| Harness self-validation | `make selftest` | 11 controls | 0 | 0 | PASS |
| ASan + UBSan, end-to-end | `make sanitize` (part 1) | 136 | 0 | 0 | No sanitizer reports |
| ASan + UBSan, fault hooks | `make sanitize` (part 2, shim skipped) | 57 | 0 | 0 | No sanitizer reports |
| Valgrind memcheck | see section 6 | 9 combinations | not available | 0 (each) | 0 errors |

## 4. End-to-end suite: `tests/test.py` [NEW]

Seed `20261128` (override with `TEST_SEED`). Every case checks the exit
status. Successful runs also check:
- the CSV header and row count
- `transport`, `workload`, `bytes` and `slot_bytes` on every row
- sample indexing and positive latencies
- the summary line, and for `copy` that the private copy was verified

| Cases | Category |
|---|---|
| 9 | Default sweep (21 sizes, 1 B–1 MiB), all 9 transport × workload combinations, 5 samples + 1 warmup |
| 3 | Legacy `transfer` alias on each transport, recorded as `handoff` |
| 9 | Explicit `--sizes 1,3,4093,65535,65537,1000000,1048576,7` (order preserved), all 9 combinations |
| 1 | Size suffixes `4K,1KiB,2M,1MiB` |
| 5 | `--min-size`/`--max-size` sweeps (3→100, 4K→4K, →2MiB, 1000→default max, →1) |
| 1 | Largest supported message, 16 MiB (`shm copy`, default slot: 64 refills) |
| 27 | `shm` slot capacities 4 KiB, 16 KiB, 64 KiB, 256 KiB, 1 MiB, 4093, 65537, 1, 7 × 3 workloads. Sizes are slot−1, slot, slot+1, 3·slot+5 and 7·slot+3 (≤ 4 MiB), in addition to the built-in pre-flight boundary checks. |
| 1 | Maximum slot capacity (16 MiB) with a 16 MiB message |
| 24 | Seeded random stress: 8 per transport, with random workload, payload seed and 6 random sizes. For `shm`, the slot is drawn from [1,64], [65,70000] or [70001,600000] and the sizes are up to 6·slot+17. |
| 2 | `-h` and `--help`: exit 0, usage on stdout |
| 51 | Rejected configurations: exit 2, usage on stderr, and no output file created (list below) |
| 3 | Output failures per transport (missing directory, `/dev/full`): exit 1, no leftover service |
| **136** | **Total** |

The 51 rejected configurations cover:
- missing or extra positional arguments
- unknown transports or workloads, including case variants
- `SAMPLES` of `0`, `-1`, `abc`, `2x`, `1000001`, `+5`, ` 5`, `0x10`, an
  empty string and a 24-digit value
- `WARMUPS` of `-1`, `1000001`, `x` and `1.5`
- `--slot-size` with `pipe` or `socket`
- `--slot-size` values of 0, 16 MiB + 1, `17M`, `4X` and lowercase `4k`
- `--slot-size` values that overflow at the multiply step or in the digits
- a repeated `--slot-size`
- `--min-size 0`, `--max-size 0`, a `--max-size` over 16 MiB, and min > max
- empty, leading or trailing `--sizes` entries, a size of 0, an oversized
  entry, a negative entry, and 4,097 entries
- `--sizes` combined with `--min-size` or with `--max-size`
- a negative, overflowing or non-numeric `--seed`
- an unknown option
- an option given after the positional arguments
- an option missing its argument

**Built-in pre-flight checks** (every run, untimed):
- The CRC vector, then sizes 1, u−1, u, u+1, 2u−1, 2u+1, 3u+7, largest−1 and
  largest. Here u is the slot for `shm`, and 64 KiB and 256 KiB for the
  stream transports.
- That is 10 checks for `shm` and 16 for `pipe` or `socket` with the default
  configuration.
- For `copy`, each check is followed by a private-copy verification request.

## 5. Fault injection: `tests/faults.py` [NEW]

| Cases | Category |
|---|---|
| 12 | `LD_PRELOAD` shim (`tests/shortio.c`, unchanged) on `pipe` and `socket` × 3 workloads × {default sweep, `--sizes 1,2,3,4,5,4093,4094,65537,1000003`}. Every 4-byte header/reply transfer is cut to 1 byte, payload transfers to ≤ 4,093 bytes, and every 17th `read`/`write` fails with `EINTR`. |
| 3 | Fault build with no fault configured passes (`copy`, each transport) |
| 3 | The benchmark binary ignores `RELAYBENCH_FAULT=reply:3` and passes, because it has no hooks |
| 27 | Corrupted reply (bit 0 flipped by the service) in the CRC vector (message 1), the pre-flight (message 5) and the sweep (message 30), all 9 combinations: client exits 1 with `mismatch` |
| 6 | Corrupted private copy (one byte flipped after receipt; messages 2 and 6), each transport: client exits 1 with `copy verification failed` |
| 18 | Abrupt service `_exit(3)` at messages 1, 4 and 30, on `pipe` and `socket` × 3 workloads: client exits 1 with `Broken pipe` / `Connection reset`, and no process is left behind |
| **69** | **Total** (57 in the sanitizer run, which skips the 12 shim cases) |

At this stage, abrupt service exit was **not** tested on `shm`, because it
would have hung. The peer-failure handling in section 13 fixes and tests this.

**Mutation checks** (ad hoc, arm64; source edited in a scratch copy, never in
the repository). Each mutant was rebuilt, and `tests/test.py` was run
against it:

| Mutant | Result |
|---|---|
| `shm` copy skips the `memcpy` | Killed: `copy verification failed length=1` |
| Stream copy always reads into offset 0 | Killed: `copy verification failed length=65535` |
| CRC never updated on stream transports | Killed: `mismatch length=9` |
| `shm` client writes chunks of capacity+1 | Killed: the service rejects the invalid chunk |
| Post-verification poisoning removed | Survived (expected: poisoning only guards against stale content passing a later check, and changes nothing when the copy is correct) |

## 6. Sanitizers and Valgrind [NEW]

- **ASan + UBSan:** `make sanitize` ran the full end-to-end suite (136 cases)
  and the fault-hook suite (57 cases) on both architectures, with no reports.
  The harness fails a run if stderr contains an ASan, LSan or UBSan marker,
  so the expected-failure cases are checked as well.
- **The `LD_PRELOAD` shim is not combined with the sanitizer runtime.** The
  standalone-build validation showed that ASan aborts when it does not come first in the library list.
  The shim cases run on the benchmark build only.
- **No LeakSanitizer in the forked service**, because it exits with
  `_exit()`. Valgrind with `--trace-children=yes` covers it.
- **Valgrind (amd64, translated):** `valgrind -q --leak-check=full
  --errors-for-leak-kinds=definite,indirect --error-exitcode=99
  --trace-children=yes ./ipcbench [--slot-size 4093] --sizes
  1,4093,4094,65537,300001 T W 2 1 /tmp/vg.csv` was run for all 9
  combinations. Each exited 0 with no Valgrind output.
- **Concurrency correctness is not established.** Neither tool checks
  process-shared mutex or condition-variable logic, and ThreadSanitizer does
  not model cross-process synchronization. The seeded stress cases exercise
  many interleavings without proving their absence of bugs.

## 7. Harness self-validation: `make selftest` [NEW]

`tests/selftest.py` runs synthetic processes through `tests/bounded.py`. In a
`finally` block it SIGKILLs every process group it created, even if a control
fails.

| Controls | Control | Expected and observed |
|---|---|---|
| 1 | Positive: `sh -c 'echo ok'` | Accepted, output captured |
| 1 | `sh -c 'sleep 300 & sleep 300'` with a 1 s limit | Rejected with "timed out after 1s" well within 30 s. The whole process group, including the background child, is gone afterwards. |
| 1 | `sh -c 'sleep 300 & exit 0'` | Rejected with "outlived". The group is killed and gone afterwards. |
| 4 | **Simulated** sanitizer reports: a script prints each marker in `SANITIZER_MARKERS` to stderr, with no instrumentation involved | Each rejected as a "sanitizer report" |
| 1 | Positive: near-miss stderr (`runtime ok`) | Accepted |
| 3 | **Real** reports from tiny programs compiled with `-fsanitize=address` (heap-buffer-overflow, leak) or `-fsanitize=undefined` (signed overflow) | Each rejected as a "sanitizer report" |
| **11** | **Total** | |

## 8. Copy workload: optimization prevention [NEW / SRC]

- `gcc -O2` object code for `workload_chunk` (arm64) still contains the
  `bl memcpy` call for the `copy` case.
- The source keeps the stores alive in two ways. The destination is heap
  memory reachable from the workload state, which
  `workload_verify_copy()` reads later. After each copy there is also an
  empty `__asm__ __volatile__("" : : "r"(p) : "memory")` barrier.
- On stream transports the kernel writes directly into the private buffer
  through `read()`, so those stores cannot be elided.
- Timed and warmup copy exchanges perform no checksum or comparison.
  Verification happens only through the separate untimed control request.

## 9. Peer death before peer-failure handling [NEW, superseded by section 13]

| Transport | Client SIGKILLed mid-run (arm64, `--init`) | Surviving service after 1 s |
|---|---|---|
| `pipe` | Service sees EOF and exits | 0 |
| `socket` | Service sees EOF and exits | 0 |
| `shm` | Service stays blocked in `pthread_cond_wait` | **1 (orphaned)**: fixed later (section 13) |

## 10. Standalone build and validation infrastructure (summary) [COURSEWORK]

This earlier validation covered the unchanged coursework implementation (pipe and shm with `crc`
and `transfer`) natively on arm64, with amd64 under translation:
- strict build
- 2,917 CRC reference cases
- end-to-end tests
- short-I/O shim
- ASan and UBSan
- Valgrind
- harness negative controls, performed manually at the time

Those results applied to the coursework code. They are not evidence for the
refactored transport and workload code, which was re-validated above. The
original record is available in Git history (commit `7517fec`).

## 11. Open items at this point [OPEN]

These items were open after the work in sections 1–10. All were completed
later: peer death (section 13), the experiments and analysis (sections
15–16), and the amd64 image build and CI (section 17). One limit remains:
shutdown has a deadline, but ordinary exchanges do not.

- Peer-death detection and recovery for shared memory: robust mutexes,
  parent-death signaling and deadlines.
- A `linux/amd64` build of the RelayBench Dockerfile, and CI.
- Repeated benchmark runs, CPU affinity, environment capture and statistical
  analysis.

## 12. Copy-verification correction and re-validation [NEW]

**Defect found and fixed.** The copy-verification request returned 0
(success) when there was no unverified message, which happens before the
first message or when the request is repeated. That would be a vacuous
success. The fixes:
- Verification now requires a completed message that has not yet been
  verified, and clears that state afterwards.
- Otherwise the service replies `RB_VERIFY_REJECTED` (`0xFFFFFFFF`), and the
  client reports a rejected request separately from a mismatch.
- In non-copy workloads the request is rejected the same way, and the
  service keeps serving.
- A static assertion keeps `RB_MAX_MESSAGE` (16 MiB) below both the control
  value and the largest mismatch reply.
- Verification requests are issued only in the untimed pre-flight; the
  timed loop never sends one. This was checked by source inspection.

**New tests** (part of `make test`; the protocol test also runs under
sanitizers in `make sanitize`):

| Test | Cases | Checks |
|---|---|---|
| `tests/protocol_test.c` | 66 checks | On each transport, sent directly over the transport API: verification rejected before any message, when repeated, and in handoff/crc; the service keeps working after a rejection; verification covers exactly the last message (600 bytes after a corrupted 1,000-byte message passes); exact mismatch offsets (701, 1). shm uses a 64-byte slot. |
| `tests/copy_evidence.py` | 2 | `objdump -dr` of `src/workload.c` at `-O2` and `-O3`: `workload_chunk` still calls `memcpy` |
| `tests/stale_mutation.py` | 4 | Two mutants, each built with poisoning on and with poisoning removed (details below) |

The two mutants in `tests/stale_mutation.py`:
- An omitted shm copy.
- An incomplete shm copy (first chunk only), for messages from #9 on.

With `--slot-size 64 --sizes 100`, pre-flight message #9 (99 B) follows the
verified message #8 (199 B):
- With poisoning, both mutants are caught at length 99, at offsets 0 and 64.
- With poisoning removed, both pass, because the stale but correct bytes
  mask the defect. This demonstrates that the poisoning is what catches them.

**Docker rebuild:**
- Command: `docker build --no-cache --platform linux/arm64 -t
  relaybench-dev:arm64-m3 .`, exit 0.
- Base: `debian@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e`.
- Platform: `uname -m` = `aarch64`, `dpkg --print-architecture` = `arm64`.
- Packages installed:
  - gcc 4:12.2.0-3
  - gcc-12 12.2.0-14+deb12u1
  - libc6-dev 2.36-9+deb12u14
  - make 4.3-4.1
  - python3 3.11.2-1+b1
  - binutils 2.40-2
  - libasan8 and libubsan1 12.2.0-14+deb12u1

  These are the same versions as in the standalone-build validation.

**Re-validation after the fixes:**

| Step | arm64 exit (rebuilt image) | amd64 exit (translated) | Result |
|---|---|---|---|
| `make`, `make strict` | 0 | 0 | No warnings |
| `make crc-test` | 0 | 0 | 2,917 cases |
| `make test` | 0 | 0 | 136 + 69 + 66 checks + 2 + 4 |
| `make selftest` | 0 | 0 | 11 controls |
| `make sanitize` | 0 | 0 | protocol test (66) + 136 + 57, with no sanitizer reports |

## 13. Process lifecycle and peer-failure handling [NEW]

Executed on 2026-11-28 on the working tree for this change, before it was
committed:
- Native arm64: `relaybench-dev:arm64-m3`, rebuilt from the Dockerfile.
- amd64 under translation: `cs537:latest`.

The same `logs/m4/validate.sh` was used in both, run with `--init` and
`--network none`.

### Regression gates

| Step | Cases | arm64 exit | amd64 exit |
|---|---|---|---|
| `make`, `make strict` (benchmark and fault builds, `-Werror`) | — | 0 | 0 |
| `make crc-test` | 2,917 | 0 | 0 |
| `make test`: end-to-end | 136 | 0 | 0 |
| `make test`: fault injection, including the `LD_PRELOAD` shim | 69 | 0 | 0 |
| `make test`: copy-verification protocol | 66 checks | 0 | 0 |
| `make test`: copy evidence and stale-buffer mutation | 2 + 4 | 0 | 0 |
| `make test`: peer failure | 32 scenarios + 18 positive controls | 0 | 0 |
| `make test`: output integrity and shutdown deadline (`tests/output_test.py`) | 15 | 0 | 0 |
| `make selftest` | 12 controls (one new: grace-period acceptance) | 0 | 0 |
| `make sanitize` (ASan + UBSan: protocol, end-to-end, fault hooks without the shim, peer failure, output) | 66 + 136 + 57 + 50 + 15 | 0 | 0 |
| Peer-failure suite repeated 5 more times | 5 × 50 | 0 (each) | 0 (each) |
| Valgrind `--trace-children=yes`, all 9 combinations (section 6 command) | 9 | n/a | 0 each, no output |
| Valgrind on a failure path (`svc-begin:3`, shm copy, fault build) | 1 | n/a | 1 (expected fail-stop), 0 Valgrind errors |

Build separation was checked with `strings` and `nm` on both architectures:
- `ipcbench`: 0 fault strings.
- `ipcbench-fault`: 5 fault strings.
- `ipcbench-asan`: `__asan_init` present, no fault strings.

ASan and UBSan reported nothing. As before, that does not establish
concurrency correctness.

### Deterministic failure injection (`tests/peer_failure.py`)

Fault sites (`src/fault.c`) fire at fixed protocol positions, with no
sleeps:
- `svc-*` sites count the service's data messages.
- `cli-*` sites count the client's data messages.

With `--slot-size 4096`, shm message 5 has 2 chunks and message 7 has 3.
Stream message 13 (524,289 B) is larger than every kernel buffer and the
256 KiB read limit, so its first read is always partial.

The harness is a child subreaper (`PR_SET_CHILD_SUBREAPER`). A service
orphaned by its client's death is therefore reparented to the harness,
which reaps it and records how it died. Zombies never count as live.

For every scenario the suite asserts:
- The `FAULT-INJECTED` marker is present.
- The survivor's status (client exit 1, or client `SIGKILL` with exactly
  one reaped orphan).
- The expected diagnostic.
- The latency from injection to the survivor being gone is under 2 s
  (CLOCK_MONOTONIC on both sides).
- No live process remains in the process group.
- `OUTPUT.csv` was not created. Where the client survives, the
  `.partial.PID` file was also removed.

The 18 positive controls are the fault build with nothing armed, on all
nine combinations, both with and without the layer-isolation knobs. Each
must succeed and produce its CSV.

Representative run (arm64, from `make test`, final validation run for this change):

| category | scenario | transport | workload | fault | observed | injection -> survivor gone | processes |
|---|---|---|---|---|---|---|---|
| handled | shm svc before first message | shm | handoff | svc-start:1 | client exit 1; detected by supervisor (waitid) | 1.04 ms | none left |
| handled | shm svc dies holding mutex | shm | copy | svc-begin:3 | client exit 1; detected by supervisor (waitid) | 1.37 ms | none left |
| handled | shm svc dies mid multi-chunk | shm | crc | svc-chunk:7 | client exit 1; detected by supervisor (waitid) | 4.29 ms | none left |
| handled | shm svc dies before reply | shm | handoff | svc-reply:5 | client exit 1; detected by robust mutex (EOWNERDEAD) | 1.22 ms | none left |
| handled | shm svc dies while idle (cond_wait) | shm | copy | cli-kill-service:4 | client exit 1; detected by supervisor (waitid) | 1.29 ms | none left |
| handled | shm svc dies in timed sweep | shm | crc | svc-begin:40 | client exit 1; detected by supervisor (waitid) | 5.57 ms | none left |
| handled | shm svc orderly exit 3 | shm | handoff | exit:3 | client exit 1; detected by supervisor (waitid) | 1.34 ms | none left |
| handled | shm client dies before service starts | shm | handoff | cli-start:1 | client SIGKILL; service signal 9 | 1.05 ms | orphan reaped by harness |
| handled | shm fork/PDEATHSIG race (forced) | shm | copy | cli-race:1 | client SIGKILL; service exit 1 | 0.98 ms | orphan reaped by harness |
| handled | shm client dies holding mutex | shm | crc | cli-locked:3 | client SIGKILL; service signal 9 | 4.01 ms | orphan reaped by harness |
| handled | shm client dies mid multi-chunk | shm | handoff | cli-chunk:5 | client SIGKILL; service signal 9 | 1.42 ms | orphan reaped by harness |
| handled | shm client dies awaiting reply | shm | copy | svc-kill-parent:4 | client SIGKILL; service signal 9 | 1.36 ms | orphan reaped by harness |
| handled | pipe svc dies mid header | pipe | crc | svc-header:3 | client exit 1; detected by supervisor (waitid) | 5.15 ms | none left |
| handled | pipe svc dies mid payload | pipe | copy | svc-chunk:13 | client exit 1; detected by stream EOF/EPIPE | 0.77 ms | none left |
| handled | pipe svc dies before reply | pipe | handoff | svc-reply:4 | client exit 1; detected by stream EOF/EPIPE | 1.43 ms | none left |
| handled | pipe svc before first message | pipe | crc | svc-start:1 | client exit 1; detected by supervisor (waitid) | 0.93 ms | none left |
| handled | pipe svc dies while idle | pipe | copy | cli-kill-service:4 | client exit 1; detected by stream EOF/EPIPE | 1.10 ms | none left |
| handled | socket svc dies mid header | socket | handoff | svc-header:3 | client exit 1; detected by stream EOF/EPIPE | 1.26 ms | none left |
| handled | socket svc dies mid payload | socket | crc | svc-chunk:13 | client exit 1; detected by supervisor (waitid) | 4.01 ms | none left |
| handled | socket svc dies before reply | socket | copy | svc-reply:4 | client exit 1; detected by stream EOF/EPIPE | 0.71 ms | none left |
| handled | socket svc before first message | socket | handoff | svc-start:1 | client exit 1; detected by supervisor (waitid) | 0.84 ms | none left |
| handled | socket svc dies while idle | socket | crc | cli-kill-service:4 | client exit 1; detected by stream EOF/EPIPE | 3.96 ms | none left |
| handled | pipe client dies mid payload | pipe | crc | cli-chunk:5 | client SIGKILL; service signal 9 | 4.67 ms | orphan reaped by harness |
| handled | pipe client dies awaiting reply | pipe | copy | svc-kill-parent:4 | client SIGKILL; service signal 9 | 1.39 ms | orphan reaped by harness |
| handled | pipe fork/PDEATHSIG race (forced) | pipe | copy | cli-race:1 | client SIGKILL; service exit 1 | 1.08 ms | orphan reaped by harness |
| handled | socket client dies mid payload | socket | handoff | cli-chunk:5 | client SIGKILL; service signal 9 | 1.09 ms | orphan reaped by harness |
| handled | socket client dies awaiting reply | socket | crc | svc-kill-parent:4 | client SIGKILL; service signal 9 | 3.59 ms | orphan reaped by harness |
| handled | socket fork/PDEATHSIG race (forced) | socket | crc | cli-race:1 | client SIGKILL; service exit 1 | 1.00 ms | orphan reaped by harness |
| layer-isolation | robust mutex, client side (watchdog passive) | shm | copy | svc-chunk-signaled:7 | client exit 1; EOWNERDEAD from pthread_cond_wait | 0.99 ms | none left |
| layer-isolation | robust mutex, service side (PDEATHSIG off) | shm | crc | cli-header-signaled:3 | client SIGKILL; service exit 1 | 4.40 ms | orphan reaped by harness |
| negative-control | negative control: no watchdog -> hang | shm | handoff | svc-begin:3 | harness: timed out | n/a (no detection by design) | group killed by harness |
| negative-control | negative control: no PDEATHSIG -> orphan | shm | crc | cli-locked:3 | harness: outlived | n/a (no detection by design) | group killed by harness |

**Latency, by category** (injection marker → survivor gone, CLOCK_MONOTONIC).
These are the final validation runs for this change: `make test` plus 5 repeats, i.e. 6 runs per
architecture, and the sanitizer run.

| Category | Rows per run | arm64 (6 runs) n / min / median / max | amd64, translated (6 runs) | arm64 ASan+UBSan (1 run) |
|---|---|---|---|---|
| Handled peer failures (default protections) | 28 | 168 / 0.42 / 1.29 / 10.15 ms | 168 / 2.57 / 12.66 / 41.91 ms | 28 / 2.16 / 6.64 / 986.90 ms |
| Layer isolation (one protection disabled) | 2 | 12 / 0.67 / 2.60 / 5.00 ms | 12 / 8.90 / 10.87 / 12.48 ms | 2 / 936.98 / 955.01 / 973.05 ms |
| Negative controls (protection disabled, failure not detected by design) | 2 | — | — | — |
| Positive controls (no fault) | 18 | — | — | — |

- **Negative controls have no latency.** They end only through the harness
  timeout (3 s) or the leftover-process detection, and are reported as
  such.
- **The sanitizer column includes ASan/LSan process-exit work.**
- **Reconciliation of an earlier figure:** an earlier summary gave "180
  observations, median 1.34 ms". That was 168 handled + 12 layer-isolation
  rows pooled together. Split by category, the logs behind that summary, from before the section 14 fixes, give
  handled n=168, 0.35 / 1.34 / 10.78 ms, and layer isolation n=12,
  0.63 / 2.44 / 4.97 ms.

Observations:
- **Which detection fires first is a race between independent mechanisms.**
  The supervisor, the robust mutex and stream EOF/EPIPE all detect the same
  failures, and any of them ends the run. The tests accept any of them;
  each one is exercised.
- **The fork/registration race is covered.**
  - `cli-start:1` usually kills the client before the service has called
    `prctl`, and the service then exits through the `getppid()` check.
  - `cli-race:1` forces this path deterministically. The service blocks on
    a pipe until the client is certainly dead, then registers.
- **Layer isolation:**
  - With the watchdog passive, the client's robust mutex reports
    `EOWNERDEAD` from `pthread_cond_wait`.
  - With PDEATHSIG off, the service's robust mutex catches a client that
    died holding the mutex.
- **Negative controls** show that each layer is necessary:
  - With no watchdog, a service death while the client sleeps in
    `pthread_cond_wait` hangs until the harness timeout.
  - With no PDEATHSIG, a client death leaves a live orphan, which the
    harness detects.
- **`ENOTRECOVERABLE` is not exercised.** It is handled in code, but this
  protocol never unlocks an owner-dead mutex, so no test reaches it.

### Normal-path overhead (smoke check only)

Per-exchange additions:
- The robust mutex: glibc maintains the per-thread robust list on each lock
  and unlock, adding a few user-space stores and no system call when
  uncontended.
- The client is now multi-threaded (supervisor thread), which disables
  glibc's single-thread fast paths.

Added once per run:
- `prctl`
- thread creation
- the `lstat`/`rename` for output

There are no timed waits, polling or liveness checks per message: the
supervisor sleeps in `waitid()`.

A before/after smoke check (`logs/m4/smoke.py`, not published):
- Builds compared: commit `0fdf06b` (before peer-failure handling) and the
  build with peer-failure handling.
- Configuration: 5 alternating rounds × 5,000 samples, sizes 64 B and
  64 KiB, handoff and crc, on each transport, arm64.
- Result: after/before median ratios between 0.989 and 1.032.

This rules out a severe regression only. It is a single uncontrolled run in
a VM, not a performance result.

## 14. Shutdown and output-handling corrections [NEW]

Findings and corrections. All are in commit `d556b20`. The gate in
section 13 was re-run after these fixes, on arm64 and translated amd64, all
exit 0.

1. **The shutdown deadline started too late.** It began only after the
   shutdown request had been sent. For `shm`, sending the request takes the
   shared mutex, which could block indefinitely if a live service held it.
   Fixes:
   - The 5 s deadline is now taken before the request.
   - For `shm`, the request is delivered with
     `pthread_mutex_clocklock(CLOCK_MONOTONIC, deadline)`.
   - The exit wait uses the same deadline.
   - For streams, the 4-byte request cannot block: the protocol is
     synchronous, so the buffer is empty.

   Test: `svc-stall-shutdown`, where the service stays alive but stops on
   receiving the request (`shm`: holding the mutex). The service is killed
   at 5.04–5.06 s on all three transports.

   Scope note: a mutex held by a live service at the moment shutdown starts
   cannot be produced deterministically in this protocol. The service is
   idle in `pthread_cond_wait` whenever the client is outside an exchange,
   so only a spurious wakeup could lead to it. That branch was checked by
   review only. A live peer that stalls *during an ordinary exchange* is
   still not detected (documented).
2. **Data race on the output path.** The partial-output path was published
   to the supervisor thread through plain globals. It is now copied into
   supervisor-owned storage under the supervisor mutex, and read under the
   same mutex. The exit hook uses the same storage.
3. **Failure-path ordering.** The supervisor wrote its diagnostic before
   removing the partial output. It now removes the partial file first, then
   makes one `write(2)`. A stderr pipe that nobody drains can still block
   that write (documented).

**Reviewed with no change needed:**
- Supervisor-creation failure: the client kills and reaps the child itself,
  with no supervisor involved.
- The supervisor's state is reset only while no supervisor is running.
- The exit announcement precedes the shutdown request.
- A crash during shutdown is reported through the exit status.
- Reaping has a single owner, and `kill()` is issued only under the mutex
  while the service is unreaped.
- The rename happens only after a clean service exit and a successful
  `fclose()`.

**New output-integrity tests** (`tests/output_test.py`, 15 cases):
- A successful run replaces an existing `OUTPUT`.
- A failed run keeps an existing `OUTPUT` and removes its partial file.
- A client SIGKILL leaves `OUTPUT` untouched and at most an
  `OUTPUT.partial.PID` file.
- A real `rename()` failure is reported with exit 1, and the partial file is
  removed.
- A directory `OUTPUT` is rejected.
- A symlink `OUTPUT` is written through in place (documented limitation).
- The stalled-shutdown deadline on each transport.

`rename()` publication is atomic within the file system, but it is not
crash-durable.

## 15. Reproducible experiment infrastructure and initial campaigns [NEW]

Executed on 2026-11-28 on a working tree based on commit `d556b20`, plus the
then-uncommitted experiment-infrastructure changes.

### Pre-campaign gate (arm64, `relaybench-dev:arm64-m3`, `logs/m5/validate.sh`)

All steps exited 0:
- `make clean`, `make`, `make strict`
- `make crc-test`: 2,917 cases.
- `make test`:
  - end-to-end: 155 cases, including 19 new affinity cases
  - fault injection: 69
  - copy-verification protocol: 66
  - copy evidence: 2; stale-buffer mutation: 4
  - peer failure: 32 scenarios + 18 positive controls
  - output integrity: 15
  - runner validation: 19
- `make selftest`: 12.
- `make sanitize`: 66 + 155 + 57 + 50 + 15, with no sanitizer reports.
- Five more peer-failure repeats.
- Build separation: `ipcbench` has 0 fault strings; `ipcbench-asan` has
  `__asan_init`.

The affinity code is included in the sanitizer run. `make strict` and
`make test` were also re-run on translated amd64 (`cs537:latest`); the
result is in `logs/m5/amd64-test.log`.

**Affinity cases** (`tests/test.py` §10):
- On each transport: same CPU, different CPUs, and client-only pinning. The
  test checks the reported `client_affinity`, `supervisor_affinity` and
  `service_affinity`.
- Unpinned runs report the allowed set.
- 7 invalid requests exit 2:
  - a CPU outside the allowed set, for the client or the service
  - `-1`, `x`, an empty value, or an overflowing value
  - a repeated option

**Runner validation** (`tests/runner_test.py`, 19 cases, synthetic
`tests/fake_ipcbench.py`, temporary directories only):
- A successful campaign with reproducible order, matched seeds and
  summaries. No hostname appears in the manifest.
- An existing campaign directory is never reused.
- Rejection, with explicit errors, of:
  - a wrong schema
  - a missing row
  - a duplicate observation
  - a wrong transport
  - child exit 1
  - truncated output
  - a left-behind partial file
  - wrong effective affinity
- A timeout kills the process group, including a grandchild, and fails the
  run.
- Resuming executes only the missing runs.
- An interrupted attempt is archived and re-run.
- A failed run is kept, and retried only with `--retry-failed`.
- A tampered CSV and tampered `meta.json` are rejected.
- Invalid affinity is rejected, and an unsupported `diff:auto` placement is
  skipped and recorded.
- A changed binary is refused.
- Nearest-rank percentiles and the throughput formula are checked against
  known values.

### Campaigns

All campaigns, including the pilot, used one binary
(`sha256 702fdb0dd533a34e…`), one image (`relaybench-dev:arm64-m3`) and one
source tree. Every planned run was accepted (status `ok`, re-validated by
`validate`), and no run failed or timed out. `benchmarks/campaigns.json`
records each campaign's IDs, hashes and per-run CSV checksums.

| Campaign | Role | Runs planned / accepted | Accepted timed observations | Summed run time |
|---|---|---|---|---|
| `pilot-20261128T211202Z-bc3412` | pilot only (200 samples) | 27 / 27 | 45,000 | 20 s |
| `exp-a-20261128T211255Z-1f770e` | Experiment A | 45 / 45 | 1,890,000 | 133 s |
| `exp-b-20261128T211511Z-fd6dee` | Experiment B | 75 / 75 | 75,000 | 54 s |
| `exp-b-boundary-20261128T211606Z-0ee940` | optional slot boundary | 15 / 15 | 45,000 | 2 s |
| `exp-c-20261128T211609Z-c75c16` | Experiment C | 45 / 45 | 180,000 | 19 s |
| `exp-tail-20261128T211629Z-daa372` | optional tail (10,000 samples) | 15 / 15 | 300,000 | 4 s |

The environment had 10 allowed vCPUs (0–9), so Experiment C was not skipped:
- `same:auto` placed both processes on vCPU 1.
- `diff:auto` placed them on vCPUs 1 and 2.

Every Experiment C run's reported masks matched the request.

### Methodological finding (observation, not a conclusion)

The unpinned per-run medians are **bimodal**. At 64 B, a run's median
falls either in a fast regime (about 3–6 µs) or a slow regime (about
31–35 µs). The pinned Experiment C runs each sit in a single regime:
- same vCPU: all 15 runs fast
- different vCPUs: all 15 runs slow

The number of unpinned Experiment A runs (out of 5) that fell in the fast
regime at 64 B was:
- pipe/copy: 4
- pipe/crc: 3
- pipe/handoff: 2
- shm/copy: 3
- shm/crc: 3
- the other four configurations: 4 each

Cross-run medians of unpinned configurations can therefore reflect where the
guest scheduler placed the two processes, rather than the transport or
workload. The later analysis addresses this by basing the transport
comparisons on pinned placements (section 16 and [results.md](results.md)).

### Campaign identity and re-validation

**Source identity.** The campaigns were recorded from a dirty working tree:
Git `d556b20` plus the uncommitted experiment-infrastructure changes
(`RB_GIT_DIRTY` in each manifest). They were not collected from a clean
commit. The mapping to the published commit `086f01c` is established by
hashes:
- Every file the runner hashes (`src/*`, `include/*`, `Makefile`) is
  byte-identical in commit `086f01c` to the `source_sha256` recorded in all six
  manifests.
- `tools/run_benchmarks.py` matches `runner_sha256`.
- Every configuration file matches its `config_sha256`.
- Rebuilding from the committed tree in the same image reproduces the
  measured binary exactly: `702fdb0dd533a34e7321c573a1f7852fd363c5140c1f7a446a25634ca8218495`.

The runner hashes only the build inputs. Documentation, tests and
configuration files outside a campaign do not affect a campaign's identity.
`run` refuses to resume when the binary or the hashed sources differ.

**Re-validation.** `validate` was run for all six campaigns, with every
planned run accepted: 195 final runs and 2,490,000 timed observations,
plus the pilot (27 runs, 45,000 observations), which is excluded from all
totals and analysis.

**Gap found.** `validate` does not compare each run's recorded
`binary_sha256` with the manifest. A run can only be produced by the
manifest's binary, because `run` refuses otherwise, but a hand-edited
`meta.json` would go unnoticed. Closing it in the runner would change the
runner hash recorded in the manifests. The check is therefore enforced in
the analysis tool, which rejects any run whose binary differs from its
campaign's. (The check was later added to the runner as well; see
section 17.)

**Privacy.** No host paths, hostnames, emails or credentials appear in the
manifests, plans, configurations or `benchmarks/campaigns.json`. Argument
vectors use repository-relative paths.

## 16. Controlled-placement experiments and analysis [NEW]

**Campaigns.** These campaigns used the same binary as section 15, rebuilt
from the published commit `086f01c`: SHA-256 `702fdb0d…8495`, identical source
hashes. Every planned run was accepted, and `validate` reported 0 failed,
0 missing and 0 invalid for each campaign.

| Campaign | Runs | Timed observations |
|---|---|---|
| `exp-a2-20261128T213104Z-374b77` | 90 / 90 | 3,780,000 |
| `exp-b2-20261128T213522Z-1b32a0` | 150 / 150 | 150,000 |
| `exp-b3-20261128T214011Z-e95576` | 30 / 30 | 90,000 |
| `exp-tail2-20261128T214018Z-c6fc90` | 30 / 30 | 600,000 |

Combined with the initial campaigns in section 15 (195 runs, 2,490,000 observations), the analysis covers 9
campaigns: **495 runs and 7,110,000 timed observations**. The pilot is
excluded.

**Analysis validation** (`tests/analysis_test.py`, 7 cases, arm64
container, exit 0):
- Statistics match an independent nearest-rank reference implementation
  in 20 run/size cases.
- The pilot is excluded.
- Run aggregation (median and range) is correct.
- Matched-repetition ratios are correct, and unmatched sets are rejected.
- Campaigns from different binaries are rejected.
- Missing and duplicate campaigns are rejected.
- A tampered `meta.json` binary, a tampered raw CSV and a tampered
  `summary.json` are each rejected.

**Full analysis** (`python3 -B tools/analyze.py`, exit 0):
- It recomputed all 7,110,000 samples and matched every runner summary.
- Run twice, it produced byte-identical figures, tables and package
  (deterministic output).
- Numerical claims in `README.md` and `docs/results.md` were checked
  against `docs/results/generated.md` and `docs/results/data/key_numbers.json`.

**Raw archive:**
- `dist/relaybench-m6-raw.tar.xz`, 17.2 MB, SHA-256 `27b95fd6…4d55`.
- Integrity was verified by full extraction: all 495 `output.csv` files
  match their recorded checksums.
- No private paths or identifiers appear in its JSON files.

**C and runner code:** unchanged since the validation in section 15, so no C
regression re-run was needed.

## 17. Release validation and cross-architecture CI [NEW]

**Runner correction** (commit `66be1c3`):
- `validate_completed()` now rejects a run whose `meta.json` binary hash
  differs from its campaign manifest. A runner regression test was added;
  the runner suite now has 20 cases.
- All ten local campaigns (nine final plus the pilot) pass the stricter
  check, and no manifest was rewritten.
- Historical manifests record the original runner, `tools/run_benchmarks.py`
  at `086f01c` (SHA-256 `ff079a19…6a20`). To validate with that version:
  `git show 086f01c:tools/run_benchmarks.py > /tmp/rb.py`, then
  `python3 /tmp/rb.py validate benchmarks/results/<id>`.

**Test-harness corrections** (commit `00cacff`, no product code changed).
GitHub-hosted runners exposed two assumptions in `tests/peer_failure.py`:
1. In the forced fork/PDEATHSIG race, the kernel closes a dying process's
   files before it reparents children and delivers parent-death signals.
   The service can therefore end through either protective path, the
   `getppid()` check or SIGKILL from PDEATHSIG, and both are now accepted.
   The diagnostic is still checked on the `getppid()` path.
2. The subreaper could collect an earlier run's late zombie. Stragglers are
   now drained before each run.

**GitHub Actions** (`.github/workflows/ci.yml`; read-only permissions; job
timeout 45 min; per-step timeouts). Steps:
- optimized and strict builds
- a check for fault strings in the benchmark binary
- `make test`, `make selftest`
- `tests/analysis_test.py`
- `make sanitize`

| Run | Commit | Linux amd64 (`ubuntu-24.04`, native) | Linux arm64 (`ubuntu-24.04-arm`, native) |
|---|---|---|---|
| [46194270254](https://github.com/AdhyotSingh/relaybench/actions/runs/46194270254) | `527fd06` | failure (sanitizer step: forced-race test) | failure (`make test`: forced-race test) |
| [46195097442](https://github.com/AdhyotSingh/relaybench/actions/runs/46195097442) | `00cacff` | **success** | **success** |

**Clean-room gate:**
- **Setup:** a fresh `git clone` of the published repository; `docker build
  --no-cache -t relaybench-cleanroom .`, which downloaded the digest-pinned
  base and the Debian packages; arm64; gcc 12.2.0.
- **Binary:** the rebuilt `ipcbench` has SHA-256 `702fdb0d…8495`, identical
  to the measured binary.
- **Suites** (inside the fresh image, all exit 0):
  - `make strict`
  - `make test`: CRC 2,917; end-to-end 155; faults 69; protocol 66; copy
    evidence 2; stale mutation 4; peer failure 32 + 18; output 15;
    runner 20
  - `make selftest`: 12
  - analysis tests: 7
  - `make sanitize`: 66 + 155 + 57 + 50 + 15
  - 0 fault strings in `ipcbench`
- **README commands:** run successfully, and all nine transport/workload
  combinations completed.
- **Small campaign** (the pilot configuration, 27 runs, in a temporary
  results directory):
  - interrupted with `--max-runs 10`
  - resumed (17 executed, 10 previously ok)
  - `validate` (27/27 ok) and `summarize` succeeded

**Raw-data reproduction** (fresh clone at `00cacff`, plus the release
archive only):
- The archive checksum verified. Its members are only regular files and
  directories, with no links, absolute paths or `..`, and only the nine
  final campaign directories.
- After extraction, all 495 raw CSVs match `benchmarks/published/*/raw_checksums.sha256`.
- `tools/analyze.py` regenerated every table, figure and package file, and
  `git status` reported no differences: the outputs are byte-identical to
  the published files.
- No pilot data, private paths or course identifiers appear in the
  archive.

**Additional amd64 Dockerfile build** (translated, `--platform linux/amd64`,
built from scratch from the fresh clone; exit 0):
- gcc 12.2.0; `make test` exited 0 with every suite passing: CRC 2,917,
  end-to-end 155, faults 69, protocol 66, copy evidence 2, stale mutation 4,
  peer failure 32 + 18, output 15, runner 20.
- The amd64 `ipcbench` SHA-256 is `8b3da962…1e9b`. It differs from the
  arm64 measurement binary, as expected for a different architecture. No
  measurements were taken with it.
