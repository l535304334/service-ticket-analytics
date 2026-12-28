#Requires -Version 5.1
<#
.SYNOPSIS
  Verify the least-privilege matrix for both layers: MySQL accounts/definers/views
  and the Metabase roles (admin / 分析维护者 / 只读查看者 + All Users union).
.DESCRIPTION
  Runs, in order:
    1. src/verify_permissions.py  - positive/negative SQL probes for every runtime
       account, SHOW GRANTS transcript, view DEFINER checks (MySQL layer);
    2. src/verify_metabase.py --access-only - real HTTP logins as the synthetic
       viewer and maintainer accounts to prove what each role can and cannot do
       in Metabase (collection/data permissions, All Users union, denied edits,
       denied ad-hoc SQL, denied admin/connection/group changes, denied base tables).
  Exits 0 only when both layers pass.  Reports are written under <home>/logs/ only
  by default; pass -WriteRepoEvidence to also copy them into <repo>/evidence/M08 and
  <repo>/evidence/permissions/ (they contain no passwords, only account names, SQL
  text, HTTP status codes and error codes).
.PARAMETER RunId
  Running instance id (resolves db/web ports from instances/<RunId>/instance.json).
.PARAMETER DbPort
  Override the MySQL port.
.PARAMETER WebPort
  Override the Metabase port.
.PARAMETER WriteRepoEvidence
  Also copy the two reports into <repo>/evidence/M08/ and <repo>/evidence/permissions/.
  Default is false: only <runtime home>/logs/ is written and repo evidence stays untouched.
.EXAMPLE
  ./scripts/verify-permissions.ps1 -RunId review01
#>
param(
    [Parameter(Mandatory = $true)][string]$RunId,
    [int]$DbPort = 0,
    [int]$WebPort = 0,
    [switch]$WriteRepoEvidence
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$homeDir = if ($env:SERVICE_OPS_HOME) { $env:SERVICE_OPS_HOME } else { Join-Path $env:LOCALAPPDATA 'ServiceOpsBI' }
$instPath = Join-Path $homeDir "instances/$RunId/instance.json"
if (-not (Test-Path -LiteralPath $instPath)) { throw "instance not found: $instPath (start the instance first)" }
$inst = Get-Content -LiteralPath $instPath -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $DbPort) { $DbPort = [int]$inst.db_port }
if (-not $WebPort) { $WebPort = [int]$inst.web_port }
$logDir = Join-Path $homeDir 'logs'
if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
$sqlReport = Join-Path $logDir "verify-permissions-$RunId.json"
$mbReport = Join-Path $logDir "verify-metabase-access-$RunId.json"
$rcSql = 1; $rcMb = 1
& python -m src.verify_permissions --run-id $RunId --port $DbPort --report $sqlReport
$rcSql = $LASTEXITCODE
if ($rcSql -eq 0) {
    & python (Join-Path $repo 'src/verify_metabase.py') --run-id $RunId --db-port $DbPort --web-port $WebPort --access-only --report $mbReport
    $rcMb = $LASTEXITCODE
} else {
    Write-Output 'MySQL permission matrix failed; skipping Metabase access probes.'
}
$copied = @()
if ($WriteRepoEvidence) {
    foreach ($pair in @(@($sqlReport, 'verify-permissions.json'), @($mbReport, 'verify-metabase-access.json'))) {
        if (Test-Path -LiteralPath $pair[0]) {
            foreach ($sub in @('evidence/M08', 'evidence/permissions')) {
                $dir = Join-Path $repo $sub
                if (Test-Path -LiteralPath (Join-Path $repo 'evidence')) {
                    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
                    Copy-Item -LiteralPath $pair[0] -Destination (Join-Path $dir $pair[1]) -Force
                    $copied += (Join-Path $dir $pair[1])
                }
            }
        }
    }
}
$summary = [ordered]@{ run_id = $RunId; db_port = $DbPort; web_port = $WebPort; mysql_matrix_rc = $rcSql; metabase_access_rc = $rcMb; passed = (($rcSql -eq 0) -and ($rcMb -eq 0)); repo_evidence_written = [bool]$WriteRepoEvidence; copied = $copied }
$summary | ConvertTo-Json -Depth 4
if ($WriteRepoEvidence -and $copied.Count -eq 0) { Write-Output ("NOTE: -WriteRepoEvidence was set but nothing was copied (report missing or repo/evidence missing). Reports stay under " + $logDir) }
elseif (-not $WriteRepoEvidence) { Write-Output ("NOTE: repo evidence not written (default). Reports under " + $logDir + "; pass -WriteRepoEvidence to also copy into repo evidence/M08 and evidence/permissions.") }
if ($summary.passed) { exit 0 } else { exit 1 }
