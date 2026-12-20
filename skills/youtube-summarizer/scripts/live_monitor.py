# -*- coding: utf-8 -*-
"""
Task-Manager-Style Real-Time Browser Hardware Monitor (`live_monitor.py`)

Features:
  - Strict localhost-only server (127.0.0.1), zero external CDN/JS dependencies
  - Real-time Server-Sent Events (SSE) streaming every 1.0s (configurable)
  - Windows Task Manager Performance layout:
      * Left sidebar with live sparklines (CPU, RAM, Disk I/O, GPU, Processes)
      * CPU overall graph + Per-Logical-Core mini grid toggle
      * RAM usage, Disk Read/Write MB/s, NVIDIA GPU %, VRAM, Temp °C, Power W, Fan %, Clocks
      * Top 10 CPU/RAM processes
  - One-click CSV recording (compatible with `plot_telemetry.py`) + automatic HTML report on stop

Usage:
  python live_monitor.py
  python live_monitor.py --port 8765 --interval 1.0
  python live_monitor.py --record my_run_系統監控.csv --no-browser
"""
import argparse
import csv
import http.server
import json
import os
import socket
import socketserver
import subprocess
import sys
import threading
import time
import webbrowser

try:
    import psutil
except ImportError:
    psutil = None


def _safe_float(v):
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.upper() in ("N/A", "[N/A]", "[NOT SUPPORTED]"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


class TelemetryCollector:
    """Collects live CPU, RAM, Disk I/O, NVIDIA GPU, and Top Processes metrics."""

    def __init__(self, interval=1.0, out_dir=None):
        self.interval = max(0.5, float(interval))
        self.out_dir = os.path.abspath(out_dir or os.getcwd())
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._proc_thread = None
        self._latest = None
        self._prev_disk = None
        self._prev_disk_ts = None
        self._cached_procs = []

        # Recording state
        self._rec_file = None
        self._rec_writer = None
        self._rec_path = None
        self._rec_t0 = None
        self._rec_count = 0

        if psutil is not None:
            psutil.cpu_percent(interval=None)
            psutil.cpu_percent(interval=None, percpu=True)
            try:
                self._prev_disk = psutil.disk_io_counters()
                self._prev_disk_ts = time.time()
            except Exception:
                pass

    def _read_gpu(self):
        try:
            res = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit,fan.speed,clocks.gr,clocks.mem",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True, text=True, timeout=1.5,
            )
            if res.returncode == 0 and res.stdout.strip():
                p = [x.strip() for x in res.stdout.strip().splitlines()[0].split(",")]
                if len(p) >= 10:
                    return {
                        "available": True,
                        "name": p[0],
                        "util_percent": _safe_float(p[1]),
                        "mem_used_mb": _safe_float(p[2]),
                        "mem_total_mb": _safe_float(p[3]),
                        "temp_c": _safe_float(p[4]),
                        "power_w": _safe_float(p[5]),
                        "power_limit_w": _safe_float(p[6]),
                        "fan_percent": _safe_float(p[7]),
                        "clock_gr_mhz": _safe_float(p[8]),
                        "clock_mem_mhz": _safe_float(p[9]),
                    }
        except Exception:
            pass
        return {"available": False}

    def _proc_loop(self):
        while not self._stop.is_set():
            if psutil is not None:
                procs = []
                n_cpu = psutil.cpu_count(logical=True) or 1
                for pr in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
                    try:
                        info = pr.info
                        mem_mb = round((info["memory_info"].rss / (1024 ** 2)), 1) if info.get("memory_info") else 0.0
                        cpu_raw = info.get("cpu_percent") or 0.0
                        cpu_norm = round(min(100.0, cpu_raw / n_cpu), 1)
                        procs.append({
                            "pid": info["pid"],
                            "name": info.get("name") or "unknown",
                            "cpu_percent": cpu_norm,
                            "mem_mb": mem_mb,
                        })
                    except Exception:
                        continue
                procs.sort(key=lambda x: (x["cpu_percent"], x["mem_mb"]), reverse=True)
                with self._lock:
                    self._cached_procs = procs[:12]
            self._stop.wait(3.0)

    def _sample_once(self):
        now_ts = time.time()
        ts_str = time.strftime("%Y-%m-%d %H:%M:%S")

        cpu_pct = None
        per_cpu = []
        cpu_freq_mhz = None
        cores_phys = None
        cores_log = os.cpu_count() or 1
        proc_count = None
        ram_used_gb = None
        ram_avail_gb = None
        ram_total_gb = None
        ram_pct = None
        disk_read_mbs = 0.0
        disk_write_mbs = 0.0
        cpu_temp_c = None

        if psutil is not None:
            cpu_pct = round(psutil.cpu_percent(interval=None), 1)
            per_cpu = [round(x, 1) for x in psutil.cpu_percent(interval=None, percpu=True)]
            cores_phys = psutil.cpu_count(logical=False)
            cores_log = psutil.cpu_count(logical=True) or cores_log
            try:
                freq = psutil.cpu_freq()
                if freq:
                    cpu_freq_mhz = round(freq.current, 0)
            except Exception:
                pass
            try:
                proc_count = len(psutil.pids())
            except Exception:
                pass
            vm = psutil.virtual_memory()
            ram_used_gb = round(vm.used / (1024 ** 3), 2)
            ram_avail_gb = round(vm.available / (1024 ** 3), 2)
            ram_total_gb = round(vm.total / (1024 ** 3), 2)
            ram_pct = round(vm.percent, 1)

            try:
                dio = psutil.disk_io_counters()
                if dio and self._prev_disk and self._prev_disk_ts:
                    dt = max(0.1, now_ts - self._prev_disk_ts)
                    disk_read_mbs = round(max(0.0, (dio.read_bytes - self._prev_disk.read_bytes) / (1024 ** 2) / dt), 2)
                    disk_write_mbs = round(max(0.0, (dio.write_bytes - self._prev_disk.write_bytes) / (1024 ** 2) / dt), 2)
                self._prev_disk = dio
                self._prev_disk_ts = now_ts
            except Exception:
                pass

            if hasattr(psutil, "sensors_temperatures"):
                try:
                    temps = psutil.sensors_temperatures() or {}
                    for k in ("coretemp", "k10temp", "cpu_thermal", "acpitz"):
                        if k in temps and temps[k]:
                            cpu_temp_c = round(temps[k][0].current, 1)
                            break
                except Exception:
                    pass

        gpu = self._read_gpu()

        with self._lock:
            top_procs = list(self._cached_procs)
            rec_active = self._rec_writer is not None
            rec_samples = self._rec_count
            rec_file = os.path.basename(self._rec_path) if self._rec_path else None
            if rec_active:
                elapsed = round(now_ts - self._rec_t0, 1)
                self._rec_writer.writerow([
                    ts_str, elapsed,
                    cpu_pct if cpu_pct is not None else "",
                    ram_used_gb if ram_used_gb is not None else "",
                    ram_total_gb if ram_total_gb is not None else "",
                    ram_pct if ram_pct is not None else "",
                    gpu.get("util_percent") if gpu.get("available") else "",
                    gpu.get("mem_used_mb") if gpu.get("available") else "",
                    gpu.get("mem_total_mb") if gpu.get("available") else "",
                    gpu.get("temp_c") if gpu.get("available") else "",
                    cpu_temp_c if cpu_temp_c is not None else "",
                ])
                self._rec_file.flush()
                self._rec_count += 1
                rec_samples = self._rec_count

            snap = {
                "timestamp": ts_str,
                "epoch": round(now_ts, 2),
                "cpu": {
                    "percent": cpu_pct,
                    "per_cpu": per_cpu,
                    "freq_mhz": cpu_freq_mhz,
                    "cores_phys": cores_phys,
                    "cores_log": cores_log,
                    "processes": proc_count,
                    "temp_c": cpu_temp_c,
                },
                "ram": {
                    "used_gb": ram_used_gb,
                    "avail_gb": ram_avail_gb,
                    "total_gb": ram_total_gb,
                    "percent": ram_pct,
                },
                "disk": {
                    "read_mbs": disk_read_mbs,
                    "write_mbs": disk_write_mbs,
                },
                "gpu": gpu,
                "top_processes": top_procs,
                "recording": {
                    "active": rec_active,
                    "samples": rec_samples,
                    "file_name": rec_file,
                },
            }
            self._latest = snap
        return snap

    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._proc_thread = threading.Thread(target=self._proc_loop, daemon=True)
        self._thread.start()
        self._proc_thread.start()

    def _loop(self):
        while not self._stop.is_set():
            t0 = time.time()
            try:
                self._sample_once()
            except Exception:
                pass
            wait = max(0.1, self.interval - (time.time() - t0))
            self._stop.wait(wait)

    def stop(self):
        self._stop.set()
        self.stop_recording(generate_html=False)
        if self._thread:
            self._thread.join(timeout=3)

    def get_latest(self):
        with self._lock:
            return self._latest

    def start_recording(self, csv_path=None):
        with self._lock:
            if self._rec_writer is not None:
                return {"status": "already_recording", "csv_path": self._rec_path}
            if not csv_path:
                stamp = time.strftime("%Y%m%d_%H%M%S")
                csv_path = os.path.join(self.out_dir, f"live_monitor_{stamp}_系統監控.csv")
            csv_abs = os.path.abspath(csv_path)
            os.makedirs(os.path.dirname(csv_abs), exist_ok=True)
            self._rec_file = open(csv_abs, "w", newline="", encoding="utf-8-sig")
            self._rec_writer = csv.writer(self._rec_file)
            self._rec_writer.writerow([
                "timestamp", "elapsed_sec", "cpu_percent",
                "ram_used_gb", "ram_total_gb", "ram_percent",
                "gpu_util_percent", "gpu_mem_used_mb", "gpu_mem_total_mb",
                "gpu_temp_c", "cpu_temp_c",
            ])
            self._rec_file.flush()
            self._rec_path = csv_abs
            self._rec_t0 = time.time()
            self._rec_count = 0
            return {"status": "started", "csv_path": csv_abs}

    def stop_recording(self, generate_html=True):
        with self._lock:
            if self._rec_writer is None:
                return {"status": "not_recording"}
            csv_abs = self._rec_path
            samples = self._rec_count
            try:
                self._rec_file.close()
            except Exception:
                pass
            self._rec_file = None
            self._rec_writer = None
            self._rec_path = None
            self._rec_t0 = None
            self._rec_count = 0

        html_path = None
        if generate_html and samples > 0 and os.path.exists(csv_abs):
            try:
                script_dir = os.path.dirname(os.path.abspath(__file__))
                if script_dir not in sys.path:
                    sys.path.insert(0, script_dir)
                from plot_telemetry import render_telemetry_html
                html_path = render_telemetry_html([csv_abs])
            except Exception as e:
                print(f"Warning: auto-plot failed ({e})")

        return {
            "status": "stopped",
            "samples": samples,
            "csv_path": csv_abs,
            "html_path": html_path,
        }


DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>即時硬體效能監控儀表板 — Task Manager Mode</title>
<style>
  :root {
    --bg: #0b1120;
    --sidebar: #111827;
    --card: #1e293b;
    --border: #334155;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --grid: #293548;
    --accent: #38bdf8;
    --active: rgba(56, 189, 248, 0.14);
    --danger: #ef4444;
    --warn: #f59e0b;
    --ok: #10b981;
  }
  body.light {
    --bg: #f1f5f9;
    --sidebar: #ffffff;
    --card: #ffffff;
    --border: #cbd5e1;
    --text: #0f172a;
    --muted: #64748b;
    --grid: #e2e8f0;
    --accent: #0284c7;
    --active: rgba(2, 132, 199, 0.10);
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; height: 100vh; display: flex; flex-direction: column;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft JhengHei", sans-serif;
    background: var(--bg); color: var(--text); overflow: hidden;
  }
  .topbar {
    display: flex; justify-content: space-between; align-items: center; gap: 12px;
    padding: 10px 18px; background: var(--sidebar); border-bottom: 1px solid var(--border);
    flex-shrink: 0;
  }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 1rem; }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--ok); display: inline-block; }
  .dot.paused { background: var(--warn); }
  .dot.rec { background: var(--danger); animation: blink 1s infinite; }
  @keyframes blink { 50% { opacity: 0.25; } }
  .actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  button {
    background: var(--card); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 6px 12px; font-size: 0.85rem; cursor: pointer;
    display: inline-flex; align-items: center; gap: 6px;
  }
  button:hover { border-color: var(--accent); }
  button.rec-on { background: rgba(239,68,68,0.18); border-color: var(--danger); color: #fca5a5; }
  body.light button.rec-on { color: #b91c1c; }

  .main { display: flex; flex: 1; min-height: 0; }
  .sidebar {
    width: 248px; background: var(--sidebar); border-right: 1px solid var(--border);
    padding: 10px; overflow-y: auto; flex-shrink: 0; display: flex; flex-direction: column; gap: 8px;
  }
  .nav-item {
    display: flex; align-items: center; gap: 10px; padding: 10px;
    border-radius: 10px; cursor: pointer; border: 1px solid transparent;
    transition: background 0.15s;
  }
  .nav-item:hover { background: rgba(148,163,184,0.08); }
  .nav-item.active { background: var(--active); border-color: var(--accent); }
  .spark { width: 62px; height: 40px; border: 1px solid var(--border); border-radius: 5px; background: var(--bg); flex-shrink: 0; }
  .nav-meta { min-width: 0; flex: 1; }
  .nav-title { font-weight: 700; font-size: 0.9rem; }
  .nav-sub { font-size: 0.78rem; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

  .content { flex: 1; padding: 18px 22px; overflow-y: auto; }
  .panel-head { display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; }
  .panel-head h1 { margin: 0; font-size: 1.4rem; }
  .panel-head .hw-name { color: var(--muted); font-size: 0.9rem; }
  .chart-box {
    background: var(--card); border: 1px solid var(--border); border-radius: 12px;
    padding: 14px 16px; margin-bottom: 14px;
  }
  .chart-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; font-size: 0.85rem; color: var(--muted); }
  svg.main-plot { width: 100%; height: 220px; display: block; }
  .cores-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(130px, 1fr)); gap: 8px;
  }
  .core-cell {
    background: var(--bg); border: 1px solid var(--border); border-radius: 8px; padding: 6px 8px;
  }
  .core-hdr { display: flex; justify-content: space-between; font-size: 0.74rem; color: var(--muted); margin-bottom: 4px; }
  svg.core-svg { width: 100%; height: 48px; display: block; }

  .metrics-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(165px, 1fr)); gap: 12px;
  }
  .metric {
    background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px;
  }
  .metric .mk { font-size: 0.78rem; color: var(--muted); }
  .metric .mv { font-size: 1.35rem; font-weight: 700; margin-top: 3px; }
  .metric .ms { font-size: 0.76rem; color: var(--muted); margin-top: 2px; }

  table.proc { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
  table.proc th, table.proc td { padding: 9px 10px; border-bottom: 1px solid var(--border); text-align: left; }
  table.proc th { color: var(--muted); }
  .toast {
    position: fixed; right: 18px; bottom: 18px; background: var(--card); border: 1px solid var(--accent);
    padding: 10px 14px; border-radius: 10px; font-size: 0.84rem; display: none; max-width: 440px;
    box-shadow: 0 10px 28px rgba(0,0,0,0.35); z-index: 99;
  }
  @media (max-width: 780px) {
    body { overflow: auto; height: auto; }
    .main { flex-direction: column; }
    .sidebar { width: 100%; flex-direction: row; overflow-x: auto; border-right: none; border-bottom: 1px solid var(--border); }
    .nav-item { min-width: 175px; }
  }
</style>
</head>
<body>
<div class="topbar">
  <div class="brand">
    <span class="dot" id="liveDot"></span>
    <span>即時硬體效能監控儀表板</span>
    <span id="statusText" style="font-size:0.8rem;color:var(--muted);font-weight:400;">連線中…</span>
  </div>
  <div class="actions">
    <button id="recBtn" type="button">🔴 開始錄製 CSV</button>
    <button id="pauseBtn" type="button">⏸️ 暫停畫面</button>
    <button id="themeBtn" type="button">☀️ 亮色</button>
  </div>
</div>

<div class="main">
  <aside class="sidebar">
    <div class="nav-item active" data-tab="cpu">
      <svg class="spark" id="sp-cpu"></svg>
      <div class="nav-meta"><div class="nav-title">CPU</div><div class="nav-sub" id="sb-cpu">--%</div></div>
    </div>
    <div class="nav-item" data-tab="ram">
      <svg class="spark" id="sp-ram"></svg>
      <div class="nav-meta"><div class="nav-title">記憶體 (RAM)</div><div class="nav-sub" id="sb-ram">-- GB</div></div>
    </div>
    <div class="nav-item" data-tab="disk">
      <svg class="spark" id="sp-disk"></svg>
      <div class="nav-meta"><div class="nav-title">磁碟 I/O</div><div class="nav-sub" id="sb-disk">0 MB/s</div></div>
    </div>
    <div class="nav-item" data-tab="gpu">
      <svg class="spark" id="sp-gpu"></svg>
      <div class="nav-meta"><div class="nav-title">GPU</div><div class="nav-sub" id="sb-gpu">--% · --°C</div></div>
    </div>
    <div class="nav-item" data-tab="procs">
      <div class="spark" style="display:flex;align-items:center;justify-content:center;font-size:1.2rem;">⚙️</div>
      <div class="nav-meta"><div class="nav-title">處理程序</div><div class="nav-sub" id="sb-procs">Top 12 排行</div></div>
    </div>
  </aside>

  <section class="content" id="mainPanel"></section>
</div>
<div class="toast" id="toast"></div>

<script>
const MAX_POINTS = 60;
const hist = { cpu: [], perCpu: [], ram: [], diskR: [], diskW: [], gpu: [], vram: [], temp: [], power: [] };
let latest = null;
let activeTab = "cpu";
let cpuMode = "overall"; // 'overall' | 'cores'
let paused = false;

function pushHist(arr, val) {
  arr.push(val == null ? 0 : val);
  if (arr.length > MAX_POINTS) arr.shift();
}

function drawSpark(svgId, arr, color, maxVal = 100) {
  const svg = document.getElementById(svgId);
  if (!svg || !arr.length) return;
  const W = 62, H = 40;
  const top = Math.max(maxVal, ...arr, 1);
  const pts = arr.map((v, i) => {
    const x = (i / Math.max(1, MAX_POINTS - 1)) * W;
    const y = H - (Math.min(top, Math.max(0, v)) / top) * (H - 4) - 2;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const area = `0,${H} ${pts.join(' ')} ${((arr.length - 1) / Math.max(1, MAX_POINTS - 1) * W).toFixed(1)},${H}`;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = `<polygon points="${area}" fill="${color}" fill-opacity="0.22"/><polyline fill="none" stroke="${color}" stroke-width="1.6" points="${pts.join(' ')}"/>`;
}

function drawMainChart(svgId, seriesList, maxVal, unit) {
  const svg = document.getElementById(svgId);
  if (!svg) return;
  const W = Math.max(520, svg.clientWidth || 760), H = 220;
  const pad = { l: 46, r: 14, t: 10, b: 22 };
  const pw = W - pad.l - pad.r, ph = H - pad.t - pad.b;
  const allVals = seriesList.flatMap(s => s.data);
  const yMax = maxVal || Math.max(10, Math.ceil((Math.max(...allVals, 1)) * 1.15));

  let out = [];
  for (let i = 0; i <= 4; i++) {
    const v = (yMax * i) / 4;
    const y = pad.t + ph - (i / 4) * ph;
    out.push(`<line x1="${pad.l}" y1="${y}" x2="${pad.l+pw}" y2="${y}" stroke="var(--grid)" stroke-dasharray="3,3"/>`);
    out.push(`<text x="${pad.l-6}" y="${y+4}" text-anchor="end" fill="var(--muted)" font-size="11">${Math.round(v)}${unit}</text>`);
  }
  out.push(`<text x="${pad.l}" y="${H-4}" fill="var(--muted)" font-size="11">60 秒前</text>`);
  out.push(`<text x="${pad.l+pw}" y="${H-4}" text-anchor="end" fill="var(--muted)" font-size="11">現在</text>`);

  seriesList.forEach(s => {
    if (!s.data.length) return;
    const offset = MAX_POINTS - s.data.length;
    const pts = s.data.map((v, i) => {
      const x = pad.l + ((i + offset) / (MAX_POINTS - 1)) * pw;
      const y = pad.t + ph - (Math.min(yMax, Math.max(0, v)) / yMax) * ph;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    if (s.fill) {
      const firstX = pad.l + (offset / (MAX_POINTS - 1)) * pw;
      const lastX = pad.l + pw;
      out.push(`<polygon points="${firstX.toFixed(1)},${pad.t+ph} ${pts.join(' ')} ${lastX.toFixed(1)},${pad.t+ph}" fill="${s.color}" fill-opacity="0.16"/>`);
    }
    out.push(`<polyline fill="none" stroke="${s.color}" stroke-width="2.2" stroke-linejoin="round" points="${pts.join(' ')}"/>`);
  });
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = out.join("");
}

function renderPanel() {
  if (!latest) return;
  const p = document.getElementById("mainPanel");
  const c = latest.cpu, r = latest.ram, d = latest.disk, g = latest.gpu;

  if (activeTab === "cpu") {
    p.innerHTML = `
      <div class="panel-head">
        <h1>CPU</h1>
        <div>
          <button id="toggleCpuMode" type="button">${cpuMode === 'overall' ? '🧩 切換為各邏輯核心圖表' : '📈 切換為整體使用率圖'}</button>
        </div>
      </div>
      <div class="chart-box">
        <div class="chart-top"><span>${cpuMode === 'overall' ? '整體使用率 (%)' : '邏輯處理器各核心使用率 (%)'}</span><span>100% · 60 秒視窗</span></div>
        ${cpuMode === 'overall'
          ? `<svg class="main-plot" id="main-cpu"></svg>`
          : `<div class="cores-grid" id="coresGrid"></div>`}
      </div>
      <div class="metrics-grid">
        <div class="metric"><div class="mk">使用率</div><div class="mv">${c.percent ?? '--'}%</div></div>
        <div class="metric"><div class="mk">目前速度</div><div class="mv">${c.freq_mhz ? (c.freq_mhz/1000).toFixed(2)+' GHz' : 'N/A'}</div><div class="ms">${c.freq_mhz ? c.freq_mhz+' MHz' : ''}</div></div>
        <div class="metric"><div class="mk">核心 / 邏輯處理器</div><div class="mv">${c.cores_phys ?? '?'} / ${c.cores_log ?? '?'}</div></div>
        <div class="metric"><div class="mk">執行中處理程序</div><div class="mv">${c.processes ?? '--'}</div></div>
        <div class="metric"><div class="mk">CPU 溫度</div><div class="mv">${c.temp_c != null ? c.temp_c+'°C' : 'N/A'}</div><div class="ms">${c.temp_c == null ? 'Windows 非管理員預設不開放' : ''}</div></div>
      </div>`;
    document.getElementById("toggleCpuMode").onclick = () => { cpuMode = cpuMode === 'overall' ? 'cores' : 'overall'; renderPanel(); };
    if (cpuMode === "overall") {
      drawMainChart("main-cpu", [{ data: hist.cpu, color: "#38bdf8", fill: true }], 100, "%");
    } else {
      const grid = document.getElementById("coresGrid");
      const n = (c.per_cpu || []).length;
      grid.innerHTML = Array.from({length: n}, (_, i) => `
        <div class="core-cell">
          <div class="core-hdr"><span>CPU ${i}</span><strong>${c.per_cpu[i]}%</strong></div>
          <svg class="core-svg" id="core-svg-${i}"></svg>
        </div>`).join("");
      for (let i = 0; i < n; i++) {
        drawSpark(`core-svg-${i}`, hist.perCpu[i] || [], "#38bdf8", 100);
      }
    }
  } else if (activeTab === "ram") {
    p.innerHTML = `
      <div class="panel-head"><h1>記憶體 (RAM)</h1><div class="hw-name">總計 ${r.total_gb ?? '--'} GB</div></div>
      <div class="chart-box">
        <div class="chart-top"><span>記憶體使用率 (%)</span><span>${r.used_gb ?? '--'} / ${r.total_gb ?? '--'} GB</span></div>
        <svg class="main-plot" id="main-ram"></svg>
      </div>
      <div class="metrics-grid">
        <div class="metric"><div class="mk">使用中</div><div class="mv">${r.used_gb ?? '--'} GB</div><div class="ms">${r.percent ?? '--'}%</div></div>
        <div class="metric"><div class="mk">可用</div><div class="mv">${r.avail_gb ?? '--'} GB</div></div>
        <div class="metric"><div class="mk">實體總容量</div><div class="mv">${r.total_gb ?? '--'} GB</div></div>
      </div>`;
    drawMainChart("main-ram", [{ data: hist.ram, color: "#a78bfa", fill: true }], 100, "%");
  } else if (activeTab === "disk") {
    p.innerHTML = `
      <div class="panel-head"><h1>磁碟 I/O</h1><div class="hw-name">即時讀取（青） / 寫入（琥珀）</div></div>
      <div class="chart-box">
        <div class="chart-top"><span>吞吐量 (MB/s)</span><span>讀 ${d.read_mbs} · 寫 ${d.write_mbs} MB/s</span></div>
        <svg class="main-plot" id="main-disk"></svg>
      </div>
      <div class="metrics-grid">
        <div class="metric"><div class="mk">即時讀取速度</div><div class="mv">${d.read_mbs} MB/s</div></div>
        <div class="metric"><div class="mk">即時寫入速度</div><div class="mv">${d.write_mbs} MB/s</div></div>
      </div>`;
    drawMainChart("main-disk", [
      { data: hist.diskR, color: "#2dd4bf", fill: true },
      { data: hist.diskW, color: "#fbbf24", fill: false }
    ], null, "");
  } else if (activeTab === "gpu") {
    if (!g.available) {
      p.innerHTML = `<div class="panel-head"><h1>GPU</h1></div><div class="chart-box">未偵測到 NVIDIA GPU 或 nvidia-smi 不可用。</div>`;
      return;
    }
    const vramPct = g.mem_total_mb ? ((g.mem_used_mb / g.mem_total_mb) * 100).toFixed(1) : "--";
    p.innerHTML = `
      <div class="panel-head"><h1>GPU</h1><div class="hw-name">${g.name}</div></div>
      <div class="chart-box">
        <div class="chart-top"><span>GPU 運算使用率 (%)</span><span>${g.util_percent ?? '--'}%</span></div>
        <svg class="main-plot" id="main-gpu"></svg>
      </div>
      <div class="chart-box">
        <div class="chart-top"><span>GPU 溫度 (°C，橘) 與 專屬 VRAM (MB，青)</span><span>${g.temp_c ?? '--'}°C · ${Math.round(g.mem_used_mb||0)}/${Math.round(g.mem_total_mb||0)} MB</span></div>
        <svg class="main-plot" id="main-gpu-temp" style="height:170px;"></svg>
      </div>
      <div class="metrics-grid">
        <div class="metric"><div class="mk">GPU 使用率</div><div class="mv">${g.util_percent ?? '--'}%</div></div>
        <div class="metric"><div class="mk">專屬 GPU 記憶體</div><div class="mv">${Math.round(g.mem_used_mb||0)} MB</div><div class="ms">${vramPct}% / ${Math.round(g.mem_total_mb||0)} MB</div></div>
        <div class="metric"><div class="mk">GPU 溫度</div><div class="mv" style="color:${(g.temp_c||0)>=85?'var(--danger)':(g.temp_c||0)>=75?'var(--warn)':'var(--ok)'}">${g.temp_c ?? '--'}°C</div></div>
        <div class="metric"><div class="mk">即時功耗</div><div class="mv">${g.power_w != null ? g.power_w.toFixed(1)+' W' : 'N/A'}</div><div class="ms">${g.power_limit_w ? '上限 '+g.power_limit_w+' W' : ''}</div></div>
        <div class="metric"><div class="mk">核心 / 顯存時脈</div><div class="mv">${g.clock_gr_mhz ?? '--'} MHz</div><div class="ms">VRAM ${g.clock_mem_mhz ?? '--'} MHz</div></div>
        <div class="metric"><div class="mk">風扇轉速</div><div class="mv">${g.fan_percent != null ? g.fan_percent+'%' : '自動'}</div></div>
      </div>`;
    drawMainChart("main-gpu", [{ data: hist.gpu, color: "#34d399", fill: true }], 100, "%");
    drawMainChart("main-gpu-temp", [{ data: hist.temp, color: "#fb923c", fill: true }], 100, "°C");
  } else if (activeTab === "procs") {
    const rows = (latest.top_processes || []).map(pr =>
      `<tr><td>${pr.pid}</td><td><strong>${pr.name}</strong></td><td>${pr.cpu_percent}%</td><td>${pr.mem_mb.toFixed(1)} MB</td></tr>`
    ).join("");
    p.innerHTML = `
      <div class="panel-head"><h1>耗資源處理程序 (Top 12)</h1><div class="hw-name">每 2 秒更新</div></div>
      <div class="chart-box" style="overflow-x:auto;">
        <table class="proc"><thead><tr><th>PID</th><th>名稱</th><th>CPU %</th><th>記憶體 (RSS)</th></tr></thead><tbody>${rows}</tbody></table>
      </div>`;
  }
}

function updateUI(snap) {
  latest = snap;
  pushHist(hist.cpu, snap.cpu.percent);
  (snap.cpu.per_cpu || []).forEach((v, i) => {
    if (!hist.perCpu[i]) hist.perCpu[i] = [];
    pushHist(hist.perCpu[i], v);
  });
  pushHist(hist.ram, snap.ram.percent);
  pushHist(hist.diskR, snap.disk.read_mbs);
  pushHist(hist.diskW, snap.disk.write_mbs);
  if (snap.gpu.available) {
    pushHist(hist.gpu, snap.gpu.util_percent);
    pushHist(hist.vram, snap.gpu.mem_used_mb);
    pushHist(hist.temp, snap.gpu.temp_c);
    pushHist(hist.power, snap.gpu.power_w);
  }

  document.getElementById("sb-cpu").textContent = `${snap.cpu.percent ?? '--'}% ${snap.cpu.freq_mhz ? (snap.cpu.freq_mhz/1000).toFixed(2)+'GHz' : ''}`;
  document.getElementById("sb-ram").textContent = `${snap.ram.used_gb ?? '--'}/${snap.ram.total_gb ?? '--'} GB (${snap.ram.percent ?? '--'}%)`;
  document.getElementById("sb-disk").textContent = `R ${snap.disk.read_mbs} / W ${snap.disk.write_mbs} MB/s`;
  document.getElementById("sb-gpu").textContent = snap.gpu.available ? `${snap.gpu.util_percent ?? '--'}% · ${snap.gpu.temp_c ?? '--'}°C` : "無 NVIDIA GPU";
  document.getElementById("sb-procs").textContent = `${snap.cpu.processes ?? '--'} 個程序`;

  drawSpark("sp-cpu", hist.cpu, "#38bdf8", 100);
  drawSpark("sp-ram", hist.ram, "#a78bfa", 100);
  drawSpark("sp-disk", hist.diskR.map((v, i) => v + (hist.diskW[i] || 0)), "#2dd4bf", 20);
  drawSpark("sp-gpu", hist.gpu, "#34d399", 100);

  const rec = snap.recording;
  const recBtn = document.getElementById("recBtn");
  const dot = document.getElementById("liveDot");
  if (rec.active) {
    recBtn.className = "rec-on";
    recBtn.textContent = `⏹️ 停止錄製 (${rec.samples} 筆)`;
    dot.className = "dot rec";
    document.getElementById("statusText").textContent = `錄製中：${rec.file_name}`;
  } else {
    recBtn.className = "";
    recBtn.textContent = "🔴 開始錄製 CSV";
    dot.className = paused ? "dot paused" : "dot";
    document.getElementById("statusText").textContent = paused ? "已暫停畫面" : `即時連線 · ${snap.timestamp}`;
  }
  if (!paused) renderPanel();
}

function showToast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.style.display = "block";
  setTimeout(() => { t.style.display = "none"; }, 5500);
}

document.querySelectorAll(".nav-item").forEach(el => {
  el.addEventListener("click", () => {
    document.querySelectorAll(".nav-item").forEach(x => x.classList.remove("active"));
    el.classList.add("active");
    activeTab = el.dataset.tab;
    renderPanel();
  });
});

document.getElementById("pauseBtn").onclick = () => {
  paused = !paused;
  document.getElementById("pauseBtn").textContent = paused ? "▶️ 繼續更新" : "⏸️ 暫停畫面";
  if (!paused && latest) renderPanel();
};
document.getElementById("themeBtn").onclick = () => {
  const light = document.body.classList.toggle("light");
  document.getElementById("themeBtn").textContent = light ? "🌙 暗色" : "☀️ 亮色";
};
document.getElementById("recBtn").onclick = async () => {
  const isRec = latest && latest.recording && latest.recording.active;
  const url = isRec ? "/api/record/stop" : "/api/record/start";
  const res = await fetch(url, { method: "POST" }).then(r => r.json());
  if (res.status === "started") {
    showToast(`開始錄製：${res.csv_path}`);
  } else if (res.status === "stopped") {
    showToast(`已停止錄製（${res.samples} 筆）→ CSV：${res.csv_path}` + (res.html_path ? ` ｜ HTML 報表已產生！` : ""));
  }
};

const es = new EventSource("/events");
es.onmessage = ev => {
  try { updateUI(JSON.parse(ev.data)); } catch (e) {}
};
es.onerror = () => {
  document.getElementById("statusText").textContent = "等待重新連線…";
};
</script>
</body>
</html>
"""


def _pick_free_port(host, start_port):
    for p in range(start_port, start_port + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, p))
                return p
            except OSError:
                continue
    return start_port


def make_handler(collector):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass  # keep terminal clean

        def _send_json(self, obj, code=200):
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                body = DASHBOARD_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/snapshot":
                self._send_json(collector.get_latest() or {})
            elif self.path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                try:
                    while True:
                        snap = collector.get_latest()
                        if snap:
                            payload = f"data: {json.dumps(snap, ensure_ascii=False)}\n\n".encode("utf-8")
                            self.wfile.write(payload)
                            self.wfile.flush()
                        time.sleep(collector.interval)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path == "/api/record/start":
                self._send_json(collector.start_recording())
            elif self.path == "/api/record/stop":
                self._send_json(collector.stop_recording(generate_html=True))
            else:
                self.send_error(404)

    return Handler


class ReusableThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def run_live_monitor(port=8765, interval=1.0, record_csv=None, open_browser=True, out_dir=None):
    host = "127.0.0.1"
    chosen_port = _pick_free_port(host, int(port))
    collector = TelemetryCollector(interval=interval, out_dir=out_dir)
    collector.start()
    if record_csv:
        res = collector.start_recording(record_csv)
        print(f"Auto-recording started -> {res['csv_path']}")

    server = ReusableThreadingHTTPServer((host, chosen_port), make_handler(collector))
    url = f"http://{host}:{chosen_port}"
    print(f"Live Hardware Monitor running at {url} (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Live Hardware Monitor...")
    finally:
        server.shutdown()
        server.server_close()
        collector.stop()


def main():
    parser = argparse.ArgumentParser(description="Task-Manager-style localhost real-time hardware monitor")
    parser.add_argument("--port", "-p", type=int, default=8765, help="Localhost port (default: 8765)")
    parser.add_argument("--interval", "-i", type=float, default=1.0, help="Refresh interval in seconds (default: 1.0)")
    parser.add_argument("--record", "-r", help="Auto-start CSV recording to this path")
    parser.add_argument("--out-dir", help="Default directory for UI one-click CSV recordings")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    args = parser.parse_args()
    run_live_monitor(
        port=args.port,
        interval=args.interval,
        record_csv=args.record,
        open_browser=not args.no_browser,
        out_dir=args.out_dir,
    )


if __name__ == "__main__":
    main()
