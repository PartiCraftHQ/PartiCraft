param([switch]$DebugDesktop, [switch]$PreviewSetup)
$ErrorActionPreference = 'Stop'
try { $Host.UI.RawUI.WindowTitle = 'PartiCraft' } catch { }
$taskRoot = Split-Path -Parent $PSScriptRoot
$node = Join-Path $taskRoot '.local\tools\node\node.exe'
$runtime = Join-Path $taskRoot '.local\runtime'
$python = Join-Path $runtime 'python\python.exe'
$distributionFile = Join-Path $runtime 'particraft-distribution.json'
$distribution = if (Test-Path -LiteralPath $distributionFile) {
    Get-Content -LiteralPath $distributionFile -Raw -Encoding UTF8 | ConvertFrom-Json
}
$agent = Join-Path $runtime 'python\Lib\site-packages\particraft_agent\__main__.py'
foreach ($file in @($node, $python, $agent)) {
    if (-not (Test-Path -LiteralPath $file)) { throw "Runtime missing: $file. Run scripts\bootstrap.ps1 to prepare the independent Python Agent runtime." }
}
$env:PATH = (Split-Path -Parent $node) + ';' + $env:PATH
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$resolvedSolverEntry = $null
if ($env:PARTICRAFT_UNIFIED_SOLVER_ENTRY -and (Test-Path -LiteralPath $env:PARTICRAFT_UNIFIED_SOLVER_ENTRY -PathType Leaf)) {
    $resolvedSolverEntry = (Resolve-Path -LiteralPath $env:PARTICRAFT_UNIFIED_SOLVER_ENTRY).Path
}
if (-not $resolvedSolverEntry) {
    $capsuleCandidates = @(
        (Join-Path $taskRoot 'third_party\mpm-solver-win64\mpm-solver.exe'),
        (Join-Path $runtime 'unified-solver\mpm-solver.exe')
    )
    if ($env:PARTICRAFT_SOLVER_RELEASE_DIR) {
        $capsuleCandidates += (Join-Path $env:PARTICRAFT_SOLVER_RELEASE_DIR 'mpm-solver.exe')
        $capsuleCandidates += (Join-Path $env:PARTICRAFT_SOLVER_RELEASE_DIR 'mpm-solver-win64\mpm-solver.exe')
    }
    foreach ($cand in $capsuleCandidates) {
        if (Test-Path -LiteralPath $cand -PathType Leaf) {
            $resolvedSolverEntry = (Resolve-Path -LiteralPath $cand).Path
            break
        }
    }
}
if (-not $resolvedSolverEntry -and $env:PARTICRAFT_DEV_SOLVER_SOURCE -eq '1') {
    $siblingSolver = Join-Path (Split-Path -Parent $taskRoot) 'unified-mpm-solver\main.py'
    if (Test-Path -LiteralPath $siblingSolver -PathType Leaf) {
        $resolvedSolverEntry = (Resolve-Path -LiteralPath $siblingSolver).Path
    }
}
if ($resolvedSolverEntry) {
    $env:PARTICRAFT_UNIFIED_SOLVER = '1'
    $env:PARTICRAFT_UNIFIED_SOLVER_ENTRY = $resolvedSolverEntry
    if ($resolvedSolverEntry -like '*.py') {
        if (-not $env:PARTICRAFT_UNIFIED_PYTHON) {
            $sysPy = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
            if (Test-Path -LiteralPath $sysPy -PathType Leaf) { $env:PARTICRAFT_UNIFIED_PYTHON = $sysPy }
        }
    }
    if (-not $env:CUDA_PATH -and (Test-Path -LiteralPath 'C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.9')) {
        $env:CUDA_PATH = 'C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.9'
    }
}
if ($DebugDesktop) { $env:TIANIX_DEBUG_DESKTOP = '1'; $env:ENABLE_PLAYWRIGHT = '1' }
$logDirectory = Join-Path $taskRoot '.local\data\logs'
New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null
$hasher = [Security.Cryptography.SHA256]::Create()
$key = ([BitConverter]::ToString($hasher.ComputeHash([Text.Encoding]::UTF8.GetBytes($taskRoot)))).Replace('-', '').Substring(0,16)
$mutex = New-Object Threading.Mutex($false, ('Local\Tianix-Dev-' + $key))
$sessionPath = Join-Path $logDirectory 'dev-session.json'
function Test-DevelopmentSession {
    try {
        $session = Get-Content -LiteralPath $sessionPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($session.state -ne 'running' -or $session.desktopRoot -ne (Join-Path $taskRoot 'apps\studio')) { return $false }
        # A response from an arbitrary process on the preferred port is not proof
        # that the existing PartiCraft supervisor/desktop is ready.
        $supervisorProcess = Get-Process -Id $session.supervisorPid -ErrorAction Stop
        $desktopProcess = Get-Process -Id $session.electronPid -ErrorAction Stop
        return $supervisorProcess.Path -eq $node -and $desktopProcess.Path -eq (Join-Path $taskRoot 'node_modules\electron\dist\electron.exe')
    } catch { return $false }
}
try { $ownsMutex = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $ownsMutex = $true }
if ($env:PARTICRAFT_LOCAL_SOLID -eq '1' -and -not $ownsMutex) {
    $mutex.Dispose()
    throw '请先关闭当前 PartiCraft，再打开独立固体求解窗口。'
}
if ($PreviewSetup -and -not $ownsMutex) {
    $mutex.Dispose()
    throw '请先关闭当前 PartiCraft 窗口，再打开初始配置检查。'
}
if (-not $ownsMutex) {
    # A closing supervisor may still hold the mutex after its dev server exits.
    # Do not launch an orphan Electron using a stale production build in that gap.
    $ready = $false
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    while (-not $ownsMutex -and -not $ready -and [DateTime]::UtcNow -lt $deadline) {
        $ready = Test-DevelopmentSession
        if (-not $ready) {
            try { $ownsMutex = $mutex.WaitOne(300) } catch [Threading.AbandonedMutexException] { $ownsMutex = $true }
        }
    }
    if (-not $ownsMutex -and -not $ready) { $mutex.Dispose(); throw 'PartiCraft 正在启动或退出，请稍后重试。详情见 .local\data\logs。' }
}
if (-not $ownsMutex) {
    $activeSession = Get-Content -LiteralPath $sessionPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($activeSession.setupPreview) {
        $mutex.Dispose()
        throw '请先关闭初始配置检查窗口，再启动日常版 PartiCraft。'
    }
    # The existing main process handles the second instance and focuses its window.
    Push-Location (Join-Path $taskRoot 'apps\studio')
    try { & (Join-Path $taskRoot 'node_modules\electron\dist\electron.exe') '.' }
    finally { Pop-Location; $mutex.Dispose() }
    exit 0
}
try {
$desktopLogDirectory = $logDirectory
if ($PreviewSetup) {
    $profile = Join-Path $taskRoot ('.local\onboarding-preview\' + [Guid]::NewGuid().ToString('N'))
    $desktopLogDirectory = Join-Path $profile 'logs'
    New-Item -ItemType Directory -Force -Path $desktopLogDirectory | Out-Null
    foreach ($name in (Get-ChildItem Env:).Name) {
        if ($name -match '^(PARTICRAFT_(PROVIDER|MODEL|DEFAULT_(PROVIDER|MODEL)|PREDEFINED_MODELS|EXTERNAL_BACKEND.*)|TIANIX_SOLVER_(URL|KEY))$' -or
            $name -match '(API_KEY|ACCESS_TOKEN|AUTH_TOKEN|CLIENT_SECRET)$') {
            [Environment]::SetEnvironmentVariable($name, $null, 'Process')
        }
    }
    $env:PARTICRAFT_SETUP_PREVIEW = '1'
    $env:TIANIX_DATA_DIR = $profile
    $env:TIANIX_PROJECTS_DIR = Join-Path $profile 'projects'
    $env:PARTICRAFT_DISABLE_KEYRING = '1'
    $env:DOTENV_CONFIG_PATH = Join-Path $profile 'credentials.env'
}
& $python (Join-Path $PSScriptRoot 'sync-python-modules.py')
if ($LASTEXITCODE -ne 0) { throw 'Runtime module staging failed.' }
Push-Location (Join-Path $taskRoot 'apps\studio')
try {
    & $node 'scripts\prepare-mpm-desktop.cjs'
    if ($LASTEXITCODE -ne 0) { throw 'Desktop preparation failed.' }
    Write-Host ('正在启动 PartiCraft。日志：' + (Join-Path $desktopLogDirectory 'desktop.log'))
    # Windows PowerShell 5 treats native stderr warnings as terminating errors
    # under ErrorActionPreference=Stop. Redirect at the process boundary instead.
    # Start-Process -Wait waits for the entire Windows descendant job, including
    # a CAD process that may outlive Electron. Only the supervisor owns this
    # launch session: release its mutex as soon as that process itself exits.
    $supervisor = Start-Process -FilePath $node -ArgumentList 'scripts\start-mpm-dev.mjs' -WorkingDirectory (Get-Location).Path -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $desktopLogDirectory 'desktop.log') -RedirectStandardError (Join-Path $desktopLogDirectory 'desktop.stderr.log')
    try {
        # PowerShell 5 may otherwise expose a null ExitCode after a fast exit.
        # Retain this process handle before waiting, without tracking children.
        $null = $supervisor.Handle
        $supervisor.WaitForExit()
        $supervisor.Refresh()
        $supervisorExitCode = $supervisor.ExitCode
    } finally { $supervisor.Dispose() }
    if ($supervisorExitCode -ne 0) { throw ('PartiCraft 启动失败。详情见 ' + (Join-Path $desktopLogDirectory 'desktop.stderr.log')) }
} finally { Pop-Location }
} finally { $mutex.ReleaseMutex(); $mutex.Dispose() }
