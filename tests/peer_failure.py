"""Deterministic peer-failure tests (M4) against the `ipcbench-fault` build.

Each scenario arms one fault site (see src/fault.c). The site writes a
FAULT-INJECTED marker, then kills its own process with SIGKILL or kills the
peer, at a precise protocol state. Sites are reached by protocol position,
never by sleeping. For every scenario the test confirms:
  - the marker is present (the fault really happened)
  - the survivor ends within the bound, with the expected status and
    diagnostic
  - no live process remains in the run's process group
  - no OUTPUT file was produced
The harness is a child subreaper, so a service orphaned by a SIGKILLed
client is reparented here. That lets the test reap it and check how it died:
SIGKILL from PR_SET_PDEATHSIG, or its own fail-stop exit.

Layer-isolation cases switch one protection off (test-only knobs), which
shows that the layer behind it works and that each layer is needed.
"""
import os
import re
import shutil
import signal
import tempfile
import time

import bounded

BINARY = os.environ.get('IPCBENCH_FAULT', './ipcbench-fault')
BOUND_S = 2.0          # asserted detection/cleanup bound (not a hard deadline)
SHM = ['--slot-size', '4096']
rows = []


def markers(stderr, name):
    return [int(t) for t in re.findall(rf'{name}.*?t_ns=(\d+)', stderr)]


def run(transport, workload, fault, opts=(), env_extra=None, samples=5,
        timeout=30, grace=BOUND_S):
    tmp = tempfile.mkdtemp()
    out = os.path.join(tmp, 'out.csv')
    env = dict(os.environ, RELAYBENCH_FAULT=fault, **(env_extra or {}))
    argv = [BINARY, *opts, transport, workload, str(samples), '1', out]
    drain_children(timeout=2.0)          # stragglers from earlier runs (already dead)
    try:
        p = bounded.run(argv, timeout=timeout, env=env, grace=grace)
        # A killed service becomes our zombie only after reparenting; wait
        # briefly for it instead of sampling once.
        p.orphans = bounded.reap_orphans()
        deadline = time.monotonic() + BOUND_S
        while (p.returncode == -signal.SIGKILL and not p.orphans
               and time.monotonic() < deadline):
            time.sleep(0.005)
            p.orphans += bounded.reap_orphans()
        assert not os.path.exists(out), f'{fault}: OUTPUT exists after a failed run'
        # A SIGKILLed client cannot remove its OUTPUT.partial.PID file.
        p.leftover_files = sorted(os.listdir(tmp))
        assert markers(p.stderr, 'FAULT-INJECTED'), f'{fault}: fault did not fire\n{p.stderr}'
        return p
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def drain_children(timeout=5.0):
    """Reap everything reparented to us after the harness killed a group."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            time.sleep(0.01)
    raise AssertionError('descendants still running after the harness killed them')


def describe_status(status):
    if os.WIFSIGNALED(status):
        return f'signal {os.WTERMSIG(status)}'
    return f'exit {os.WEXITSTATUS(status)}'


def service_dies(name, transport, workload, fault, opts=(), allow=()):
    """The service fails; the client must abort itself within the bound."""
    p = run(transport, workload, fault, opts)
    assert p.returncode == 1, (name, p.returncode, p.stderr)
    watchdog = markers(p.stderr, 'WATCHDOG-DETECTED')
    accepted = ('unexpectedly',) + tuple(allow)
    hit = [a for a in accepted if a in p.stderr]
    assert hit, (name, p.stderr)
    assert not p.leftover_files, (name, p.leftover_files)
    injected = markers(p.stderr, 'FAULT-INJECTED')[0]
    if watchdog:
        how = 'supervisor (waitid)'
    elif 'EOWNERDEAD' in p.stderr:
        how = 'robust mutex (EOWNERDEAD)'
    else:
        how = 'stream EOF/EPIPE'
    latency = (p.exited_mono_ns - injected) / 1e6      # injection -> client gone
    assert 0 <= latency < BOUND_S * 1000, (name, latency)
    rows.append((CATEGORY, name, transport, workload, fault, 'client exit 1; detected by ' + how,
                 f'{latency:.2f} ms', 'none left'))


def client_dies(name, transport, workload, fault, opts=(), expect_service=None,
                env_extra=None, diag=None):
    """The client is SIGKILLed; the service must not survive it."""
    p = run(transport, workload, fault, opts, env_extra)
    assert p.returncode == -signal.SIGKILL, (name, p.returncode, p.stderr)
    assert p.group_empty_s < BOUND_S, (name, p.group_empty_s)
    assert p.orphans, (name, 'service orphan was not reaped')
    statuses = [describe_status(st) for _, st in p.orphans]
    status = statuses[0]
    if expect_service:
        assert all(x in expect_service for x in statuses), (name, statuses, p.stderr)
    if diag and status == 'exit 1':
        assert diag in p.stderr, (name, p.stderr)
    injected = markers(p.stderr, 'FAULT-INJECTED')[0]
    latency = (p.group_empty_mono_ns - injected) / 1e6  # injection -> service gone
    assert 0 <= latency < BOUND_S * 1000, (name, latency)
    rows.append((CATEGORY, name, transport, workload, fault, f'client SIGKILL; service {status}',
                 f'{latency:.2f} ms', 'orphan reaped by harness'))


def expect_harness_rejects(name, needle, *args, **kwargs):
    try:
        run(*args, **kwargs)
    except AssertionError as e:
        assert needle in str(e), (name, str(e))
        drain_children()
        rows.append(('negative-control', name, args[0], args[1], args[2], f'harness: {needle}',
                     'n/a (no detection by design)', 'group killed by harness'))
        return
    raise AssertionError(f'{name}: expected the harness to report "{needle}"')


bounded.become_subreaper()
CATEGORY = 'handled'      # default protections; peer failure handled
PDEATH = ('signal 9',)

# Positive controls: the fault build with no fault armed (and with the
# layer-isolation knobs set but nothing injected) succeeds.
for t in ('pipe', 'shm', 'socket'):
    for w in ('handoff', 'copy', 'crc'):
        for extra in ({}, {'RELAYBENCH_FAULT_WATCHDOG': 'passive',
                           'RELAYBENCH_FAULT_PDEATHSIG': 'off'}):
            with tempfile.TemporaryDirectory() as tmp:
                out = os.path.join(tmp, 'o.csv')
                env = dict(os.environ, **extra)
                env.pop('RELAYBENCH_FAULT', None)
                p = bounded.run([BINARY, t, w, '3', '1', out], env=env, timeout=30)
                assert p.returncode == 0 and os.path.exists(out), (t, w, p.stderr)
                assert 'unexpectedly' not in p.stderr and 'FAULT' not in p.stderr
                assert os.listdir(tmp) == ['o.csv']
positive = 18

# Shared-memory service failures (slot 4096: message 5 = 2 chunks, 7 = 3).
service_dies('shm svc before first message', 'shm', 'handoff', 'svc-start:1', SHM)
service_dies('shm svc dies holding mutex', 'shm', 'copy', 'svc-begin:3', SHM, ('EOWNERDEAD',))
service_dies('shm svc dies mid multi-chunk', 'shm', 'crc', 'svc-chunk:7', SHM, ('EOWNERDEAD',))
service_dies('shm svc dies before reply', 'shm', 'handoff', 'svc-reply:5', SHM, ('EOWNERDEAD',))
service_dies('shm svc dies while idle (cond_wait)', 'shm', 'copy', 'cli-kill-service:4', SHM)
service_dies('shm svc dies in timed sweep', 'shm', 'crc', 'svc-begin:40', SHM, ('EOWNERDEAD',))
service_dies('shm svc orderly exit 3', 'shm', 'handoff', 'exit:3', SHM)
# Shared-memory client failures.
client_dies('shm client dies before service starts', 'shm', 'handoff', 'cli-start:1',
            SHM, PDEATH + ('exit 1',))
# Forced race: the service registers PR_SET_PDEATHSIG only after it sees EOF
# on a pipe held by the client. The kernel closes the dying client's files
# before it reparents the service and sends parent-death signals, so the
# service ends either via the getppid() check (exit 1, with the diagnostic)
# or via SIGKILL from PDEATHSIG. Both leave no surviving service.
RACE = ('exit 1', 'signal 9')
client_dies('shm fork/PDEATHSIG race (forced)', 'shm', 'copy', 'cli-race:1', SHM,
            RACE, diag='client exited before supervision began')
client_dies('shm client dies holding mutex', 'shm', 'crc', 'cli-locked:3', SHM, PDEATH)
client_dies('shm client dies mid multi-chunk', 'shm', 'handoff', 'cli-chunk:5', SHM, PDEATH)
client_dies('shm client dies awaiting reply', 'shm', 'copy', 'svc-kill-parent:4', SHM, PDEATH)
# Stream transports: service failures.
STREAM = ('Broken pipe', 'Connection reset')
for t, w1, w2, w3 in (('pipe', 'crc', 'copy', 'handoff'), ('socket', 'handoff', 'crc', 'copy')):
    service_dies(f'{t} svc dies mid header', t, w1, 'svc-header:3', (), STREAM)
    # Message 13 is 524289 B: larger than the 256 KiB scratch read limit and
    # than any pipe/socket buffer here, so its first read is always partial.
    service_dies(f'{t} svc dies mid payload', t, w2, 'svc-chunk:13', (), STREAM)
    service_dies(f'{t} svc dies before reply', t, w3, 'svc-reply:4', (), STREAM)
    service_dies(f'{t} svc before first message', t, w1, 'svc-start:1', (), STREAM)
    service_dies(f'{t} svc dies while idle', t, w2, 'cli-kill-service:4', (), STREAM)
# Stream transports: parent (client) termination.
for t, w1, w2 in (('pipe', 'crc', 'copy'), ('socket', 'handoff', 'crc')):
    client_dies(f'{t} client dies mid payload', t, w1, 'cli-chunk:5', (), PDEATH + ('exit 1',))
    client_dies(f'{t} client dies awaiting reply', t, w2, 'svc-kill-parent:4', (),
                PDEATH + ('exit 1',))
    client_dies(f'{t} fork/PDEATHSIG race (forced)', t, w2, 'cli-race:1', (), RACE,
                diag='client exited before supervision began')

# Layer isolation.
CATEGORY = 'layer-isolation'
# (a) Watchdog passive: the robust mutex alone must catch a service that dies
#     holding the mutex right after waking the client.
p = run('shm', 'copy', 'svc-chunk-signaled:7', SHM, {'RELAYBENCH_FAULT_WATCHDOG': 'passive'})
assert p.returncode == 1 and 'EOWNERDEAD' in p.stderr, p.stderr
assert 'unexpectedly' not in p.stderr, p.stderr
latency = (p.exited_mono_ns - markers(p.stderr, 'FAULT-INJECTED')[0]) / 1e6
assert 0 <= latency < BOUND_S * 1000, latency
rows.append(('layer-isolation', 'robust mutex, client side (watchdog passive)', 'shm', 'copy',
             'svc-chunk-signaled:7', 'client exit 1; EOWNERDEAD from pthread_cond_wait',
             f'{latency:.2f} ms', 'none left'))
# (b) PDEATHSIG off: the robust mutex alone must stop the service when the
#     client dies holding the mutex right after waking the service.
client_dies('robust mutex, service side (PDEATHSIG off)', 'shm', 'crc',
            'cli-header-signaled:3', SHM, ('exit 1',),
            {'RELAYBENCH_FAULT_PDEATHSIG': 'off'}, diag='EOWNERDEAD')
# (c) Negative control: with the watchdog passive, a service that dies
#     holding the mutex while the client sleeps in pthread_cond_wait is never
#     detected. The client hangs until the harness timeout, which shows the
#     watchdog (not the condition variable) provides the bound.
expect_harness_rejects('negative control: no watchdog -> hang', 'timed out',
                       'shm', 'handoff', 'svc-begin:3', SHM,
                       {'RELAYBENCH_FAULT_WATCHDOG': 'passive'}, timeout=3)
# (d) Negative control: with PDEATHSIG off, a client that dies holding the
#     mutex while the service sleeps in pthread_cond_wait leaves an orphan.
expect_harness_rejects('negative control: no PDEATHSIG -> orphan', 'outlived',
                       'shm', 'crc', 'cli-locked:3', SHM,
                       {'RELAYBENCH_FAULT_PDEATHSIG': 'off'}, grace=1.0)

print(f'peer_failure.py binary={BINARY} bound={BOUND_S}s')
print(f'  {positive:3d}  positive controls (no fault armed)')
print('| category | scenario | transport | workload | fault | observed | injection -> survivor gone | processes |')
print('|---|---|---|---|---|---|---|---|')
for r in rows:
    print('| ' + ' | '.join(r) + ' |')
for r in rows:                      # machine-readable, for aggregation
    if r[0] != 'negative-control':
        print(f'LATENCY {r[0]} {r[6].split()[0]}')
by = {}
for r in rows:
    by[r[0]] = by.get(r[0], 0) + 1
print('scenario counts: ' + ', '.join(f'{k}={v}' for k, v in by.items())
      + f', positive-control={positive}')
print(f'PASS peer-failure suite: {len(rows)} scenarios + {positive} positive controls')
