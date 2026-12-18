# -*- coding: utf-8 -*-
"""
Reusable Deliverable Renderer for youtube-summarizer skill.
Subcommands:
  md          Convert Markdown notes/guides into responsive HTML with sticky TOC.
  transcript  Render polished chaptered transcript JSON into searchable HTML.
  ta-slides   Build 16:9 TA slides PDF (either cropped original slides or live-demo deck with screenshots)
              and verify exact PDF page count via pypdf.
"""
import argparse
import base64
import html
import json
import os
import re
import subprocess
import tempfile

from PIL import Image
from pypdf import PdfReader

THEMES = {
    "blue": "linear-gradient(135deg, #1e3a8a 0%, #2563eb 55%, #6d28d9 100%)",
    "teal": "linear-gradient(135deg, #065f46 0%, #0d9488 55%, #0284c7 100%)",
    "purple": "linear-gradient(135deg, #4c1d95 0%, #7c3aed 55%, #2563eb 100%)",
    "slate": "linear-gradient(135deg, #0f172a 0%, #1e40af 60%, #0d9488 100%)",
}

SHARED_CSS = """
:root {
  --bg: #f6f8fc; --surface: #ffffff; --ink: #1e293b; --muted: #526077;
  --border: #e2e8f0; --accent: #2563eb; --accent-soft: #eff6ff;
  --code-bg: #0f172a; --code-fg: #e2e8f0; --shadow: 0 8px 28px rgba(15, 23, 42, 0.06);
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body {
  margin: 0; background: var(--bg); color: var(--ink);
  font-family: "Microsoft JhengHei", "Noto Sans TC", "PingFang TC", system-ui, -apple-system, sans-serif;
  line-height: 1.78; font-size: 16px;
}
.hero { color: #fff; padding: 40px 24px 36px; }
.hero-inner { max-width: 1120px; margin: 0 auto; }
.hero .badge {
  display: inline-block; background: rgba(255,255,255,0.18);
  border: 1px solid rgba(255,255,255,0.28); padding: 4px 12px;
  border-radius: 999px; font-size: 13px; letter-spacing: 0.4px; margin-bottom: 12px;
}
.hero h1 { margin: 0 0 10px; font-size: clamp(24px, 3vw, 34px); line-height: 1.3; }
.hero p.subtitle { margin: 0; opacity: 0.92; font-size: 15.5px; }
.layout {
  max-width: 1120px; margin: 28px auto 64px; padding: 0 20px;
  display: grid; grid-template-columns: 260px minmax(0, 1fr); gap: 28px; align-items: start;
}
aside.toc {
  position: sticky; top: 20px; background: var(--surface); border: 1px solid var(--border);
  border-radius: 14px; padding: 18px 16px; box-shadow: var(--shadow);
  max-height: calc(100vh - 40px); overflow-y: auto;
}
aside.toc h3 {
  margin: 0 0 12px; font-size: 13px; text-transform: uppercase;
  letter-spacing: 0.8px; color: var(--muted);
}
aside.toc a {
  display: block; text-decoration: none; color: var(--ink); font-size: 14px;
  padding: 5px 8px; border-radius: 8px; line-height: 1.45; margin-bottom: 2px;
  transition: background 0.15s, color 0.15s;
}
aside.toc a.lvl-3 { padding-left: 18px; font-size: 13px; color: var(--muted); }
aside.toc a:hover { background: var(--accent-soft); color: var(--accent); }
main.content {
  background: var(--surface); border: 1px solid var(--border); border-radius: 16px;
  padding: 36px 40px; box-shadow: var(--shadow);
}
main.content h2 {
  margin: 32px 0 14px; padding-bottom: 8px; border-bottom: 2px solid var(--accent-soft);
  color: #1e3a8a; font-size: 22px;
}
main.content h2:first-child { margin-top: 0; }
main.content h3 { margin: 24px 0 10px; color: #0f172a; font-size: 18px; }
main.content p { margin: 0 0 14px; }
main.content ul, main.content ol { margin: 0 0 16px; padding-left: 24px; }
main.content li { margin-bottom: 6px; }
main.content li.sub-item { margin-left: 20px; list-style-type: circle; }
main.content ul.checklist { list-style: none; padding-left: 4px; }
main.content ul.checklist li label { display: flex; gap: 10px; align-items: flex-start; cursor: pointer; }
main.content ul.checklist input { margin-top: 5px; transform: scale(1.15); accent-color: var(--accent); }
main.content blockquote {
  margin: 16px 0 20px; padding: 14px 18px; background: var(--accent-soft);
  border-left: 4px solid var(--accent); border-radius: 0 10px 10px 0; color: #1e3a8a;
}
main.content blockquote p:last-child { margin-bottom: 0; }
main.content hr { border: none; border-top: 1px solid var(--border); margin: 28px 0; }
main.content code {
  background: #f1f5f9; color: #be123c; padding: 2px 6px; border-radius: 5px;
  font-family: Consolas, "Cascadia Code", monospace; font-size: 0.9em;
}
.code-wrap {
  margin: 16px 0 20px; background: var(--code-bg); border-radius: 12px;
  overflow: hidden; border: 1px solid #1e293b;
}
.code-lang {
  background: #1e293b; color: #94a3b8; font-size: 12px; padding: 5px 14px;
  font-family: Consolas, monospace; text-transform: uppercase;
}
.code-wrap pre { margin: 0; padding: 16px 18px; overflow-x: auto; line-height: 1.6; }
.code-wrap pre code { background: transparent; color: var(--code-fg); padding: 0; font-size: 14px; }
.math {
  font-family: "Cambria Math", "Times New Roman", Georgia, serif; font-style: italic;
  color: #1e3a8a; background: #f8fafc; padding: 1px 5px; border-radius: 4px;
}
.math-block {
  margin: 16px 0 20px; padding: 16px 20px; background: #f8fafc;
  border: 1px solid #cbd5e1; border-radius: 10px; text-align: center;
  font-size: 18px; overflow-x: auto;
}
.math-block .math { background: transparent; }
.table-wrap { overflow-x: auto; margin: 16px 0 22px; }
table { width: 100%; border-collapse: collapse; font-size: 14.5px; }
th, td { border: 1px solid var(--border); padding: 10px 13px; text-align: left; vertical-align: top; }
th { background: #f1f5f9; color: #0f172a; font-weight: 700; }
tbody tr:nth-child(even) { background: #f8fafc; }
.footer { text-align: center; color: var(--muted); font-size: 13px; margin-top: 24px; }
@media (max-width: 880px) {
  .layout { grid-template-columns: 1fr; }
  aside.toc { position: static; max-height: none; }
  main.content { padding: 24px 20px; }
}
"""


def inline_fmt(text: str) -> str:
    text = html.escape(text)
    code_tokens = []

    def repl_code(m):
        code_tokens.append(f"<code>{m.group(1)}</code>")
        return f"@@CODE{len(code_tokens) - 1}@@"

    text = re.sub(r"`([^`]+)`", repl_code, text)

    def repl_math(m):
        expr = m.group(1)
        reps = [
            (r"\mathbb{E}", "𝔼"), (r"\sum", "∑"), (r"\prod", "∏"), (r"\log", "log"),
            (r"\ln", "ln"), (r"\min", "min"), (r"\max", "max"), (r"\approx", "≈"),
            (r"\iff", "⇔"), (r"\to", "→"), (r"\sim", "~"), (r"\infty", "∞"),
            (r"\theta", "θ"), (r"\cos", "cos"), (r"\sin", "sin"), (r"\hat{y}", "ŷ"),
            (r"\|", "‖"), (r"\text{", ""),
        ]
        for a, b in reps:
            expr = expr.replace(a, b)
        expr = re.sub(r"\\frac\{([^}]+)\}\{([^}]+)\}", r"(\1 / \2)", expr)
        expr = re.sub(r"_\{([^}]+)\}", r"<sub>\1</sub>", expr)
        expr = re.sub(r"_([A-Za-z0-9])", r"<sub>\1</sub>", expr)
        expr = re.sub(r"\^\{([^}]+)\}", r"<sup>\1</sup>", expr)
        expr = re.sub(r"\^([0-9*])", r"<sup>\1</sup>", expr)
        expr = expr.replace("{", "").replace("}", "")
        return f'<span class="math">{expr}</span>'

    text = re.sub(r"\$([^$]+)\$", repl_math, text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", text)

    for idx, tok in enumerate(code_tokens):
        text = text.replace(f"@@CODE{idx}@@", tok)
    return text


def md_to_html(md_text: str):
    lines = md_text.splitlines()
    out, toc = [], []
    i, sec_id = 0, 0
    in_ul = in_ol = in_bq = False

    def close_lists():
        nonlocal in_ul, in_ol, in_bq
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False
        if in_bq:
            out.append("</blockquote>")
            in_bq = False

    while i < len(lines):
        line = lines[i]
        s = line.strip()

        if s.startswith("```"):
            close_lists()
            lang = s[3:].strip()
            code_lines = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            badge = f'<div class="code-lang">{html.escape(lang or "code")}</div>' if lang else ""
            out.append(f'<div class="code-wrap">{badge}<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre></div>')
            i += 1
            continue

        if s.startswith("$$") and s.endswith("$$") and len(s) > 4:
            close_lists()
            out.append(f'<div class="math-block">{inline_fmt("$" + s[2:-2] + "$")}</div>')
            i += 1
            continue

        if s == "---":
            close_lists()
            out.append("<hr>")
            i += 1
            continue

        if not s:
            close_lists()
            i += 1
            continue

        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:\-|]+\|\s*$", lines[i + 1]):
            close_lists()
            headers = [c.strip() for c in s.strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            t = ['<div class="table-wrap"><table><thead><tr>']
            t.extend(f"<th>{inline_fmt(h)}</th>" for h in headers)
            t.append("</tr></thead><tbody>")
            for r in rows:
                t.append("<tr>" + "".join(f"<td>{inline_fmt(c)}</td>" for c in r) + "</tr>")
            t.append("</tbody></table></div>")
            out.append("".join(t))
            continue

        m_h = re.match(r"^(#{1,4})\s+(.+)$", s)
        if m_h:
            close_lists()
            lvl = len(m_h.group(1))
            title_raw = m_h.group(2).strip()
            if lvl == 1:
                i += 1
                continue
            sec_id += 1
            anc = f"sec-{sec_id}"
            if lvl in (2, 3):
                toc.append((lvl, anc, re.sub(r"`|\*\*|\*", "", title_raw)))
            out.append(f'<h{lvl} id="{anc}">{inline_fmt(title_raw)}</h{lvl}>')
            i += 1
            continue

        if s.startswith(">"):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if not in_bq:
                out.append("<blockquote>")
                in_bq = True
            body = s[1:].strip()
            if body:
                out.append(f"<p>{inline_fmt(body)}</p>")
            i += 1
            continue

        m_chk = re.match(r"^[-*]\s+\[([ xX])\]\s+(.+)$", s)
        if m_chk:
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if in_bq:
                out.append("</blockquote>")
                in_bq = False
            if not in_ul:
                out.append('<ul class="checklist">')
                in_ul = True
            chk = "checked" if m_chk.group(1).lower() == "x" else ""
            out.append(f'<li><label><input type="checkbox" {chk}> <span>{inline_fmt(m_chk.group(2))}</span></label></li>')
            i += 1
            continue

        m_ul = re.match(r"^(\s*)[-*]\s+(.+)$", line)
        if m_ul:
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if in_bq:
                out.append("</blockquote>")
                in_bq = False
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            cls = ' class="sub-item"' if len(m_ul.group(1)) >= 2 else ""
            out.append(f"<li{cls}>{inline_fmt(m_ul.group(2))}</li>")
            i += 1
            continue

        m_ol = re.match(r"^(\s*)\d+\.\s+(.+)$", line)
        if m_ol:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if in_bq:
                out.append("</blockquote>")
                in_bq = False
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            out.append(f"<li>{inline_fmt(m_ol.group(2))}</li>")
            i += 1
            continue

        close_lists()
        out.append(f"<p>{inline_fmt(s)}</p>")
        i += 1

    close_lists()
    return "\n".join(out), toc


def render_md_html(md_path, out_html, badge, title, subtitle, theme="blue", footer="TAICA 生成式 AI 學習整理"):
    md_text = open(md_path, "r", encoding="utf-8").read()
    body_html, toc = md_to_html(md_text)
    toc_links = "\n".join(f'<a href="#{anc}" class="lvl-{lvl}">{html.escape(lbl)}</a>' for lvl, anc, lbl in toc)
    grad = THEMES.get(theme, THEMES["blue"])
    doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>{SHARED_CSS}\n.hero {{ background: {grad}; }}</style>
</head>
<body>
<header class="hero">
  <div class="hero-inner">
    <div class="badge">{html.escape(badge)}</div>
    <h1>{html.escape(title)}</h1>
    <p class="subtitle">{html.escape(subtitle)}</p>
  </div>
</header>
<div class="layout">
  <aside class="toc"><h3>快速目錄</h3>{toc_links}</aside>
  <main class="content">{body_html}<div class="footer">{html.escape(footer)}</div></main>
</div>
</body>
</html>"""
    os.makedirs(os.path.dirname(os.path.abspath(out_html)), exist_ok=True)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"Rendered HTML: {out_html} ({os.path.getsize(out_html):,} bytes)")


def render_transcript_html(chapters_json_path, out_html, title, badge="", subtitle="", srt_name=""):
    chapters = json.load(open(chapters_json_path, "r", encoding="utf-8"))
    if isinstance(chapters, dict):
        chapters = chapters.get("chapters", [])
    toc_items, cards = [], []
    for idx, ch in enumerate(chapters, 1):
        num = ch.get("index", idx)
        anc = f"ch-{num:02d}"
        t_str = ch.get("time", "")
        t_start = t_str.split("–")[0].split("-")[0].strip()
        ch_title = ch.get("title", f"Chapter {num}")
        tag = ch.get("tag", "課程段落")
        paras = ch.get("paragraphs", [])
        if isinstance(paras, str):
            paras = [p.strip() for p in paras.split("\n") if p.strip()]
        toc_items.append(f'<a href="#{anc}"><span class="toc-time">{html.escape(t_start)}</span> {html.escape(ch_title)}</a>')
        search_blob = f"{ch_title} {tag} {' '.join(paras)}".lower()
        p_html = "\n".join(f"<p>{html.escape(p)}</p>" for p in paras)
        cards.append(f"""
        <section class="chapter-card" id="{anc}" data-search="{html.escape(search_blob)}">
          <div class="chapter-meta">
            <span class="ch-num">CH {num:02d}</span>
            <span class="ch-time">{html.escape(t_str)}</span>
            <span class="ch-tag">{html.escape(tag)}</span>
          </div>
          <h2>{html.escape(ch_title)}</h2>
          {p_html}
        </section>""")

    extra_css = """
    .search-box { margin-bottom: 18px; }
    .search-box input {
      width: 100%; padding: 11px 15px; border-radius: 10px;
      border: 1px solid #cbd5e1; font-size: 15px; outline: none;
    }
    .search-box input:focus { border-color: #2563eb; box-shadow: 0 0 0 3px rgba(37,99,235,0.14); }
    .toc-time { font-family: Consolas, monospace; font-size: 11.5px; color: #2563eb; margin-right: 4px; }
    .chapter-card { padding: 22px 24px; border: 1px solid #e2e8f0; border-radius: 14px; margin-bottom: 18px; background: #fff; }
    .chapter-card h2 { border-bottom: none !important; margin: 8px 0 12px !important; padding: 0 !important; font-size: 20px !important; }
    .chapter-meta { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    .ch-num { background: #1e3a8a; color: #fff; font-size: 12px; font-weight: 700; padding: 2px 9px; border-radius: 999px; }
    .ch-time { font-family: Consolas, monospace; font-size: 13px; color: #475569; background: #f1f5f9; padding: 2px 9px; border-radius: 6px; }
    .ch-tag { font-size: 12px; color: #6d28d9; background: #f3e8ff; padding: 2px 9px; border-radius: 999px; font-weight: 600; }
    main.content { background: transparent; border: none; box-shadow: none; padding: 0; }
    """
    footer = f"分段逐字稿 · 完整時間軸字幕檔：{srt_name}" if srt_name else "分段精修逐字稿"
    doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} — 分段逐字稿</title>
<style>{SHARED_CSS}\n.hero {{ background: {THEMES['slate']}; }}\n{extra_css}</style>
</head>
<body>
<header class="hero">
  <div class="hero-inner">
    <div class="badge">{html.escape(badge or f'分段精修逐字稿 · 共 {len(chapters)} 章')}</div>
    <h1>{html.escape(title)}</h1>
    <p class="subtitle">{html.escape(subtitle or '依章節時間軸分段整理，已去除口語贅詞與雜訊並校正專有名詞')}</p>
  </div>
</header>
<div class="layout">
  <aside class="toc"><h3>章節導覽 ({len(chapters)})</h3>{"".join(toc_items)}</aside>
  <main class="content">
    <div class="search-box"><input type="search" id="q" placeholder="搜尋逐字稿關鍵字..."></div>
    {"".join(cards)}
    <div class="footer">{html.escape(footer)}</div>
  </main>
</div>
<script>
const input = document.getElementById('q');
const cards = [...document.querySelectorAll('.chapter-card')];
input.addEventListener('input', () => {{
  const kw = input.value.trim().toLowerCase();
  cards.forEach(c => {{ c.style.display = !kw || c.dataset.search.includes(kw) ? '' : 'none'; }});
}});
</script>
</body>
</html>"""
    os.makedirs(os.path.dirname(os.path.abspath(out_html)), exist_ok=True)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"Rendered transcript HTML: {out_html} ({os.path.getsize(out_html):,} bytes)")


def _image_to_data_uri(img_path, crop_box=None, quality=90):
    im = Image.open(img_path)
    if crop_box:
        im = im.crop(tuple(crop_box))
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
        tmp = tf.name
    try:
        im.convert("RGB").save(tmp, quality=quality)
        b64 = base64.b64encode(open(tmp, "rb").read()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _find_browser():
    for c in [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]:
        if os.path.exists(c):
            return c
    raise FileNotFoundError("Chrome or Edge not found.")


def render_ta_slides_pdf(spec_json_path, out_pdf, html_out=None):
    """
    Render 16:9 TA slides PDF from a JSON spec.
    Supported spec modes:
      1) {"mode": "image_slides", "crop": [x1,y1,x2,y2], "images": ["a.jpg", ...]}
      2) {"mode": "live_demo_deck", "footer": "...", "default_crop": [0,90,958,629], "slides": [...]}
         Each slide has type in {"cover", "two_col", "cards_3", "table"}.
    """
    spec = json.load(open(spec_json_path, "r", encoding="utf-8"))
    mode = spec.get("mode", "live_demo_deck")

    if mode == "image_slides":
        crop = spec.get("crop")
        imgs = spec.get("images", [])
        expected_pages = len(imgs)
        sections = []
        for p in imgs:
            uri = _image_to_data_uri(p, crop_box=crop)
            sections.append(f'<section class="slide img-slide"><img src="{uri}" alt="slide"></section>')
        slides_css = """
        @page { size: 1280px 720px; margin: 0; }
        * { box-sizing: border-box; }
        html, body { margin: 0; padding: 0; background: #000; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
        .slide.img-slide {
          width: 1280px; height: 720px; overflow: hidden; display: flex; align-items: center; justify-content: center;
          page-break-after: always; break-after: page; background: #000;
        }
        .slide.img-slide:last-child { page-break-after: auto; break-after: auto; }
        .slide.img-slide img { width: 100%; height: 100%; object-fit: contain; display: block; }
        """
        doc = f'<!DOCTYPE html><html><head><meta charset="utf-8"><style>{slides_css}</style></head><body>{"".join(sections)}</body></html>'
    else:
        slides = spec.get("slides", [])
        expected_pages = len(slides)
        footer_text = spec.get("footer", "TAICA 生成式 AI 助教課簡報")
        default_crop = spec.get("default_crop", [0, 90, 958, 629])
        sections = []

        for idx, sl in enumerate(slides, 1):
            st = sl.get("type", "two_col")
            if st == "cover":
                meta_boxes = "".join(
                    f'<div class="meta-box"><div class="k">{html.escape(k)}</div><div class="v">{html.escape(v)}</div></div>'
                    for k, v in sl.get("meta", [])
                )
                sections.append(f"""
                <section class="slide cover">
                  <div class="pill">{html.escape(sl.get("pill", ""))}</div>
                  <h1>{html.escape(sl.get("title", ""))}</h1>
                  <p class="sub">{html.escape(sl.get("subtitle", ""))}</p>
                  <div class="meta-grid">{meta_boxes}</div>
                </section>""")
            elif st == "two_col":
                bullets = "".join(f"<li>{inline_fmt(b)}</li>" for b in sl.get("bullets", []))
                code_blk = f'<div class="code">{html.escape(sl["code"])}</div>' if sl.get("code") else ""
                callout = ""
                if sl.get("callout"):
                    c_cls = sl.get("callout_type", "")
                    callout = f'<div class="callout {c_cls}">{inline_fmt(sl["callout"])}</div>'
                img_html = ""
                if sl.get("image"):
                    uri = _image_to_data_uri(sl["image"], crop_box=sl.get("crop", default_crop))
                    cap = html.escape(sl.get("caption", ""))
                    img_html = f'<div class="shot-box"><img src="{uri}" alt="demo"><div class="shot-cap">{cap}</div></div>'
                sections.append(f"""
                <section class="slide">
                  <div class="hdr">
                    <h2><span class="tag">{html.escape(sl.get("tag", ""))}</span>{html.escape(sl.get("title", ""))}</h2>
                    <span class="ts">{html.escape(sl.get("time", ""))}</span>
                  </div>
                  <div class="body-2col">
                    <div class="points"><ul>{bullets}</ul>{code_blk}{callout}</div>
                    {img_html}
                  </div>
                  <div class="ftr"><span>{html.escape(footer_text)}</span><span>{idx} / {expected_pages}</span></div>
                </section>""")
            elif st == "cards_3":
                cards = []
                for c in sl.get("cards", []):
                    bg = c.get("color", "#2563eb")
                    cards.append(f"""
                    <div class="card">
                      <div class="num" style="background:{bg};">{html.escape(c.get("icon", "•"))}</div>
                      <h3>{html.escape(c.get("title", ""))}</h3>
                      <p>{inline_fmt(c.get("body", ""))}</p>
                    </div>""")
                callout = f'<div class="callout" style="margin-top:22px;">{inline_fmt(sl["callout"])}</div>' if sl.get("callout") else ""
                sections.append(f"""
                <section class="slide">
                  <div class="hdr">
                    <h2><span class="tag">{html.escape(sl.get("tag", ""))}</span>{html.escape(sl.get("title", ""))}</h2>
                    <span class="ts">{html.escape(sl.get("time", ""))}</span>
                  </div>
                  <div class="cards-3">{"".join(cards)}</div>
                  {callout}
                  <div class="ftr"><span>{html.escape(footer_text)}</span><span>{idx} / {expected_pages}</span></div>
                </section>""")
            elif st == "table":
                ths = "".join(f"<th>{html.escape(h)}</th>" for h in sl.get("headers", []))
                trs = "".join(
                    "<tr>" + "".join(f"<td>{inline_fmt(cell)}</td>" for cell in row) + "</tr>"
                    for row in sl.get("rows", [])
                )
                sections.append(f"""
                <section class="slide">
                  <div class="hdr">
                    <h2><span class="tag">{html.escape(sl.get("tag", ""))}</span>{html.escape(sl.get("title", ""))}</h2>
                    <span class="ts">{html.escape(sl.get("time", ""))}</span>
                  </div>
                  <table class="tbl"><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>
                  <div class="ftr"><span>{html.escape(footer_text)}</span><span>{idx} / {expected_pages}</span></div>
                </section>""")

        deck_css = """
        @page { size: 1280px 720px; margin: 0; }
        * { box-sizing: border-box; }
        html, body { margin: 0; padding: 0; font-family: "Microsoft JhengHei", "Noto Sans TC", sans-serif; color: #1e293b; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
        .slide { width: 1280px; height: 720px; padding: 44px 56px 38px; position: relative; overflow: hidden; page-break-after: always; break-after: page; display: flex; flex-direction: column; background: #f8fafc; }
        .slide:last-child { page-break-after: auto; break-after: auto; }
        .slide.cover { background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 52%, #4f46e5 100%); color: #fff; justify-content: center; padding: 64px 80px; }
        .cover .pill { display: inline-block; background: rgba(255,255,255,0.16); border: 1px solid rgba(255,255,255,0.3); border-radius: 999px; padding: 7px 18px; font-size: 16px; margin-bottom: 22px; width: fit-content; }
        .cover h1 { font-size: 50px; line-height: 1.24; margin: 0 0 18px; }
        .cover .sub { font-size: 24px; opacity: 0.92; margin: 0 0 36px; line-height: 1.5; }
        .cover .meta-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 18px; max-width: 900px; }
        .cover .meta-box { background: rgba(255,255,255,0.11); border: 1px solid rgba(255,255,255,0.22); border-radius: 14px; padding: 16px 20px; }
        .cover .meta-box .k { font-size: 13px; opacity: 0.78; margin-bottom: 4px; }
        .cover .meta-box .v { font-size: 18px; font-weight: 700; }
        .hdr { display: flex; justify-content: space-between; align-items: baseline; border-bottom: 3px solid #2563eb; padding-bottom: 12px; margin-bottom: 24px; }
        .hdr .tag { font-size: 13px; font-weight: 700; color: #2563eb; background: #dbeafe; padding: 4px 12px; border-radius: 999px; margin-right: 12px; }
        .hdr h2 { margin: 0; font-size: 30px; color: #0f172a; display: flex; align-items: center; }
        .hdr .ts { font-family: Consolas, monospace; font-size: 15px; color: #64748b; }
        .body-2col { display: grid; grid-template-columns: 0.95fr 1.15fr; gap: 28px; flex: 1; align-items: center; }
        .points ul { margin: 0; padding-left: 22px; font-size: 19px; line-height: 1.65; }
        .points li { margin-bottom: 13px; }
        .points strong { color: #1e3a8a; }
        .points code, .card code, .tbl code { background: #e2e8f0; color: #be123c; padding: 2px 6px; border-radius: 5px; font-family: Consolas, monospace; font-size: 0.9em; }
        .callout { margin-top: 14px; padding: 13px 16px; border-radius: 12px; background: #eff6ff; border-left: 5px solid #2563eb; font-size: 16.5px; line-height: 1.55; }
        .callout.warn { background: #fef2f2; border-left-color: #dc2626; color: #7f1d1d; }
        .callout.good { background: #ecfdf5; border-left-color: #059669; color: #065f46; }
        .shot-box { background: #fff; border: 1px solid #cbd5e1; border-radius: 14px; padding: 10px; box-shadow: 0 8px 24px rgba(15,23,42,0.08); text-align: center; }
        .shot-box img { width: 100%; height: auto; max-height: 465px; object-fit: contain; border-radius: 8px; display: block; }
        .shot-cap { margin-top: 8px; font-size: 13.5px; color: #475569; }
        .code { background: #0f172a; color: #e2e8f0; border-radius: 12px; padding: 16px 20px; font-family: Consolas, monospace; font-size: 15.5px; line-height: 1.6; margin: 12px 0; white-space: pre; }
        .cards-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 22px; flex: 1; align-items: stretch; }
        .card { background: #fff; border: 1px solid #cbd5e1; border-radius: 16px; padding: 24px; box-shadow: 0 6px 18px rgba(15,23,42,0.05); display: flex; flex-direction: column; }
        .card .num { width: 38px; height: 38px; border-radius: 10px; color: #fff; display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: 18px; margin-bottom: 14px; }
        .card h3 { margin: 0 0 10px; font-size: 21px; color: #0f172a; }
        .card p { margin: 0; font-size: 17px; line-height: 1.6; color: #334155; }
        .tbl { width: 100%; border-collapse: collapse; font-size: 16.5px; background: #fff; border-radius: 12px; overflow: hidden; box-shadow: 0 4px 16px rgba(15,23,42,0.06); }
        .tbl th, .tbl td { border: 1px solid #e2e8f0; padding: 13px 16px; text-align: left; vertical-align: middle; }
        .tbl th { background: #1e3a8a; color: #fff; font-size: 17px; }
        .tbl tr:nth-child(even) td { background: #f8fafc; }
        .ftr { position: absolute; bottom: 14px; left: 56px; right: 56px; display: flex; justify-content: space-between; font-size: 13px; color: #64748b; }
        """
        doc = f'<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8"><style>{deck_css}</style></head><body>{"".join(sections)}</body></html>'

    tmp_html = html_out or os.path.join(tempfile.gettempdir(), "ta_slides_render.html")
    with open(tmp_html, "w", encoding="utf-8") as f:
        f.write(doc)

    os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)
    browser = _find_browser()
    cmd = [
        browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
        f"--print-to-pdf={os.path.abspath(out_pdf)}",
        "file:///" + os.path.abspath(tmp_html).replace("\\", "/"),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not os.path.exists(out_pdf):
        raise RuntimeError(f"PDF export failed: {res.stderr}")

    pages = len(PdfReader(out_pdf).pages)
    print(f"Exported TA slides PDF: {out_pdf} ({os.path.getsize(out_pdf):,} bytes, {pages} pages; expected {expected_pages})")
    if pages != expected_pages:
        raise RuntimeError(f"Page count mismatch! Got {pages}, expected {expected_pages} (check slide overflow).")


def main():
    p = argparse.ArgumentParser(description="Render HTML deliverables & 16:9 TA slides PDF")
    sub = p.add_subparsers(dest="cmd", required=True)

    pm = sub.add_parser("md", help="Convert Markdown file to responsive HTML")
    pm.add_argument("input_md")
    pm.add_argument("-o", "--output", required=True)
    pm.add_argument("--badge", default="課程重點整理")
    pm.add_argument("--title", required=True)
    pm.add_argument("--subtitle", default="")
    pm.add_argument("--theme", choices=list(THEMES.keys()), default="blue")
    pm.add_argument("--footer", default="TAICA 生成式 AI 學習整理")

    pt = sub.add_parser("transcript", help="Render chaptered transcript JSON to searchable HTML")
    pt.add_argument("input_json")
    pt.add_argument("-o", "--output", required=True)
    pt.add_argument("--title", required=True)
    pt.add_argument("--badge", default="")
    pt.add_argument("--subtitle", default="")
    pt.add_argument("--srt-name", default="")

    ps = sub.add_parser("ta-slides", help="Build 16:9 TA slides PDF from JSON spec")
    ps.add_argument("spec_json")
    ps.add_argument("-o", "--output", required=True)
    ps.add_argument("--html-out", default=None)

    args = p.parse_args()
    if args.cmd == "md":
        render_md_html(args.input_md, args.output, args.badge, args.title, args.subtitle, args.theme, args.footer)
    elif args.cmd == "transcript":
        render_transcript_html(args.input_json, args.output, args.title, args.badge, args.subtitle, args.srt_name)
    elif args.cmd == "ta-slides":
        render_ta_slides_pdf(args.spec_json, args.output, args.html_out)


if __name__ == "__main__":
    main()
