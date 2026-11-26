"""End-to-end checks; temporary outputs never enter the repository.

Set IPCBENCH to test a different build (for example the sanitizer build).
Every invocation is bounded and checked for leftover processes (bounded.py).
"""
import csv
import os
import tempfile

import bounded

BINARY = os.environ.get('IPCBENCH', './ipcbench')


def run(args, success=True):
    p = bounded.run([BINARY] + args)
    assert (p.returncode == 0) == success, (args, p.returncode, p.stderr)
    return p


with tempfile.TemporaryDirectory() as tmp:
    for service in ('pipe', 'shm'):
        for mode in ('crc', 'transfer'):
            path = os.path.join(tmp, service + mode + '.csv')
            p = run([service, mode, '25', '3', path])
            with open(path) as f:
                rows = list(csv.DictReader(f))
            assert len(rows) == 21 * 25
            for power in range(21):
                group = rows[power * 25:(power + 1) * 25]
                assert all(int(r['bytes']) == 2**power and int(r['latency_ns']) > 0
                           and r['service'] == service and r['mode'] == mode for r in group)
                assert [int(r['sample']) for r in group] == list(range(25))
            assert 'child exited cleanly' in p.stderr
            print('PASS', service, mode, '525 timed + 63 warmup + 7 boundary/vector replies')
    run(['shm', 'crc', '1', '0', os.path.join(tmp, 'minimal.csv')])
    for args in ([], ['bad', 'crc', '1', '0', '/tmp/no.csv'],
                 ['pipe', 'bad', '1', '0', '/tmp/no.csv']):
        run(args, False)
    for value in ('0', '-1', 'abc', '2x', '1000001', '999999999999999999999999'):
        run(['pipe', 'crc', value, '0', os.path.join(tmp, 'bad.csv')], False)
    run(['shm', 'crc', '1', '-1', os.path.join(tmp, 'bad.csv')], False)
    run(['pipe', 'crc', '1', '0', os.path.join(tmp, 'missing', 'out.csv')], False)
    run(['pipe', 'crc', '1', '0', '/dev/full'], False)
    print('PASS minimal sample/zero warmup; 12 invalid argument/output cases')
print('All automated checks passed')
