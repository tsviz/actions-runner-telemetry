const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { test } = require('node:test');
const { pathToFileURL } = require('node:url');

test('artifact dependencies do not include modern glob or minimatch', () => {
  const lock = require('./package-lock.json');
  for (const [location, dependency] of Object.entries(lock.packages)) {
    assert.ok(!location.endsWith('/glob'), `Unexpected glob dependency: ${location}`);
    if (location.endsWith('/minimatch')) {
      assert.equal(dependency.version, '5.1.9');
    }
  }
});

test('unused file expansion fails explicitly instead of falling back to glob', () => {
  const { file } = require('archiver-utils');
  assert.equal(file.exists(__filename), true);
  assert.equal(file.exists(path.join(__dirname, 'missing-telemetry-fixture')), false);
  for (const helper of ['expand', 'expandMapping', 'normalizeFilesArray']) {
    assert.throws(() => file[helper](['**/*']), /explicit file paths/);
  }
});

test('post action uploads existing reports after an explicit stop without regenerating them', () => {
  const workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'telemetry-post-upload-'));
  try {
    const reports = ['telemetry-report.md', 'telemetry-dashboard.html', 'telemetry-raw.json', 'telemetry-samples.csv', 'telemetry-summary.json'];
    for (const report of reports) fs.writeFileSync(path.join(workspace, report), 'existing report\n');
    fs.writeFileSync(path.join(workspace, '.telemetry_data.json'), '{"samples":[]}');
    fs.writeFileSync(path.join(workspace, '.telemetry_report_done'), 'already generated');
    const outputFile = path.join(workspace, 'outputs');
    for (const settings of [
      { input: 'false', state: 'true', uploads: true },
      { input: 'true', state: '', uploads: true },
      { input: 'false', state: 'false', uploads: false }
    ]) {
      fs.writeFileSync(outputFile, '');
      const result = spawnSync(process.execPath, [path.join(__dirname, 'src/post.js')], {
        cwd: workspace,
        encoding: 'utf8',
        timeout: 15000,
        env: {
          ...process.env,
          GITHUB_WORKSPACE: workspace,
          GITHUB_OUTPUT: outputFile,
          ACTIONS_RUNTIME_TOKEN: '',
          ACTIONS_RUNTIME_URL: '',
          ACTIONS_RESULTS_URL: '',
          INPUT_ENABLED: 'true',
          'INPUT_UPLOAD-ARTIFACTS': settings.input,
          'INPUT_ARTIFACT-NAME': 'explicit-stop-reports',
          'STATE_upload-artifacts': settings.state,
          'STATE_artifact-name': ''
        }
      });
      assert.equal(result.status, 0, result.stderr || String(result.error));
      assert.doesNotMatch(result.stdout, /Generating Telemetry Report/);
      if (settings.uploads) {
        assert.match(result.stdout, /Uploading 5 telemetry files as artifact: explicit-stop-reports/);
        assert.match(result.stdout, /ACTIONS_RUNTIME_TOKEN/);
      } else {
        assert.doesNotMatch(result.stdout, /Uploading .*telemetry files/);
      }
      assert.equal(fs.readFileSync(outputFile, 'utf8').trim().split('\n').length, 5);
      assert.equal(fs.readFileSync(path.join(workspace, '.telemetry_report_done'), 'utf8'), 'already generated');
      for (const report of reports) assert.equal(fs.readFileSync(path.join(workspace, report), 'utf8'), 'existing report\n');
    }
  } finally {
    fs.rmSync(workspace, { recursive: true, force: true });
  }
});

test('artifact client archives explicit paths without interpreting patterns', async () => {
  const workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'telemetry-archive-'));
  try {
    const contents = {
      'telemetry-report.md': '# Report\n',
      'telemetry-dashboard.html': '<html>Report</html>\n',
      'telemetry-raw.json': '{"samples":[]}\n',
      'telemetry-samples.csv': 'time,cpu\n0,10\n',
      'telemetry-summary.json': '{"cpu":10}\n',
      'nested/literal[1]{report}.txt': 'Literal file name\n',
      'empty.txt': '',
      'binary.dat': Buffer.from([0, 1, 127, 128, 255]),
      'large.txt': 'telemetry sample\n'.repeat(100000)
    };
    const specification = [];
    for (const [name, content] of Object.entries(contents)) {
      const sourcePath = path.join(workspace, name);
      fs.mkdirSync(path.dirname(sourcePath), { recursive: true });
      fs.writeFileSync(sourcePath, content);
      specification.push({ sourcePath, destinationPath: name, stats: fs.lstatSync(sourcePath) });
    }
    specification.push({ sourcePath: null, destinationPath: 'empty-directory/' });
    if (process.platform !== 'win32') {
      const sourcePath = path.join(workspace, 'report-link');
      fs.symlinkSync(path.join(workspace, 'telemetry-report.md'), sourcePath);
      specification.push({ sourcePath, destinationPath: 'report-link', stats: fs.lstatSync(sourcePath) });
      contents['report-link'] = contents['telemetry-report.md'];
    }
    const zipModule = path.join(__dirname, 'node_modules/@actions/artifact/lib/internal/upload/zip.js');
    const { createZipUploadStream } = await import(pathToFileURL(zipModule).href);
    for (const compressionLevel of [0, 6, 9]) {
      const stream = await createZipUploadStream(specification, compressionLevel);
      const chunks = [];
      for await (const chunk of stream) chunks.push(chunk);
      const archive = path.join(workspace, `archive-${compressionLevel}.zip`);
      fs.writeFileSync(archive, Buffer.concat(chunks));
      const check = spawnSync(process.platform === 'win32' ? 'python' : 'python3', ['-c',
        'import base64,json,sys,zipfile\n' +
        'with zipfile.ZipFile(sys.argv[1]) as archive:\n' +
        ' assert archive.testzip() is None\n' +
        ' print(json.dumps({entry.filename:base64.b64encode(archive.read(entry)).decode() for entry in archive.infolist()}))',
        archive
      ], { encoding: 'utf8', maxBuffer: 8 * 1024 * 1024 });
      assert.equal(check.status, 0, check.stderr || String(check.error));
      const actual = JSON.parse(check.stdout);
      const expected = Object.fromEntries(Object.entries(contents).map(([name, content]) => [name, Buffer.from(content).toString('base64')]));
      expected['empty-directory/'] = '';
      assert.deepEqual(actual, expected);
    }
  } finally {
    fs.rmSync(workspace, { recursive: true, force: true });
  }
});