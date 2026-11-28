"""Bounded subprocess execution for the test suite (Linux only).

Each ipcbench invocation runs in a new session, so it and its forked service
form their own process group. On timeout the whole group is killed. After
every run, the harness checks that no live process remains in that group,
which catches a service child left behind by the client.

This protects the test harness only. It is not peer-failure recovery inside
ipcbench itself.
"""
import ctypes
import os
import signal
import subprocess
import tempfile
import time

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


PR_SET_CHILD_SUBREAPER = 36


def become_subreaper():
    """Make this harness the reaper of orphaned descendants (Linux).

    A service orphaned by its client's death is then reparented to the
    harness rather than to init, so the harness can reap it and read how it
    died (for example SIGKILL from PR_SET_PDEATHSIG)."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'PR_SET_CHILD_SUBREAPER')


def reap_orphans():
    """Reap every exited descendant reparented to us: [(pid, wait status)]."""
    reaped = []
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return reaped
        if pid == 0:
            return reaped
        reaped.append((pid, status))


def run(argv, timeout=DEFAULT_TIMEOUT, env=None, grace=0.0):
    """Run argv with a deadline; return CompletedProcess with text output.

    Output goes to temporary files rather than pipes, so a leftover process
    that inherited stdout/stderr cannot delay the check: the group is
    inspected as soon as the direct child exits.

    grace: seconds to keep polling for group members after the direct child
    exits. A process that was SIGKILLed when its parent died (for example via
    PR_SET_PDEATHSIG) needs a moment to finish exiting. Zombies never count
    as live: they have terminated and are only awaiting reaping by whichever
    process adopted them. Anything still alive after the grace period is a
    surviving orphan, and the run fails.
    The result carries elapsed_s (client run time) and group_empty_s (time
    from the client's exit until no live group member remained).
    """
    with tempfile.TemporaryFile('w+') as out, tempfile.TemporaryFile('w+') as err:
        start = time.monotonic()
        p = subprocess.Popen(argv, stdout=out, stderr=err, env=env,
                             start_new_session=True)
        try:
            p.wait(timeout=timeout)
            exited = time.monotonic()
        except subprocess.TimeoutExpired:
            _kill_group(p.pid)
            p.wait()
            err.seek(0)
            raise AssertionError(f'timed out after {timeout}s; process group '
                                 f'killed: {argv}\n{err.read()}')
        leftovers = _live_group_members(p.pid)
        while leftovers and time.monotonic() - exited < grace:
            time.sleep(0.001)
            leftovers = _live_group_members(p.pid)
        group_empty = time.monotonic()
        if leftovers:
            _kill_group(p.pid)
            raise AssertionError(f'process(es) {leftovers} outlived {argv}')
        out.seek(0)
        err.seek(0)
        stdout, stderr = out.read(), err.read()
    for marker in SANITIZER_MARKERS:
        assert marker not in stderr, f'sanitizer report from {argv}:\n{stderr}'
    result = subprocess.CompletedProcess(argv, p.returncode, stdout, stderr)
    result.elapsed_s = exited - start
    result.group_empty_s = group_empty - exited
    # time.monotonic() is CLOCK_MONOTONIC on Linux, the clock used by the
    # fault markers, so these can be compared with marker timestamps.
    result.exited_mono_ns = int(exited * 1e9)
    result.group_empty_mono_ns = int(group_empty * 1e9)
    return result
