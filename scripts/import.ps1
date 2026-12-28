#Requires -Version 5.1
<#
.SYNOPSIS
  Import one CSV batch through src/load.py (atomic staging + single snapshot publish).
.DESCRIPTION
  Resolves the instance db_port from <runtime home>/instances/<RunId>/instance.json when -DbPort is
  not given, then runs src/load.py --run-id <RunId> --fixture <Fixture> --port <dbPort> [--file ...]
  [--actor ...] [--report <path>]. The JSON report is written under <runtime home>/logs by default
  and is not copied into the repository (it contains a local file path).
  Exit codes are passed through unchanged: 0 = batch processed and recorded (committed, duplicate or
  rejected), 1 = runtime/argument error, 3 = injected interruption (--crash-stage).
  Use -CrashStage started|before_commit for M07-style interruption drills; -HoldSeconds can shorten
  the default 20 s pre-commit hold. After an interruption rerun the same fixture once.
.PARAMETER RunId
  Target instance run id, e.g. review01.
.PARAMETER Fixture
  Fixture name under fixtures/<name>/events.csv, e.g. golden, late.
.PARAMETER CsvPath
  Optional explicit CSV file (overrides the fixture lookup; --file is passed to load.py).
.PARAMETER Actor
  Optional actor recorded in import_batch / snapshot_log.
.PARAMETER DbPort
  Optional MySQL port; defaults to the instance record of -RunId.
.PARAMETER CrashStage
  Optional fault injection: 'started' (after staging, before work) or 'before_commit' (after candidate
  snapshot, before the publish transaction). Process exits 3 and nothing is published.
.PARAMETER HoldSeconds
  Optional hold before the pre-commit interruption point (load.py default 20).
.PARAMETER ReportPath
  Optional JSON report path. Default: <runtime home>/logs/import-<run>-<fixture>-<UTC stamp>.json.
.PARAMETER NoReport
  Do not pass --report to load.py.
.EXAMPLE
  ./scripts/import.ps1 -RunId review01 -Fixture golden
.EXAMPLE
  ./scripts/import.ps1 -RunId review01 -Fixture late -Actor ops_loader
.EXAMPLE
  ./scripts/import.ps1 -RunId review01 -Fixture late -CrashStage before_commit -HoldSeconds 2
#>
param(
    [Parameter(Mandatory = $true)][string]$RunId,
    [Parameter(Mandatory = $true)][string]$Fixture,
    [string]$CsvPath = '',
    [string]$Actor = '',
    [int]$DbPort = 0,
    [ValidateSet('', 'started', 'before_commit')][string]$CrashStage = '',
    [double]$HoldSeconds = 0,
    [string]$ReportPath = '',
    [switch]$NoReport
)

$ErrorActionPreference = 'Stop'
$script:RepoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_common.ps1')
Initialize-ServiceOpsConsole

$inst = Get-ServiceOpsInstance -RunId $RunId
if (-not $DbPort) { $DbPort = [int]$inst.db_port }
if ($DbPort -le 0) { throw "could not resolve the MySQL port for run id $RunId; pass -DbPort explicitly." }

if ($CsvPath) {
    if (-not (Test-Path -LiteralPath $CsvPath -PathType Leaf)) { throw "CSV file not found: $CsvPath" }
    $CsvPath = (Resolve-Path -LiteralPath $CsvPath).Path
}

if (-not $ReportPath) {
    $stamp = New-ServiceOpsStamp
    $logDir = Join-Path $script:RuntimeHome 'logs'
    if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
    $ReportPath = Join-Path $logDir ("import-" + $RunId + "-" + $Fixture + "-" + $stamp + ".json")
} else {
    if (-not [System.IO.Path]::IsPathRooted($ReportPath)) { $ReportPath = Join-Path (Get-Location).Path $ReportPath }
    $rpParent = Split-Path -Parent $ReportPath
    if ($rpParent -and -not (Test-Path -LiteralPath $rpParent)) { New-Item -ItemType Directory -Path $rpParent -Force | Out-Null }
}

$loadScript = Join-Path $script:RepoRoot 'src/load.py'
if (-not (Test-Path -LiteralPath $loadScript -PathType Leaf)) { throw "src/load.py not found: $loadScript" }

$pyArgs = @('--run-id', $RunId, '--fixture', $Fixture, '--port', [string]$DbPort)
if ($CsvPath) { $pyArgs += @('--file', $CsvPath) }
if ($Actor) { $pyArgs += @('--actor', $Actor) }
if ($CrashStage) { $pyArgs += @('--crash-stage', $CrashStage) }
if ($HoldSeconds -gt 0) { $pyArgs += @('--hold-seconds', [string]$HoldSeconds) }
if (-not $NoReport) { $pyArgs += @('--report', $ReportPath) }

Write-Output ("import: run_id=" + $RunId + " fixture=" + $Fixture + " db_port=" + $DbPort + " crash_stage=" + $(if ($CrashStage) { $CrashStage } else { 'none' }))
Invoke-ServiceOpsPython -Script $loadScript -Arguments $pyArgs
$rc = $script:NativeExitCode
$res = Get-ServiceOpsJsonFromOutput -Text $script:NativeStdout
$reportLoaded = $false
if (-not $res -and -not $NoReport -and (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
    try {
        $res = Get-Content -LiteralPath $ReportPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $reportLoaded = $true
    } catch {
        $res = $null
    }
}
if ($null -eq $rc) { $rc = 1 }

if ($res) {
    $summary = [ordered]@{
        run_id = $res.run_id
        fixture = $res.fixture_name
        file = $res.file_name
        actor = $res.actor
        db_port = $res.db_port
        outcome = $res.outcome
        status = $res.status
        batch_id = $res.batch_id
        published = $res.published
        before_version = $res.before_version
        after_version = $res.after_version
        candidate_version = $res.candidate_version
        input_rows = $res.input_rows
        new_rows = $res.new_rows
        duplicate_rows = $res.duplicate_rows
        rejected_rows = $res.rejected_rows
        blocked_rows = $res.blocked_rows
        error_code = $res.error_code
        error_message = $res.error_message
        interrupt_stage = $(if ($res.interrupted_stage) { $res.interrupted_stage } else { $res.crash_stage })
        reject_rows_count = @($res.reject_rows).Count
        elapsed_ms = $res.elapsed_ms
        report = $(if ($NoReport) { $null } else { $ReportPath })
        report_read_from_file = $reportLoaded
    }
    Write-ServiceOpsSummary -Label 'import' -Data $summary
    if ($res.outcome -eq 'rejected') {
        $firstErr = ''
        if (@($res.reject_rows).Count -gt 0) {
            $firstErr = " first_error=" + [string]@($res.reject_rows)[0].error_code
        }
        Write-Output ("NOTE: batch rejected -> no snapshot published; error_code=" + [string]$res.error_code + " error_message=" + [string]$res.error_message + $firstErr + "; full reject rows are in the report/stdout JSON above.")
    } elseif ($res.outcome -eq 'duplicate') {
        Write-Output ("NOTE: duplicate batch -> no new snapshot version; published pointer stays at v" + [string]$res.before_version + ".")
    } elseif ($res.outcome -eq 'interrupted') {
        Write-Output ("NOTE: injected interruption at stage '" + [string]$res.interrupted_stage + "' (exit code " + $rc + "); nothing was published; rerun the same fixture to publish exactly once.")
    }
} else {
    $tail = ''
    if (-not $NoReport) { $tail = " report file: " + $ReportPath }
    Write-Output ("WARNING: no JSON report could be parsed from load.py output (exit code " + $rc + ")." + $tail)
}
exit $rc
