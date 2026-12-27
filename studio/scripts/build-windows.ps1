param([switch]$SkipInstaller)
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
$node = Join-Path $taskRoot '.local\tools\node\node.exe'
$python = Join-Path $taskRoot '.local\runtime\python\python.exe'
$env:PATH = (Split-Path -Parent $node) + ';' + $env:PATH
$env:PYTHONUTF8 = '1'
Copy-Item -LiteralPath (Join-Path $taskRoot 'packaging\windows\pnpm.cmd') -Destination (Join-Path $taskRoot '.local\tools\node\pnpm.cmd')
Push-Location $taskRoot
try {
    & $python -I -X utf8 scripts\prepare-mpm-runtime.py
    if ($LASTEXITCODE -ne 0) { throw 'Pinned MPM staging failed.' }
    & $python scripts\sync-python-modules.py
    if ($LASTEXITCODE -ne 0) { throw 'Python staging failed.' }
    $independentAgent = Join-Path $taskRoot '.local\runtime\python\Lib\site-packages\particraft_agent\__main__.py'
    if (-not (Test-Path -LiteralPath $independentAgent -PathType Leaf)) {
        throw "Independent Python Agent missing: $independentAgent. Run scripts\bootstrap.ps1 first."
    }
    & $node node_modules\typescript\bin\tsc --noEmit -p apps\studio
    if ($LASTEXITCODE -ne 0) { throw 'TypeScript check failed.' }
    Push-Location apps\studio
    try {
        & $node scripts\prepare-mpm-desktop.cjs
        if ($LASTEXITCODE -ne 0) { throw 'Desktop preparation failed.' }
        & $node ..\..\node_modules\@electron-forge\cli\dist\electron-forge.js package --platform win32 --arch x64
        if ($LASTEXITCODE -ne 0) { throw 'Desktop packaging failed.' }
    } finally { Pop-Location }
    $source = [IO.Path]::GetFullPath((Join-Path $taskRoot 'apps\studio\out\PartiCraft-win32-x64'))
    $packagedAgent = Join-Path $source 'resources\runtime\python\Lib\site-packages\particraft_agent\__main__.py'
    if (-not (Test-Path -LiteralPath $packagedAgent -PathType Leaf)) {
        throw '独立 Python Agent（particraft_agent）未打入发行包，停止生成安装包。'
    }
    $destination = [IO.Path]::GetFullPath((Join-Path $taskRoot 'dist\PartiCraft-win32-x64'))
    if (-not $source.StartsWith($taskRoot + '\') -or -not $destination.StartsWith($taskRoot + '\')) { throw 'Invalid package path.' }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destination) | Out-Null
    if (Test-Path -LiteralPath $destination) {
        # Keep the previous build as a recoverable version; never remove a running release.
        Move-Item -LiteralPath $destination -Destination ($destination + '.previous-' + (Get-Date -Format yyyyMMdd-HHmmss))
    }
    Move-Item -LiteralPath $source -Destination $destination
    if (-not $SkipInstaller) {
        & $node scripts\make-installer.cjs
        if ($LASTEXITCODE -ne 0) { throw 'Installer creation failed.' }
    }
    & $python scripts\release-manifest.py
    if ($LASTEXITCODE -ne 0) { throw 'Release audit failed.' }
    Write-Host 'PartiCraft build complete. See dist and artifacts\release.'
} finally { Pop-Location }
