const { spawn } = require('node:child_process');
const fs = require('node:fs');
const https = require('node:https');
const path = require('node:path');

const RELEASE_API = 'https://api.github.com/repos/ad-st/arbrellis/releases/latest';
const RELEASE_PAGE = 'https://github.com/ad-st/arbrellis/releases/latest';
const CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000;

function parseVersion(value) {
  const match = String(value || '').trim().match(/^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$/);
  if (!match) return null;
  return {
    raw: `${match[1]}.${match[2]}.${match[3]}${match[4] ? `-${match[4]}` : ''}`,
    numbers: match.slice(1, 4).map(Number),
    prerelease: match[4] || null,
  };
}

function compareVersions(left, right) {
  const a = parseVersion(left);
  const b = parseVersion(right);
  if (!a || !b) throw new Error('Invalid release version.');
  for (let index = 0; index < 3; index += 1) {
    if (a.numbers[index] !== b.numbers[index]) return a.numbers[index] - b.numbers[index];
  }
  if (a.prerelease === b.prerelease) return 0;
  if (a.prerelease === null) return 1;
  if (b.prerelease === null) return -1;
  return a.prerelease.localeCompare(b.prerelease);
}

function requestJson(url) {
  return new Promise((resolve, reject) => {
    const request = https.get(url, {
      headers: {
        Accept: 'application/vnd.github+json',
        'User-Agent': 'Arbrellis-Update-Checker',
        'X-GitHub-Api-Version': '2022-11-28',
      },
      timeout: 12_000,
    }, response => {
      let body = '';
      response.setEncoding('utf8');
      response.on('data', chunk => { body += chunk; });
      response.on('end', () => {
        if (response.statusCode !== 200) {
          reject(new Error(`GitHub returned HTTP ${response.statusCode}.`));
          return;
        }
        try { resolve(JSON.parse(body)); } catch { reject(new Error('GitHub returned invalid update metadata.')); }
      });
    });
    request.on('timeout', () => request.destroy(new Error('Update check timed out.')));
    request.on('error', reject);
  });
}

function requestRedirectLocation(url) {
  return new Promise((resolve, reject) => {
    const request = https.get(url, {
      headers: { 'User-Agent': 'Arbrellis-Update-Checker' },
      timeout: 12_000,
    }, response => {
      response.resume();
      if (![301, 302, 303, 307, 308].includes(response.statusCode)) {
        reject(new Error(`GitHub release page returned HTTP ${response.statusCode}.`));
        return;
      }
      const location = response.headers.location;
      if (!location) {
        reject(new Error('GitHub release page returned no redirect.'));
        return;
      }
      resolve(location);
    });
    request.on('timeout', () => request.destroy(new Error('Release-page check timed out.')));
    request.on('error', reject);
  });
}

function releaseFromLatestRedirect(location) {
  const target = new URL(location, RELEASE_PAGE);
  if (target.origin !== 'https://github.com') {
    throw new Error('GitHub returned an unexpected release redirect.');
  }
  const match = target.pathname.match(/^\/ad-st\/arbrellis\/releases\/tag\/([^/]+)\/?$/);
  if (!match) throw new Error('GitHub returned an invalid release redirect.');
  const tag = decodeURIComponent(match[1]);
  if (!parseVersion(tag)) throw new Error('GitHub returned an invalid release tag.');
  return {
    tag_name: tag,
    html_url: target.toString(),
    name: tag,
    draft: false,
    prerelease: false,
  };
}

async function requestLatestRelease({
  requestApi = requestJson,
  requestRedirect = requestRedirectLocation,
} = {}) {
  try {
    return await requestApi(RELEASE_API);
  } catch (apiError) {
    try {
      return releaseFromLatestRedirect(await requestRedirect(RELEASE_PAGE));
    } catch (pageError) {
      const apiMessage = apiError instanceof Error ? apiError.message : String(apiError);
      const pageMessage = pageError instanceof Error ? pageError.message : String(pageError);
      throw new Error(`${apiMessage} Release-page fallback failed: ${pageMessage}`);
    }
  }
}

function readJson(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); } catch { return null; }
}

function writeJsonAtomic(file, value) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const temporary = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(temporary, `${JSON.stringify(value, null, 2)}\n`, { mode: 0o600 });
  fs.renameSync(temporary, file);
}

function createUpdateManager({ app, repositoryRoot }) {
  const packageMetadata = require('./package.json');
  const currentVersion = packageMetadata.version;
  const managedRoot = process.env.ARBRELLIS_MANAGED_SOURCE_ROOT
    ? path.resolve(process.env.ARBRELLIS_MANAGED_SOURCE_ROOT)
    : null;
  const stateFile = path.join(app.getPath('userData'), 'update-state.json');
  let lastStatus = null;

  function normalizeRelease(release) {
    const latest = parseVersion(release?.tag_name);
    if (!latest || release?.draft || release?.prerelease) {
      throw new Error('The latest GitHub release is not a stable semantic version.');
    }
    const available = compareVersions(latest.raw, currentVersion) > 0;
    return {
      state: available ? 'available' : 'current',
      currentVersion,
      latestVersion: latest.raw,
      tag: release.tag_name,
      releaseUrl: release.html_url,
      releaseName: release.name || release.tag_name,
      checkedAt: new Date().toISOString(),
      managedSource: Boolean(managedRoot),
      canInstall: available && Boolean(managedRoot) && !app.isPackaged,
      message: available
        ? (managedRoot && !app.isPackaged
          ? `Arbrellis ${latest.raw} is ready to install.`
          : `Arbrellis ${latest.raw} is available. This installation must be updated manually.`)
        : `Arbrellis ${currentVersion} is current.`,
    };
  }

  async function check({ force = false } = {}) {
    const cached = readJson(stateFile);
    const cachedTime = Date.parse(cached?.checkedAt || '');
    if (!force && cached?.currentVersion === currentVersion && Number.isFinite(cachedTime)
        && Date.now() - cachedTime < CHECK_INTERVAL_MS) {
      lastStatus = { ...cached, managedSource: Boolean(managedRoot), canInstall: Boolean(cached.state === 'available' && managedRoot && !app.isPackaged) };
      return lastStatus;
    }
    try {
      lastStatus = normalizeRelease(await requestLatestRelease());
      writeJsonAtomic(stateFile, lastStatus);
      return lastStatus;
    } catch (error) {
      lastStatus = {
        state: 'error',
        currentVersion,
        checkedAt: new Date().toISOString(),
        managedSource: Boolean(managedRoot),
        canInstall: false,
        message: error instanceof Error ? error.message : String(error),
      };
      return lastStatus;
    }
  }

  async function install() {
    const status = lastStatus?.state === 'available' ? lastStatus : await check({ force: true });
    if (!status.canInstall || !managedRoot || !status.tag) {
      throw new Error('This installation cannot install the available update automatically.');
    }
    const configuration = readJson(path.join(managedRoot, 'config.json'));
    const nodePath = configuration?.nodePath;
    if (!nodePath || !fs.existsSync(nodePath)) {
      throw new Error('The managed source installation cannot find its configured Node.js runtime.');
    }
    const helper = path.join(repositoryRoot(), 'scripts', 'source-update.mjs');
    if (!fs.existsSync(helper)) throw new Error('The source update helper is missing.');
    const readyFile = path.join(managedRoot, `update-ready-${process.pid}.json`);
    try { fs.unlinkSync(readyFile); } catch (error) { if (error.code !== 'ENOENT') throw error; }
    const log = fs.openSync(path.join(managedRoot, 'update.log'), 'a');
    const child = spawn(nodePath, [
      helper,
      '--root', managedRoot,
      '--tag', status.tag,
      '--parent-pid', String(process.pid),
      '--ready-file', readyFile,
    ], {
      detached: true,
      stdio: ['ignore', log, log],
      env: { ...process.env, ARBRELLIS_MANAGED_SOURCE_ROOT: managedRoot },
    });
    let helperError = null;
    child.on('error', error => { helperError = error; });
    fs.closeSync(log);
    child.unref();
    const deadline = Date.now() + 30 * 60 * 1000;
    while (Date.now() < deadline) {
      if (helperError) throw helperError;
      const ready = readJson(readyFile);
      if (ready) {
        try { fs.unlinkSync(readyFile); } catch { /* Best-effort transient cleanup. */ }
        if (!ready.ok) throw new Error(ready.error || 'The source update could not be prepared.');
        return { started: true, version: ready.version || status.latestVersion };
      }
      if (child.exitCode !== null) throw new Error('The source update helper stopped unexpectedly.');
      await new Promise(resolve => setTimeout(resolve, 500));
    }
    throw new Error('Timed out while preparing the source update.');
  }

  return { check, install };
}

module.exports = {
  CHECK_INTERVAL_MS,
  compareVersions,
  createUpdateManager,
  parseVersion,
  releaseFromLatestRedirect,
  requestLatestRelease,
};
