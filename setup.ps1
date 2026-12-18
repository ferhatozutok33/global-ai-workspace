<#
.SYNOPSIS
  Idempotent installer for Global AI Workspace V4 (Windows).
  Installs V4 core, 10 global skills, Second Brain skeleton, Codex/Gemini hardlinked AGENTS.md,
  Python sci-eng venv, and optional deterministic CLI tools (no local LLM weights downloaded).
#>
param(
    [switch]$SkipToolInstall,
    [switch]$ForceOverwriteAgentsMd
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$AgentsDir = Join-Path $env:USERPROFILE ".agents"
$CodexDir = Join-Path $env:USERPROFILE ".codex"
$GeminiDir = Join-Path $env:USERPROFILE ".gemini"
$BinDir = Join-Path $AgentsDir "bin"
$VenvDir = Join-Path $AgentsDir "venvs\sci-eng"

Write-Host "=== Global AI Workspace V4 Setup ===" -ForegroundColor Cyan

# 0. Prerequisite check: Python 3.11+
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python bulunamadi. Lutfen Python 3.11+ kurun (ornek: winget install Python.Python.3.12) ve yeni bir terminalde setup.ps1 betigini tekrar calistirin."
}

# 1. Create target folders
New-Item -ItemType Directory -Force -Path $AgentsDir, $CodexDir, $GeminiDir, $BinDir, (Join-Path $AgentsDir "venvs") | Out-Null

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
foreach ($optCfg in @("routing_policy.json", "qwen4_strata_profile.json")) {
    $optSrc = Join-Path $RepoRoot "agents\v4\config\$optCfg"
    $optDst = Join-Path $v4CfgDst $optCfg
    if ((Test-Path $optSrc) -and (-not (Test-Path $optDst))) {
        Copy-Item $optSrc $optDst -Force
    }
}

$skillsDst = Join-Path $AgentsDir "skills"
New-Item -ItemType Directory -Force -Path $skillsDst | Out-Null
Copy-Item (Join-Path $RepoRoot "agents\skills\*") $skillsDst -Recurse -Force

$toolRegistryDst = Join-Path $AgentsDir "TOOL_REGISTRY.md"
if (-not (Test-Path $toolRegistryDst)) {
    Copy-Item (Join-Path $RepoRoot "agents\TOOL_REGISTRY.md") $toolRegistryDst -Force
} else {
    Write-Host "Existing $toolRegistryDst preserved." -ForegroundColor Yellow
}
Copy-Item (Join-Path $RepoRoot "agents\bin\v4ctl.cmd") (Join-Path $BinDir "v4ctl.cmd") -Force

# 3. Copy Second Brain skeleton only if ~/.agents/memory does not exist yet
$memDst = Join-Path $AgentsDir "memory"
if (-not (Test-Path $memDst)) {
    Copy-Item (Join-Path $RepoRoot "agents\memory-template") $memDst -Recurse
    Write-Host "Initialized Second Brain skeleton at $memDst" -ForegroundColor Green
} else {
    Write-Host "Existing Second Brain preserved at $memDst" -ForegroundColor Yellow
}

# 4. Install global AGENTS.md in ~/.codex and hardlink to ~/.gemini/AGENTS.md
$agentsMdDst = Join-Path $CodexDir "AGENTS.md"
if ((Test-Path $agentsMdDst) -and (-not $ForceOverwriteAgentsMd)) {
    Write-Host "Existing $agentsMdDst preserved (use -ForceOverwriteAgentsMd to replace)." -ForegroundColor Yellow
} else {
    Copy-Item (Join-Path $RepoRoot "codex\AGENTS.md") $agentsMdDst -Force
    Write-Host "Installed global AGENTS.md at $agentsMdDst" -ForegroundColor Green
}

$geminiAgentsDst = Join-Path $GeminiDir "AGENTS.md"
if ((Test-Path $geminiAgentsDst) -and (-not $ForceOverwriteAgentsMd)) {
    Write-Host "Existing $geminiAgentsDst preserved (use -ForceOverwriteAgentsMd to relink)." -ForegroundColor Yellow
} else {
    if (Test-Path $geminiAgentsDst) {
        Remove-Item $geminiAgentsDst -Force
    }
    try {
        New-Item -ItemType HardLink -Path $geminiAgentsDst -Target $agentsMdDst | Out-Null
        Write-Host "Linked $geminiAgentsDst -> $agentsMdDst (HardLink)" -ForegroundColor Green
    } catch {
        Copy-Item $agentsMdDst $geminiAgentsDst -Force
        Write-Warning "HardLink olusturulamadi; $geminiAgentsDst kopya olarak kuruldu."
    }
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

# 6. Optional deterministic CLI tools via winget (ast-grep, gitleaks, osv-scanner)
if (-not $SkipToolInstall) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        $wingetPkgs = @(
            @{ Id = "ast-grep.ast-grep"; Name = "ast-grep" },
            @{ Id = "Gitleaks.Gitleaks"; Name = "gitleaks" },
            @{ Id = "Google.OSVScanner"; Name = "osv-scanner" }
        )
        foreach ($pkg in $wingetPkgs) {
            if (-not (Get-Command $pkg.Name -ErrorAction SilentlyContinue)) {
                Write-Host "Installing $($pkg.Name) via winget..."
                try {
                    winget install --id $pkg.Id -e --silent --accept-package-agreements --accept-source-agreements
                } catch {
                    Write-Warning "Could not auto-install $($pkg.Name); install manually if needed."
                }
            }
        }
    } else {
        Write-Warning "winget bulunamadi; opsiyonel CLI araclar (ast-grep, gitleaks, osv-scanner) atlandi."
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
Write-Host "  1. Close and reopen your terminal, then run: v4ctl status"
Write-Host "  2. Audit Second Brain links:                 v4ctl mem-audit"
Write-Host "  3. Register your first project:              v4ctl project-add --id myproj --path C:\path\to\repo"
Write-Host "  4. Optional: configure OpenCode / fastsh MCP in T3 Code (see README.md)."
