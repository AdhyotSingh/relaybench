"""Bounded subprocess execution for the test suite (Linux only).

Each ipcbench invocation runs in a new session, so it and its forked service
form their own process group. On timeout the whole group is killed. After
every run, the harness checks that no live process remains in that group,
which catches a service child left behind by the client.

This protects the test harness only. It is not peer-failure recovery inside
ipcbench itself.
"""
import os
import signal
import subprocess
import tempfile

DEFAULT_TIMEOUT = 90
SANITIZER_MARKERS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:', 'SUMMARY: UndefinedBehaviorSanitizer')


def _live_group_members(pgid):
    """PIDs whose process group is pgid and which are not zombies."""
    members = []
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        try:
            with open(f'/proc/{name}/stat') as f:
                stat = f.read()
        except OSError:
            continue
        # Fields after the parenthesised command: state ppid pgrp ...
        fields = stat[stat.rindex(')') + 2:].split()
        if int(fields[2]) == pgid and fields[0] != 'Z':
            members.append(int(name))
    return members


def _kill_group(pgid):
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run(argv, timeout=DEFAULT_TIMEOUT, env=None):
    """Run argv with a deadline; return CompletedProcess with text output.

    Output goes to temporary files rather than pipes, so a leftover process
    that inherited stdout/stderr cannot delay the check: the group is
    inspected as soon as the direct child exits.
    """
    with tempfile.TemporaryFile('w+') as out, tempfile.TemporaryFile('w+') as err:
        p = subprocess.Popen(argv, stdout=out, stderr=err, env=env,
                             start_new_session=True)
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_group(p.pid)
            p.wait()
            err.seek(0)
            raise AssertionError(f'timed out after {timeout}s; process group '
                                 f'killed: {argv}\n{err.read()}')
        leftovers = _live_group_members(p.pid)
        if leftovers:
            _kill_group(p.pid)
            raise AssertionError(f'process(es) {leftovers} outlived {argv}')
        out.seek(0)
        err.seek(0)
        stdout, stderr = out.read(), err.read()
    for marker in SANITIZER_MARKERS:
        assert marker not in stderr, f'sanitizer report from {argv}:\n{stderr}'
    return subprocess.CompletedProcess(argv, p.returncode, stdout, stderr)
