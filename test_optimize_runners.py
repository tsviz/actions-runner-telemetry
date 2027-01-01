import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import optimize_runners as optimizer


def summary(run_id=1):
    return {
        'schema_version': 1, 'collection_mode': 'continuous', 'started_at_epoch': 1800000000,
        'duration_seconds': 120, 'sample_count': 120, 'interval': 1,
        'cpu': {'avg': 10, 'max': 20},
        'memory': {'avg': 10, 'max': 12.5, 'max_used_mb': 4096},
        'runner': {'os': 'Linux', 'arch': 'X64', 'cpu_cores': 8,
                   'memory_total_mb': 32768, 'is_github_hosted': True},
        'github_context': {
            'repository': 'owner/repo',
            'workflow_ref': 'owner/repo/.github/workflows/test.yml@refs/heads/main',
            'workflow_sha': 'a' * 40, 'sha': 'b' * 40, 'ref': 'refs/heads/main',
            'event_name': 'workflow_dispatch', 'job': 'test', 'workload_key': 'py311-warm-v1',
            'repository_visibility': 'private', 'image_os': 'ubuntu24', 'image_version': '20261230.1',
            'run_id': str(run_id), 'run_attempt': '1', 'runner_environment': 'github-hosted',
            'runner_os': 'Linux', 'runner_arch': 'X64',
        },
    }


def candidates():
    return [{'label': 'org-linux-4-core', 'os': 'Linux', 'arch': 'X64',
             'image_os': 'ubuntu24', 'cpu_cores': 4, 'memory_mb': 16384}]


class TestRunnerAdvisory(unittest.TestCase):
    def test_synthetic_demo_is_labeled_and_checks_three_decisions(self):
        import importlib.util

        script = Path(__file__).parent / 'local-tests' / 'demo_runner_advisory.py'
        spec = importlib.util.spec_from_file_location('demo_runner_advisory', script)
        demo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(demo)
        with tempfile.TemporaryDirectory() as directory:
            manifest = demo.generate_demo(directory)
            self.assertTrue(manifest['synthetic'])
            self.assertEqual([item['status'] for item in manifest['scenarios']],
                             ['benchmark_proposed', 'insufficient_evidence', 'no_safe_candidate'])
            for item in manifest['scenarios']:
                folder = Path(directory, item['name'])
                report = json.loads((folder / 'runner-advisory.json').read_text())
                self.assertTrue(report['synthetic'])
                self.assertEqual(report['groups'][0]['run_count'], item['fixture_count'])
                self.assertIn('SYNTHETIC FIXTURE DEMO', (folder / 'runner-advisory.md').read_text())
                self.assertIn('fabricated', report['notice'])
                inputs = json.loads((folder / 'synthetic-inputs.json').read_text())
                self.assertTrue(all(run['synthetic'] for run in inputs))

    def runs(self, count=5):
        return [summary(run_id) for run_id in range(1, count + 1)]

    def test_proposes_benchmark_without_claiming_savings(self):
        runs = self.runs()
        for index, run in enumerate(runs):
            run['duration_seconds'] = 100 + index * 10
        report = optimizer.aggregate(runs, candidates())
        group = report['groups'][0]
        self.assertEqual(group['status'], 'benchmark_proposed')
        self.assertEqual(group['run_count'], 5)
        self.assertEqual(group['duration_median_seconds'], 120)
        self.assertEqual(group['duration_p95_seconds'], 140)
        self.assertEqual(group['benchmark_candidates'][0]['projected_cpu_peak_percent'], 40)
        self.assertEqual(group['benchmark_candidates'][0]['projected_memory_peak_percent'], 25)
        self.assertNotIn('savings', group)
        self.assertIn('not full job duration', optimizer.render_markdown(report))

    def test_too_few_runs_do_not_propose(self):
        group = optimizer.aggregate(self.runs(4), candidates())['groups'][0]
        self.assertEqual(group['status'], 'insufficient_evidence')
        self.assertEqual(group['benchmark_candidates'], [])

    def test_cohorts_never_mix_identity_or_capacity(self):
        for field in optimizer.CONTEXT_FIELDS:
            runs = self.runs()
            runs[-1]['github_context'][field] = 'c' * 40 if field in ('sha', 'workflow_sha') else 'different'
            with self.subTest(field=field):
                report = optimizer.aggregate(runs, candidates())
                self.assertEqual(sorted(group['run_count'] for group in report['groups']), [1, 4])
                self.assertTrue(all(not group['benchmark_candidates'] for group in report['groups']))
        for field, value in (('cpu_cores', 16), ('memory_total_mb', 65536), ('arch', 'ARM64'), ('os', 'macOS')):
            runs = self.runs()
            runs[-1]['runner'][field] = value
            if field in ('os', 'arch'):
                runs[-1]['github_context']['runner_' + field] = value
            with self.subTest(field=field):
                report = optimizer.aggregate(runs, candidates())
                self.assertEqual(sorted(group['run_count'] for group in report['groups']), [1, 4])

    def test_duplicates_and_retries_cannot_inflate_evidence(self):
        runs = self.runs(4)
        report = optimizer.aggregate(runs + [copy.deepcopy(runs[0])], candidates())
        self.assertEqual(report['groups'][0]['run_count'], 4)
        self.assertEqual(report['excluded_inputs']['duplicate observation'], 1)
        retry = summary(5)
        retry['github_context']['run_attempt'] = '2'
        report = optimizer.aggregate(runs + [retry], candidates())
        self.assertEqual(report['groups'][0]['status'], 'insufficient_evidence')

    def test_conflicting_duplicates_are_both_excluded(self):
        runs = self.runs()
        conflict = copy.deepcopy(runs[0])
        conflict['cpu']['max'] = 95
        report = optimizer.aggregate(runs + [conflict], candidates())
        self.assertEqual(report['groups'][0]['run_count'], 4)
        self.assertEqual(report['excluded_inputs']['conflicting duplicate observation'], 2)

    def test_one_cpu_or_memory_spike_blocks_downsizing(self):
        for metric, field, value in (('cpu', 'max', 90), ('memory', 'max_used_mb', 16000)):
            runs = self.runs()
            runs[-1][metric][field] = value
            with self.subTest(metric=metric):
                group = optimizer.aggregate(runs, candidates())['groups'][0]
                self.assertEqual(group['status'], 'no_safe_candidate')
                self.assertEqual(group['benchmark_candidates'], [])

    def test_percentage_memory_peak_cannot_be_hidden_by_absolute_value(self):
        runs = self.runs()
        runs[-1]['memory']['max'] = 90
        group = optimizer.aggregate(runs, candidates())['groups'][0]
        self.assertEqual(group['status'], 'no_safe_candidate')
        self.assertGreater(group['worst_memory_peak_mb'], 29000)

    def test_unvalidated_runner_fields_do_not_reach_output(self):
        runs = self.runs()
        runs[0]['runner']['extra'] = float('nan')
        report = optimizer.aggregate(runs, candidates())
        self.assertNotIn('extra', report['groups'][0]['runner'])
        json.dumps(report, allow_nan=False)

    def test_candidates_require_same_platform_and_smaller_capacity(self):
        for field, value in (('os', 'Windows'), ('arch', 'ARM64'), ('image_os', 'ubuntu22'),
                             ('cpu_cores', 8), ('memory_mb', 65536)):
            catalog = candidates()
            catalog[0][field] = value
            with self.subTest(field=field):
                self.assertEqual(optimizer.aggregate(self.runs(), catalog)['groups'][0]['benchmark_candidates'], [])
        self.assertEqual(optimizer.aggregate(self.runs(), [])['groups'][0]['status'], 'no_safe_candidate')

    def test_malformed_and_insufficient_observations_are_excluded(self):
        modifications = [
            ('schema_version', 2), ('schema_version', True), ('schema_version', None),
            ('collection_mode', 'snapshot'), ('duration_seconds', 10), ('sample_count', 2),
            ('sample_count', 20), ('sample_count', 120.5), ('interval', 0), ('duration_seconds', float('nan')),
            ('runner', None), ('github_context', []),
        ]
        for field, value in modifications:
            run = summary()
            run[field] = value
            with self.subTest(field=field, value=value):
                report = optimizer.aggregate([run], candidates())
                self.assertEqual(report['groups'], [])
                self.assertEqual(sum(report['excluded_inputs'].values()), 1)
        for field, value in (('workload_key', ''), ('run_id', 'N/A'), ('run_id', '9' * 5000), ('run_attempt', None),
                             ('runner_environment', 'self-hosted'), ('sha', 'short'), ('image_version', 'N/A')):
            run = summary()
            run['github_context'][field] = value
            with self.subTest(field=field):
                self.assertEqual(optimizer.aggregate([run], candidates())['groups'], [])

    def test_nonfinite_negative_and_boolean_metrics_are_excluded(self):
        for value in (float('inf'), float('nan'), -1, True, '10', None, 101, 10 ** 400):
            run = summary()
            run['cpu']['max'] = value
            with self.subTest(value=value):
                self.assertEqual(optimizer.aggregate([run], candidates())['groups'], [])
        run = summary()
        run['memory']['max_used_mb'] = 100000
        self.assertEqual(optimizer.aggregate([run], candidates())['groups'], [])

    def test_cli_writes_both_formats_and_reports_bad_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = root / 'candidates.json'
            catalog.write_text(json.dumps({'schema_version': 1, 'candidates': candidates()}))
            for index, run in enumerate(self.runs()):
                folder = root / str(index)
                folder.mkdir()
                (folder / 'telemetry-summary.json').write_text(json.dumps(run))
            bad = root / 'broken.json'
            bad.write_text('broken')
            output = root / 'output'
            self.assertEqual(optimizer.main([str(root), str(bad), '--candidates', str(catalog),
                                             '--output-dir', str(output)]), 0)
            report = json.loads((output / 'runner-advisory.json').read_text())
            self.assertEqual(report['groups'][0]['status'], 'benchmark_proposed')
            self.assertEqual(report['excluded_inputs']['unreadable or invalid JSON input'], 1)
            self.assertIn('org-linux-4-core', (output / 'runner-advisory.md').read_text())

    def test_real_exported_summaries_feed_the_advisor(self):
        import generate_report
        from test_report_generation import build_data

        with tempfile.TemporaryDirectory() as directory:
            exported = []
            for run_id in range(1, 6):
                data = build_data('linux-8-core', 'Linux', 8, 32768, 120, 1, 'private')
                data.update(collection_mode='continuous', start_time=1800000000,
                            github_context=summary(run_id)['github_context'])
                folder = Path(directory, str(run_id))
                folder.mkdir()
                with patch.object(generate_report, 'detect_hosting_type',
                                  return_value={'is_github_hosted': True}):
                    generate_report.export_csv_files(data, folder)
                exported.append(optimizer.read_json(folder / 'telemetry-summary.json'))
            report = optimizer.aggregate(exported, candidates())
            self.assertEqual(report['groups'][0]['status'], 'benchmark_proposed')
            self.assertEqual(report['groups'][0]['run_count'], 5)

    def test_bad_catalog_and_unsafe_minimum_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory, 'candidates.json')
            for value in ({}, {'schema_version': 1, 'candidates': [None]},
                          {'schema_version': 1, 'candidates': candidates() * 2}):
                catalog.write_text(json.dumps(value))
                with self.assertRaises(ValueError):
                    optimizer.load_candidates(catalog)
        with self.assertRaises(ValueError):
            optimizer.aggregate(self.runs(), candidates(), min_runs=1)

    def test_untrusted_labels_cannot_break_markdown_code_spans(self):
        catalog = candidates()
        catalog[0]['label'] = '`<script>|evil'
        markdown = optimizer.render_markdown(optimizer.aggregate(self.runs(), catalog))
        self.assertNotIn('<script>', markdown)
        self.assertIn('&#96;', markdown)


if __name__ == '__main__':
    unittest.main()