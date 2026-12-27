import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';
import { createRequire, builtinModules } from 'node:module';
import { build, createServer } from 'vite';
import { publishSession, removeSession, startRendererServer } from './dev-session.mjs';
const require = createRequire(import.meta.url),
  root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
process.chdir(root);
// Do not invoke electron/index.js here: it can synchronously download a missing
// binary after Vite has already taken the port, leaving a windowless supervisor.
const electronPackage = path.dirname(require.resolve('electron/package.json'));
const electronPathFile = path.join(electronPackage, 'path.txt');
const electronPath = fs.existsSync(electronPathFile)
  ? path.join(electronPackage, 'dist', fs.readFileSync(electronPathFile, 'utf8').trim())
  : '';
if (!electronPath || !fs.existsSync(electronPath)) {
  throw new Error('Electron 开发运行时缺失。请先运行 scripts/bootstrap.ps1 修复依赖，再启动 PartiCraft；启动过程不会自动下载运行时。');
}
const started = performance.now();
let electron,
  closing = false,
  restartTimer,
  launchCount = 0,
  launchedAt = 0;
const watchers = [];
const setupPreview = process.env.PARTICRAFT_SETUP_PREVIEW === '1';
publishSession(root, { state: 'starting', electronPid: null, devServerUrl: null, setupPreview });
const { server, url: devServerUrl } = await startRendererServer(createServer, root);
console.log(`PartiCraft development renderer: ${devServerUrl}`);
const define = {
  MAIN_WINDOW_VITE_DEV_SERVER_URL: JSON.stringify(devServerUrl),
  MAIN_WINDOW_VITE_NAME: JSON.stringify('main_window'),
  'process.env.NODE_ENV': JSON.stringify('development'),
};
const startElectron = () => {
  if (closing) return;
  electron = spawn(electronPath, [...(process.env.TIANIX_DEBUG_DESKTOP ? ['--inspect=9229'] : []), '.'], {
    cwd: root,
    stdio: ['inherit', 'inherit', 'inherit', 'ipc'],
    // This is the user-facing GUI. Hiding its startup window can suppress the
    // first BrowserWindow.show() on Windows even while the renderer is running.
    windowsHide: false,
    env: process.env,
  });
  const current = electron;
  current.once('spawn', () => publishSession(root, {
    state: 'running', electronPid: current.pid, devServerUrl, setupPreview,
  }));
  current.once('error', async (error) => {
    console.error(error);
    await close(1);
  });
  current.once('exit', async (code) => {
    if (current === electron) await close(code ?? 0);
  });
  launchCount += 1;
  launchedAt = Date.now();
  console.log(
    launchCount === 1
      ? `PartiCraft Electron process launched ${((performance.now() - started) / 1000).toFixed(2)}s after supervisor start (window readiness measured separately)`
      : `PartiCraft Electron restarted after main/preload change (${launchCount - 1})`
  );
};
async function close(code = 0) {
  if (closing) return;
  closing = true;
  publishSession(root, { state: 'closing', electronPid: electron?.pid ?? null, devServerUrl, setupPreview });
  clearTimeout(restartTimer);
  if (electron) {
    const child = electron;
    electron = undefined;
    if (child.connected) child.send({ type: 'mpm-dev-quit' });
    else child.kill();
  }
  // Native build workers can retain Node handles after the Electron window
  // closes, keeping the launcher's mutex held and breaking the next CMD start.
  const shutdownDeadline = setTimeout(() => process.exit(code), 5000);
  shutdownDeadline.unref();
  try {
    await Promise.all(watchers.map((watcher) => watcher.close()));
    await server.close();
  } finally {
    clearTimeout(shutdownDeadline);
    removeSession(root);
    process.exit(code);
  }
}
function requestRestart() {
  if (!electron || closing) return;
  clearTimeout(restartTimer);
  restartTimer = setTimeout(() => {
    const old = electron;
    electron = undefined;
    old.once('exit', startElectron);
    if (old.connected) old.send({ type: 'mpm-dev-quit' });
    else old.kill();
  // Main and preload builds can finish in separate bursts. Let the new app
  // complete service initialization before asking it to shut down again.
  }, Math.max(750, 4000 - (Date.now() - launchedAt)));
}
try {
  await Promise.all(
    ['main', 'preload'].map(async (target) => {
      const watcher = await build({
        configFile: path.join(root, `vite.${target}.config.mts`),
        configLoader: 'runner',
        mode: 'development',
        define,
        build: {
          ssr: true,
          emptyOutDir: false,
          outDir: path.join(root, '.vite/build'),
          minify: false,
          sourcemap: true,
          watch: {},
          rollupOptions: {
            input: path.join(root, `src/${target}.ts`),
            external: [
              'electron',
              ...builtinModules,
              ...builtinModules.map((name) => 'node:' + name),
            ],
            output: { format: 'cjs', entryFileNames: `${target}.js` },
          },
        },
      });
      watchers.push(watcher);
      await new Promise((resolve, reject) => {
        let ready = false;
        watcher.on('event', (event) => {
          if (event.code === 'ERROR') {
            if (!ready) reject(event.error);
            else console.error(event.error);
          }
          if (event.code === 'END') {
            if (!ready) {
              ready = true;
              resolve();
            } else requestRestart();
          }
        });
      });
    })
  );
  startElectron();
} catch (error) {
  console.error(error);
  await close(1);
}
process.once('SIGINT', () => void close());
process.once('SIGTERM', () => void close());
