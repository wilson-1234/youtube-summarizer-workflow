<#
.SYNOPSIS
    One-click Windows setup for the YouTube / Lecture Summarizer workflow.
    - Installs Python dependencies from requirements.txt
    - Installs the youtube-summarizer skill into ~/.gemini/config/skills/youtube-summarizer
    - Optionally pre-downloads faster-whisper base (and turbo) model weights
#>
param(
    [switch]$WithGpuCuda,
    [switch]$DownloadModels,
    [switch]$IncludeTurbo
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$SkillSrc = Join-Path $RepoRoot "skills\youtube-summarizer"
$SkillDst = Join-Path $HOME ".gemini\config\skills\youtube-summarizer"

Write-Host "=== [1/4] Checking Python & FFmpeg ===" -ForegroundColor Cyan
python --version
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Warning "ffmpeg not found on PATH. Install via: winget install Gyan.FFmpeg"
} else {
    ffmpeg -version | Select-Object -First 1
}

Write-Host "=== [2/4] Installing Python dependencies ===" -ForegroundColor Cyan
python -m pip install --upgrade pip
python -m pip install -r (Join-Path $RepoRoot "requirements.txt")
if ($WithGpuCuda) {
    Write-Host "Installing NVIDIA CUDA 12 / cuDNN 9 runtime wheels..." -ForegroundColor Yellow
    python -m pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
}

Write-Host "=== [3/4] Installing skill to $SkillDst ===" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $SkillDst | Out-Null
Copy-Item -Path "$SkillSrc\*" -Destination $SkillDst -Recurse -Force

# Rewrite <SKILL_DIR> in installed SKILL.md to the actual user's skill path
$InstalledSkillMd = Join-Path $SkillDst "SKILL.md"
$Raw = Get-Content -Path $InstalledSkillMd -Raw -Encoding UTF8
$Raw = $Raw.Replace("<SKILL_DIR>/scripts/", "$SkillDst\scripts\")
Set-Content -Path $InstalledSkillMd -Value $Raw -Encoding UTF8

if ($DownloadModels) {
    Write-Host "=== [4/4] Pre-downloading faster-whisper models ===" -ForegroundColor Cyan
    $ResDir = Join-Path $SkillDst "resources"
    New-Item -ItemType Directory -Force -Path $ResDir | Out-Null
    python -c "from faster_whisper import WhisperModel; WhisperModel('base', device='cpu', compute_type='int8', download_root=r'$ResDir\faster-whisper-base')"
    if ($IncludeTurbo) {
        python -c "from faster_whisper import WhisperModel; WhisperModel('large-v3-turbo', device='cpu', compute_type='int8', download_root=r'$ResDir\faster-whisper-large-v3-turbo')"
    }
} else {
    Write-Host "=== [4/4] Skipping pre-download (models will auto-download on first run) ===" -ForegroundColor DarkGray
}

Write-Host "`nDone! Open Antigravity (or any coding agent) and ask: '幫我用 youtube-summarizer 整理 <影片或資料夾> 的重點'" -ForegroundColor Green
