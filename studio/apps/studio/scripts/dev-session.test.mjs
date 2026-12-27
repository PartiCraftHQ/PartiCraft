import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import { once } from 'node:events';
import { createServer } from 'vite';
import { publishSession, removeSession, sessionPath, startRendererServer } from './dev-session.mjs';

function temporaryDesktop() {
  const workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-dev-session-'));
  const desktop = path.join(workspace, 'apps/studio');
  fs.mkdirSync(desktop, { recursive: true });
  fs.writeFileSync(path.join(desktop, 'vite.renderer.config.mts'), 'export default {};');
  return { desktop, cleanup: () => fs.rmSync(workspace, { recursive: true, force: true }) };
}

test('an occupied preferred port starts an owned renderer elsewhere without replacing its owner', async () => {
  const { desktop, cleanup } = temporaryDesktop();
  const occupied = http.createServer((_request, response) => response.end('original owner'));
  occupied.listen(0, '127.0.0.1');
  await once(occupied, 'listening');
  const port = occupied.address().port;
  let renderer;
  try {
    renderer = await startRendererServer(createServer, desktop, port);
    assert.notEqual(new URL(renderer.url).port, String(port));
    assert.equal(await (await fetch(`http://127.0.0.1:${port}/`)).text(), 'original owner');
    assert.equal((await fetch(`${renderer.url}@vite/client`)).status, 200);
  } finally {
    await renderer?.server.close();
    await new Promise((resolve) => occupied.close(resolve));
    cleanup();
  }
});

test('the launcher publishes the actual renderer and removes only its own session', () => {
  const { desktop, cleanup } = temporaryDesktop();
  try {
    publishSession(desktop, { state: 'running', electronPid: 123, devServerUrl: 'http://localhost:5174/' });
    const state = JSON.parse(fs.readFileSync(sessionPath(desktop), 'utf8'));
    assert.equal(state.supervisorPid, process.pid);
    assert.equal(state.devServerUrl, 'http://localhost:5174/');
    removeSession(desktop);
    assert.equal(fs.existsSync(sessionPath(desktop)), false);
    publishSession(desktop, { state: 'running', supervisorPid: process.pid + 10000 });
    removeSession(desktop);
    assert.equal(fs.existsSync(sessionPath(desktop)), true);
  } finally { cleanup(); }
});

test('a listener failure closes partial server resources', async () => {
  let closed = false;
  await assert.rejects(startRendererServer(async () => ({
    listen: async () => { throw new Error('bind failed'); },
    close: async () => { closed = true; },
  }), 'unused'), /bind failed/);
  assert.equal(closed, true);
});
