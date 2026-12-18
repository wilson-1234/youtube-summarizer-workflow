<#
prove_offline.ps1 — 執行本機摘要，同時每 0.5 秒記錄 python 與本機模型程序的所有 TCP 連線，
最後統計有沒有任何連到「非本機位址」的連線。可錄影當作「逐字稿沒有送出網路」的證據。

用法（在 repo 根目錄的 PowerShell）：
  .\prove_offline.ps1 -Transcript "...\老師時間_逐字稿.srt" -Output "...\老師時間_重點筆記.md"
  .\prove_offline.ps1 -Transcript in.srt -Output out.md -Backend lmstudio
#>
param(
    [Parameter(Mandatory = $true)][string]$Transcript,
    [Parameter(Mandatory = $true)][string]$Output,
    [string]$Backend = "ollama",
    [string]$Model = "",
    [string]$Title = ""
)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$script = Join-Path $PSScriptRoot "skills\youtube-summarizer\scripts\local_summarize.py"
if (-not (Test-Path $script)) { $script = Join-Path $PSScriptRoot "local_summarize.py" }
$netLog = [IO.Path]::ChangeExtension($Output, $null).TrimEnd('.') + "_網路連線紀錄.csv"

$pyArgs = @("-u", "`"$script`"", "--backend", $Backend)
if ($Model) { $pyArgs += @("--model", $Model) }
$pyArgs += @("notes", "`"$Transcript`"", "-o", "`"$Output`"")
if ($Title) { $pyArgs += @("--title", "`"$Title`"") }

Write-Host "== 開始本機摘要，同步監看網路連線 ==" -ForegroundColor Cyan
$proc = Start-Process -FilePath "python" -ArgumentList $pyArgs -NoNewWindow -PassThru
$null = $proc.Handle  # 讓結束後能讀到 ExitCode
$local = @("127.0.0.1", "::1", "0.0.0.0", "::")
$rows = New-Object System.Collections.Generic.List[object]
$seen = @{}
while (-not $proc.HasExited) {
    $pids = @($proc.Id)
    $pids += (Get-Process | Where-Object { $_.ProcessName -match 'ollama|llama|LM Studio|lms' }).Id
    $conns = Get-NetTCPConnection -ErrorAction SilentlyContinue | Where-Object { $pids -contains $_.OwningProcess }
    foreach ($c in $conns) {
        $key = "$($c.OwningProcess)|$($c.LocalPort)|$($c.RemoteAddress)|$($c.RemotePort)|$($c.State)"
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        $name = (Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue).ProcessName
        $rows.Add([pscustomobject]@{
            Time = (Get-Date).ToString("HH:mm:ss"); Process = $name; PID = $c.OwningProcess
            Local = "$($c.LocalAddress):$($c.LocalPort)"; Remote = "$($c.RemoteAddress):$($c.RemotePort)"
            State = "$($c.State)"; IsLocal = ($local -contains "$($c.RemoteAddress)")
        })
    }
    Start-Sleep -Milliseconds 500
}
$rows | Export-Csv -Path $netLog -NoTypeInformation -Encoding UTF8
$external = @($rows | Where-Object { -not $_.IsLocal })
Write-Host ""
Write-Host "== 網路連線統計 ==" -ForegroundColor Cyan
Write-Host ("觀察到的連線：{0} 筆，連到非本機位址：{1} 筆" -f $rows.Count, $external.Count)
$rows | Group-Object Remote | Sort-Object Count -Descending | Select-Object -First 10 Name, Count | Format-Table -AutoSize
if ($external.Count -eq 0) {
    Write-Host "PASS：摘要期間 python 與本機模型只連到 127.0.0.1 / ::1，逐字稿沒有送出網路。" -ForegroundColor Green
} else {
    Write-Host "注意：有非本機連線，請檢查 $netLog" -ForegroundColor Yellow
    $external | Format-Table -AutoSize
}
Write-Host "連線紀錄：$netLog"
exit $proc.ExitCode
