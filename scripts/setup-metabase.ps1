#Requires -Version 5.1
<#
.SYNOPSIS
  First-run / rebuild setup of the Metabase instance through its HTTP API only.
.DESCRIPTION
  Wraps src/setup_metabase.py.  Creates (or updates) the synthetic admin, hardens
  instance settings, creates the '运营验收' collection, adds the MySQL data source
  '服务工单运营分析（ops_report 只读）' (bi_reader on ops_report), creates/updates all
  20 report cards from sql/cards/*.sql, rebuilds the two dashboards, creates the
  '分析维护者' and '只读查看者' groups + synthetic test users and applies the
  least-privilege collection/data permission graphs.  Never writes the app DB directly.
.PARAMETER RunId
  Running instance id (used to resolve db/web ports from instances/<RunId>/instance.json).
.PARAMETER DbPort
  Override the MySQL port (default: instance.json db_port).
.PARAMETER WebPort
  Override the Metabase port (default: instance.json web_port).
.PARAMETER SkipAccess
  Do not create groups/users or touch permission graphs (cards/dashboards only).
.PARAMETER Timeout
  Seconds to wait for /api/health (default 300).
.PARAMETER WriteRepoEvidence
  Also copy the report into <repo>/evidence/M08/setup-metabase.json.  By default the
  report is written only under <runtime home>/logs/setup-metabase-<RunId>.json and the
  repository evidence/ tree is left untouched.
.EXAMPLE
  ./scripts/setup-metabase.ps1 -RunId review01
#>
param(
    [Parameter(Mandatory = $true)][string]$RunId,
    [int]$DbPort = 0,
    [int]$WebPort = 0,
    [switch]$SkipAccess,
    [int]$Timeout = 300,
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
$reportDir = Join-Path $homeDir 'logs'
if (-not (Test-Path -LiteralPath $reportDir)) { New-Item -ItemType Directory -Path $reportDir -Force | Out-Null }
$homeReport = Join-Path $reportDir "setup-metabase-$RunId.json"
$pyArgs = @((Join-Path $repo 'src/setup_metabase.py'), '--run-id', $RunId, '--db-port', [string]$DbPort, '--web-port', [string]$WebPort, '--timeout', [string]$Timeout, '--report', $homeReport)
if ($SkipAccess) { $pyArgs += '--skip-access' }
& python @pyArgs
$rc = $LASTEXITCODE
if ($WriteRepoEvidence -and $rc -eq 0 -and (Test-Path -LiteralPath $homeReport)) {
    $evDir = Join-Path $repo 'evidence/M08'
    if (Test-Path -LiteralPath (Join-Path $repo 'evidence')) {
        if (-not (Test-Path -LiteralPath $evDir)) { New-Item -ItemType Directory -Path $evDir -Force | Out-Null }
        Copy-Item -LiteralPath $homeReport -Destination (Join-Path $evDir 'setup-metabase.json') -Force
    }
}
if (Test-Path -LiteralPath $homeReport) { Write-Output ("report: " + $homeReport + $(if ($WriteRepoEvidence -and $rc -eq 0) { " (repo copy: evidence/M08/setup-metabase.json)" } else { " (repo evidence not written; pass -WriteRepoEvidence to copy)" })) }
exit $rc
