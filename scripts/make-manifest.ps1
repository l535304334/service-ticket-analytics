#Requires -Version 5.1
<#
.SYNOPSIS
  Generate the SHA256 manifest for the service-ops-bi deliverable repository.
.DESCRIPTION
  Hashes every deliverable file in the repository (README, REVIEW, versions.lock,
  weekly-review, LICENSE, .gitattributes, .gitignore, docs/, scripts/, src/, sql/,
  tests/, config/, fixtures/, evidence/)
  and writes:
    - <repo>/SHA256SUMS.txt                    (sha256sum-compatible: '<sha256>  <relpath>')
    - <repo>/evidence/manifest/manifest.json   (machine-readable list + summary)
  Runtime data, credentials, backups and .git are never inside the repository and
  are therefore never hashed.  Re-run after any change; the file is deterministic
  except for the generated_at_utc field in manifest.json.
.PARAMETER RunId
  Optional run id recorded in manifest.json (evidence traceability).
.PARAMETER OutFile
  Optional override for the SHA256SUMS.txt path.
.EXAMPLE
  ./scripts/make-manifest.ps1 -RunId review01
#>
param(
    [string]$RunId = '',
    [string]$OutFile = ''
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
if (-not $OutFile) { $OutFile = Join-Path $repo 'SHA256SUMS.txt' }
$manifestJson = Join-Path $repo 'evidence/manifest/manifest.json'
$topFiles = @('README.md', 'REVIEW.md', 'versions.lock', 'weekly-review.md', 'LICENSE', '.gitattributes', '.gitignore')
$dirs = @('docs', 'scripts', 'src', 'sql', 'tests', 'config', 'fixtures', 'evidence')
$excludeRel = @('SHA256SUMS.txt', 'evidence/manifest/manifest.json')
$files = New-Object System.Collections.Generic.List[string]
foreach ($f in $topFiles) {
    $p = Join-Path $repo $f
    if (Test-Path -LiteralPath $p -PathType Leaf) { $files.Add($f) }
}
foreach ($d in $dirs) {
    $root = Join-Path $repo $d
    if (-not (Test-Path -LiteralPath $root -PathType Container)) { continue }
    Get-ChildItem -LiteralPath $root -Recurse -File -Force | ForEach-Object {
        $rel = $_.FullName.Substring($repo.Length + 1).Replace('\', '/')
        if ($rel -match '(^|/)__pycache__(/|$)' -or $rel -match '\.pyc$' -or $rel -match '(^|/)\.pytest_cache(/|$)') { return }
        if ($excludeRel -contains $rel) { return }
        $files.Add($rel)
    }
}
$sorted = $files | Sort-Object -Unique
$entries = New-Object System.Collections.Generic.List[object]
$lines = New-Object System.Collections.Generic.List[string]
$totalBytes = [long]0
foreach ($rel in $sorted) {
    $full = Join-Path $repo ($rel.Replace('/', [IO.Path]::DirectorySeparatorChar))
    $hash = (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash.ToLowerInvariant()
    $len = (Get-Item -LiteralPath $full).Length
    $totalBytes += $len
    $entries.Add([ordered]@{ path = $rel; sha256 = $hash; bytes = $len })
    $lines.Add(($hash + '  ' + $rel))
}
[IO.File]::WriteAllLines($OutFile, $lines, (New-Object System.Text.UTF8Encoding($false)))
$manifestDir = Split-Path -Parent $manifestJson
if (-not (Test-Path -LiteralPath $manifestDir)) { New-Item -ItemType Directory -Path $manifestDir -Force | Out-Null }
$doc = [ordered]@{
    schema = 'service-ops-bi/sha256-manifest/v1'
    generated_at_utc = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    generated_by = 'scripts/make-manifest.ps1'
    run_id = $RunId
    algorithm = 'SHA256'
    file_count = $entries.Count
    total_bytes = $totalBytes
    excluded = @('SHA256SUMS.txt', 'evidence/manifest/manifest.json', '.git/**', '**/__pycache__/**', '**/*.pyc')
    files = $entries
}
[IO.File]::WriteAllText($manifestJson, ($doc | ConvertTo-Json -Depth 6), (New-Object System.Text.UTF8Encoding($false)))
Write-Output ('manifest: ' + $entries.Count + ' files, ' + $totalBytes + ' bytes -> ' + $OutFile)
Write-Output ('json:     ' + $manifestJson)
