#!/usr/bin/env python3
"""RelayBench experiment runner (Linux, Python standard library only).

Commands
  plan CONFIG [--results-dir DIR] [--campaign-id ID]
        Create a new campaign directory (never reuses one) containing
        manifest.json (configuration, hashes, environment) and plan.json (the
        complete, ordered execution plan).
  run CAMPAIGN [--retry-failed] [--max-runs N]
        Execute the planned runs that are missing, sequentially. It is safe
        to re-run after an interruption. Completed runs are re-validated and
        skipped. Failed runs are kept, and re-executed only with
        --retry-failed (the failed attempt is archived first).
  start CONFIG [...]       plan + run
  validate CAMPAIGN        Re-validate every completed run against the plan.
  summarize CAMPAIGN       Write summary.csv (per run and size) and
                           aggregate.csv (cross-run medians and ranges).
  status CAMPAIGN          Count planned / ok / failed / missing runs.

Each run executes in its own process group under a timeout that is
independent of ipcbench's own peer-failure handling. Its output goes to a
regular file in a runner-owned directory. A run is accepted only if the
process exited 0, the CSV matches the plan exactly, the effective affinity
matches the request, and no process of its group survived.

Percentiles use the nearest-rank convention: the p-th percentile of n sorted
values is the value at 1-based rank ceil(p/100 * n). Throughput (decimal
MB/s) = bytes * n * 1000 / sum(latency_ns).
"""
import argparse
import csv
import datetime
import hashlib
import json
import os
import random
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from fractions import Fraction

RUNNER_VERSION = 1
COLUMNS = ['transport', 'workload', 'bytes', 'slot_bytes', 'sample', 'latency_ns']
TRANSPORTS = ('pipe', 'shm', 'socket')
WORKLOADS = ('handoff', 'copy', 'crc')
PERCENTILES = (('p50', Fraction(50)), ('p90', Fraction(90)), ('p99', Fraction(99)),
               ('p999', Fraction(999, 10)))
UNAVAILABLE = 'unavailable'
CALLER_KEYS = ('RB_GIT_SHA', 'RB_GIT_DIRTY', 'RB_IMAGE', 'RB_IMAGE_ID', 'RB_BASE_DIGEST',
               'RB_HOST_ARCH', 'RB_ENV_DESCRIPTION')


class RunnerError(Exception):
    """A configuration, plan or campaign problem (never a silent skip)."""


class ValidationError(Exception):
    """A run's output or metadata does not match its plan."""


# ---------------------------------------------------------------- utilities

def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def write_json_atomic(path, data):
    tmp = f'{path}.tmp.{os.getpid()}'
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_json(path):
    with open(path) as f:
        return json.load(f)


def read_text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return UNAVAILABLE


def command(argv):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return UNAVAILABLE
    return p.stdout.strip() if p.returncode == 0 else UNAVAILABLE


def parse_cpu_list(text):
    cpus = set()
    for part in text.split(','):
        if '-' in part:
            a, b = part.split('-')
            cpus.update(range(int(a), int(b) + 1))
        elif part:
            cpus.add(int(part))
    return cpus


def format_cpu_list(cpus):
    cpus, out, i = sorted(cpus), [], 0
    while i < len(cpus):
        j = i
        while j + 1 < len(cpus) and cpus[j + 1] == cpus[j] + 1:
            j += 1
        out.append(str(cpus[i]) if i == j else f'{cpus[i]}-{cpus[j]}')
        i = j + 1
    return ','.join(out)


# ------------------------------------------------------------ configuration

def expand_sizes(spec):
    if isinstance(spec, list):
        sizes = spec
    elif isinstance(spec, str) and re.fullmatch(r'pow2:\d+:\d+', spec):
        lo, hi = map(int, spec.split(':')[1:])
        sizes, n = [], lo
        while n <= hi:
            sizes.append(n)
            n *= 2
    else:
        raise RunnerError(f'invalid sizes {spec!r} (list or "pow2:LO:HI")')
    if not sizes or any(not isinstance(n, int) or n < 1 or n > 16 << 20 for n in sizes):
        raise RunnerError(f'invalid sizes {spec!r}')
    return sizes


def resolve_affinity(spec, allowed):
    """Return (client_cpu, service_cpu, label), or (None, None, reason) when
    the environment cannot support an "auto" placement. Explicit CPUs
    outside the allowed set are configuration errors."""
    cpus = sorted(allowed)
    if spec == 'unpinned':
        return -1, -1, 'unpinned'
    m = re.fullmatch(r'same:(auto|\d+)', spec)
    if m:
        if m.group(1) == 'auto':
            c = cpus[1] if len(cpus) > 1 else cpus[0]
        else:
            c = int(m.group(1))
            if c not in allowed:
                raise RunnerError(f'affinity {spec}: CPU {c} not in allowed set '
                                  f'{format_cpu_list(allowed)}')
        return c, c, f'same-{c}'
    m = re.fullmatch(r'diff:(auto|\d+,\d+)', spec)
    if m:
        if m.group(1) == 'auto':
            if len(cpus) < 2:
                return None, None, f'needs 2 allowed CPUs, have {format_cpu_list(allowed)}'
            a, b = (cpus[1], cpus[2]) if len(cpus) > 2 else (cpus[0], cpus[1])
        else:
            a, b = map(int, m.group(1).split(','))
            if a == b:
                raise RunnerError(f'affinity {spec}: CPUs must differ')
            for c in (a, b):
                if c not in allowed:
                    raise RunnerError(f'affinity {spec}: CPU {c} not in allowed set '
                                      f'{format_cpu_list(allowed)}')
        return a, b, f'diff-{a}-{b}'
    raise RunnerError(f'invalid affinity {spec!r} (unpinned, same:N|auto, diff:A,B|auto)')


def expand_config(cfg, allowed):
    """Configurations (deterministic order) and skipped placements."""
    for key in ('name', 'binary', 'repetitions', 'order_seed', 'payload_seed_base',
                'timeout_s', 'configurations'):
        if key not in cfg:
            raise RunnerError(f'config: missing "{key}"')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,40}', cfg['name']):
        raise RunnerError('config: name must be lowercase letters, digits, hyphens')
    configs, skipped, seen = [], [], set()
    for block in cfg['configurations']:
        unknown = set(block) - {'transports', 'workloads', 'sizes', 'slot_bytes', 'affinity',
                                'samples', 'warmups'}
        if unknown:
            raise RunnerError(f'config: unknown keys {sorted(unknown)}')
        sizes = expand_sizes(block['sizes'])
        samples = block.get('samples', cfg.get('samples'))
        warmups = block.get('warmups', cfg.get('warmups'))
        if not isinstance(samples, int) or not 1 <= samples <= 1000000:
            raise RunnerError('config: samples must be 1..1000000')
        if not isinstance(warmups, int) or not 0 <= warmups <= 1000000:
            raise RunnerError('config: warmups must be 0..1000000')
        slots = block.get('slot_bytes', [262144])
        slots = slots if isinstance(slots, list) else [slots]
        for t in block['transports']:
            if t not in TRANSPORTS:
                raise RunnerError(f'config: unknown transport {t!r}')
            for w in block['workloads']:
                if w not in WORKLOADS:
                    raise RunnerError(f'config: unknown workload {w!r}')
                for slot in (slots if t == 'shm' else [None]):
                    if slot is not None and (not isinstance(slot, int)
                                             or not 1 <= slot <= 16 << 20):
                        raise RunnerError(f'config: invalid slot_bytes {slot!r}')
                    for aff in block.get('affinity', ['unpinned']):
                        ccpu, scpu, label = resolve_affinity(aff, allowed)
                        cid = f'{t}-{w}' + (f'-slot{slot}' if slot else '') + f'-{label}'
                        if ccpu is None:
                            skipped.append({'transport': t, 'workload': w, 'slot_bytes': slot,
                                            'affinity': aff, 'reason': label})
                            continue
                        cid += f'-{len(sizes)}sz{sizes[0]}-{sizes[-1]}'
                        if cid in seen:
                            raise RunnerError(f'config: duplicate configuration {cid}')
                        seen.add(cid)
                        configs.append({'config_id': cid, 'transport': t, 'workload': w,
                                        'slot_bytes': slot, 'sizes': sizes,
                                        'samples': samples, 'warmups': warmups,
                                        'affinity': aff, 'client_cpu': ccpu,
                                        'service_cpu': scpu})
    if not configs:
        raise RunnerError('config: no runnable configurations')
    return configs, skipped


def run_argv(binary, conf, payload_seed, output):
    argv = [binary, '--sizes', ','.join(map(str, conf['sizes'])), '--seed', str(payload_seed)]
    if conf['slot_bytes'] is not None:
        argv += ['--slot-size', str(conf['slot_bytes'])]
    if conf['client_cpu'] >= 0:
        argv += ['--client-cpu', str(conf['client_cpu'])]
    if conf['service_cpu'] >= 0:
        argv += ['--service-cpu', str(conf['service_cpu'])]
    return argv + [conf['transport'], conf['workload'], str(conf['samples']),
                   str(conf['warmups']), output]


# -------------------------------------------------------------- environment

def environment():
    u = os.uname()
    env = {
        'note': 'Values are measured inside the execution environment unless listed '
                'under supplied_by_caller. Unavailable items are marked "unavailable".',
        'kernel': {'sysname': u.sysname, 'release': u.release, 'version': u.version},
        'machine': u.machine,
        'distribution': UNAVAILABLE,
        'compiler': command(['cc', '--version']).splitlines()[0]
        if command(['cc', '--version']) != UNAVAILABLE else UNAVAILABLE,
        'build_flags': command(['make', '-s', 'print-build-flags']),
        'python': sys.version.split()[0],
        'packages': {},
        'cpu': {
            'os_cpu_count': os.cpu_count(),
            'online': read_text('/sys/devices/system/cpu/online'),
            'allowed_affinity': format_cpu_list(os.sched_getaffinity(0)),
            'cpuinfo_processors': UNAVAILABLE,
            'cpuinfo_identifiers': UNAVAILABLE,
        },
        'cgroup': {k: read_text(f'/sys/fs/cgroup/{k}')
                   for k in ('cpu.max', 'cpuset.cpus.effective', 'memory.max')},
        'memory_total': UNAVAILABLE,
        'clocksource': read_text('/sys/devices/system/clocksource/clocksource0/'
                                 'current_clocksource'),
        'sysctl': {k: read_text(f'/proc/sys/{k}') for k in (
            'fs/pipe-max-size', 'net/core/rmem_default', 'net/core/wmem_default',
            'net/core/rmem_max', 'net/core/wmem_max', 'kernel/sched_autogroup_enabled')},
        'supplied_by_caller': {k: os.environ.get(k, UNAVAILABLE) for k in CALLER_KEYS},
    }
    for line in read_text('/etc/os-release').splitlines():
        if line.startswith('PRETTY_NAME='):
            env['distribution'] = line.split('=', 1)[1].strip('"')
    try:
        with open('/proc/cpuinfo') as f:
            info = f.read()
        env['cpu']['cpuinfo_processors'] = len(re.findall(r'^processor\s*:', info, re.M))
        ids = sorted(set(re.findall(r'^(model name|CPU implementer|CPU part|CPU variant)'
                                    r'\s*:\s*(.+)$', info, re.M)))
        env['cpu']['cpuinfo_identifiers'] = [f'{k}: {v}' for k, v in ids] or UNAVAILABLE
    except OSError:
        pass
    m = re.search(r'^MemTotal:\s*(.+)$', read_text('/proc/meminfo'), re.M)
    if m:
        env['memory_total'] = m.group(1)
    pk = command(['dpkg-query', '-W', '-f', '${Package} ${Version}\\n', 'gcc', 'gcc-12',
                  'gcc-11', 'libc6', 'libc6-dev', 'make', 'python3', 'binutils'])
    if pk != UNAVAILABLE:
        env['packages'] = dict(line.split(' ', 1) for line in pk.splitlines() if ' ' in line)
    return env


def source_hashes():
    files = sorted([os.path.join(d, f) for d in ('src', 'include') if os.path.isdir(d)
                    for f in os.listdir(d)] + ['Makefile'])
    return {f: sha256_file(f) for f in files if os.path.isfile(f)}


# ---------------------------------------------------------------- planning

def plan(config_path, results_dir, campaign_id=None):
    with open(config_path) as f:
        cfg = json.load(f)
    allowed = os.sched_getaffinity(0)
    configs, skipped = expand_config(cfg, allowed)
    binary = cfg['binary']
    if not os.path.isfile(binary) or not os.access(binary, os.X_OK):
        raise RunnerError(f'binary {binary} not found or not executable')
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    campaign_id = campaign_id or f'{cfg["name"]}-{stamp}-{secrets.token_hex(3)}'
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', campaign_id):
        raise RunnerError('invalid campaign id')
    os.makedirs(results_dir, exist_ok=True)
    cdir = os.path.join(results_dir, campaign_id)
    try:
        os.mkdir(cdir)                       # never reuse an existing campaign
    except FileExistsError:
        raise RunnerError(f'campaign directory {cdir} already exists; refusing to overwrite')
    os.mkdir(os.path.join(cdir, 'runs'))
    runs = []
    for rep in range(1, cfg['repetitions'] + 1):
        order = list(configs)
        random.Random(f'{cfg["order_seed"]}:{rep}').shuffle(order)
        payload_seed = cfg['payload_seed_base'] + rep    # matched within a repetition
        for i, conf in enumerate(order):
            run_id = f'r{rep:02d}-{i:03d}-{conf["config_id"]}'
            runs.append({'run_id': run_id, 'repetition': rep, 'position': i,
                         'payload_seed': payload_seed, **conf,
                         'argv': run_argv(binary, conf, payload_seed,
                                          os.path.join(cdir, 'runs', run_id, 'output.csv'))})
    manifest = {
        'campaign_id': campaign_id, 'created_utc': utc_now(), 'runner_version': RUNNER_VERSION,
        'config': cfg, 'config_sha256': sha256_file(config_path),
        'runner_sha256': sha256_file(os.path.abspath(__file__)),
        'binary': binary, 'binary_sha256': sha256_file(binary),
        'source_sha256': source_hashes(), 'environment': environment(),
        'skipped_configurations': skipped, 'planned_runs': len(runs),
        'percentile_convention': 'nearest rank: value at 1-based rank ceil(p/100*n)',
        'throughput_definition': 'decimal MB/s = bytes * n * 1000 / sum(latency_ns)',
    }
    write_json_atomic(os.path.join(cdir, 'manifest.json'), manifest)
    write_json_atomic(os.path.join(cdir, 'plan.json'),
                      {'campaign_id': campaign_id, 'runs': runs})
    print(f'planned {len(runs)} runs ({len(configs)} configurations x {cfg["repetitions"]} '
          f'repetitions, {len(skipped)} skipped) in {cdir}')
    return cdir


# -------------------------------------------------------------- validation

def validate_csv(path, run):
    """Return (rows, per-size latency lists); raise ValidationError."""
    if not os.path.isfile(path) or os.path.islink(path):
        raise ValidationError('output.csv missing or not a regular file')
    with open(path, newline='') as f:
        text = f.read()
    if not text.endswith('\n'):
        raise ValidationError('output.csv does not end with a newline (truncated?)')
    lines = text.split('\n')[:-1]
    if not lines or lines[0] != ','.join(COLUMNS):
        raise ValidationError(f'unexpected CSV header {lines[0] if lines else ""!r}')
    slot = '' if run['slot_bytes'] is None else str(run['slot_bytes'])
    n = run['samples']
    expected_rows = len(run['sizes']) * n
    if len(lines) - 1 != expected_rows:
        raise ValidationError(f'expected {expected_rows} data rows, found {len(lines) - 1}')
    lat = {}
    for i, line in enumerate(lines[1:]):
        fields = line.split(',')
        if len(fields) != len(COLUMNS):
            raise ValidationError(f'row {i + 2}: {len(fields)} fields')
        t, w, b, s, idx, ns = fields
        size = run['sizes'][i // n]
        if t != run['transport'] or w != run['workload']:
            raise ValidationError(f'row {i + 2}: transport/workload {t}/{w} not planned')
        if b != str(size) or s != slot:
            raise ValidationError(f'row {i + 2}: bytes/slot {b}/{s!r}, expected {size}/{slot!r}')
        if idx != str(i % n):
            raise ValidationError(f'row {i + 2}: sample index {idx}, expected {i % n} '
                                  '(missing or duplicate observation)')
        if not re.fullmatch(r'[1-9][0-9]*', ns):
            raise ValidationError(f'row {i + 2}: invalid latency {ns!r}')
        lat.setdefault(size, []).append(int(ns))
    return expected_rows, lat


def parse_facts(stderr):
    facts = {}
    for key in ('request_pipe_bytes', 'socket_client_so_sndbuf', 'socket_client_so_rcvbuf',
                'socket_service_so_sndbuf', 'socket_service_so_rcvbuf', 'shm_slot_bytes',
                'shm_mapping_bytes', 'client_affinity', 'supervisor_affinity',
                'service_affinity', 'allowed_cpus'):
        m = re.search(rf'(?:^|\s){key}=(\S+)', stderr, re.M)
        facts[key] = m.group(1) if m else UNAVAILABLE
    m = re.search(r'^\S+: verified .*$', stderr, re.M)
    facts['summary_line'] = m.group(0) if m else UNAVAILABLE
    return facts


def check_affinity(run, facts):
    allowed = facts['allowed_cpus']
    want_c = str(run['client_cpu']) if run['client_cpu'] >= 0 else allowed
    want_s = str(run['service_cpu']) if run['service_cpu'] >= 0 else allowed
    for key, want in (('client_affinity', want_c), ('supervisor_affinity', want_c),
                      ('service_affinity', want_s)):
        if facts[key] == UNAVAILABLE or facts[key] != want:
            raise ValidationError(f'effective {key}={facts[key]}, expected {want}')
    if run['transport'] == 'shm' and facts['shm_slot_bytes'] != str(run['slot_bytes']):
        raise ValidationError(f'shm_slot_bytes={facts["shm_slot_bytes"]}, '
                              f'expected {run["slot_bytes"]}')


def validate_completed(cdir, run):
    rdir = os.path.join(cdir, 'runs', run['run_id'])
    meta_path = os.path.join(rdir, 'meta.json')
    if not os.path.isfile(meta_path):
        raise ValidationError('meta.json missing')
    meta = read_json(meta_path)
    if meta.get('status') != 'ok':
        raise ValidationError(f'status {meta.get("status")}')
    # Every run must come from the campaign's binary. Applies equally to
    # campaigns created before this check existed: their meta.json files
    # already record binary_sha256.
    manifest = read_json(os.path.join(cdir, 'manifest.json'))
    if meta.get('binary_sha256') != manifest.get('binary_sha256'):
        raise ValidationError('run binary_sha256 does not match the campaign manifest')
    for key in ('run_id', 'argv', 'payload_seed', 'sizes', 'samples', 'warmups',
                'transport', 'workload', 'slot_bytes', 'client_cpu', 'service_cpu'):
        if meta.get('plan', {}).get(key) != run[key]:
            raise ValidationError(f'meta.json plan field {key!r} does not match plan.json')
    csv_path = os.path.join(rdir, 'output.csv')
    if not os.path.isfile(csv_path) or sha256_file(csv_path) != meta.get('csv_sha256'):
        raise ValidationError('output.csv checksum does not match meta.json')
    if meta.get('exit_status') != 0:
        raise ValidationError('recorded exit status is not 0')
    validate_csv(csv_path, run)
    leftovers = [n for n in os.listdir(rdir) if '.partial.' in n]
    if leftovers:
        raise ValidationError(f'unresolved partial output {leftovers}')
    return meta


# --------------------------------------------------------------- execution

def live_group_members(pgid):
    members = []
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        try:
            with open(f'/proc/{name}/stat') as f:
                stat = f.read()
        except OSError:
            continue
        fields = stat[stat.rindex(')') + 2:].split()
        if int(fields[2]) == pgid and fields[0] != 'Z':
            members.append(int(name))
    return members


def kill_group_and_wait(pgid, timeout=5.0):
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + timeout
    while live_group_members(pgid) and time.monotonic() < deadline:
        time.sleep(0.01)
    return live_group_members(pgid)


def stats(values, size):
    v = sorted(values)
    n = len(v)
    total = sum(v)
    out = {'bytes': size, 'n': n, 'mean_ns': total / n, 'min_ns': v[0], 'max_ns': v[-1]}
    for name, p in PERCENTILES:
        rank = max(1, -(-(p * n) // 100))          # ceil(p/100 * n), exact
        rank = int(rank)
        out[f'{name}_ns'] = v[rank - 1]
        out[f'{name}_support'] = n - rank + 1      # observations at or above rank
    out['throughput_mb_s'] = size * n * 1000 / total
    return out


def execute(cdir, run, manifest, timeout_s):
    rdir = os.path.join(cdir, 'runs', run['run_id'])
    os.makedirs(rdir, exist_ok=True)
    write_json_atomic(os.path.join(rdir, 'started.json'), {'start_utc': utc_now()})
    meta = {'plan': {k: run[k] for k in run}, 'campaign_id': manifest['campaign_id'],
            'binary_sha256': manifest['binary_sha256'], 'start_utc': utc_now(),
            'timeout_s': timeout_s, 'status': 'failed', 'errors': []}
    out_f = open(os.path.join(rdir, 'stdout.txt'), 'w')
    err_f = open(os.path.join(rdir, 'stderr.txt'), 'w')
    t0 = time.monotonic()
    p = subprocess.Popen(run['argv'], stdout=out_f, stderr=err_f, start_new_session=True)
    timed_out = False
    try:
        p.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        meta['errors'].append(f'timeout after {timeout_s}s; process group killed')
        survivors = kill_group_and_wait(p.pid)
        p.wait()
        if survivors:
            meta['errors'].append(f'processes {survivors} survived SIGKILL')
    duration = time.monotonic() - t0
    # Independent safeguard: nothing in the run's group may outlive it.
    deadline = time.monotonic() + 2.0
    while live_group_members(p.pid) and time.monotonic() < deadline:
        time.sleep(0.005)
    leftovers = live_group_members(p.pid)
    if leftovers:
        meta['errors'].append(f'processes {leftovers} outlived the client; killed')
        kill_group_and_wait(p.pid)
    out_f.close()
    err_f.close()
    meta.update({'end_utc': utc_now(), 'duration_s': duration, 'exit_status': p.returncode,
                 'timed_out': timed_out})
    with open(os.path.join(rdir, 'stderr.txt')) as f:
        stderr = f.read()
    meta['facts'] = parse_facts(stderr)
    csv_path = os.path.join(rdir, 'output.csv')
    if p.returncode != 0 and not timed_out:
        meta['errors'].append(f'ipcbench exited with status {p.returncode}')
    partial = [n for n in os.listdir(rdir) if '.partial.' in n]
    if partial:
        meta['errors'].append(f'partial output left behind: {partial} (not accepted)')
    summary = None
    if not meta['errors']:
        try:
            rows, lat = validate_csv(csv_path, run)
            check_affinity(run, meta['facts'])
            summary = [stats(lat[s], s) for s in run['sizes']]
            meta['rows'] = rows
            meta['csv_sha256'] = sha256_file(csv_path)
            meta['status'] = 'ok'
        except ValidationError as e:
            meta['errors'].append(f'validation: {e}')
    if summary is not None:
        write_json_atomic(os.path.join(rdir, 'summary.json'), summary)
    write_json_atomic(os.path.join(rdir, 'meta.json'), meta)       # written last
    os.unlink(os.path.join(rdir, 'started.json'))
    return meta


def archive(cdir, run_id, label):
    rdir = os.path.join(cdir, 'runs', run_id)
    k = 1
    while os.path.exists(f'{rdir}.{label}-{k}'):
        k += 1
    os.rename(rdir, f'{rdir}.{label}-{k}')
    return f'{run_id}.{label}-{k}'


def run_campaign(cdir, retry_failed=False, max_runs=None):
    manifest = read_json(os.path.join(cdir, 'manifest.json'))
    runs = read_json(os.path.join(cdir, 'plan.json'))['runs']
    if sha256_file(manifest['binary']) != manifest['binary_sha256']:
        raise RunnerError('binary changed since the campaign was planned; refusing to run')
    if source_hashes() != manifest['source_sha256']:
        raise RunnerError('source tree changed since the campaign was planned; refusing to run')
    timeout = manifest['config']['timeout_s']
    executed = ok = failed = skipped_ok = skipped_failed = 0
    log = open(os.path.join(cdir, 'runner.log'), 'a')
    for run in runs:
        rdir = os.path.join(cdir, 'runs', run['run_id'])
        meta_path = os.path.join(rdir, 'meta.json')
        if os.path.isfile(meta_path) and read_json(meta_path).get('status') == 'ok':
            pass                      # re-validated below
        elif os.path.isfile(meta_path) and not retry_failed:
            pass                      # failed, kept as is
        elif max_runs is not None and executed >= max_runs:
            break
        if os.path.isfile(meta_path):
            meta = read_json(meta_path)
            if meta.get('status') == 'ok':
                try:
                    validate_completed(cdir, run)
                    skipped_ok += 1
                    continue
                except ValidationError as e:
                    if not retry_failed:
                        raise RunnerError(f'{run["run_id"]}: completed run fails '
                                          f're-validation ({e}); use --retry-failed to '
                                          'archive it and re-run')
                    name = archive(cdir, run['run_id'], 'invalid')
                    log.write(f'{utc_now()} archived invalid completed run as {name}: {e}\n')
            elif not retry_failed:
                skipped_failed += 1
                continue
            else:
                name = archive(cdir, run['run_id'], 'failed')
                log.write(f'{utc_now()} archived failed attempt as {name}\n')
        elif os.path.isdir(rdir):
            name = archive(cdir, run['run_id'], 'interrupted')
            log.write(f'{utc_now()} archived interrupted attempt as {name}\n')
        meta = execute(cdir, run, manifest, timeout)
        executed += 1
        if meta['status'] == 'ok':
            ok += 1
        else:
            failed += 1
        line = (f'{utc_now()} {run["run_id"]} {meta["status"]} '
                f'{meta["duration_s"]:.2f}s {"; ".join(meta["errors"])}')
        log.write(line + '\n')
        log.flush()
        print(line, flush=True)
    log.close()
    print(f'executed {executed} (ok {ok}, failed {failed}); previously ok {skipped_ok}; '
          f'previously failed and not retried {skipped_failed}')
    return failed


def status(cdir):
    runs = read_json(os.path.join(cdir, 'plan.json'))['runs']
    counts = {'planned': len(runs), 'ok': 0, 'failed': 0, 'missing': 0, 'invalid': 0}
    for run in runs:
        meta_path = os.path.join(cdir, 'runs', run['run_id'], 'meta.json')
        if not os.path.isfile(meta_path):
            counts['missing'] += 1
            continue
        try:
            validate_completed(cdir, run)
            counts['ok'] += 1
        except ValidationError:
            if read_json(meta_path).get('status') == 'ok':
                counts['invalid'] += 1
            else:
                counts['failed'] += 1
    return counts


def summarize(cdir):
    manifest = read_json(os.path.join(cdir, 'manifest.json'))
    runs = read_json(os.path.join(cdir, 'plan.json'))['runs']
    header = ['campaign_id', 'run_id', 'repetition', 'position', 'config_id', 'transport',
              'workload', 'slot_bytes', 'affinity', 'client_cpu', 'service_cpu',
              'payload_seed', 'bytes', 'chunks', 'n', 'mean_ns', 'min_ns', 'p50_ns',
              'p90_ns', 'p99_ns', 'p999_ns', 'p999_support', 'max_ns', 'throughput_mb_s']
    per_config = {}
    rows = 0
    with open(os.path.join(cdir, 'summary.csv.tmp'), 'w', newline='') as f:
        wr = csv.writer(f)
        wr.writerow(header)
        for run in runs:
            try:
                validate_completed(cdir, run)
            except ValidationError:
                continue
            summary = read_json(os.path.join(cdir, 'runs', run['run_id'], 'summary.json'))
            for st in summary:
                chunks = (-(-st['bytes'] // run['slot_bytes'])) if run['slot_bytes'] else ''
                wr.writerow([manifest['campaign_id'], run['run_id'], run['repetition'],
                             run['position'], run['config_id'], run['transport'],
                             run['workload'], run['slot_bytes'] or '', run['affinity'],
                             run['client_cpu'], run['service_cpu'], run['payload_seed'],
                             st['bytes'], chunks, st['n'], f'{st["mean_ns"]:.1f}',
                             st['min_ns'], st['p50_ns'], st['p90_ns'], st['p99_ns'],
                             st['p999_ns'], st['p999_support'], st['max_ns'],
                             f'{st["throughput_mb_s"]:.3f}'])
                rows += 1
                per_config.setdefault((run['config_id'], st['bytes']), []).append((run, st))
    os.replace(os.path.join(cdir, 'summary.csv.tmp'), os.path.join(cdir, 'summary.csv'))

    def med(xs):
        xs = sorted(xs)
        m = len(xs) // 2
        return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2

    with open(os.path.join(cdir, 'aggregate.csv.tmp'), 'w', newline='') as f:
        wr = csv.writer(f)
        wr.writerow(['config_id', 'transport', 'workload', 'slot_bytes', 'affinity', 'bytes',
                     'chunks', 'runs', 'samples_per_run', 'median_of_run_p50_ns',
                     'min_run_p50_ns', 'max_run_p50_ns', 'median_of_run_p99_ns',
                     'min_run_p99_ns', 'max_run_p99_ns', 'median_run_throughput_mb_s',
                     'min_run_throughput_mb_s', 'max_run_throughput_mb_s'])
        for (cid, size), items in sorted(per_config.items(),
                                         key=lambda kv: (kv[0][0], kv[0][1])):
            run = items[0][0]
            p50 = [st['p50_ns'] for _, st in items]
            p99 = [st['p99_ns'] for _, st in items]
            thr = [st['throughput_mb_s'] for _, st in items]
            chunks = (-(-size // run['slot_bytes'])) if run['slot_bytes'] else ''
            wr.writerow([cid, run['transport'], run['workload'], run['slot_bytes'] or '',
                         run['affinity'], size, chunks, len(items), run['samples'],
                         med(p50), min(p50), max(p50), med(p99), min(p99), max(p99),
                         f'{med(thr):.3f}', f'{min(thr):.3f}', f'{max(thr):.3f}'])
    os.replace(os.path.join(cdir, 'aggregate.csv.tmp'), os.path.join(cdir, 'aggregate.csv'))
    print(f'summary.csv: {rows} rows; aggregate.csv: {len(per_config)} rows')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name in ('plan', 'start'):
        sp = sub.add_parser(name)
        sp.add_argument('config')
        sp.add_argument('--results-dir', default='benchmarks/results')
        sp.add_argument('--campaign-id')
        if name == 'start':
            sp.add_argument('--max-runs', type=int)
    sp = sub.add_parser('run')
    sp.add_argument('campaign')
    sp.add_argument('--retry-failed', action='store_true')
    sp.add_argument('--max-runs', type=int)
    for name in ('validate', 'summarize', 'status'):
        sub.add_parser(name).add_argument('campaign')
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'plan':
            plan(a.config, a.results_dir, a.campaign_id)
        elif a.cmd == 'start':
            cdir = plan(a.config, a.results_dir, a.campaign_id)
            return 1 if run_campaign(cdir, max_runs=a.max_runs) else 0
        elif a.cmd == 'run':
            return 1 if run_campaign(a.campaign, a.retry_failed, a.max_runs) else 0
        elif a.cmd == 'status':
            print(json.dumps(status(a.campaign)))
        elif a.cmd == 'validate':
            c = status(a.campaign)
            print(json.dumps(c))
            return 0 if c['ok'] == c['planned'] else 1
        elif a.cmd == 'summarize':
            summarize(a.campaign)
    except RunnerError as e:
        print(f'run_benchmarks: error: {e}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
