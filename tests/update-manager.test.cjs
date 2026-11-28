const assert = require('node:assert/strict');
const test = require('node:test');

const { compareVersions, parseVersion } = require('../apps/desktop/update-manager.cjs');

test('parses release tags and semantic versions', () => {
  assert.equal(parseVersion('v1.2.3').raw, '1.2.3');
  assert.equal(parseVersion('1.2.3-beta.1').prerelease, 'beta.1');
  assert.equal(parseVersion('main'), null);
});

test('orders patch, minor, major, and prerelease versions', () => {
  assert.ok(compareVersions('0.1.2', '0.1.1') > 0);
  assert.ok(compareVersions('0.2.0', '0.1.9') > 0);
  assert.ok(compareVersions('1.0.0', '0.99.99') > 0);
  assert.ok(compareVersions('1.0.0-beta.1', '1.0.0') < 0);
  assert.equal(compareVersions('v1.2.3', '1.2.3'), 0);
});
