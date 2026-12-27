param([string]$CudaRoot = $env:CUDA_PATH, [string]$MpmDelivery, [switch]$SkipAgentBuild, [switch]$PreprocessingOnly, [switch]$RebuildAgent, [switch]$PrecisionCad, [switch]$Independent = $true)
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
$developmentManifest = Join-Path $taskRoot 'particraft-development.json'
$preprocessing = $Independent.IsPresent -or $PreprocessingOnly.IsPresent -or ((Test-Path -LiteralPath $developmentManifest) -and ((Get-Content -LiteralPath $developmentManifest -Raw | ConvertFrom-Json).edition -eq 'preprocessing'))
if ($preprocessing) {
    foreach ($forbidden in @('cuda', 'solvers', 'solver-bundles', 'mpm-launcher.py')) {
        if (Test-Path -LiteralPath (Join-Path $taskRoot ('.local\runtime\' + $forbidden))) { throw 'Use a clean preprocessing checkout; do not overwrite an existing numerical runtime.' }
    }
    Write-Host 'Preparing preprocessing development tools (CPU only, no solver or CUDA).'
}
$downloads = Join-Path $taskRoot '.local\downloads'
$toolsRoot = Join-Path $taskRoot '.local\tools'
New-Item -ItemType Directory -Force -Path $downloads,$toolsRoot | Out-Null
function Fetch([string]$Url, [string]$Name, [string]$Sha256) {
    $file = Join-Path $downloads $Name
    if (-not (Test-Path -LiteralPath $file)) { Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $file }
    if ($Sha256 -and (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $Sha256) { throw "Checksum mismatch: $Name" }
    return $file
}
$node = Join-Path $toolsRoot 'node\node.exe'
if (-not (Test-Path -LiteralPath $node)) {
    $version = '24.19.0'
    $name = "node-v$version-win-x64.zip"
    $checksums = (Invoke-WebRequest -UseBasicParsing "https://nodejs.org/dist/v$version/SHASUMS256.txt").Content
    $line = ($checksums -split "`n" | Where-Object { $_ -match ([regex]::Escape($name) + '$') })
    if (-not $line) { throw 'Official Node checksum unavailable.' }
    $archive = Fetch "https://nodejs.org/dist/v$version/$name" $name ($line -split '\s+')[0]
    Expand-Archive -LiteralPath $archive -DestinationPath $toolsRoot -Force
    Rename-Item -LiteralPath (Join-Path $toolsRoot "node-v$version-win-x64") -NewName 'node'
}
$env:PATH = (Split-Path -Parent $node) + ';' + $env:PATH
$pnpm = Join-Path $toolsRoot 'pnpm\package\bin\pnpm.mjs'
if (-not (Test-Path -LiteralPath $pnpm)) {
    $metadata = Invoke-RestMethod 'https://registry.npmjs.org/pnpm/11.19.0'
    $archive = Fetch $metadata.dist.tarball 'pnpm-11.19.0.tgz' ''
    $algorithm = [Security.Cryptography.SHA512]::Create()
    $integrity = 'sha512-' + [Convert]::ToBase64String($algorithm.ComputeHash([IO.File]::ReadAllBytes($archive)))
    if ($integrity -ne $metadata.dist.integrity) { throw 'pnpm integrity mismatch.' }
    $destination = Join-Path $toolsRoot 'pnpm'
    New-Item -ItemType Directory -Force -Path $destination | Out-Null
    & tar.exe -xzf $archive -C $destination
    if ($LASTEXITCODE -ne 0) { throw 'pnpm extraction failed.' }
}
Push-Location $taskRoot
try {
    Copy-Item -LiteralPath (Join-Path $taskRoot 'packaging\windows\pnpm.cmd') -Destination (Join-Path $toolsRoot 'node\pnpm.cmd')
    & $node $pnpm install --frozen-lockfile
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check TLS/network access; verification must remain enabled.' }
    # pnpm can reuse a package store entry without replaying Electron's
    # platform postinstall. Make the runtime check explicit so PartiCraft.cmd is
    # runnable after a fresh or restored checkout.
    $electronInstall = Join-Path $taskRoot 'node_modules\electron\install.js'
    $electronBinary = Join-Path $taskRoot 'node_modules\electron\dist\electron.exe'
    if ((Test-Path -LiteralPath $electronInstall) -and -not (Test-Path -LiteralPath $electronBinary)) {
        & $node $electronInstall
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $electronBinary)) {
            throw 'Electron runtime installation failed. Check TLS/network access and the Electron download cache.'
        }
    }
    $pythonArchive = Fetch 'https://www.python.org/ftp/python/3.13.5/python-3.13.5-embed-amd64.zip' 'python-3.13.5-embed-amd64.zip' '7D2650FD9D1B9D002D4A315D5F354247FD6A44F30517C7EF577B08F57A0FB6D9'
    $builderRoot = Join-Path $toolsRoot 'python-builder'
    $builder = Join-Path $builderRoot 'python.exe'
    if (-not (Test-Path -LiteralPath $builder)) {
        Expand-Archive -LiteralPath $pythonArchive -DestinationPath $builderRoot -Force
        [IO.File]::WriteAllText((Join-Path $builderRoot 'python313._pth'), "python313.zip`n.`nLib/site-packages`nimport site`n")
        $metadata = Invoke-RestMethod 'https://pypi.org/pypi/pip/25.1.1/json'
        $wheel = $metadata.urls | Where-Object { $_.filename -like '*py3-none-any.whl' } | Select-Object -First 1
        $wheelFile = Fetch $wheel.url $wheel.filename $wheel.digests.sha256
        & $builder -X utf8 -c 'import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' $wheelFile (Join-Path $builderRoot 'Lib\site-packages')
    }
    $pythonLock = if ($preprocessing) { 'packaging\windows\python-preprocessing.lock' } else { 'packaging\windows\python-runtime.lock' }
    & $builder -X utf8 -m pip install -r $pythonLock 'pytest==8.4.2'
    if ($LASTEXITCODE -ne 0) { throw 'Pinned Python dependency installation failed.' }
    $cadOptions = @()
    if ($PrecisionCad -or $Independent) {
        & $builder -X utf8 -m pip install --require-hashes --only-binary ':all:' -r 'packaging\windows\cad-runtime.lock'
        if ($LASTEXITCODE -ne 0) { throw 'Pinned precision CAD dependency installation failed.' }
        $cadOptions = @('--precision-cad')
    }
    # Independent Python Agent (particraft_agent) is the sole maintained Agent runtime;
    # legacy Rust services/agent-runtime and rustup toolchain bootstrap have been retired.
    & $builder -X utf8 -m pip install --require-hashes --only-binary ':all:' -r 'packaging\windows\independent-agent-runtime.lock'
    if ($LASTEXITCODE -ne 0) { throw 'Pinned independent Agent dependency installation failed.' }
    $cadOptions += '--independent-agent'
    $distributionOptions = @('--independent')
    if (-not $preprocessing -and (-not $CudaRoot -or -not (Test-Path -LiteralPath (Join-Path $CudaRoot 'include')))) {
        throw 'Source packaging requires CUDA 12.9 (CUDA 13 is not compatible with the pinned MPM delivery). Set -CudaRoot to its installed directory. The final application only needs an NVIDIA driver.'
    }
    if ($preprocessing) { & $builder -X utf8 scripts\prepare-python-runtime.py --preprocessing @cadOptions }
    else { & $builder -X utf8 scripts\prepare-python-runtime.py --cuda $CudaRoot @cadOptions }
    if ($LASTEXITCODE -ne 0) { throw 'Python runtime preparation failed.' }
    & $builder -X utf8 scripts\prepare-media-runtime.py
    if ($LASTEXITCODE -ne 0) { throw 'Media runtime preparation failed.' }
    if (-not $preprocessing) {
        $mpmArgs = @('--doctor')
        if ($MpmDelivery) {
            if ((Get-Item -LiteralPath $MpmDelivery).PSIsContainer) { $mpmArgs += @('--delivery', $MpmDelivery) }
            else { $mpmArgs += @('--archive', $MpmDelivery) }
        }
        & $builder -X utf8 scripts\prepare-mpm-runtime.py @mpmArgs
        if ($LASTEXITCODE -ne 0) { throw 'Pinned MPM preparation failed.' }
    }
    & $builder -X utf8 scripts\sync-python-modules.py
    if ($LASTEXITCODE -ne 0) { throw 'Product Python staging failed.' }
    if ($preprocessing) {
        & $builder -X utf8 scripts\prepare-preprocessing-development.py @distributionOptions
        if ($LASTEXITCODE -ne 0) { throw 'Preprocessing development runtime preparation failed.' }
    }
    Write-Host 'Local toolchain prepared. Start with scripts/start-dev.ps1.'
} finally { Pop-Location }
