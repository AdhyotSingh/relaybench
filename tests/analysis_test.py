"""Tests for tools/analyze.py: statistics, aggregation and dataset rejection.

Synthetic campaigns are produced by the real runner with tests/fake_ipcbench.py
in a temporary directory. Run from the repository root.
"""
import csv
import json
import math
import os
import shutil
import stat
import subprocess
import sys
import tempfile

sys.path.insert(0, 'tools')
import analyze as an  # noqa: E402
import run_benchmarks as rb  # noqa: E402

counts = {}


def case(c):
    counts[c] = counts.get(c, 0) + 1


def expect_error(fn, needle):
    try:
        fn()
    except an.AnalysisError as e:
        assert needle in str(e), (needle, str(e))
        return
    raise AssertionError(f'expected AnalysisError containing {needle!r}')


def campaign(results, name, binary):
    cfg = {'name': name, 'binary': binary, 'repetitions': 5, 'order_seed': 3,
           'payload_seed_base': 9, 'timeout_s': 30, 'samples': 37, 'warmups': 0,
           'configurations': [{'transports': ['pipe', 'shm'], 'workloads': ['copy'],
                               'sizes': [64, 4096], 'slot_bytes': [4096]}]}
    path = os.path.join(results, f'{name}.json')
    with open(path, 'w') as f:
        json.dump(cfg, f)
    p = subprocess.run([sys.executable, '-B', 'tools/run_benchmarks.py', 'start', path,
                        '--results-dir', results], capture_output=True, text=True, timeout=120)
    os.unlink(path)
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout.splitlines()[0].rsplit(' in ', 1)[1]


def reference_stats(values, size):
    """Independent nearest-rank implementation (float ceil with guard)."""
    v = sorted(values)
    n = len(v)

    def pct(p):
        k = math.ceil(round(p * n / 100, 9))
        return v[max(k, 1) - 1]
    return {'p50_ns': pct(50), 'p90_ns': pct(90), 'p99_ns': pct(99), 'p999_ns': pct(99.9),
            'min_ns': v[0], 'max_ns': v[-1], 'mean_ns': sum(v) / n,
            'throughput_mb_s': size * n * 1000 / sum(v)}


with tempfile.TemporaryDirectory() as tmp:
    fake = os.path.join(tmp, 'fake')
    shutil.copy('tests/fake_ipcbench.py', fake)
    os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
    results = os.path.join(tmp, 'results')
    os.makedirs(results)
    c1 = campaign(results, 'selftest', fake)
    campaign(results, 'pilot', fake)                     # never registered

    # 1. Load: pilot ignored, all runs validated, statistics match a reference.
    camps, runs = an.load(results, {'selftest': 'synthetic'})
    assert list(camps) == ['selftest'] and len(runs) == 5 * 2 * 2, (list(camps), len(runs))
    checked = 0
    for r in runs:
        run = next(x for x in rb.read_json(os.path.join(c1, 'plan.json'))['runs']
                   if x['run_id'] == r['run_id'])
        with open(os.path.join(c1, 'runs', r['run_id'], 'output.csv')) as f:
            vals = [int(row['latency_ns']) for row in csv.DictReader(f)
                    if int(row['bytes']) == r['bytes']]
        ref = reference_stats(vals, r['bytes'])
        for k, v in ref.items():
            assert abs(r[k] - v) < 1e-9, (k, r[k], v)
        checked += 1
    case(f'statistics match independent reference ({checked} run/size cases)')
    case('pilot campaign excluded')

    # 2. Aggregation: median of the 5 run-level values and the observed range.
    rs = an.select(runs, transport='pipe', bytes=64)
    med, lo, hi = an.config_stat(rs, 'p50_ns')
    vals = sorted(r['p50_ns'] for r in rs)
    assert len(rs) == 5 and (med, lo, hi) == (vals[2], vals[0], vals[-1])
    assert an.median([1, 2, 3, 4]) == 2.5
    case('run aggregation: median and range of run-level statistics')

    # 3. Matched-repetition ratios require identical repetition sets.
    a = an.select(runs, transport='pipe', bytes=64)
    b = an.select(runs, transport='shm', bytes=64)
    m, _, _ = an.matched_ratio(a, b, 'p50_ns')
    assert m == an.median([y['p50_ns'] / x['p50_ns'] for x, y in zip(a, b)])
    expect_error(lambda: an.matched_ratio(a[:4], b, 'p50_ns'), 'unmatched repetitions')
    case('matched-repetition ratio, unmatched sets rejected')

    # 4. Incompatible campaigns (different binary) are rejected.
    fake2 = os.path.join(tmp, 'fake2')
    shutil.copy(fake, fake2)
    with open(fake2, 'a') as f:
        f.write('\n# different build\n')
    campaign(results, 'other', fake2)
    expect_error(lambda: an.load(results, {'selftest': '', 'other': ''}), 'different binary')
    case('campaigns from different binaries rejected')

    # 5. Missing and duplicate campaigns.
    expect_error(lambda: an.load(results, {'selftest': '', 'absent': ''}), 'missing campaigns')
    campaign(results, 'selftest', fake)
    expect_error(lambda: an.load(results, {'selftest': ''}), 'two campaigns for selftest')
    shutil.rmtree(sorted(d for d in (os.path.join(results, x) for x in os.listdir(results))
                         if rb.read_json(os.path.join(d, 'manifest.json'))['config']['name']
                         == 'selftest' and d != c1)[0])
    case('missing and duplicate campaigns rejected')

    # 6. Tampered data never reaches the analysis.
    run0 = rb.read_json(os.path.join(c1, 'plan.json'))['runs'][0]['run_id']
    meta_path = os.path.join(c1, 'runs', run0, 'meta.json')
    meta = rb.read_json(meta_path)
    meta['binary_sha256'] = '0' * 64
    rb.write_json_atomic(meta_path, meta)
    # Caught by the runner's validation (and by analyze.py's own check).
    expect_error(lambda: an.load(results, {'selftest': ''}), 'binary')
    meta['binary_sha256'] = rb.read_json(os.path.join(c1, 'manifest.json'))['binary_sha256']
    rb.write_json_atomic(meta_path, meta)
    csv_path = os.path.join(c1, 'runs', run0, 'output.csv')
    original = open(csv_path).read()
    with open(csv_path, 'w') as f:
        f.write(original.replace(',1064\n', ',1065\n', 1))
    expect_error(lambda: an.load(results, {'selftest': ''}), 'checksum')
    with open(csv_path, 'w') as f:
        f.write(original)
    summ = os.path.join(c1, 'runs', run0, 'summary.json')
    s = rb.read_json(summ)
    s[0]['p50_ns'] += 1
    rb.write_json_atomic(summ, s)
    expect_error(lambda: an.load(results, {'selftest': ''}), 'recomputed')
    case('tampered meta.json / CSV / summary.json rejected')

for c, n in counts.items():
    print(f'  {n:4d}  {c}')
print(f'PASS analysis validation: {sum(counts.values())} cases')
