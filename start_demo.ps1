param([switch]$PrepareVoiceInput, [switch]$PrepareLocalDialogue)

$ErrorActionPreference = "Stop"

$backendPath = Join-Path $PSScriptRoot "backend"
$frontendPath = Join-Path $PSScriptRoot "frontend"
$pythonPath = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$runtimePath = Join-Path $backendPath ".runtime"
$backendOutput = Join-Path $runtimePath "backend.stdout.log"
$backendError = Join-Path $runtimePath "backend.stderr.log"
$backendPidFile = Join-Path $runtimePath "backend.pid"
$healthUrl = "http://127.0.0.1:8000/api/health"
$transcriptionHealthUrl = "http://127.0.0.1:8000/api/transcription/health"
$frontendUrl = "http://127.0.0.1:5173/"
$coreHeaders = @{}
if ($env:ADAPTIVE_CORE_WEB_TOKEN) {
    $coreHeaders.Authorization = "Bearer $env:ADAPTIVE_CORE_WEB_TOKEN"
}

function Stop-ProcessTree {
    param([Parameter(Mandatory = $true)][int]$RootProcessId)

    $childIds = Get-CimInstance Win32_Process -Filter "ParentProcessId = $RootProcessId" -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty ProcessId
    foreach ($childId in $childIds) {
        Stop-ProcessTree -RootProcessId $childId
    }

    Stop-Process -Id $RootProcessId -Force -ErrorAction SilentlyContinue
}

function Get-ListenerProcessIds {
    param([Parameter(Mandatory = $true)][int]$Port)

    return @(
        Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty OwningProcess -Unique
    )
}

function Test-CheckoutBackendMarker {
    param([Parameter(Mandatory = $true)]$ListenerProcess)

    $marker = Get-Item -LiteralPath $backendPidFile -ErrorAction SilentlyContinue
    $launchRootId = 0
    if (-not $marker -or -not [int]::TryParse([string](Get-Content -LiteralPath $backendPidFile -Raw -ErrorAction SilentlyContinue), [ref]$launchRootId)) {
        return $false
    }

    # On Windows the venv launcher can be the listener's parent rather than the listener.
    $ancestor = $ListenerProcess
    for ($hop = 0; $ancestor -and $hop -lt 5; $hop++) {
        if ($ancestor.ProcessId -eq $launchRootId) {
            return $ancestor.CreationDate -and $ancestor.CreationDate.ToUniversalTime() -le $marker.LastWriteTimeUtc
        }
        $parentId = [int]$ancestor.ParentProcessId
        $ancestor = Get-CimInstance Win32_Process -Filter "ProcessId = $parentId" -ErrorAction SilentlyContinue
    }
    return $false
}

function Test-AdaptiveBackend {
    param([Parameter(Mandatory = $true)][int]$ProcessId)

    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if (-not $process -or -not (Test-CheckoutBackendMarker -ListenerProcess $process)) {
        return $false
    }

    $commandLine = [string]$process.CommandLine
    if (
        $commandLine -notmatch "(?i)-m\s+uvicorn\s+app\.main:app" -or
        $commandLine -notmatch "(?i)--host\s+127\.0\.0\.1" -or
        $commandLine -notmatch "(?i)--port\s+8000"
    ) {
        return $false
    }

    try {
        $health = Invoke-RestMethod -Uri $healthUrl -Headers $coreHeaders -TimeoutSec 2
        $transcriptionHealth = Invoke-RestMethod -Uri $transcriptionHealthUrl -Headers $coreHeaders -TimeoutSec 2
        return (
            $health.provider -in @("mock", "ollama", "openai") -and
            $transcriptionHealth.provider -eq "faster-whisper"
        )
    }
    catch {
        return $false
    }
}

function Test-AdaptiveFrontend {
    try {
        $response = Invoke-WebRequest -Uri $frontendUrl -TimeoutSec 2
        return $response.StatusCode -eq 200 -and $response.Content -like "*<title>Adaptive Character</title>*"
    }
    catch {
        return $false
    }
}

function Initialize-VoiceInput {
    if (-not $PrepareVoiceInput) { return }
    Write-Host "Preparing the cached voice-input model (no recording or download)..." -ForegroundColor Cyan
    try {
        $prepared = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/transcription/prepare" -Headers $coreHeaders -Method Post -TimeoutSec 45
        if (-not $prepared.model_loaded) { throw "Model was not prepared." }
        Write-Host "Voice-input model is loaded in the running backend." -ForegroundColor Green
    }
    catch {
        Write-Warning "Voice preloading was unavailable. Text demo can still run. See README model preparation steps."
    }
}

function Initialize-LocalDialogue {
    if (-not $PrepareLocalDialogue) { return }
    Write-Host "Preparing the installed local dialogue model (no conversation or download)..." -ForegroundColor Cyan
    try {
        $loadedModel = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/dialogue/local/prepare" -Headers $coreHeaders -Method Post -TimeoutSec 65
        if ($loadedModel.status -ne "ready") { throw "Model did not report readiness." }
        Write-Host "Local dialogue model is ready." -ForegroundColor Green
    }
    catch { Write-Warning "Unable to prepare the local model. Check Ollama and the startup instructions; the UI will still open." }
}

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "Python environment not found. Create .venv by following README.md."
}

if (-not (Test-Path -LiteralPath (Join-Path $frontendPath "node_modules"))) {
    throw "Frontend dependencies not found. Run npm install in frontend."
}

New-Item -ItemType Directory -Path $runtimePath -Force | Out-Null

$backendListenerIds = Get-ListenerProcessIds -Port 8000
$frontendListenerIds = Get-ListenerProcessIds -Port 5173
$connectionOverrides = @("DIALOGUE_PROVIDER", "OLLAMA_DIALOGUE_MODEL", "OLLAMA_DIALOGUE_BASE_URL", "OLLAMA_DIALOGUE_TIMEOUT_SECONDS", "MEMORY_DB_PATH",
    "TRANSCRIPTION_MODEL", "TRANSCRIPTION_MODEL_DIR", "TRANSCRIPTION_DEVICE", "TRANSCRIPTION_COMPUTE_TYPE", "TRANSCRIPTION_BEAM_SIZE",
    "ADAPTIVE_CORE_WEB_TOKEN", "ADAPTIVE_CORE_DESKTOP_TOKEN",
    "ADAPTIVE_OPENAI_PERSONAL", "ADAPTIVE_PERSONAL_OPENAI_API_KEY", "ADAPTIVE_PERSONAL_OPENAI_ORG_ID",
    "ADAPTIVE_PERSONAL_OPENAI_PROJECT_ID", "APP_ENABLE_OPENAI_VISION", "EXPERIENCE_REFLECTION_MODEL", "EXPERIENCE_CONSOLIDATION_MODEL",
    "PROACTIVE_OPENAI_MODEL")
$hasConnectionOverrides = $connectionOverrides | Where-Object { [Environment]::GetEnvironmentVariable($_, "Process") }
if ($hasConnectionOverrides -and ($backendListenerIds.Count -gt 0 -or $frontendListenerIds.Count -gt 0)) {
    throw "New connection or memory settings require a fresh launch. Stop your existing demo from its original terminal and try again. No process was stopped."
}

if ($frontendListenerIds.Count -gt 0) {
    $backendIsReady = $backendListenerIds.Count -eq 1 -and (Test-AdaptiveBackend -ProcessId $backendListenerIds[0])
    if ($frontendListenerIds.Count -eq 1 -and (Test-AdaptiveFrontend) -and $backendIsReady) {
        Initialize-LocalDialogue
        Initialize-VoiceInput
        Write-Host "Adaptive Character Lab is already running." -ForegroundColor Green
        Write-Host "Demo: $frontendUrl" -ForegroundColor Cyan
        exit 0
    }

    $frontendPids = $frontendListenerIds -join ", "
    throw "Port 5173 is already in use by PID(s): $frontendPids. Stop that process and retry."
}

$backendProcess = $null
$reusedBackend = $false

if ($backendListenerIds.Count -gt 0) {
    if ($backendListenerIds.Count -ne 1 -or -not (Test-AdaptiveBackend -ProcessId $backendListenerIds[0])) {
        $backendPids = $backendListenerIds -join ", "
        throw "Port 8000 is already in use by an unrecognized process (PID(s): $backendPids)."
    }

    $backendProcess = Get-Process -Id $backendListenerIds[0]
    $reusedBackend = $true
    Write-Host "Reusing the existing Adaptive Character Lab backend (PID $($backendProcess.Id))." -ForegroundColor DarkYellow
}
else {
    $backendProcess = Start-Process `
        -FilePath $pythonPath `
        -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000", "--workers", "1", "--no-proxy-headers") `
        -WorkingDirectory $backendPath `
        -WindowStyle Hidden `
        -RedirectStandardOutput $backendOutput `
        -RedirectStandardError $backendError `
        -PassThru
}

try {
    if (-not $reusedBackend) {
        [System.IO.File]::WriteAllText($backendPidFile, [string]$backendProcess.Id)
    }
    $health = $null
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        if ($backendProcess.HasExited) {
            $errorText = Get-Content -LiteralPath $backendError -Raw -ErrorAction SilentlyContinue
            throw "Backend failed to start.`n$errorText"
        }

        try {
            $health = Invoke-RestMethod -Uri $healthUrl -Headers $coreHeaders -TimeoutSec 1
            break
        }
        catch {
            Start-Sleep -Milliseconds 250
        }
    }

    if (-not $health) {
        throw "Backend health check timed out. See logs in backend/.runtime."
    }

    Write-Host "Backend: $($health.provider) / $($health.model)" -ForegroundColor Cyan
    Initialize-LocalDialogue
    Initialize-VoiceInput
    if ($reusedBackend) {
        Write-Host "Recovered a backend left by an earlier launch." -ForegroundColor DarkYellow
    }
    Write-Host "Demo: $frontendUrl" -ForegroundColor Cyan
    if ($reusedBackend) {
        Write-Host "Press Ctrl+C to stop this frontend; the existing backend will stay running." -ForegroundColor DarkGray
    }
    else {
        Write-Host "Press Ctrl+C to stop both servers." -ForegroundColor DarkGray
    }

    Set-Location -LiteralPath $frontendPath
    $serverOnlyVariables = @("ADAPTIVE_CORE_DESKTOP_TOKEN", "ADAPTIVE_PERSONAL_OPENAI_API_KEY", "OPENAI_API_KEY", "OPENAI_ADMIN_KEY",
        "OPENAI_CUSTOM_HEADERS", "AZURE_OPENAI_API_KEY", "ADAPTIVE_PERSONAL_OPENAI_ORG_ID", "ADAPTIVE_PERSONAL_OPENAI_PROJECT_ID")
    $serverOnlyValues = @{}
    try {
        foreach ($name in $serverOnlyVariables) {
            $serverOnlyValues[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
            [Environment]::SetEnvironmentVariable($name, $null, "Process")
        }
        npm run dev
    }
    finally {
        foreach ($name in $serverOnlyVariables) {
            [Environment]::SetEnvironmentVariable($name, $serverOnlyValues[$name], "Process")
        }
    }
}
finally {
    if ($backendProcess -and -not $reusedBackend) {
        if (-not $backendProcess.HasExited) {
            Stop-ProcessTree -RootProcessId $backendProcess.Id
        }
        if ((Get-Content -LiteralPath $backendPidFile -Raw -ErrorAction SilentlyContinue) -eq [string]$backendProcess.Id) {
            Remove-Item -LiteralPath $backendPidFile -Force -ErrorAction SilentlyContinue
        }
    }
}
