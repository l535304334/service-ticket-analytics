#requires -Version 5.1
<#
.SYNOPSIS
    M07 中断与回滚演练入口（独立一次性实例，默认 m07，端口 13329/13003）。
.DESCRIPTION
    包装 src/qa_m07_rollback.py：preflight -> start -> setup-metabase -> M07 阶段 1-4（started 中断、
    before_commit 中断与 hold 观察、回滚、改名副本、conflict、EXTRA 发布）-> 夹具矩阵 -> stop ->
    证据脱敏收集到仓库 evidence/M07/。
    绝不触碰 review01/restore01/dev01/lead01 的实例或端口；脚本拒绝保留的 run id 与端口。
    可重复运行（每次 -Fresh 重建 m07 实例目录；旧证据被覆盖）。
.EXAMPLE
    ./scripts/qa-m07-rollback.ps1
.EXAMPLE
    ./scripts/qa-m07-rollback.ps1 -RunId m07 -DbPort 13329 -WebPort 13003 -KeepOnFailure -NoCollect
#>
[CmdletBinding()]
param(
    [string]$RunId = 'm07',
    [int]$DbPort = 13329,
    [int]$WebPort = 13003,
    [switch]$Json,
    [switch]$KeepOnFailure,
    [switch]$NoCollect
)

$ErrorActionPreference = 'Stop'
$script:RepoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_common.ps1')
Initialize-ServiceOpsConsole

try {
    $python = Resolve-ServiceOpsPython
    $qa = Join-Path $script:RepoRoot 'src/qa_m07_rollback.py'
    if (-not (Test-Path -LiteralPath $qa -PathType Leaf)) { throw "qa script not found: $qa" }
    $pyArgs = @('--run-id', [string]$RunId, '--db-port', [string]$DbPort, '--web-port', [string]$WebPort)
    if ($Json) { $pyArgs += '--json' }
    if ($KeepOnFailure) { $pyArgs += '--keep-on-failure' }
    if ($NoCollect) { $pyArgs += '--no-collect' }
    Write-Output ("qa-m07-rollback: python=" + $python)
    Write-Output ("qa-m07-rollback: run_id=" + $RunId + " db_port=" + $DbPort + " web_port=" + $WebPort)
    Write-Output ("qa-m07-rollback: repo=" + $script:RepoRoot)
    Invoke-ServiceOpsPython -Script $qa -Arguments $pyArgs -Python $python
    $rc = $script:NativeExitCode
    if ($null -eq $rc) { $rc = 1 }
    exit ([int]$rc)
} catch {
    Write-Output ("qa-m07-rollback FAILED: " + $_.Exception.Message)
    exit 1
}
