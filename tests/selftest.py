"""Negative controls for the bounded test harness (tests/bounded.py).

Each control runs a synthetic subprocess that the harness must reject:
  - a process that outlives its deadline (timeout enforcement + group kill)
  - a client that exits while a member of its process group lives on
    (leftover detection + group kill)
  - stderr containing sanitizer report markers. These are SIMULATED reports
    (plain text written by a script, no instrumentation), and separately
    REAL reports from tiny programs built with -fsanitize=address/undefined.
Positive controls check that a clean process is accepted.

Every synthetic process group is SIGKILLed in a finally block, so a failing
control cannot leave processes behind.
"""
import os
import signal
import subprocess
import sys
import tempfile
import time

import bounded

counts = {}
groups = []          # process groups created by controls; killed at the end


def case(category):
    counts[category] = counts.get(category, 0) + 1


def expect_rejected(argv, needle, timeout=bounded.DEFAULT_TIMEOUT):
    try:
        bounded.run(argv, timeout=timeout)
    except AssertionError as e:
        assert needle in str(e), (needle, str(e))
        return str(e)
    raise AssertionError(f'harness accepted {argv}; expected "{needle}"')


def read_pgid(path):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            with open(path) as f:
                text = f.read().strip()
            if text:
                pgid = int(text)
                groups.append(pgid)
                return pgid
        except FileNotFoundError:
            pass
        time.sleep(0.01)
    raise AssertionError(f'synthetic process never wrote {path}')


def assert_group_gone(pgid):
    """SIGKILL is asynchronous; allow up to 5 s for the group to die."""
    deadline = time.monotonic() + 5
    while bounded._live_group_members(pgid):
        assert time.monotonic() < deadline, f'group {pgid} survived the harness'
        time.sleep(0.02)


try:
    with tempfile.TemporaryDirectory() as tmp:
        # Positive control.
        p = bounded.run(['sh', '-c', 'echo ok'], timeout=10)
        assert p.returncode == 0 and p.stdout == 'ok\n'
        case('positive control: clean process accepted')

        # 1. Timeout: the shell and a background child both hang.
        marker = os.path.join(tmp, 'timeout.pgid')
        start = time.monotonic()
        expect_rejected(['sh', '-c', f'echo $$ > {marker}; sleep 300 & sleep 300'],
                        'timed out after 1s', timeout=1)
        assert time.monotonic() - start < 30, 'timeout was not enforced promptly'
        assert_group_gone(read_pgid(marker))
        case('timeout enforced and whole process group killed')

        # 2. Leftover child: the client exits 0, a group member lives on.
        marker = os.path.join(tmp, 'leftover.pgid')
        expect_rejected(['sh', '-c', f'echo $$ > {marker}; sleep 300 & exit 0'],
                        'outlived', timeout=10)
        assert_group_gone(read_pgid(marker))
        case('leftover child detected and killed')

        # 2b. Grace period: a group member that finishes exiting shortly after
        #     the client is accepted with grace, and its exit time measured.
        marker = os.path.join(tmp, 'grace.pgid')
        p = bounded.run(['sh', '-c', f'echo $$ > {marker}; sleep 0.3 & exit 0'],
                        timeout=10, grace=3)
        assert p.returncode == 0 and 0.2 < p.group_empty_s < 3, p.group_empty_s
        read_pgid(marker)
        case('grace period: late-exiting member accepted, exit time measured')

        # 3a. Simulated sanitizer reports (text only, no instrumentation).
        for m in bounded.SANITIZER_MARKERS:
            expect_rejected([sys.executable, '-c',
                             f'import sys; sys.stderr.write({m!r} + "\\n")'],
                            'sanitizer report', timeout=10)
            case('simulated sanitizer marker detected (text only)')
        p = bounded.run([sys.executable, '-c', 'import sys; sys.stderr.write("runtime ok\\n")'],
                        timeout=10)
        assert p.returncode == 0
        case('positive control: near-miss stderr accepted')

        # 3b. Real sanitizer reports from instrumented programs.
        programs = {
            'asan heap-buffer-overflow': ('address',
                '#include <stdlib.h>\nint main(void){volatile char *p=malloc(8);'
                'p[8]=1;free((void*)p);return 0;}\n'),
            'asan leak': ('address',
                '#include <stdlib.h>\nvoid *g;int main(void){g=malloc(64);g=0;return 0;}\n'),
            'ubsan signed overflow': ('undefined',
                '#include <limits.h>\nint main(int c,char**v){(void)v;'
                'volatile int x=INT_MAX;return (x+c)==0;}\n'),
        }
        for label, (kind, source) in programs.items():
            src = os.path.join(tmp, 'prog.c')
            exe = os.path.join(tmp, 'prog')
            with open(src, 'w') as f:
                f.write(source)
            subprocess.run(['cc', '-O0', '-g', f'-fsanitize={kind}', '-o', exe, src],
                           check=True, timeout=60)
            env = dict(os.environ, ASAN_OPTIONS='detect_leaks=1',
                       UBSAN_OPTIONS='print_stacktrace=1')
            try:
                bounded.run([exe], timeout=30, env=env)
            except AssertionError as e:
                assert 'sanitizer report' in str(e), str(e)
            else:
                raise AssertionError(f'real {label} report not detected')
            case('real sanitizer report detected (instrumented program)')
finally:
    for pgid in groups:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass

total = sum(counts.values())
for category, n in counts.items():
    print(f'  {n:4d}  {category}')
print(f'PASS harness self-validation: {total} controls')
