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
| `src/crc32.c`, `include/crc32.h` | **Provided by the course staff** as starter code | Included unchanged; moved from the repository root into `src/` and `include/` in M2 (contents byte-identical, see below) |
| `src/*.c`, `include/{benchmark,transport,workload,io,proc}.h` | M2–M3 refactor of the coursework `ipcbench.c`, plus new code | See below |
| `Makefile` | Coursework implementation | Modified in M1 and M2–M3 |
| `tests/shortio.c` | Coursework implementation | Unchanged |
| `tests/test.py`, `tests/faults.py` (formerly `tests/shortio.py`) | Coursework implementation | Modified in M1, largely rewritten in M2–M3 |
| `tests/protocol_test.c`, `tests/copy_evidence.py`, `tests/stale_mutation.py` | Written for RelayBench | New in M3 pre-publication review |
| `tests/bounded.py`, `tests/crc_reference.py`, `tests/selftest.py`, `Dockerfile`, `.dockerignore`, `.gitignore`, `README.md`, `docs/validation.md`, this file | Written for RelayBench | New in M1 (`selftest.py` in M3); `crc_reference.py` path updated in M2 |

**M1 changes to coursework files:**
- **Makefile:** removed the `measure` and `report` targets, which depended on
  the excluded report generator and historical data layout. Added the
  `strict`, `crc-test`, `ipcbench-asan` and `sanitize` targets. The default
  build is unchanged.
- **`tests/test.py` and `tests/shortio.py`:** every invocation now runs
  through the bounded process-group harness in `tests/bounded.py`, and
  `test.py` can test a different binary via the `IPCBENCH` variable. The test
  cases themselves are unchanged.

No benchmark behavior was changed in M1.

**M2–M3 changes (published in commit `0fdf06b`):**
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
- New in M2–M3:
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

**M4 changes:** fail-stop peer-failure handling:
- a client supervisor thread that is the sole reaper of the service
- `PR_SET_PDEATHSIG` with the fork-race check
- robust shared-memory mutex handling
- all-or-nothing CSV output
- test-only fault sites (`src/fault.c`, `include/fault.h`)
- the deterministic peer-failure suite (`tests/peer_failure.py`) and the output-integrity tests (`tests/output_test.py`)
- an extended test harness (grace period and orphan reaping)

**M5 changes (published in commit `086f01c`):**
- CPU affinity options (`--client-cpu`, `--service-cpu`) with read-back
  verification
- the experiment runner (`tools/run_benchmarks.py`,
  `tools/campaign_docker.sh`) and its tests (`tests/runner_test.py`,
  `tests/fake_ipcbench.py`)
- experiment configurations (`benchmarks/configs/`)
- `docs/methodology.md`

Measurements stay local and are not published in M5.

**M6 changes (published in commit `a5f893b`):**
- the analysis tool (`tools/analyze.py`) and its tests
  (`tests/analysis_test.py`)
- the controlled-placement configurations (`exp-a2`, `exp-b2`, `exp-b3`,
  `exp-tail2`)
- the generated results (`docs/results/`, `docs/figures/`)
- the curated data package (`benchmarks/published/`)
- `docs/architecture.md`, `docs/results.md` and the rewritten README

No C source changed in M6.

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

## Use of AI tools

- **Codex (OpenAI):** the report produced for the original coursework
  submission states that the implementation and measurements were prepared
  with Codex assistance. No more detailed record of how the work was divided
  is available.
- **Claude Code (Anthropic):** used during the standalone continuation.
  - Wrote a read-only engineering audit of the coursework (M0).
  - In M1, created this repository from the selected files.
  - Wrote the bounded test harness, the CRC reference test, the Makefile
    targets, the Dockerfile and the documentation.
  - Ran the validation recorded in `docs/validation.md`.
  - In M2–M3, wrote the modular refactor, the Unix socket transport, the
    configurable shared-memory slot, the receiver workloads, the CLI
    extensions, the fault hooks, the new and rewritten tests, and the
    documentation updates. It also ran the M2–M3 validation.
  - In M4, wrote the failure-handling changes, the fault sites, the
    peer-failure tests and the documentation updates, and ran the M4
    validation.
  - In M5, wrote the affinity support, the experiment runner and its tests,
    the configurations and the methodology document, and ran the pilot and
    the experiment campaigns.
  - In M6, wrote the analysis tool, its tests, the figures and the
    documentation, and ran the controlled-placement campaigns and the
    analysis. The interpretations in `docs/results.md` were drafted by
    Claude Code and revised after review by the milestone reviewer.
  - In M7, fixed the runner's per-run binary check and two test-harness
    assumptions that GitHub-hosted runners exposed. Added the CI workflow,
    ran the clean-room reproduction and the repository audit, and prepared
    the v1.0.0 release.

**Review and release process.** Each milestone followed the same steps:
1. ChatGPT specified the milestone.
2. Claude Code implemented and validated it, and reported the results
   with evidence.
3. ChatGPT reviewed the report.
4. The project owner authorized each commit and publication.

The project owner did not manually author, or independently re-verify,
every generated line of code, test or documentation. The validation record
(`docs/validation.md`), CI runs and reproducible analysis are the evidence
offered for correctness.
- **ChatGPT (OpenAI):** technical advisor and milestone reviewer. It wrote
  the milestone requirements and reviewed the audit results.

The project owner directs the work, reviews each milestone, and authorizes
commits and publication. Commits in this repository carry the project owner's
identity, without AI co-author trailers. This file is the record of AI
involvement.

## Excluded material

The following are deliberately left out of this repository. Where they exist,
they remain only in the original coursework repository.

- The course repository's Git history and remotes.
- Assignment instructions, grading rubric and course-provided images.
- Coursework-specific documentation: the course README, the requirements
  audit, and code-review preparation notes.
- The coursework report generator and generated report. These contain
  course-specific text, and the generator will be rebuilt in a later
  milestone.
- Historical benchmark data and validation logs. They were measured under
  x86-64 binary translation, and they are not republished.
- Compiled binaries.

## License

This project has no open-source license. The project owner reserves all
rights in their own contributions. The course-provided CRC-32 files are not
the project owner's property and stay subject to the terms of their original
provider. Being able to view this repository does not grant permission to
copy, modify or redistribute any part of it.
