# Validation record

Milestone M1 (foundation). Validation was executed on 2026-11-26.

Each section below is marked with one of these labels:
- **[NEW]**: executed during M1. The results are below.
- **[HIST]**: reported by the original coursework and not re-executed here.
- **[SRC]**: a finding from source inspection.
- **[DEFERRED]**: planned for a later milestone.

Timings produced by these runs are correctness exercises only. **They are not
performance results.** No benchmark campaign has been run in RelayBench.

## 1. Environment [NEW]

### Primary: native arm64 container (Docker Desktop VM)

| Item | Value |
|---|---|
| Host | Apple M5, 10 cores, macOS 26.6 (25G72) |
| Virtualization | Docker Desktop 29.8.2 (Linux VM, **not bare-metal Linux**), 10 vCPUs, ~7.7 GiB |
| Kernel | Linux 7.0.14-linuxkit, `aarch64` |
| Base image | `debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e` (multi-arch index; the arm64 manifest was used) |
| Distribution | Debian GNU/Linux 12 (bookworm), `dpkg --print-architecture` = `arm64` |
| Compiler | gcc (Debian 12.2.0-14+deb12u1) 12.2.0 |
| Installed packages | gcc 4:12.2.0-3, gcc-12 12.2.0-14+deb12u1, libc6-dev 2.36-9+deb12u14, make 4.3-4.1, python3 3.11.2-1+b1, binutils 2.40-2, libasan8 / libubsan1 12.2.0-14+deb12u1 |
| Python | 3.11.2 |
| Executable | `readelf -h ipcbench`: `ELF64`, `Machine: AArch64` |

On the Apple Silicon host the container uses the native arm64 image, so no
binary translation is involved. Both `uname -m` and the ELF header confirm
the architecture. It still runs inside Docker Desktop's virtual machine.

### Secondary: amd64 compatibility (pre-existing local image, emulated)

| Item | Value |
|---|---|
| Image | Pre-existing local Ubuntu 22.04 amd64 development image (the course image; not the RelayBench Dockerfile) |
| Execution | `--platform linux/amd64` on the arm64 host, i.e. under **x86-64 binary translation** |
| Distribution / compiler | Ubuntu 22.04.5 LTS, gcc 11.4.0, Python 3.10.12, Valgrind 3.18.1 |
| Executable | `ELF64`, `Machine: Advanced Micro Devices X86-64` |
| Method | Source mounted read-only, copied to `/tmp` inside the container, `--network none` |

The RelayBench Dockerfile itself was **not** built for `linux/amd64`. That
would have needed another network pull, which was not requested.

## 2. Build flags

| Build | Flags |
|---|---|
| Default (`make`) | `-O2 -std=c11 -Wall -Wextra -Wpedantic`, links `-pthread` (unchanged from the coursework) |
| Strict (`make strict`) | Default flags plus `-Werror`. Output goes to a separate file, which is then deleted. |
| Sanitizer (`make sanitize`) | `-O1 -g -std=c11 -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer` |
| Sanitizer runtime | `ASAN_OPTIONS=detect_leaks=1:exitcode=99`, `UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1:exitcode=99` |

## 3. Commands and results [NEW]

Commands for the primary environment:

```sh
docker build --platform linux/arm64 -t relaybench-dev .
docker run --rm --init relaybench-dev                     # runs: make test
docker run --rm --init relaybench-dev make sanitize
docker run --rm --init --platform linux/arm64 relaybench-dev:arm64 sh -c \
  'make clean && make CC=gcc && make CC=gcc strict && make CC=gcc test && make CC=gcc sanitize'
```

The last command was run with a separate image tag. It records each step's
exit status individually.

| Category | Command | Cases | arm64 exit | amd64 exit | Result |
|---|---|---|---|---|---|
| Docker image build | `docker build --platform linux/arm64 ...` | — | 0 | not run | No compiler warnings |
| Default build | `make` | — | 0 | 0 | No warnings |
| Strict warnings | `make strict` | — | 0 | 0 | Clean with `-Werror` |
| CRC reference | `make crc-test` | 2,917 | 0 | 0 | All match `zlib.crc32` |
| End-to-end | `python3 -B tests/test.py` | 4 configs × (525 timed + 63 warmup + 7 checks) + 1 minimal run + 12 failure cases | 0 | 0 | PASS |
| Short I/O + EINTR | `python3 -B tests/shortio.py` | pipe/crc and pipe/transfer (2 samples + 1 warmup per size) | 0 | 0 | PASS |
| ASan + UBSan | `make sanitize` | Same suite as end-to-end | 0 | 0 | No sanitizer reports |
| Valgrind memcheck | `valgrind --error-exitcode=98 --leak-check=full --trace-children=yes ./ipcbench S M 2 1 /tmp/v.csv` | 4 configs, parent and child | not available | 0 (each) | 0 errors. 0 bytes in use at exit in all 8 processes. |
| README Docker commands, run verbatim | build, `run`, `run make sanitize`, `run ./ipcbench shm crc 100 10 ...` | — | 0 (each) | — | PASS |

The end-to-end and sanitizer suites cover all 4 combinations:
- `pipe` and `shm` transports, each with `crc` and `transfer` modes.
- CSV schema and sample indexing.
- A minimal run (1 sample, 0 warmups).
- 12 failure cases:
  - 3 bad usage strings.
  - 6 invalid sample counts.
  - 1 invalid warmup count.
  - An output path in a missing directory.
  - Writing to `/dev/full`.

The short-I/O shim cuts header and reply reads to 1 byte at a time, limits
payload transfers to 4,093 bytes, and fails every 17th `read`/`write` with
`EINTR`.

## 4. Independent CRC-32 verification [NEW]

`tests/crc_reference.py` builds the **unchanged** `crc32.c` into a temporary
shared library and checks it against Python's `zlib.crc32`. Both use the same
conventions:
- The initial value is 0.
- Inversion happens internally (initial `0xFFFFFFFF` and final XOR).
- Chaining works by passing the previous result back in.

Seed `20261126` (override with `CRC_SEED`). Executed cases:

| Cases | Category |
|---|---|
| 1 | Canonical vector `123456789` → `0xCBF43926` |
| 1 | Library `crc32_selftest()` |
| 1 | Empty input → 0 |
| 6 | Empty chunk leaves the running CRC unchanged (6 starting values) |
| 256 | Every single-byte message |
| 520 | Every length 0–64 at every address alignment 0–7 (covers the 8-byte loop and the tail) |
| 120 | 2^k−1, 2^k, 2^k+1 for k = 0..20, plus 256 KiB ± 1, 512 KiB ± 1 and 1 MiB − 1 (60 distinct lengths), each at alignment 0 and 3 |
| 1,000 | Random payloads at random alignment, computed in one call. Lengths: 400 in [0, 64], 300 in [65, 4096], 250 in [4097, 65536], 50 in [65537, 1 MiB]. |
| 1,000 | The same payloads split at 1–8 random cut points (empty chunks allowed). C chaining must equal the one-call result and zlib chaining. |
| 3 | 1 MiB payloads (random, all zeros, all 0xFF) |
| 9 | Those 3 payloads fed in 256 KiB, 64 KiB and 4,093-byte chunks |
| **2,917** | **Total** |

No defect was found, and the CRC source was not modified.

## 5. Sanitizer validation and limitations [NEW]

- **Clean run:** the ASan+UBSan build passed the full end-to-end suite on
  both architectures. The harness fails a run if stderr contains an ASan,
  LSan or UBSan report. This check matters because the failure cases are
  expected to exit non-zero, so an exit status alone would hide a sanitizer
  report.
- **The sanitizer runtimes actually work in this container.** I compiled a
  small throwaway program with a deliberate leak and a deliberate signed
  overflow, using the same sanitizer flags. Both were reported (exit code 99),
  and the harness flagged both.
- **The short-I/O shim is run separately, not under sanitizers.** Running the
  shim together with the ASan build was tried, and the ASan runtime aborts
  with "ASan runtime does not come first in initial library list" (exit 99).
  Fault injection is therefore validated on the normal build only.
- **No leak check in the forked service.** The service exits with `_exit()`,
  so LeakSanitizer's exit-time leak check never runs there. ASan and UBSan
  errors in the service are still reported while it runs, and the client
  treats a non-zero service exit as a failure. Valgrind with
  `--trace-children=yes` does cover the child, on amd64 only.
- **Concurrency correctness is not established.** ASan and UBSan do not check
  process-shared mutex or condition-variable logic. ThreadSanitizer does not
  model synchronization across processes and was not used.
- **Bounded inputs:** sanitizer runs use 25 samples and 3 warmups per size,
  and every invocation has a 90-second limit.

## 6. Test-harness protection [NEW]

`tests/bounded.py` handles every `ipcbench` invocation the same way:
- It starts the invocation in a new session, so the invocation gets its own
  process group.
- Output goes to temporary files, not pipes.
- It waits up to 90 seconds.
- On timeout it sends SIGKILL to the whole group.
- After the client exits, it fails the test if any non-zombie process is
  still in the group.

Negative controls (arm64):

| Control | Expected | Observed |
|---|---|---|
| `sh -c 'sleep 100 & sleep 100'` with a 2-second limit | Timeout, group killed | Detected after 2.0 s. No processes left. |
| `sh -c 'sleep 30 & exit 0'` | Leftover process detected | Detected immediately |
| Throwaway program with a deliberate leak | LSan report detected | Detected |
| Throwaway program with a deliberate signed overflow | UBSan report detected | Detected |
| `ipcbench shm crc` with the client killed by SIGKILL after 2 s | Orphaned service blocked forever | Detected: the service was still alive |
| `ipcbench pipe crc` with the client killed by SIGKILL after 2 s | Service exits on EOF | No leftover. Passed. |

The first version of the harness read output through pipes. Its leftover
check never fired, because the orphan held the inherited pipes open and the
harness kept waiting for it. The second control above exposed this, and it
was fixed before the final runs.

## 7. Historical validation [HIST]

These results come from the original coursework records. They were not
re-executed against this repository unless the same check appears in
section 3.

- A full benchmark of 840,000 timed round trips, with every reply verified,
  run under x86-64 translation.
- The coursework documentation describes ASan/UBSan runs, but no output from
  them was retained.

## 8. Source-inspection findings carried forward [SRC]

- **Unequal transfer modes.** In `transfer` mode the pipe service reads every
  payload byte into a private buffer, while the shared-memory service never
  touches the payload.
- **Shared-memory peer death blocks forever.** If either side dies, the other
  can block indefinitely. A service that exits while holding the mutex causes
  the same hang. The parent-SIGKILL case is now reproduced (section 6).
- **No overlap in the shared slot.** The single 256 KiB slot is held under the
  mutex while the client copies into it and while the service computes the
  CRC, so the two never overlap.
- **The CRC check depends on the code under test.** `ipcbench` computes the
  expected CRC values with the same code. The new reference test (section 4)
  addresses this.

## 9. Deferred tests [DEFERRED]

- Peer-death behavior for both transports, after lifecycle hardening (M4).
- Shared-memory stress testing with random interleaving and delays, at slot
  boundaries for several slot sizes (M2).
- Unix socket transport tests, including the short-I/O shim (M3).
- A negative test that a corrupted reply is detected.
- A `linux/amd64` build of the RelayBench Dockerfile, and CI.
- Repeated benchmark runs and statistical analysis (M5/M6).
