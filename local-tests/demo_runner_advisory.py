#!/usr/bin/env python3
"""Generate an explicitly synthetic advisory demo; no telemetry is measured."""

import argparse
import copy
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import optimize_runners as optimizer


NOTICE = ('SYNTHETIC FIXTURE DEMO: observations, run IDs, runner capacities, and '
          'candidate labels are fabricated. No real runs, benchmarks, or savings were measured.')


def build_observations():
    observations = []
    for index in range(5):
        observations.append({
            'schema_version': 1,
            'collection_mode': 'continuous',
            'started_at_epoch': 1800000000 + index * 600,
            'duration_seconds': 100 + index * 10,
            'sample_count': 100 + index * 10,
            'interval': 1,
            'cpu': {'avg': 10, 'max': 20},
            'memory': {'avg': 10, 'max': 12.5, 'max_used_mb': 4096},
            'runner': {'os': 'Linux', 'arch': 'X64', 'cpu_cores': 8,
                       'memory_total_mb': 32768, 'is_github_hosted': True},
            'github_context': {
                'repository': 'synthetic/demo',
                'workflow_ref': 'synthetic/demo/.github/workflows/fixture.yml@refs/heads/demo',
                'workflow_sha': '0' * 40, 'sha': '0' * 40, 'ref': 'refs/heads/demo',
                'event_name': 'workflow_dispatch', 'job': 'synthetic-fixture',
                'workload_key': 'synthetic-fixture-v1', 'repository_visibility': 'private',
                'image_os': 'synthetic-linux', 'image_version': 'synthetic-v1',
                'run_id': str(index + 1), 'run_attempt': '1',
                'runner_environment': 'github-hosted', 'runner_os': 'Linux', 'runner_arch': 'X64',
            },
            'synthetic': True,
        })
    return observations


def generate_demo(output_dir):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    observations = build_observations()
    candidates = [{'label': 'synthetic-only-4-core-not-a-real-label', 'os': 'Linux',
                   'arch': 'X64', 'image_os': 'synthetic-linux',
                   'cpu_cores': 4, 'memory_mb': 16384}]
    spiky = copy.deepcopy(observations)
    spiky[-1]['cpu']['max'] = 95
    scenarios = {
        'five-comparable-fixtures': (observations, 'benchmark_proposed'),
        'four-fixtures-insufficient': (observations[:4], 'insufficient_evidence'),
        'five-fixtures-with-spike': (spiky, 'no_safe_candidate'),
    }
    manifest = {'synthetic': True, 'notice': NOTICE, 'scenarios': []}
    for name, (inputs, expected) in scenarios.items():
        folder = output_dir / name
        folder.mkdir(exist_ok=True)
        report = optimizer.aggregate(inputs, candidates)
        if len(report['groups']) != 1 or report['groups'][0]['status'] != expected:
            raise RuntimeError(f'{name}: unexpected advisory decision')
        report.update(synthetic=True, notice=NOTICE)
        report['limitations'] = [NOTICE] + report['limitations']
        (folder / 'synthetic-inputs.json').write_text(json.dumps(inputs, indent=2) + '\n', encoding='utf-8')
        (folder / 'synthetic-candidates.json').write_text(
            json.dumps({'schema_version': 1, 'synthetic': True, 'candidates': candidates}, indent=2) + '\n',
            encoding='utf-8',
        )
        (folder / 'runner-advisory.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        markdown = '# Synthetic Advisory Demo\n\n' + NOTICE + '\n\n' + optimizer.render_markdown(report)
        (folder / 'runner-advisory.md').write_text(markdown, encoding='utf-8')
        manifest['scenarios'].append({'name': name, 'fixture_count': len(inputs), 'status': expected})
    (output_dir / 'synthetic-demo.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    (output_dir / 'synthetic-demo.md').write_text(
        '# Synthetic Advisory Demo\n\n' + NOTICE + '\n\n' + '\n'.join(
            f"- {item['name']}: {item['fixture_count']} fixture observations, {item['status']}."
            for item in manifest['scenarios']
        ) + '\n', encoding='utf-8',
    )
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, required=True)
    arguments = parser.parse_args()
    manifest = generate_demo(arguments.output_dir)
    print(NOTICE)
    print(json.dumps(manifest['scenarios'], indent=2))


if __name__ == '__main__':
    main()