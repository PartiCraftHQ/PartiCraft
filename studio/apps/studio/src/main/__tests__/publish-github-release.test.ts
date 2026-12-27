import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  copyFileSync,
  mkdirSync,
  mkdtempDisposableSync,
  readFileSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, expect, it } from 'vitest';
import pkg from '../../../package.json';

const script = path.resolve(__dirname, '../../../../../scripts/publish-github-release.mjs');
const sample = Buffer.from('PartiCraft installer fixture');
let temp: ReturnType<typeof mkdtempDisposableSync>;
let asset: string;
let out: string;
let transport: string;
let notes: string;
const publicCommit = 'a'.repeat(40);
const reviewedNotes = '- **Studio.** Fix export.';

beforeEach(() => {
  temp = mkdtempDisposableSync(path.join(tmpdir(), '发版 测试-'));
  asset = path.join(temp.path, `PartiCraft-UnifiedMPM-v${pkg.version}-Setup.exe`);
  out = path.join(temp.path, '发布 说明');
  transport = path.join(temp.path, 'offline.cjs');
  writeFileSync(asset, sample);
  notes = path.join(temp.path, '公开说明.md');
  writeFileSync(notes, reviewedNotes + '\n');
  // Intercept every request in the child process, including accidental dry-run requests.
  writeFileSync(
    transport,
    `
    globalThis.fetch = async (url, { method, body }) => {
      if (process.argv.includes('--dry-run')) throw Error('Network in dry-run');
      const { pathname, searchParams } = new URL(url);
      const data = typeof body === 'string' ? JSON.parse(body) : {};
      console.log(method, pathname, searchParams.get('name') || '', data.draft);
      if (method === 'GET' && pathname.includes('/git/ref/tags/')) {
        return Response.json({ ref: process.env.FIXTURE === 'tag' ? 'refs/tags/v${pkg.version}' : '' });
      }
      if (data.tag_name) {
        if (data.body !== ${JSON.stringify(reviewedNotes)}) throw Error('Unexpected notes');
        const expected = process.env.FIXTURE === 'tag' ? undefined : '${publicCommit}';
        if (data.target_commitish !== expected) throw Error('Unexpected public commit');
      }
      const draft = { id: 5, draft: true, tag_name: 'v${pkg.version}', assets: [],
        upload_url: 'https://uploads.github.com/repos/team/app/releases/5/assets{?name,label}' };
      if (method === 'GET') {
        if (process.env.FIXTURE === 'replace') return Response.json([{...draft, draft: false,
          assets: [{id: 4, name: 'release-info.json'}]}]);
        return Response.json(process.env.FIXTURE === 'resume' ? [draft] : []);
      }
      if (body instanceof Blob) {
        if (process.env.FIXTURE === 'fail') return new Response(null, {status: 422});
        const bytes = await body.arrayBuffer();
        return Response.json({ state: 'uploaded', size: bytes.byteLength, id: 7 });
      }
      if (method === 'POST') return Response.json(draft);
      return Response.json({html_url: 'https://github.com/team/app/releases/tag/' + data.tag_name});
    };
  `
  );
});
afterEach(() => temp.remove());

function run(args: string[], entry = script, mode = '') {
  return spawnSync(process.execPath, ['--require', transport, entry, ...args], {
    windowsHide: true,
    encoding: 'utf8',
    cwd: temp.path,
    env: {
      ...process.env,
      PARTICRAFT_GITHUB_REPO: 'team/app',
      GITHUB_TOKEN: 'fixture',
      GH_TOKEN: '',
      PARTICRAFT_UPDATE_SIGNING_KEY_PEM: '',
      FIXTURE: mode,
      PARTICRAFT_RELEASES_DIR: path.join(temp.path, 'sample_releases_root'),
    },
  });
}

function publish(mode = '', extra: string[] = []) {
  return run(
    ['--notes-file', notes, '--public-commit', publicCommit, '--asset', asset, ...extra],
    script,
    mode
  );
}

it('runs the native CLI offline and hashes explicit assets without exposing local paths', () => {
  const result = run(['--dry-run', '--notes-file', notes, '--out-dir', out, '--asset', asset]);
  expect(result.status, result.stderr).toBe(0);
  const raw = readFileSync(path.join(out, 'release-info.json'), 'utf8');
  expect(raw).not.toContain(temp.path);
  const info = JSON.parse(raw);
  expect(info).toMatchObject({
    version: pkg.version,
    tag: `v${pkg.version}`,
    repo: 'team/app',
    assets: [
      {
        name: path.basename(asset),
        size: sample.length,
        sha256: createHash('sha256').update(sample).digest('hex'),
      },
    ],
  });
  expect(Date.parse(info.publishedAt)).toBeGreaterThan(0);
  expect(readFileSync(path.join(out, 'release-notes.md'), 'utf8')).toBe(reviewedNotes + '\n');
});

it('checks the public version and scans only matching desktop installers', () => {
  const base = path.join(temp.path, 'workspace', 'dev', 'frontend-studio');
  const entry = path.join(base, 'scripts', 'publish-github-release.mjs');
  const contract = path.join(base, 'contracts/solver_public');
  const releases = path.join(temp.path, 'sample_releases_root', 'v3.1.4', '软件');
  const app = path.join(base, 'apps/studio');
  for (const dir of [path.dirname(entry), contract, releases, app])
    mkdirSync(dir, { recursive: true });
  copyFileSync(script, entry);
  writeFileSync(path.join(contract, 'VERSION'), '3.1.4\n');
  writeFileSync(path.join(app, 'package.json'), '{"version":"3.1.3"}');
  writeFileSync(path.join(releases, 'PartiCraft-UnifiedMPM-v3.1.4-Setup.exe'), sample);
  writeFileSync(path.join(releases, 'PartiCraft-UnifiedMPM-v3.1.3-Setup.exe'), sample);
  const args = ['--dry-run', '--notes-file', notes, '--out-dir', out];
  const mismatch = run(args, entry);
  expect(mismatch.status).not.toBe(0);
  expect(mismatch.stderr).toMatch(/version mismatch/i);
  const allowed = run([...args, '--allow-version-mismatch'], entry);
  expect(allowed.status, allowed.stderr).toBe(0);
  expect(readFileSync(path.join(out, 'release-notes.md'), 'utf8')).toBe(
    '- **Studio.** Fix export.\n'
  );
  expect(JSON.parse(readFileSync(path.join(out, 'release-info.json'), 'utf8')).assets).toEqual([
    expect.objectContaining({ name: 'PartiCraft-UnifiedMPM-v3.1.4-Setup.exe' }),
  ]);
});

it('requires reviewed public notes and rejects short commit IDs before publishing', () => {
  const missing = run(['--asset', asset]);
  expect(missing.status).toBe(1);
  expect(missing.stderr).toContain('Provide reviewed public --notes-file');
  expect(missing.stdout).toBe('');
  const short = run(['--notes-file', notes, '--public-commit', 'abc1234', '--asset', asset]);
  expect(short.status).toBe(1);
  expect(short.stderr).toContain('--public-commit must be a full public commit SHA');
  expect(short.stdout).toBe('');
});

it('requires an existing public tag when no public commit is specified', () => {
  const args = ['--notes-file', notes, '--asset', asset];
  const missing = run(args);
  expect(missing.status).toBe(1);
  expect(missing.stderr).toContain('Expected an existing public release tag');
  expect(missing.stdout).not.toContain('POST');
  const tagged = run(args, script, 'tag');
  expect(tagged.status, tagged.stderr).toBe(0);
  expect(tagged.stdout).toContain('GET /repos/team/app/git/ref/tags/v' + pkg.version);
  expect(tagged.stdout).toContain('PATCH /repos/team/app/releases/5  false');
});

it.each(['private.zip', 'PartiCraft-UnifiedMPM-v0.0.0-Setup.exe'])(
  'rejects non-release assets before publishing (%s)',
  (name) => {
    const file = path.join(temp.path, name);
    writeFileSync(file, sample);
    const result = publish('', ['--asset', file]);
    expect(result.status).toBe(1);
    expect(result.stderr).toContain('Forbidden asset or wrong version: ' + name);
    expect(result.stdout).toBe('');
  }
);

it('rejects repeated basenames and does not start publishing', () => {
  const result = publish('', ['--asset', asset]);
  expect(result.status).toBe(1);
  expect(result.stderr).toMatch(/duplicate asset/i);
  expect(result.stdout).toBe('');
});

it.each(['create', 'resume'])('uploads both assets before publishing a draft (%s)', (mode) => {
  const result = publish(mode);
  expect(result.status, result.stderr).toBe(0);
  expect(result.stdout.includes('POST /repos/team/app/releases  true')).toBe(mode === 'create');
  expect(result.stdout).toContain(path.basename(asset));
  expect(result.stdout).toContain('POST /repos/team/app/releases/5/assets release-info.json');
  expect(result.stdout.indexOf('PATCH /repos/team/app/releases/5  false')).toBeGreaterThan(
    result.stdout.indexOf('release-info.json')
  );
});

it('leaves the draft unpublished when the upload fails', () => {
  const result = publish('fail');
  expect(result.status).toBe(1);
  expect(result.stderr).toContain('HTTP 422');
  expect(result.stdout).not.toContain('PATCH');
});

it('uploads a verified replacement before removing the old asset on an existing release', () => {
  const result = publish('replace');
  expect(result.status, result.stderr).toBe(0);
  expect(result.stdout).not.toContain('POST /repos/team/app/releases  true');
  const rename = result.stdout.indexOf('PATCH /repos/team/app/releases/assets/4');
  const upload = result.stdout.indexOf('POST /repos/team/app/releases/5/assets release-info.json');
  const removal = result.stdout.indexOf('DELETE /repos/team/app/releases/assets/4');
  expect(rename).toBeGreaterThan(-1);
  expect(upload).toBeGreaterThan(rename);
  expect(removal).toBeGreaterThan(upload);
  expect(result.stdout.indexOf('PATCH /repos/team/app/releases/5  false')).toBeGreaterThan(removal);
});
