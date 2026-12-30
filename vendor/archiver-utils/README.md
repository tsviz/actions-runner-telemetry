# Explicit-File Archive Utilities

This private variant is based on `archiver-utils` 5.0.2, distributed under
the included MIT license: https://github.com/archiverjs/archiver-utils/tree/5.0.2

The archive utilities in `index.js` are retained from upstream. `file.js`
retains `exists` but replaces `expand`, `expandMapping`, and
`normalizeFilesArray` with explicit errors. These unused expansion helpers
were the only reason this package depended on `glob`, which brought in the
vulnerable modern `minimatch` dependency (GHSA-p9q2-3w37-w9wr).

The telemetry action supplies explicit paths to `@actions/artifact`, whose
ZIP implementation uses `archiver.file` and `archiver.append`, not these
helpers. This is intentionally not a general-purpose replacement for
`archiver-utils`. The separate `readdir-glob` dependency used by archiver is
unchanged.

Run `npm ci --ignore-scripts`, `npm test`, and `npm run build` after changes.
The tests exercise the real artifact client's ZIP stream and independently
verify its contents with Python's standard-library ZIP reader. The committed
bundles must be rebuilt because action consumers do not run npm install.

Remove the root override and this directory once the normal upstream
dependency tree can be installed without the advisory. Re-run the same
tests and rebuild bundles when returning to upstream.