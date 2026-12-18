# YouTube Summarizer Architecture & Implementation Reference

## 1. Overview
This skill provides an automated pipeline to extract, transcribe, clean, summarize, and publish YouTube video lectures and presentations as structured HTML notes and high-resolution PDF documents.

## 2. Technical Solution for Windows Smart App Control (SAC)
On modern Windows 11 systems, Smart App Control (SAC) blocks unsigned native Python wheel DLLs (such as `torch_python.dll` or `ctranslate2`'s `_ext.pyd`) with `WinError 4551`.

To guarantee 100% execution success across all environments without modifying security policies:
1. **Audio Extraction:** Uses `yt-dlp` to extract audio streams to standard PCM 16kHz mono WAV.
2. **Speech-to-Text Engine:** Leverages the pre-installed, Microsoft/MSYS2-signed `ffmpeg.exe` with its native built-in `whisper.cpp` filter:
   ```bash
   ffmpeg -y -i input.wav -af "whisper=model='C\:/path/to/ggml-model.bin':language=zh:format=srt:destination='C\:/path/to/output.srt'" -f null -
   ```
   *Note: In the FFmpeg filter graph string on Windows, the drive colon must be escaped with a backslash (`C\:/`).*
3. **Pre-bundled Model:** The skill resources directory includes `ggml-base.bin` (~147 MB) to enable instant offline Chinese/multilingual speech recognition without needing runtime downloads.

## 3. High-Fidelity PDF Generation
Chrome/Edge headless printing produces clean vector text with clickable hyperlinks and exact CSS `@media print` compliance:
```bash
chrome.exe --headless=new --disable-gpu --no-pdf-header-footer --print-to-pdf="output.pdf" "file:///output.html"
```
Fallback is provided via Microsoft Edge (`msedge.exe`) or the pure-Python `xhtml2pdf` library.
