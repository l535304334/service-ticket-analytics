#Requires -Version 5.1
<#
.SYNOPSIS
  Import one CSV batch through src/load.py (atomic staging + single snapshot publish).
.DESCRIPTION
  Resolves the instance db_port from <runtime home>/instances/<RunId>/instance.json when -DbPort is
  not given, then runs src/load.py --run-id <RunId> --port <dbPort> [--fixture <label>] [--file ...]
  [--actor ...] [--report <path>]. The JSON report is written under <runtime home>/logs by default
  and is not copied into the repository (it contains a local file path).
  CSV modes:
    * official fixture: -Fixture <name> only -> load.py reads fixtures/<name>/events.csv (or
      fixtures/scenarios/<name>/events.csv).
    * external CSV: -CsvPath <path>, optionally mixed with -Fixture <label>. Any invocation that
      passes -CsvPath is treated as an external CSV: -Fixture is then only a label stored in
      import_batch.fixture_name; the file content is taken from -CsvPath. Without -Fixture the
      label is inferred by load.py from the CSV parent directory name. validate decides whether
      the file is an official fixture by sha256; a non-official file is checked for
      self-consistency only and reported as a warning (never a failure).
  Exit codes are passed through unchanged: 0 = batch processed and recorded (committed, duplicate or
  rejected), 1 = runtime/argument error, 3 = injected interruption (--crash-stage).
  Use -CrashStage started|before_commit for M07-style interruption drills; -HoldSeconds can shorten
  the default 20 s pre-commit hold. After an interruption rerun the same fixture once.
.PARAMETER RunId
  Target instance run id, e.g. review01.
.PARAMETER Fixture
  Official fixture name under fixtures/<name>/events.csv or fixtures/scenarios/<name>/events.csv.
  Required unless -CsvPath is given. Combined with -CsvPath it is kept only as the fixture_name label.
.PARAMETER CsvPath
  Explicit external CSV file path (--file is passed to load.py; load.py does not read the fixture
  file). The file is imported by content; fixture_name stays the -Fixture label or, without
  -Fixture, the CSV parent directory name. -CsvPath may point at an official fixture copy too;
  validate matches official fixtures by sha256 regardless of the label.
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
  Optional JSON report path. Default: <runtime home>/logs/import-<run>-<label>-<UTC stamp>.json.
.PARAMETER NoReport
  Do not pass --report to load.py.
.EXAMPLE
  ./scripts/import.ps1 -RunId review01 -Fixture golden
.EXAMPLE
  ./scripts/import.ps1 -RunId review01 -Fixture late -Actor ops_loader
.EXAMPLE
  ./scripts/import.ps1 -RunId review01 -Fixture late -CrashStage before_commit -HoldSeconds 2
.EXAMPLE
  # external CSV: fixture_name is a label only; validate matches official fixtures by sha256
  ./scripts/import.ps1 -RunId review01 -Fixture late -CsvPath C:/path/to/events-renamed.csv
.EXAMPLE
  # external CSV without a label: fixture_name is inferred from the CSV parent directory name
  ./scripts/import.ps1 -RunId review01 -CsvPath C:/path/to/my-extra/events.csv
#>
param(
    [Parameter(Mandatory = $true)][string]$RunId,
    [string]$Fixture = '',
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

$isExternal = [bool]$CsvPath
if (-not $Fixture -and -not $isExternal) {
    throw 'either -Fixture or -CsvPath is required (pass -Fixture <name>, -CsvPath <file>, or both when labeling an external CSV).'
}
$inst = Get-ServiceOpsInstance -RunId $RunId
if (-not $DbPort) { $DbPort = [int]$inst.db_port }
if ($DbPort -le 0) { throw "could not resolve the MySQL port for run id $RunId; pass -DbPort explicitly." }

$csvSha = ''
$officialCsv = ''
$officialSha = ''
$shaMatchesOfficial = $null
if ($isExternal) {
    if (-not (Test-Path -LiteralPath $CsvPath -PathType Leaf)) { throw "CSV file not found: $CsvPath" }
    $CsvPath = (Resolve-Path -LiteralPath $CsvPath).Path
    $csvSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $CsvPath).Hash.ToLowerInvariant()
    if ($Fixture) {
        $fx1 = Join-Path (Join-Path (Join-Path $script:RepoRoot 'fixtures') $Fixture) 'events.csv'
        $fx2 = Join-Path (Join-Path (Join-Path (Join-Path $script:RepoRoot 'fixtures') 'scenarios') $Fixture) 'events.csv'
        if (Test-Path -LiteralPath $fx1 -PathType Leaf) { $officialCsv = (Resolve-Path -LiteralPath $fx1).Path }
        elseif (Test-Path -LiteralPath $fx2 -PathType Leaf) { $officialCsv = (Resolve-Path -LiteralPath $fx2).Path }
        if ($officialCsv) {
            $officialSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $officialCsv).Hash.ToLowerInvariant()
            $shaMatchesOfficial = ($csvSha -eq $officialSha)
        }
    }
}

$labelForLog = $(if ($Fixture) { $Fixture } else { 'external' })
if (-not $ReportPath) {
    $stamp = New-ServiceOpsStamp
    $logDir = Join-Path $script:RuntimeHome 'logs'
    if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
    $ReportPath = Join-Path $logDir ("import-" + $RunId + "-" + $labelForLog + "-" + $stamp + ".json")
} else {
    if (-not [System.IO.Path]::IsPathRooted($ReportPath)) { $ReportPath = Join-Path (Get-Location).Path $ReportPath }
    $rpParent = Split-Path -Parent $ReportPath
    if ($rpParent -and -not (Test-Path -LiteralPath $rpParent)) { New-Item -ItemType Directory -Path $rpParent -Force | Out-Null }
}

$loadScript = Join-Path $script:RepoRoot 'src/load.py'
if (-not (Test-Path -LiteralPath $loadScript -PathType Leaf)) { throw "src/load.py not found: $loadScript" }

$pyArgs = @('--run-id', $RunId, '--port', [string]$DbPort)
if ($isExternal) {
    if ($Fixture) { $pyArgs += @('--fixture', $Fixture) }
    $pyArgs += @('--file', $CsvPath)
} else {
    $pyArgs += @('--fixture', $Fixture)
}
if ($Actor) { $pyArgs += @('--actor', $Actor) }
if ($CrashStage) { $pyArgs += @('--crash-stage', $CrashStage) }
if ($HoldSeconds -gt 0) { $pyArgs += @('--hold-seconds', [string]$HoldSeconds) }
if (-not $NoReport) { $pyArgs += @('--report', $ReportPath) }

$fixtureDisplay = $(if ($Fixture) { $Fixture } else { '(auto from file)' })
$modeText = $(if ($isExternal) { 'external' } else { 'official' })
Write-Output ("import: run_id=" + $RunId + " fixture=" + $fixtureDisplay + " db_port=" + $DbPort + " crash_stage=" + $(if ($CrashStage) { $CrashStage } else { 'none' }) + " csv_mode=" + $modeText)
if ($isExternal) {
    Write-Output ("external CSV: " + $CsvPath + " (sha256=" + $csvSha + "); source=file, fixture_name is a label only")
}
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
        file_sha256 = $res.file_sha256
        csv_mode = $modeText
        fixture_label_only = $isExternal
        official_fixture_sha256_match = $shaMatchesOfficial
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
    if ($isExternal) {
        if (-not $Fixture) {
            Write-Output ("NOTE: external CSV without -Fixture -> fixture_name inferred from the CSV parent directory ('" + [string]$res.fixture_name + "'). validate matches official fixtures by sha256; otherwise it only checks self-consistency and records a warning (not a failure).")
        } elseif ($shaMatchesOfficial -eq $true) {
            Write-Output ("NOTE: external CSV content is identical to the official fixture '" + $Fixture + "' (sha256 match); validate applies the official expected.json for that fixture by sha256.")
        } elseif ($shaMatchesOfficial -eq $false) {
            Write-Output ("NOTE: external CSV differs from fixtures/" + $Fixture + "/events.csv; fixture_name '" + $Fixture + "' is only a label. validate checks this batch for self-consistency and records a warning ('external CSV reusing fixture name', not a failure).")
        } else {
            Write-Output ("NOTE: external CSV; fixture_name '" + $Fixture + "' is only a label and has no official fixtures/" + $Fixture + "/expected.json. validate checks self-consistency only and records a warning (not a failure).")
        }
    }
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
