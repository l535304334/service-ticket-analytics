# Shared helpers for the service-ops-bi lifecycle wrappers (scripts/*.ps1).
# Dot-source from a wrapper after setting $script:RepoRoot = Split-Path -Parent $PSScriptRoot.
# Compatible with Windows PowerShell 5.1 and PowerShell 7+.
# This file holds no credentials and never reads secrets.

if (-not $script:RepoRoot) { $script:RepoRoot = Split-Path -Parent $PSScriptRoot }
if (-not $script:RuntimeHome) {
    $script:RuntimeHome = if ($env:SERVICE_OPS_HOME) { $env:SERVICE_OPS_HOME } else { Join-Path $env:LOCALAPPDATA 'ServiceOpsBI' }
}
$script:ServiceOpsPython = $null
$script:NativeExitCode = $null
$script:NativeStdout = ''
$script:NativeLines = @()
$script:RuntimeResult = $null

function Initialize-ServiceOpsConsole {
    try {
        $utf8 = New-Object System.Text.UTF8Encoding($false)
        [Console]::OutputEncoding = $utf8
        $OutputEncoding = $utf8
    } catch { }
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
}

function Resolve-ServiceOpsPython {
    if ($script:ServiceOpsPython) { return $script:ServiceOpsPython }
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($env:SERVICE_OPS_PYTHON) { $candidates.Add($env:SERVICE_OPS_PYTHON) }
    foreach ($name in @('python.exe', 'python')) {
        $cmd = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd -and $cmd.Source) { $candidates.Add($cmd.Source) }
    }
    $candidates.Add((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'))
    $tried = New-Object System.Collections.Generic.List[string]
    $seen = @{}
    foreach ($cand in $candidates) {
        if (-not $cand) { continue }
        $key = ([string]$cand).ToLowerInvariant()
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        $tried.Add([string]$cand)
        if (-not (Test-Path -LiteralPath $cand -PathType Leaf)) { continue }
        $old = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        $ver = $null
        $vrc = 1
        try {
            $ver = & $cand -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
            $vrc = $LASTEXITCODE
        } catch {
            $ver = $null
            $vrc = 1
        } finally {
            $ErrorActionPreference = $old
        }
        if ($vrc -eq 0 -and (($ver | Out-String).Trim() -eq '3.13')) {
            $script:ServiceOpsPython = [string]$cand
            return $script:ServiceOpsPython
        }
    }
    throw ("Python 3.13 not found. Tried: " + ($tried -join '; ') + ". Set the SERVICE_OPS_PYTHON environment variable to a Python 3.13 python.exe.")
}

function Get-ServiceOpsPython { return (Resolve-ServiceOpsPython) }

function Get-ServiceOpsJsonFromOutput {
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Text)
    if (-not $Text) { return $null }
    $marker = '===== RESULT (JSON) ====='
    $idx = $Text.LastIndexOf($marker)
    if ($idx -ge 0) {
        $sub = $Text.Substring($idx + $marker.Length).Trim()
        try { return ($sub | ConvertFrom-Json) } catch { }
    }
    $start = $Text.IndexOf('{')
    if ($start -lt 0) { return $null }
    $depth = 0
    $inStr = $false
    $esc = $false
    $end = -1
    for ($i = $start; $i -lt $Text.Length; $i++) {
        $ch = $Text[$i]
        if ($inStr) {
            if ($esc) { $esc = $false }
            elseif ($ch -eq '\') { $esc = $true }
            elseif ($ch -eq '"') { $inStr = $false }
            continue
        }
        if ($ch -eq '"') { $inStr = $true }
        elseif ($ch -eq '{') { $depth++ }
        elseif ($ch -eq '}') {
            $depth--
            if ($depth -eq 0) { $end = $i; break }
        }
    }
    if ($end -lt 0) { return $null }
    $sub = $Text.Substring($start, $end - $start + 1)
    try { return ($sub | ConvertFrom-Json) } catch { return $null }
}

# Run a Python script, stream its stdout (and stderr) to the caller, and keep the
# stdout lines + exit code in script scope. Streaming is line-by-line, so long
# operations (start, backup, restore) show progress as it happens.
function Invoke-ServiceOpsPython {
    param(
        [Parameter(Mandatory = $true)][string]$Script,
        [string[]]$Arguments = @(),
        [string]$Python = ''
    )
    if (-not $Python) { $Python = Resolve-ServiceOpsPython }
    if (-not (Test-Path -LiteralPath $Script -PathType Leaf)) { throw "python script not found: $Script" }
    $pyArgs = @('-X', 'utf8', '-u', $Script) + @($Arguments)
    $lines = New-Object System.Collections.Generic.List[string]
    & $Python @pyArgs | ForEach-Object {
        $s = [string]$_
        $lines.Add($s)
        Write-Output $s
    }
    $script:NativeExitCode = $LASTEXITCODE
    $script:NativeLines = @($lines.ToArray())
    $script:NativeStdout = [string]::Join([Environment]::NewLine, $script:NativeLines)
}

# Run src/runtime.py with the given arguments, stream its output, and parse the
# trailing JSON result (printed after the "===== RESULT (JSON) =====" marker).
function Invoke-ServiceOpsRuntime {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][string[]]$RuntimeArguments,
        [string]$Python = ''
    )
    $runtime = Join-Path $script:RepoRoot 'src/runtime.py'
    Invoke-ServiceOpsPython -Script $runtime -Arguments $RuntimeArguments -Python $Python
    $script:RuntimeResult = Get-ServiceOpsJsonFromOutput -Text $script:NativeStdout
}

function Get-ServiceOpsExitCode {
    param($Result)
    $rc = $script:NativeExitCode
    if ($null -eq $rc) { return 1 }
    if ([int]$rc -ne 0) { return [int]$rc }
    if ($null -ne $Result) {
        $names = @($Result.PSObject.Properties | ForEach-Object { $_.Name })
        if (($names -contains 'ok') -and ($Result.ok -eq $false)) { return 1 }
    }
    return 0
}

function Get-ServiceOpsInstance {
    param([Parameter(Mandatory = $true)][string]$RunId)
    $p = Join-Path $script:RuntimeHome ("instances/" + $RunId + "/instance.json")
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) {
        throw "instance record not found: $p (start the instance first: ./scripts/start.ps1 -RunId $RunId)"
    }
    return (Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json)
}

function Get-ServiceOpsSettings {
    $p = Join-Path $script:RepoRoot 'config/settings.json'
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { return $null }
    return (Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json)
}

function New-ServiceOpsStamp {
    return [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
}

function Write-ServiceOpsSummary {
    param(
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)]$Data
    )
    Write-Output ''
    Write-Output ("===== SUMMARY: " + $Label + " =====")
    Write-Output ($Data | ConvertTo-Json -Depth 10)
}

function Write-ServiceOpsLine {
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Text)
    Write-Output $Text
}
