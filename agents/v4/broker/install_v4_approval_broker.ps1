#requires -RunAsAdministrator
<#
.SYNOPSIS
  Install V4ApprovalBroker as a demand-start Windows Service with SERVICE_SID_TYPE_RESTRICTED.
  DO NOT RUN without explicit user approval (requires UAC elevation).
#>
param(
  [Parameter(Mandatory=$true)][string]$BrokerExeSource,
  [Parameter(Mandatory=$true)][string]$BrokerPubKeyHex,
  [Parameter(Mandatory=$true)][string]$EnrolledUserPubKeyHex
)
$ErrorActionPreference = 'Stop'

$InstallDir = 'C:\Program Files\V4ApprovalBroker'
$DataDir    = 'C:\ProgramData\V4ApprovalBroker'
$ExeDest    = Join-Path $InstallDir 'v4_approval_broker.exe'
$PinFile    = Join-Path $DataDir 'broker_pubkey.pin'
$Enrolled   = Join-Path $DataDir 'enrolled_user_pub.hex'

New-Item -ItemType Directory -Force -Path $InstallDir, $DataDir | Out-Null
Copy-Item -Force -Path $BrokerExeSource -Destination $ExeDest

# Program Files ACL: SYSTEM & Admins Full, Users Read+Execute only.
icacls $InstallDir /inheritance:r /grant:r 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' 'Users:(OI)(CI)RX' | Out-Null

# Create demand-start virtual service account with restricted Service SID.
sc.exe create V4ApprovalBroker binPath= "`"$ExeDest`"" start= demand obj= "NT SERVICE\V4ApprovalBroker" DisplayName= "V4 Trusted Approval Broker" | Out-Null
sc.exe sidtype V4ApprovalBroker restricted | Out-Null
sc.exe privs V4ApprovalBroker SeChangeNotifyPrivilege | Out-Null

# DataDir ACL: SYSTEM & Admins Full, Service SID Modify, Users NO WRITE (protects ledger & enrolled pubkey).
icacls $DataDir /inheritance:r /grant:r 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' 'NT SERVICE\V4ApprovalBroker:(OI)(CI)M' | Out-Null

# Public pin file: Users Read-Only (prevents public-key substitution).
Set-Content -NoNewline -Encoding Ascii -Path $PinFile -Value $BrokerPubKeyHex.Trim()
icacls $PinFile /inheritance:r /grant:r 'SYSTEM:F' 'Administrators:F' 'NT SERVICE\V4ApprovalBroker:R' 'Users:R' | Out-Null

Set-Content -NoNewline -Encoding Ascii -Path $Enrolled -Value $EnrolledUserPubKeyHex.Trim()
icacls $Enrolled /inheritance:r /grant:r 'SYSTEM:F' 'Administrators:F' 'NT SERVICE\V4ApprovalBroker:R' | Out-Null

Write-Host 'V4ApprovalBroker installed (demand-start, restricted Service SID). Verify with: sc.exe qc V4ApprovalBroker; sc.exe qsidtype V4ApprovalBroker'
