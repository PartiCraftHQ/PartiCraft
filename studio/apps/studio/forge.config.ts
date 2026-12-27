const { FusesPlugin } = require('@electron-forge/plugin-fuses');
const { FuseV1Options, FuseVersion } = require('@electron/fuses');
const path = require('node:path');
const fsSync = require('node:fs');
const fs = require('node:fs/promises');
const { resolveProductVersion } = require('./scripts/prepare-mpm-desktop.cjs');
const root = path.resolve(__dirname, '../..');
const solverVersionFile = path.resolve(root, '../unified-mpm-solver/VERSION');
const publicContractVersionFile = path.join(root, 'contracts/solver_public/VERSION');
const resolvedProductVersion =
  resolveProductVersion({
    contractFile: publicContractVersionFile,
    solverFile: solverVersionFile,
    env: process.env,
    fallbackVersion: require('./package.json').version || '1.8.10',
  });
const openFrontend = process.env.PARTICRAFT_OPEN_FRONTEND !== '0';
const resolvedVersionTag = `v${resolvedProductVersion}`;
const resolvedAumidVersion =
  resolvedProductVersion.replace(/[^A-Za-z0-9]+/g, '_').replace(/^_+|_+$/g, '') || '0_1_0';
const preprocessing = process.env.PARTICRAFT_PACKAGE_EDITION === 'preprocessing';
if (preprocessing && !process.env.PARTICRAFT_PACKAGE_RUNTIME) throw new Error('A staged preprocessing runtime is required.');
const runtimeSource = process.env.PARTICRAFT_PACKAGE_RUNTIME ? path.resolve(process.env.PARTICRAFT_PACKAGE_RUNTIME) : path.join(root, '.local/runtime');
module.exports = {
  ...(preprocessing ? { outDir: 'out-preprocessing' } : {}),
  packagerConfig: {
    name: preprocessing ? 'PartiCraft-Preview' : 'PartiCraft',
    executableName: 'PartiCraft',
    appBundleId: preprocessing
      ? `PartiCraft.Preview.v${resolvedAumidVersion}`
      : `PartiCraft.Studio.v${resolvedAumidVersion}`,
    appVersion: resolvedProductVersion,
    buildVersion: resolvedProductVersion,
    electronVersion: '42.3.3',
    electronZipDir: path.join(root, '.local/downloads'),
    asar: !openFrontend,
    icon: path.join(root, 'assets/branding/particraft.ico'),
    extraResource: [
      runtimeSource,
      'src/images',
      path.join(root, 'docs'),
      path.join(root, 'third_party'),
    ],
    afterCopy: [
      (buildPath, _electronVersion, _platform, _arch, done) => {
        const work = (async () => {
          const stagedPackagePath = path.join(buildPath, 'package.json');
          if (!fsSync.existsSync(stagedPackagePath)) return;
          const pkg = JSON.parse(await fs.readFile(stagedPackagePath, 'utf8'));
          if (pkg.version !== resolvedProductVersion) {
            pkg.version = resolvedProductVersion;
            await fs.writeFile(stagedPackagePath, JSON.stringify(pkg, null, 2) + '\n', 'utf8');
          }
        })();
        if (typeof done === 'function') void work.then(() => done(), done);
        else return work;
      },
    ],
    afterCopyExtraResources: [
      (stagingPath, _electronVersion, _platform, _arch, done) => {
        const work = (async () => {
        // Only the immutable delivery is portable. Vendor installation.json and
        // its NVRTC junction bind to this development machine; first launch
        // installs fresh private packages in the receiving user's cache.
        const staging = await fs.realpath(stagingPath);
        const target = path.resolve(staging, 'resources/runtime/solvers');
        const runtime = await fs.realpath(path.dirname(target));
        if (!target.startsWith(staging + path.sep) || !runtime.startsWith(staging + path.sep)) {
          throw new Error('Invalid staged MPM installation path.');
        }
        await fs.rm(target, { recursive: true, force: true });
        const stagedThirdPartyDir = path.join(staging, 'resources/third_party');
        if (fsSync.existsSync(stagedThirdPartyDir)) {
          const thirdPartyReal = await fs.realpath(stagedThirdPartyDir);
          if (!thirdPartyReal.startsWith(staging + path.sep)) {
            throw new Error('Invalid staged third_party path.');
          }
          for (const retired of [
            'upstream.json',
            'NOTICE.html',
            'dependencies.json',
            'agent-runtime',
          ]) {
            await fs.rm(path.join(thirdPartyReal, retired), { recursive: true, force: true });
          }
        }
        const stagedDocsDir = path.join(staging, 'resources/docs');
        if (fsSync.existsSync(stagedDocsDir)) {
          const docs = await fs.realpath(stagedDocsDir);
          if (!docs.startsWith(staging + path.sep)) throw new Error('Invalid staged help path.');
          for (const member of await fs.readdir(docs, { withFileTypes: true })) {
            if (member.name === 'help.html') continue;
            const file = path.join(docs, member.name);
            if (!(await fs.realpath(file)).startsWith(docs + path.sep)) {
              throw new Error('Unexpected layout in staged help.');
            }
            await fs.rm(file, { recursive: member.isDirectory(), force: true });
          }
        }
        })();
        // Electron Packager still calls lifecycle hooks with a callback.
        // Returning an async function alone lets Node exit with an unresolved
        // promisified hook, leaving only the temporary directory behind.
        if (typeof done === 'function') void work.then(() => done(), done);
        else return work;
      },
    ],
    protocols: preprocessing ? [] : [{ name: 'PartiCraft', schemes: ['particraft', 'tianix'] }],
    win32metadata: {
      CompanyName: 'PartiCraft',
      FileDescription: preprocessing
        ? `PartiCraft Preview Simulation Studio ${resolvedVersionTag}`
        : `PartiCraft Simulation Studio ${resolvedVersionTag}`,
      ProductName: preprocessing
        ? `PartiCraft Preview ${resolvedVersionTag}`
        : `PartiCraft ${resolvedVersionTag}`,
      InternalName: 'PartiCraft',
    },
  },
  rebuildConfig: {},
  publishers: [],
  makers: [],
  plugins: [
    {
      name: '@electron-forge/plugin-vite',
      config: {
        build: [
          {
            entry: 'src/main.ts',
            config: 'vite.main.config.mts',
          },
          {
            entry: 'src/preload.ts',
            config: 'vite.preload.config.mts',
          },
        ],
        renderer: [
          {
            name: 'main_window',
            config: 'vite.renderer.config.mts',
          },
        ],
      },
    },
    // Fuses are used to enable/disable various Electron functionality
    // at package time, before code signing the application
    new FusesPlugin({
      version: FuseVersion.V1,
      [FuseV1Options.RunAsNode]: false,
      [FuseV1Options.EnableCookieEncryption]: true,
      [FuseV1Options.EnableNodeOptionsEnvironmentVariable]: false,
      [FuseV1Options.EnableNodeCliInspectArguments]: false,
      [FuseV1Options.EnableEmbeddedAsarIntegrityValidation]: !openFrontend,
      [FuseV1Options.OnlyLoadAppFromAsar]: !openFrontend,
    }),
  ],
};
