# Advisory Rightsizing Pilot

This community-tooling preview turns telemetry summaries into explicit runner
benchmark proposals. It does not open PRs, run benchmarks, modify workflows, or
claim validated savings. Caching, sharding, and redundant-CI detection are outside
this MVP. Existing per-run report recommendations are separate from this advisor.

This optional advisor is available starting with `v1.8.0`, within the v1 release
line. Use the release's full commit SHA for a reproducible pilot. The example
below pins `v1.8.0`; `v1` and `latest` follow the validated stable release.

## Synthetic Demo Without a Pilot Target

When no representative larger-runner job is available, run this isolated fixture
demo to validate the advisory decision path:

```sh
python3 local-tests/demo_runner_advisory.py --output-dir /tmp/synthetic-advisory-demo
```

Or manually dispatch **Synthetic Advisory Demo** in the repository's Actions tab.
The workflow runs on the standard `ubuntu-latest` label, provisions no paid runners,
and uploads `synthetic-advisory-demo-not-real-telemetry` with seven-day retention.
It does not alter release tags or the production candidate allowlist.

The demo fabricates five comparable observations and a fictional smaller runner.
It checks three scenarios: five observations produce `benchmark_proposed`, four
produce `insufficient_evidence`, and five with a CPU spike produce
`no_safe_candidate`. Inputs and reports are explicitly marked synthetic. The
report's run IDs, capacity, timestamps, and commit identity are fixtures, not
GitHub measurements; its "independent runs" count means fixture observations only.

This is **not five actual workflow runs**, a benchmark, a measured savings result,
or proof that the fictional candidate exists. Fixture files deliberately have
different names and image identity from production summaries; keep demo artifacts
out of real history ingestion. A real pilot is still needed to demonstrate value.

## 1. Collect Comparable Runs

Instrument 3-5 representative jobs, initially targeting an oversized larger-runner
job. Start collection before the workload and stop it after the workload. Include
setup and cache restoration if those are part of what you intend to optimize.

```yaml
steps:
  - uses: actions/checkout@v4
  - uses: actions/setup-python@v5
    with:
      python-version: '3.11'

  - name: Start Telemetry
    uses: tsviz/actions-runner-telemetry@v1.8.0
    with:
      interval: 2
      workload-key: unit-tests-python311-warm-cache-v1

  - name: Run Workload
    run: ./your-existing-test-command

  - name: Stop Telemetry
    if: always()
    uses: tsviz/actions-runner-telemetry@v1.8.0
    with:
      mode: stop

  - name: Retain Summary Only
    if: always()
    uses: actions/upload-artifact@v4
    with:
      name: telemetry-summary-unit-tests-python311
      path: telemetry-summary.json
      retention-days: 14
```

Replace the workload command and key. For a matrix, include **every relevant
matrix dimension** in the workload key and artifact name. Keys must also distinguish
workload versions, input datasets, warm/cold cache states, runner features such as
GPU/storage requirements, and other variants. A key is an explicit declaration,
not an automatically verified workload fingerprint. Do not mix cache states just
because a job name matches.

Collect at least **five separate successful workflow runs of the same commit**,
with at least 60 seconds of continuous telemetry and 20 samples per observation.
Rerunning an existing run is a retry and is deliberately excluded. Use a manual
workflow dispatch on a fixed revision for repeated baseline runs. Five runs is
a minimum evidence gate, not a statistical-confidence guarantee. Observe over
a bounded pilot window and repeat with realistic workloads before deployment.

## 2. Supply an Explicit Runner Allowlist

The checked-in `examples/runner-candidates.json` starts empty: no runner is assumed
to exist or be available to your repository. Populate it only with runner labels
you have provisioned and verified. For example, an organization might configure:

```json
{
  "schema_version": 1,
  "candidates": [
    {
      "label": "org-linux-4-core",
      "os": "Linux",
      "arch": "X64",
      "image_os": "ubuntu24",
      "cpu_cores": 4,
      "memory_mb": 16384
    }
  ]
}
```

`org-linux-4-core` is an illustrative custom label, not a built-in GitHub runner
label. Copy `os`, `arch`, and `image_os` spellings from your observed summary.
Memory values use MiB, matching the collector's existing `*_mb` fields.
Only same-OS, same-architecture, same-image-family candidates with fewer cores and
no more memory than the baseline are considered. Verify disk, networking, CPU
model, image compatibility, required software, and label availability yourself.

## 3. Generate an Advisory

For downloaded summaries, Python 3.9+ and the standard library are sufficient:

```sh
python3 optimize_runners.py ./downloaded-summaries \
  --candidates examples/runner-candidates.json \
  --output-dir runner-advisory
```

Directories are searched recursively for `telemetry-summary.json`. Explicit files
are also accepted. Inputs larger than 2 MiB, malformed/old summaries, snapshots,
unknown identities, unknown/self-hosted environments, retries, and inadequate
sampling are excluded and counted in the report. An unreadable input is not
silently treated as evidence. Run the command on trusted storage; do not execute
code from downloaded artifacts.

The command writes `runner-advisory.json` and `runner-advisory.md`. It succeeds even
when no proposal is possible; check each group's status, not just the process exit
code. Invalid configuration exits nonzero. `--min-runs` defaults to 5 and cannot
be set below 3.

Alternatively, manually dispatch `.github/workflows/runner-optimization.yml` with
the source workflow filename and full baseline commit SHA. It downloads matching
artifacts from at most the latest 30 **successful workflow runs** of that commit.
Missing/expired downloads produce warnings. The workflow uses `contents: read`
and `actions: read`, checks out the trusted default branch, and never executes
artifact content. There is no scheduled or PR-triggered privileged automation.
The repository's E2E workflow publishes compatible summary-only artifacts.

## Comparison and Decision Contract

`telemetry-summary.json` schema version 1 retains the old duration, CPU, memory,
load, GitHub context, and environment fields. Additions include:

- `collection_mode` and `started_at_epoch`.
- `runner`: observed CPU cores, total memory, OS, architecture, hosted status.
- `memory.max_used_mb`: absolute peak sampled memory.
- Captured context: workflow ref/SHA, workload commit/ref, event, run attempt,
  runner architecture/environment, image identity, and opt-in workload key.

Context is captured at collection time, not reconstructed from the optimizer's
environment. Missing data stays unknown; older artifacts are not guessed into
eligibility. Direct collector users can set `TELEMETRY_WORKLOAD_KEY` instead of
the action input.

Groups require the same repository, workflow ref and SHA, workload SHA/ref, event,
job, workload key, visibility, image OS/version, runner OS/architecture, and exact
observed CPU/memory capacity. This is intentionally strict: different commits or
image versions do not combine. Unique run IDs count as independent observations;
duplicate copies count once and conflicting duplicates are discarded entirely.

The advisor reports `insufficient_evidence`, `no_safe_candidate`, or
`benchmark_proposed`, plus run IDs, observed time window, median and nearest-rank
p95 telemetry duration, worst sampled peaks, exclusions, and policy thresholds.
Telemetry duration is **not** billed duration or full job completion time.

The conservative capacity screen requires projected sampled CPU peak at or below
60% and memory peak at or below 75% of each candidate. CPU projection is observed
system-wide CPU percentage multiplied by current cores / candidate cores. Memory
uses the greater of the absolute sampled peak and the percentage-derived peak.
These are capacity hypotheses, **not** execution-time predictions; sampling can
miss spikes and different CPU models need not have equal throughput per core.
At least 80% nominal sampling coverage (`samples * interval / duration`) is
required, but that is only a coarse quality check, not proof of full-job coverage.

## 4. Validate Before Acting

Benchmark baseline and candidate repeatedly on equivalent workloads and cache
states. Agree on acceptable median/tail latency and failure thresholds first.
Compare full job duration, failures/retries, actual billed cost per successful
run, CPU/memory headroom, telemetry overhead, and human/agent review effort.
Interleave baseline/candidate measurements where possible to reduce time bias.
Keep human approval for any subsequent workflow change.

This MVP does not know job conclusions or billing. The example history workflow
selects successful workflows, so its dataset cannot establish failure rates;
collect all outcomes separately during benchmark validation. It does not apply
embedded price tables or infer savings for public/free or self-hosted runners.

Summary-only artifacts omit process lists and command lines, but still include
repository, actor, workflow, branch, and commit metadata. Review their contents,
access controls, and retention. Keep full raw/process artifacts disabled unless
needed and approved. This is community tooling, not an official supported GitHub
optimization service or a feature-parity claim against another provider.