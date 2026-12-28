#Requires -Version 5.1
<#
.SYNOPSIS
  Show live status of one or all service-ops-bi instances (read-only).
.DESCRIPTION
  Wraps src/runtime.py status. For each instance record under <runtime home>/instances it reports the
  recorded vs live state, loopback port listeners, Metabase /api/health, MySQL reachability and object
  counts (ops_dw tables, ops_report views, mb_app tables, published snapshot version, active imports).
  Read-only: no service is started or stopped.
.PARAMETER RunId
  Optional run id; without it every instance under <runtime home>/instances is listed.
.PARAMETER Json
  Emit only the JSON result from runtime.py (no summary block is added).
.EXAMPLE
  ./scripts/status.ps1
.EXAMPLE
  ./scripts/status.ps1 -RunId review01
#>
param(
    [string]$RunId = '',
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$script:RepoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_common.ps1')
Initialize-ServiceOpsConsole

$rtArgs = @('status')
if ($RunId) { $rtArgs += @('--run-id', $RunId) }
if ($Json) { $rtArgs += '--json' }

Invoke-ServiceOpsRuntime -RuntimeArguments $rtArgs
$res = $script:RuntimeResult
$rc = Get-ServiceOpsExitCode -Result $res

if ($res -and -not $Json) {
    $items = @()
    foreach ($i in @($res.instances)) {
        $mysql = $null
        if ($i.mysql) {
            $mysql = [ordered]@{
                reachable = $i.mysql.reachable
                version = $i.mysql.version
                port = $i.mysql.port
                time_zone = $i.mysql.time_zone
                ops_dw_tables = $i.mysql.ops_dw_tables
                ops_report_views = $i.mysql.ops_report_views
                mb_app_tables = $i.mysql.mb_app_tables
                schema_migrations = $i.mysql.schema_migrations
                published = if ($i.mysql.published) { $i.mysql.published.snapshot_version } else { $null }
                active_imports = $i.mysql.active_imports
                import_batches = $i.mysql.import_batches
                error = $i.mysql.error
            }
        }
        $items += [ordered]@{
            run_id = $i.run_id
            role = $i.role
            source_run_id = $i.source_run_id
            recorded_status = $i.recorded_status
            live_state = $i.live_state
            db_port = $i.db_port
            web_port = $i.web_port
            db_port_listening = $i.db_port_listening
            web_port_listening = $i.web_port_listening
            pids = $i.pids
            metabase_ok = if ($i.metabase) { $i.metabase.ok } else { $null }
            metabase_url = $i.metabase_url
            mysql = $mysql
            metabase_stopped_for_backup = $i.metabase_stopped_for_backup
            started_at_utc = $i.started_at_utc
            stopped_at_utc = $i.stopped_at_utc
            last_backup = $i.last_backup
            instance_json = $i.instance_json
        }
    }
    $summary = [ordered]@{
        generated_at_utc = $res.generated_at_utc
        home = $res.home
        instance_count = @($res.instances).Count
        instances = $items
    }
    Write-ServiceOpsSummary -Label 'status' -Data $summary
}
exit $rc
