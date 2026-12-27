import fs from 'node:fs';
import path from 'node:path';

export function sessionPath(desktopRoot) {
  return path.resolve(desktopRoot, '../../.local/data/logs/dev-session.json');
}

export function publishSession(desktopRoot, state) {
  const target = sessionPath(desktopRoot);
  fs.mkdirSync(path.dirname(target), { recursive: true });
  const temporary = `${target}.${process.pid}.tmp`;
  fs.writeFileSync(temporary, JSON.stringify({
    desktopRoot, supervisorPid: process.pid, updatedAt: new Date().toISOString(), ...state,
  }));
  fs.renameSync(temporary, target);
}

export function removeSession(desktopRoot) {
  const target = sessionPath(desktopRoot);
  try {
    if (JSON.parse(fs.readFileSync(target, 'utf8')).supervisorPid === process.pid) {
      fs.unlinkSync(target);
    }
  } catch (error) {
    if (error.code !== 'ENOENT') console.warn('Could not clear development session:', error.message);
  }
}

export async function startRendererServer(createServer, desktopRoot, preferredPort = 5173) {
  const server = await createServer({
    configFile: path.join(desktopRoot, 'vite.renderer.config.mts'),
    configLoader: 'runner',
    mode: 'development',
    server: {
      // Explicit IPv4 keeps an unrelated IPv6 localhost listener from serving
      // a different renderer at the same URL in Chromium.
      host: '127.0.0.1', port: preferredPort, strictPort: false,
      // Packaging must not reload the user's chat for generated/copied files.
      watch: { ignored: ['**/out/**', '**/.vite/**', '**/dist/**', '**/.local/**', '**/artifacts/**'] },
    },
  });
  try {
    await server.listen();
    const address = server.httpServer?.address();
    if (!address || typeof address === 'string') throw new Error('Development renderer did not open a TCP port.');
    return { server, url: `http://127.0.0.1:${address.port}/` };
  } catch (error) {
    await server.close();
    throw error;
  }
}
