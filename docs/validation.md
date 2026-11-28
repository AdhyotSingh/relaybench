# Validation record

Milestones M2–M3 (modular transports, receiver workloads, Unix sockets).
Validation was executed on 2026-11-28 against the M2–M3 working tree, and
re-run after the pre-publication review fixes (section 12). This supersedes
the M1 record; section 10 summarizes what M1 established.

Each section below is marked with one of these labels:
- **[NEW]**: executed during M2–M3. The results are below.
- **[M1]**: executed in M1 against the coursework code and not repeated.
- **[SRC]**: a finding from source inspection.
- **[DEFERRED]**: planned for a later milestone.

Timings produced by these runs are correctness exercises only. **They are not
performance results.** No benchmark campaign has been run in RelayBench.

## 1. Environment [NEW]

| | Primary (native) | Compatibility (translated) |
|---|---|---|
| Host | Apple Silicon Mac, Docker Desktop 29.8.2 (Linux VM, **not bare-metal Linux**) | same |
| Kernel | 7.0.14-linuxkit `aarch64` | 7.0.14-linuxkit, run as `linux/amd64` under **x86-64 binary translation** |
| Image | `relaybench-dev:arm64-m3`, rebuilt from this repository's Dockerfile with `--no-cache` (section 12). Earlier M2–M3 runs used the M1-built image with the same package versions. | Pre-existing local Ubuntu 22.04 course image (`cs537:latest`), not the RelayBench Dockerfile |
| Toolchain | gcc 12.2.0, Python 3.11.2 | gcc 11.4.0, Python 3.10.12, Valgrind 3.18.1 |
| Executable | `readelf`: `Machine: AArch64` | `Machine: Advanced Micro Devices X86-64` |

Method:
- The source is mounted read-only, copied to `/tmp` in the container, and
  built from clean. The containers run with `--network none` and `--init`.
- The Dockerfile was rebuilt from scratch for `linux/arm64` during the
  pre-publication review (section 12).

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

Abrupt service exit is **not** tested on `shm`. It would hang: that is the
known peer-death limitation deferred to M4.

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
- **The `LD_PRELOAD` shim is not combined with the sanitizer runtime.** M1
  showed that ASan aborts when it does not come first in the library list.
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

## 9. Peer death [NEW]

| Transport | Client SIGKILLed mid-run (arm64, `--init`) | Surviving service after 1 s |
|---|---|---|
| `pipe` | Service sees EOF and exits | 0 |
| `socket` | Service sees EOF and exits | 0 |
| `shm` | Service stays blocked in `pthread_cond_wait` | **1 (orphaned)**: the known limitation, deferred to M4 |

## 10. M1 record (summary) [M1]

M1 validated the unchanged coursework implementation (pipe and shm with `crc`
and `transfer`) natively on arm64, with amd64 under translation:
- strict build
- 2,917 CRC reference cases
- end-to-end tests
- short-I/O shim
- ASan and UBSan
- Valgrind
- harness negative controls, performed manually at the time

Those results applied to the coursework code. They are not evidence for the
M2–M3 code, which was re-validated above. The M1 record is available in Git
history (commit `7517fec`).

## 11. Deferred [DEFERRED]

- Peer-death detection and recovery for shared memory: robust mutexes,
  parent-death signaling and deadlines (M4).
- A `linux/amd64` build of the RelayBench Dockerfile, and CI.
- Repeated benchmark runs, CPU affinity, environment capture and statistical
  analysis (M5/M6).

## 12. Pre-publication review [NEW]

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

**Docker rebuild (network authorized):**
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

  These are the same versions as in M1.

**Re-validation after the fixes:**

| Step | arm64 exit (rebuilt image) | amd64 exit (translated) | Result |
|---|---|---|---|
| `make`, `make strict` | 0 | 0 | No warnings |
| `make crc-test` | 0 | 0 | 2,917 cases |
| `make test` | 0 | 0 | 136 + 69 + 66 checks + 2 + 4 |
| `make selftest` | 0 | 0 | 11 controls |
| `make sanitize` | 0 | 0 | protocol test (66) + 136 + 57, with no sanitizer reports |
