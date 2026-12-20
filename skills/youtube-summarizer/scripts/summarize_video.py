# -*- coding: utf-8 -*-
"""
YouTube & Local Lecture Video Summarizer CLI Tool (v2 — GPU Accelerated)
Subcommands:
  info           Extract metadata & chapters from local MP4 or YouTube URL
  audio          Extract/download 16kHz mono WAV (optional; transcribe now reads MP4 directly!)
  transcribe     Direct MP4/WAV transcription via faster-whisper CUDA (float16) / CPU (int8)
                 or parallel FFmpeg whisper fallback — ZERO intermediate WAV file needed!
  chapters-text  Group SRT by chapters, strip oral fillers & Whisper hallucination loops
  frames         Smart scene-change + cover-window frame extraction for TA/lightning talks
  clip           Losslessly clip teacher homework demo segment
  pdf            Export 16:9 HTML slides to PDF via headless Chrome/Edge (slides only)
"""
import argparse
import concurrent.futures
import csv
import ctypes
import glob
import json
import os
import re
import shutil
import site
import subprocess
import sys
import tempfile
import threading
import time

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESOURCES_DIR = os.path.join(SKILL_DIR, "resources")
DEFAULT_GGML_MODEL = os.path.join(RESOURCES_DIR, "ggml-base.bin")
DEFAULT_FW_TURBO = os.path.join(RESOURCES_DIR, "faster-whisper-large-v3-turbo")
DEFAULT_FW_BASE = os.path.join(RESOURCES_DIR, "faster-whisper-base")


def register_nvidia_dll_paths():
    """Register pip-installed NVIDIA CUDA 12 / cuDNN 9 DLL directories on Windows."""
    if os.name != "nt":
        return []
    added = []
    search_roots = []
    for sp in site.getsitepackages() + [site.getusersitepackages()]:
        if sp and os.path.isdir(sp):
            search_roots.append(os.path.join(sp, "nvidia", "*", "bin"))
    search_roots.append(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\*\bin")

    seen = set()
    cur_path = os.environ.get("PATH", "")
    path_parts = cur_path.split(os.pathsep) if cur_path else []

    for pat in search_roots:
        for d in glob.glob(pat):
            norm = os.path.normpath(d)
            if os.path.isdir(norm) and norm not in seen:
                seen.add(norm)
                try:
                    os.add_dll_directory(norm)
                except Exception:
                    pass
                if norm not in path_parts:
                    path_parts.insert(0, norm)
                added.append(norm)
    if added:
        os.environ["PATH"] = os.pathsep.join(path_parts)
    # Persist Blackwell / CUDA JIT compiled kernels when writable
    if "CUDA_CACHE_PATH" not in os.environ:
        cand = os.path.join(RESOURCES_DIR, "cuda_cache")
        if os.path.isdir(cand):
            os.environ["CUDA_CACHE_PATH"] = cand
    return added


def generate_base_slug(title, description="", folder_name=""):
    candidates = [folder_name, description, title]
    week_num = None
    for c in candidates:
        if not c:
            continue
        m = re.search(r"Week\s*(\d+)", c, re.IGNORECASE)
        if m:
            week_num = m.group(1)
            break

    clean_target = folder_name if folder_name and ("Week" in folder_name or "：" in folder_name) else title
    clean_topic = re.sub(r"【.*?】", "", clean_target)
    clean_topic = re.sub(r"\[.*?\]", "", clean_topic)
    clean_topic = re.sub(r"#?Week\s*\d+[\.\s：:]*", "", clean_topic, flags=re.IGNORECASE)
    clean_topic = re.sub(r"^\s*\d+[\.\s、：:]+", "", clean_topic)
    if "：" in clean_topic:
        clean_topic = clean_topic.split("：", 1)[-1]
    elif ":" in clean_topic:
        clean_topic = clean_topic.split(":", 1)[-1]
    clean_topic = re.sub(r'[\\/:*?"<>|#]', "", clean_topic).strip()
    slug = f"Week{week_num}_{clean_topic}" if week_num else clean_topic
    return re.sub(r"[\s_]+", "_", slug).strip("_")


def clean_filler_words(text):
    if not text:
        return ""
    fillers = [
        r"[嗯啊呃欸噢喔耶]+",
        r"那個那個",
        r"就是就是",
        r"然後然後",
        r"對對對",
        r"好好好",
        r"（字幕：.*?）",
        r"\(字幕：.*?\)",
        r"\(字幕:.*?\)",
    ]
    cleaned = text
    for f in fillers:
        cleaned = re.sub(f, "", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip()


def format_seconds(seconds):
    s = max(0, int(round(seconds)))
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def format_srt_ts(seconds):
    ms_total = max(0, int(round(seconds * 1000)))
    h = ms_total // 3600000
    m = (ms_total % 3600000) // 60000
    s = (ms_total % 60000) // 1000
    ms = ms_total % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_srt_ts(ts):
    parts = ts.replace(",", ".").split(":")
    return float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])


def parse_hms_to_sec(ts):
    if isinstance(ts, (int, float)):
        return float(ts)
    parts = [float(x) for x in str(ts).replace(",", ".").split(":")]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return parts[0]


def get_media_duration(media_path):
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", os.path.abspath(media_path)],
        capture_output=True, text=True, check=True,
    )
    return float(res.stdout.strip())


def get_local_video_info(video_path):
    abs_path = os.path.abspath(video_path)
    cmd = [
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", "-show_chapters", abs_path,
    ]
    probe = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
    fmt = probe.get("format", {})
    tags = fmt.get("tags", {})
    duration = float(fmt.get("duration", 0))
    folder_name = os.path.basename(os.path.dirname(abs_path))
    stem = os.path.splitext(os.path.basename(abs_path))[0]
    title = tags.get("title") or stem
    description = tags.get("comment") or tags.get("description") or ""
    uploader = tags.get("artist") or tags.get("uploader") or ""

    chapters = []
    for ch in probe.get("chapters", []):
        st, et = float(ch.get("start_time", 0)), float(ch.get("end_time", 0))
        chapters.append({
            "start_time": st,
            "end_time": et,
            "start_str": format_seconds(st),
            "end_str": format_seconds(et),
            "title": ch.get("tags", {}).get("title", f"Chapter {len(chapters) + 1}"),
        })

    vs = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), {})
    slide_links = re.findall(
        r"https?://[^\s]+(?:drive\.google|hackmd|github|notion|pdf|slides|yenlung\.me)[^\s]*",
        description, re.IGNORECASE,
    )
    return {
        "source_type": "local_file",
        "source_file": os.path.basename(abs_path),
        "title": title,
        "base_slug": generate_base_slug(title, description, folder_name),
        "uploader": uploader,
        "duration": round(duration, 2),
        "duration_str": format_seconds(duration),
        "resolution": f"{vs.get('width', '')}x{vs.get('height', '')}".strip("x"),
        "description": description,
        "chapters": chapters,
        "slide_links": slide_links,
    }


def get_video_info(source):
    if os.path.exists(source):
        return get_local_video_info(source)
    import yt_dlp
    with yt_dlp.YoutubeDL({"skip_download": True, "quiet": True}) as ydl:
        info = ydl.extract_info(source, download=False)
    title = info.get("title", "未命名影片")
    description = info.get("description", "")
    slide_links = re.findall(
        r"https?://[^\s]+(?:drive\.google|hackmd|github|notion|pdf|slides|yenlung\.me)[^\s]*",
        description, re.IGNORECASE,
    )
    return {
        "source_type": "youtube_url",
        "title": title,
        "base_slug": generate_base_slug(title, description),
        "uploader": info.get("uploader", ""),
        "duration": info.get("duration", 0),
        "duration_str": format_seconds(info.get("duration", 0)),
        "description": description,
        "chapters": info.get("chapters", []),
        "slide_links": slide_links,
        "webpage_url": info.get("webpage_url", source),
    }


def extract_or_download_audio(source, output_wav):
    os.makedirs(os.path.dirname(os.path.abspath(output_wav)), exist_ok=True)
    if os.path.exists(source):
        subprocess.run(
            ["ffmpeg", "-y", "-i", os.path.abspath(source), "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", output_wav],
            capture_output=True, check=True,
        )
        return output_wav
    import yt_dlp
    temp_prefix = output_wav + ".temp"
    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": temp_prefix + ".%(ext)s",
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "wav"}],
        "quiet": False,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([source])
    actual_temp = temp_prefix + ".wav"
    subprocess.run(["ffmpeg", "-y", "-i", actual_temp, "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", output_wav],
                   capture_output=True, check=True)
    try:
        os.remove(actual_temp)
    except OSError:
        pass
    return output_wav


def _is_break_chapter(title):
    t = (title or "").lower()
    return any(k in t for k in ("課間休息", "中場休息", "休息", "連線準備", "intermission", "break"))


def _build_active_intervals(total_dur, chapters_json=None):
    """Merge non-break chapter intervals; falls back to [(0, total_dur)]."""
    if chapters_json and os.path.exists(chapters_json):
        meta = json.load(open(chapters_json, encoding="utf-8"))
        chapters = meta.get("chapters", [])
        if chapters:
            intervals = []
            cur_s = cur_e = None
            for ch in chapters:
                if _is_break_chapter(ch.get("title", "")):
                    if cur_s is not None:
                        intervals.append((cur_s, cur_e))
                        cur_s = cur_e = None
                    continue
                st, et = float(ch.get("start_time", 0)), float(ch.get("end_time", 0))
                if cur_s is None:
                    cur_s, cur_e = st, et
                else:
                    cur_e = max(cur_e, et)
            if cur_s is not None:
                intervals.append((cur_s, cur_e))
            if intervals:
                return intervals
    return [(0.0, total_dur)]


def _decode_segment_f32(media_path, start_sec, end_sec):
    """Stream audio segment directly from MP4/WAV into float32 numpy array (ZERO temp WAV)."""
    import numpy as np
    cmd = [
        "ffmpeg", "-v", "error",
        "-ss", f"{start_sec:.3f}",
        "-to", f"{end_sec:.3f}",
        "-i", os.path.abspath(media_path),
        "-vn", "-ar", "16000", "-ac", "1", "-f", "f32le", "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=True)
    return np.frombuffer(proc.stdout, dtype=np.float32)


def _resolve_fw_model(model_arg):
    """Pick best available local faster-whisper model directory or model name."""
    if model_arg and os.path.isdir(model_arg):
        return model_arg
    if model_arg in ("auto", None, ""):
        if os.path.isdir(DEFAULT_FW_TURBO) and os.path.exists(os.path.join(DEFAULT_FW_TURBO, "model.bin")):
            return DEFAULT_FW_TURBO
        if os.path.isdir(DEFAULT_FW_BASE) and os.path.exists(os.path.join(DEFAULT_FW_BASE, "model.bin")):
            return DEFAULT_FW_BASE
        return "large-v3-turbo"
    if model_arg in ("turbo", "large-v3-turbo") and os.path.exists(os.path.join(DEFAULT_FW_TURBO, "model.bin")):
        return DEFAULT_FW_TURBO
    if model_arg == "base" and os.path.exists(os.path.join(DEFAULT_FW_BASE, "model.bin")):
        return DEFAULT_FW_BASE
    return model_arg


def transcribe_faster_whisper(
    media_path,
    output_srt,
    model_arg="auto",
    language="zh",
    chapters_json=None,
    device="auto",
    compute_type="auto",
    batch_size=16,
    initial_prompt="以下是繁體中文大學生成式AI課程錄音，包含英文專有名詞與數學術語。",
):
    """Direct MP4/WAV GPU-accelerated transcription with faster-whisper + BatchedInferencePipeline."""
    register_nvidia_dll_paths()
    import ctranslate2
    from faster_whisper import WhisperModel, BatchedInferencePipeline

    model_ref = _resolve_fw_model(model_arg)
    local_only = os.path.isdir(model_ref)
    has_cuda = ctranslate2.get_cuda_device_count() > 0

    candidates = []
    if device == "auto":
        if has_cuda:
            candidates.append(("cuda", "float16" if compute_type == "auto" else compute_type))
            candidates.append(("cuda", "int8_float16"))
        candidates.append(("cpu", "int8"))
    else:
        ct = ("float16" if device == "cuda" else "int8") if compute_type == "auto" else compute_type
        candidates.append((device, ct))

    model = None
    chosen = None
    last_err = None
    for dev, ct in candidates:
        try:
            t_ld = time.time()
            kwargs = {"device": dev, "compute_type": ct, "local_files_only": local_only}
            if dev == "cpu":
                kwargs["cpu_threads"] = os.cpu_count() or 8
            model = WhisperModel(model_ref, **kwargs)
            chosen = (dev, ct)
            print(f"Loaded faster-whisper ({os.path.basename(model_ref)}) on {dev}/{ct} in {time.time() - t_ld:.2f}s")
            break
        except Exception as e:
            last_err = e
            print(f"Warning: {dev}/{ct} init failed ({e}); trying fallback...")

    if model is None:
        raise RuntimeError(f"Failed to load faster-whisper: {last_err}")

    batched = BatchedInferencePipeline(model=model)
    total_dur = get_media_duration(media_path)
    intervals = _build_active_intervals(total_dur, chapters_json=chapters_json)
    print(f"Transcribing {len(intervals)} active interval(s) directly from {os.path.basename(media_path)} (zero temp WAV)...")

    all_entries = []
    t_all = time.time()
    for idx, (s, e) in enumerate(intervals, 1):
        # Cap memory per stream chunk to ~40 min (2400s ~ 153 MB float32)
        pos = s
        while pos < e - 0.5:
            nxt = min(pos + 2400.0, e)
            audio = _decode_segment_f32(media_path, pos, nxt)
            if len(audio) < 1600:
                pos = nxt
                continue
            t0 = time.time()
            try:
                segs, _ = batched.transcribe(
                    audio,
                    language=language,
                    batch_size=batch_size,
                    vad_filter=True,
                    initial_prompt=initial_prompt,
                    condition_on_previous_text=False,
                )
                seg_list = list(segs)
            except Exception as runtime_err:
                if chosen[0] == "cuda" and ("cublas" in str(runtime_err).lower() or "cudnn" in str(runtime_err).lower()):
                    print(f"CUDA runtime DLL error ({runtime_err}); switching cleanly to CPU int8...")
                    model = WhisperModel(model_ref, device="cpu", compute_type="int8",
                                         cpu_threads=os.cpu_count() or 8, local_files_only=local_only)
                    batched = BatchedInferencePipeline(model=model)
                    chosen = ("cpu", "int8")
                    segs, _ = batched.transcribe(
                        audio, language=language, batch_size=batch_size, vad_filter=True,
                        initial_prompt=initial_prompt, condition_on_previous_text=False,
                    )
                    seg_list = list(segs)
                else:
                    raise
            dt = time.time() - t0
            span = nxt - pos
            print(f"  Segment {idx} [{format_seconds(pos)}–{format_seconds(nxt)}] ({span:.0f}s) -> {dt:.1f}s (x{span / max(dt, 0.01):.1f}, {len(seg_list)} segs)")
            for seg in seg_list:
                txt = seg.text.strip()
                if txt:
                    all_entries.append((pos + seg.start, pos + seg.end, txt))
            pos = nxt

    os.makedirs(os.path.dirname(os.path.abspath(output_srt)), exist_ok=True)
    blocks = [
        f"{i}\n{format_srt_ts(st)} --> {format_srt_ts(et)}\n{txt}"
        for i, (st, et, txt) in enumerate(all_entries, 1)
    ]
    with open(output_srt, "w", encoding="utf-8") as f:
        f.write("\n\n".join(blocks) + "\n")
    tot_dt = time.time() - t_all
    active_sec = sum(e - s for s, e in intervals)
    print(f"DONE ({chosen[0]}/{chosen[1]}): {len(all_entries)} SRT entries in {tot_dt:.1f}s (overall x{active_sec / max(tot_dt, 0.01):.1f}) -> {output_srt}")
    return output_srt


def _escape_ffmpeg_path(p):
    p = os.path.abspath(p).replace("\\", "/")
    if len(p) >= 2 and p[1] == ":":
        p = p[0] + "\\:" + p[2:]
    return p


def transcribe_ffmpeg_parallel(media_path, output_srt, model_path=DEFAULT_GGML_MODEL, language="zh", workers=4, queue_sec=25, chapters_json=None, chunk_len=1100):
    """Fallback parallel FFmpeg whisper.cpp transcription (reads MP4/WAV directly!)."""
    if not os.path.exists(model_path):
        raise FileNotFoundError(f"GGML model not found: {model_path}")
    total_dur = get_media_duration(media_path)
    intervals = _build_active_intervals(total_dur, chapters_json=chapters_json)
    chunks = []
    for s, e in intervals:
        pos = s
        while pos < e - 1.0:
            nxt = min(pos + chunk_len, e)
            chunks.append((pos, nxt))
            pos = nxt

    tmp_dir = tempfile.mkdtemp(prefix="ff_whisper_")
    model_esc = _escape_ffmpeg_path(model_path)

    def _run(i, s, e):
        out = os.path.join(tmp_dir, f"c_{i:02d}.srt")
        srt_esc = _escape_ffmpeg_path(out)
        cmd = [
            "ffmpeg", "-y", "-ss", f"{s:.3f}", "-to", f"{e:.3f}", "-i", os.path.abspath(media_path),
            "-vn", "-ar", "16000", "-ac", "1",
            "-af", f"whisper=model='{model_esc}':language={language}:queue={queue_sec}:format=srt:destination='{srt_esc}'",
            "-f", "null", "-",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not os.path.exists(out):
            raise RuntimeError(f"Chunk {i} failed: {res.stderr[-300:]}")
        return i, s, out

    try:
        res_list = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            for fut in concurrent.futures.as_completed([ex.submit(_run, i, s, e) for i, (s, e) in enumerate(chunks)]):
                res_list.append(fut.result())
        res_list.sort(key=lambda x: x[0])
        merged, seq = [], 1
        for _, offset, sf in res_list:
            raw = open(sf, encoding="utf-8", errors="ignore").read().strip()
            for blk in re.split(r"\r?\n\s*\r?\n", raw):
                lines = [l.strip() for l in blk.splitlines() if l.strip()]
                if len(lines) < 2:
                    continue
                ti = 1 if "-->" in lines[1] else 0
                m = re.search(r"(\d{2}:\d{2}:\d{2}[,\.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,\.]\d{3})", lines[ti])
                if not m:
                    continue
                txt = "\n".join(lines[ti + 1:]).strip()
                if txt:
                    merged.append(f"{seq}\n{format_srt_ts(parse_srt_ts(m.group(1)) + offset)} --> {format_srt_ts(parse_srt_ts(m.group(2)) + offset)}\n{txt}")
                    seq += 1
        os.makedirs(os.path.dirname(os.path.abspath(output_srt)), exist_ok=True)
        with open(output_srt, "w", encoding="utf-8") as f:
            f.write("\n\n".join(merged) + "\n")
        return output_srt
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def parse_srt(srt_path):
    if not os.path.exists(srt_path):
        return []
    raw = open(srt_path, encoding="utf-8", errors="ignore").read().strip()
    entries = []
    for blk in re.split(r"\r?\n\s*\r?\n", raw):
        lines = [l.strip() for l in blk.splitlines() if l.strip()]
        if len(lines) < 2:
            continue
        ti = 1 if "-->" in lines[1] else 0
        m = re.search(r"(\d{2}:\d{2}:\d{2}[,\.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,\.]\d{3})", lines[ti])
        if m:
            txt = clean_filler_words(" ".join(lines[ti + 1:]))
            if txt:
                entries.append({
                    "start_sec": parse_srt_ts(m.group(1)),
                    "end_sec": parse_srt_ts(m.group(2)),
                    "start": m.group(1),
                    "end": m.group(2),
                    "text": txt,
                })
    return entries


def strip_hallucination_loops(texts):
    """Remove Whisper echo/music hallucination loops (repeated consecutive or alternating lines)."""
    cleaned = []
    recent = []
    for t in texts:
        norm = re.sub(r"[\s，。！？,.!?]+", "", t)
        if not norm:
            continue
        # Drop if same normalized line appeared >= 2 times in the last 6 lines
        if recent[-6:].count(norm) >= 2:
            continue
        # Drop if same line immediately repeated
        if recent and recent[-1] == norm:
            continue
        cleaned.append(t)
        recent.append(norm)
    return cleaned


def export_chapters_text(srt_path, meta_json_path, out_txt):
    """Group SRT into clean chaptered plain text with hallucination-loop removal."""
    entries = parse_srt(srt_path)
    chapters = []
    if meta_json_path and os.path.exists(meta_json_path):
        chapters = json.load(open(meta_json_path, encoding="utf-8")).get("chapters", [])

    lines_out = []
    if chapters:
        for i, ch in enumerate(chapters, 1):
            st, et = float(ch["start_time"]), float(ch["end_time"])
            raw_texts = [e["text"] for e in entries if st <= e["start_sec"] < et]
            texts = strip_hallucination_loops(raw_texts)
            body = " ".join(texts)
            lines_out.append(f"=== [{i:02d}] {format_seconds(st)} - {format_seconds(et)} | {ch['title']} ({len(body)} chars) ===")
            lines_out.append(body if body else "(無語音 / 休息段)")
            lines_out.append("")
    else:
        # Group by 5-minute blocks
        max_sec = max((e["end_sec"] for e in entries), default=0)
        idx = 1
        pos = 0.0
        while pos < max_sec:
            nxt = pos + 300.0
            texts = strip_hallucination_loops([e["text"] for e in entries if pos <= e["start_sec"] < nxt])
            body = " ".join(texts)
            if body:
                lines_out.append(f"=== [{idx:02d}] {format_seconds(pos)} - {format_seconds(nxt)} ({len(body)} chars) ===")
                lines_out.append(body)
                lines_out.append("")
                idx += 1
            pos = nxt

    os.makedirs(os.path.dirname(os.path.abspath(out_txt)), exist_ok=True)
    with open(out_txt, "w", encoding="utf-8") as f:
        f.write("\n".join(lines_out))
    print(f"Wrote compact chaptered transcript: {out_txt} ({os.path.getsize(out_txt):,} bytes)")
    return out_txt


def extract_smart_frames(video_path, start_ts, end_ts, out_dir, cover_sec=60, cover_step=8, interval=15, scene_thresh=0.08):
    """
    Extract smart non-redundant frames:
    - First `cover_sec` seconds: 1 frame every `cover_step` seconds (never miss title/cover slides!)
    - Full range: scene-change frames (gt(scene, scene_thresh)) OR sparse fallback every `interval` seconds.
    """
    os.makedirs(out_dir, exist_ok=True)
    s_sec = parse_hms_to_sec(start_ts)
    e_sec = parse_hms_to_sec(end_ts)
    abs_v = os.path.abspath(video_path)

    # 1. Cover window frames (dense)
    cover_end = min(s_sec + cover_sec, e_sec)
    if cover_end > s_sec:
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-ss", f"{s_sec:.2f}", "-to", f"{cover_end:.2f}", "-i", abs_v,
            "-vf", f"fps=1/{cover_step}",
            os.path.join(out_dir, "cover_%03d.png"),
        ], check=True)

    # 2. Scene-change + sparse periodic frames across entire range
    vf_expr = f"select='gt(scene,{scene_thresh})+isnan(prev_selected_t)+gte(t-prev_selected_t,{interval})'"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-ss", f"{s_sec:.2f}", "-to", f"{e_sec:.2f}", "-i", abs_v,
        "-vf", vf_expr, "-fps_mode", "vfr",
        os.path.join(out_dir, "scene_%04d.png"),
    ], check=True)

    files = sorted(os.listdir(out_dir))
    print(f"Extracted {len(files)} smart frames ({start_ts} – {end_ts}) -> {out_dir}")
    return files


def clip_video_lossless(video_path, start_ts, end_ts, output_mp4):
    os.makedirs(os.path.dirname(os.path.abspath(output_mp4)), exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-ss", start_ts, "-to", end_ts, "-i", os.path.abspath(video_path), "-c", "copy", output_mp4],
        capture_output=True, check=True,
    )
    print(f"Clipped {start_ts} -> {end_ts} saved to {output_mp4} ({os.path.getsize(output_mp4):,} bytes)")
    return output_mp4


class ResourceMonitor:
    """Background system telemetry sampler (CPU, RAM, GPU, temperature) -> CSV."""

    def __init__(self, csv_path, interval=2.0):
        self.csv_path = os.path.abspath(csv_path)
        self.interval = max(0.5, float(interval))
        self._stop = threading.Event()
        self._thread = None
        self._prev_cpu_times = None
        self._samples = []
        self._psutil = None
        try:
            import psutil
            self._psutil = psutil
            self._psutil.cpu_percent(interval=None)
        except Exception:
            pass

    def _read_cpu_ram_windows(self):
        cpu_pct = ""
        ram_used_gb = ""
        ram_total_gb = ""
        ram_pct = ""
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            mem = MEMORYSTATUSEX()
            mem.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                total = mem.ullTotalPhys / (1024 ** 3)
                used = (mem.ullTotalPhys - mem.ullAvailPhys) / (1024 ** 3)
                ram_used_gb = round(used, 2)
                ram_total_gb = round(total, 2)
                ram_pct = round(float(mem.dwMemoryLoad), 1)
        except Exception:
            pass

        try:
            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]
            idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
            if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                def _to_int(ft):
                    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime
                cur = (_to_int(idle), _to_int(kernel), _to_int(user))
                if self._prev_cpu_times is not None:
                    d_idle = cur[0] - self._prev_cpu_times[0]
                    d_total = (cur[1] - self._prev_cpu_times[1]) + (cur[2] - self._prev_cpu_times[2])
                    if d_total > 0:
                        cpu_pct = round(max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0)), 1)
                self._prev_cpu_times = cur
        except Exception:
            pass
        return cpu_pct, ram_used_gb, ram_total_gb, ram_pct

    def _read_cpu_ram(self):
        if self._psutil is not None:
            try:
                cpu_pct = round(self._psutil.cpu_percent(interval=None), 1)
                vm = self._psutil.virtual_memory()
                return cpu_pct, round(vm.used / (1024 ** 3), 2), round(vm.total / (1024 ** 3), 2), round(vm.percent, 1)
            except Exception:
                pass
        if os.name == "nt":
            return self._read_cpu_ram_windows()
        return "", "", "", ""

    def _read_gpu(self):
        try:
            res = subprocess.run(
                ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2,
            )
            if res.returncode == 0 and res.stdout.strip():
                parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
                if len(parts) >= 4:
                    return (
                        round(float(parts[0]), 1),
                        round(float(parts[1]), 1),
                        round(float(parts[2]), 1),
                        round(float(parts[3]), 1),
                    )
        except Exception:
            pass
        return "", "", "", ""

    def _read_cpu_temp(self):
        if self._psutil is not None and hasattr(self._psutil, "sensors_temperatures"):
            try:
                temps = self._psutil.sensors_temperatures() or {}
                for key in ("coretemp", "k10temp", "cpu_thermal", "acpitz"):
                    if key in temps and temps[key]:
                        return round(temps[key][0].current, 1)
            except Exception:
                pass
        return ""

    def _run(self):
        os.makedirs(os.path.dirname(self.csv_path), exist_ok=True)
        t0 = time.time()
        if os.name == "nt" and self._psutil is None:
            # Prime Windows GetSystemTimes baseline
            self._read_cpu_ram_windows()
            time.sleep(0.2)

        with open(self.csv_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow([
                "timestamp", "elapsed_sec", "cpu_percent",
                "ram_used_gb", "ram_total_gb", "ram_percent",
                "gpu_util_percent", "gpu_mem_used_mb", "gpu_mem_total_mb",
                "gpu_temp_c", "cpu_temp_c",
            ])
            while not self._stop.is_set():
                now_str = time.strftime("%Y-%m-%d %H:%M:%S")
                elapsed = round(time.time() - t0, 1)
                cpu_pct, ram_used, ram_total, ram_pct = self._read_cpu_ram()
                gpu_util, gpu_mem_used, gpu_mem_total, gpu_temp = self._read_gpu()
                cpu_temp = self._read_cpu_temp()
                row = [
                    now_str, elapsed, cpu_pct,
                    ram_used, ram_total, ram_pct,
                    gpu_util, gpu_mem_used, gpu_mem_total,
                    gpu_temp, cpu_temp,
                ]
                writer.writerow(row)
                f.flush()
                self._samples.append(row)
                self._stop.wait(self.interval)

    def __enter__(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self._samples:
            cpus = [r[2] for r in self._samples if isinstance(r[2], (int, float))]
            rams = [r[5] for r in self._samples if isinstance(r[5], (int, float))]
            gpus = [r[6] for r in self._samples if isinstance(r[6], (int, float))]
            temps = [r[9] for r in self._samples if isinstance(r[9], (int, float))]
            parts = []
            if cpus:
                parts.append(f"CPU avg/max={sum(cpus)/len(cpus):.1f}%/{max(cpus):.1f}%")
            if rams:
                parts.append(f"RAM max={max(rams):.1f}%")
            if gpus:
                parts.append(f"GPU avg/max={sum(gpus)/len(gpus):.1f}%/{max(gpus):.1f}%")
            if temps:
                parts.append(f"GPU Temp avg/max={sum(temps)/len(temps):.1f}/{max(temps):.1f}°C")
            summary = " | ".join(parts)
            print(f"Telemetry ({len(self._samples)} samples): {summary} -> {self.csv_path}")


def export_pdf_via_chrome(html_path, output_pdf):
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    browser = next((c for c in candidates if os.path.exists(c)), None)
    if not browser:
        raise FileNotFoundError("Chrome or Edge not found.")
    file_url = "file:///" + os.path.abspath(html_path).replace("\\", "/")
    res = subprocess.run(
        [browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={output_pdf}", file_url],
        capture_output=True, text=True,
    )
    if os.path.exists(output_pdf) and os.path.getsize(output_pdf) > 0:
        print(f"PDF saved: {output_pdf} ({os.path.getsize(output_pdf):,} bytes)")
        return output_pdf
    raise RuntimeError(f"PDF export failed: {res.stderr}")


def main():
    parser = argparse.ArgumentParser(description="YouTube & Local Lecture Summarizer CLI (v2 GPU)")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_info = sub.add_parser("info", help="Extract metadata & chapters from local MP4 or YouTube URL")
    p_info.add_argument("source")
    p_info.add_argument("--output", "-o")

    p_audio = sub.add_parser("audio", help="Extract/download 16kHz mono WAV (optional)")
    p_audio.add_argument("source")
    p_audio.add_argument("--output", "-o", required=True)

    p_tr = sub.add_parser("transcribe", help="Direct MP4/WAV GPU-accelerated transcription")
    p_tr.add_argument("media", help="Input local MP4/MKV/WAV path (no temp WAV needed!)")
    p_tr.add_argument("--output", "-o", required=True)
    p_tr.add_argument("--engine", choices=["auto", "faster-whisper", "ffmpeg"], default="auto")
    p_tr.add_argument("--model", "-m", default="auto", help="auto | large-v3-turbo | base | path")
    p_tr.add_argument("--language", "-l", default="zh")
    p_tr.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    p_tr.add_argument("--compute-type", default="auto")
    p_tr.add_argument("--batch-size", type=int, default=16)
    p_tr.add_argument("--chapters", "-c", help="Metadata JSON to auto-skip break chapters")
    p_tr.add_argument("--workers", "-w", type=int, default=4, help="FFmpeg fallback workers")
    p_tr.add_argument("--queue", "-q", type=int, default=25, help="FFmpeg fallback queue sec")
    p_tr.add_argument("--monitor-csv", help="Save CPU/GPU/RAM/temp telemetry CSV (default: <srt_stem>_系統監控.csv)")
    p_tr.add_argument("--monitor-interval", type=float, default=2.0, help="Telemetry sampling interval in seconds (default: 2.0)")
    p_tr.add_argument("--no-monitor", action="store_true", help="Disable hardware telemetry CSV logging")
    p_tr.add_argument("--no-plot", action="store_true", help="Skip auto-generating interactive HTML chart from telemetry CSV")

    p_ct = sub.add_parser("chapters-text", help="Group SRT by chapters and remove hallucination loops")
    p_ct.add_argument("srt")
    p_ct.add_argument("--meta", "-m", help="Metadata JSON with chapters")
    p_ct.add_argument("--output", "-o", required=True)

    p_fr = sub.add_parser("frames", help="Smart scene-change + cover-window frame extraction")
    p_fr.add_argument("video")
    p_fr.add_argument("--start", required=True)
    p_fr.add_argument("--end", required=True)
    p_fr.add_argument("--output", "-o", required=True, help="Output directory")
    p_fr.add_argument("--cover-sec", type=int, default=60)
    p_fr.add_argument("--cover-step", type=int, default=8)
    p_fr.add_argument("--interval", type=int, default=15)
    p_fr.add_argument("--scene", type=float, default=0.08)

    p_clip = sub.add_parser("clip", help="Losslessly clip demo segment from local MP4")
    p_clip.add_argument("video")
    p_clip.add_argument("--start", required=True)
    p_clip.add_argument("--end", required=True)
    p_clip.add_argument("--output", "-o", required=True)

    p_pdf = sub.add_parser("pdf", help="Export HTML slides to PDF via headless Chrome/Edge")
    p_pdf.add_argument("html")
    p_pdf.add_argument("--output", "-o", required=True)

    p_plt = sub.add_parser("plot-telemetry", help="Plot one or more *_系統監控.csv files to interactive HTML charts")
    p_plt.add_argument("csv_files", nargs="+", help="One or more telemetry CSV files")
    p_plt.add_argument("--output", "-o", help="Output HTML path (default: <first_csv_stem>.html)")
    p_plt.add_argument("--title", "-t", help="Custom report title")

    p_live = sub.add_parser("live-monitor", help="Launch localhost Task-Manager-style real-time browser dashboard")
    p_live.add_argument("--port", "-p", type=int, default=8765, help="Localhost port (default: 8765)")
    p_live.add_argument("--interval", "-i", type=float, default=1.0, help="Refresh interval in seconds (default: 1.0)")
    p_live.add_argument("--record", "-r", help="Auto-start CSV recording to this path")
    p_live.add_argument("--out-dir", help="Default directory for UI one-click CSV recordings")
    p_live.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")

    args = parser.parse_args()
    if args.subcommand == "info":
        info = get_video_info(args.source)
        if args.output:
            os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
            with open(args.output, "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False, indent=2)
            print(f"Saved metadata to {args.output}")
        else:
            print(json.dumps(info, ensure_ascii=False, indent=2))
    elif args.subcommand == "audio":
        extract_or_download_audio(args.source, args.output)
    elif args.subcommand == "transcribe":
        csv_path = None
        if not args.no_monitor:
            if args.monitor_csv:
                csv_path = args.monitor_csv
            else:
                stem, _ = os.path.splitext(os.path.abspath(args.output))
                csv_path = f"{stem}_系統監控.csv"

        def _do_transcribe():
            if args.engine == "ffmpeg":
                mpath = DEFAULT_GGML_MODEL if args.model == "auto" else args.model
                transcribe_ffmpeg_parallel(args.media, args.output, mpath, args.language, args.workers, args.queue, args.chapters)
            else:
                try:
                    transcribe_faster_whisper(
                        args.media, args.output, args.model, args.language,
                        args.chapters, args.device, args.compute_type, args.batch_size,
                    )
                except Exception as e:
                    if args.engine == "faster-whisper":
                        raise
                    print(f"faster-whisper failed ({e}); falling back to parallel FFmpeg Whisper...")
                    transcribe_ffmpeg_parallel(args.media, args.output, DEFAULT_GGML_MODEL, args.language, args.workers, args.queue, args.chapters)

        if csv_path:
            with ResourceMonitor(csv_path, interval=args.monitor_interval):
                _do_transcribe()
            if not args.no_plot and os.path.exists(csv_path):
                try:
                    script_dir = os.path.dirname(os.path.abspath(__file__))
                    if script_dir not in sys.path:
                        sys.path.insert(0, script_dir)
                    from plot_telemetry import render_telemetry_html
                    render_telemetry_html([csv_path])
                except Exception as e:
                    print(f"Warning: failed to render telemetry HTML chart ({e})")
        else:
            _do_transcribe()
    elif args.subcommand == "chapters-text":
        export_chapters_text(args.srt, args.meta, args.output)
    elif args.subcommand == "frames":
        extract_smart_frames(args.video, args.start, args.end, args.output, args.cover_sec, args.cover_step, args.interval, args.scene)
    elif args.subcommand == "clip":
        clip_video_lossless(args.video, args.start, args.end, args.output)
    elif args.subcommand == "pdf":
        export_pdf_via_chrome(args.html, args.output)
    elif args.subcommand == "plot-telemetry":
        script_dir = os.path.dirname(os.path.abspath(__file__))
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        from plot_telemetry import render_telemetry_html
        render_telemetry_html(args.csv_files, args.output, args.title)
    elif args.subcommand == "live-monitor":
        script_dir = os.path.dirname(os.path.abspath(__file__))
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        from live_monitor import run_live_monitor
        run_live_monitor(
            port=args.port,
            interval=args.interval,
            record_csv=args.record,
            open_browser=not args.no_browser,
            out_dir=args.out_dir,
        )


if __name__ == "__main__":
    main()
