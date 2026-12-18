---
name: youtube-summarizer
description: >-
  Extracts transcripts and generates structured executive notes from YouTube videos, live lectures, or locally downloaded lecture MP4s.
  Activate this skill whenever the user asks to summarize, take notes, or extract key points from a YouTube video or local lecture folder
  (e.g., "幫我整理 (youtube連結) 的重點", "整理這部影片的逐字稿與重點", "用同樣方式整理 Week X", "summarize this video").
  Automatically runs NVIDIA CUDA GPU-accelerated faster-whisper directly from local MP4s (zero intermediate WAV, auto break-skipping,
  large-v3-turbo / base with automatic CPU int8 & FFmpeg fallback), overlaps slides/clips/scene-change frame extraction during transcription,
  strips oral fillers & hallucination loops, and renders separated responsive HTML/MD notes, searchable chapter transcripts, homework guides +
  lossless demo clips, separate TA notes + 16:9 TA slides PDF, and lightning talk 1-sentence summaries via reusable scripts.
  PDF export is strictly reserved for course slides and TA slides only, and original downloaded MP4s are deleted after verification in local-video mode.
---

# YouTube & Local Lecture Summarizer (v2 — GPU Accelerated)

End-to-end automated workflow transforming any lecture video (locally downloaded `.mp4` or YouTube URL) into a complete, standardized study package with zero wasted wait time.

## When to Activate

Trigger this skill immediately when the user:
- Says: "幫我整理 [YouTube 連結] 的重點"、"整理這部影片的逐字稿" 或 "用同樣方式做 [資料夾/週次] 的整理"
- Provides a local lecture `.mp4` (or folder containing one) and asks for notes, slides, homework guide, or TA summary
- Wants to archive a university lecture (e.g. TAICA 生成式 AI) with consistent naming and format rules

---

## 📌 Mandatory Rules & User Preferences

### 1. Base Title Slug Extraction
Extract and clean the core topic and week/episode from the folder name, video title, or metadata:
- Remove brackets `【...】`, `[...]`, `(...)` and illegal filename characters (`:`, `：`, `\`, `/`, `*`, `?`, `"`, `<`, `>`, `|`)
- Standardize course week format: `week{Number}` (e.g. `week2`, `week3`) — **applies ONLY to agent-generated deliverable filenames**; keep folder names and user-provided source files untouched
- For general non-course videos, use `{CleanTitle}`

### 2. Strict Output Format Policy (PDF for Slides ONLY!)
> **STRICT USER RULE:**
> - **ONLY** **課程簡報** (`<BaseSlug>_課程簡報.pdf`) and **助教課簡報** (`<BaseSlug>_助教課簡報.pdf`) are delivered as **PDF**.
> - **All other deliverables** (`重點筆記`, `分段逐字稿`, `作業指引`, `助教課重點整理`, `影片資訊`, `逐字稿`) **MUST** be delivered as **HTML / `.md` / `.json` / `.srt`** — **NEVER export PDFs** for notes, transcripts, or guides!

### 3. Content & Structural Requirements
- **Separate Core Notes & Transcript**: `重點筆記` and `分段逐字稿` **MUST** be separate files.
- **Lightning Talks (閃電秀)**: Inside `重點筆記`, include **ONLY `題目 + 一句話總結重點`** for each presenter. Always grab cover frames (`frames --cover-sec 60`) if remote audio has echo/noise to verify exact presenter names & titles before deleting the source MP4.
- **Homework Guide & Demo Clip**: Create `<BaseSlug>_作業指引.html` & `.md` AND losslessly clip the instructor's demonstration segment to `<BaseSlug>_老師示範作業片段.mp4`.
- **Separate TA Session Package (助教課)**: Whenever a TA session exists, generate BOTH:
  - `<BaseSlug>_助教課重點整理.html` & `.md`
  - `<BaseSlug>_助教課簡報.pdf` (16:9 landscape via `render_deliverables.py ta-slides` — uses `image_slides` mode if the TA presented slides, or `live_demo_deck` mode embedding cropped live Colab/IDE screenshots; automatically verifies exact page count via `pypdf`).
- **Original Video Cleanup (Local MP4 Mode)**: Delete the user's original downloaded MP4 **at the very end** after verifying all deliverables and PDF page counts (keep `<BaseSlug>_老師示範作業片段.mp4`).
- **Python Invocation**: Always use `python` (not `py`) on Windows.

### 4. Standardized File Naming Table

> **Scope**: Only agent-generated deliverables follow `<BaseSlug>_<Deliverable>`; folder names and user-provided files remain unchanged.

| Deliverable Type | Naming Template | Format | Example (Week 3) |
| :--- | :--- | :--- | :--- |
| **課程簡報** | `<BaseSlug>_課程簡報.pdf` | **PDF** | `week3_課程簡報.pdf` |
| **助教課簡報** | `<BaseSlug>_助教課簡報.pdf` | **PDF** | `week3_助教課簡報.pdf` |
| **課程重點筆記** | `<BaseSlug>_重點筆記.html` / `.md` | HTML / MD | `week3_重點筆記.html` |
| **分段逐字稿** | `<BaseSlug>_分段逐字稿.html` | HTML | `week3_分段逐字稿.html` |
| **原始時間軸字幕** | `<BaseSlug>_逐字稿.srt` | SRT | `week3_逐字稿.srt` |
| **本週作業指引** | `<BaseSlug>_作業指引.html` / `.md` | HTML / MD | `week3_作業指引.html` |
| **作業示範片段** | `<BaseSlug>_老師示範作業片段.mp4` | MP4 | `week3_老師示範作業片段.mp4` |
| **助教課重點整理** | `<BaseSlug>_助教課重點整理.html` / `.md` | HTML / MD | `week3_助教課重點整理.html` |
| **影片中繼資訊** | `<BaseSlug>_影片資訊.json` | JSON | `week3_影片資訊.json` |

---

## ⚡ High-Speed Overlapped Workflow (Zero Wasted Wait!)

All helper scripts live in `<SKILL_DIR>/scripts/`:
- `summarize_video.py` (v2 GPU): `info`, `transcribe`, `chapters-text`, `frames`, `clip`, `pdf`
- `render_deliverables.py`: `md`, `transcript`, `ta-slides` (eliminates rewriting HTML/CSS builders every week!)

### Step 1: Extract Metadata & Launch Background GPU Transcription Immediately
1. Extract metadata & chapters into `<OUTPUT_DIR>\<BaseSlug>_影片資訊.json`:
   ```bash
   python "<SKILL_DIR>/scripts/summarize_video.py" info "<LOCAL_MP4_OR_URL>" --output "<OUTPUT_DIR>\<BaseSlug>_影片資訊.json"
   ```
2. **Immediately launch GPU-accelerated transcription directly from the MP4** (no 300 MB intermediate WAV file! Auto-detects NVIDIA CUDA 12 + `faster-whisper-large-v3-turbo` / `base`, skips break chapters, falls back cleanly to 12-thread CPU `int8` or 4-worker FFmpeg Whisper):
   ```bash
   python "<SKILL_DIR>/scripts/summarize_video.py" transcribe "<LOCAL_MP4>" --output "<OUTPUT_DIR>\<BaseSlug>_逐字稿.srt" --chapters "<OUTPUT_DIR>\<BaseSlug>_影片資訊.json"
   ```

### Step 2: Do All Non-Transcript Work IN PARALLEL While Transcription Runs!
Do NOT wait idly while transcription finishes — immediately execute these in parallel:
1. **Download Official Course Slides** (e.g. from `https://yenlung.me/1151GenAI` or video description) to `<OUTPUT_DIR>\<BaseSlug>_課程簡報.pdf` and extract text with `pypdf`.
2. **Clip Homework Demo Segment** losslessly (using chapter timestamps from `_影片資訊.json`):
   ```bash
   python "<SKILL_DIR>/scripts/summarize_video.py" clip "<LOCAL_MP4>" --start "HH:MM:SS" --end "HH:MM:SS" --output "<OUTPUT_DIR>\<BaseSlug>_老師示範作業片段.mp4"
   ```
3. **Smart Scene-Change + Cover Frame Extraction** (extracts ~30–50 crisp unique frames instead of 400+ redundant ones, while densely sampling the first 60s so covers/titles are never missed!):
   ```bash
   python "<SKILL_DIR>/scripts/summarize_video.py" frames "<LOCAL_MP4>" --start "HH:MM:SS" --end "HH:MM:SS" --output "<SCRATCH>\ta_frames" --cover-sec 60 --interval 15 --scene 0.08
   ```
   Inspect selected frames for TA slides/Colab screenshots and Lightning Talk titles right away.

### Step 3: Export Compact Chaptered Transcript (Auto Hallucination-Loop Removal)
As soon as `transcribe` finishes, group the SRT by official chapters and automatically strip oral fillers and Whisper echo/music hallucination loops:
```bash
python "<SKILL_DIR>/scripts/summarize_video.py" chapters-text "<OUTPUT_DIR>\<BaseSlug>_逐字稿.srt" --meta "<OUTPUT_DIR>\<BaseSlug>_影片資訊.json" --output "<SCRATCH>\chapters_transcript.txt"
```

### Step 4A (Privacy Mode, default for lab / sensitive recordings): Local-LLM Notes — transcript never leaves this PC
When the recording contains lab, class or student data, the agent must **NOT open, read or paste the transcript**. Generate the core notes with the local model (Ollama or LM Studio on `127.0.0.1` only) and keep content out of the agent's context:
```bash
python "<SKILL_DIR>/scripts/local_summarize.py" check
python "<SKILL_DIR>/scripts/local_summarize.py" notes "<OUTPUT_DIR>\<BaseSlug>_逐字稿.srt" -o "<OUTPUT_DIR>\<BaseSlug>_重點筆記.md" --title "<Title>"
# LM Studio instead of Ollama: add --backend lmstudio [--model <id>] before "notes"
```
- `local_summarize.py` refuses non-loopback hosts, blocks every non-local socket inside Python, ignores proxies, prints only counts (never content), and writes `<BaseSlug>_重點筆記_隱私稽核.json`.
- For recorded proof, run `prove_offline.ps1 -Transcript <srt> -Output <md>` from the repo root: it logs every TCP connection of python/Ollama to `*_網路連線紀錄.csv` and reports how many were non-local (expected: 0). See `references/privacy-proof.md`.
- Then go straight to Step 5 (`render_deliverables.py md`). Skip the cloud synthesis in Step 4 for these files.

### Step 4: Synthesize Markdown Content & Polished Chapter Transcript JSON (cloud agent; public videos only)
Write ONLY the content (no boilerplate HTML/CSS needed!):
1. `<OUTPUT_DIR>\<BaseSlug>_重點筆記.md` (with Lightning Talks strictly as `題目 + 一句話總結重點`)
2. `<OUTPUT_DIR>\<BaseSlug>_作業指引.md`
3. `<OUTPUT_DIR>\<BaseSlug>_助教課重點整理.md`
4. `<SCRATCH>\polished_transcript.json` (cleanly edited Traditional Chinese paragraphs per chapter)
5. `<SCRATCH>\ta_slides_spec.json` (`image_slides` or `live_demo_deck` JSON spec referencing the best TA frames)

### Step 5: One-Shot Render All HTMLs + TA Slides PDF via `render_deliverables.py`
Never rewrite HTML/CSS templates from scratch — run the reusable renderer:
```bash
python "<SKILL_DIR>/scripts/render_deliverables.py" md "<OUTPUT_DIR>\<BaseSlug>_重點筆記.md" -o "<OUTPUT_DIR>\<BaseSlug>_重點筆記.html" --badge "課程重點筆記" --title "<Title>" --theme blue
python "<SKILL_DIR>/scripts/render_deliverables.py" md "<OUTPUT_DIR>\<BaseSlug>_作業指引.md" -o "<OUTPUT_DIR>\<BaseSlug>_作業指引.html" --badge "作業指引" --title "<Title>" --theme teal
python "<SKILL_DIR>/scripts/render_deliverables.py" md "<OUTPUT_DIR>\<BaseSlug>_助教課重點整理.md" -o "<OUTPUT_DIR>\<BaseSlug>_助教課重點整理.html" --badge "助教課重點整理" --title "<Title>" --theme purple
python "<SKILL_DIR>/scripts/render_deliverables.py" transcript "<SCRATCH>\polished_transcript.json" -o "<OUTPUT_DIR>\<BaseSlug>_分段逐字稿.html" --title "<Title>" --srt-name "<BaseSlug>_逐字稿.srt"
python "<SKILL_DIR>/scripts/render_deliverables.py" ta-slides "<SCRATCH>\ta_slides_spec.json" -o "<OUTPUT_DIR>\<BaseSlug>_助教課簡報.pdf"
```
- `ta-slides` automatically checks `pypdf` page count against expected slides (zero blank overflow pages!).
- **Do NOT export PDFs** for notes, transcripts, or guides.

### Step 6: Verify All Deliverables, Delete Original MP4 & Deliver Links
1. Confirm all expected deliverables exist, are non-empty, and ONLY `_課程簡報.pdf` and `_助教課簡報.pdf` are PDFs.
2. Delete the original downloaded MP4 (keep `_老師示範作業片段.mp4`).
3. Reply concisely with clickable `file:///` markdown links (forward slashes, `%20` for spaces) and key lecture highlights.
