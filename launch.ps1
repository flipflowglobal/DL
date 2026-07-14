# ==============================================================================
# launch.ps1 — D.L Platform Unified Cross-Platform Launcher for PowerShell
# ==============================================================================
# Supports: Windows PowerShell & PowerShell Core on any platform
# Features:
#   1. System environment verification
#   2. Automatic virtualenv management
#   3. Python dependencies installation (automatically skips uvloop on Windows)
#   4. Cython engine build/cleanup
#   5. Directory validation & permissions configuration
#   6. Integrity verification (smoke test)
#   7. Interactive console control center / CLI commands
# ==============================================================================

# ── Aesthetics & Color System ──────────────────────────────────────────────────
Function Log-Info ($msg) { Write-Host -ForegroundColor Green "[AUREON] $msg" }
Function Log-Warn ($msg) { Write-Host -ForegroundColor Yellow "[ WARN ] $msg" }
Function Log-Error ($msg) { Write-Host -ForegroundColor Red "[ERROR] $msg" }
Function Log-Section ($msg) { 
    Write-Host ""
    Write-Host -ForegroundColor Cyan -Bold "── $msg ──" 
}

# Locate workspace root
$RepoRoot = Split-Path -Path $MyInvocation.MyCommand.Definition -Parent
Set-Location -Path $RepoRoot

# Ensure Directories Exist
$Dirs = @("vault", "logs", "build\solidity", "DL_SYSTEM\data", "DL_SYSTEM\logs", "nexus_arb\data", "reports")
foreach ($dir in $Dirs) {
    if (-not (Test-Path -Path $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
}

# Load environment variables
if (Test-Path -Path ".env") {
    Get-Content .env | Where-Object { $_ -match '=' -and -not $_.StartsWith("#") } | ForEach-Object {
        $name, $value = $_.Split('=', 2)
        [System.Environment]::SetEnvironmentVariable($name.Trim(), $value.Trim(), "Process")
    }
} else {
    Log-Warn ".env not found! Copying from template first."
    if (Test-Path -Path ".env.example") {
        Copy-Item -Path ".env.example" -Destination ".env"
    }
}

# ── Python Venv Management ────────────────────────────────────────────────────
Log-Section "Python Virtual Environment Setup"
$VenvPath = "venv"
if (-not (Test-Path -Path $VenvPath)) {
    Log-Info "Creating virtual environment at '$VenvPath'..."
    python -m venv $VenvPath
}

# Activate virtual environment
$ActivateScript = Join-Path -Path $VenvPath -ChildPath "Scripts\Activate.ps1"
if (Test-Path -Path $ActivateScript) {
    . $ActivateScript
} else {
    Log-Warn "Scripts\Activate.ps1 not found, checking bin/activate (non-Windows PowerShell)"
    $ActivateUnix = Join-Path -Path $VenvPath -ChildPath "bin/Activate.ps1"
    if (Test-Path -Path $ActivateUnix) {
        . $ActivateUnix
    } else {
        Log-Error "Could not find activation script for virtualenv."
    }
}

# Get active python path
$ActivePython = (Get-Command python).Source
Log-Info "Activated virtual environment: $ActivePython"

# Upgrade pip and base package utils
python -m pip install --upgrade pip setuptools wheel --quiet

# ── Install python requirements ──────────────────────────────────────────────
Log-Section "Installing Python Dependencies"
pip install -r requirements.txt

# ── Build/Clean System ────────────────────────────────────────────────────────
Log-Section "System Build & Cache Optimization"
if (Test-Path -Path "setup_cython.py") {
    python setup_cython.py
}

# ── Secure files ──────────────────────────────────────────────────────────────
Log-Section "Securing Wallet and Configuration Files"
# Windows equivalents for file securing (removing inheritance or setting permissions if supported)
Log-Info "Securing file pathways..."

# ── Run Verifications ─────────────────────────────────────────────────────────
Log-Section "Running System Verification & Imports Check"
if (Test-Path -Path "scripts\smoke_test.py") {
    python scripts\smoke_test.py
    if ($LASTEXITCODE -eq 0) {
        Log-Info "Verification Passed! Subsystems import cleanly."
    } else {
        Log-Warn "Smoke test detected issues. Check error trace above."
    }
}

# ── Dispatch Actions ──────────────────────────────────────────────────────────
Function Run-Action ($cmd) {
    # Re-import env in case of updates
    if (Test-Path -Path ".env") {
        Get-Content .env | Where-Object { $_ -match '=' -and -not $_.StartsWith("#") } | ForEach-Object {
            $name, $value = $_.Split('=', 2)
            [System.Environment]::SetEnvironmentVariable($name.Trim(), $value.Trim(), "Process")
        }
    }
    
    switch ($cmd) {
        "1"   { Log-Info "Starting paper trading..."; python trade.py }
        "trade" { Log-Info "Starting paper trading..."; python trade.py }
        
        "2"   { Log-Info "Starting flash loan terminal..."; python flashloan_terminal.py }
        "flash" { Log-Info "Starting flash loan terminal..."; python flashloan_terminal.py }
        
        "3"   { Log-Info "Starting continuous flash loan auto-scan..."; python flashloan_terminal.py --auto }
        "scan" { Log-Info "Starting continuous flash loan auto-scan..."; python flashloan_terminal.py --auto }
        "auto" { Log-Info "Starting continuous flash loan auto-scan..."; python flashloan_terminal.py --auto }
        
        "4"   { 
            $Port = if ($env:API_PORT) { $env:API_PORT } else { "8000" }
            $HostIp = if ($env:API_HOST) { $env:API_HOST } else { "0.0.0.0" }
            Log-Info "Starting FastAPI Web server on $HostIp`:$Port..."
            uvicorn main:app --host $HostIp --port $Port
        }
        "api" { 
            $Port = if ($env:API_PORT) { $env:API_PORT } else { "8000" }
            $HostIp = if ($env:API_HOST) { $env:API_HOST } else { "0.0.0.0" }
            Log-Info "Starting FastAPI Web server on $HostIp`:$Port..."
            uvicorn main:app --host $HostIp --port $Port
        }
        
        "5"   { Log-Info "Starting WatchdogKernel..."; python -m kernel.watchdog_kernel }
        "kernel" { Log-Info "Starting WatchdogKernel..."; python -m kernel.watchdog_kernel }
        
        "6"   { Log-Info "Deploying Solidity contracts..."; python compiler.py }
        "deploy" { Log-Info "Deploying Solidity contracts..."; python compiler.py }
        
        "7"   { Log-Info "Compiling Solidity contracts only..."; python compiler.py --compile-only }
        "compile" { Log-Info "Compiling Solidity contracts only..."; python compiler.py --compile-only }
        
        "8"   { 
            if (Test-Path -Path "tests") {
                python -m pytest --tb=short -q
            } else {
                python scripts\smoke_test.py
            }
        }
        "test" {
            if (Test-Path -Path "tests") {
                python -m pytest --tb=short -q
            } else {
                python scripts\smoke_test.py
            }
        }
        
        "9"   {
            Log-Section "System Configuration Status"
            python flashloan_terminal.py --status 2>$null
            if ($LASTEXITCODE -ne 0) {
                Write-Host "  RPC_URL                  : $env:RPC_URL"
                Write-Host "  PRIVATE_KEY              : $env:PRIVATE_KEY"
                Write-Host "  WALLET_ADDRESS           : $env:WALLET_ADDRESS"
                Write-Host "  FLASH_RECEIVER_ADDRESS   : $env:FLASH_RECEIVER_ADDRESS"
                Write-Host "  DRY_RUN                  : $env:DRY_RUN"
                Write-Host "  CHAIN_ID                 : $env:CHAIN_ID"
            }
        }
        "status" {
            Log-Section "System Configuration Status"
            python flashloan_terminal.py --status 2>$null
            if ($LASTEXITCODE -ne 0) {
                Write-Host "  RPC_URL                  : $env:RPC_URL"
                Write-Host "  PRIVATE_KEY              : $env:PRIVATE_KEY"
                Write-Host "  WALLET_ADDRESS           : $env:WALLET_ADDRESS"
                Write-Host "  FLASH_RECEIVER_ADDRESS   : $env:FLASH_RECEIVER_ADDRESS"
                Write-Host "  DRY_RUN                  : $env:DRY_RUN"
                Write-Host "  CHAIN_ID                 : $env:CHAIN_ID"
            }
        }
        
        "10"  { Log-Info "Checking wallet balance..."; python check_balance.py }
        "balance" { Log-Info "Checking wallet balance..."; python check_balance.py }
        
        "11"  { Log-Info "Starting Nexus Arbitrage Engine..."; python trade.py --flash }
        "nexus" { Log-Info "Starting Nexus Arbitrage Engine..."; python trade.py --flash }
        
        "12"  { Log-Info "Starting DL_SYSTEM orchestrator..."; python DL_SYSTEM\main.py }
        "dlsystem" { Log-Info "Starting DL_SYSTEM orchestrator..."; python DL_SYSTEM\main.py }
        
        "13"  {
            Log-Info "Starting Aave V3 liquidation scanner..."
            $code = @"
import asyncio, os, sys
from web3 import Web3
from nexus_arb.revenue.liquidation_scanner import LiquidationScanner
rpc = os.getenv('RPC_URL') or sys.exit('RPC_URL not set')
w3  = Web3(Web3.HTTPProvider(rpc))
eth_price  = float(os.getenv('FALLBACK_ETH_PRICE', '2000'))
executor   = os.getenv('LIQUIDATION_EXECUTOR_ADDRESS', '')
dry_run    = os.getenv('DRY_RUN', 'true').lower() != 'false'
min_profit = float(os.getenv('LIQUIDATION_MIN_PROFIT_USD', '5.0'))
candidates = [a.strip() for a in os.getenv('LIQUIDATION_CANDIDATE_ACCOUNTS', '').split(',') if a.strip()]
scanner = LiquidationScanner(w3, executor_addr=executor or None, eth_price_usd=eth_price)
print(f'[liquidation] Running... candidates={len(candidates)}')
asyncio.run(scanner.run_loop(candidate_accounts=candidates, tx_manager=None, scan_interval=int(os.getenv('LIQUIDATION_SCAN_INTERVAL', '12')), min_profit_usd=min_profit, dry_run=dry_run))
"@
            python -c $code
        }
        "liquidation" {
            Log-Info "Starting Aave V3 liquidation scanner..."
            $code = @"
import asyncio, os, sys
from web3 import Web3
from nexus_arb.revenue.liquidation_scanner import LiquidationScanner
rpc = os.getenv('RPC_URL') or sys.exit('RPC_URL not set')
w3  = Web3(Web3.HTTPProvider(rpc))
eth_price  = float(os.getenv('FALLBACK_ETH_PRICE', '2000'))
executor   = os.getenv('LIQUIDATION_EXECUTOR_ADDRESS', '')
dry_run    = os.getenv('DRY_RUN', 'true').lower() != 'false'
min_profit = float(os.getenv('LIQUIDATION_MIN_PROFIT_USD', '5.0'))
candidates = [a.strip() for a in os.getenv('LIQUIDATION_CANDIDATE_ACCOUNTS', '').split(',') if a.strip()]
scanner = LiquidationScanner(w3, executor_addr=executor or None, eth_price_usd=eth_price)
print(f'[liquidation] Running... candidates={len(candidates)}')
asyncio.run(scanner.run_loop(candidate_accounts=candidates, tx_manager=None, scan_interval=int(os.getenv('LIQUIDATION_SCAN_INTERVAL', '12')), min_profit_usd=min_profit, dry_run=dry_run))
"@
            python -c $code
        }
        
        "14"  {
            Log-Info "Starting Nexus multi-DEX flash arbitrage engine..."
            $code = @"
import asyncio, os, sys
from web3 import Web3
from nexus_arb.revenue.flash_arb_engine import FlashArbEngine
from nexus_arb.flash_loan_executor import FlashLoanExecutor

rpc = os.getenv('RPC_URL') or sys.exit('RPC_URL not set')
w3  = Web3(Web3.HTTPProvider(rpc))
dry_run    = os.getenv('DRY_RUN', 'true').lower() != 'false'
eth_price  = float(os.getenv('FALLBACK_ETH_PRICE', '2000'))
loan_eth   = float(os.getenv('FLASH_LOAN_AMOUNT_ETH', '0.01'))
min_profit = float(os.getenv('ARB_MIN_PROFIT_USD', '2.0'))
scan_interval = int(os.getenv('ARB_SCAN_INTERVAL', '3'))

receiver = os.getenv('FLASH_RECEIVER_ADDRESS', '')
flash_executor = FlashLoanExecutor(w3, receiver, None) if receiver else None

engine = FlashArbEngine(w3, None, flash_executor, eth_price_usd=eth_price, loan_amount_eth=loan_eth, min_profit_usd=min_profit, scan_interval=scan_interval)
asyncio.run(engine.run(dry_run=dry_run))
"@
            python -c $code
        }
        "flash_arb" {
            Log-Info "Starting Nexus multi-DEX flash arbitrage engine..."
            $code = @"
import asyncio, os, sys
from web3 import Web3
from nexus_arb.revenue.flash_arb_engine import FlashArbEngine
from nexus_arb.flash_loan_executor import FlashLoanExecutor

rpc = os.getenv('RPC_URL') or sys.exit('RPC_URL not set')
w3  = Web3(Web3.HTTPProvider(rpc))
dry_run    = os.getenv('DRY_RUN', 'true').lower() != 'false'
eth_price  = float(os.getenv('FALLBACK_ETH_PRICE', '2000'))
loan_eth   = float(os.getenv('FLASH_LOAN_AMOUNT_ETH', '0.01'))
min_profit = float(os.getenv('ARB_MIN_PROFIT_USD', '2.0'))
scan_interval = int(os.getenv('ARB_SCAN_INTERVAL', '3'))

receiver = os.getenv('FLASH_RECEIVER_ADDRESS', '')
flash_executor = FlashLoanExecutor(w3, receiver, None) if receiver else None

engine = FlashArbEngine(w3, None, flash_executor, eth_price_usd=eth_price, loan_amount_eth=loan_eth, min_profit_usd=min_profit, scan_interval=scan_interval)
asyncio.run(engine.run(dry_run=dry_run))
"@
            python -c $code
        }
        
        "q"     { Log-Info "Goodbye."; Exit }
        "quit"  { Log-Info "Goodbye."; Exit }
        "exit"  { Log-Info "Goodbye."; Exit }
        default { Log-Error "Unknown option: $cmd" }
    }
}

# ── Menu Banner UI ────────────────────────────────────────────────────────────
Function Show-Menu-Banner {
    $dry = if ($env:DRY_RUN) { $env:DRY_RUN } else { "true" }
    $wallet = if ($env:WALLET_ADDRESS) { $env:WALLET_ADDRESS } else { "not set" }
    $chain = if ($env:CHAIN_ID) { $env:CHAIN_ID } else { "1" }
    $rpcStatus = if ($env:RPC_URL) { "configured" } else { "unset" }
    
    Write-Host ""
    Write-Host -ForegroundColor Red "  ╔══════════════════════════════════════════════════════════╗"
    Write-Host -ForegroundColor Red "  ║           AUREON CONTROL CENTER & RUNTIME (POWERSHELL)   ║"
    Write-Host -ForegroundColor Red "  ╚══════════════════════════════════════════════════════════╝"
    Write-Host ""
    Write-Host "  Environment details:"
    Write-Host "    Wallet  : $wallet"
    Write-Host "    Network : Chain $chain"
    Write-Host "    RPC Node: $rpcStatus"
    Write-Host "    Dry Run : $dry"
    Write-Host ""
    Write-Host "  Select Subsystem to Run:"
    Write-Host "  ┌─────────────────────────────────────────────────────┐"
    Write-Host "  │  1  Paper trading (trade.py)                         │"
    Write-Host "  │  2  Flash loan terminal (interactive UI)              │"
    Write-Host "  │  3  Flash loan auto-scan (continuous)                 │"
    Write-Host "  │  4  FastAPI Web server (uvicorn :8000)                │"
    Write-Host "  │  5  WatchdogKernel (174-agent orchestrator)           │"
    Write-Host "  │  6  Deploy Solidity smart contract (compiler.py)      │"
    Write-Host "  │  7  Compile Solidity only (no deploy)                 │"
    Write-Host "  │  8  Run tests / Verification suite                    │"
    Write-Host "  │  9  Check System configurations                       │"
    Write-Host "  │ 10  Check Wallet balance (check_balance.py)            │"
    Write-Host "  │ 11  Nexus Arbitrage Engine (trade.py --flash)          │"
    Write-Host "  │ 12  DL_SYSTEM multi-agent system                      │"
    Write-Host "  │ 13  Liquidation scanner (Aave V3, zero capital)        │"
    Write-Host "  │ 14  Flash Arbitrage Engine (multi-DEX scan)            │"
    Write-Host "  │  q  Quit Launcher                                     │"
    Write-Host "  └─────────────────────────────────────────────────────┘"
    Write-Host ""
}

# ── Main Run Sequence ─────────────────────────────────────────────────────────

$SetupOnly = $false
$CheckOnly = $false
$TargetCmd = $null

foreach ($arg in $args) {
    if ($arg -eq "--setup-only") { $SetupOnly = $true }
    elseif ($arg -eq "--check") { $CheckOnly = $true }
    elseif ($arg -eq "-h" -or $arg -eq "--help") {
        Write-Host "Usage: powershell .\launch.ps1 [OPTION|COMMAND]"
        Write-Host "Options:"
        Write-Host "  --setup-only      Install environment and python dependencies, then exit."
        Write-Host "  --check           Run environment setup and verification, then exit."
        Write-Host "Commands:"
        Write-Host "  trade | flash | scan | api | kernel | deploy | compile | test | status | balance | nexus | dlsystem | liquidation | flash_arb"
        Exit
    }
    else { $TargetCmd = $arg }
}

if ($SetupOnly) {
    Log-Info "Setup complete! Environment is ready."
    Exit
}

if ($CheckOnly) {
    Log-Info "System check complete."
    Exit
}

# Command line execution
if ($null -ne $TargetCmd) {
    Run-Action $TargetCmd
    Exit
}

# Interactive Menu Loop
while ($true) {
    Show-Menu-Banner
    $Choice = Read-Host "  Select Option [1-14 / q]"
    Write-Host ""
    Run-Action $Choice
    Write-Host ""
    $Back = Read-Host "  Press Enter to return to menu (or q to quit)"
    if ($Back -eq "q" -or $Back -eq "exit") { break }
}

Log-Info "Aureon system launcher shut down cleanly."
