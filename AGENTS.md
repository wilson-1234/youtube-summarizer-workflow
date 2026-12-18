# Agent Workflow Instructions

This repository packages the `youtube-summarizer` skill and its reproducible CLI tools for summarizing YouTube lectures or local `.mp4` course recordings into structured Markdown/HTML notes, chaptered transcripts, homework guides, and 16:9 TA slides PDFs.

## Skill Location
- Portable skill definition: `skills/youtube-summarizer/SKILL.md`
- Helper scripts:
  - `skills/youtube-summarizer/scripts/summarize_video.py`
  - `skills/youtube-summarizer/scripts/render_deliverables.py`
  - `skills/youtube-summarizer/templates/note_template.html`

## Core Rules
1. Follow `skills/youtube-summarizer/SKILL.md` whenever summarizing a video or local lecture folder.
2. Replace `<SKILL_DIR>` with the absolute path to the installed `youtube-summarizer` skill directory (either `<repo>/skills/youtube-summarizer` or `~/.gemini/config/skills/youtube-summarizer`).
3. **PDF Export Restriction**: Only course slides and TA slides (`*簡報.pdf`) should be PDFs; all notes, transcripts, homework guides, and TA notes must remain `.md` / `.html` / `.srt` / `.json`.
4. Always use `python` (not `py`) on Windows.
