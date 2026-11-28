#!/usr/bin/env node

import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import {
  prepareVersion,
  pruneVersions,
  readConfiguration,
  run,
  switchCurrent,
  validateManagedRoot,
  waitForProcessExit,
  writeJsonAtomic,
} from './source-management.mjs';

function argument(name) {
  const index = process.argv.indexOf(name);
  if (index < 0 || !process.argv[index + 1]) throw new Error(`Missing ${name}.`);
  return process.argv[index + 1];
}

const root = validateManagedRoot(argument('--root'));
const tag = argument('--tag');
const parentPid = Number(argument('--parent-pid'));
const readyFile = argument('--ready-file');
if (!/^v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/.test(tag)) throw new Error('Invalid release tag.');
if (!Number.isInteger(parentPid) || parentPid < 1) throw new Error('Invalid parent process ID.');
const configuration = readConfiguration(root);
const repository = path.join(root, 'repository.git');

try {
  console.log(`[${new Date().toISOString()}] Preparing ${tag}`);
  run('git', [
    '--git-dir', repository,
    'fetch', '--no-tags', 'origin', `refs/tags/${tag}:refs/tags/${tag}`,
  ]);
  const prepared = prepareVersion(root, repository, tag, configuration);
  writeJsonAtomic(readyFile, { ok: true, version: prepared.version });
  await waitForProcessExit(parentPid);
  let previous = null;
  try { previous = fs.realpathSync(path.join(root, 'current')); } catch { /* First managed launch. */ }
  switchCurrent(root, prepared.target);
  pruneVersions(root, repository, new Set([prepared.target, previous].filter(Boolean)));
  console.log(`[${new Date().toISOString()}] Switched to ${tag}`);
  const log = fs.openSync(path.join(root, 'launch.log'), 'a');
  const child = spawn(path.join(root, 'bin', 'arbrellis'), [], {
    detached: true,
    stdio: ['ignore', log, log],
    env: { ...process.env, ARBRELLIS_MANAGED_SOURCE_ROOT: root },
  });
  child.on('error', error => {
    console.error('Could not relaunch Arbrellis:', error);
  });
  fs.closeSync(log);
  child.unref();
} catch (error) {
  writeJsonAtomic(readyFile, {
    ok: false,
    error: error instanceof Error ? error.message : String(error),
  });
  console.error(error);
  process.exitCode = 1;
}
