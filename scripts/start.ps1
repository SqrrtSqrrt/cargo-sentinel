# Starts the whole demo on Windows, without make:
#   - creates the venv and installs dependencies on the first run
#   - opens the API (:8000) and the dashboard (:8080) in two new windows
#   - opens the dashboard in the browser
#   - runs the simulator in this window
#
# Usage, from the repo root:
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 --set attacks --report
# Any arguments are passed to simulator\simulate.py.

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Shell = (Get-Process -Id $PID).Path  # powershell.exe or pwsh.exe, whichever runs this

Set-Location $Root

# First run: venv, dependencies, .env
if (-not (Test-Path $Python)) {
    Write-Host "First run: creating .venv and installing dependencies..."
    if (Get-Command py -ErrorAction SilentlyContinue) { py -3 -m venv .venv }
    elseif (Get-Command python -ErrorAction SilentlyContinue) { python -m venv .venv }
    else { throw "Python not found. Install Python 3.11+ and tick 'Add Python to PATH'." }
    & $Python -m pip install -U pip
    & $Python -m pip install -r requirements-dev.txt
    if ($LASTEXITCODE -ne 0) { throw "pip install failed." }
}
if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env" }

# An API left over from a previous run would keep its old alerts
try {
    Invoke-WebRequest "http://localhost:8000/" -UseBasicParsing -TimeoutSec 2 | Out-Null
    Write-Warning "An API is already running on :8000. Close it first for a clean demo."
} catch { }

Start-Process $Shell -WorkingDirectory (Join-Path $Root "backend") -ArgumentList @(
    "-NoExit", "-Command",
    "`$Host.UI.RawUI.WindowTitle = 'CargoSentinel API'; " +
    "..\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000"
)
Start-Process $Shell -WorkingDirectory $Root -ArgumentList @(
    "-NoExit", "-Command",
    "`$Host.UI.RawUI.WindowTitle = 'CargoSentinel dashboard'; " +
    ".venv\Scripts\python.exe -m http.server 8080 --directory dashboard"
)

# Wait for the API before sending positions
Write-Host "Waiting for the API on http://localhost:8000 ..."
$ready = $false
for ($i = 0; $i -lt 30 -and -not $ready; $i++) {
    try {
        Invoke-WebRequest "http://localhost:8000/" -UseBasicParsing -TimeoutSec 2 | Out-Null
        $ready = $true
    } catch { Start-Sleep -Seconds 1 }
}
if (-not $ready) { throw "The API did not start. Look at the 'CargoSentinel API' window." }

Start-Process "http://localhost:8080"
Write-Host "Running the simulator. Close the two other windows to stop the API and dashboard."
& $Python simulator\simulate.py @args
