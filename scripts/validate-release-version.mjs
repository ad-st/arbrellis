#!/usr/bin/env node

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const workspaceVersion = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8')).version;
const desktopVersion = JSON.parse(
  fs.readFileSync(path.join(root, 'apps', 'desktop', 'package.json'), 'utf8'),
).version;
if (workspaceVersion !== desktopVersion) {
  throw new Error(`Workspace version ${workspaceVersion} does not match desktop version ${desktopVersion}.`);
}
if (!/^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/.test(desktopVersion)) {
  throw new Error(`Invalid release version: ${desktopVersion}`);
}
const tag = process.argv[2];
if (tag && tag !== `v${desktopVersion}`) {
  throw new Error(`Release tag ${tag} does not match application version v${desktopVersion}.`);
}
console.log(`Release version ${desktopVersion} is consistent.`);
