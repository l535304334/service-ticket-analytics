#Requires -Version 5.1
<#
.SYNOPSIS
  Quiesce writes, stop Metabase, dump ops_dw/ops_report/mb_app and build a recovery package.
.DESCRIPTION
  Wraps src/runtime.py backup. Preconditions: the instance is running and no import batch is in
  status='started' (an active import aborts the backup with a clear error). The backup stops Metabase
  gracefully while MySQL keeps running, sets MySQL read_only, dumps the three databases with
  mysqldump --result-file into <runtime home>/backups/<RunId>/<UTC stamp>/, records row counts, sizes
  and SHA256, captures grants and writes recovery/ (credentials.backup.json + account_rebuild.md)
  and manifest.json. By default Metabase STAYS STOPPED after the backup (instance status=mysql_only,
  metabase_stopped_for_backup=true) so a restore can run while the source Metabase is offline; use
  -RestartMetabase to bring it back immediately. stop.ps1 -RunId still succeeds afterwards.
  Exit code: 0 on success, non-zero on any error (partial backup dir is kept for inspection).
.PARAMETER RunId
  Instance run id to back up, e.g. review01.
.PARAMETER RestartMetabase
  Start Metabase again after the backup (default: leave it stopped and MySQL running).
.PARAMETER Json
  Emit only the JSON result from runtime.py (no summary block is added).
.EXAMPLE
  ./scripts/backup.ps1 -RunId review01
.EXAMPLE
  ./scripts/backup.ps1 -RunId review01 -RestartMetabase
#>
param(
    [Parameter(Mandatory = $true)][string]$RunId,
    [switch]$RestartMetabase,
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$script:RepoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_common.ps1')
Initialize-ServiceOpsConsole

$rtArgs = @('backup', '--run-id', $RunId)
if ($RestartMetabase) { $rtArgs += '--restart-metabase' }
if ($Json) { $rtArgs += '--json' }

Invoke-ServiceOpsRuntime -RuntimeArguments $rtArgs
$res = $script:RuntimeResult
$rc = Get-ServiceOpsExitCode -Result $res

if ($res -and -not $Json) {
    if ($res.ok -eq $true) {
        $dumps = @()
        foreach ($d in @($res.dump_files)) {
            $dumps += [ordered]@{ database = $d.database; bytes = $d.bytes; sha256 = $d.sha256; path = $d.path }
        }
        $rows = [ordered]@{}
        if ($res.row_counts) {
            foreach ($prop in $res.row_counts.PSObject.Properties) {
                $rows[$prop.Name] = [ordered]@{ table_count = $prop.Value.table_count; view_count = $prop.Value.view_count; total_rows = $prop.Value.total_rows }
            }
        }
        $summary = [ordered]@{
            run_id = $res.run_id
            backup_id = $res.backup_id
            backup_dir = $res.backup_dir
            manifest = $res.manifest
            manifest_sha256 = $res.manifest_sha256
            created_at_utc = $res.created_at_utc
            completed_at_utc = $res.completed_at_utc
            total_seconds = $res.total_seconds
            steps_seconds = $res.steps_seconds
            row_counts = $rows
            dumps = $dumps
            grants_file = $res.grants_file
            recovery = $res.recovery
            quiesce = $res.quiesce
            metabase_stopped_for_backup = $res.metabase_stopped_for_backup
            metabase_restarted = $res.metabase_restarted
            evidence = $res.evidence
            warnings = @($res.warnings)
        }
        Write-ServiceOpsSummary -Label 'backup' -Data $summary
        if (-not $res.metabase_restarted) {
            Write-Output ''
            Write-Output ("NOTE: Metabase is STOPPED and MySQL keeps running (instance status=mysql_only, metabase_stopped_for_backup=true). " +
                "Next: ./scripts/restore.ps1 -From " + $RunId + " -To <new-run> (or ./scripts/start.ps1 -RunId " + $RunId + " to bring Metabase back, " +
                "./scripts/stop.ps1 -RunId " + $RunId + " to stop MySQL).")
        } else {
            Write-Output ''
            Write-Output ("NOTE: Metabase was restarted after the backup and is healthy again (metabase_restarted=true).")
        }
    } else {
        Write-Output ("backup FAILED: " + [string]$res.error)
    }
}
exit $rc
