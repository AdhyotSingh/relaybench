"""Output-integrity regression tests (fault build, regular-file outputs).

  - A successful run replaces an existing OUTPUT; a failed run never does.
  - A failed run leaves no OUTPUT.partial.PID behind when the client survives.
  - A real rename() failure is reported (exit 1) and the partial file removed.
  - A client killed by SIGKILL may leave OUTPUT.partial.PID, which is named
    differently from any completed result; OUTPUT itself is untouched.
  - Documented limitations: a directory as OUTPUT fails; a symlink is
    written through in place (no atomic publication).
  - Shutdown deadline: a live service that stalls on receiving the shutdown
    request (shm: holding the mutex) is killed at the 5 s shutdown deadline.
"""
import os
import re
import signal
import tempfile
import time

import bounded

FAULT = os.environ.get('IPCBENCH_FAULT', './ipcbench-fault')
counts = {}
SENTINEL = 'previous,valid,result\n'


def case(c):
    counts[c] = counts.get(c, 0) + 1


def run(args, fault=None, timeout=60):
    env = dict(os.environ)
    env.pop('RELAYBENCH_FAULT', None)
    if fault:
        env['RELAYBENCH_FAULT'] = fault
    return bounded.run([FAULT] + [str(a) for a in args], env=env, timeout=timeout,
                       grace=2.0)


with tempfile.TemporaryDirectory() as tmp:
    out = os.path.join(tmp, 'out.csv')
    for t in ('pipe', 'shm', 'socket'):
        # Success replaces an existing file.
        with open(out, 'w') as f:
            f.write(SENTINEL)
        p = run([t, 'crc', 2, 0, out])
        assert p.returncode == 0, p.stderr
        assert open(out).readline().startswith('transport,'), 'not replaced'
        assert os.listdir(tmp) == ['out.csv'], os.listdir(tmp)
        case('successful run replaces existing OUTPUT')
        # Service failure: existing file untouched, no partial left.
        with open(out, 'w') as f:
            f.write(SENTINEL)
        p = run([t, 'copy', 2, 0, out], 'svc-begin:20')
        assert p.returncode == 1, p.stderr
        assert open(out).read() == SENTINEL, 'failed run replaced OUTPUT'
        assert os.listdir(tmp) == ['out.csv'], os.listdir(tmp)
        case('failed run keeps existing OUTPUT, removes partial')
        # Client SIGKILL: OUTPUT untouched; a .partial.PID file may remain.
        p = run([t, 'handoff', 2, 0, out], 'svc-kill-parent:20')
        assert p.returncode == -signal.SIGKILL, p.stderr
        assert open(out).read() == SENTINEL
        extra = [n for n in os.listdir(tmp) if n != 'out.csv']
        assert all(re.fullmatch(r'out\.csv\.partial\.\d+', n) for n in extra), extra
        for n in extra:
            os.unlink(os.path.join(tmp, n))
        bounded.reap_orphans()
        case('client SIGKILL: OUTPUT untouched, leftover is *.partial.PID')
        os.unlink(out)
    # Real rename() failure.
    p = run(['pipe', 'crc', 1, 0, out], 'rename-fail:1')
    assert p.returncode == 1 and 'CSV rename' in p.stderr, p.stderr
    assert sorted(os.listdir(tmp)) == ['out.csv'] and os.path.isdir(out), os.listdir(tmp)
    assert os.listdir(out) == ['blocker']
    os.unlink(os.path.join(out, 'blocker'))
    os.rmdir(out)
    case('rename failure -> exit 1, partial removed')
    # Directory as OUTPUT.
    os.mkdir(out)
    p = run(['shm', 'crc', 1, 0, out])
    assert p.returncode == 1, p.stderr
    os.rmdir(out)
    case('directory OUTPUT rejected')
    # Symlink: written through in place (documented limitation).
    target = os.path.join(tmp, 'target.csv')
    os.symlink(target, out)
    p = run(['socket', 'crc', 1, 0, out])
    assert p.returncode == 0 and os.path.islink(out), p.stderr
    assert open(target).readline().startswith('transport,')
    os.unlink(out)
    os.unlink(target)
    case('symlink OUTPUT written in place (documented)')

    # Shutdown deadline against a live service that stalls on receiving the
    # shutdown request (shm: holding the mutex).
    for t in ('shm', 'pipe', 'socket'):
        start = time.monotonic()
        p = run(['--sizes', '1', t, 'crc', 1, 0, out], 'svc-stall-shutdown:1', timeout=30)
        took = time.monotonic() - start
        assert p.returncode == 1, p.stderr
        assert 'FAULT-INJECTED site=svc-stall-shutdown' in p.stderr, p.stderr
        assert 'did not exit by the shutdown deadline' in p.stderr, p.stderr
        assert 4.5 < took < 12, took
        assert not os.path.exists(out) and os.listdir(tmp) == [], os.listdir(tmp)
        case(f'stalled live service killed at shutdown deadline ({t}: {took:.2f} s)')

for c, n in counts.items():
    print(f'  {n:4d}  {c}')
print(f'PASS output integrity and shutdown deadline: {sum(counts.values())} cases')
