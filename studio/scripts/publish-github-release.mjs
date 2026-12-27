// node scripts/publish-github-release.mjs --dry-run [--out-dir DIR] [--asset FILE ...]
// Publishing requires reviewed --notes-file FILE, a public tag or --public-commit SHA,
// and GITHUB_TOKEN or GH_TOKEN (contents: write). Supply the manifest via --asset.
// Sign with --signing-key-file or supply its .sig via --asset and --public-key BASE64.
import {
  createHash,
  createPrivateKey,
  createPublicKey,
  randomUUID,
  sign,
  verify,
} from 'node:crypto';
import { existsSync, openAsBlob } from 'node:fs';
import { lstat, mkdir, readFile, readdir, rename, unlink, writeFile } from 'node:fs/promises';
import { basename, delimiter, dirname, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';

const studio = resolve(import.meta.dirname, '..');
const readText = async (file) => (await readFile(file, 'utf8')).replace(/^\uFEFF/, '').trim();
const manifestName = 'release-manifest.json';
const signatureName = manifestName + '.sig';
const sumsName = 'SHA256SUMS.txt';

export function repository(explicit, configured) {
  const repo = explicit?.trim() || configured?.trim();
  if (!repo) throw new Error('Configure PartiCraftHQ/PartiCraft or specify --repo OWNER/REPO');
  if (!/^[\w.-]+\/[\w.-]+$/.test(repo) || repo.split('/').some((p) => p === '.' || p === '..')) {
    throw new Error('Invalid GitHub repository');
  }
  return repo;
}

async function checkPath(file, allowMissing = false) {
  const parent = dirname(file);
  if (parent !== file) await checkPath(parent, allowMissing);
  try {
    const info = await lstat(file);
    if (info.isSymbolicLink()) throw new Error('Refusing symbolic link or junction: ' + file);
    return info;
  } catch (error) {
    if (!allowMissing || error.code !== 'ENOENT') throw error;
  }
}

async function writeOutput(file, data) {
  await checkPath(file, true);
  await mkdir(dirname(file), { recursive: true });
  const temp = file + '.' + randomUUID();
  await writeFile(temp, data, { flag: 'wx' });
  try {
    await rename(temp, file);
  } finally {
    await unlink(temp).catch((error) => {
      if (error.code !== 'ENOENT') throw error;
    });
  }
}

async function findInstallers(version) {
  const files = new Set();
  async function scan(dir) {
    for (const entry of await readdir(dir, { withFileTypes: true })) {
      const file = join(dir, entry.name);
      if (entry.name === `PartiCraft-UnifiedMPM-v${version}-Setup.exe`) files.add(file);
      else if (entry.isDirectory() && !entry.isSymbolicLink()) await scan(file);
    }
  }
  const dirs = process.env.PARTICRAFT_RELEASES_DIR?.trim() || join(studio, 'releases');
  for (const dir of dirs
    .split(delimiter)
    .map((s) => s.trim())
    .filter(Boolean)) {
    if (!existsSync(dir)) continue;
    await checkPath(resolve(dir));
    await scan(resolve(dir));
  }
  return [...files].sort();
}

function allowedAssets(version) {
  return new Set([
    `PartiCraft-UnifiedMPM-v${version}-Setup.exe`,
    `PartiCraft-UnifiedMPM-v${version}-Portable-win64.zip`,
    `UnifiedMPM-AI-Solver-v${version}-win64.zip`,
    `particraft-patch-open-v${version}.zip`,
    `particraft-patch-solver-v${version}.zip`,
    manifestName,
    signatureName,
    'release-info.json',
    sumsName,
  ]);
}

async function describeAsset(name, blob) {
  if (!blob.size) throw new Error('Expected a non-empty file: ' + name);
  const hash = createHash('sha256');
  for await (const chunk of blob.stream()) hash.update(chunk);
  return { name, size: blob.size, sha256: hash.digest('hex') };
}

function decodeBase64(value, label) {
  const encoded = value.trim();
  const bytes = Buffer.from(encoded, 'base64');
  if (bytes.toString('base64') !== encoded) throw new Error('Invalid base64 ' + label);
  return bytes;
}

function updatePublicKey(value) {
  // Accept the same raw Ed25519 and SPKI public keys as the desktop updater.
  const bytes = decodeBase64(value, 'public key');
  const der =
    bytes.length === 32
      ? Buffer.concat([Buffer.from('302a300506032b6570032100', 'hex'), bytes])
      : bytes;
  const key = createPublicKey({ key: der, format: 'der', type: 'spki' });
  if (key.asymmetricKeyType !== 'ed25519') throw new Error('Expected an Ed25519 public key');
  return key;
}

async function prepareAssets(files, version, values) {
  const allowed = allowedAssets(version);
  const assets = new Map();
  let manifestFile;
  for (const file of files) {
    const name = basename(file);
    if (!allowed.has(name)) throw new Error('Forbidden asset or wrong version: ' + name);
    if (assets.has(name)) throw new Error('Duplicate asset name: ' + name);
    if (!(await checkPath(file)).isFile()) throw new Error('Expected a regular file: ' + name);
    if (name === manifestName) {
      manifestFile = file;
      // Hash, sign and upload the same immutable bytes, including CRLF and BOM.
      assets.set(name, new Blob([await readFile(file)], { type: 'application/json' }));
    } else if (name === signatureName) {
      assets.set(name, new Blob([await readFile(file)], { type: 'text/plain' }));
    } else {
      assets.set(name, await openAsBlob(file, { type: 'application/octet-stream' }));
    }
  }

  const keyFile = values['signing-key-file'];
  const pem = keyFile ? await readFile(keyFile) : process.env.PARTICRAFT_UPDATE_SIGNING_KEY_PEM;
  const detached = assets.get(signatureName);
  if (!manifestFile) {
    if (detached || pem)
      throw new Error('Supply --asset release-manifest.json for signing or verification');
    return assets;
  }
  if (!detached && !pem) throw new Error('Missing release-manifest.json.sig or signing key');

  const bytes = Buffer.from(await assets.get(manifestName).arrayBuffer());
  if (!bytes.length) throw new Error('Empty release manifest');
  const key = pem ? createPrivateKey(pem) : undefined;
  if (key && key.asymmetricKeyType !== 'ed25519')
    throw new Error('Expected an Ed25519 signing key');
  const signature = detached
    ? decodeBase64(await detached.text(), 'manifest signature')
    : sign(null, bytes, key);
  if (signature.length !== 64) throw new Error('Expected a 64-byte Ed25519 manifest signature');

  const configured = values['public-key'] ?? process.env.PARTICRAFT_UPDATE_PUBLIC_KEY_B64;
  if (!configured && !key)
    throw new Error(
      'Supply --public-key or PARTICRAFT_UPDATE_PUBLIC_KEY_B64 to verify the manifest'
    );
  const publicKey = configured ? updatePublicKey(configured) : createPublicKey(key);
  if (!verify(null, bytes, publicKey, signature)) {
    throw new Error('Manifest signature verification failed');
  }
  if (!detached) {
    const encoded = signature.toString('base64') + '\n';
    const output = resolve(values['out-dir'] || dirname(manifestFile), signatureName);
    await writeOutput(output, encoded);
    assets.set(signatureName, new Blob([encoded], { type: 'text/plain' }));
  }
  return assets;
}

async function publish(info, notes, uploads, publicCommit) {
  const token = process.env.GITHUB_TOKEN || process.env.GH_TOKEN;
  if (!token) throw new Error('Set GITHUB_TOKEN or GH_TOKEN to publish');
  const base = `https://api.github.com/repos/${info.repo}/releases`;
  const request = async (method, url, data) => {
    const binary = data instanceof Blob;
    const response = await fetch(url, {
      method,
      redirect: 'error',
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'Content-Type': binary ? data.type : 'application/json',
      },
      body: binary ? data : JSON.stringify(data),
    });
    if (!response.ok) throw new Error(`GitHub ${method} ${url}: HTTP ${response.status}`);
    if (response.status !== 204) return response.json();
  };

  if (!publicCommit) {
    const ref = await request(
      'GET',
      `https://api.github.com/repos/${info.repo}/git/ref/tags/${info.tag}`
    );
    if (ref.ref !== `refs/tags/${info.tag}`)
      throw new Error('Expected an existing public release tag');
  }

  // Listing also finds unpublished drafts left by an interrupted upload.
  let release;
  for (let page = 1; !release; page++) {
    const releases = await request('GET', `${base}?per_page=100&page=${page}`);
    release = releases.find((item) => item.tag_name === info.tag);
    if (releases.length < 100) break;
  }
  const fields = {
    tag_name: info.tag,
    name: `PartiCraft ${info.tag}`,
    body: notes,
    prerelease: false,
    ...(publicCommit ? { target_commitish: publicCommit } : {}),
  };
  if (!release) {
    release = await request('POST', base, {
      ...fields,
      draft: true,
    });
  }
  if (release.immutable) throw new Error(`${info.tag} is immutable`);
  // Publishing an existing draft exposes every attached asset, including prior uploads.
  if (release.draft) {
    const allowed = allowedAssets(info.version);
    for (const asset of release.assets) {
      if (!allowed.has(asset.name)) throw new Error('Forbidden draft asset: ' + asset.name);
      if (
        (asset.name === manifestName || asset.name === signatureName) &&
        !uploads.has(asset.name)
      ) {
        throw new Error(
          'Supply the draft manifest and signature for verification before publishing'
        );
      }
    }
  }
  const uploadUrl = new URL(release.upload_url.split('{')[0]);
  if (uploadUrl.origin !== 'https://uploads.github.com')
    throw new Error('Unexpected GitHub upload host');
  const upload = async (name, blob, sha256) => {
    const old = release.assets.find((asset) => asset.name === name);
    const digest = `sha256:${sha256}`;
    if (old?.digest === digest && old.state === 'uploaded') return;
    // Only upload under the approved final name. Restore the prior download on failure.
    const renameAsset = (id, nextName) =>
      request('PATCH', `${base}/assets/${id}`, { name: nextName });
    if (old) await renameAsset(old.id, `${randomUUID()}-${name}`);
    uploadUrl.searchParams.set('name', name);
    let asset;
    try {
      asset = await request('POST', uploadUrl.href, blob);
      if (
        asset.state !== 'uploaded' ||
        asset.size !== blob.size ||
        (asset.digest && asset.digest !== digest)
      ) {
        throw new Error(`Invalid uploaded asset: ${name}`);
      }
    } catch (error) {
      if (asset) await request('DELETE', `${base}/assets/${asset.id}`);
      if (old) await renameAsset(old.id, name);
      throw error;
    }
    if (old) await request('DELETE', `${base}/assets/${old.id}`);
  };
  for (const [name, { blob, sha256 }] of uploads) {
    await upload(name, blob, sha256);
  }
  const result = await request('PATCH', `${base}/${release.id}`, {
    ...fields,
    draft: false,
    make_latest: 'true',
  });
  console.log(result.html_url);
}

export async function main(args = process.argv.slice(2)) {
  const { values } = parseArgs({
    args,
    options: {
      'dry-run': { type: 'boolean' },
      'allow-version-mismatch': { type: 'boolean' },
      'out-dir': { type: 'string' },
      'notes-file': { type: 'string' },
      'public-commit': { type: 'string' },
      'signing-key-file': { type: 'string' },
      'public-key': { type: 'string' },
      repo: { type: 'string' },
      asset: { type: 'string', multiple: true },
    },
  });
  const dryRun = values['dry-run'];
  const publicCommit = values['public-commit'];
  if (publicCommit !== undefined && !/^[a-f0-9]{40}$/i.test(publicCommit)) {
    throw new Error('--public-commit must be a full public commit SHA');
  }
  const notesFile = values['notes-file'];
  if (notesFile) await checkPath(resolve(notesFile));
  const notes = notesFile ? await readText(notesFile) : '';
  if ((!dryRun || notesFile) && !notes)
    throw new Error('Provide reviewed public --notes-file FILE');

  const pkg = JSON.parse(await readText(join(studio, 'apps/studio/package.json')));
  const version = (await readText(join(studio, 'contracts/solver_public/VERSION'))).replace(
    /^v/i,
    ''
  );
  if (!/^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)$/.test(version)) {
    throw new Error(`Invalid release version: ${version}`);
  }
  if (pkg.version !== version && !values['allow-version-mismatch']) {
    throw new Error(`Version mismatch: VERSION ${version}, Studio ${pkg.version}`);
  }
  const repo = repository(
    values.repo ?? process.env.PARTICRAFT_GITHUB_REPO,
    pkg.particraft?.githubRepo
  );
  const files = values.asset?.map((file) => resolve(file)) ?? (await findInstallers(version));
  if (!files.length && !dryRun) throw new Error('No installer found. Use --asset FILE');
  const blobs = await prepareAssets(files, version, values);
  blobs.delete(sumsName);
  const uploads = new Map();
  async function addUpload(name, blob) {
    const asset = await describeAsset(name, blob);
    uploads.set(name, { blob, sha256: asset.sha256 });
    return asset;
  }
  const assets = [];
  for (const [name, blob] of blobs) assets.push(await addUpload(name, blob));
  const info = {
    version,
    tag: `v${version}`,
    publishedAt: new Date().toISOString(),
    repo,
    assets,
  };
  const report = JSON.stringify(info, null, 2) + '\n';
  const out = values['out-dir'];
  async function addGenerated(name, data, type) {
    await addUpload(name, new Blob([data], { type }));
    if (out) await writeOutput(resolve(out, name), data);
  }
  if (!uploads.has('release-info.json'))
    await addGenerated('release-info.json', report, 'application/json');
  const sums = [...uploads.keys()]
    .sort()
    .map((name) => `${uploads.get(name).sha256}  ${name}\n`)
    .join('');
  await addGenerated(sumsName, sums, 'text/plain');
  if (out && notes) await writeOutput(resolve(out, 'release-notes.md'), notes + '\n');
  if (dryRun && !out) process.stdout.write((notes ? notes + '\n\n' : '') + report);
  if (!dryRun) await publish(info, notes, uploads, publicCommit);
  return info;
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main().catch((error) => {
    console.error(error.message);
    process.exitCode = error.exitCode || 1;
  });
}
