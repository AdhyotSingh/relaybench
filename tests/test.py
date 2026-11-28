"""End-to-end and CLI regression tests; temporary outputs never enter the repo.

Set IPCBENCH to test a different build (for example the sanitizer build).
Every invocation is bounded and checked for leftover processes (bounded.py).
Randomized cases use a fixed seed (override with TEST_SEED).
"""
import csv
import os
import random
import tempfile

import bounded

BINARY = os.environ.get('IPCBENCH', './ipcbench')
SEED = int(os.environ.get('TEST_SEED', '20261128'))
TRANSPORTS = ('pipe', 'shm', 'socket')
WORKLOADS = ('handoff', 'copy', 'crc')
KIB, MIB = 1024, 1 << 20
DEFAULT_SLOT = 256 * KIB
DEFAULT_SIZES = [2**k for k in range(21)]
COLUMNS = ['transport', 'workload', 'bytes', 'slot_bytes', 'sample', 'latency_ns']

counts = {}


def case(category):
    counts[category] = counts.get(category, 0) + 1


def run(args, success=True, rc=None):
    p = bounded.run([BINARY] + [str(a) for a in args])
    if rc is not None:
        assert p.returncode == rc, (args, p.returncode, p.stderr)
    assert (p.returncode == 0) == success, (args, p.returncode, p.stderr)
    return p


def bench(tmp, transport, workload, samples, warmups, options=(),
          sizes=DEFAULT_SIZES, slot=None, expect_workload=None):
    """Run one benchmark and validate the CSV schema and contents."""
    path = os.path.join(tmp, 'out.csv')
    p = run(list(options) + [transport, workload, samples, warmups, path])
    with open(path) as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == COLUMNS, reader.fieldnames
        rows = list(reader)
    assert len(rows) == len(sizes) * samples, (len(rows), len(sizes), samples)
    want_wl = expect_workload or workload
    want_slot = str(slot if slot is not None else DEFAULT_SLOT) if transport == 'shm' else ''
    for i, size in enumerate(sizes):
        group = rows[i * samples:(i + 1) * samples]
        assert all(r['transport'] == transport and r['workload'] == want_wl
                   and int(r['bytes']) == size and r['slot_bytes'] == want_slot
                   and int(r['latency_ns']) > 0 for r in group), (transport, workload, size)
        assert [int(r['sample']) for r in group] == list(range(samples))
    assert 'service exited cleanly' in p.stderr, p.stderr
    if workload == 'copy':
        assert 'private copy verified' in p.stderr
    os.unlink(path)
    return p


with tempfile.TemporaryDirectory() as tmp:
    out = os.path.join(tmp, 'out.csv')

    # 1. All nine combinations, default sweep (1 B .. 1 MiB, 21 sizes).
    for t in TRANSPORTS:
        for w in WORKLOADS:
            p = bench(tmp, t, w, 5, 1)
            if t == 'socket':
                assert 'so_sndbuf=' in p.stderr and 'so_rcvbuf=' in p.stderr
            if t == 'shm':
                assert f'shm_slot_bytes={DEFAULT_SLOT}' in p.stderr
            case('default sweep, all 9 transport/workload combinations')

    # 2. Legacy "transfer" alias; canonical name in the output.
    for t in TRANSPORTS:
        bench(tmp, t, 'transfer', 2, 0, expect_workload='handoff')
        case('legacy transfer alias -> handoff')

    # 3. Explicit arbitrary sizes, in the given order, all nine combinations.
    sizes = [1, 3, 4093, 65535, 65537, 1000000, MIB, 7]
    spec = ','.join(map(str, sizes))
    for t in TRANSPORTS:
        for w in WORKLOADS:
            bench(tmp, t, w, 2, 1, ['--sizes', spec], sizes)
            case('explicit --sizes, all 9 combinations')
    bench(tmp, 'pipe', 'crc', 1, 0, ['--sizes', '4K,1KiB,2M,1MiB'],
          [4096, 1024, 2 * MIB, MIB])
    case('size suffixes K/KiB/M/MiB')

    # 4. Sweep bounds.
    for options, want in ((['--min-size', '3', '--max-size', '100'], [3, 6, 12, 24, 48, 96, 100]),
                          (['--min-size', '4K', '--max-size', '4K'], [4096]),
                          (['--max-size', '2MiB'], [2**k for k in range(22)]),
                          (['--min-size', '1000'], [1000 * 2**k for k in range(11)] + [MIB]),
                          (['--max-size', '1'], [1])):
        bench(tmp, 'socket', 'crc', 1, 0, options, want)
        case('--min-size/--max-size sweep')
    bench(tmp, 'shm', 'copy', 1, 0, ['--min-size', '16M', '--max-size', '16MiB'], [16 * MIB])
    case('largest supported message (16 MiB)')

    # 5. Shared-memory capacities: slot-1, slot, slot+1 and multi-refill
    #    messages, for power-of-two and non-power-of-two capacities.
    for slot in (4 * KIB, 16 * KIB, 64 * KIB, 256 * KIB, MIB, 4093, 65537, 1, 7):
        sizes = [n for n in (slot - 1, slot, slot + 1, 3 * slot + 5, 7 * slot + 3)
                 if 1 <= n <= 4 * MIB]
        for w in WORKLOADS:
            p = bench(tmp, 'shm', w, 2, 1,
                      ['--slot-size', slot, '--sizes', ','.join(map(str, sizes))],
                      sizes, slot)
            assert f'shm_slot_bytes={slot} ' in p.stderr, p.stderr
            case('shm slot capacity boundaries (9 capacities x 3 workloads)')
    bench(tmp, 'shm', 'crc', 1, 0, ['--slot-size', '16MiB', '--sizes', '1,16M'],
          [1, 16 * MIB], 16 * MIB)
    case('maximum slot capacity (16 MiB)')

    # 6. Deterministic stress: random capacities, sizes, workloads and payload
    #    seeds. This exercises many interleavings; it is not a proof of
    #    concurrency correctness.
    rng = random.Random(SEED)
    for i in range(24):
        t = TRANSPORTS[i % 3]
        w = rng.choice(WORKLOADS)
        options = ['--seed', rng.randrange(2**64)]
        slot = None
        if t == 'shm':
            slot = rng.choice([rng.randint(1, 64), rng.randint(65, 70000),
                               rng.randint(70001, 600000)])
            options += ['--slot-size', slot]
            hi = min(6 * slot + 17, 2 * MIB)
        else:
            hi = 2 * MIB
        sizes = [rng.randint(1, hi) for _ in range(6)]
        options += ['--sizes', ','.join(map(str, sizes))]
        bench(tmp, t, w, 3, 2, options, sizes, slot)
        case(f'seeded random stress (seed {SEED})')

    # 7. Help.
    for flag in ('-h', '--help'):
        p = run([flag])
        assert p.stdout.startswith('usage: ipcbench'), p.stdout
        case('help output')

    # 8. Invalid and contradictory configurations: usage error (exit 2), and
    #    no output file is created.
    good = ['pipe', 'crc', '1', '0']
    invalid = [
        [], ['pipe', 'crc', '1', '0'], good + [out, 'extra'],
        ['bad', 'crc', '1', '0', out], ['pipe', 'bad', '1', '0', out],
        ['Pipe', 'crc', '1', '0', out], ['pipe', 'CRC', '1', '0', out],
    ]
    for v in ('0', '-1', 'abc', '2x', '1000001', '+5', ' 5', '0x10', '',
              '999999999999999999999999'):
        invalid.append(['pipe', 'crc', v, '0', out])
    for v in ('-1', '1000001', 'x', '1.5'):
        invalid.append(['shm', 'crc', '1', v, out])
    invalid += [
        ['--slot-size', '4K', 'pipe', 'crc', '1', '0', out],
        ['--slot-size', '4K', 'socket', 'crc', '1', '0', out],
        ['--slot-size', '0', 'shm', 'crc', '1', '0', out],
        ['--slot-size', '16777217', 'shm', 'crc', '1', '0', out],
        ['--slot-size', '17M', 'shm', 'crc', '1', '0', out],
        ['--slot-size', '4X', 'shm', 'crc', '1', '0', out],
        ['--slot-size', '4k', 'shm', 'crc', '1', '0', out],
        ['--slot-size', '18446744073709551615K', 'shm', 'crc', '1', '0', out],
        ['--slot-size', '18446744073709551616', 'shm', 'crc', '1', '0', out],
        ['--slot-size', '4K', '--slot-size', '8K', 'shm', 'crc', '1', '0', out],
        ['--min-size', '0'] + good + [out],
        ['--max-size', '0'] + good + [out],
        ['--max-size', '16777217'] + good + [out],
        ['--min-size', '100', '--max-size', '10'] + good + [out],
        ['--sizes', ''] + good + [out],
        ['--sizes', '1,,2'] + good + [out],
        ['--sizes', '1,'] + good + [out],
        ['--sizes', ',1'] + good + [out],
        ['--sizes', '0'] + good + [out],
        ['--sizes', '1,17M'] + good + [out],
        ['--sizes', '1,-2'] + good + [out],
        ['--sizes', ','.join(['1'] * 4097)] + good + [out],
        ['--sizes', '1', '--min-size', '1'] + good + [out],
        ['--sizes', '1', '--max-size', '1'] + good + [out],
        ['--seed', '-1'] + good + [out],
        ['--seed', '18446744073709551616'] + good + [out],
        ['--seed', 'x'] + good + [out],
        ['--bogus'] + good + [out],
        good + [out, '--slot-size'],
        ['--slot-size'],
    ]
    for args in invalid:
        p = run(args, False, rc=2)
        assert 'usage:' in p.stderr, (args, p.stderr)
        assert not os.path.exists(out), args
        case('invalid/contradictory/overflowing configuration rejected (exit 2)')

    # 9. Output failures: runtime error (exit 1), service still reaped.
    for t in TRANSPORTS:
        run([t, 'crc', '1', '0', os.path.join(tmp, 'missing', 'out.csv')], False, rc=1)
        run([t, 'copy', '1', '0', '/dev/full'], False, rc=1)
        case('output failure (missing directory, /dev/full)')

    # 10. CPU affinity: effective masks are read back and reported.
    allowed = sorted(os.sched_getaffinity(0))

    def mask(stderr, key):
        line = [l for l in stderr.splitlines() if l.startswith(key + '=')]
        assert len(line) == 1, (key, stderr)
        return line[0].split('=', 1)[1]

    a = allowed[-1]
    b = allowed[0] if len(allowed) > 1 else allowed[-1]
    for t in TRANSPORTS:
        for cc, sc in ((a, a), (a, b), (a, None)):
            opts = ['--client-cpu', cc] + (['--service-cpu', sc] if sc is not None else [])
            p = bench(tmp, t, 'copy', 2, 1, opts + ['--sizes', '64,65536'], [64, 65536])
            assert mask(p.stderr, 'client_affinity') == str(cc)
            assert mask(p.stderr, 'supervisor_affinity') == str(cc)
            if sc is not None:
                assert mask(p.stderr, 'service_affinity') == str(sc)
            else:
                assert mask(p.stderr, 'service_affinity') == mask(p.stderr, 'allowed_cpus')
            case('CPU affinity applied and verified (same / different / client only)')
        p = bench(tmp, t, 'crc', 1, 0, ['--sizes', '64'], [64])
        assert mask(p.stderr, 'client_affinity') == mask(p.stderr, 'allowed_cpus')
        case('unpinned run reports the allowed CPU set')
    not_allowed = next(c for c in range(4096) if c not in allowed)
    for args in (['--client-cpu', not_allowed], ['--service-cpu', not_allowed],
                 ['--client-cpu', '-1'], ['--client-cpu', 'x'], ['--service-cpu', ''],
                 ['--client-cpu', '99999999999999999999'],
                 ['--client-cpu', a, '--client-cpu', a]):
        p = run([*args, 'pipe', 'crc', '1', '0', out], False, rc=2)
        assert not os.path.exists(out)
        case('invalid affinity request rejected (exit 2)')

total = sum(counts.values())
print(f'test.py binary={BINARY} seed={SEED}')
for category, n in counts.items():
    print(f'  {n:4d}  {category}')
print(f'PASS all end-to-end checks: {total} cases')
