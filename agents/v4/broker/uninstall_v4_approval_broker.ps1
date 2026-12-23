#requires -RunAsAdministrator
<#
.SYNOPSIS
  Cleanly stop and remove V4ApprovalBroker Windows Service and its ACL-protected directories.
#>
$ErrorActionPreference = 'Continue'
sc.exe stop V4ApprovalBroker | Out-Null
Start-Sleep -Seconds 1
sc.exe delete V4ApprovalBroker | Out-Null
Write-Host 'Service removed. Remove C:\Program Files\V4ApprovalBroker and C:\ProgramData\V4ApprovalBroker manually if no longer needed.'
