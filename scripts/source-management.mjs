import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const OFFICIAL_REPOSITORY = 'https://github.com/ad-st/arbrellis.git';
export const PROJECT_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

export function shellQuote(value) {
  return `'${String(value).replaceAll("'", "'\\''")}'`;
}

export function run(command, args, options = {}) {
  const result = spawnSync(command, args, {
    cwd: options.cwd,
    env: options.env || process.env,
    encoding: 'utf8',
    stdio: options.capture ? ['ignore', 'pipe', 'pipe'] : 'inherit',
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    const detail = options.capture ? `\n${result.stderr || result.stdout || ''}` : '';
    throw new Error(`${path.basename(command)} failed with exit code ${result.status}.${detail}`);
  }
  return options.capture ? String(result.stdout).trim() : '';
}

export function findCommand(name) {
  return run('/bin/sh', ['-lc', `command -v ${shellQuote(name)}`], { capture: true });
}

export function defaultManagedRoot() {
  return path.join(os.homedir(), 'Library', 'Application Support', 'Arbrellis', 'source');
}

export function validateManagedRoot(root) {
  const resolved = path.resolve(root);
  if (resolved === path.parse(resolved).root || resolved === os.homedir()) {
    throw new Error('Refusing to use an unsafe managed source directory.');
  }
  return resolved;
}

export function readConfiguration(root) {
  return JSON.parse(fs.readFileSync(path.join(validateManagedRoot(root), 'config.json'), 'utf8'));
}

export function writeJsonAtomic(file, value) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const temporary = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(temporary, `${JSON.stringify(value, null, 2)}\n`, { mode: 0o600 });
  fs.renameSync(temporary, file);
}

export function ensureBareRepository(root, source = PROJECT_ROOT) {
  const repository = path.join(root, 'repository.git');
  if (!fs.existsSync(repository)) {
    run('git', ['clone', '--bare', source, repository]);
    run('git', ['--git-dir', repository, 'remote', 'set-url', 'origin', OFFICIAL_REPOSITORY]);
  }
  return repository;
}

function safeVersionDirectory(root, version) {
  if (!/^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/.test(version)) {
    throw new Error(`Invalid source version: ${version}`);
  }
  const versions = path.join(root, 'versions');
  const target = path.resolve(versions, `v${version}`);
  if (path.dirname(target) !== path.resolve(versions)) throw new Error('Unsafe version directory.');
  return target;
}

export function versionFromRevision(repository, revision) {
  const raw = run('git', [
    '--git-dir', repository,
    'show', `${revision}:apps/desktop/package.json`,
  ], { capture: true });
  const version = JSON.parse(raw).version;
  if (revision.startsWith('v') && revision.slice(1) !== version) {
    throw new Error(`Release tag ${revision} contains application version ${version}.`);
  }
  return version;
}

function buildEnvironment(configuration, versionDirectory) {
  const executableDirectory = path.dirname(configuration.nodePath);
  const virtualEnvironment = path.join(versionDirectory, '.venv', 'bin');
  return {
    ...process.env,
    PATH: `${virtualEnvironment}:${executableDirectory}:${process.env.PATH || ''}`,
  };
}

export function prepareVersion(root, repository, revision, configuration) {
  const version = versionFromRevision(repository, revision);
  const target = safeVersionDirectory(root, version);
  const readyMarker = path.join(target, '.arbrellis-ready.json');
  const ready = (() => {
    try { return JSON.parse(fs.readFileSync(readyMarker, 'utf8')); } catch { return null; }
  })();
  if (ready?.revision === revision) return { target, version, reused: true };
  fs.mkdirSync(path.dirname(target), { recursive: true });
  if (fs.existsSync(target)) {
    try { run('git', ['--git-dir', repository, 'worktree', 'remove', '--force', target]); } catch {
      fs.rmSync(target, { recursive: true, force: true });
    }
  }
  run('git', ['--git-dir', repository, 'worktree', 'add', '--detach', target, revision]);
  try {
    run(configuration.pythonPath, ['-m', 'venv', path.join(target, '.venv')]);
    const python = path.join(target, '.venv', 'bin', 'python');
    run(python, [
      '-m', 'pip', 'install', '--disable-pip-version-check',
      '-r', path.join(target, 'requirements', 'runtime-macos.txt'),
    ], { cwd: target });
    const environment = buildEnvironment(configuration, target);
    run(configuration.npmPath, ['ci'], { cwd: target, env: environment });
    run(configuration.npmPath, ['run', 'check'], { cwd: target, env: environment });
    writeJsonAtomic(readyMarker, {
      version,
      revision,
      preparedAt: new Date().toISOString(),
    });
    return { target, version, reused: false };
  } catch (error) {
    try { run('git', ['--git-dir', repository, 'worktree', 'remove', '--force', target]); } catch { /* Preserve original failure. */ }
    throw error;
  }
}

export function switchCurrent(root, versionDirectory) {
  const relative = path.relative(root, versionDirectory);
  if (relative.startsWith('..') || path.isAbsolute(relative)) throw new Error('Version is outside the managed source directory.');
  const current = path.join(root, 'current');
  const temporary = path.join(root, `.current-${process.pid}`);
  try { fs.unlinkSync(temporary); } catch (error) { if (error.code !== 'ENOENT') throw error; }
  fs.symlinkSync(relative, temporary);
  fs.renameSync(temporary, current);
}

export function pruneVersions(root, repository, keep) {
  const versions = path.join(root, 'versions');
  if (!fs.existsSync(versions)) return;
  const protectedPaths = new Set([...keep].map(item => path.resolve(item)));
  for (const entry of fs.readdirSync(versions, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const candidate = path.resolve(versions, entry.name);
    if (protectedPaths.has(candidate) || !fs.existsSync(path.join(candidate, '.arbrellis-ready.json'))) continue;
    run('git', ['--git-dir', repository, 'worktree', 'remove', '--force', candidate]);
  }
}

function plistEscape(value) {
  return String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
}

export function installLaunchers(root, configuration) {
  const binDirectory = path.join(root, 'bin');
  fs.mkdirSync(binDirectory, { recursive: true });
  const launcher = path.join(binDirectory, 'arbrellis');
  fs.writeFileSync(launcher, `#!/bin/sh
set -eu
ROOT=${shellQuote(root)}
NODE=${shellQuote(configuration.nodePath)}
CURRENT="$ROOT/current"
VERSION="$(basename "$(readlink "$CURRENT")")"
export ARBRELLIS_MANAGED_SOURCE_ROOT="$ROOT"
export ARBRELLIS_SOURCE_VERSION="${'${VERSION#v}'}"
cd "$CURRENT"
exec "$NODE" "$CURRENT/node_modules/electron/cli.js" "$CURRENT/apps/desktop" "$@"
`, { mode: 0o755 });
  const rollbackLauncher = path.join(binDirectory, 'arbrellis-rollback');
  fs.writeFileSync(rollbackLauncher, `#!/bin/sh
set -eu
ROOT=${shellQuote(root)}
NODE=${shellQuote(configuration.nodePath)}
exec "$NODE" "$ROOT/current/scripts/source-rollback.mjs" "$@"
`, { mode: 0o755 });

  const applications = configuration.applicationsDirectory;
  const bundle = path.join(applications, 'Arbrellis Source.app');
  const contents = path.join(bundle, 'Contents');
  const executableDirectory = path.join(contents, 'MacOS');
  fs.mkdirSync(executableDirectory, { recursive: true });
  fs.writeFileSync(path.join(executableDirectory, 'Arbrellis Source'), `#!/bin/sh
exec ${shellQuote(launcher)} "$@"
`, { mode: 0o755 });
  fs.writeFileSync(path.join(contents, 'Info.plist'), `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleExecutable</key><string>Arbrellis Source</string>
  <key>CFBundleIdentifier</key><string>io.github.adst.arbrellis.source</string>
  <key>CFBundleName</key><string>${plistEscape('Arbrellis Source')}</string>
  <key>CFBundleDisplayName</key><string>${plistEscape('Arbrellis Source')}</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
`);
  return { bundle, launcher, rollbackLauncher };
}

export async function waitForProcessExit(pid, timeoutMs = 120_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try { process.kill(pid, 0); } catch (error) {
      if (error.code === 'ESRCH') return;
      throw error;
    }
    await new Promise(resolve => setTimeout(resolve, 300));
  }
  throw new Error('Arbrellis did not exit in time to finish the update.');
}
