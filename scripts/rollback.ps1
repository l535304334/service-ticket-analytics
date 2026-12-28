#Requires -Version 5.1
<#
.SYNOPSIS
  Roll the published snapshot back to an earlier version (wraps src/runtime.py rollback -> src/snapshot.py rollback).
.DESCRIPTION
  Moves ops_dw.published_snapshot to -ToVersion and appends a snapshot_log audit row with actor and
  reason; data, snapshots and old versions stay intact. The MySQL port is read from the instance
  record of -RunId when -DbPort is omitted. Reads are re-pointed only at the published pointer, so
  Metabase dashboards show the older version immediately. A JSON report is written under
  <runtime home>/logs by default.
  Exit code: 0 on success, non-zero on failure (e.g. unknown version, already published target).
.PARAMETER RunId
  Instance run id, e.g. review01.
.PARAMETER ToVersion
  Snapshot version to publish again, e.g. 1.
.PARAMETER Actor
  Actor recorded in snapshot_log (default ops_loader).
.PARAMETER Reason
  Optional free-text reason recorded in snapshot_log (truncated to 500 chars by snapshot.py).
.PARAMETER DbPort
  Optional MySQL port; defaults to the instance record of -RunId.
.PARAMETER ReportPath
  Optional JSON report path. Default: <runtime home>/logs/rollback-<run>-to-v<N>-<UTC stamp>.json.
.PARAMETER Json
  Emit only the JSON result from runtime.py (no summary block is added).
.EXAMPLE
  ./scripts/rollback.ps1 -RunId review01 -ToVersion 1 -Actor ops_loader -Reason "late data correction"
#>
param(
    [Parameter(Mandatory = $true)][string]$RunId,
    [Parameter(Mandatory = $true)][int]$ToVersion,
    [string]$Actor = 'ops_loader',
    [string]$Reason = '',
    [int]$DbPort = 0,
    [string]$ReportPath = '',
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$script:RepoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_common.ps1')
Initialize-ServiceOpsConsole

if (-not $ReportPath) {
    $stamp = New-ServiceOpsStamp
    $logDir = Join-Path $script:RuntimeHome 'logs'
    if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
    $ReportPath = Join-Path $logDir ("rollback-" + $RunId + "-to-v" + [string]$ToVersion + "-" + $stamp + ".json")
} else {
    if (-not [System.IO.Path]::IsPathRooted($ReportPath)) { $ReportPath = Join-Path (Get-Location).Path $ReportPath }
    $rpParent = Split-Path -Parent $ReportPath
    if ($rpParent -and -not (Test-Path -LiteralPath $rpParent)) { New-Item -ItemType Directory -Path $rpParent -Force | Out-Null }
}

$rtArgs = @('rollback', '--run-id', $RunId, '--to-version', [string]$ToVersion, '--actor', $Actor, '--report', $ReportPath)
if ($Reason) { $rtArgs += @('--reason', $Reason) }
if ($DbPort) { $rtArgs += @('--db-port', [string]$DbPort) }
if ($Json) { $rtArgs += '--json' }

Invoke-ServiceOpsRuntime -RuntimeArguments $rtArgs
$res = $script:RuntimeResult
$rc = Get-ServiceOpsExitCode -Result $res

if ($res -and -not $Json) {
    if ($res.ok -eq $true) {
        $snap = $res.snapshot
        $fromVersion = $null
        $rolledBackAt = $null
        if ($snap -and ($snap.PSObject.Properties.Name -contains 'from_version')) { $fromVersion = $snap.from_version }
        if ($snap -and ($snap.PSObject.Properties.Name -contains 'rolled_back_at_utc')) { $rolledBackAt = $snap.rolled_back_at_utc }
        $summary = [ordered]@{
            run_id = $res.run_id
            db_port = $res.db_port
            from_version = $fromVersion
            to_version = $res.to_version
            actor = $res.actor
            reason = $res.reason
            rolled_back_at_utc = $rolledBackAt
            report = $res.report
            instance_json = $res.instance_json
        }
        Write-ServiceOpsSummary -Label 'rollback' -Data $summary
        Write-Output ("NOTE: ops_dw.published_snapshot now points to v" + [string]$res.to_version + " (was v" + [string]$fromVersion + "); snapshot_log has the audit row; data and old versions are unchanged.")
    } else {
        Write-Output ("rollback FAILED: " + [string]$res.error)
    }
}
exit $rc
