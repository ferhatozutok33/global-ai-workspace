param(
    [switch]$Restore,
    [string]$ManifestPath = "C:\Users\Ferhat\.agents\backups\V4_RESTORE_MANIFEST.json"
)
$ErrorActionPreference = "Stop"
$m = Get-Content $ManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json

foreach ($item in $m.restores) {
    if (-not (Test-Path $item.backup)) {
        throw "Missing backup file: $($item.backup)"
    }
    if ($Restore) {
        Copy-Item $item.backup $item.target -Force
        Write-Output "RESTORED: $($item.target)"
    } else {
        Write-Output "DRYRUN RESTORE: $($item.backup) -> $($item.target)"
    }
}

foreach ($sk in $m.remove_added_skills) {
    if (Test-Path $sk) {
        if ($Restore) {
            Remove-Item $sk -Recurse -Force
            Write-Output "REMOVED SKILL: $sk"
        } else {
            Write-Output "DRYRUN REMOVE SKILL: $sk"
        }
    }
}

foreach ($bin in $m.remove_added_binaries) {
    if (Test-Path $bin) {
        if ($Restore) {
            Remove-Item $bin -Force
            Write-Output "REMOVED BIN: $bin"
        } else {
            Write-Output "DRYRUN REMOVE BIN: $bin"
        }
    }
}

if ($Restore) {
    Unregister-ScheduledTask -TaskName $m.scheduled_task_name -Confirm:$false -ErrorAction SilentlyContinue
    $upath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($upath -and $upath.Contains($m.user_path_entry)) {
        $cleaned = ($upath.Split(";") | Where-Object { $_ -and $_ -ne $m.user_path_entry }) -join ";"
        [Environment]::SetEnvironmentVariable("Path", $cleaned, "User")
        Write-Output "REMOVED PATH ENTRY: $($m.user_path_entry)"
    }
} else {
    Write-Output "DRYRUN UNREGISTER TASK: $($m.scheduled_task_name)"
    Write-Output "DRYRUN REMOVE USER PATH: $($m.user_path_entry)"
}
