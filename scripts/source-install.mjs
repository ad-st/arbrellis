#!/usr/bin/env node

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {
  PROJECT_ROOT,
  defaultManagedRoot,
  ensureBareRepository,
  findCommand,
  installLaunchers,
  prepareVersion,
  run,
  switchCurrent,
  validateManagedRoot,
  versionFromRevision,
  writeJsonAtomic,
} from './source-management.mjs';

if (process.platform !== 'darwin' && process.env.ARBRELLIS_ALLOW_SOURCE_INSTALL_ANY_PLATFORM !== '1') {
  throw new Error('The managed source installer currently supports macOS only.');
}
if (process.arch !== 'arm64' && process.env.ARBRELLIS_ALLOW_SOURCE_INSTALL_ANY_PLATFORM !== '1') {
  throw new Error('The managed source installer currently supports Apple Silicon only.');
}
const [nodeMajor, nodeMinor] = process.versions.node.split('.').map(Number);
if (nodeMajor < 22 || (nodeMajor === 22 && nodeMinor < 12)) {
  throw new Error(`Node.js 22.12 or newer is required; found ${process.versions.node}.`);
}

const root = validateManagedRoot(process.env.ARBRELLIS_SOURCE_ROOT || defaultManagedRoot());
const pythonPath = findCommand('python3.12');
const pythonVersion = run(pythonPath, ['--version'], { capture: true });
if (!/^Python 3\.12(?:\.|$)/.test(pythonVersion)) {
  throw new Error(`Python 3.12 is required; found ${pythonVersion}.`);
}
const configuration = {
  formatVersion: 1,
  repositoryUrl: 'https://github.com/ad-st/arbrellis.git',
  nodePath: process.execPath,
  npmPath: findCommand('npm'),
  pythonPath,
  applicationsDirectory: process.env.ARBRELLIS_APPLICATIONS_DIR || path.join(os.homedir(), 'Applications'),
  installedAt: new Date().toISOString(),
};
fs.mkdirSync(root, { recursive: true });
writeJsonAtomic(path.join(root, 'config.json'), configuration);

const repository = ensureBareRepository(root, PROJECT_ROOT);
const sourceVersion = JSON.parse(
  fs.readFileSync(path.join(PROJECT_ROOT, 'apps', 'desktop', 'package.json'), 'utf8'),
).version;
const revision = `v${sourceVersion}`;
run('git', [
  '--git-dir', repository,
  'fetch', '--no-tags', 'origin', `refs/tags/${revision}:refs/tags/${revision}`,
]);
const version = versionFromRevision(repository, revision);
console.log(`Preparing Arbrellis ${version} in ${root}`);
const prepared = prepareVersion(root, repository, revision, configuration);
switchCurrent(root, prepared.target);
const launchers = installLaunchers(root, configuration);

console.log(`\nArbrellis ${version} is ready.`);
console.log(`Open: ${launchers.bundle}`);
console.log(`Command: ${launchers.launcher}`);
console.log(`Rollback command: ${launchers.rollbackLauncher}`);
