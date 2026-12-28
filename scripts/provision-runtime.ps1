#Requires -Version 5.1
<#
.SYNOPSIS
  Provision the runtime root (<home>) with the pinned portable assets (JDK 25, MySQL 8.4.7,
  Metabase release JAR, Python pydeps). Idempotent and checksum-verified.
.DESCRIPTION
  The repository never stores binaries, databases, backups or secrets. Everything lives under
  the runtime root: %LOCALAPPDATA%\ServiceOpsBI by default, overridable with SERVICE_OPS_HOME or -Home.
  This script downloads the exact assets recorded in versions.lock into <home>/downloads, verifies
  their SHA256 digests, extracts/copies them into <home>/tools and <home>/metabase, and installs
  the pinned Python dependencies from config/requirements.txt into <home>/pydeps with
  `pip install --require-hashes --no-deps --index-url https://pypi.org/simple --target`
  (the system Python is not modified; hashes are enforced).
  Existing, digest-verified assets are left untouched, so reruns are fast.
.PARAMETER Home
  Optional runtime root. Default: $env:SERVICE_OPS_HOME, else %LOCALAPPDATA%\ServiceOpsBI.
.PARAMETER VerifyOnly
  Only download (if missing), verify digests and report what is present/absent; do not extract or pip install.
.PARAMETER Python
  Optional python.exe used for pip --target. Default: resolved like scripts/_common.ps1 (SERVICE_OPS_PYTHON, PATH python 3.13, %LOCALAPPDATA%\Programs\Python\Python313\python.exe).
.EXAMPLE
  ./scripts/provision-runtime.ps1
.EXAMPLE
  ./scripts/provision-runtime.ps1 -VerifyOnly -Home D:\sobi-home
#>
param(
    [Alias('Home')][string]$RuntimeRoot = '',
    [switch]$VerifyOnly,
    [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

if (-not $RuntimeRoot) {
    if ($env:SERVICE_OPS_HOME) { $RuntimeRoot = $env:SERVICE_OPS_HOME }
    else { $RuntimeRoot = Join-Path $env:LOCALAPPDATA 'ServiceOpsBI' }
}
$RuntimeRoot = [System.IO.Path]::GetFullPath($RuntimeRoot)

$assets = [ordered]@{
    jdk = [ordered]@{
        name = 'Eclipse Temurin JDK 25.0.5.1+2'
        url = 'https://github.com/adoptium/temurin25-binaries/releases/download/jdk-25.0.5.1%2B2/OpenJDK25U-jdk_x64_windows_hotspot_25.0.5.1_2.zip'
        file = 'OpenJDK25U-jdk_x64_windows_hotspot_25.0.5.1_2.zip'
        sha256 = '849d380ab0a64d9098e7d3a2de28beb73841c3b255c8284f019ccd8748c5eb5b'
        kind = 'zip'
        target = 'tools/jdk-25.0.5.1+2/bin/java.exe'
    }
    mysql = [ordered]@{
        name = 'MySQL Community Server 8.4.7 (winx64 zip)'
        url = 'https://cdn.mysql.com/archives/mysql-8.4/mysql-8.4.7-winx64.zip'
        file = 'mysql-8.4.7-winx64.zip'
        sha256 = 'fd9bdbd4b5a878d31c8e4067078bd60665b1b3c4677fa1f099416d194b458aff'
        kind = 'zip'
        target = 'tools/mysql-8.4.7-winx64/bin/mysqld.exe'
    }
    metabase = [ordered]@{
        name = 'Metabase OSS v0.66.3 release JAR (internal build v0.66.3.4)'
        url = 'https://downloads.metabase.com/v0.66.3.x/metabase.jar'
        file = 'metabase-v0.66.3.x.jar'
        sha256 = '0118a2f1e7af3f6ae3ae2f8b53f24ce096407721c0724fe45014768aafee3426'
        kind = 'jar'
        target = 'metabase/metabase.jar'
    }
}

function Resolve-Python {
    if ($Python) { return $Python }
    if ($env:SERVICE_OPS_PYTHON) { return $env:SERVICE_OPS_PYTHON }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $fallback = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
    if (Test-Path -LiteralPath $fallback -PathType Leaf) { return $fallback }
    return ''
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

foreach ($d in @('downloads', 'tools', 'metabase', 'pydeps', 'secrets', 'instances', 'backups', 'logs', 'evidence')) {
    New-Item -ItemType Directory -Path (Join-Path $RuntimeRoot $d) -Force | Out-Null
}

$rows = @()
$failed = $false
foreach ($key in $assets.Keys) {
    $a = $assets[$key]
    $archive = Join-Path (Join-Path $RuntimeRoot 'downloads') $a.file
    $target = Join-Path $RuntimeRoot $a.target
    $needDownload = -not (Test-Path -LiteralPath $archive -PathType Leaf)
    if (-not $needDownload) {
        $actual = Get-Sha256 $archive
        if ($actual -ne $a.sha256) {
            Write-Host ("[redownload] " + $a.name + " : existing archive digest mismatch -> " + $actual)
            $needDownload = $true
        }
    }
    if ($needDownload) {
        $tmp = $archive + '.part'
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        Write-Host ("[download] " + $a.name + " -> " + $archive)
        & curl.exe -L --fail --retry 3 --retry-delay 2 -o $tmp $a.url
        if ($LASTEXITCODE -ne 0) { throw ("download failed for " + $a.url + " (curl exit " + $LASTEXITCODE + ")") }
        Move-Item -LiteralPath $tmp -Destination $archive -Force
    }
    $sha = Get-Sha256 $archive
    if ($sha -ne $a.sha256) { throw ("SHA256 mismatch for " + $archive + ": actual=" + $sha + " expected=" + $a.sha256) }
    $present = Test-Path -LiteralPath $target -PathType Leaf
    $state = if ($present) { 'present' } else { 'missing' }
    if (-not $present -and -not $VerifyOnly) {
        if ($a.kind -eq 'zip') {
            Write-Host ("[extract] " + $a.name + " -> " + (Join-Path $RuntimeRoot 'tools'))
            Expand-Archive -LiteralPath $archive -DestinationPath (Join-Path $RuntimeRoot 'tools') -Force
        } elseif ($a.kind -eq 'jar') {
            $mbDir = Join-Path $RuntimeRoot 'metabase'
            New-Item -ItemType Directory -Path $mbDir -Force | Out-Null
            Write-Host ("[copy] " + $a.name + " -> " + $target)
            Copy-Item -LiteralPath $archive -Destination $target -Force
        }
        $present = Test-Path -LiteralPath $target -PathType Leaf
        $state = if ($present) { 'provisioned' } else { 'FAILED' }
    }
    if (-not $present) { $failed = $true }
    $rows += [pscustomobject]@{ asset = $key; name = $a.name; sha256 = $sha; archive = $archive; target = $target; state = $state }
}

# pydeps (PyMySQL + cryptography) installed with pip --target; system Python untouched.
$py = Resolve-Python
$pydeps = Join-Path $RuntimeRoot 'pydeps'
$pymysqlDir = Join-Path $pydeps 'pymysql'
$depState = 'present'
if (-not (Test-Path -LiteralPath $pymysqlDir -PathType Container)) {
    if ($VerifyOnly) {
        $depState = 'missing'
        $failed = $true
    } else {
        if (-not $py) { throw 'python.exe not found; pass -Python or set SERVICE_OPS_PYTHON' }
        $requirements = Join-Path (Split-Path -Parent $PSScriptRoot) 'config\requirements.txt'
        if (-not (Test-Path -LiteralPath $requirements -PathType Leaf)) { throw ('requirements file not found: ' + $requirements) }
        Write-Host ('[pip] hash-verified install from config/requirements.txt -> ' + $pydeps)
        $env:PYTHONUTF8 = '1'
        $env:PYTHONIOENCODING = 'utf-8'
        # The pinned wheels were published on PyPI; a machine-wide pip index mirror may not carry them.
        & $py -m pip install --disable-pip-version-check --no-warn-script-location --require-hashes --no-deps --index-url https://pypi.org/simple --target $pydeps -r $requirements
        if ($LASTEXITCODE -ne 0) { throw ("pip install --require-hashes failed (exit " + $LASTEXITCODE + ")") }
        $depState = if (Test-Path -LiteralPath $pymysqlDir -PathType Container) { 'provisioned' } else { 'FAILED' }
        if ($depState -eq 'FAILED') { $failed = $true }
    }
}

Write-Host ''
Write-Host ('Runtime root: ' + $RuntimeRoot)
$rows | ForEach-Object {
    Write-Host ('  [{0,-11}] {1}' -f $_.state, $_.name)
    Write-Host ('                archive : ' + $_.archive)
    Write-Host ('                sha256  : ' + $_.sha256)
    Write-Host ('                target  : ' + $_.target)
}
Write-Host ('  [{0,-11}] Python pydeps (PyMySQL==1.2.4, cryptography==46.0.3) -> {1}' -f $depState, $pydeps)
Write-Host ('  python used : ' + $(if ($py) { $py } else { '<not found>' }))
Write-Host ''
if ($failed) {
    Write-Host 'RESULT: INCOMPLETE (run without -VerifyOnly to provision missing assets)'
    exit 1
}
Write-Host 'RESULT: OK (runtime assets verified)'
exit 0
