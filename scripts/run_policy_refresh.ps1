param(
    [Parameter(Mandatory = $true)]
    [string]$UvPath
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $repoRoot
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONDONTWRITEBYTECODE = '1'

# 예약 실행에서는 PATH나 터미널의 가상환경 활성화 여부에 의존하지 않는다.
& $UvPath run --frozen --no-sync --project $repoRoot python -B -u (Join-Path $repoRoot 'refresh.py')
exit $LASTEXITCODE
