# YouTube & Lecture Summarizer Workflow (`youtube-summarizer`)

這是一個可跨電腦、跨帳號重現的 **YouTube / 本機課程影片自動化重點整理工作流**，專為 **Antigravity**（與其他支援 `SKILL.md` / `AGENTS.md` 的 Coding Agent，如 Claude Code、Codex）設計。

## ✨ 工作流特色

- **零暫存 WAV 直讀轉錄**：透過 `faster-whisper`（支援 NVIDIA CUDA `float16` 與 CPU `int8` 自動降級）直接從 `.mp4` 音軌串流分段轉錄，並自動跳過中場休息段。
- **系統資源與溫度監控 CSV ＋ 互動式折線圖**：執行 `transcribe` 時自動於背景記錄 CPU%、RAM%、GPU%、VRAM 與溫度變化並存為 `*_系統監控.csv`，轉錄結束後自動繪製離線互動式 `*_系統監控.html`（可用 `--no-monitor` / `--no-plot` 關閉，或用 `plot_telemetry.py` 同時匯入多份 CSV 進行跨模型／跨格式效能對照）。
- **智慧簡報擷取與無損剪輯**：使用 FFmpeg 偵測投影片切換與封面視窗擷取 `.png` 畫格，並可無損剪輯老師示範片段。
- **結構化去除贅字與防幻覺Loop**：`chapters-text` 自動依影片章節分組、濾除口語贅字與 Whisper 重複迴圈。
- **分離式標準化產出**：
  - `week{N}_重點筆記.md / .html`（含主題配色、Lightning Talks 一句話總結）
  - `week{N}_分段逐字稿.html`（支援章節篩選與關鍵字搜尋）
  - `week{N}_作業指引.md / .html`
  - `week{N}_助教課重點整理.md / .html` ＋ `week{N}_助教課簡報.pdf`（16:9 簡報透過 Chrome/Edge Headless 匯出）

---

## 🔒 隱私模式：本機 LLM 整理筆記（逐字稿不出本機）

實驗室或課堂錄音建議全程離線：轉錄用 faster-whisper（本機），筆記整理改用 `local_summarize.py` 呼叫本機 Ollama / LM Studio（只連 `127.0.0.1`）。

```powershell
ollama pull qwen3:4b   # 只需第一次下載模型
python skills/youtube-summarizer/scripts/local_summarize.py check
python skills/youtube-summarizer/scripts/local_summarize.py notes "transcript.srt" -o "notes.md" --title "課程標題"

# 要錄影證明沒有外流：同時記錄所有網路連線並統計非本機連線數
.\prove_offline.ps1 -Transcript "transcript.srt" -Output "notes.md"
```
證明方式詳見 `skills/youtube-summarizer/references/privacy-proof.md`。

---

## 🛠️ 環境前置需求

1. **Python 3.10+**
2. **FFmpeg**（需在 `PATH` 中；Windows 可用 `winget install Gyan.FFmpeg`，macOS 可用 `brew install ffmpeg`）
3. **Google Chrome 或 Microsoft Edge**（僅在匯出 16:9 助教課簡報 PDF 時使用）
4. *（選用）* **NVIDIA GPU**：若想啟用 GPU 加速轉錄，安裝時加上 `-WithGpuCuda` 參數即可。

---

## 🚀 在新電腦／新帳號一鍵部署

### Windows (PowerShell)
```powershell
git clone https://github.com/wilson-1234/youtube-summarizer-workflow.git
cd youtube-summarizer-workflow

# 基本安裝（CPU / 系統已有 CUDA 時使用）
.\install.ps1

# 若新電腦有 NVIDIA GPU 但未另外裝 CUDA Toolkit，可加裝 CUDA 12 / cuDNN 9 套件
.\install.ps1 -WithGpuCuda

# 若想預先下載 faster-whisper base 模型離線包
.\install.ps1 -WithGpuCuda -DownloadModels
```

### macOS / Linux
```bash
git clone https://github.com/wilson-1234/youtube-summarizer-workflow.git
cd youtube-summarizer-workflow
chmod +x install.sh
./install.sh
```

安裝完成後，Skill 會自動複製並設定至當前帳號的 `~/.gemini/config/skills/youtube-summarizer/`。

---

## 📖 使用方式

1. **搭配 Antigravity / Coding Agent 使用**：
   直接在對話中告訴 Agent：
   - `幫我用 youtube-summarizer 整理 <YouTube 連結> 的重點`
   - `幫我整理這個資料夾的本機課程影片重點`
2. **直接執行 CLI 工具**：
   ```powershell
   # 1. 擷取影片資訊與章節
   python skills/youtube-summarizer/scripts/summarize_video.py info "lecture.mp4" --output "info.json"

   # 2. GPU / CPU 直接轉錄為 SRT
   python skills/youtube-summarizer/scripts/summarize_video.py transcribe "lecture.mp4" --output "transcript.srt" --chapters "info.json" --model base

   # 3. 依章節整理並去除 Whisper 迴圈
   python skills/youtube-summarizer/scripts/summarize_video.py chapters-text "transcript.srt" --meta "info.json" --output "chapters.txt"

   # 4. 渲染 HTML 筆記與分段逐字稿
   python skills/youtube-summarizer/scripts/render_deliverables.py md "notes.md" -o "notes.html" --badge "課程重點筆記" --title "課程標題" --theme blue
   python skills/youtube-summarizer/scripts/render_deliverables.py transcript "polished.json" -o "transcript.html" --title "分段逐字稿" --srt-name "transcript.srt"

   # 5. （選用）手動繪製單一或多組系統監控 CSV 互動式對照折線圖
   python skills/youtube-summarizer/scripts/plot_telemetry.py "base_系統監控.csv" "turbo_系統監控.csv" -o "效能對照報告.html"

   # 6. （選用）啟動仿工作管理員瀏覽器即時硬體監控儀表板（僅綁定 127.0.0.1，支援多核心 CPU / GPU 溫度功耗 / 一鍵錄製 CSV）
   python skills/youtube-summarizer/scripts/live_monitor.py
   # 或透過 summarize_video.py 啟動：
   python skills/youtube-summarizer/scripts/summarize_video.py live-monitor --port 8765
   ```

---

## 📁 專案結構

```text
youtube-summarizer-workflow/
├── AGENTS.md                         # Agent 共用規範與工作流入口
├── README.md                         # 安裝與使用說明
├── requirements.txt                  # Python 相依套件清單
├── install.ps1                       # Windows 一鍵安裝與 Skill 設定腳本
├── install.sh                        # macOS / Linux 一鍵安裝腳本
├── .gitignore                        # 排除大型模型權重、影片與暫存檔
└── skills/youtube-summarizer/
    ├── SKILL.md                      # 可攜式 Skill 規格書
    ├── references/architecture.md    # 技術架構說明
    ├── templates/note_template.html  # HTML 模板
    └── scripts/
        ├── summarize_video.py        # 資訊擷取、轉錄、監控 CSV、切章、擷圖、剪輯 CLI
        ├── live_monitor.py           # 仿工作管理員瀏覽器即時硬體監控儀表板（127.0.0.1 + SSE）
        ├── plot_telemetry.py         # 系統監控 CSV ➔ 互動式 HTML 折線圖繪圖工具
        └── render_deliverables.py    # HTML / PDF 產出渲染器
```
