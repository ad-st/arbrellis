const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

if (process.platform !== 'darwin' || process.arch !== 'arm64') {
  console.error('The macOS checksum manifest must be produced on Apple Silicon macOS.');
  process.exit(1);
}

const distDirectory = path.resolve(__dirname, '..', 'dist');
const artifacts = fs.readdirSync(distDirectory)
  .filter(name => /\.(?:dmg|zip)$/.test(name))
  .sort();

if (!artifacts.length) {
  console.error('No macOS release artifacts were found.');
  process.exit(1);
}

const lines = artifacts.map(name => {
  const digest = crypto.createHash('sha256')
    .update(fs.readFileSync(path.join(distDirectory, name)))
    .digest('hex');
  return `${digest}  ${name}`;
});
fs.writeFileSync(
  path.join(distDirectory, 'SHA256SUMS-macos-arm64'),
  `${lines.join('\n')}\n`,
);
