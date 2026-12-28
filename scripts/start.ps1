#Requires -Version 5.1
<#
.SYNOPSIS
  Start (or restart) a managed service-ops-bi instance: runtime MySQL 8.4.7 + Metabase on loopback only.
.DESCRIPTION
  Wraps src/runtime.py start. First start creates instances/<RunId>/ under the runtime home, bootstraps
  MySQL accounts/databases (via src/db.py), applies migrations/views (via src/migrate.py) and waits for
  GET /api/health. Starting an existing, stopped run id reuses its datadir (idempotent); starting a
  running run id fails. Ports are bound to 127.0.0.1 only and must be free (default 13326 / 13000).
  -Fresh deletes and rebuilds instances/<RunId>; it requires -ConfirmName with the exact run id.
  Exit code: 0 on success, non-zero when the instance cannot be started healthy.
.PARAMETER RunId
  Instance run id, e.g. review01. Lower-case letters, digits and dashes.
.PARAMETER DbPort
  MySQL port (default from config/settings.json: 13326).
.PARAMETER WebPort
  Metabase port (default from config/settings.json: 13000).
.PARAMETER Fresh
  Delete and rebuild instances/<RunId> from scratch (requires -ConfirmName <RunId>).
.PARAMETER ConfirmName
  Must equal -RunId; confirms the destructive -Fresh rebuild.
.PARAMETER Json
  Emit only the JSON result from runtime.py (no summary block is added).
.EXAMPLE
  ./scripts/start.ps1 -RunId review01
.EXAMPLE
  ./scripts/start.ps1 -RunId dev02 -DbPort 13329 -WebPort 13003
#>
param(
    [Parameter(Mandatory = $true)][string]$RunId,
    [int]$DbPort = 0,
    [int]$WebPort = 0,
    [switch]$Fresh,
    [string]$ConfirmName = '',
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$script:RepoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_common.ps1')
Initialize-ServiceOpsConsole

if ($Fresh -and ($ConfirmName -ne $RunId)) {
    throw "-Fresh deletes and rebuilds instances/$RunId. Re-run with -ConfirmName $RunId (the exact run id) to confirm."
}

$rtArgs = @('start', '--run-id', $RunId)
if ($DbPort) { $rtArgs += @('--db-port', [string]$DbPort) }
if ($WebPort) { $rtArgs += @('--web-port', [string]$WebPort) }
if ($Fresh) { $rtArgs += @('--fresh', '--confirm-name', $ConfirmName) }
if ($Json) { $rtArgs += '--json' }

Invoke-ServiceOpsRuntime -RuntimeArguments $rtArgs
$res = $script:RuntimeResult
$rc = Get-ServiceOpsExitCode -Result $res

if ($res -and -not $Json) {
    if ($res.ok -ne $true) {
        Write-Output ("start FAILED: " + [string]$res.error)
        exit $rc
    }
    $summary = [ordered]@{
        run_id = $res.run_id
        status = $res.status
        reused_existing = $res.reused_existing
        instance_uuid = $res.instance_uuid
        mysql_server_uuid = $res.mysql_server_uuid
        host = '127.0.0.1'
        db_port = $res.db_port
        web_port = $res.web_port
        pids = $res.pids
        versions = $res.versions
        metabase_url = $res.metabase_url
        metabase_health = $res.metabase_health
        migrations = $res.migrations
        timings = $res.timings
        instance_json = $res.instance_json
    }
    Write-ServiceOpsSummary -Label 'start' -Data $summary
}
exit $rc
