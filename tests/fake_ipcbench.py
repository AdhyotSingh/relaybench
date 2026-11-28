#!/usr/bin/env python3
"""Synthetic stand-in for ipcbench, used only by tests/runner_test.py.

It accepts ipcbench's command line and writes a schema-correct CSV and the
stderr facts the runner parses. FAKE_MODE selects a defect:
  ok, bad-schema, missing-row, duplicate-row, wrong-transport, exit1,
  timeout (hang, with a child process in the same group), partial
  (truncated CSV, exit 0), leftover-partial (OUTPUT.partial.N, exit 1),
  wrong-affinity, fail-once (fails while the file FAKE_FAIL_ONCE exists, and
  deletes it).
"""
import os
import subprocess
import sys
import time

mode = os.environ.get('FAKE_MODE', 'ok')
args = sys.argv[1:]
opts = {}
while args and args[0].startswith('--'):
    opts[args[0]] = args[1]
    args = args[2:]
transport, workload, samples, warmups, out = args
samples = int(samples)
sizes = [int(s) for s in opts['--sizes'].split(',')]
allowed = sorted(os.sched_getaffinity(0))


def fmt(cpus):
    return ','.join(map(str, cpus))


client = opts.get('--client-cpu', fmt(allowed))
service = opts.get('--service-cpu', fmt(allowed))
if mode == 'wrong-affinity':
    service = str(allowed[0]) + '9999'
err = sys.stderr
if transport == 'shm':
    err.write(f'shm_slot_bytes={opts.get("--slot-size", "262144")} shm_mapping_bytes=1\n')
err.write(f'client_affinity={client}\nallowed_cpus={fmt(allowed)}\n'
          f'supervisor_affinity={client}\nservice_affinity={service}\n')

if mode == 'fail-once' and os.path.exists(os.environ['FAKE_FAIL_ONCE']):
    os.unlink(os.environ['FAKE_FAIL_ONCE'])
    sys.exit(1)
if mode == 'exit1':
    sys.exit(1)
if mode == 'timeout':
    child = subprocess.Popen(['sleep', '600'])
    with open(os.environ['FAKE_CHILD_PID'], 'w') as f:
        f.write(str(child.pid))
    time.sleep(600)
if mode == 'leftover-partial':
    open(out + '.partial.12345', 'w').write('transport,')
    sys.exit(1)

slot = opts.get('--slot-size', '') if transport == 'shm' else ''
rows = ['transport,workload,bytes,slot_bytes,sample,latency_ns' if mode != 'bad-schema'
        else 'transport,workload,bytes,sample,latency_ns']
t = 'pipe' if mode == 'wrong-transport' and transport != 'pipe' else transport
if mode == 'wrong-transport' and transport == 'pipe':
    t = 'socket'
for size in sizes:
    for i in range(samples):
        rows.append(f'{t},{workload},{size},{slot},{i},{1000 + size + i}')
if mode == 'missing-row':
    del rows[3]
if mode == 'duplicate-row':
    rows[3] = rows[2]
text = '\n'.join(rows) + '\n'
if mode == 'partial':
    text = text[:-7]
with open(out, 'w') as f:
    f.write(text)
err.write(f'{transport}/{workload}: verified {len(sizes)} sizes; service exited cleanly\n')
