import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

const execute = promisify(execFile);
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');

test('Windows branded and compatibility launchers resolve their own source and preserve failure codes', {
  skip: process.platform !== 'win32', timeout: 30_000,
}, async () => {
  const fixture = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-launch-branding-中文-'));
  try {
    const source = path.join(fixture, 'source with spaces');
    const caller = path.join(fixture, 'different caller');
    const scripts = path.join(source, 'scripts');
    fs.mkdirSync(scripts, { recursive: true });
    fs.mkdirSync(caller);
    for (const name of ['PartiCraft.cmd', 'Tianix.cmd'])
      fs.copyFileSync(path.join(root, name), path.join(source, name));
    const record = path.join(fixture, 'record.json');
    const stub = `
param([switch]$DebugDesktop)
[ordered]@{ title=$Host.UI.RawUI.WindowTitle; debug=[bool]$DebugDesktop; script=$PSCommandPath; cwd=$PWD.Path } |
  ConvertTo-Json -Compress | Set-Content -LiteralPath $env:PARTICRAFT_TEST_RECORD -Encoding UTF8
exit ([int]$env:PARTICRAFT_TEST_EXIT)
`;
    fs.writeFileSync(path.join(scripts, 'start-dev.ps1'), '\ufeff' + stub);
    // Exercise only the maintained direct-PowerShell title boundary. Runtime
    // checks and the real supervisor must never run in this launcher fixture.
    const maintained = fs.readFileSync(path.join(root, 'scripts/start-dev.ps1'), 'utf8');
    const title = maintained.match(/^try \{ \$Host\.UI\.RawUI\.WindowTitle = 'PartiCraft' \} catch \{ \}/m)?.[0];
    assert.ok(title);
    const direct = path.join(scripts, 'direct-title.ps1');
    fs.writeFileSync(direct, '\ufeff' + stub.replace('[ordered]', title + '\n[ordered]'));
    const harness = path.join(fixture, 'launch.ps1');
    fs.writeFileSync(harness, '\ufeff' + `
param([string]$EntryPath, [string]$Kind, [string]$CallerPath)
$ErrorActionPreference='Stop'
if ($Kind -eq 'cmd') {
  $file=$env:ComSpec
  $arguments=@('/d','/c',('call "'+$EntryPath+'" -DebugDesktop <NUL'))
} else {
  $file=Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
  $arguments=@('-NoLogo','-NoProfile','-ExecutionPolicy','Bypass','-File',('"'+$EntryPath+'"'),'-DebugDesktop')
}
$process=Start-Process -FilePath $file -ArgumentList $arguments -WorkingDirectory $CallerPath -WindowStyle Hidden -PassThru
$process.WaitForExit()
exit $process.ExitCode
`);
    const powershell = path.join(process.env.SystemRoot, 'System32/WindowsPowerShell/v1.0/powershell.exe');
    const osEnvironment = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
      /^(PATH|SYSTEMROOT|WINDIR|TEMP|TMP|USERPROFILE|APPDATA|LOCALAPPDATA|COMSPEC|SYSTEMDRIVE)$/i.test(key)));
    for (const [entry, kind] of [['PartiCraft.cmd', 'cmd'], ['Tianix.cmd', 'cmd'], ['scripts/direct-title.ps1', 'ps']]) {
      for (const code of [0, 7]) {
        let result;
        try {
          result = await execute(powershell, ['-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
            '-File', harness, '-EntryPath', path.join(source, entry), '-Kind', kind, '-CallerPath', caller], {
            windowsHide: true, timeout: 8000,
            env: { ...osEnvironment, PARTICRAFT_TEST_RECORD: record, PARTICRAFT_TEST_EXIT: String(code) },
          });
          result.code = 0;
        } catch (error) { result = error; }
        assert.equal(result.code, code, String(result.stderr));
        const observed = JSON.parse(fs.readFileSync(record, 'utf8').replace(/^\uFEFF/, ''));
        assert.equal(observed.title, 'PartiCraft');
        assert.equal(observed.debug, true);
        assert.equal(path.resolve(observed.cwd), path.resolve(caller));
        assert.equal(path.resolve(observed.script), path.resolve(source,
          kind === 'ps' ? 'scripts/direct-title.ps1' : 'scripts/start-dev.ps1'));
      }
    }
  } finally {
    const target = path.resolve(fixture);
    assert.ok(target.startsWith(path.resolve(os.tmpdir()) + path.sep));
    assert.ok(path.basename(target).startsWith('particraft-launch-branding-'));
    fs.rmSync(target, { recursive: true, force: true });
  }
});
