# -*- coding: utf-8 -*-
"""
Interactive Hardware Telemetry Plotter (zero external dependencies)

Reads one or more `*_系統監控.csv` files produced by `summarize_video.py transcribe`
and generates a self-contained, offline interactive HTML dashboard with:
  - Synchronized interactive charts (CPU/RAM/GPU %, Temperature °C, VRAM MB)
  - Hover crosshair & exact timestamp tooltip
  - Clickable legend toggles & dark/light theme switch
  - Automatic bottleneck diagnostic hints
  - Multi-run comparison table & switcher when multiple CSVs are provided

Usage:
  python plot_telemetry.py run1_系統監控.csv
  python plot_telemetry.py run1_系統監控.csv -o report.html --title "Week 11 GPU 轉錄監控"
  python plot_telemetry.py base_系統監控.csv turbo_系統監控.csv -o compare.html
"""
import argparse
import csv
import html
import json
import os
import sys


def _parse_float(val):
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.upper() == "N/A":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def load_telemetry_csv(csv_path):
    abs_path = os.path.abspath(csv_path)
    label = os.path.splitext(os.path.basename(abs_path))[0]
    rows = []
    with open(abs_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            rows.append({
                "timestamp": (r.get("timestamp") or "").strip(),
                "elapsed_sec": _parse_float(r.get("elapsed_sec")) or 0.0,
                "cpu_percent": _parse_float(r.get("cpu_percent")),
                "ram_used_gb": _parse_float(r.get("ram_used_gb")),
                "ram_total_gb": _parse_float(r.get("ram_total_gb")),
                "ram_percent": _parse_float(r.get("ram_percent")),
                "gpu_util_percent": _parse_float(r.get("gpu_util_percent")),
                "gpu_mem_used_mb": _parse_float(r.get("gpu_mem_used_mb")),
                "gpu_mem_total_mb": _parse_float(r.get("gpu_mem_total_mb")),
                "gpu_temp_c": _parse_float(r.get("gpu_temp_c")),
                "cpu_temp_c": _parse_float(r.get("cpu_temp_c")),
            })
    if not rows:
        raise ValueError(f"CSV has no data rows: {csv_path}")

    def _stats(key):
        vals = [x[key] for x in rows if x[key] is not None]
        if not vals:
            return None
        return {
            "avg": round(sum(vals) / len(vals), 1),
            "max": round(max(vals), 1),
            "min": round(min(vals), 1),
        }

    duration_sec = round(max(r["elapsed_sec"] for r in rows), 1)
    ram_total = next((r["ram_total_gb"] for r in rows if r["ram_total_gb"] is not None), None)
    vram_total = next((r["gpu_mem_total_mb"] for r in rows if r["gpu_mem_total_mb"] is not None), None)

    stats = {
        "samples": len(rows),
        "duration_sec": duration_sec,
        "cpu": _stats("cpu_percent"),
        "ram_pct": _stats("ram_percent"),
        "ram_gb": _stats("ram_used_gb"),
        "ram_total_gb": ram_total,
        "gpu": _stats("gpu_util_percent"),
        "vram_mb": _stats("gpu_mem_used_mb"),
        "vram_total_mb": vram_total,
        "gpu_temp": _stats("gpu_temp_c"),
        "cpu_temp": _stats("cpu_temp_c"),
    }

    # Generate concise bottleneck hints
    hints = []
    if stats["gpu"] and stats["gpu"]["avg"] >= 65:
        hints.append({"level": "good", "text": f"GPU 利用率良好（平均 {stats['gpu']['avg']}%、峰值 {stats['gpu']['max']}%），轉錄有效吃滿 CUDA 加速。"})
    elif stats["cpu"] and stats["cpu"]["avg"] >= 70 and (not stats["gpu"] or stats["gpu"]["avg"] < 15):
        hints.append({"level": "warn", "text": f"目前為 CPU 瓶頸（CPU 平均 {stats['cpu']['avg']}%、GPU 平均 {stats['gpu']['avg'] if stats['gpu'] else 0}%），確認是否為純 CPU 模式或受限於音訊解碼。"})
    if stats["gpu_temp"] and stats["gpu_temp"]["max"] >= 85:
        hints.append({"level": "alert", "text": f"GPU 最高溫達 {stats['gpu_temp']['max']}°C，已接近溫控降頻門檻，建議改善散熱或降低 batch size。"})
    elif stats["gpu_temp"]:
        hints.append({"level": "good", "text": f"GPU 溫度控制穩定（平均 {stats['gpu_temp']['avg']}°C、最高 {stats['gpu_temp']['max']}°C）。"})
    if stats["vram_mb"] and vram_total and vram_total > 0:
        vram_ratio = stats["vram_mb"]["max"] / vram_total * 100
        if vram_ratio >= 90:
            hints.append({"level": "alert", "text": f"VRAM 峰值達 {stats['vram_mb']['max']:.0f} / {vram_total:.0f} MB（{vram_ratio:.1f}%），接近爆顯存邊緣，長片建議改用 int8_float16 或較小模型。"})
    if stats["ram_pct"] and stats["ram_pct"]["max"] >= 90:
        hints.append({"level": "warn", "text": f"系統記憶體峰值達 {stats['ram_pct']['max']}%，建議關閉其他高耗記憶體程式。"})
    if not hints:
        hints.append({"level": "info", "text": "硬體負載平穩，無明顯瓶頸或過熱異常。"})

    return {
        "label": label,
        "file_name": os.path.basename(abs_path),
        "stats": stats,
        "hints": hints,
        "rows": rows,
    }


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root {
    --bg: #0f172a;
    --card: #1e293b;
    --card-border: #334155;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --grid: #334155;
    --accent: #38bdf8;
    --good-bg: rgba(16, 185, 129, 0.14);
    --good-fg: #34d399;
    --warn-bg: rgba(245, 158, 11, 0.14);
    --warn-fg: #fbbf24;
    --alert-bg: rgba(239, 68, 68, 0.15);
    --alert-fg: #f87171;
    --info-bg: rgba(56, 189, 248, 0.14);
    --info-fg: #38bdf8;
    --tooltip-bg: rgba(15, 23, 42, 0.95);
  }
  body.light {
    --bg: #f8fafc;
    --card: #ffffff;
    --card-border: #e2e8f0;
    --text: #0f172a;
    --muted: #64748b;
    --grid: #e2e8f0;
    --accent: #0284c7;
    --good-bg: #ecfdf5;
    --good-fg: #047857;
    --warn-bg: #fffbeb;
    --warn-fg: #b45309;
    --alert-bg: #fef2f2;
    --alert-fg: #b91c1c;
    --info-bg: #f0f9ff;
    --info-fg: #0369a1;
    --tooltip-bg: rgba(255, 255, 255, 0.97);
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft JhengHei", sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.5;
  }
  .wrap { max-width: 1200px; margin: 0 auto; padding: 24px 20px 48px; }
  header {
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 12px; margin-bottom: 20px;
  }
  .title-block h1 { margin: 0; font-size: 1.45rem; }
  .title-block .sub { color: var(--muted); font-size: 0.9rem; margin-top: 4px; }
  .controls { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  select, button {
    background: var(--card); color: var(--text); border: 1px solid var(--card-border);
    border-radius: 8px; padding: 7px 12px; font-size: 0.9rem; cursor: pointer;
  }
  button:hover, select:hover { border-color: var(--accent); }
  .kpi-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 12px; margin-bottom: 18px;
  }
  .kpi {
    background: var(--card); border: 1px solid var(--card-border);
    border-radius: 12px; padding: 14px 16px;
  }
  .kpi .k { color: var(--muted); font-size: 0.8rem; text-transform: uppercase; letter-spacing: 0.03em; }
  .kpi .v { font-size: 1.35rem; font-weight: 700; margin-top: 4px; }
  .kpi .s { color: var(--muted); font-size: 0.8rem; margin-top: 2px; }
  .hints { display: flex; flex-direction: column; gap: 8px; margin-bottom: 18px; }
  .hint {
    padding: 10px 14px; border-radius: 10px; font-size: 0.9rem; font-weight: 500;
  }
  .hint.good { background: var(--good-bg); color: var(--good-fg); }
  .hint.warn { background: var(--warn-bg); color: var(--warn-fg); }
  .hint.alert { background: var(--alert-bg); color: var(--alert-fg); }
  .hint.info { background: var(--info-bg); color: var(--info-fg); }
  .chart-card {
    background: var(--card); border: 1px solid var(--card-border);
    border-radius: 14px; padding: 16px 18px; margin-bottom: 16px; position: relative;
  }
  .chart-head {
    display: flex; justify-content: space-between; align-items: center;
    flex-wrap: wrap; gap: 10px; margin-bottom: 8px;
  }
  .chart-head h2 { margin: 0; font-size: 1.05rem; }
  .legend { display: flex; flex-wrap: wrap; gap: 12px; font-size: 0.85rem; }
  .legend-item {
    display: inline-flex; align-items: center; gap: 6px; cursor: pointer;
    user-select: none; opacity: 1; transition: opacity 0.15s;
  }
  .legend-item.off { opacity: 0.35; text-decoration: line-through; }
  .swatch { width: 12px; height: 12px; border-radius: 3px; display: inline-block; }
  svg.plot { width: 100%; height: 240px; display: block; overflow: visible; }
  .tooltip {
    position: fixed; pointer-events: none; z-index: 99;
    background: var(--tooltip-bg); border: 1px solid var(--card-border);
    border-radius: 10px; padding: 10px 12px; font-size: 0.82rem;
    box-shadow: 0 8px 24px rgba(0,0,0,0.28); display: none; min-width: 195px;
  }
  .tooltip .tt-time { font-weight: 700; margin-bottom: 6px; color: var(--accent); }
  .tooltip .tt-row { display: flex; justify-content: space-between; gap: 14px; margin: 2px 0; }
  table.cmp {
    width: 100%; border-collapse: collapse; font-size: 0.88rem; margin-top: 8px;
  }
  table.cmp th, table.cmp td {
    padding: 9px 10px; border-bottom: 1px solid var(--card-border); text-align: left;
  }
  table.cmp th { color: var(--muted); font-weight: 600; }
  table.cmp tr.active-row { background: rgba(56, 189, 248, 0.1); }
  table.cmp tr:hover { background: rgba(148, 163, 184, 0.08); cursor: pointer; }
  .footer { text-align: center; color: var(--muted); font-size: 0.8rem; margin-top: 24px; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="title-block">
      <h1 id="pageTitle">__TITLE__</h1>
      <div class="sub" id="pageSub"></div>
    </div>
    <div class="controls">
      <select id="runSelect" style="display:none;"></select>
      <button id="themeBtn" type="button">☀️ 切換亮色</button>
    </div>
  </header>

  <div id="compareBox" class="chart-card" style="display:none;">
    <div class="chart-head"><h2>📊 多組轉錄效能對照表（點擊列切換下方圖表）</h2></div>
    <div style="overflow-x:auto;">
      <table class="cmp" id="compareTable">
        <thead>
          <tr>
            <th>紀錄檔</th><th>時長</th><th>樣本數</th>
            <th>CPU 平均 / 峰值</th><th>RAM 峰值</th>
            <th>GPU 平均 / 峰值</th><th>VRAM 峰值</th><th>GPU 溫度 平均 / 最高</th>
          </tr>
        </thead>
        <tbody></tbody>
      </table>
    </div>
  </div>

  <div class="kpi-grid" id="kpiGrid"></div>
  <div class="hints" id="hintsBox"></div>

  <div class="chart-card">
    <div class="chart-head">
      <h2>⚡ 運算與記憶體使用率曲線 (%)</h2>
      <div class="legend" id="legend-usage"></div>
    </div>
    <svg class="plot" id="svg-usage"></svg>
  </div>

  <div class="chart-card">
    <div class="chart-head">
      <h2>🌡️ 溫度變化曲線 (°C)</h2>
      <div class="legend" id="legend-temp"></div>
    </div>
    <svg class="plot" id="svg-temp"></svg>
  </div>

  <div class="chart-card">
    <div class="chart-head">
      <h2>🎮 GPU 顯示記憶體 VRAM 曲線 (MB)</h2>
      <div class="legend" id="legend-vram"></div>
    </div>
    <svg class="plot" id="svg-vram"></svg>
  </div>

  <div class="footer">Generated by youtube-summarizer-workflow · plot_telemetry.py（離線互動圖表）</div>
</div>

<div class="tooltip" id="tooltip"></div>

<script>
const DATASETS = __DATA_JSON__;
let activeIdx = 0;
const hiddenSeries = new Set();

function fmtDur(sec) {
  sec = Math.round(sec || 0);
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  return h > 0
    ? `${h}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`
    : `${m}:${String(s).padStart(2,'0')}`;
}

function fmtStat(st, unit) {
  if (!st) return "N/A";
  return `${st.avg}${unit} / ${st.max}${unit}`;
}

const CHART_DEFS = [
  {
    id: "usage",
    yMin: 0, yMax: 100, unit: "%",
    series: [
      { key: "cpu_percent", label: "CPU %", color: "#38bdf8" },
      { key: "ram_percent", label: "RAM %", color: "#a78bfa" },
      { key: "gpu_util_percent", label: "GPU %", color: "#34d399" }
    ]
  },
  {
    id: "temp",
    yMin: null, yMax: null, unit: "°C",
    series: [
      { key: "gpu_temp_c", label: "GPU 溫度 (°C)", color: "#fb923c" },
      { key: "cpu_temp_c", label: "CPU 溫度 (°C)", color: "#f43f5e" }
    ]
  },
  {
    id: "vram",
    yMin: 0, yMax: null, unit: " MB",
    series: [
      { key: "gpu_mem_used_mb", label: "GPU VRAM 已用 (MB)", color: "#2dd4bf" }
    ]
  }
];

function renderCompareTable() {
  const box = document.getElementById("compareBox");
  const sel = document.getElementById("runSelect");
  if (DATASETS.length <= 1) {
    box.style.display = "none";
    sel.style.display = "none";
    return;
  }
  box.style.display = "block";
  sel.style.display = "inline-block";
  sel.innerHTML = DATASETS.map((d, i) => `<option value="${i}" ${i===activeIdx?'selected':''}>${d.label}</option>`).join("");
  const tbody = document.querySelector("#compareTable tbody");
  tbody.innerHTML = DATASETS.map((d, i) => {
    const s = d.stats;
    const vramStr = s.vram_mb ? `${Math.round(s.vram_mb.max)}${s.vram_total_mb ? ' / ' + Math.round(s.vram_total_mb) : ''} MB` : "N/A";
    const ramStr = s.ram_pct ? `${s.ram_pct.max}% (${s.ram_gb ? s.ram_gb.max : '?'} GB)` : "N/A";
    return `<tr class="${i===activeIdx?'active-row':''}" data-idx="${i}">
      <td><strong>${d.label}</strong></td>
      <td>${fmtDur(s.duration_sec)}</td>
      <td>${s.samples}</td>
      <td>${fmtStat(s.cpu, '%')}</td>
      <td>${ramStr}</td>
      <td>${fmtStat(s.gpu, '%')}</td>
      <td>${vramStr}</td>
      <td>${fmtStat(s.gpu_temp, '°C')}</td>
    </tr>`;
  }).join("");
  tbody.querySelectorAll("tr").forEach(tr => {
    tr.addEventListener("click", () => {
      activeIdx = Number(tr.dataset.idx);
      renderAll();
    });
  });
}

function renderKpis(ds) {
  const s = ds.stats;
  document.getElementById("pageSub").textContent = `來源：${ds.file_name} · 總時長 ${fmtDur(s.duration_sec)} · 共 ${s.samples} 筆採樣`;
  const cards = [
    { k: "CPU 使用率", v: s.cpu ? `${s.cpu.avg}%` : "N/A", s: s.cpu ? `峰值 ${s.cpu.max}% · 最低 ${s.cpu.min}%` : "無資料" },
    { k: "GPU 使用率", v: s.gpu ? `${s.gpu.avg}%` : "N/A", s: s.gpu ? `峰值 ${s.gpu.max}% · 最低 ${s.gpu.min}%` : "無 NVIDIA GPU" },
    { k: "RAM 記憶體", v: s.ram_pct ? `${s.ram_pct.max}%` : "N/A", s: s.ram_gb ? `峰值 ${s.ram_gb.max} / ${s.ram_total_gb || '?'} GB` : "無資料" },
    { k: "GPU 溫度", v: s.gpu_temp ? `${s.gpu_temp.max}°C` : "N/A", s: s.gpu_temp ? `平均 ${s.gpu_temp.avg}°C · 最低 ${s.gpu_temp.min}°C` : "無資料" },
    { k: "GPU VRAM 峰值", v: s.vram_mb ? `${Math.round(s.vram_mb.max)} MB` : "N/A", s: s.vram_total_mb ? `總容量 ${Math.round(s.vram_total_mb)} MB` : "無資料" },
    { k: "監控時長", v: fmtDur(s.duration_sec), s: `${s.samples} 筆採樣` }
  ];
  document.getElementById("kpiGrid").innerHTML = cards.map(c =>
    `<div class="kpi"><div class="k">${c.k}</div><div class="v">${c.v}</div><div class="s">${c.s}</div></div>`
  ).join("");
  document.getElementById("hintsBox").innerHTML = ds.hints.map(h =>
    `<div class="hint ${h.level}">${h.text}</div>`
  ).join("");
}

function renderChart(def, ds) {
  const svg = document.getElementById("svg-" + def.id);
  const leg = document.getElementById("legend-" + def.id);
  const rows = ds.rows;
  const W = Math.max(600, svg.clientWidth || 960);
  const H = 240;
  const pad = { l: 52, r: 20, t: 14, b: 30 };
  const pw = W - pad.l - pad.r;
  const ph = H - pad.t - pad.b;

  leg.innerHTML = def.series.map(s => {
    const hasData = rows.some(r => r[s.key] !== null && r[s.key] !== undefined);
    const isOff = hiddenSeries.has(s.key);
    return `<span class="legend-item ${isOff || !hasData ? 'off' : ''}" data-key="${s.key}">
      <span class="swatch" style="background:${s.color}"></span>${s.label}${hasData ? '' : ' (無資料)'}
    </span>`;
  }).join("");
  leg.querySelectorAll(".legend-item").forEach(el => {
    el.addEventListener("click", () => {
      const k = el.dataset.key;
      if (hiddenSeries.has(k)) hiddenSeries.delete(k); else hiddenSeries.add(k);
      renderCharts(ds);
    });
  });

  const activeSeries = def.series.filter(s => !hiddenSeries.has(s.key) && rows.some(r => r[s.key] !== null));
  const xMin = rows[0].elapsed_sec;
  const xMax = Math.max(rows[rows.length - 1].elapsed_sec, xMin + 1);

  let yMin = def.yMin;
  let yMax = def.yMax;
  const allVals = [];
  activeSeries.forEach(s => rows.forEach(r => { if (r[s.key] !== null) allVals.push(r[s.key]); }));
  if (def.id === "vram" && ds.stats.vram_total_mb) {
    yMax = Math.max(ds.stats.vram_total_mb, ...(allVals.length ? allVals : [1000]));
  }
  if (yMin === null) yMin = allVals.length ? Math.floor(Math.min(...allVals) * 0.9) : 0;
  if (yMax === null) yMax = allVals.length ? Math.ceil(Math.max(...allVals) * 1.1) : 100;
  if (yMax <= yMin) yMax = yMin + 10;

  const sx = x => pad.l + ((x - xMin) / (xMax - xMin)) * pw;
  const sy = y => pad.t + ph - ((y - yMin) / (yMax - yMin)) * ph;

  let parts = [];
  parts.push(`<rect x="${pad.l}" y="${pad.t}" width="${pw}" height="${ph}" fill="none" />`);
  const ticks = 4;
  for (let i = 0; i <= ticks; i++) {
    const v = yMin + ((yMax - yMin) * i) / ticks;
    const y = sy(v);
    parts.push(`<line x1="${pad.l}" y1="${y}" x2="${pad.l + pw}" y2="${y}" stroke="var(--grid)" stroke-dasharray="3,3" />`);
    parts.push(`<text x="${pad.l - 8}" y="${y + 4}" text-anchor="end" fill="var(--muted)" font-size="11">${Math.round(v)}</text>`);
  }
  const xTicks = Math.min(6, Math.max(2, rows.length));
  for (let i = 0; i <= xTicks; i++) {
    const xv = xMin + ((xMax - xMin) * i) / xTicks;
    const x = sx(xv);
    parts.push(`<text x="${x}" y="${H - 6}" text-anchor="middle" fill="var(--muted)" font-size="11">${fmtDur(xv)}</text>`);
  }

  if (activeSeries.length === 0) {
    parts.push(`<text x="${pad.l + pw/2}" y="${pad.t + ph/2}" text-anchor="middle" fill="var(--muted)" font-size="13">此圖表無有效感測資料（或已隱藏所有曲線）</text>`);
  } else {
    activeSeries.forEach(s => {
      const pts = [];
      rows.forEach(r => {
        if (r[s.key] !== null) pts.push(`${sx(r.elapsed_sec).toFixed(1)},${sy(r[s.key]).toFixed(1)}`);
      });
      if (pts.length === 1) {
        const [cx, cy] = pts[0].split(",");
        parts.push(`<circle cx="${cx}" cy="${cy}" r="4" fill="${s.color}" />`);
      } else if (pts.length > 1) {
        parts.push(`<polyline fill="none" stroke="${s.color}" stroke-width="2.2" stroke-linejoin="round" points="${pts.join(' ')}" />`);
      }
    });
  }

  parts.push(`<line class="crosshair" id="ch-${def.id}" x1="0" y1="${pad.t}" x2="0" y2="${pad.t + ph}" stroke="var(--accent)" stroke-width="1.2" stroke-dasharray="4,3" style="display:none;" />`);
  parts.push(`<rect class="hit" x="${pad.l}" y="${pad.t}" width="${pw}" height="${ph}" fill="transparent" style="cursor:crosshair;" />`);

  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = parts.join("");

  const hit = svg.querySelector(".hit");
  hit.addEventListener("mousemove", ev => {
    const rect = svg.getBoundingClientRect();
    const relX = ((ev.clientX - rect.left) / rect.width) * W;
    const targetSec = xMin + ((relX - pad.l) / pw) * (xMax - xMin);
    let best = 0, bestDiff = Infinity;
    for (let i = 0; i < rows.length; i++) {
      const diff = Math.abs(rows[i].elapsed_sec - targetSec);
      if (diff < bestDiff) { bestDiff = diff; best = i; }
    }
    showHover(ds, best, ev.clientX, ev.clientY, W, pad, pw, xMin, xMax);
  });
  hit.addEventListener("mouseleave", hideHover);
}

function showHover(ds, idx, clientX, clientY, W, pad, pw, xMin, xMax) {
  const r = ds.rows[idx];
  const x = pad.l + ((r.elapsed_sec - xMin) / (xMax - xMin)) * pw;
  CHART_DEFS.forEach(def => {
    const ch = document.getElementById("ch-" + def.id);
    if (ch) { ch.setAttribute("x1", x); ch.setAttribute("x2", x); ch.style.display = "block"; }
  });
  const tt = document.getElementById("tooltip");
  const lines = [
    ["CPU", r.cpu_percent !== null ? `${r.cpu_percent}%` : "N/A"],
    ["RAM", r.ram_percent !== null ? `${r.ram_percent}% (${r.ram_used_gb} GB)` : "N/A"],
    ["GPU", r.gpu_util_percent !== null ? `${r.gpu_util_percent}%` : "N/A"],
    ["VRAM", r.gpu_mem_used_mb !== null ? `${Math.round(r.gpu_mem_used_mb)} MB` : "N/A"],
    ["GPU 溫度", r.gpu_temp_c !== null ? `${r.gpu_temp_c}°C` : "N/A"],
    ["CPU 溫度", r.cpu_temp_c !== null ? `${r.cpu_temp_c}°C` : "N/A"]
  ];
  tt.innerHTML = `<div class="tt-time">${r.timestamp || ''} (+${fmtDur(r.elapsed_sec)})</div>` +
    lines.map(([k, v]) => `<div class="tt-row"><span>${k}</span><strong>${v}</strong></div>`).join("");
  tt.style.display = "block";
  const tx = Math.min(window.innerWidth - 220, clientX + 16);
  const ty = Math.min(window.innerHeight - 190, clientY + 12);
  tt.style.left = Math.max(8, tx) + "px";
  tt.style.top = Math.max(8, ty) + "px";
}

function hideHover() {
  CHART_DEFS.forEach(def => {
    const ch = document.getElementById("ch-" + def.id);
    if (ch) ch.style.display = "none";
  });
  document.getElementById("tooltip").style.display = "none";
}

function renderCharts(ds) {
  CHART_DEFS.forEach(def => renderChart(def, ds));
}

function renderAll() {
  const ds = DATASETS[activeIdx];
  renderCompareTable();
  renderKpis(ds);
  renderCharts(ds);
}

document.getElementById("runSelect").addEventListener("change", e => {
  activeIdx = Number(e.target.value);
  renderAll();
});
document.getElementById("themeBtn").addEventListener("click", () => {
  const isLight = document.body.classList.toggle("light");
  document.getElementById("themeBtn").textContent = isLight ? "🌙 切換暗色" : "☀️ 切換亮色";
});
window.addEventListener("resize", () => renderCharts(DATASETS[activeIdx]));

renderAll();
</script>
</body>
</html>
"""


def render_telemetry_html(csv_paths, output_html=None, title=None):
    datasets = [load_telemetry_csv(p) for p in csv_paths]
    if not output_html:
        stem, _ = os.path.splitext(os.path.abspath(csv_paths[0]))
        output_html = f"{stem}.html"
    if not title:
        if len(datasets) == 1:
            title = f"系統資源與溫度監控報告 — {datasets[0]['label']}"
        else:
            title = f"系統資源與溫度多組對照報告（{len(datasets)} 組紀錄）"

    out_abs = os.path.abspath(output_html)
    os.makedirs(os.path.dirname(out_abs), exist_ok=True)
    doc = (
        HTML_TEMPLATE
        .replace("__TITLE__", html.escape(title))
        .replace("__DATA_JSON__", json.dumps(datasets, ensure_ascii=False))
    )
    with open(out_abs, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"Rendered interactive telemetry chart: {out_abs} ({os.path.getsize(out_abs):,} bytes)")
    return out_abs


def main():
    parser = argparse.ArgumentParser(description="Plot *_系統監控.csv to interactive offline HTML line charts")
    parser.add_argument("csv_files", nargs="+", help="One or more telemetry CSV files")
    parser.add_argument("--output", "-o", help="Output HTML path (default: <first_csv_stem>.html)")
    parser.add_argument("--title", "-t", help="Custom report title")
    args = parser.parse_args()
    render_telemetry_html(args.csv_files, args.output, args.title)


if __name__ == "__main__":
    main()
