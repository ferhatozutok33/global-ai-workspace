<#
.SYNOPSIS
  Idempotent installer for Global AI Workspace V4 (Windows).
  Installs V4 core, 9 global skills, Second Brain skeleton, Codex/T3 AGENTS.md,
  Python sci-eng venv, and deterministic CLI tools (no local LLM weights downloaded).
#>
param(
    [switch]$SkipToolInstall,
    [switch]$ForceOverwriteAgentsMd
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$AgentsDir = Join-Path $env:USERPROFILE ".agents"
$CodexDir = Join-Path $env:USERPROFILE ".codex"
$BinDir = Join-Path $AgentsDir "bin"
$VenvDir = Join-Path $AgentsDir "venvs\sci-eng"

Write-Host "=== Global AI Workspace V4 Setup ===" -ForegroundColor Cyan

# 1. Create target folders
New-Item -ItemType Directory -Force -Path $AgentsDir, $CodexDir, $BinDir, (Join-Path $AgentsDir "venvs") | Out-Null

# 2. Copy V4 core, skills, TOOL_REGISTRY, and v4ctl.cmd (without overwriting user state/)
foreach ($sub in @("v4\core", "v4\profiles", "v4\bench", "v4\tests")) {
    $src = Join-Path $RepoRoot "agents\$sub"
    $dst = Join-Path $AgentsDir $sub
    New-Item -ItemType Directory -Force -Path $dst | Out-Null
    Copy-Item "$src\*" $dst -Recurse -Force
}
Copy-Item (Join-Path $RepoRoot "agents\v4\cli.py") (Join-Path $AgentsDir "v4\cli.py") -Force

$v4CfgDst = Join-Path $AgentsDir "v4\config"
New-Item -ItemType Directory -Force -Path $v4CfgDst | Out-Null
if (-not (Test-Path (Join-Path $v4CfgDst "v4_config.json"))) {
    Copy-Item (Join-Path $RepoRoot "agents\v4\config\v4_config.json") (Join-Path $v4CfgDst "v4_config.json") -Force
}
if (-not (Test-Path (Join-Path $v4CfgDst "projects.json"))) {
    Copy-Item (Join-Path $RepoRoot "agents\v4\config\projects.example.json") (Join-Path $v4CfgDst "projects.json") -Force
}

$skillsDst = Join-Path $AgentsDir "skills"
New-Item -ItemType Directory -Force -Path $skillsDst | Out-Null
Copy-Item (Join-Path $RepoRoot "agents\skills\*") $skillsDst -Recurse -Force
Copy-Item (Join-Path $RepoRoot "agents\TOOL_REGISTRY.md") (Join-Path $AgentsDir "TOOL_REGISTRY.md") -Force
Copy-Item (Join-Path $RepoRoot "agents\bin\v4ctl.cmd") (Join-Path $BinDir "v4ctl.cmd") -Force

# 3. Copy Second Brain skeleton only if ~/.agents/memory does not exist yet
$memDst = Join-Path $AgentsDir "memory"
if (-not (Test-Path $memDst)) {
    Copy-Item (Join-Path $RepoRoot "agents\memory-template") $memDst -Recurse
    Write-Host "Initialized Second Brain skeleton at $memDst" -ForegroundColor Green
} else {
    Write-Host "Existing Second Brain preserved at $memDst" -ForegroundColor Yellow
}

# 4. Copy global AGENTS.md (with backup if modified)
$agentsMdDst = Join-Path $CodexDir "AGENTS.md"
if ((Test-Path $agentsMdDst) -and (-not $ForceOverwriteAgentsMd)) {
    Write-Host "Existing $agentsMdDst preserved (use -ForceOverwriteAgentsMd to replace)." -ForegroundColor Yellow
} else {
    Copy-Item (Join-Path $RepoRoot "codex\AGENTS.md") $agentsMdDst -Force
    Write-Host "Installed global AGENTS.md at $agentsMdDst" -ForegroundColor Green
}

# 5. Create Python sci-eng venv if missing
if (-not (Test-Path (Join-Path $VenvDir "Scripts\python.exe"))) {
    Write-Host "Creating Python venv at $VenvDir ..."
    python -m venv $VenvDir
}
& (Join-Path $VenvDir "Scripts\python.exe") -m pip install -q --upgrade pip pytest psutil ruff

# Copy ruff.exe into ~/.agents/bin if installed in venv
$venvRuff = Join-Path $VenvDir "Scripts\ruff.exe"
if ((Test-Path $venvRuff) -and (-not (Test-Path (Join-Path $BinDir "ruff.exe")))) {
    Copy-Item $venvRuff (Join-Path $BinDir "ruff.exe") -Force
}

# 6. Optional deterministic CLI tools via winget (ast-grep, gitleaks, osv-scanner, rtk)
if (-not $SkipToolInstall) {
    $wingetPkgs = @(
        @{ Id = "ast-grep.ast-grep"; Name = "ast-grep" },
        @{ Id = "Gitleaks.Gitleaks"; Name = "gitleaks" },
        @{ Id = "Google.OSVScanner"; Name = "osv-scanner" }
    )
    foreach ($pkg in $wingetPkgs) {
        if (-not (Get-Command $pkg.Name -ErrorAction SilentlyContinue)) {
            Write-Host "Installing $($pkg.Name) via winget..."
            try { winget install --id $pkg.Id -e --silent --accept-package-agreements --accept-source-agreements } catch { Write-Warning "Could not auto-install $($pkg.Name); install manually if needed." }
        }
    }
}

# 7. Add ~/.agents/bin to user PATH
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($userPath -notlike "*$BinDir*") {
    $newPath = if ([string]::IsNullOrWhiteSpace($userPath)) { $BinDir } else { "$userPath;$BinDir" }
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    Write-Host "Added $BinDir to User PATH (reopen terminal to use v4ctl)." -ForegroundColor Green
}

Write-Host "`nSetup complete! Next steps:" -ForegroundColor Cyan
Write-Host "  1. Reopen terminal and run: v4ctl status"
Write-Host "  2. Register a project:      v4ctl project-add --id myproj --path C:\path\to\repo"
Write-Host "  3. Enable fastsh MCP in T3 Code / Codex settings if desired (see README.md)."
