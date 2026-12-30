#!/usr/bin/env python3
"""Produce offline benchmark proposals from comparable telemetry summaries."""

import argparse
from collections import Counter, defaultdict
import html
import json
import math
from pathlib import Path
import re
import statistics


MAX_INPUT_BYTES = 2 * 1024 * 1024
CONTEXT_FIELDS = (
    'repository', 'workflow_ref', 'workflow_sha', 'sha', 'ref', 'event_name',
    'job', 'workload_key', 'repository_visibility', 'image_os', 'image_version',
)
POLICY = {
    'minimum_duration_seconds': 60,
    'minimum_samples': 20,
    'minimum_sampling_coverage': 0.8,
    'maximum_projected_cpu_peak_percent': 60,
    'maximum_projected_memory_peak_percent': 75,
}
LIMITATIONS = [
    'Advisory only: projected capacity is a benchmark hypothesis, not a performance prediction.',
    'No pricing, savings, job conclusions, failure rates, or cost per successful run are inferred.',
    'CPU models, storage, network, GPU requirements, and runner availability are not verified.',
    'Sampling can miss short spikes. Keep CPU and memory headroom and benchmark before changing CI.',
    'Benchmark repeated equivalent workloads; compare median/tail time, failures, retries, and actual billed cost.',
    'No workflows are changed, no PRs are opened, and no credentials or network access are needed.',
]


def number(value, name, minimum=0, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{name} must be a finite number')
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite or value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f'{name} is outside the allowed range')
    return value


def text(value, name):
    if not isinstance(value, str) or not value.strip() or value.strip().lower() in ('n/a', 'unknown'):
        raise ValueError(f'{name} is missing')
    if len(value) > 1024 or any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError(f'{name} contains invalid text')
    return value


def read_json(file_path):
    if file_path.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError('input exceeds 2 MiB limit')
    with file_path.open(encoding='utf-8') as stream:
        return json.load(stream)


def load_candidates(file_path):
    catalog = read_json(file_path)
    if not isinstance(catalog, dict) or type(catalog.get('schema_version')) is not int or catalog['schema_version'] != 1:
        raise ValueError('candidate catalog must use schema_version 1')
    candidates = catalog.get('candidates')
    if not isinstance(candidates, list):
        raise ValueError('candidate catalog must contain a candidates array')
    labels = set()
    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise ValueError('candidate must be an object')
        for field in ('label', 'os', 'arch', 'image_os'):
            text(candidate.get(field), f'candidate.{field}')
        number(candidate.get('cpu_cores'), 'candidate.cpu_cores', 1, 4096)
        number(candidate.get('memory_mb'), 'candidate.memory_mb', 1, 10485760)
        if candidate['label'] in labels:
            raise ValueError('candidate labels must be unique')
        labels.add(candidate['label'])
    return candidates


def validate_summary(summary):
    if not isinstance(summary, dict) or type(summary.get('schema_version')) is not int or summary['schema_version'] != 1:
        raise ValueError('unsupported or missing schema_version')
    if summary.get('collection_mode') != 'continuous':
        raise ValueError('continuous collection is required')
    context = summary.get('github_context')
    runner = summary.get('runner')
    if not isinstance(context, dict) or not isinstance(runner, dict):
        raise ValueError('missing comparison context or runner capacity')
    for field in CONTEXT_FIELDS:
        text(context.get(field), field)
    for field in ('sha', 'workflow_sha'):
        if not re.fullmatch(r'[0-9a-fA-F]{40}', context[field]):
            raise ValueError(f'{field} must be a full commit SHA')
    if not re.fullmatch(r'[1-9][0-9]{0,19}', str(context.get('run_id', ''))):
        raise ValueError('run_id is missing or invalid')
    if str(context.get('run_attempt')) != '1':
        raise ValueError('retries and unknown run attempts are excluded')
    if context.get('runner_environment') != 'github-hosted' or runner.get('is_github_hosted') is not True:
        raise ValueError('only explicitly identified GitHub-hosted runners are supported')
    for field in ('os', 'arch'):
        text(runner.get(field), f'runner.{field}')
        if runner[field] != context.get(f'runner_{field}'):
            raise ValueError('runner identity does not match captured context')
    number(runner.get('cpu_cores'), 'runner.cpu_cores', 1, 4096)
    capacity = number(runner.get('memory_total_mb'), 'runner.memory_total_mb', 1, 10485760)
    duration = number(summary.get('duration_seconds'), 'duration_seconds', POLICY['minimum_duration_seconds'])
    if type(summary.get('sample_count')) is not int:
        raise ValueError('sample_count must be an integer')
    count = number(summary.get('sample_count'), 'sample_count', POLICY['minimum_samples'], 10000000)
    interval = number(summary.get('interval'), 'interval', 0.1, 60)
    number(summary.get('started_at_epoch'), 'started_at_epoch', 1)
    if count * interval / duration < POLICY['minimum_sampling_coverage']:
        raise ValueError('insufficient sampling coverage')
    for field in ('cpu', 'memory'):
        metrics = summary.get(field)
        if not isinstance(metrics, dict):
            raise ValueError(f'missing {field} metrics')
        average = number(metrics.get('avg'), f'{field}.avg', 0, 100)
        number(metrics.get('max'), f'{field}.max', average, 100)
    number(summary['memory'].get('max_used_mb'), 'memory.max_used_mb', 0, capacity)
    return context, runner


def aggregate(summaries, candidates, min_runs=5):
    if isinstance(min_runs, bool) or not isinstance(min_runs, int) or min_runs < 3:
        raise ValueError('min_runs must be an integer of at least 3')
    excluded = Counter()
    observations = defaultdict(list)
    for summary in summaries:
        try:
            context, runner = validate_summary(summary)
        except ValueError as error:
            excluded[str(error)] += 1
            continue
        identity = (context['repository'], str(context['run_id']), context['job'], context['workload_key'])
        observations[identity].append(summary)
    groups = defaultdict(list)
    for duplicates in observations.values():
        if len({json.dumps(item, sort_keys=True) for item in duplicates}) > 1:
            excluded['conflicting duplicate observation'] += len(duplicates)
            continue
        excluded['duplicate observation'] += len(duplicates) - 1
        summary = duplicates[0]
        context, runner = summary['github_context'], summary['runner']
        group_key = tuple(context[field] for field in CONTEXT_FIELDS) + (
            runner['os'], runner['arch'], runner['cpu_cores'], runner['memory_total_mb'],
        )
        groups[group_key].append(summary)
    results = []
    for group_key in sorted(groups):
        runs = sorted(groups[group_key], key=lambda item: int(item['github_context']['run_id']))
        context, runner = runs[0]['github_context'], runs[0]['runner']
        durations = sorted(item['duration_seconds'] for item in runs)
        cpu_peak = max(item['cpu']['max'] for item in runs)
        memory_peak = max(max(item['memory']['max_used_mb'],
                      item['memory']['max'] * runner['memory_total_mb'] / 100) for item in runs)
        proposals = []
        if len(runs) >= min_runs:
            for candidate in candidates:
                if any(candidate[field] != runner[field] for field in ('os', 'arch')):
                    continue
                if candidate['image_os'] != context['image_os']:
                    continue
                if candidate['cpu_cores'] >= runner['cpu_cores'] or candidate['memory_mb'] > runner['memory_total_mb']:
                    continue
                projected_cpu = cpu_peak * runner['cpu_cores'] / candidate['cpu_cores']
                projected_memory = memory_peak / candidate['memory_mb'] * 100
                if (projected_cpu <= POLICY['maximum_projected_cpu_peak_percent']
                        and projected_memory <= POLICY['maximum_projected_memory_peak_percent']):
                    proposals.append({
                        'label': candidate['label'],
                        'cpu_cores': candidate['cpu_cores'],
                        'memory_mb': candidate['memory_mb'],
                        'projected_cpu_peak_percent': round(projected_cpu, 2),
                        'projected_memory_peak_percent': round(projected_memory, 2),
                    })
        status = 'benchmark_proposed' if proposals else 'no_safe_candidate'
        if len(runs) < min_runs:
            status = 'insufficient_evidence'
        results.append({
            'cohort': {field: context[field] for field in CONTEXT_FIELDS},
            'runner': {field: runner[field] for field in
                       ('os', 'arch', 'cpu_cores', 'memory_total_mb', 'is_github_hosted')},
            'status': status,
            'run_count': len(runs),
            'run_ids': [item['github_context']['run_id'] for item in runs],
            'observed_window_epoch': [min(item['started_at_epoch'] for item in runs),
                                      max(item['started_at_epoch'] for item in runs)],
            'duration_median_seconds': statistics.median(durations),
            'duration_p95_seconds': durations[math.ceil(0.95 * len(durations)) - 1],
            'worst_cpu_peak_percent': cpu_peak,
            'worst_memory_peak_mb': memory_peak,
            'benchmark_candidates': sorted(proposals, key=lambda item: (-item['cpu_cores'], -item['memory_mb'], item['label'])),
        })
    return {
        'schema_version': 1,
        'policy': dict(POLICY, minimum_runs=min_runs),
        'limitations': LIMITATIONS,
        'excluded_inputs': {reason: count for reason, count in sorted(excluded.items()) if count},
        'groups': results,
    }


def code(value):
    return '`' + html.escape(str(value)).replace('`', '&#96;').replace('|', '&#124;') + '`'


def render_markdown(report):
    lines = ['# Runner Rightsizing Advisory', '',
             'Benchmark proposals only. No validated savings or workflow changes.', '']
    if not report['groups']:
        lines += ['No comparable groups passed validation.', '']
    for group in report['groups']:
        cohort = group['cohort']
        lines += [f"## {code(cohort['job'])}: {code(cohort['workload_key'])}", '',
                  f"Status: **{group['status']}**. Independent runs: {group['run_count']}.", '',
                  f"Repository: {code(cohort['repository'])}. Commit: {code(cohort['sha'])}.",
                  f"Workflow: {code(cohort['workflow_ref'])}. Image: {code(cohort['image_version'])}.", '',
                  f"Observed telemetry duration: median {group['duration_median_seconds']:.1f}s; "
                  f"nearest-rank p95 {group['duration_p95_seconds']:.1f}s (not full job duration).",
                  f"Worst sampled peaks: CPU {group['worst_cpu_peak_percent']:.1f}%; "
                  f"memory {group['worst_memory_peak_mb']:.1f} MiB.", '',
                  'Run IDs: ' + ', '.join(code(run_id) for run_id in group['run_ids']) + '.', '']
        if group['status'] == 'insufficient_evidence':
            lines += [f"Collect at least {report['policy']['minimum_runs']} comparable independent runs.", '']
        elif not group['benchmark_candidates']:
            lines += ['No allowlisted smaller candidate meets the sampled headroom policy.', '']
        for candidate in group['benchmark_candidates']:
            lines += [f"- Benchmark {code(candidate['label'])}: {candidate['cpu_cores']} cores / "
                      f"{candidate['memory_mb']} MiB; projected sampled CPU peak "
                      f"{candidate['projected_cpu_peak_percent']:.1f}%, memory peak "
                      f"{candidate['projected_memory_peak_percent']:.1f}%."]
        lines.append('')
    lines += ['## Policy', '', code(json.dumps(report['policy'], sort_keys=True)), '',
              '## Excluded Inputs', '']
    lines += [f'- {code(reason)}: {count}' for reason, count in report['excluded_inputs'].items()] or ['None.']
    lines += ['', '## Before Acting', ''] + ['- ' + item for item in report['limitations']]
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs', nargs='+', type=Path, help='Summary files or directories searched for telemetry-summary.json')
    parser.add_argument('--candidates', required=True, type=Path, help='Explicit runner allowlist JSON')
    parser.add_argument('--min-runs', type=int, default=5)
    parser.add_argument('--output-dir', type=Path, default=Path('runner-advisory'))
    arguments = parser.parse_args(argv)
    try:
        candidates = load_candidates(arguments.candidates)
        if arguments.min_runs < 3:
            raise ValueError('--min-runs must be at least 3')
    except (OSError, ValueError) as error:
        parser.error(str(error))
    paths = set()
    for file_path in arguments.inputs:
        paths.update(file_path.rglob('telemetry-summary.json') if file_path.is_dir() else [file_path])
    summaries = []
    unreadable = 0
    for file_path in sorted(paths):
        try:
            summaries.append(read_json(file_path))
        except (OSError, ValueError, RecursionError):
            unreadable += 1
    report = aggregate(summaries, candidates, arguments.min_runs)
    if unreadable:
        report['excluded_inputs']['unreadable or invalid JSON input'] = unreadable
    arguments.output_dir.mkdir(parents=True, exist_ok=True)
    (arguments.output_dir / 'runner-advisory.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    (arguments.output_dir / 'runner-advisory.md').write_text(render_markdown(report), encoding='utf-8')
    print(f"Wrote advisory for {len(report['groups'])} comparable groups; no workflows changed.")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())