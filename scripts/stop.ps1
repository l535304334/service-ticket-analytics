#Requires -Version 5.1
<#
.SYNOPSIS
  Stop a managed service-ops-bi instance (Metabase first, then MySQL via mysqladmin shutdown).
.DESCRIPTION
  Wraps src/runtime.py stop. Only processes recorded in instances/<RunId>/instance.json are touched and
  their executable path/command line is verified first; system MySQL / Java are never killed.
  Stopping an already stopped instance succeeds idempotently. After a backup the Metabase process is
  already stopped while MySQL keeps running; stop.ps1 then shuts MySQL down normally.
  Exit code: 0 when both services are gone and both ports are released, non-zero otherwise.
.PARAMETER RunId
  Instance run id, e.g. review01.
.PARAMETER Json
  Emit only the JSON result from runtime.py (no summary block is added).
.EXAMPLE
  ./scripts/stop.ps1 -RunId review01
#>
param(
    [Parameter(Mandatory = $true)][string]$RunId,
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$script:RepoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_common.ps1')
Initialize-ServiceOpsConsole

$rtArgs = @('stop', '--run-id', $RunId)
if ($Json) { $rtArgs += '--json' }

Invoke-ServiceOpsRuntime -RuntimeArguments $rtArgs
$res = $script:RuntimeResult
$rc = Get-ServiceOpsExitCode -Result $res

if ($res -and -not $Json) {
    $mb = $null
    if ($res.metabase) {
        $mb = [ordered]@{
            method = $res.metabase.method
            graceful_supported = $res.metabase.graceful_supported
            alive_after = $res.metabase.alive_after
            port_released = $res.metabase.port_released
            already_stopped = $res.metabase.already_stopped
        }
    }
    $my = $null
    if ($res.mysqld) {
        $my = [ordered]@{
            method = $res.mysqld.method
            clean_shutdown = $res.mysqld.clean_shutdown
            alive_after = $res.mysqld.alive_after
            port_released = $res.mysqld.port_released
            already_stopped = $res.mysqld.already_stopped
        }
    }
    $summary = [ordered]@{
        run_id = $res.run_id
        ok = $res.ok
        status = $res.status
        db_port = $res.db_port
        web_port = $res.web_port
        metabase = $mb
        mysqld = $my
        residual_processes = @($res.residual_processes).Count
        ports_listening_after = $res.ports_listening_after
        error = $res.error
        instance_json = $res.instance_json
    }
    Write-ServiceOpsSummary -Label 'stop' -Data $summary
}
exit $rc
