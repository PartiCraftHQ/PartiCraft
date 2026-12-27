import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buildLocalServeUrls, findAgentBinaryPath, startAgentServe } from './agentServe';

const binaryName = process.platform === 'win32' ? 'tianix-agent.exe' : 'tianix-agent';
const tempDirs: string[] = [];
const originalCwd = process.cwd();
type ReadinessFetchInit = Parameters<typeof globalThis.fetch>[1];

function makeTempDir(): string {
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-serve-test-'));
  tempDirs.push(tempDir);
  return tempDir;
}

function makeFile(filePath: string): string {
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, '');
  fs.chmodSync(filePath, 0o755);
  return filePath;
}

function makeExecutable(filePath: string, contents: string): string {
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, contents);
  fs.chmodSync(filePath, 0o755);
  return filePath;
}

async function waitForFileLines(filePath: string): Promise<string[]> {
  for (let attempt = 0; attempt < 50; attempt += 1) {
    if (fs.existsSync(filePath)) {
      return fs.readFileSync(filePath, 'utf8').trim().split('\n');
    }
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  throw new Error(`Timed out waiting for ${filePath}`);
}

describe('findAgentBinaryPath', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    process.chdir(originalCwd);

    while (tempDirs.length > 0) {
      const tempDir = tempDirs.pop();
      if (tempDir) {
        fs.rmSync(tempDir, { recursive: true, force: true });
      }
    }
  });

  it('loads the staged Tianix runtime in development', () => {
    const tempDir = makeTempDir();
    const desktop = path.join(tempDir, 'apps', 'studio');
    fs.mkdirSync(desktop, { recursive: true });
    const binary = makeFile(path.join(tempDir, '.local/runtime/agent', binaryName));
    process.chdir(desktop);
    expect(findAgentBinaryPath()).toBe(binary);
  });
  it('ignores an inherited upstream override in the packaged product', () => {
    const tempDir = makeTempDir();
    const resourcesPath = path.join(tempDir, 'resources');
    const binary = makeFile(path.join(resourcesPath, 'runtime/agent', binaryName));
    vi.stubEnv('AGENT_BINARY', makeFile(path.join(tempDir, 'untrusted.exe')));
    expect(findAgentBinaryPath({ isPackaged: true, resourcesPath })).toBe(binary);
  });
  it('does not fall back to an executable on PATH', () => {
    expect(() => findAgentBinaryPath({ isPackaged: true, resourcesPath: makeTempDir() })).toThrow('运行文件缺失');
  });

});

describe('buildLocalServeUrls', () => {
  it('builds HTTP and WS URLs', () => {
    expect(buildLocalServeUrls(1234, 'secret', 'http')).toEqual({
      httpBaseUrl: 'http://127.0.0.1:1234',
      statusUrl: 'http://127.0.0.1:1234/status',
      healthUrl: 'http://127.0.0.1:1234/health',
      acpUrl: 'ws://127.0.0.1:1234/acp?token=secret',
      redactedAcpUrl: 'ws://127.0.0.1:1234/acp?token=REDACTED',
    });
  });

  it('builds HTTPS and WSS URLs', () => {
    expect(buildLocalServeUrls(1234, 'secret', 'https')).toEqual({
      httpBaseUrl: 'https://127.0.0.1:1234',
      statusUrl: 'https://127.0.0.1:1234/status',
      healthUrl: 'https://127.0.0.1:1234/health',
      acpUrl: 'wss://127.0.0.1:1234/acp?token=secret',
      redactedAcpUrl: 'wss://127.0.0.1:1234/acp?token=REDACTED',
    });
  });
});

describe('startAgentServe', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    process.chdir(originalCwd);

    while (tempDirs.length > 0) {
      const tempDir = tempDirs.pop();
      if (tempDir) {
        fs.rmSync(tempDir, { recursive: true, force: true });
      }
    }
  });

  it.skipIf(process.platform === 'win32')('uses the injected readiness fetch', async () => {
    const tempDir = makeTempDir();
    const desktop = path.join(tempDir, 'apps', 'studio');
    fs.mkdirSync(desktop, { recursive: true });
    process.chdir(desktop);
    makeExecutable(
      path.join(tempDir, '.local/runtime/agent', binaryName),
      '#!/usr/bin/env sh\nwhile true; do sleep 1; done\n'
    );

    const readinessUrls: string[] = [];
    const readinessFetch = vi.fn(async (input: string, _init?: ReadinessFetchInit) => {
      readinessUrls.push(input);
      return new Response(null, { status: 200 });
    });

    const result = await startAgentServe({
      serverSecret: 'test-secret',
      dir: tempDir,
      readinessFetch,
    });

    try {
      expect(readinessFetch).toHaveBeenCalledTimes(1);
      expect(readinessUrls[0]).toMatch(/^http:\/\/127\.0\.0\.1:\d+\/status$/);
    } finally {
      await result.cleanup();
    }
  });

  it.skipIf(process.platform === 'win32')('captures the TLS fingerprint from stdout', async () => {
    const tempDir = makeTempDir();
    const desktop = path.join(tempDir, 'apps', 'studio');
    fs.mkdirSync(desktop, { recursive: true });
    process.chdir(desktop);
    makeExecutable(
      path.join(tempDir, '.local/runtime/agent', binaryName),
      [
        '#!/usr/bin/env sh',
        'printf "PARTICRAFT_CERT_FINGERPRINT=AA:BB:CC\\n"',
        'while true; do sleep 1; done',
        '',
      ].join('\n')
    );

    let fingerprintLogged!: () => void;
    const fingerprintSeen = new Promise<void>((resolve) => {
      fingerprintLogged = resolve;
    });
    const logger = {
      info: vi.fn((message: unknown) => {
        if (String(message).includes('Pinned cert fingerprint')) {
          fingerprintLogged();
        }
      }),
      error: vi.fn(),
    };
    const readinessFetch = vi.fn(async () => {
      await fingerprintSeen;
      return new Response(null, { status: 200 });
    });

    const result = await startAgentServe({
      serverSecret: 'test-secret',
      dir: tempDir,
      logger,
      readinessFetch,
    });

    try {
      expect(result.certFingerprint).toBe('AA:BB:CC');
    } finally {
      await result.cleanup();
    }
  });

  it.skipIf(process.platform === 'win32')('uses TLS URLs and args when TLS is enabled', async () => {
    const tempDir = makeTempDir();
    const argsPath = path.join(tempDir, 'args.txt');
    const desktop = path.join(tempDir, 'apps', 'studio');
    fs.mkdirSync(desktop, { recursive: true });
    process.chdir(desktop);
    makeExecutable(
      path.join(tempDir, '.local/runtime/agent', binaryName),
      [
        '#!/usr/bin/env sh',
        'printf "%s\\n" "$@" > "$TEST_ARGS_PATH"',
        'printf "PARTICRAFT_CERT_FINGERPRINT=DD:EE:FF\\n"',
        'while true; do sleep 1; done',
        '',
      ].join('\n')
    );

    const readinessUrls: string[] = [];
    const logger = {
      info: vi.fn(),
      error: vi.fn(),
    };
    const readinessFetch = vi.fn(async (input: string, _init?: ReadinessFetchInit) => {
      readinessUrls.push(input);
      return new Response(null, { status: 200 });
    });

    const result = await startAgentServe({
      serverSecret: 'test-secret',
      dir: tempDir,
      tls: true,
      env: {
        TEST_ARGS_PATH: argsPath,
      },
      logger,
      readinessFetch,
    });

    try {
      expect(readinessUrls[0]).toMatch(/^https:\/\/127\.0\.0\.1:\d+\/status$/);
      expect(result.acpUrl).toMatch(/^wss:\/\/127\.0\.0\.1:\d+\/acp\?token=test-secret$/);
      expect(result.certFingerprint).toBe('DD:EE:FF');
      const args = await waitForFileLines(argsPath);
      expect(args).toContain('--tls');
      expect(args).toContain('--enable-scheduler');
    } finally {
      await result.cleanup();
    }
  });

  it.skipIf(process.platform === 'win32')('waits for TLS fingerprint after readiness succeeds', async () => {
    const tempDir = makeTempDir();
    const desktop = path.join(tempDir, 'apps', 'studio');
    fs.mkdirSync(desktop, { recursive: true });
    process.chdir(desktop);
    makeExecutable(
      path.join(tempDir, '.local/runtime/agent', binaryName),
      [
        '#!/usr/bin/env sh',
        'sleep 0.1',
        'printf "PARTICRAFT_CERT_FINGERPRINT=11:22:33\\n"',
        'while true; do sleep 1; done',
        '',
      ].join('\n')
    );

    const readinessFetch = vi.fn(async () => new Response(null, { status: 200 }));

    const result = await startAgentServe({
      serverSecret: 'test-secret',
      dir: tempDir,
      tls: true,
      readinessFetch,
    });

    try {
      expect(readinessFetch).toHaveBeenCalled();
      expect(result.certFingerprint).toBe('11:22:33');
    } finally {
      await result.cleanup();
    }
  });
});
