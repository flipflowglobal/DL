# ============================================================
# JDL.X Cluster Server — Windows PowerShell Launch Script
# Usage:  powershell -ExecutionPolicy Bypass -File start.ps1
# ============================================================
$ErrorActionPreference = "Stop"

Set-Location $PSScriptRoot

$Port        = if ($env:PORT)        { $env:PORT }        else { "3004" }
$ClusterName = if ($env:CLUSTER_NAME){ $env:CLUSTER_NAME } else { "JDL.X-Cluster" }
$CpuCores    = if ($env:CPU_CORES)   { $env:CPU_CORES }   else { "0" }

# ── Helpers ───────────────────────────────────────────────────
function Info($msg)  { Write-Host "[INFO]  $msg" -ForegroundColor Cyan }
function Ok($msg)    { Write-Host "[ OK ]  $msg" -ForegroundColor Green }
function Warn($msg)  { Write-Host "[WARN]  $msg" -ForegroundColor Yellow }
function Fail($msg)  { Write-Host "[FAIL]  $msg" -ForegroundColor Red; exit 1 }

# ── 1. Check Node.js ─────────────────────────────────────────
Info "Checking Node.js..."
try {
    $nodeVer = (node -v) 2>$null
    if (-not $nodeVer) { throw "not found" }
} catch {
    Fail "Node.js not found. Install from https://nodejs.org (v20+)"
}
$major = [int]($nodeVer.TrimStart('v').Split('.')[0])
if ($major -lt 20) { Fail "Node.js v20+ required, found $nodeVer" }
Ok "Node.js $nodeVer"

# ── 2. Check npm ─────────────────────────────────────────────
Info "Checking npm..."
try {
    $npmVer = (npm -v) 2>$null
    if (-not $npmVer) { throw "not found" }
} catch {
    Fail "npm not found"
}
Ok "npm $npmVer"

# ── 3. Install dependencies ──────────────────────────────────
$needsInstall = $false
if (-not (Test-Path "node_modules")) {
    $needsInstall = $true
} elseif (-not (Test-Path "node_modules\.package-lock.json")) {
    $needsInstall = $true
}

if ($needsInstall) {
    Info "Installing dependencies..."
    npm install --no-fund --no-audit
    if ($LASTEXITCODE -ne 0) { Fail "npm install failed" }
    Ok "Dependencies installed"
} else {
    Ok "Dependencies already installed"
}

# ── 4. Type check ────────────────────────────────────────────
Info "Running TypeScript type check..."
npx tsc --noEmit
if ($LASTEXITCODE -ne 0) { Fail "Type check failed — fix errors above" }
Ok "Type check passed — 0 errors"

# ── 5. Build ─────────────────────────────────────────────────
Info "Building production bundle..."
if (Test-Path "dist") { Remove-Item -Recurse -Force "dist" }
npm run build
if ($LASTEXITCODE -ne 0) { Fail "Build failed" }
if (-not (Test-Path "dist\server.mjs")) { Fail "Build output not found at dist\server.mjs" }
Ok "Build complete -> dist\server.mjs"

# ── 6. Launch ────────────────────────────────────────────────
Write-Host ""
Write-Host "===========================================================" -ForegroundColor Green
Write-Host "  JDL.X Cluster Server v1.1.0"                                -ForegroundColor Green
Write-Host "===========================================================" -ForegroundColor Green
Write-Host ""
Info "Port:       $Port"
Info "Cluster:    $ClusterName"
Info "CPU Cores:  $CpuCores (0=all)"
Info "Endpoints:"
Write-Host "    API:    http://0.0.0.0:${Port}/api/cluster/health"
Write-Host "    WS:     ws://0.0.0.0:${Port}/ws        (control)"
Write-Host "    WS:     ws://0.0.0.0:${Port}/ws/worker  (devices)"
Write-Host "    WS:     ws://0.0.0.0:${Port}/ws/stream  (events)"
Write-Host ""
Info "Starting server... (Ctrl+C to stop)"
Write-Host ""

node dist/server.mjs
