#requires -RunAsAdministrator
param(
  [Parameter(Mandatory=$true)][string]$BrokerExeSource,
  [Parameter(Mandatory=$true)][string]$EnrolledUserPubKeyHex,
  [Parameter(Mandatory=$true)][string]$LogPath
)
$ErrorActionPreference = 'Continue'
Start-Transcript -Path $LogPath -Force | Out-Null
try {
  Write-Host '=== 1. WIN32_TPM READ-ONLY CHECK ==='
  $tpm = Get-CimInstance -Namespace 'Root\CIMV2\Security\MicrosoftTpm' -ClassName Win32_Tpm -ErrorAction Stop
  Write-Host "TPM_SPEC=$($tpm.SpecVersion) ACTIVATED=$($tpm.IsActivated_InitialValue) ENABLED=$($tpm.IsEnabled_InitialValue) OWNED=$($tpm.IsOwned_InitialValue) READY=$($tpm.IsReady_InitialValue)"

  $InstallDir = 'C:\Program Files\V4ApprovalBroker'
  $DataDir    = 'C:\ProgramData\V4ApprovalBroker'
  $ExeDest    = Join-Path $InstallDir 'v4_approval_broker.exe'
  $PinFile    = Join-Path $DataDir 'broker_pubkey.pin'
  $Enrolled   = Join-Path $DataDir 'enrolled_user_pub.hex'

  Write-Host '=== 2. STOP/DELETE PREVIOUS IF ANY ==='
  sc.exe stop V4ApprovalBroker 2>&1 | Out-Null
  Start-Sleep -Milliseconds 500
  sc.exe delete V4ApprovalBroker 2>&1 | Out-Null

  Write-Host '=== 3. INSTALL BINARY & DIRECTORIES ==='
  New-Item -ItemType Directory -Force -Path $InstallDir, $DataDir | Out-Null
  Copy-Item -Force -Path $BrokerExeSource -Destination $ExeDest
  icacls $InstallDir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX'
  Write-Host "EXE_SHA256=$((Get-FileHash $ExeDest -Algorithm SHA256).Hash)"

  Write-Host '=== 4. CREATE SERVICE (DEMAND-START, RESTRICTED SERVICE SID, MIN PRIV) ==='
  sc.exe create V4ApprovalBroker binPath= "`"$ExeDest`"" start= demand obj= "NT SERVICE\V4ApprovalBroker" DisplayName= "V4 Trusted Approval Broker"
  sc.exe sidtype V4ApprovalBroker restricted
  sc.exe privs V4ApprovalBroker SeChangeNotifyPrivilege
  sc.exe showsid V4ApprovalBroker

  Write-Host '=== 5. INITIALIZE NON-EXPORTABLE TPM BROKER KEY ==='
  & $ExeDest --init-tpm-key $PinFile
  $krc = $LASTEXITCODE
  Write-Host "INIT_TPM_KEY_EXIT=$krc"
  if ($krc -ne 0) { throw "TPM key init failed with exit $krc" }

  Write-Host '=== 6. WRITE ENROLLED USER PUBKEY & APPLY PROTECTED ACLS ==='
  Set-Content -NoNewline -Encoding Ascii -Path $Enrolled -Value $EnrolledUserPubKeyHex.Trim()
  icacls $DataDir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' 'NT SERVICE\V4ApprovalBroker:(OI)(CI)M'
  icacls $PinFile /inheritance:r /grant:r '*S-1-5-18:F' '*S-1-5-32-544:F' 'NT SERVICE\V4ApprovalBroker:R' '*S-1-5-32-545:R'
  icacls $Enrolled /inheritance:r /grant:r '*S-1-5-18:F' '*S-1-5-32-544:F' 'NT SERVICE\V4ApprovalBroker:R'

  Write-Host '=== 7. START SERVICE & VERIFY ==='
  sc.exe start V4ApprovalBroker
  Start-Sleep -Seconds 1
  sc.exe query V4ApprovalBroker
  sc.exe qc V4ApprovalBroker
  sc.exe qsidtype V4ApprovalBroker
  sc.exe qprivs V4ApprovalBroker
  icacls $InstallDir
  icacls $DataDir
  icacls $PinFile
  icacls $Enrolled
  Write-Host 'SETUP_RESULT=OK'
} catch {
  Write-Host "SETUP_RESULT=FAIL ERROR=$($_.Exception.Message)"
} finally {
  Stop-Transcript | Out-Null
}
