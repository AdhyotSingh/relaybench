# Provenance

## Origin

RelayBench began as Project 4 of CS 537 (Operating Systems) at the University
of Wisconsin–Madison, Fall 2026. The coursework implementation consisted of
`ipcbench.c`, a Makefile, end-to-end and fault-injection tests, a report
generator, and benchmark data. It was committed to the course-provided
Git repository in October 2026.

This repository is a separate, standalone continuation. It was started in
November 2026 from a selective copy of that coursework. It does not contain
the course repository's Git history.

## What came from where

| Component | Origin | Status |
|---|---|---|
| `src/crc32.c`, `include/crc32.h` | **Provided by the course staff** as starter code | Included unchanged; moved from the repository root into `src/` and `include/` (contents byte-identical, see below) |
| `src/*.c`, `include/{benchmark,transport,workload,io,proc}.h` | Modular refactor of the coursework `ipcbench.c`, plus new code | See below |
| `Makefile` | Coursework implementation | Modified for the standalone build and the transport refactor |
| `tests/shortio.c` | Coursework implementation | Unchanged |
| `tests/test.py`, `tests/faults.py` (formerly `tests/shortio.py`) | Coursework implementation | Modified for the bounded test harness, then largely rewritten with the transport refactor |
| `tests/protocol_test.c`, `tests/copy_evidence.py`, `tests/stale_mutation.py` | Written for RelayBench | New, added with the receiver workloads |
| `tests/bounded.py`, `tests/crc_reference.py`, `tests/selftest.py`, `Dockerfile`, `.dockerignore`, `.gitignore`, `README.md`, `docs/validation.md`, this file | Written for RelayBench | New, added with the standalone build (`selftest.py` with the receiver workloads); `crc_reference.py` path updated in the transport refactor |

**Standalone build and validation infrastructure (changes to coursework
files, published in commit `7517fec`):**
- **Makefile:** removed the `measure` and `report` targets, which depended on
  the excluded report generator and historical data layout. Added the
  `strict`, `crc-test`, `ipcbench-asan` and `sanitize` targets. The default
  build is unchanged.
- **`tests/test.py` and `tests/shortio.py`:** every invocation now runs
  through the bounded process-group harness in `tests/bounded.py`, and
  `test.py` can test a different binary via the `IPCBENCH` variable. The test
  cases themselves are unchanged.

These changes did not affect benchmark behavior.

**Transport architecture and receiver workloads (published in commit
`0fdf06b`):**
- The single coursework source file `ipcbench.c` was split into modules for
  the CLI, benchmark timing and verification, the transport lifecycle,
  stream transports, shared memory, receiver workloads, exact-length I/O and
  process lifecycle. The coursework logic was carried over where it was
  already correct:
  - exact-length I/O with `EINTR` and short-transfer handling
  - the per-read pipe service loop
  - the shared-memory mutex/condition-variable protocol
  - the timing loop
  - `SIGPIPE` handling and service cleanup on fatal client errors
- New:
  - a runtime-configurable shared-memory slot
  - the Unix domain socket transport
  - the `copy` workload, its separate verification path and seeded payloads
  - the `handoff` naming (with the `transfer` alias kept)
  - the CLI options
  - the CSV schema change
  - test-only fault hooks
  - the expanded tests and the harness self-tests
- The payload source changed from `/dev/urandom` to a seeded deterministic
  generator.

**Process lifecycle and peer-failure handling (published in commit
`d556b20`):**
- a client supervisor thread that is the sole reaper of the service
- `PR_SET_PDEATHSIG` with the fork-race check
- robust shared-memory mutex handling
- all-or-nothing CSV output
- test-only fault sites (`src/fault.c`, `include/fault.h`)
- the deterministic peer-failure suite (`tests/peer_failure.py`) and the output-integrity tests (`tests/output_test.py`)
- an extended test harness (grace period and orphan reaping)

**Reproducible experiment infrastructure (published in commit
`086f01c`):**
- CPU affinity options (`--client-cpu`, `--service-cpu`) with read-back
  verification
- the experiment runner (`tools/run_benchmarks.py`,
  `tools/campaign_docker.sh`) and its tests (`tests/runner_test.py`,
  `tests/fake_ipcbench.py`)
- experiment configurations (`benchmarks/configs/`)
- `docs/methodology.md`

The raw measurements are not in Git. They were later published as an asset
of the v1.0.0 release.

**Controlled-placement experiments and analysis (published in commit
`a5f893b`):**
- the analysis tool (`tools/analyze.py`) and its tests
  (`tests/analysis_test.py`)
- the controlled-placement configurations (`exp-a2`, `exp-b2`, `exp-b3`,
  `exp-tail2`)
- the generated results (`docs/results/`, `docs/figures/`)
- the curated data package (`benchmarks/published/`)
- `docs/architecture.md`, `docs/results.md` and the rewritten README

No C source changed in this work.

New files are written for RelayBench. `proc.c`, `transport.c`,
`transport_shm.c`, `transport_fd.c`, `workload.c`, `benchmark.c` and
`main.c` were modified.

### Course-provided CRC-32 implementation

`crc32.c` and `crc32.h` were supplied by the CS 537 course staff as part of
the project starter files. The header comment in `crc32.c` describes the file
as provided to students for use as-is. Neither file contains a copyright
notice or license. The project owner does not claim ownership of these files.

They are kept byte-for-byte unchanged, to preserve the existing checksum
implementation, its incremental API and the CRC workload's performance
characteristics:

```
2bdb6d714ab114a2b8140a2b13484abfc6a296eabf25f231b6c3be245726f89d  src/crc32.c
eb4f83f7a97a13b48e2e78747f1238363db0a2aae1cd1e2dd3b62f061ce771fc  include/crc32.h
```

`tests/crc_reference.py` checks their output against Python's `zlib.crc32`,
an independent implementation.

## Publication permission

The project owner has stated that permission was obtained to publish this
coursework-derived project and its existing components, including the
course-provided files. This repository does not include a written
authorization and does not identify who granted it.

Permission to publish is not an open-source license. In particular, it does
not give anyone else permission to copy, modify or redistribute the
course-provided CRC-32 files.

## Development Tools

AI-assisted development tools were used as part of the development process.

## Excluded material

The following are deliberately left out of this repository. Where they exist,
they remain only in the original coursework repository.

- The course repository's Git history and remotes.
- Assignment instructions, grading rubric and course-provided images.
- Coursework-specific documentation: the course README, the requirements
  audit, and code-review preparation notes.
- The coursework report generator and generated report. These contain
  course-specific text. RelayBench uses its own analysis tool
  (`tools/analyze.py`) instead.
- Historical benchmark data and validation logs. They were measured under
  x86-64 binary translation, and they are not republished.
- Compiled binaries.

## License

This project has no open-source license. The project owner reserves all
rights in their own contributions. The course-provided CRC-32 files are not
the project owner's property and stay subject to the terms of their original
provider. Being able to view this repository does not grant permission to
copy, modify or redistribute any part of it.
