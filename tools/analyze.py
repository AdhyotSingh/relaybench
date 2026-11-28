#!/usr/bin/env python3
"""RelayBench final analysis (M6). Python standard library only.

    python3 tools/analyze.py [--results benchmarks/results] [--docs docs]
                             [--package benchmarks/published]

1. Loads exactly one campaign per registered experiment (REGISTRY). Pilots
   and unregistered campaigns are ignored.
2. Re-validates every run with the runner's own checks (exit status,
   checksum, exact CSV/plan match), and also requires:
   - each run's recorded binary_sha256 to equal its campaign's
   - one binary and one source tree across all campaigns
   Anything else is rejected with an error. No partial analysis is
   produced.
3. Recomputes every statistic from the raw CSVs and cross-checks it against
   the runner's summary.json.
4. Writes:
   - docs/results/data/run_stats.csv     one row per run and size
   - docs/results/data/config_stats.csv  cross-run medians and ranges
   - docs/results/generated.md           every table the documentation cites
   - docs/figures/*.svg                  all figures
   - benchmarks/published/               curated, checksummed data package

Statistics: nearest-rank percentiles; p99.9 is reported only where a run has
>= 10,000 samples (>= 11 observations at or above the rank). Throughput
(decimal MB/s) = bytes * n * 1000 / sum(latency_ns). Cross-run values are
the median of the five run-level statistics, with the observed min-max
range. Ranges are NOT confidence intervals, and samples within a run are
not treated as independent repetitions.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_benchmarks as rb  # noqa: E402

# Experiment name -> role. Exactly one campaign per name is analyzed.
REGISTRY = {
    'exp-a': 'A: unpinned transport x workload',
    'exp-a2': 'A2: pinned transport x workload',
    'exp-b': 'B: unpinned slot capacity',
    'exp-b2': 'B2: pinned slot capacity',
    'exp-b-boundary': 'boundary: unpinned',
    'exp-b3': 'B3: pinned boundary',
    'exp-c': 'C: placement (copy)',
    'exp-tail': 'tail: unpinned',
    'exp-tail2': 'tail: pinned',
}
TAIL_MIN_SAMPLES = 10000
TRANSPORTS = ('pipe', 'socket', 'shm')
WORKLOADS = ('handoff', 'copy', 'crc')
PLACEMENT = {'unpinned': 'unpinned', 'same:1': 'same vCPU', 'diff:1,2': 'different vCPUs',
             'same:auto': 'same vCPU', 'diff:auto': 'different vCPUs'}


class AnalysisError(Exception):
    pass


def median(xs):
    xs = sorted(xs)
    if not xs:
        raise AnalysisError('median of empty list')
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


def sha256(path):
    return rb.sha256_file(path)


# ------------------------------------------------------------------ loading

def find_campaigns(results, registry):
    found = {}
    for d in sorted(os.listdir(results)):
        path = os.path.join(results, d)
        if not os.path.isfile(os.path.join(path, 'manifest.json')):
            continue
        name = rb.read_json(os.path.join(path, 'manifest.json'))['config']['name']
        if name not in registry:
            continue                         # pilots and unregistered campaigns
        if name in found:
            raise AnalysisError(f'two campaigns for {name}: {found[name]} and {path}')
        found[name] = path
    missing = set(registry) - set(found)
    if missing:
        raise AnalysisError(f'missing campaigns: {sorted(missing)}')
    return found


def load(results='benchmarks/results', registry=REGISTRY):
    """Return (campaigns, runs). Raises AnalysisError on any inconsistency."""
    campaigns, runs = {}, []
    binary = source = None
    for name, cdir in find_campaigns(results, registry).items():
        man = rb.read_json(os.path.join(cdir, 'manifest.json'))
        plan = rb.read_json(os.path.join(cdir, 'plan.json'))['runs']
        if binary is None:
            binary, source = man['binary_sha256'], man['source_sha256']
        if man['binary_sha256'] != binary or man['source_sha256'] != source:
            raise AnalysisError(f'{name}: built from a different binary/source; '
                                'incompatible campaigns cannot be combined')
        for run in plan:
            try:
                meta = rb.validate_completed(cdir, run)
            except rb.ValidationError as e:
                raise AnalysisError(f'{name}/{run["run_id"]}: {e}')
            if meta.get('binary_sha256') != man['binary_sha256']:
                raise AnalysisError(f'{name}/{run["run_id"]}: run binary differs from campaign')
            _, lat = rb.validate_csv(os.path.join(cdir, 'runs', run['run_id'], 'output.csv'), run)
            summary = rb.read_json(os.path.join(cdir, 'runs', run['run_id'], 'summary.json'))
            for size, st_ref in zip(run['sizes'], summary):
                st = rb.stats(lat[size], size)
                for k in ('n', 'min_ns', 'max_ns', 'p50_ns', 'p90_ns', 'p99_ns', 'p999_ns'):
                    if st[k] != st_ref[k]:
                        raise AnalysisError(f'{name}/{run["run_id"]}/{size}: {k} recomputed '
                                            f'{st[k]} != summary {st_ref[k]}')
                runs.append({'experiment': name, 'campaign_id': man['campaign_id'],
                             'run_id': run['run_id'], 'repetition': run['repetition'],
                             'transport': run['transport'], 'workload': run['workload'],
                             'slot': run['slot_bytes'], 'affinity': run['affinity'],
                             'placement': PLACEMENT[run['affinity']], 'bytes': size,
                             'samples': run['samples'], **st,
                             '_raw': (cdir, run) if name.startswith('exp-tail') else None})
        campaigns[name] = {'dir': cdir, 'manifest': man, 'runs': len(plan)}
    return campaigns, runs


# ---------------------------------------------------------------- selection

def select(runs, **kw):
    out = [r for r in runs if all(r[k] == v for k, v in kw.items())]
    return sorted(out, key=lambda r: r['repetition'])


def config_stat(runs, key):
    vals = [r[key] for r in runs]
    return median(vals), min(vals), max(vals)


def fmt_us(ns):
    us = ns / 1000
    return f'{us:.0f}' if us >= 100 else f'{us:.1f}' if us >= 10 else f'{us:.2f}'


def fmt_mbs(x):
    return f'{x:,.0f}'


# ------------------------------------------------------------------- SVG

PALETTE = {'pipe': '#2c6fbb', 'socket': '#d1601a', 'shm': '#1a9e77'}
PLACE_STYLE = {'unpinned': '#7a7a7a', 'same vCPU': '#1a1a1a', 'different vCPUs': '#b8336a'}


class Svg:
    def __init__(self, w, h, title):
        self.w, self.h, self.items = w, h, []
        self.text(w / 2, 22, title, size=15, anchor='middle', weight='600')

    def add(self, s):
        self.items.append(s)

    def text(self, x, y, s, size=11, anchor='start', weight='400', color='#222', rotate=None):
        s = s.replace('&', '&amp;').replace('<', '&lt;')
        tr = f' transform="rotate({rotate} {x:.1f} {y:.1f})"' if rotate else ''
        self.add(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" '
                 f'font-weight="{weight}" fill="{color}"{tr}>{s}</text>')

    def line(self, pts, color, width=1.6, dash=None, opacity=1):
        d = ' '.join(f'{x:.1f},{y:.1f}' for x, y in pts)
        da = f' stroke-dasharray="{dash}"' if dash else ''
        self.add(f'<polyline points="{d}" fill="none" stroke="{color}" stroke-width="{width}" '
                 f'stroke-opacity="{opacity}"{da}/>')

    def poly(self, pts, color, opacity=0.18):
        d = ' '.join(f'{x:.1f},{y:.1f}' for x, y in pts)
        self.add(f'<polygon points="{d}" fill="{color}" fill-opacity="{opacity}" stroke="none"/>')

    def dot(self, x, y, color, r=3.2, hollow=False):
        fill = 'white' if hollow else color
        self.add(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{fill}" stroke="{color}" '
                 f'stroke-width="1.3"/>')

    def save(self, path):
        with open(path, 'w') as f:
            f.write(f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
                    f'viewBox="0 0 {self.w} {self.h}" font-family="Helvetica, Arial, sans-serif">\n'
                    f'<rect width="100%" height="100%" fill="white"/>\n')
            f.write('\n'.join(self.items))
            f.write('\n</svg>\n')


class Axes:
    """A panel with log or linear axes mapped into a pixel box."""

    def __init__(self, svg, box, xr, yr, xlog=True, ylog=True, title='', xlabel='', ylabel=''):
        self.svg, (self.x0, self.y0, self.x1, self.y1) = svg, box
        self.xr, self.yr, self.xlog, self.ylog = xr, yr, xlog, ylog
        svg.add(f'<rect x="{self.x0}" y="{self.y0}" width="{self.x1 - self.x0}" '
                f'height="{self.y1 - self.y0}" fill="none" stroke="#999" stroke-width="0.8"/>')
        if title:
            svg.text((self.x0 + self.x1) / 2, self.y0 - 7, title, size=12, anchor='middle',
                     weight='600')
        if xlabel:
            svg.text((self.x0 + self.x1) / 2, self.y1 + 34, xlabel, anchor='middle')
        if ylabel:
            svg.text(self.x0 - 46, (self.y0 + self.y1) / 2, ylabel, anchor='middle', rotate=-90)

    def _f(self, v, r, log):
        a, b = (math.log10(r[0]), math.log10(r[1])) if log else r
        v = math.log10(v) if log else v
        return (v - a) / (b - a)

    def X(self, v):
        return self.x0 + self._f(v, self.xr, self.xlog) * (self.x1 - self.x0)

    def Y(self, v):
        return self.y1 - self._f(v, self.yr, self.ylog) * (self.y1 - self.y0)

    def xticks(self, ticks):
        for v, lab in ticks:
            x = self.X(v)
            self.svg.add(f'<line x1="{x:.1f}" y1="{self.y1}" x2="{x:.1f}" y2="{self.y1 + 4}" '
                         'stroke="#666"/>')
            self.svg.text(x, self.y1 + 16, lab, size=10, anchor='middle')

    def yticks(self, ticks, grid=True):
        for v, lab in ticks:
            y = self.Y(v)
            if grid:
                self.svg.add(f'<line x1="{self.x0}" y1="{y:.1f}" x2="{self.x1}" y2="{y:.1f}" '
                             'stroke="#e4e4e4" stroke-width="0.8"/>')
            self.svg.text(self.x0 - 5, y + 3.5, lab, size=10, anchor='end')


def size_label(n):
    return f'{n // (1 << 20)} MiB' if n >= 1 << 20 else f'{n // 1024} KiB' if n >= 1024 else f'{n} B'


SIZE_TICKS = [(1, '1 B'), (16, '16 B'), (256, '256 B'), (4096, '4 KiB'), (65536, '64 KiB'),
              (1 << 20, '1 MiB')]


def log_ticks(lo, hi, unit):
    out, e = [], math.floor(math.log10(lo))
    while 10 ** e <= hi:
        for m in (1, 3):
            v = m * 10 ** e
            if lo <= v <= hi:
                out.append((v, f'{v:g}{unit}'))
        e += 1
    return out


def legend(svg, x, y, entries, horizontal=False):
    for i, (label, color, kind) in enumerate(entries):
        if horizontal:
            x, yy = x + (175 if i else 0), y
        else:
            yy = y + i * 16
        if kind == 'line':
            svg.line([(x, yy - 4), (x + 18, yy - 4)], color, 2.2)
        elif kind == 'dash':
            svg.line([(x, yy - 4), (x + 18, yy - 4)], color, 2.2, dash='5,3')
        else:
            svg.dot(x + 9, yy - 4, color, hollow=(kind == 'hollow'))
        svg.text(x + 24, yy, label, size=10.5)


# --------------------------------------------------------------- figures

def fig_regimes(runs, path):
    """Run-level p50 at 64 B and 64 KiB: unpinned (A) vs pinned references (A2)."""
    svg = Svg(980, 505, 'Run-level median latency: unpinned runs vs pinned references')
    for p, size in enumerate((64, 65536)):
        ax = Axes(svg, (80 + p * 460, 60, 500 + p * 460, 380), (0.5, 9.5), (2, 200),
                  xlog=False, title=f'{size_label(size)} messages',
                  ylabel='per-run p50 latency (µs)' if p == 0 else '')
        ax.yticks(log_ticks(2, 200, ''))
        for i, (t, w) in enumerate((t, w) for t in TRANSPORTS for w in WORKLOADS):
            x = i + 1
            svg.text(ax.X(x), 395, w, size=9.5, anchor='end', rotate=-35)
            for j, (exp, place, color, hollow) in enumerate(
                    (('exp-a', 'unpinned', PLACE_STYLE['unpinned'], False),
                     ('exp-a2', 'same vCPU', PLACE_STYLE['same vCPU'], False),
                     ('exp-a2', 'different vCPUs', PLACE_STYLE['different vCPUs'], True))):
                for r in select(runs, experiment=exp, transport=t, workload=w, bytes=size,
                                placement=place):
                    svg.dot(ax.X(x - 0.25 + 0.25 * j), ax.Y(r['p50_ns'] / 1000), color,
                            r=2.8, hollow=hollow)
        for k, t in enumerate(TRANSPORTS):
            svg.text(ax.X(2 + 3 * k), 440, t, size=11, anchor='middle', weight='600',
                     color=PALETTE[t])
            if k:
                xx = ax.X(0.5 + 3 * k)
                svg.add(f'<line x1="{xx:.1f}" y1="60" x2="{xx:.1f}" y2="380" stroke="#ccc"/>')
    legend(svg, 80, 470, [('unpinned (Exp. A)', PLACE_STYLE['unpinned'], 'dot'),
                          ('same vCPU (A2)', PLACE_STYLE['same vCPU'], 'dot'),
                          ('different vCPUs (A2)', PLACE_STYLE['different vCPUs'], 'hollow')],
           horizontal=True)
    svg.text(80, 492, 'Each point is one independent run (5 per placement). Unpinned placement '
             'was not measured; points are observed latency regimes only.', size=9.5,
             color='#555')
    svg.save(path)


def fig_lines(runs, path, metric, title, ylabel, yr, unit):
    svg = Svg(980, 440, title)
    for p, place in enumerate(('same vCPU', 'different vCPUs')):
        ax = Axes(svg, (80 + p * 460, 55, 500 + p * 460, 370), (1, 1 << 20), yr,
                  title=f'{place} (Exp. A2, copy workload)', xlabel='message size',
                  ylabel=ylabel if p == 0 else '')
        ax.xticks(SIZE_TICKS)
        ax.yticks(log_ticks(yr[0], yr[1], unit))
        for t in TRANSPORTS:
            pts, lo, hi = [], [], []
            for size in [2 ** k for k in range(21)]:
                rs = select(runs, experiment='exp-a2', transport=t, workload='copy',
                            bytes=size, placement=place)
                med, mn, mx = config_stat(rs, metric)
                f = 1 / 1000 if metric != 'throughput_mb_s' else 1
                pts.append((ax.X(size), ax.Y(med * f)))
                lo.append((ax.X(size), ax.Y(mn * f)))
                hi.append((ax.X(size), ax.Y(mx * f)))
            svg.poly(lo + hi[::-1], PALETTE[t])
            svg.line(pts, PALETTE[t], 2)
    legend(svg, 100, 80, [(t, PALETTE[t], 'line') for t in TRANSPORTS])
    svg.text(80, 430, 'Line: median of 5 per-run values. Band: observed min-max across runs '
             '(not a confidence interval).', size=9.5, color='#555')
    svg.save(path)


def fig_capacity(runs, path):
    svg = Svg(980, 470, 'Shared memory, 1 MiB message: per-run p50 vs slot capacity (Exp. B2)')
    slots = [4096, 16384, 65536, 262144, 1048576]
    for p, w in enumerate(WORKLOADS):
        ax = Axes(svg, (70 + p * 310, 55, 330 + p * 310, 350), (3000, 1.5e6), (30, 15000),
                  title=f'{w}', ylabel='p50 latency (µs)' if p == 0 else '')
        svg.text(200 + p * 310, 400, 'slot capacity (chunks per message)', anchor='middle')
        ax.xticks([(s, f'{size_label(s)}') for s in slots])
        for s in slots:
            svg.text(ax.X(s), 379, f'({-(-(1 << 20) // s)})', size=9, anchor='middle',
                     color='#666')
        ax.yticks(log_ticks(30, 15000, ''))
        for place, dash in (('same vCPU', None), ('different vCPUs', '5,3')):
            color = PLACE_STYLE[place]
            pts = []
            for s in slots:
                rs = select(runs, experiment='exp-b2', workload=w, slot=s, placement=place)
                for r in rs:
                    svg.dot(ax.X(s), ax.Y(r['p50_ns'] / 1000), color, r=2.2,
                            hollow=place != 'same vCPU')
                pts.append((ax.X(s), ax.Y(config_stat(rs, 'p50_ns')[0] / 1000)))
            svg.line(pts, color, 1.8, dash=dash)
    legend(svg, 70, 430, [('same vCPU', PLACE_STYLE['same vCPU'], 'line'),
                          ('different vCPUs', PLACE_STYLE['different vCPUs'], 'dash')],
           horizontal=True)
    svg.text(70, 455, 'Points: individual runs; lines: median of 5. Chunk count = '
             'ceil(1 MiB / slot), a protocol quantity, not measured wakeups.', size=9.5,
             color='#555')
    svg.save(path)


def fig_boundary(runs, path):
    svg = Svg(980, 430, 'Shared-memory slot boundary, 64 KiB slot (Exp. B3): per-run p50')
    sizes = [65535, 65536, 65537]
    for p, w in enumerate(WORKLOADS):
        vals = [r['p50_ns'] / 1000 for r in select(runs, experiment='exp-b3', workload=w)]
        lo, hi = min(vals) * 0.8, max(vals) * 1.2
        ax = Axes(svg, (70 + p * 310, 55, 330 + p * 310, 340), (0.5, 3.5), (lo, hi),
                  xlog=False, title=w, ylabel='p50 latency (µs)' if p == 0 else '')
        ax.xticks([(i + 1, f'{s:,} B') for i, s in enumerate(sizes)])
        ax.yticks(log_ticks(lo, hi, ''))
        for place, dx in (('same vCPU', -0.12), ('different vCPUs', 0.12)):
            meds = []
            for i, s in enumerate(sizes):
                rs = select(runs, experiment='exp-b3', workload=w, bytes=s, placement=place)
                for r in rs:
                    svg.dot(ax.X(i + 1 + dx), ax.Y(r['p50_ns'] / 1000), PLACE_STYLE[place],
                            r=2.4, hollow=place != 'same vCPU')
                meds.append((ax.X(i + 1 + dx), ax.Y(config_stat(rs, 'p50_ns')[0] / 1000)))
            svg.line(meds, PLACE_STYLE[place], 1.2, dash=None if place == 'same vCPU' else '4,3')
    legend(svg, 70, 390, [('same vCPU', PLACE_STYLE['same vCPU'], 'dot'),
                          ('different vCPUs', PLACE_STYLE['different vCPUs'], 'hollow')],
           horizontal=True)
    svg.text(70, 418, '65,537 B needs a second slot handoff (2 chunks); 65,535 and 65,536 B '
             'need one. Points: individual runs; lines join medians.', size=9.5, color='#555')
    svg.save(path)


def fig_ccdf(runs, path):
    svg = Svg(980, 430, 'Within-run latency distribution, 64 B copy, 10,000 samples per run '
              '(Exp. tail2)')
    for p, place in enumerate(('same vCPU', 'different vCPUs')):
        ax = Axes(svg, (80 + p * 460, 55, 500 + p * 460, 360), (2, 300), (1e-4, 1),
                  title=place, xlabel='latency (µs)',
                  ylabel='P(latency > x)' if p == 0 else '')
        ax.xticks(log_ticks(2, 300, ''))
        ax.yticks([(1, '1'), (0.1, '0.1'), (0.01, '0.01'), (0.001, '0.001'), (1e-4, '0.0001')])
        for t in TRANSPORTS:
            for r in select(runs, experiment='exp-tail2', transport=t, bytes=64, placement=place):
                cdir, run = r['_raw']
                _, lat = rb.validate_csv(os.path.join(cdir, 'runs', run['run_id'],
                                                      'output.csv'), run)
                v = sorted(lat[64])
                n = len(v)
                pts, last = [], None
                for i, x in enumerate(v):
                    if x == last:
                        continue
                    last = x
                    surv = (n - i) / n
                    if surv < 1e-4:
                        break
                    pts.append((ax.X(min(max(x / 1000, 2), 300)), ax.Y(max(surv, 1e-4))))
                svg.line(pts, PALETTE[t], 1.1, opacity=0.75)
    legend(svg, 400, 80, [(t, PALETTE[t], 'line') for t in TRANSPORTS])
    svg.text(80, 420, 'One line per independent run (5 per transport). With n = 10,000, the '
             'p99.9 rests on 11 observations; the far tail is poorly supported.', size=9.5,
             color='#555')
    svg.save(path)


# ----------------------------------------------------------------- tables

def table(header, rows):
    out = ['| ' + ' | '.join(header) + ' |', '|' + '---|' * len(header)]
    out += ['| ' + ' | '.join(map(str, r)) + ' |' for r in rows]
    return '\n'.join(out)


def rng(rs, key, f):
    med, mn, mx = config_stat(rs, key)
    return f'{f(med)} [{f(mn)}–{f(mx)}]'


def matched_ratio(a_runs, b_runs, key):
    """Per-repetition ratio b/a (same payload seed within a campaign repetition)."""
    a = {r['repetition']: r[key] for r in a_runs}
    b = {r['repetition']: r[key] for r in b_runs}
    if set(a) != set(b):
        raise AnalysisError('unmatched repetitions')
    ratios = [b[k] / a[k] for k in sorted(a)]
    return median(ratios), min(ratios), max(ratios)


def generate_md(runs, campaigns, keys):
    L = ['# Generated analysis tables', '',
         'Generated by `tools/analyze.py` from the validated campaigns below. Do not edit by '
         'hand. Values: median of 5 per-run statistics [observed min–max across runs]. '
         'Ranges are not confidence intervals. Latencies in µs, throughput in decimal MB/s.', '']
    L.append(table(['experiment', 'campaign', 'runs', 'timed observations'],
                   [(n, c['manifest']['campaign_id'], c['runs'],
                     f"{sum(r['n'] for r in runs if r['experiment'] == n):,}")
                    for n, c in campaigns.items()]))
    total_runs = sum(c['runs'] for c in campaigns.values())
    total_obs = sum(r['n'] for r in runs)
    keys['total_runs'], keys['total_observations'] = total_runs, total_obs
    L += ['', f'Total: {total_runs} runs, {total_obs:,} timed observations. Binary SHA-256 '
          f'`{next(iter(campaigns.values()))["manifest"]["binary_sha256"]}`.', '']

    # T1 regimes
    L += ['## T1. Placement regimes: per-run p50 at 64 B (Exp. A unpinned, A2 pinned)', '']
    rows = []
    fast_counts = {}
    for t in TRANSPORTS:
        for w in WORKLOADS:
            same = select(runs, experiment='exp-a2', transport=t, workload=w, bytes=64,
                          placement='same vCPU')
            diff = select(runs, experiment='exp-a2', transport=t, workload=w, bytes=64,
                          placement='different vCPUs')
            unp = select(runs, experiment='exp-a', transport=t, workload=w, bytes=64)
            ms, md = config_stat(same, 'p50_ns')[0], config_stat(diff, 'p50_ns')[0]
            # Nearest pinned reference on a log scale: an observed regime label only.
            fast = sum(1 for r in unp if abs(math.log(r['p50_ns'] / ms)) <
                       abs(math.log(r['p50_ns'] / md)))
            fast_counts[f'{t}/{w}'] = fast
            rows.append((t, w, ', '.join(fmt_us(r['p50_ns']) for r in unp),
                         rng(same, 'p50_ns', fmt_us), rng(diff, 'p50_ns', fmt_us),
                         f'{fast}/5'))
    L.append(table(['transport', 'workload', 'unpinned runs (A)', 'same vCPU (A2)',
                    'different vCPUs (A2)', 'unpinned runs in fast regime'], rows))
    keys['unpinned_fast_counts_64B'] = fast_counts
    all_same = [r['p50_ns'] for r in runs if r['experiment'] == 'exp-a2' and r['bytes'] == 64
                and r['placement'] == 'same vCPU']
    all_diff = [r['p50_ns'] for r in runs if r['experiment'] == 'exp-a2' and r['bytes'] == 64
                and r['placement'] == 'different vCPUs']
    keys['pinned_64B_same_range_us'] = [min(all_same) / 1000, max(all_same) / 1000]
    keys['pinned_64B_diff_range_us'] = [min(all_diff) / 1000, max(all_diff) / 1000]
    L += ['', 'Fast regime = closer (log scale) to the same-vCPU median than to the '
          'different-vCPU median. This labels observed latency only; unpinned placement was '
          'not measured.', '']

    # T2 placement ratio (matched repetitions)
    L += ['## T2. Different-vCPU / same-vCPU ratio of per-run p50, copy workload (Exp. A2, '
          'matched repetitions)', '']
    rows = []
    for size in (64, 4096, 65536, 1 << 20):
        row = [size_label(size)]
        for t in TRANSPORTS:
            a = select(runs, experiment='exp-a2', transport=t, workload='copy', bytes=size,
                       placement='same vCPU')
            b = select(runs, experiment='exp-a2', transport=t, workload='copy', bytes=size,
                       placement='different vCPUs')
            med, mn, mx = matched_ratio(a, b, 'p50_ns')
            keys[f'ratio_diff_same_copy_{t}_{size}'] = [med, mn, mx]
            row.append(f'{med:.2f}× [{mn:.2f}–{mx:.2f}]')
        rows.append(row)
    L.append(table(['size'] + list(TRANSPORTS), rows))

    # T3 transport comparison, copy, pinned
    for place in ('same vCPU', 'different vCPUs'):
        L += ['', f'## T3. Copy workload, {place} (Exp. A2): p50, p99 and throughput', '']
        rows = []
        for size in (64, 1024, 4096, 16384, 65536, 262144, 1 << 20):
            row = [size_label(size)]
            for t in TRANSPORTS:
                rs = select(runs, experiment='exp-a2', transport=t, workload='copy',
                            bytes=size, placement=place)
                row += [rng(rs, 'p50_ns', fmt_us), fmt_us(config_stat(rs, 'p99_ns')[0]),
                        fmt_mbs(config_stat(rs, 'throughput_mb_s')[0])]
                keys[f'copy_{place}_{t}_{size}_p50_us'] = config_stat(rs, 'p50_ns')[0] / 1000
                keys[f'copy_{place}_{t}_{size}_mbs'] = config_stat(rs, 'throughput_mb_s')[0]
            rows.append(row)
        L.append(table(['size'] + [f'{t} {c}' for t in TRANSPORTS
                                   for c in ('p50', 'p99', 'MB/s')], rows))

    # T4 rank consistency
    L += ['', '## T4. Transport order by per-run p50, copy workload (Exp. A2)', '',
          'For each size and placement: the order (fastest first) in each of the 5 '
          'repetitions, and whether it was identical in all 5.', '']
    rows = []
    consistent = {}
    for place in ('same vCPU', 'different vCPUs'):
        for size in [2 ** k for k in range(0, 21, 2)]:      # 1 B .. 1 MiB
            orders = []
            for rep in range(1, 6):
                v = {t: select(runs, experiment='exp-a2', transport=t, workload='copy',
                               bytes=size, placement=place, repetition=rep)[0]['p50_ns']
                     for t in TRANSPORTS}
                orders.append(' < '.join(sorted(v, key=v.get)))
            same_all = len(set(orders)) == 1
            consistent[f'{place}/{size}'] = orders[0] if same_all else None
            rows.append((place, size_label(size),
                         orders[0] if same_all else '; '.join(sorted(set(orders))),
                         'yes' if same_all else 'no'))
    keys['rank_consistency'] = consistent
    L.append(table(['placement', 'size', 'order(s) observed', 'identical in 5/5'], rows))

    # T5 workloads
    L += ['', '## T5. Receiver workloads, same vCPU (Exp. A2): p50', '']
    rows = []
    for size in (64, 65536, 1 << 20):
        for t in TRANSPORTS:
            row = [size_label(size), t]
            for w in WORKLOADS:
                rs = select(runs, experiment='exp-a2', transport=t, workload=w, bytes=size,
                            placement='same vCPU')
                row.append(rng(rs, 'p50_ns', fmt_us))
                keys[f'wl_same_{t}_{w}_{size}_p50_us'] = config_stat(rs, 'p50_ns')[0] / 1000
            rows.append(row)
    L.append(table(['size', 'transport'] + list(WORKLOADS), rows))

    # T6 capacity
    L += ['', '## T6. Shared memory, 1 MiB message vs slot capacity (Exp. B2 pinned; B '
          'unpinned): p50', '']
    rows = []
    for w in WORKLOADS:
        for s in (4096, 16384, 65536, 262144, 1048576):
            row = [w, size_label(s), -(-(1 << 20) // s)]
            for exp, place in (('exp-b2', 'same vCPU'), ('exp-b2', 'different vCPUs'),
                               ('exp-b', 'unpinned')):
                rs = select(runs, experiment=exp, workload=w, slot=s, placement=place)
                row.append(rng(rs, 'p50_ns', fmt_us))
                keys[f'cap_{exp}_{place}_{w}_{s}_p50_us'] = config_stat(rs, 'p50_ns')[0] / 1000
            rows.append(row)
    L.append(table(['workload', 'slot', 'chunks', 'same vCPU (B2)', 'different vCPUs (B2)',
                    'unpinned (B)'], rows))
    fast = total = 0
    for r in [x for x in runs if x['experiment'] == 'exp-b']:
        ms = config_stat(select(runs, experiment='exp-b2', workload=r['workload'], slot=r['slot'],
                                placement='same vCPU'), 'p50_ns')[0]
        md = config_stat(select(runs, experiment='exp-b2', workload=r['workload'], slot=r['slot'],
                                placement='different vCPUs'), 'p50_ns')[0]
        total += 1
        fast += abs(math.log(r['p50_ns'] / ms)) < abs(math.log(r['p50_ns'] / md))
    keys['unpinned_b_fast_runs'] = [fast, total]
    L += ['', f'Unpinned Exp. B runs closer (log scale) to the same-vCPU B2 median than to the '
          f'different-vCPU median: {fast} of {total}.']

    # T10 marginal cost per additional chunk (derived from T6)
    L += ['', '## T10. Derived: marginal p50 per additional shared-memory chunk, 1 MiB '
          'message (Exp. B2), compared with the 64 B shm round trip (Exp. A2)', '',
          'Slope = (median p50 with 4 KiB slot − median p50 with 1 MiB slot) / (256 − 1). '
          'An arithmetic summary of T6, not a measured per-chunk cost.', '']
    rows = []
    for place in ('same vCPU', 'different vCPUs'):
        rt = config_stat(select(runs, experiment='exp-a2', transport='shm', workload='copy',
                                bytes=64, placement=place), 'p50_ns')[0]
        for w in WORKLOADS:
            a = config_stat(select(runs, experiment='exp-b2', workload=w, slot=4096,
                                   placement=place), 'p50_ns')[0]
            b = config_stat(select(runs, experiment='exp-b2', workload=w, slot=1048576,
                                   placement=place), 'p50_ns')[0]
            slope = (a - b) / 255
            keys[f'chunk_slope_{place}_{w}_us'] = slope / 1000
            rows.append((place, w, fmt_us(slope), fmt_us(rt)))
    L.append(table(['placement', 'workload', 'Δ p50 per extra chunk', 'shm copy 64 B p50'],
                   rows))

    # T7 boundary
    L += ['', '## T7. Slot boundary, 64 KiB slot (Exp. B3): p50 and matched change from '
          '65,536 to 65,537 B', '']
    rows = []
    for place in ('same vCPU', 'different vCPUs'):
        for w in WORKLOADS:
            r1 = select(runs, experiment='exp-b3', workload=w, bytes=65535, placement=place)
            r2 = select(runs, experiment='exp-b3', workload=w, bytes=65536, placement=place)
            r3 = select(runs, experiment='exp-b3', workload=w, bytes=65537, placement=place)
            d = [b['p50_ns'] - a['p50_ns'] for a, b in zip(r2, r3)]
            keys[f'boundary_{place}_{w}_delta_us'] = [median(d) / 1000, min(d) / 1000,
                                                      max(d) / 1000]
            rows.append((place, w, rng(r1, 'p50_ns', fmt_us), rng(r2, 'p50_ns', fmt_us),
                         rng(r3, 'p50_ns', fmt_us),
                         f'+{fmt_us(median(d))} [{fmt_us(min(d))}–{fmt_us(max(d))}]',
                         f'{sum(x > 0 for x in d)}/5'))
    L.append(table(['placement', 'workload', '65,535 B', '65,536 B', '65,537 B',
                    'Δ p50 (65,537 − 65,536)', 'runs with Δ > 0'], rows))

    # T8 tail
    L += ['', '## T8. Tail percentiles, copy workload, 10,000 samples per run (exp-tail2 '
          'pinned, exp-tail unpinned)', '',
          'p99.9 is the 9,990th of 10,000 sorted values (11 observations at or above it).', '']
    rows = []
    for exp, place in (('exp-tail2', 'same vCPU'), ('exp-tail2', 'different vCPUs'),
                       ('exp-tail', 'unpinned')):
        for size in (64, 65536):
            for t in TRANSPORTS:
                rs = select(runs, experiment=exp, transport=t, bytes=size, placement=place)
                if any(r['n'] < TAIL_MIN_SAMPLES for r in rs):
                    raise AnalysisError('tail table requires >= 10,000 samples per run')
                rows.append((place, size_label(size), t, rng(rs, 'p50_ns', fmt_us),
                             rng(rs, 'p99_ns', fmt_us), rng(rs, 'p999_ns', fmt_us),
                             rng(rs, 'max_ns', fmt_us)))
    L.append(table(['placement', 'size', 'transport', 'p50', 'p99', 'p99.9', 'max'], rows))

    # T9 Experiment C consistency with A2
    L += ['', '## T9. Cross-check: Exp. C (auto placement, vCPU 1 / 1+2) vs Exp. A2 '
          '(explicit vCPU 1 / 1+2), copy, p50', '']
    rows = []
    for place in ('same vCPU', 'different vCPUs'):
        for size in (64, 1 << 20):
            for t in TRANSPORTS:
                c = select(runs, experiment='exp-c', transport=t, bytes=size, placement=place)
                a = select(runs, experiment='exp-a2', transport=t, workload='copy', bytes=size,
                           placement=place)
                rows.append((place, size_label(size), t, rng(c, 'p50_ns', fmt_us),
                             rng(a, 'p50_ns', fmt_us)))
    L.append(table(['placement', 'size', 'transport', 'Exp. C', 'Exp. A2'], rows))
    return '\n'.join(L) + '\n'


# ---------------------------------------------------------------- package

def write_data(runs, data_dir):
    os.makedirs(data_dir, exist_ok=True)
    cols = ['experiment', 'campaign_id', 'run_id', 'repetition', 'transport', 'workload',
            'slot', 'affinity', 'placement', 'bytes', 'samples', 'n', 'mean_ns', 'min_ns',
            'p50_ns', 'p90_ns', 'p99_ns', 'p999_ns', 'p999_support', 'max_ns',
            'throughput_mb_s']
    with open(os.path.join(data_dir, 'run_stats.csv'), 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in sorted(runs, key=lambda r: (r['experiment'], r['run_id'], r['bytes'])):
            row = dict(r)
            if r['n'] < TAIL_MIN_SAMPLES:
                row['p999_ns'] = row['p999_support'] = ''      # not reported
            row['mean_ns'] = f'{r["mean_ns"]:.1f}'
            row['throughput_mb_s'] = f'{r["throughput_mb_s"]:.3f}'
            row['slot'] = r['slot'] or ''
            w.writerow([row[c] for c in cols])
    groups = {}
    for r in runs:
        groups.setdefault((r['experiment'], r['transport'], r['workload'], r['slot'] or '',
                           r['placement'], r['bytes']), []).append(r)
    with open(os.path.join(data_dir, 'config_stats.csv'), 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['experiment', 'transport', 'workload', 'slot', 'placement', 'bytes', 'runs',
                    'samples_per_run'] + [f'{k}_{s}' for k in ('p50_ns', 'p99_ns', 'mean_ns',
                                                               'throughput_mb_s')
                                          for s in ('median', 'min', 'max')])
        for key in sorted(groups, key=str):
            rs = groups[key]
            vals = []
            for k in ('p50_ns', 'p99_ns', 'mean_ns', 'throughput_mb_s'):
                vals += [f'{v:.3f}' if isinstance(v, float) else v for v in config_stat(rs, k)]
            w.writerow(list(key) + [len(rs), rs[0]['samples']] + vals)


def write_package(campaigns, package, docs_data):
    if os.path.isdir(package):
        shutil.rmtree(package)              # fully regenerated from campaigns
    os.makedirs(package)
    sums = []
    for name, c in campaigns.items():
        d = os.path.join(package, c['manifest']['campaign_id'])
        os.makedirs(d)
        for f in ('manifest.json', 'plan.json', 'summary.csv', 'aggregate.csv'):
            shutil.copy(os.path.join(c['dir'], f), os.path.join(d, f))
        plan = rb.read_json(os.path.join(c['dir'], 'plan.json'))['runs']
        with open(os.path.join(d, 'raw_checksums.sha256'), 'w') as f:
            for run in plan:
                meta = rb.read_json(os.path.join(c['dir'], 'runs', run['run_id'], 'meta.json'))
                f.write(f'{meta["csv_sha256"]}  runs/{run["run_id"]}/output.csv\n')
    for f in ('run_stats.csv', 'config_stats.csv'):
        shutil.copy(os.path.join(docs_data, f), os.path.join(package, f))
    for root, _, files in os.walk(package):
        for f in sorted(files):
            p = os.path.join(root, f)
            if f != 'SHA256SUMS':
                sums.append(f'{sha256(p)}  {os.path.relpath(p, package)}')
    with open(os.path.join(package, 'SHA256SUMS'), 'w') as f:
        f.write('\n'.join(sorted(sums, key=lambda s: s.split('  ')[1])) + '\n')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--results', default='benchmarks/results')
    ap.add_argument('--docs', default='docs')
    ap.add_argument('--package', default='benchmarks/published')
    a = ap.parse_args(argv)
    try:
        campaigns, runs = load(a.results)
        data_dir = os.path.join(a.docs, 'results', 'data')
        fig_dir = os.path.join(a.docs, 'figures')
        os.makedirs(fig_dir, exist_ok=True)
        keys = {}
        md = generate_md(runs, campaigns, keys)
        write_data(runs, data_dir)
        with open(os.path.join(a.docs, 'results', 'generated.md'), 'w') as f:
            f.write(md)
        with open(os.path.join(data_dir, 'key_numbers.json'), 'w') as f:
            json.dump(keys, f, indent=1, sort_keys=True)
        fig_regimes(runs, os.path.join(fig_dir, '1-placement-regimes.svg'))
        fig_lines(runs, os.path.join(fig_dir, '2-copy-latency.svg'), 'p50_ns',
                  'Copy workload: per-run p50 latency vs message size', 'p50 latency (µs)',
                  (2, 2000), '')
        fig_lines(runs, os.path.join(fig_dir, '3-copy-throughput.svg'), 'throughput_mb_s',
                  'Copy workload: effective synchronous throughput vs message size',
                  'throughput (decimal MB/s)', (0.01, 30000), '')
        fig_capacity(runs, os.path.join(fig_dir, '4-shm-capacity.svg'))
        fig_boundary(runs, os.path.join(fig_dir, '5-shm-boundary.svg'))
        fig_ccdf(runs, os.path.join(fig_dir, '6-tail-ccdf.svg'))
        write_package(campaigns, a.package, data_dir)
    except (AnalysisError, rb.RunnerError) as e:
        print(f'analyze: error: {e}', file=sys.stderr)
        return 2
    print(f'analyzed {len(campaigns)} campaigns, {keys["total_runs"]} runs, '
          f'{keys["total_observations"]:,} observations')
    return 0


if __name__ == '__main__':
    sys.exit(main())
