import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { setTimeout as delay } from 'node:timers/promises';

const execute = promisify(execFile);
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const sourcePath = path.join(root, 'scripts/start-dev.ps1');

test('Windows PowerShell waits only for its supervisor and preserves its exit code', {
  skip: process.platform !== 'win32', timeout: 20_000,
}, async () => {
  const bytes = fs.readFileSync(sourcePath);
  assert.equal(bytes.subarray(0, 3).toString('hex'), 'efbbbf', 'PowerShell 5 must read the Chinese launcher as UTF-8');
  const source = bytes.toString('utf8');
  const block = source.match(/\$supervisor = Start-Process[^\r\n]+[\s\S]+?if \(\$supervisorExitCode -ne 0\) \{[^\r\n]+\}/)?.[0];
  assert.ok(block, 'Exercise the maintained launcher wait block, not a test implementation');
  assert.doesNotMatch(block, /-Wait(?:\s|$)/);
  assert.match(source, /finally \{ \$mutex\.ReleaseMutex\(\); \$mutex\.Dispose\(\) \}/);
  const fixture = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-startup-wait-中文-'));
  const descendants = [];
  const powershell = path.join(process.env.SystemRoot, 'System32/WindowsPowerShell/v1.0/powershell.exe');
  try {
    const scripts = path.join(fixture, 'scripts');
    fs.mkdirSync(scripts);
    fs.writeFileSync(path.join(scripts, 'owned-descendant.mjs'), `
      // Harmless self-expiring test process; no application or solver is started.
      setTimeout(() => {}, 6000);
    `);
    fs.writeFileSync(path.join(scripts, 'start-mpm-dev.mjs'), `
      import fs from 'node:fs';
      import { spawn } from 'node:child_process';
      const child = spawn(process.execPath, ['scripts/owned-descendant.mjs'], {
        cwd: process.cwd(), windowsHide: true, stdio: 'ignore', detached: true,
      });
      child.unref();
      fs.writeFileSync(process.env.PARTICRAFT_TEST_CHILD_REPORT, JSON.stringify({ pid: child.pid }));
      process.exit(Number(process.env.PARTICRAFT_TEST_SUPERVISOR_EXIT));
    `);
    const harness = path.join(fixture, 'wait-check.ps1');
    fs.writeFileSync(harness, '\ufeff' + `
param([string]$NodePath, [string]$LauncherPath, [string]$FixturePath)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$tokens = $null
$parseErrors = $null
[Management.Automation.Language.Parser]::ParseFile($LauncherPath, [ref]$tokens, [ref]$parseErrors) | Out-Null
if ($parseErrors.Count -ne 0) { throw 'PowerShell 5 launcher parsing failed.' }
$node = $NodePath
$logDirectory = Join-Path $FixturePath 'logs'
New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null
Set-Location -LiteralPath $FixturePath
$watch = [Diagnostics.Stopwatch]::StartNew()
$failure = $null
try {
${block}
} catch { $failure = $_.Exception.Message }
$watch.Stop()
$childInfo = Get-Content -LiteralPath $env:PARTICRAFT_TEST_CHILD_REPORT -Raw -Encoding UTF8 | ConvertFrom-Json
$childAlive = $null -ne (Get-Process -Id $childInfo.pid -ErrorAction SilentlyContinue)
[ordered]@{ elapsedMs=$watch.ElapsedMilliseconds; code=$supervisorExitCode; childPid=$childInfo.pid; childAlive=$childAlive; failure=$failure; psMajor=$PSVersionTable.PSVersion.Major } | ConvertTo-Json -Compress
`);
    for (const code of [0, 7]) {
      const childReport = path.join(fixture, `child-${code}.json`);
      const { stdout } = await execute(powershell, [
        '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', harness,
        '-NodePath', process.execPath, '-LauncherPath', sourcePath, '-FixturePath', fixture,
      ], {
        windowsHide: true, timeout: 8000, encoding: 'utf8',
        env: { ...process.env, PARTICRAFT_TEST_CHILD_REPORT: childReport, PARTICRAFT_TEST_SUPERVISOR_EXIT: String(code) },
      });
      const result = JSON.parse(stdout.trim());
      descendants.push(result.childPid);
      assert.equal(result.psMajor, 5);
      assert.equal(result.code, code, 'Fast supervisor exit codes must not become null after WaitForExit');
      assert.equal(result.childAlive, true, 'The supervisor wait must finish while its independent descendant is still alive');
      assert.ok(result.elapsedMs < 3500, JSON.stringify(result));
      assert.equal(result.failure === null, code === 0);
      if (code !== 0) assert.match(result.failure, /PartiCraft/);
    }
  } finally {
    // Let only our harmless descendants expire naturally. No process is killed,
    // enumerated by executable name, or mistaken for a running user workload.
    const deadline = Date.now() + 8000;
    for (const pid of descendants) {
      while (Date.now() < deadline) {
        try { process.kill(pid, 0); } catch { break; }
        await delay(30);
      }
    }
    const target = path.resolve(fixture);
    assert.ok(target.startsWith(path.resolve(os.tmpdir()) + path.sep));
    assert.ok(path.basename(target).startsWith('particraft-startup-wait-'));
    fs.rmSync(target, { recursive: true, force: true });
  }
});
