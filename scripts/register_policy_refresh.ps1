param(
    [ValidatePattern('^([01][0-9]|2[0-3]):[0-5][0-9]$')]
    [string]$TimeKst = '03:00',
    [string]$TaskName = 'SeSAC-YouthPolicy-DailyRefresh'
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$runner = Join-Path $PSScriptRoot 'run_policy_refresh.ps1'
$uvPath = (Get-Command uv -ErrorAction Stop).Source
$pythonPath = Join-Path $repoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw '먼저 저장소에서 uv sync를 실행해 주세요.'
}

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing -and -not ($existing.Actions.Arguments -like "*$runner*")) {
    throw '같은 이름의 다른 예약 작업이 있어 덮어쓰지 않습니다.'
}

$userName = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$kst = [TimeZoneInfo]::FindSystemTimeZoneById('Korea Standard Time')
$clock = [TimeSpan]::ParseExact($TimeKst, 'hh\:mm', [Globalization.CultureInfo]::InvariantCulture)
$todayKst = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $kst).Date.Add($clock)
$targetUtc = [TimeZoneInfo]::ConvertTimeToUtc([DateTime]::SpecifyKind($todayKst, [DateTimeKind]::Unspecified), $kst)
$daily = New-ScheduledTaskTrigger -Daily -At ([DateTime]::Now.Date.AddHours(3))
# UTC 경계를 저장해 Windows 표시 시간대가 달라도 한국 시각을 유지한다.
$daily.StartBoundary = $targetUtc.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'")
$logon = New-ScheduledTaskTrigger -AtLogOn -User $userName
$arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" -UvPath "{1}"' -f $runner, $uvPath
$action = New-ScheduledTaskAction -Execute (Get-Command powershell.exe).Source -Argument $arguments -WorkingDirectory $repoRoot
$principal = New-ScheduledTaskPrincipal -UserId $userName -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 30) `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -Hidden

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger @($daily, $logon) `
    -Principal $principal -Settings $settings `
    -Description 'SeSAC 청년 정책 API 재수집, 정책 DB 적재, 벡터 색인 일일 갱신' -Force | Out-Null
Get-ScheduledTaskInfo -TaskName $TaskName | Select-Object TaskName, LastRunTime, NextRunTime, LastTaskResult
