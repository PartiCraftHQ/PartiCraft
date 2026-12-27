param([switch]$SkipInstaller, [string]$Runtime, [switch]$IndependentCad = $true, [switch]$IndependentAgent = $true)
$ErrorActionPreference='Stop'
$buildRoot=Split-Path -Parent $PSScriptRoot
$node=Join-Path $buildRoot '.local/tools/node/node.exe'
$python=Join-Path $buildRoot '.local/runtime/python/python.exe'
Push-Location $buildRoot
$previousEdition=$env:PARTICRAFT_PACKAGE_EDITION
$previousRuntime=$env:PARTICRAFT_PACKAGE_RUNTIME
$previousPath=$env:PATH
try {
    $env:PATH=(Split-Path -Parent $node)+';'+$env:PATH
    & $python -I -X utf8 scripts/sync-python-modules.py
    if ($LASTEXITCODE -ne 0) { throw 'Runtime source staging failed.' }
    & $python -I -B -X utf8 scripts/prepare-dictation-runtime.py
    if ($LASTEXITCODE -ne 0) { throw 'Bundled dictation model preparation failed.' }
    if (-not $Runtime) {
        $Runtime=Join-Path $buildRoot ('.local/build/preprocessing-'+(Get-Date -Format yyyyMMdd-HHmmss)+'/runtime')
        $runtimeOptions = @('--independent-agent')
        if ($IndependentCad) { $runtimeOptions += '--independent-cad' }
        & $python -I -X utf8 scripts/prepare-preprocessing-runtime.py --output $Runtime @runtimeOptions
        if ($LASTEXITCODE -ne 0) { throw 'Preprocessing runtime staging failed.' }
    }
    $Runtime=(Resolve-Path -LiteralPath $Runtime).Path
    $manifest=Get-Content -LiteralPath (Join-Path $Runtime 'particraft-distribution.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.edition -ne 'preprocessing') { throw 'Not a preprocessing runtime.' }
    if ($IndependentCad -and ($manifest.included -notcontains 'precision_cad')) {
        throw 'The V12 package requires a clean independent CAD runtime.'
    }
    if ($manifest.included -notcontains 'particraft_agent' -or
            (Test-Path -LiteralPath (Join-Path $Runtime 'agent'))) {
        throw 'The preprocessing package requires the independent Python Agent (particraft_agent) without legacy runtime/agent.'
    }
    $env:PARTICRAFT_PACKAGE_EDITION='preprocessing'
    $env:PARTICRAFT_PACKAGE_RUNTIME=$Runtime
    & $node scripts/prepare-electron-package.cjs
    if ($LASTEXITCODE -ne 0) { throw 'Pinned Electron preparation failed.' }
    Push-Location apps/studio
    try {
        & $node scripts/prepare-mpm-desktop.cjs
        if ($LASTEXITCODE -ne 0) { throw 'Desktop preparation failed.' }
        & $node ../../node_modules/@electron-forge/cli/dist/electron-forge.js package --platform win32 --arch x64
        if ($LASTEXITCODE -ne 0) { throw 'Preprocessing packaging failed.' }
    } finally { Pop-Location }
    $source=[IO.Path]::GetFullPath((Join-Path $buildRoot 'apps/studio/out-preprocessing/PartiCraft-Preview-win32-x64'))
    $destination=[IO.Path]::GetFullPath((Join-Path $buildRoot 'dist/preview/PartiCraft-Preview-win32-x64'))
    if (-not $source.StartsWith($buildRoot+[IO.Path]::DirectorySeparatorChar) -or -not $destination.StartsWith($buildRoot+[IO.Path]::DirectorySeparatorChar)) { throw 'Invalid package path.' }
    New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
    if (Test-Path -LiteralPath $destination) { Move-Item -LiteralPath $destination -Destination ($destination+'.previous-'+(Get-Date -Format yyyyMMdd-HHmmss)) }
    Move-Item -LiteralPath $source -Destination $destination
    Get-ChildItem -Path (Join-Path $buildRoot 'packaging/windows/PartiCraft_*.cmd') -File |
        ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $destination }
    if (-not $SkipInstaller) {
        & $node scripts/make-preview-installer.cjs
        if ($LASTEXITCODE -ne 0) { throw 'Preview installer creation failed.' }
    }
    Write-Host ('Preprocessing package: '+$destination)
} finally {
    $env:PARTICRAFT_PACKAGE_EDITION=$previousEdition
    $env:PARTICRAFT_PACKAGE_RUNTIME=$previousRuntime
    $env:PATH=$previousPath
    Pop-Location
}
