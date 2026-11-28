import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';

import {
  shellQuote,
  switchCurrent,
  validateManagedRoot,
} from '../scripts/source-management.mjs';

test('shell quoting preserves apostrophes', () => {
  assert.equal(shellQuote("Amy's Mac"), "'Amy'\\''s Mac'");
});

test('managed root rejects broad destructive targets', () => {
  assert.throws(() => validateManagedRoot(os.homedir()));
  assert.throws(() => validateManagedRoot(path.parse(process.cwd()).root));
});

test('current version switch is an atomic relative symlink', t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'arbrellis-source-test-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const version = path.join(root, 'versions', 'v1.2.3');
  fs.mkdirSync(version, { recursive: true });
  switchCurrent(root, version);
  assert.equal(fs.readlinkSync(path.join(root, 'current')), path.join('versions', 'v1.2.3'));
  assert.equal(fs.realpathSync(path.join(root, 'current')), fs.realpathSync(version));
});
