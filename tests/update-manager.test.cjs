const assert = require('node:assert/strict');
const test = require('node:test');

const {
  compareVersions,
  parseVersion,
  releaseFromLatestRedirect,
  requestLatestRelease,
} = require('../apps/desktop/update-manager.cjs');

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

test('parses only release redirects for the official repository', () => {
  const release = releaseFromLatestRedirect('/ad-st/arbrellis/releases/tag/v1.2.3');
  assert.equal(release.tag_name, 'v1.2.3');
  assert.equal(release.html_url, 'https://github.com/ad-st/arbrellis/releases/tag/v1.2.3');
  assert.throws(
    () => releaseFromLatestRedirect('https://example.com/ad-st/arbrellis/releases/tag/v1.2.3'),
    /unexpected release redirect/,
  );
  assert.throws(
    () => releaseFromLatestRedirect('/someone-else/arbrellis/releases/tag/v1.2.3'),
    /invalid release redirect/,
  );
});

test('falls back to the public release redirect when the GitHub API returns 403', async () => {
  const release = await requestLatestRelease({
    requestApi: async () => { throw new Error('GitHub returned HTTP 403.'); },
    requestRedirect: async () => '/ad-st/arbrellis/releases/tag/v0.2.0',
  });
  assert.equal(release.tag_name, 'v0.2.0');
  assert.equal(release.draft, false);
  assert.equal(release.prerelease, false);
});
