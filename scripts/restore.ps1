#Requires -Version 5.1
<#
.SYNOPSIS
  Restore a backup package into a brand-new instance on new loopback ports.
.DESCRIPTION
  Wraps src/runtime.py restore. Reads ONLY the backup package under <runtime home>/backups/<From>/
  (latest by default, or -BackupDir), never the source instance datadir/MySQL, and does not require
  the source instance to be online. It bootstraps a fresh MySQL datadir, replays accounts/grants,
  imports ops_dw, ops_report and mb_app, compares tables/views/definers/row counts/grants with the
  manifest, starts Metabase with the SAME encryption key, waits for /api/health, then (when
  <runtime home>/secrets/metabase_admin.json exists) logs in as Metabase admin, rebinds the
  ops_report data source to 127.0.0.1:<DbPort>, rescans the schema and re-verifies role/cards/
  dashboards/M02/M04 numbers. Without admin credentials the API rebind/verification is skipped and
  flagged as skipped_no_admin (DB import + row comparison + Metabase startup still complete).
  Reports: <runtime home>/evidence/restore-<To>.json (full) and evidence/restore-<To>.json in the
  repository (secrets removed, local absolute paths masked) ONLY when -WriteRepoEvidence is given;
  by default the repository evidence/ tree is left untouched.
  Exit code: 0 on success, non-zero on failure (partial instance dir kept for inspection).
.PARAMETER From
  Source run id whose backup package under backups/<From>/ is restored.
.PARAMETER To
  New target run id; its instance dir must not exist yet (or be empty). Default ports 13327 / 13001.
.PARAMETER DbPort
  Target MySQL port (default: config/settings.json restore_db_port = 13327).
.PARAMETER WebPort
  Target Metabase port (default: config/settings.json restore_web_port = 13001).
.PARAMETER BackupDir
  Optional explicit backup directory (default: latest package under backups/<From>/).
.PARAMETER VerifyExpect
  Optional expected business state for Metabase verification: any fixture name whose
  expected.json exists (e.g. golden, late, big). Also validated against the restored DB.
.PARAMETER SkipMetabaseRebind
  Skip the Metabase admin API rebind/verification (DB restore + startup only).
.PARAMETER WriteRepoEvidence
  Also write the masked report copy into <repo>/evidence/restore-<To>.json (default: only
  <runtime home>/evidence/restore-<To>.json is written; repo evidence stays untouched).
.PARAMETER Json
  Emit only the JSON result from runtime.py (no summary block is added).
.EXAMPLE
  ./scripts/restore.ps1 -From review01 -To restore01 -DbPort 13327 -WebPort 13001
.EXAMPLE
  ./scripts/restore.ps1 -From review01 -To restore01 -VerifyExpect late
#>
param(
    [Parameter(Mandatory = $true)][string]$From,
    [Parameter(Mandatory = $true)][string]$To,
    [int]$DbPort = 0,
    [int]$WebPort = 0,
    [string]$BackupDir = '',
    [string]$VerifyExpect = '',
    [switch]$SkipMetabaseRebind,
    [switch]$WriteRepoEvidence,
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$script:RepoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_common.ps1')
Initialize-ServiceOpsConsole

if (-not $DbPort -or -not $WebPort) {
    $settings = Get-ServiceOpsSettings
    if (-not $DbPort) {
        $DbPort = if ($settings -and $settings.restore_db_port) { [int]$settings.restore_db_port } else { 13327 }
    }
    if (-not $WebPort) {
        $WebPort = if ($settings -and $settings.restore_web_port) { [int]$settings.restore_web_port } else { 13001 }
    }
}

$rtArgs = @('restore', '--from', $From, '--to', $To, '--db-port', [string]$DbPort, '--web-port', [string]$WebPort)
if ($BackupDir) { $rtArgs += @('--backup-dir', $BackupDir) }
if ($SkipMetabaseRebind) { $rtArgs += '--skip-metabase-rebind' }
if ($WriteRepoEvidence) { $rtArgs += '--write-repo-evidence' }
if ($VerifyExpect) { $rtArgs += @('--verify-expect', $VerifyExpect) }
if ($Json) { $rtArgs += '--json' }

Invoke-ServiceOpsRuntime -RuntimeArguments $rtArgs
$res = $script:RuntimeResult
$rc = Get-ServiceOpsExitCode -Result $res

if ($res -and -not $Json) {
    if ($res.ok -eq $true) {
        $verify = $res.metabase_verify_summary
        $verifySummary = $null
        if ($verify) {
            $verifySummary = [ordered]@{
                ok = $verify.ok
                mode = $verify.mode
                total = $verify.total
                passed = $verify.passed
                failed = $verify.failed
                anchors = $verify.anchors
                report_path = $verify.report_path
            }
        }
        $rebindStatus = $null
        if ($res.metabase_admin_rebind) { $rebindStatus = $res.metabase_admin_rebind.status }
        $summary = [ordered]@{
            ok = $res.ok
            from = $res.from_run_id
            to = $res.to_run_id
            status = $res.status
            backup_id = $res.backup_id
            restore_seconds = $res.restore_seconds
            steps_seconds = $res.steps_seconds
            db_port = $res.db_port
            web_port = $res.web_port
            host = '127.0.0.1'
            metabase_url = $res.metabase_url
            row_totals = $res.row_totals
            table_counts = $res.table_counts
            view_counts = $res.view_counts
            metabase_admin_rebind = $res.metabase_admin_rebind
            metabase_verify = $res.metabase_verify
            admin_role = $res.metabase_admin_role
            cards = $res.cards
            dashboards = $res.dashboards
            datasource_port_after_rebind = $res.datasource_port_after_rebind
            verify = $verifySummary
            source_instance_db_read = $res.source_instance_db_read
            report = $res.report
            report_copy = $res.report_copy
            repo_evidence_requested = $res.repo_evidence_requested
            repo_evidence_written = $res.repo_evidence_written
            warnings = @($res.warnings)
        }
        Write-ServiceOpsSummary -Label 'restore' -Data $summary
        if ($rebindStatus -eq 'skipped_no_admin') {
            Write-Output ''
            Write-Output 'NOTE: Metabase admin API rebind/verification was SKIPPED (skipped_no_admin: secrets/metabase_admin.json is missing). DB import, row/view comparisons and Metabase startup succeeded. Run ./scripts/setup-metabase.ps1 -RunId <To> -DbPort <DbPort> -WebPort <WebPort> or rerun restore after setup so the datasource is rebound and M02/M04 are re-verified.'
        }
        if (-not $WriteRepoEvidence) {
            Write-Output ''
            Write-Output ("NOTE: repo evidence copy NOT written (default). Full report: " + [string]$res.report + "; pass -WriteRepoEvidence to also write <repo>/evidence/restore-" + $To + ".json")
        } elseif ($res.repo_evidence_written -ne $true) {
            Write-Output ''
            Write-Output ("NOTE: -WriteRepoEvidence was set but the repo copy was not written (see warnings). Full report: " + [string]$res.report)
        }
    } else {
        Write-Output ("restore FAILED: " + [string]$res.error)
    }
}
exit $rc
