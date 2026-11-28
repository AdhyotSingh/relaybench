"""Tests for tools/run_benchmarks.py, using tests/fake_ipcbench.py.

Run from the repository root (the runner hashes src/, include/ and the
Makefile relative to the working directory). Every check raises
AssertionError with context. Synthetic campaigns go to a temporary directory
and never mix with benchmark data.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile

sys.path.insert(0, 'tools')
import run_benchmarks as rb  # noqa: E402

FAKE = os.path.abspath('tests/fake_ipcbench.py')
counts = {}


def case(c):
    counts[c] = counts.get(c, 0) + 1


def runner(args, env_extra=None, preexec=None):
    env = dict(os.environ, **(env_extra or {}))
    return subprocess.run([sys.executable, '-B', 'tools/run_benchmarks.py', *args],
                          capture_output=True, text=True, env=env, timeout=120,
                          preexec_fn=preexec)


def config(tmp, binary, **kw):
    cfg = {'name': 'selftest', 'binary': binary, 'repetitions': 2, 'order_seed': 7,
           'payload_seed_base': 100, 'timeout_s': 30, 'samples': 5, 'warmups': 1,
           'configurations': [{'transports': ['pipe', 'shm', 'socket'],
                               'workloads': ['copy'], 'sizes': [1, 64],
                               'slot_bytes': [4096], 'affinity': ['unpinned']}]}
    cfg.update(kw)
    path = os.path.join(tmp, f'cfg-{len(os.listdir(tmp))}.json')
    with open(path, 'w') as f:
        json.dump(cfg, f)
    return path


def new_campaign(tmp, binary, env=None, preexec=None, **kw):
    results = os.path.join(tmp, 'results')
    p = runner(['plan', config(tmp, binary, **kw), '--results-dir', results], env, preexec)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip().rsplit(' in ', 1)[1]      # the runner prints the new directory


def metas(cdir):
    out = {}
    for d in os.listdir(os.path.join(cdir, 'runs')):
        m = os.path.join(cdir, 'runs', d, 'meta.json')
        if os.path.isfile(m):
            out[d] = rb.read_json(m)
    return out


with tempfile.TemporaryDirectory() as tmp:
    fake = os.path.join(tmp, 'fake')
    shutil.copy(FAKE, fake)
    os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)

    # 1. Successful campaign; deterministic randomized order; matched seeds.
    cdir = new_campaign(tmp, fake)
    p = runner(['run', cdir])
    assert p.returncode == 0, p.stdout + p.stderr
    st = json.loads(runner(['status', cdir]).stdout)
    assert st == {'planned': 6, 'ok': 6, 'failed': 0, 'missing': 0, 'invalid': 0}, st
    assert runner(['validate', cdir]).returncode == 0
    assert runner(['summarize', cdir]).returncode == 0
    with open(os.path.join(cdir, 'summary.csv')) as f:
        assert len(f.read().splitlines()) == 1 + 6 * 2
    plan = rb.read_json(os.path.join(cdir, 'plan.json'))['runs']
    for rep in (1, 2):
        assert len({r['payload_seed'] for r in plan if r['repetition'] == rep}) == 1
    cdir2 = new_campaign(tmp, fake)
    plan2 = rb.read_json(os.path.join(cdir2, 'plan.json'))['runs']
    assert [r['config_id'] for r in plan] == [r['config_id'] for r in plan2], 'order not reproducible'
    man = rb.read_json(os.path.join(cdir, 'manifest.json'))
    assert man['environment']['supplied_by_caller']['RB_GIT_SHA'] == 'unavailable'
    assert 'nodename' not in json.dumps(man) and os.uname().nodename not in json.dumps(man)
    case('successful campaign, reproducible order, matched seeds, summaries')

    # 2. Duplicate output prevention.
    cfg = config(tmp, fake)
    res = os.path.join(tmp, 'dup')
    assert runner(['plan', cfg, '--results-dir', res, '--campaign-id', 'x1']).returncode == 0
    p = runner(['plan', cfg, '--results-dir', res, '--campaign-id', 'x1'])
    assert p.returncode == 2 and 'already exists' in p.stderr, p.stderr
    case('existing campaign directory never reused')

    # 3. Defective outputs are rejected with explicit errors.
    for mode, needle in (('bad-schema', 'unexpected CSV header'),
                         ('missing-row', 'expected 10 data rows'),
                         ('duplicate-row', 'missing or duplicate observation'),
                         ('wrong-transport', 'not planned'),
                         ('exit1', 'exited with status 1'),
                         ('partial', 'does not end with a newline'),
                         ('leftover-partial', 'partial output left behind'),
                         ('wrong-affinity', 'effective service_affinity')):
        cdir = new_campaign(tmp, fake, repetitions=1)
        p = runner(['run', cdir], {'FAKE_MODE': mode})
        assert p.returncode == 1, (mode, p.stdout, p.stderr)
        ms = metas(cdir)
        assert len(ms) == 3 and all(m['status'] == 'failed' for m in ms.values()), mode
        assert all(any(needle in e for e in m['errors']) for m in ms.values()), \
            (mode, [m['errors'] for m in ms.values()])
        assert json.loads(runner(['status', cdir]).stdout)['ok'] == 0
        case(f'rejected: {mode}')

    # 4. Timeout: the whole process group is killed, the run fails.
    cdir = new_campaign(tmp, fake, repetitions=1, timeout_s=2,
                        configurations=[{'transports': ['pipe'], 'workloads': ['crc'],
                                         'sizes': [8]}])
    pidfile = os.path.join(tmp, 'child.pid')
    p = runner(['run', cdir], {'FAKE_MODE': 'timeout', 'FAKE_CHILD_PID': pidfile})
    assert p.returncode == 1, p.stdout + p.stderr
    (m,) = metas(cdir).values()
    assert m['timed_out'] and any('timeout after 2s' in e for e in m['errors']), m
    child = int(open(pidfile).read())
    alive = rb.live_group_members(os.getpgid(0))
    assert child not in alive and not os.path.exists(f'/proc/{child}/cmdline') or \
        open(f'/proc/{child}/stat').read().split(')')[1].split()[0] == 'Z', 'child survived'
    case('timeout kills the process group and fails the run')

    # 5. Resumption: only missing runs execute.
    cdir = new_campaign(tmp, fake)
    p = runner(['run', cdir, '--max-runs', '2'])
    assert 'executed 2 (ok 2' in p.stdout, p.stdout
    first = {k: v['start_utc'] for k, v in metas(cdir).items()}
    p = runner(['run', cdir])
    assert 'executed 4 (ok 4' in p.stdout and 'previously ok 2' in p.stdout, p.stdout
    assert all(metas(cdir)[k]['start_utc'] == v for k, v in first.items()), 'reran completed'
    case('resume executes only missing runs')

    # 6. Interrupted attempt (started, no meta) is archived and re-run.
    cdir = new_campaign(tmp, fake, repetitions=1)
    plan = rb.read_json(os.path.join(cdir, 'plan.json'))['runs']
    os.makedirs(os.path.join(cdir, 'runs', plan[0]['run_id']))
    rb.write_json_atomic(os.path.join(cdir, 'runs', plan[0]['run_id'], 'started.json'), {})
    p = runner(['run', cdir])
    assert p.returncode == 0 and 'executed 3 (ok 3' in p.stdout, p.stdout
    assert os.path.isdir(os.path.join(cdir, 'runs', plan[0]['run_id'] + '.interrupted-1'))
    case('interrupted attempt archived and re-run')

    # 7. Failed runs are kept, and re-run only with --retry-failed.
    cdir = new_campaign(tmp, fake, repetitions=1,
                        configurations=[{'transports': ['socket'], 'workloads': ['crc'],
                                         'sizes': [8]}])
    flag = os.path.join(tmp, 'fail-once')
    open(flag, 'w').close()
    env = {'FAKE_MODE': 'fail-once', 'FAKE_FAIL_ONCE': flag}
    assert runner(['run', cdir], env).returncode == 1
    p = runner(['run', cdir], env)
    assert 'executed 0' in p.stdout and 'not retried 1' in p.stdout, p.stdout
    p = runner(['run', cdir, '--retry-failed'], env)
    assert p.returncode == 0 and 'executed 1 (ok 1' in p.stdout, p.stdout
    (rid,) = [r['run_id'] for r in rb.read_json(os.path.join(cdir, 'plan.json'))['runs']]
    assert os.path.isdir(os.path.join(cdir, 'runs', rid + '.failed-1'))
    case('failed run preserved; retried only with --retry-failed')

    # 8. A tampered completed run is not accepted.
    cdir = new_campaign(tmp, fake, repetitions=1)
    assert runner(['run', cdir]).returncode == 0
    run0 = rb.read_json(os.path.join(cdir, 'plan.json'))['runs'][0]['run_id']
    with open(os.path.join(cdir, 'runs', run0, 'output.csv'), 'a') as f:
        f.write('pipe,copy,1,,99,5\n')
    assert runner(['validate', cdir]).returncode == 1
    p = runner(['run', cdir])
    assert p.returncode == 2 and 'fails re-validation' in p.stderr, p.stderr
    case('tampered completed run rejected')

    # 8b. Incorrect run metadata (meta.json disagrees with plan.json).
    cdir = new_campaign(tmp, fake, repetitions=1)
    assert runner(['run', cdir]).returncode == 0
    run0 = rb.read_json(os.path.join(cdir, 'plan.json'))['runs'][0]['run_id']
    mpath = os.path.join(cdir, 'runs', run0, 'meta.json')
    meta = rb.read_json(mpath)
    meta['plan']['samples'] += 1
    rb.write_json_atomic(mpath, meta)
    st = json.loads(runner(['status', cdir]).stdout)
    assert st['invalid'] == 1 and st['ok'] == 2, st
    assert runner(['validate', cdir]).returncode == 1
    case('incorrect run metadata rejected')

    # 8c. A run whose recorded binary differs from the campaign's is rejected.
    cdir = new_campaign(tmp, fake, repetitions=1)
    assert runner(['run', cdir]).returncode == 0
    run0 = rb.read_json(os.path.join(cdir, 'plan.json'))['runs'][0]['run_id']
    mpath = os.path.join(cdir, 'runs', run0, 'meta.json')
    meta = rb.read_json(mpath)
    meta['binary_sha256'] = '0' * 64
    rb.write_json_atomic(mpath, meta)
    st = json.loads(runner(['status', cdir]).stdout)
    assert st['invalid'] == 1 and st['ok'] == 2, st
    p = runner(['run', cdir])
    assert p.returncode == 2 and 'binary_sha256 does not match' in p.stderr, p.stderr
    case('run binary differing from campaign rejected')

    # 9. Invalid affinity requests; unsupported placements are skipped.
    bad = [{'transports': ['pipe'], 'workloads': ['copy'], 'sizes': [8],
            'affinity': ['same:99999']}]
    p = runner(['plan', config(tmp, fake, configurations=bad), '--results-dir',
                os.path.join(tmp, 'aff')])
    assert p.returncode == 2 and 'not in allowed set' in p.stderr, p.stderr
    for spec in ('diff:3,3', 'bogus'):
        bad[0]['affinity'] = [spec]
        p = runner(['plan', config(tmp, fake, configurations=bad), '--results-dir',
                    os.path.join(tmp, 'aff')])
        assert p.returncode == 2, (spec, p.stderr)
    one = min(os.sched_getaffinity(0))
    mixed = [{'transports': ['pipe'], 'workloads': ['copy'], 'sizes': [8],
              'affinity': ['unpinned', 'diff:auto']}]
    p = runner(['plan', config(tmp, fake, configurations=mixed), '--results-dir',
                os.path.join(tmp, 'aff1')], preexec=lambda: os.sched_setaffinity(0, {one}))
    assert p.returncode == 0, p.stderr
    adir = os.path.join(tmp, 'aff1', os.listdir(os.path.join(tmp, 'aff1'))[0])
    man = rb.read_json(os.path.join(adir, 'manifest.json'))
    assert len(man['skipped_configurations']) == 1 and \
        'needs 2 allowed CPUs' in man['skipped_configurations'][0]['reason'], man
    case('invalid affinity rejected; unsupported placement skipped and recorded')

    # 10. The binary must not change between plan and run.
    cdir = new_campaign(tmp, fake, repetitions=1)
    with open(fake, 'a') as f:
        f.write('\n# modified\n')
    p = runner(['run', cdir])
    assert p.returncode == 2 and 'binary changed' in p.stderr, p.stderr
    case('changed binary refused')

# 11. Statistics: nearest-rank percentiles and throughput.
s = rb.stats(list(range(1000, 0, -1)), 100)
assert (s['p50_ns'], s['p90_ns'], s['p99_ns'], s['p999_ns']) == (500, 900, 990, 999), s
assert s['p999_support'] == 2 and s['min_ns'] == 1 and s['max_ns'] == 1000
assert abs(s['throughput_mb_s'] - 100 * 1000 * 1000 / sum(range(1, 1001))) < 1e-9
s = rb.stats([7], 1)
assert s['p50_ns'] == s['p999_ns'] == 7 and s['p999_support'] == 1
case('nearest-rank percentiles and throughput formula')

for c, n in counts.items():
    print(f'  {n:4d}  {c}')
print(f'PASS runner validation: {sum(counts.values())} cases')
