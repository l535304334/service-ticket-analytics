#Requires -Version 5.1
<#
.SYNOPSIS
  Read-only preflight checks for the service-ops-bi runtime (wrapper for src/runtime.py preflight).
.DESCRIPTION
  Checks OS, memory, disk, runtime tools (JDK 25, MySQL 8.4.7, metabase.jar, PyMySQL), loopback ports,
  runtime directories, credentials and repository hygiene. Never starts, stops or modifies a service.
  Evidence is written under <runtime home>/evidence/preflight-*.json|.txt unless -NoEvidence is given.
  Exit code: 0 when no FAIL check exists, 1 otherwise.
.PARAMETER RunId
  Optional run id whose instance ports (instances/<RunId>/instance.json) are also checked.
.PARAMETER DbPort
  Optional extra MySQL port to check.
.PARAMETER WebPort
  Optional extra Metabase port to check.
.PARAMETER Json
  Emit only the JSON result from runtime.py (no human table or summary is added).
.PARAMETER NoEvidence
  Do not write preflight evidence files under <runtime home>/evidence.
.EXAMPLE
  ./scripts/preflight.ps1
.EXAMPLE
  ./scripts/preflight.ps1 -RunId review01 -Json
#>
param(
    [string]$RunId = '',
    [int]$DbPort = 0,
    [int]$WebPort = 0,
    [switch]$Json,
    [switch]$NoEvidence
)

$ErrorActionPreference = 'Stop'
$script:RepoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_common.ps1')
Initialize-ServiceOpsConsole

$rtArgs = @('preflight')
if ($RunId) { $rtArgs += @('--run-id', $RunId) }
if ($DbPort) { $rtArgs += @('--db-port', [string]$DbPort) }
if ($WebPort) { $rtArgs += @('--web-port', [string]$WebPort) }
if ($Json) { $rtArgs += '--json' }
if ($NoEvidence) { $rtArgs += '--no-evidence' }

Invoke-ServiceOpsRuntime -RuntimeArguments $rtArgs
$res = $script:RuntimeResult
$rc = Get-ServiceOpsExitCode -Result $res

if (-not $Json) {
    Write-Output ''
    if ($res -and $res.summary) {
        Write-Output ("===== PREFLIGHT SUMMARY: ok=" + [string]$res.ok + " PASS=" + $res.summary.PASS + " FAIL=" + $res.summary.FAIL + " WARN=" + $res.summary.WARN + " INFO=" + $res.summary.INFO + " =====")
        if ($res.evidence) {
            Write-Output ("evidence json:   " + $res.evidence.json)
            Write-Output ("evidence txt:    " + $res.evidence.text)
            Write-Output ("evidence latest: " + $res.evidence.latest)
        } else {
            Write-Output 'evidence: not written (-NoEvidence)'
        }
        foreach ($c in @($res.checks)) {
            if ($c.status -eq 'FAIL') { Write-Output ("FAIL [" + $c.category + "] " + $c.message) }
        }
        Write-Output 'note: preflight evidence contains local paths and stays under the runtime home; mask paths and usernames before copying it into the repository.'
    } else {
        Write-Output 'WARNING: no preflight JSON result could be parsed from runtime.py output.'
    }
}
exit $rc
