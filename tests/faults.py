"""Fault-injection tests.

1. LD_PRELOAD shim (tests/shortio.c): forces short reads/writes, 1-byte
   fragments of every 4-byte protocol header/reply, and EINTR on every 17th
   call, on the pipe and Unix-socket transports, for every workload. Skipped
   when NO_PRELOAD=1 (the sanitizer run): the shim is not combined with the
   sanitizer runtime, which expects to be first in the initial library list.

2. Test-only fault hooks (`ipcbench-fault`, built with -DRELAYBENCH_FAULTS):
   corrupted replies, corrupted private copies, and abrupt service exit on
   the stream transports. The client must reject each one, exit nonzero, and
   leave no process behind. Peer death on every transport, including shm, is
   covered by tests/peer_failure.py.
"""
import os
from pathlib import Path
import subprocess
import tempfile

import bounded

BINARY = os.environ.get('IPCBENCH', './ipcbench')
FAULT_BINARY = os.environ.get('IPCBENCH_FAULT', './ipcbench-fault')
NO_PRELOAD = os.environ.get('NO_PRELOAD') == '1'
TRANSPORTS = ('pipe', 'shm', 'socket')
WORKLOADS = ('handoff', 'copy', 'crc')
counts = {}


def case(category):
    counts[category] = counts.get(category, 0) + 1


def run(binary, args, env_extra=None):
    env = dict(os.environ, **(env_extra or {}))
    return bounded.run([binary] + [str(a) for a in args], env=env)


with tempfile.TemporaryDirectory() as tmp:
    out = str(Path(tmp) / 'out.csv')

    if not NO_PRELOAD:
        shim = str(Path(tmp) / 'shortio.so')
        subprocess.run(['cc', '-shared', '-fPIC', '-Wall', '-Wextra', '-o', shim,
                        'tests/shortio.c', '-ldl'], check=True, timeout=60)
        for t in ('pipe', 'socket'):
            for w in WORKLOADS:
                for extra in ([], ['--sizes', '1,2,3,4,5,4093,4094,65537,1000003']):
                    p = run(BINARY, extra + [t, w, 2, 1, out], {'LD_PRELOAD': shim})
                    assert p.returncode == 0, (t, w, extra, p.returncode, p.stderr)
                    assert 'service exited cleanly' in p.stderr
                    case('LD_PRELOAD short I/O + fragmented headers + EINTR')
    else:
        print('SKIP LD_PRELOAD shim cases (NO_PRELOAD=1)')

    # The hooks are inert unless RELAYBENCH_FAULT is set ...
    for t in TRANSPORTS:
        p = run(FAULT_BINARY, [t, 'copy', 2, 1, out])
        assert p.returncode == 0, (t, p.stderr)
        case('fault build without a fault: passes')
    # ... and the benchmark binary has no hooks at all.
    for t in TRANSPORTS:
        p = run(BINARY, [t, 'crc', 2, 1, out], {'RELAYBENCH_FAULT': 'reply:3'})
        assert p.returncode == 0, (t, p.stderr)
        case('benchmark binary ignores RELAYBENCH_FAULT')

    # Corrupted replies: in the canonical vector (message 1), the pre-flight
    # (message 5) and the warmup/timed sweep (message 30).
    for t in TRANSPORTS:
        for w in WORKLOADS:
            for n in (1, 5, 30):
                p = run(FAULT_BINARY, [t, w, 5, 1, out], {'RELAYBENCH_FAULT': f'reply:{n}'})
                assert p.returncode == 1, (t, w, n, p.returncode, p.stderr)
                assert 'mismatch' in p.stderr, p.stderr
                case('corrupted reply rejected (9 combinations x 3 phases)')

    # Corrupted private copy: caught by the copy-verification path.
    for t in TRANSPORTS:
        for n in (2, 6):
            p = run(FAULT_BINARY, [t, 'copy', 2, 1, out], {'RELAYBENCH_FAULT': f'copy:{n}'})
            assert p.returncode == 1, (t, n, p.returncode, p.stderr)
            assert 'copy verification failed' in p.stderr, p.stderr
            case('corrupted private copy detected')

    # Abrupt service exit on stream transports: EOF/EPIPE, clean failure.
    for t in ('pipe', 'socket'):
        for w in WORKLOADS:
            for n in (1, 4, 30):
                p = run(FAULT_BINARY, [t, w, 5, 1, out], {'RELAYBENCH_FAULT': f'exit:{n}'})
                assert p.returncode == 1, (t, w, n, p.returncode, p.stderr)
                # Either the client's stream I/O or its supervisor notices first.
                assert ('Broken pipe' in p.stderr or 'Connection reset' in p.stderr
                        or 'exited with status 3 unexpectedly' in p.stderr), p.stderr
                case('service exit -> client fails with EOF/EPIPE, no leftovers')

total = sum(counts.values())
print(f'faults.py binary={BINARY} fault_binary={FAULT_BINARY}')
for category, n in counts.items():
    print(f'  {n:4d}  {category}')
print(f'PASS all fault-injection checks: {total} cases')
