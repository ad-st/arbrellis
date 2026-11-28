#!/usr/bin/env node

import fs from 'node:fs';
import path from 'node:path';
import {
  defaultManagedRoot,
  switchCurrent,
  validateManagedRoot,
} from './source-management.mjs';

const root = validateManagedRoot(process.env.ARBRELLIS_SOURCE_ROOT || defaultManagedRoot());
const versionsDirectory = path.join(root, 'versions');
const current = fs.realpathSync(path.join(root, 'current'));
const requested = process.argv[2]?.replace(/^v/, '');
const candidates = fs.readdirSync(versionsDirectory, { withFileTypes: true })
  .filter(entry => entry.isDirectory())
  .map(entry => {
    const directory = path.join(versionsDirectory, entry.name);
    try {
      const marker = JSON.parse(fs.readFileSync(path.join(directory, '.arbrellis-ready.json'), 'utf8'));
      return { directory, marker };
    } catch { return null; }
  })
  .filter(Boolean)
  .filter(candidate => path.resolve(candidate.directory) !== path.resolve(current))
  .filter(candidate => !requested || candidate.marker.version === requested)
  .sort((left, right) => String(right.marker.preparedAt).localeCompare(String(left.marker.preparedAt)));

if (!candidates.length) {
  throw new Error(requested ? `Managed version ${requested} is not available.` : 'No previous managed version is available.');
}
switchCurrent(root, candidates[0].directory);
console.log(`Arbrellis will use version ${candidates[0].marker.version} on its next launch.`);
