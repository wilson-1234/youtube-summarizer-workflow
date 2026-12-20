# -*- coding: utf-8 -*-
"""
local_summarize.py — 用「本機」大型語言模型（Ollama / LM Studio）把逐字稿整理成重點筆記。

設計重點（資料不外流）：
  1. 只允許連到本機迴路位址（127.0.0.1 / ::1 / localhost）。--host 填其他位址會直接拒絕執行。
  2. 啟動時安裝「迴路防護」：攔截 Python 內所有 socket 連線，任何非本機位址一律擋下並記錄。
  3. 忽略系統代理（HTTP_PROXY / HTTPS_PROXY），避免流量被轉到外部代理伺服器。
  4. 終端機輸出只印統計數字，不印逐字稿或筆記內容（若由 AI Agent 呼叫，Agent 也看不到內容）。
  5. 每次執行產生一份 *_隱私稽核.json：記錄輸入檔 SHA-256、每次請求的目的位址與位元組數、被攔截的連線。

子指令：
  check   檢查本機模型伺服器是否在線，列出可用模型（不送任何逐字稿）
  notes   逐字稿（.srt / chapters-text 產生的 .txt / .md）→ 重點筆記 .md

範例：
  python local_summarize.py check
  python local_summarize.py notes "老師時間_逐字稿.srt" -o "老師時間_重點筆記.md" --title "老師時間"
  python local_summarize.py notes in.srt -o out.md --backend lmstudio --model qwen3-4b-instruct

只用 Python 標準函式庫，不需額外安裝套件。
"""
import argparse
import datetime as _dt
import hashlib
import ipaddress
import json
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BACKENDS = {
    "ollama": {"host": "http://127.0.0.1:11434", "model": "qwen3:4b"},
    "lmstudio": {"host": "http://127.0.0.1:1234", "model": ""},
}

# ---------------------------------------------------------------------------
# 1. 迴路防護：Python 程序內任何非本機連線都會被擋下
# ---------------------------------------------------------------------------
BLOCKED_ATTEMPTS = []


def _is_loopback_addr(host):
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


def install_loopback_guard():
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex

    def _check(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0]
            if not _is_loopback_addr(str(host)):
                BLOCKED_ATTEMPTS.append({"time": _now(), "address": f"{host}:{address[1]}"})
                raise ConnectionRefusedError(
                    f"[迴路防護] 已攔截對非本機位址 {host}:{address[1]} 的連線，逐字稿不會被送出。")

    def guarded_connect(self, address):
        _check(self, address)
        return orig_connect(self, address)

    def guarded_connect_ex(self, address):
        _check(self, address)
        return orig_connect_ex(self, address)

    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex


def assert_local_host(url):
    host = urllib.parse.urlparse(url).hostname or ""
    if not _is_loopback_addr(host):
        sys.exit(f"[拒絕執行] --host 必須是本機位址（127.0.0.1 / localhost / ::1），收到：{host}")


# 不走任何系統代理
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _now():
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 2. 讀取逐字稿並切段
# ---------------------------------------------------------------------------
FILLERS = re.compile(r"(嗯+|呃+|欸+|啊+|那個那個|就是說就是說)")


def _srt_to_units(raw):
    units = []
    for blk in re.split(r"\r?\n\s*\r?\n", raw.strip()):
        lines = [l.strip() for l in blk.splitlines() if l.strip()]
        ti = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if ti is None:
            continue
        m = re.search(r"(\d{2}):(\d{2}):(\d{2})", lines[ti])
        ts = f"{m.group(1)}:{m.group(2)}:{m.group(3)}" if m else ""
        txt = FILLERS.sub("", " ".join(lines[ti + 1:])).strip()
        if txt and (not units or units[-1][1] != txt):  # 去掉 Whisper 連續重複
            units.append((ts, txt))
    return units


def load_units(path):
    raw = open(path, encoding="utf-8", errors="ignore").read()
    if path.lower().endswith(".srt"):
        return _srt_to_units(raw)
    units = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"=== \[\d+\] (\d{2}:\d{2}:\d{2})", line)
        units.append((m.group(1) if m else "", line))
    return units


def make_chunks(units, max_chars):
    chunks, cur, cur_len, start = [], [], 0, ""
    for ts, txt in units:
        if cur and cur_len + len(txt) > max_chars:
            chunks.append((start, " ".join(cur)))
            cur, cur_len = [], 0
        if not cur:
            start = ts
        cur.append(txt)
        cur_len += len(txt) + 1
    if cur:
        chunks.append((start, " ".join(cur)))
    return chunks


# ---------------------------------------------------------------------------
# 3. 呼叫本機模型
# ---------------------------------------------------------------------------
class LocalLLM:
    def __init__(self, backend, host, model, num_ctx, temperature, audit):
        self.backend, self.host, self.model = backend, host.rstrip("/"), model
        self.num_ctx, self.temperature, self.audit = num_ctx, temperature, audit

    def _post(self, path, payload, timeout=1800):
        url = self.host + path
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        t0 = time.time()
        with _OPENER.open(req, timeout=timeout) as r:
            resp = r.read()
        self.audit["requests"].append({
            "time": _now(), "url": url, "bytes_sent": len(body), "bytes_received": len(resp),
            "seconds": round(time.time() - t0, 1),
        })
        return json.loads(resp.decode("utf-8"))

    def _get(self, path):
        with _OPENER.open(self.host + path, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))

    def list_models(self):
        if self.backend == "ollama":
            return [m["name"] for m in self._get("/api/tags").get("models", [])]
        return [m["id"] for m in self._get("/v1/models").get("data", [])]

    def chat(self, system, user):
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        if self.backend == "ollama":
            if self.model.lower().startswith("qwen3"):
                # qwen3 的軟開關：雙重保險關閉思考模式（think:false 之外再加 /no_think）
                msgs[-1]["content"] = user + "\n\n/no_think"
            out = self._post("/api/chat", {
                "model": self.model, "messages": msgs, "stream": False, "think": False,
                "options": {"temperature": self.temperature, "num_ctx": self.num_ctx},
            })
            message = out.get("message", {})
            text = message.get("content", "")
            # 稽核只記數量，不記任何文字內容
            self.audit["requests"][-1].update({
                "eval_tokens": out.get("eval_count"),
                "thinking_chars": len(message.get("thinking") or ""),
                "content_chars": len(text),
            })
        else:
            out = self._post("/v1/chat/completions", {
                "model": self.model, "messages": msgs, "temperature": self.temperature, "stream": False,
            })
            text = out["choices"][0]["message"]["content"]
        return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


SYSTEM = ("你是協助學校實驗室整理課程紀錄的助理。一律使用繁體中文（台灣用語）回答。"
          "逐字稿由語音辨識自動產生，可能有錯字或同音字；只根據逐字稿內容整理，不要編造逐字稿沒有的資訊。")

MAP_PROMPT = """以下是一段課程／活動錄音逐字稿（第 {i}/{n} 段，約從 {ts} 開始）。
請條列這一段的重點 5～8 點，每點一句話；保留人名、專有名詞、數字與老師交代的事項。
若有聽不清楚或可能辨識錯誤的地方，在最後加一行「待確認：...」。

逐字稿：
{text}"""

REDUCE_PROMPT = """以下是同一份錄音逐字稿各段落的重點摘要（依時間排序）。
請整合成一份 Markdown 重點筆記，格式如下，不要加入摘要中沒有的內容：

# {title}

## 一句話總結
（一句話）

## 重點整理
（依主題分成 3～6 個 ### 小標，每個小標下用條列，必要時標註大約時間點）

## 關鍵名詞
（條列：名詞 — 簡短說明）

## 待確認事項
（語音辨識可能有誤、需要人工核對的地方；沒有就寫「無」）

各段摘要：
{notes}"""


# ---------------------------------------------------------------------------
# 4. 子指令
# ---------------------------------------------------------------------------
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def cmd_check(args, llm):
    try:
        models = llm.list_models()
    except Exception as e:
        sys.exit(f"無法連到本機 {args.backend} 伺服器 {llm.host}：{e}\n"
                 f"請先啟動 {'Ollama（ollama serve）' if args.backend == 'ollama' else 'LM Studio 的 Local Server'}。")
    print(f"本機 {args.backend} 伺服器在線：{llm.host}")
    print("可用模型：" + (", ".join(models) if models else "（無）"))


def cmd_notes(args, llm, audit):
    units = load_units(args.input)
    if not units:
        sys.exit("讀不到逐字稿內容（檔案是空的，或格式不是 .srt / .txt）。")
    chunks = make_chunks(units, args.chunk_chars)
    total_chars = sum(len(c[1]) for c in chunks)
    audit.update({"input_chars": total_chars, "chunks": len(chunks)})
    print(f"逐字稿 {total_chars:,} 字，切成 {len(chunks)} 段，用本機模型 {llm.model} 整理中…")

    partials = []
    for i, (ts, text) in enumerate(chunks, 1):
        t0 = time.time()
        partials.append(f"【第 {i} 段，約 {ts or '—'} 起】\n" + llm.chat(
            SYSTEM, MAP_PROMPT.format(i=i, n=len(chunks), ts=ts or "—", text=text)))
        print(f"  第 {i}/{len(chunks)} 段完成（{time.time() - t0:.0f} 秒）")

    title = args.title or os.path.splitext(os.path.basename(args.input))[0]
    if len(partials) == 1 and len(chunks[0][1]) < 1500:
        source_notes = partials[0] + "\n\n原始逐字稿：\n" + chunks[0][1]
    else:
        source_notes = "\n\n".join(partials)
    t0 = time.time()
    md = llm.chat(SYSTEM, REDUCE_PROMPT.format(title=title, notes=source_notes))
    print(f"  整合筆記完成（{time.time() - t0:.0f} 秒）")

    footer = (f"\n\n---\n> 本筆記由本機模型 `{llm.model}`（{args.backend}，{llm.host}）於 {_now()} 產生，"
              f"逐字稿未送出本機。稽核紀錄：`{os.path.basename(args.audit)}`\n")
    os.makedirs(os.path.dirname(os.path.abspath(args.output)) or ".", exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        f.write(md + footer)
    if args.keep_partials:
        with open(os.path.splitext(args.output)[0] + "_分段摘要.md", "w", encoding="utf-8") as f:
            f.write("\n\n".join(partials))
    audit["output"] = os.path.abspath(args.output)
    audit["output_sha256"] = sha256_file(args.output)
    print(f"已寫出重點筆記：{args.output}（{os.path.getsize(args.output):,} bytes）")


def main():
    p = argparse.ArgumentParser(description="用本機 LLM（Ollama / LM Studio）整理逐字稿，資料不出本機")
    p.add_argument("--backend", choices=list(BACKENDS), default="ollama")
    p.add_argument("--host", help="本機模型伺服器網址（只接受 127.0.0.1 / localhost / ::1）")
    p.add_argument("--model", help="模型名稱（Ollama 預設 qwen3:4b）")
    p.add_argument("--num-ctx", type=int, default=8192, help="Ollama 上下文長度")
    p.add_argument("--temperature", type=float, default=0.3)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="檢查本機模型伺服器、列出模型")
    pn = sub.add_parser("notes", help="逐字稿 → 重點筆記 .md")
    pn.add_argument("input", help=".srt / chapters-text .txt / .md 逐字稿")
    pn.add_argument("-o", "--output", required=True, help="輸出的重點筆記 .md")
    pn.add_argument("--title", help="筆記標題（預設用檔名）")
    pn.add_argument("--chunk-chars", type=int, default=3000, help="每段送進模型的最大字數")
    pn.add_argument("--audit", help="隱私稽核紀錄 .json（預設：<輸出檔>_隱私稽核.json）")
    pn.add_argument("--keep-partials", action="store_true", help="另存各段摘要")
    pn.add_argument("--monitor-csv", help="系統監控紀錄 .csv（預設：<輸出檔>_系統監控.csv）")
    pn.add_argument("--monitor-interval", type=float, default=2.0, help="系統監控採樣間隔秒數（預設 2.0）")
    pn.add_argument("--no-monitor", action="store_true", help="關閉 CPU/RAM/GPU/溫度監控")
    pn.add_argument("--no-plot", action="store_true", help="關閉監控 CSV 自動繪製互動式 HTML 折線圖")
    args = p.parse_args()

    install_loopback_guard()
    host = args.host or BACKENDS[args.backend]["host"]
    assert_local_host(host)
    model = args.model or BACKENDS[args.backend]["model"]

    audit = {"tool": "local_summarize.py", "started": _now(), "backend": args.backend,
             "endpoint": host, "model": model, "loopback_guard": True, "proxy": "disabled",
             "requests": [], "blocked_attempts": BLOCKED_ATTEMPTS}
    llm = LocalLLM(args.backend, host, model, args.num_ctx, args.temperature, audit)

    if args.cmd == "check":
        return cmd_check(args, llm)

    if not llm.model:
        models = llm.list_models()
        if not models:
            sys.exit("LM Studio 沒有載入任何模型，請先在 LM Studio 載入模型或用 --model 指定。")
        llm.model = audit["model"] = models[0]
    args.audit = args.audit or os.path.splitext(args.output)[0] + "_隱私稽核.json"
    audit.update({"input": os.path.abspath(args.input), "input_sha256": sha256_file(args.input)})

    csv_path = None
    if not args.no_monitor:
        csv_path = args.monitor_csv or (os.path.splitext(os.path.abspath(args.output))[0] + "_系統監控.csv")

    script_dir = os.path.dirname(os.path.abspath(__file__))
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)

    try:
        if csv_path:
            from summarize_video import ResourceMonitor
            with ResourceMonitor(csv_path, interval=args.monitor_interval):
                cmd_notes(args, llm, audit)
            audit["telemetry_csv"] = os.path.abspath(csv_path)
            if not args.no_plot and os.path.exists(csv_path):
                try:
                    from plot_telemetry import render_telemetry_html
                    html_path = render_telemetry_html([csv_path])
                    audit["telemetry_html"] = html_path
                except Exception as pe:
                    print(f"警告：無法產生監控折線圖 HTML（{pe}）")
        else:
            cmd_notes(args, llm, audit)
        audit["status"] = "ok"
    except Exception as e:
        audit["status"] = f"error: {e}"
        raise
    finally:
        audit["finished"] = _now()
        non_local = [r["url"] for r in audit["requests"]
                     if not _is_loopback_addr(urllib.parse.urlparse(r["url"]).hostname or "")]
        audit["verdict"] = ("PASS：所有請求都只送到本機迴路位址" if not non_local and not BLOCKED_ATTEMPTS
                            else f"注意：非本機請求 {non_local}，被攔截 {len(BLOCKED_ATTEMPTS)} 次")
        with open(args.audit, "w", encoding="utf-8") as f:
            json.dump(audit, f, ensure_ascii=False, indent=2)
        print(f"隱私稽核：{audit['verdict']}（{args.audit}）")


if __name__ == "__main__":
    main()
