import assert from 'node:assert/strict';
import { generateKeyPairSync, hash, sign, verify } from 'node:crypto';
import { mkdir, mkdtemp, readFile, realpath, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { main, repository } from '../publish-github-release.mjs';

const version = (
  await readFile(new URL('../../contracts/solver_public/VERSION', import.meta.url), 'utf8')
)
  .trim()
  .replace(/^v/i, '');
const manifest = 'release-manifest.json';
const body = Buffer.from('\uFEFF{\r\n  "layers": ["open", "solver"]\r\n}\r\n');

async function fixture(t) {
  const dir = await mkdtemp(join(await realpath(tmpdir()), 'release-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  for (const key of [
    'GITHUB_TOKEN',
    'PARTICRAFT_GITHUB_REPO',
    'PARTICRAFT_UPDATE_SIGNING_KEY_PEM',
    'PARTICRAFT_UPDATE_PUBLIC_KEY_B64',
  ]) {
    const previous = process.env[key];
    delete process.env[key];
    t.after(() => {
      if (previous === undefined) delete process.env[key];
      else process.env[key] = previous;
    });
  }
  process.env.GITHUB_TOKEN = 'fixture';
  t.mock.method(globalThis, 'fetch', async () => {
    throw new Error('Unexpected network request');
  });
  await writeFile(join(dir, 'notes.md'), 'Reviewed release notes');
  await writeFile(join(dir, manifest), body);
  await writeFile(join(dir, 'SHA256SUMS.txt'), 'fixture');
  return dir;
}

function github(tagPresent = true, existing = []) {
  const requests = [];
  const uploads = new Map();
  globalThis.fetch.mock.mockImplementation(async (url, { method, body }) => {
    const { pathname, searchParams, hostname } = new URL(url);
    assert.ok(pathname.startsWith('/repos/PartiCraftHQ/PartiCraft/'));
    requests.push({ method, pathname, body });
    if (pathname.includes('/git/ref/')) {
      assert.equal(method, 'GET');
      return tagPresent
        ? Response.json({ ref: 'refs/tags/v' + version })
        : new Response(null, { status: 404 });
    }
    if (method === 'GET') return Response.json(existing);
    if (hostname === 'uploads.github.com') {
      const name = searchParams.get('name');
      if (name === 'SHA256SUMS.txt') assert.equal(body.type, 'text/plain');
      uploads.set(name, Buffer.from(await body.arrayBuffer()));
      return Response.json({ state: 'uploaded', size: body.size, name });
    }
    if (method === 'POST') {
      return Response.json({
        id: 1,
        assets: [],
        upload_url:
          'https://uploads.github.com/repos/PartiCraftHQ/PartiCraft/releases/1/assets{?name}',
      });
    }
    assert.equal(method, 'PATCH');
    return Response.json({ html_url: 'mock release' });
  });
  return { requests, uploads };
}

test('no implicit repository, private history, notes, or local commit', async (t) => {
  const dir = await fixture(t);
  const src = await readFile(new URL('../publish-github-release.mjs', import.meta.url), 'utf8');
  assert.doesNotMatch(src, /unified-mpm-solver|CHANGELOG|child_process|rev-parse|\bHEAD\b/);
  assert.throws(() => repository(undefined, undefined), /--repo/);
  assert.throws(() => repository('owner/..'), /Invalid/);
  assert.equal(repository('public/repo', 'configured/repo'), 'public/repo');
  await assert.rejects(main([]), /--notes-file/);
  await assert.rejects(main(['--public-commit', 'HEAD']), /full public commit/);
  const { requests } = github(false);
  await assert.rejects(
    main(['--notes-file', join(dir, 'notes.md'), '--asset', join(dir, 'SHA256SUMS.txt')]),
    /HTTP 404/
  );
  assert.deepEqual(
    requests.map((r) => r.method),
    ['GET']
  );
});

test('never publish a draft with a previously attached evaluation package', async (t) => {
  const dir = await fixture(t);
  const { requests } = github(true, [
    {
      tag_name: 'v' + version,
      draft: true,
      assets: [{ name: 'UnifiedMPM-AI-Solver-eval.zip' }],
    },
  ]);
  await assert.rejects(
    main(['--notes-file', join(dir, 'notes.md'), '--asset', join(dir, 'SHA256SUMS.txt')]),
    /Forbidden draft asset/
  );
  assert.ok(requests.every((request) => request.method === 'GET'));
});

test('a draft cannot bypass verification with an old manifest or orphan signature', async (t) => {
  const dir = await fixture(t);
  for (const name of [manifest, manifest + '.sig']) {
    const { requests } = github(true, [
      { tag_name: 'v' + version, draft: true, assets: [{ name }] },
    ]);
    await assert.rejects(
      main(['--notes-file', join(dir, 'notes.md'), '--asset', join(dir, 'SHA256SUMS.txt')]),
      /draft manifest/
    );
    assert.ok(requests.every((request) => request.method === 'GET'));
  }
});

test('reject missing, orphan, malformed, untrusted and invalid signatures before any request', async (t) => {
  const dir = await fixture(t);
  const { publicKey, privateKey } = generateKeyPairSync('ed25519');
  const publicB64 = publicKey.export({ format: 'der', type: 'spki' }).toString('base64');
  const sig = join(dir, manifest + '.sig');
  const notes = ['--notes-file', join(dir, 'notes.md')];
  const files = [...notes, '--asset', join(dir, manifest)];
  const pair = [...files, '--asset', sig];
  const trusted = [...pair, '--public-key', publicB64];
  const { requests } = github();
  await assert.rejects(main(files), /Missing release-manifest.json.sig/);
  await writeFile(sig, Buffer.alloc(7).toString('base64'));
  await assert.rejects(main([...notes, '--asset', sig]), /Supply --asset release-manifest.json/);
  await assert.rejects(main(trusted), /64-byte/);
  const valid = sign(null, body, privateKey).toString('base64');
  await writeFile(sig, valid + '!');
  await assert.rejects(main(trusted), /Invalid base64/);
  await writeFile(sig, valid);
  await assert.rejects(main(pair), /--public-key/);
  await writeFile(join(dir, manifest), body.subarray(3));
  await assert.rejects(main(trusted), /verification failed/);
  process.env.PARTICRAFT_UPDATE_SIGNING_KEY_PEM = privateKey.export({
    format: 'pem',
    type: 'pkcs8',
  });
  await assert.rejects(main(pair), /verification failed/);
  assert.equal(requests.length, 0);
});

for (const source of ['raw CLI key', 'SPKI environment key', 'signing key']) {
  test('verify detached signature and upload unchanged bytes using ' + source, async (t) => {
    const dir = await fixture(t);
    const { publicKey, privateKey } = generateKeyPairSync('ed25519');
    const der = publicKey.export({ format: 'der', type: 'spki' });
    const sig = join(dir, manifest + '.sig');
    const encoded = sign(null, body, privateKey).toString('base64') + '\r\n';
    await writeFile(sig, encoded);
    const args = [
      '--notes-file',
      join(dir, 'notes.md'),
      '--asset',
      sig,
      '--asset',
      join(dir, manifest),
    ];
    if (source === 'raw CLI key') args.push('--public-key', der.subarray(-32).toString('base64'));
    else if (source === 'SPKI environment key')
      process.env.PARTICRAFT_UPDATE_PUBLIC_KEY_B64 = der.toString('base64');
    else
      process.env.PARTICRAFT_UPDATE_SIGNING_KEY_PEM = privateKey.export({
        format: 'pem',
        type: 'pkcs8',
      });
    const { requests, uploads } = github();
    await main(args);
    assert.deepEqual(uploads.get(manifest), body);
    assert.deepEqual(uploads.get(manifest + '.sig'), Buffer.from(encoded));
    assert.equal(JSON.parse(requests.at(-1).body).draft, false);
  });
}

test('hash and upload the standalone win64 solver for the current release', async (t) => {
  const dir = await fixture(t);
  const name = `UnifiedMPM-AI-Solver-v${version}-win64.zip`;
  const bytes = Buffer.from([0x50, 0x4b, 0x03, 0x04, 0x00, 0xff]);
  await writeFile(join(dir, name), bytes);
  const { uploads } = github();
  const info = await main(['--notes-file', join(dir, 'notes.md'), '--asset', join(dir, name)]);
  assert.deepEqual(info.assets, [{ name, size: bytes.length, sha256: hash('sha256', bytes) }]);
  assert.deepEqual(uploads.get(name), bytes);
  assert.ok(uploads.has('SHA256SUMS.txt'));
});

test('reject non-release files, wrong versions, duplicates and linked paths', async (t) => {
  const dir = await fixture(t);
  for (const name of [
    'UnifiedMPM-AI-Solver-eval.zip',
    'UnifiedMPM-AI-Solver-v0.0.0-win64.zip',
    `UnifiedMPM-AI-Solver-v${version}-eval.zip`,
    '.env',
    'data.db',
    'token.dpapi',
    'debug.pdb',
    'PartiCraft-UnifiedMPM-v0.0.0-Setup.exe',
    'unknown.zip',
  ]) {
    const file = join(dir, name);
    await writeFile(file, 'private');
    await assert.rejects(main(['--dry-run', '--asset', file]), /Forbidden asset/);
  }
  const file = join(dir, manifest);
  await assert.rejects(main(['--dry-run', '--asset', file, '--asset', file]), /Duplicate/);
  const target = join(dir, 'real');
  await mkdir(target);
  await writeFile(join(target, manifest), body);
  await symlink(target, join(dir, 'linked'), process.platform === 'win32' ? 'junction' : 'dir');
  await assert.rejects(
    main(['--dry-run', '--asset', join(dir, 'linked', manifest)]),
    /link or junction/
  );
  if (process.platform !== 'win32') {
    await symlink(file, join(target, 'SHA256SUMS.txt'));
    await assert.rejects(
      main(['--dry-run', '--asset', join(target, 'SHA256SUMS.txt')]),
      /link or junction/
    );
  }
});

for (const fromFile of [false, true]) {
  test(
    'upload all layers and detached Ed25519 signature using ' +
      (fromFile ? 'key file and commit' : 'environment and tag'),
    async (t) => {
      const dir = await fixture(t);
      const { publicKey, privateKey } = generateKeyPairSync('ed25519');
      const pem = privateKey.export({ type: 'pkcs8', format: 'pem' });
      const sha = 'f'.repeat(40);
      const args = ['--notes-file', join(dir, 'notes.md'), '--asset', join(dir, manifest)];
      if (fromFile) {
        await writeFile(join(dir, 'key.pem'), pem);
        args.push('--signing-key-file', join(dir, 'key.pem'), '--public-commit', sha);
      } else process.env.PARTICRAFT_UPDATE_SIGNING_KEY_PEM = pem;
      const other = [
        'PartiCraft-UnifiedMPM-v' + version + '-Setup.exe',
        'PartiCraft-UnifiedMPM-v' + version + '-Portable-win64.zip',
        'particraft-patch-open-v' + version + '.zip',
        'particraft-patch-solver-v' + version + '.zip',
      ];
      for (const name of other) {
        await writeFile(join(dir, name), 'fixture');
        args.push('--asset', join(dir, name));
      }
      const sums = join(dir, 'SHA256SUMS.txt');
      await writeFile(sums, `${'0'.repeat(64)}  1_dir/foo-Portable-win64.zip\n`);
      args.push('--out-dir', dir);
      if (fromFile) args.push('--asset', sums);
      const { requests, uploads } = github(!fromFile);
      const info = await main(args);
      assert.equal(info.repo, 'PartiCraftHQ/PartiCraft');
      assert.equal(
        requests.some((r) => r.pathname.includes('/git/ref/tags/v' + version)),
        !fromFile
      );
      const create = JSON.parse(requests.find((r) => r.method === 'POST').body);
      assert.equal(create.target_commitish, fromFile ? sha : undefined);
      assert.equal(create.body, 'Reviewed release notes');
      const names = [manifest, ...other, manifest + '.sig', 'release-info.json'].sort();
      assert.deepEqual(new Set(uploads.keys()), new Set([...names, 'SHA256SUMS.txt']));
      const expected = names
        .map((name) => `${hash('sha256', uploads.get(name))}  ${name}\n`)
        .join('');
      assert.equal(await readFile(sums, 'utf8'), expected);
      assert.equal(uploads.get('SHA256SUMS.txt').toString(), expected);
      assert.deepEqual(
        uploads.get('release-info.json'),
        await readFile(join(dir, 'release-info.json'))
      );
      assert.ok(!info.assets.some(({ name }) => name === 'SHA256SUMS.txt'));
      assert.deepEqual(uploads.get(manifest), body);
      const sig = uploads.get(manifest + '.sig');
      assert.deepEqual(sig, await readFile(join(dir, manifest + '.sig')));
      const raw = Buffer.from(sig.toString(), 'base64');
      assert.ok(verify(null, body, publicKey, raw));
      assert.ok(!verify(null, body.subarray(3), publicKey, raw));
      assert.deepEqual(JSON.parse(uploads.get('release-info.json')), info);
    }
  );
}

test('dry-run signs locally and rejects non-Ed25519 keys', async (t) => {
  const dir = await fixture(t);
  const out = join(dir, 'out');
  const args = ['--dry-run', '--asset', join(dir, manifest), '--out-dir', out];
  for (const type of ['ed448', 'ed25519']) {
    const { privateKey, publicKey } = generateKeyPairSync(type);
    process.env.PARTICRAFT_UPDATE_SIGNING_KEY_PEM = privateKey.export({
      type: 'pkcs8',
      format: 'pem',
    });
    if (type === 'ed448') {
      await assert.rejects(main(args), /Ed25519/);
    } else {
      await main(args);
      const sig = await readFile(join(out, manifest + '.sig'), 'utf8');
      assert.ok(verify(null, body, publicKey, Buffer.from(sig, 'base64')));
    }
  }
});
