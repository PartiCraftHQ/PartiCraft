// Content-based development preparation: source changes still rebuild; warm starts reuse output.
const fs = require('fs'),
  path = require('path'),
  crypto = require('crypto');
const { execFileSync } = require('child_process');
const desktop = path.resolve(__dirname, '..'),
  client = path.resolve(desktop, '../../packages/agent-client');
const solverVersionFile = path.resolve(desktop, '../../../unified-mpm-solver/VERSION');
const publicContractVersionFile = path.resolve(desktop, '../../contracts/solver_public/VERSION');
const studioPackageFile = path.join(desktop, 'package.json');
const marker = path.join(desktop, '.mpm-build-cache.json');

function readVersionFile(filePath) {
  if (!filePath || !fs.existsSync(filePath)) {
    return null;
  }
  const parsed = fs.readFileSync(filePath, 'utf8').trim().replace(/^[vV]/, '');
  return parsed || null;
}

function resolveProductVersion({
  contractFile = publicContractVersionFile,
  solverFile = solverVersionFile,
  env = process.env,
  fallbackVersion = null,
} = {}) {
  const checkFlag = env?.PARTICRAFT_INTERNAL_RELEASE_CHECK;
  const requireSibling = checkFlag === '1';
  const skipSiblingCheck = checkFlag === '0';
  const contractVersion = readVersionFile(contractFile);
  const solverVersion = skipSiblingCheck ? null : readVersionFile(solverFile);

  if (requireSibling) {
    if (!contractVersion) {
      throw new Error(
        `PARTICRAFT_INTERNAL_RELEASE_CHECK=1 failed: public contract VERSION is missing or empty (${contractFile}).`
      );
    }
    if (!solverVersion) {
      throw new Error(
        `PARTICRAFT_INTERNAL_RELEASE_CHECK=1 failed: sibling solver VERSION is missing or empty (${solverFile}).`
      );
    }
  }

  if (!skipSiblingCheck && contractVersion && solverVersion && contractVersion !== solverVersion) {
    throw new Error(
      `VERSION mismatch between public contract (${contractVersion} at ${contractFile}) and sibling solver (${solverVersion} at ${solverFile}). Align both VERSION files or set PARTICRAFT_INTERNAL_RELEASE_CHECK=0 for standalone open-source builds.`
    );
  }

  return contractVersion || solverVersion || fallbackVersion;
}

function resolveCanonicalVersionFile(
  solverFile = solverVersionFile,
  contractFile = publicContractVersionFile,
  env = process.env
) {
  resolveProductVersion({ contractFile, solverFile, env });
  if (readVersionFile(contractFile)) {
    return contractFile;
  }
  if (env?.PARTICRAFT_INTERNAL_RELEASE_CHECK !== '0' && readVersionFile(solverFile)) {
    return solverFile;
  }
  return contractFile || solverFile;
}

function syncStudioPackageVersion(
  versionFile = resolveCanonicalVersionFile(),
  packageFile = studioPackageFile
) {
  if (!versionFile || !fs.existsSync(versionFile) || !fs.existsSync(packageFile)) {
    return { synced: false, version: null };
  }
  const solverVersion = readVersionFile(versionFile);
  if (!solverVersion || !/^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$/.test(solverVersion)) {
    return { synced: false, version: null };
  }
  const rawPackage = fs.readFileSync(packageFile, 'utf8');
  const parsed = JSON.parse(rawPackage);
  if (parsed.version === solverVersion) {
    return { synced: false, version: solverVersion };
  }
  const updated = rawPackage.replace(/("version"\s*:\s*)"[^"]*"/, `$1"${solverVersion}"`);
  const nextText =
    updated !== rawPackage
      ? updated
      : JSON.stringify({ ...parsed, version: solverVersion }, null, 2) + '\n';
  fs.writeFileSync(packageFile, nextText, 'utf8');
  console.log(`Synced apps/studio/package.json version: ${parsed.version} -> ${solverVersion}`);
  return { synced: true, version: solverVersion };
}

module.exports = {
  readVersionFile,
  resolveCanonicalVersionFile,
  resolveProductVersion,
  syncStudioPackageVersion,
};

if (require.main === module) {
  syncStudioPackageVersion();
  const walk = (root) =>
    !fs.existsSync(root)
      ? []
      : fs.statSync(root).isFile()
        ? [root]
        : fs
            .readdirSync(root)
            .sort()
            .flatMap((name) => walk(path.join(root, name)));
  const digest = (roots) => {
    const hash = crypto.createHash('sha256');
    for (const file of roots.flatMap(walk)) {
      hash.update(file);
      hash.update(fs.readFileSync(file));
    }
    return hash.digest('hex');
  };
  const read = () => {
    try {
      return JSON.parse(fs.readFileSync(marker, 'utf8'));
    } catch {
      return {};
    }
  };
  const cache = read();
  const run = (entry, args = []) =>
    execFileSync(process.execPath, [require.resolve(entry, { paths: [client] }), ...args], {
      cwd: client,
      stdio: 'inherit',
    });
  const clientInputs = [
    path.join(client, 'src'),
    path.join(client, 'generate-schema.ts'),
    path.join(client, 'package.json'),
    path.join(client, 'tsconfig.json'),
    path.resolve(desktop, '../../pnpm-lock.yaml'),
    path.resolve(desktop, '../../contracts/agent/acp-schema.json'),
    path.resolve(desktop, '../../contracts/agent/acp-meta.json'),
  ];
  const clientHash = digest(clientInputs);
  if (cache.client !== clientHash || !fs.existsSync(path.join(client, 'dist/index.js'))) {
    run('tsx/cli', [path.join(client, 'generate-schema.ts')]);
    run('typescript/bin/tsc');
    execFileSync(process.execPath, [path.join(__dirname, 'clean-vite-cache.js')], {
      cwd: desktop,
      stdio: 'inherit',
    });
    cache.client = digest(clientInputs);
  }
  const messages = path.join(desktop, 'src/i18n/messages'),
    compiled = path.join(desktop, 'src/i18n/compiled');
  const localeHash = digest([messages, path.join(__dirname, 'i18n-compile.js')]);
  if (
    cache.locales !== localeHash ||
    walk(messages).some((file) => !fs.existsSync(path.join(compiled, path.basename(file))))
  ) {
    execFileSync(process.execPath, [path.join(__dirname, 'i18n-compile.js')], {
      cwd: desktop,
      stdio: 'inherit',
    });
    cache.locales = localeHash;
  }
  fs.writeFileSync(marker, JSON.stringify(cache));
  console.log('PartiCraft desktop dependencies ready (unchanged builds reused).');
}
