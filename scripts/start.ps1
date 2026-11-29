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

# True when something listens on the port. A plain TCP check: no proxy, no HTTP.
function Test-Port([int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $client.ConnectAsync("127.0.0.1", $Port).Wait(1000) -and $client.Connected
    } catch { $false } finally { $client.Close() }
}

function Wait-Port([int]$Port, [string]$Name) {
    Write-Host "Waiting for the $Name on port $Port ..."
    for ($i = 0; $i -lt 30; $i++) {
        if (Test-Port $Port) { return }
        Start-Sleep -Seconds 1
    }
    throw "The $Name did not start. Look at the 'CargoSentinel $Name' window."
}

# An API left over from a previous run would keep its old alerts
if (Test-Port 8000) {
    Write-Warning "An API is already running on :8000. Close it first for a clean demo."
}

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

# Wait for both servers before opening the page and sending positions
Wait-Port 8000 "API"
Wait-Port 8080 "dashboard"

$Url = "http://localhost:8080"
try { Start-Process $Url }
catch {
    try { Start-Process "explorer.exe" $Url }
    catch { Write-Warning "Could not open the browser. Open $Url yourself." }
}
Write-Host "Dashboard: $Url"
Write-Host "Running the simulator. Close the two other windows to stop the API and dashboard."
& $Python simulator\simulate.py @args
