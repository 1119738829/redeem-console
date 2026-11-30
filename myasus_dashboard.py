#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyASUS Redeem Dashboard
=======================

Local web console (127.0.0.1) for the injector daemon and redeem worker.

    python myasus_dashboard.py --port 8765

Open http://127.0.0.1:8765
"""

import argparse
import ctypes
import glob
import json
import os
import re
import subprocess
import sys
import time
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE, "daemon_config.json")
DAEMON_SCRIPT = os.path.join(BASE, "myasus_daemon.py")
DAEMON_LOG = os.path.join(BASE, "daemon.log")
DAEMON_PID = os.path.join(BASE, "daemon.pid")
INJECT_LOG = os.path.join(BASE, "auto_inject.log")
REDEEM_SCRIPT = os.path.join(BASE, "redeem_loop.ps1")
REDEEM_LOG = os.path.join(BASE, "redeem_loop.log")
REDEEM_PID = os.path.join(BASE, "redeem.pid")
REDEEM_STOP = os.path.join(BASE, "redeem.stop")
DASH_LOG = os.path.join(BASE, "dashboard.log")
PROBE_SCRIPT = os.path.join(BASE, "common_validate_probe.py")
_PYDIR = os.path.dirname(sys.executable)
PYTHON = os.path.join(_PYDIR, "python.exe") if os.path.exists(os.path.join(_PYDIR, "python.exe")) else sys.executable
PYTHONW = os.path.join(_PYDIR, "pythonw.exe") if os.path.exists(os.path.join(_PYDIR, "pythonw.exe")) else sys.executable
CREATE_NO_WINDOW = 0x08000000

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x00000002
STILL_ACTIVE = 259


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


k32.OpenProcess.restype = wintypes.HANDLE
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.GetExitCodeProcess.restype = wintypes.BOOL
k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]


def rotate(path, max_bytes=2 * 1024 * 1024):
    try:
        if os.path.exists(path) and os.path.getsize(path) > max_bytes:
            old = path + ".old"
            if os.path.exists(old):
                os.remove(old)
            os.replace(path, old)
    except Exception:
        pass


def log(msg):
    try:
        rotate(DASH_LOG)
        with open(DASH_LOG, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def find_pids(exe="AsusMyASUS.exe"):
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    pe = PROCESSENTRY32W()
    pe.dwSize = ctypes.sizeof(pe)
    pids = []
    ok = k32.Process32FirstW(snap, ctypes.byref(pe))
    while ok:
        if pe.szExeFile.lower() == exe.lower():
            pids.append(int(pe.th32ProcessID))
        ok = k32.Process32NextW(snap, ctypes.byref(pe))
    k32.CloseHandle(snap)
    return pids


def pid_alive(pid):
    if not pid:
        return False
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    code = wintypes.DWORD()
    ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return bool(ok) and code.value == STILL_ACTIVE


def read_pid(path):
    try:
        return int(open(path, "r", encoding="utf-8-sig").read().strip().lstrip("\ufeff"))
    except Exception:
        return None


def read_text(path):
    try:
        return open(path, "r", encoding="utf-8", errors="replace").read()
    except Exception:
        return ""


def load_cfg():
    cfg = {"sn": "", "model": "", "cn": ""}
    try:
        if os.path.exists(CONFIG):
            cfg.update(json.load(open(CONFIG, "r", encoding="utf-8")))
    except Exception:
        pass
    return cfg


def session_stats():
    text = read_text(REDEEM_LOG)
    lines = text.splitlines()
    start = -1
    for i, line in enumerate(lines):
        if "=== redeem loop start" in line:
            start = i
    session = lines[start:] if start >= 0 else lines[-400:]
    body = "\n".join(session)
    attempts = len(set(re.findall(r"attempt (\d+): click Redeem NOW", body)))
    if attempts == 0:
        attempts = len(set(re.findall(r"attempt (\d+):", body)))
    failures = len(re.findall(r": failed:", body))
    success = "SUCCESS detected" in body
    last = ""
    for line in reversed(session):
        if line.strip():
            last = line.strip()
            break
    interval = None
    m = re.search(r"interval=([0-9.]+)s", body)
    if m:
        try:
            interval = float(m.group(1))
        except Exception:
            pass
    return {
        "attempts": attempts,
        "failures": failures,
        "success": success,
        "last": last,
        "interval": interval,
    }


def last_activation_link():
    text = read_text(REDEEM_LOG)
    links = re.findall(r"ACTIVATION_LINK=(\S+)", text)
    if links:
        return links[-1]
    try:
        files = sorted(
            glob.glob(os.path.join(BASE, "activation_link_*.txt")),
            key=os.path.getmtime,
        )
        if files:
            return read_text(files[-1]).strip()
    except Exception:
        pass
    return ""


def inject_status(app_pids, cfg):
    """Check auto_inject.log to see whether the current MyASUS PID has been patched."""
    if not app_pids:
        return {
            "state": "no_app",
            "ready": False,
            "pid": None,
            "sn": "",
            "model": "",
            "time": "",
            "label": "App未运行",
        }
    target_sn = (cfg.get("sn") or "").strip()
    lines = read_text(INJECT_LOG).splitlines()[-300:]
    cur_pid = None
    per_pid = {}
    re_attach = re.compile(r"^(\d{2}:\d{2}:\d{2})\s+INFO\s+attaching to AsusMyASUS pid=(\d+)")
    re_write = re.compile(
        r"^(\d{2}:\d{2}:\d{2})\s+INFO\s+write\s+0x[0-9a-fA-F]+\s+<-\s+0x[0-9a-fA-F]+\s+ok=(True|False)\s+readback='([^']*)'(?:\s+model='([^']*)')?"
    )
    for line in lines:
        m = re_attach.match(line)
        if m:
            cur_pid = int(m.group(2))
            per_pid[cur_pid] = None
            continue
        if cur_pid is None:
            continue
        if "AsusMyASUS exited" in line or "no fields left; returning to reconnect loop" in line:
            per_pid[cur_pid] = None
            cur_pid = None
            continue
        mw = re_write.match(line)
        if mw and mw.group(2) == "True":
            per_pid[cur_pid] = {
                "time": mw.group(1),
                "sn": mw.group(3) or "",
                "model": mw.group(4) or "",
            }
    for pid in app_pids:
        last_write = per_pid.get(pid)
        if last_write:
            if not target_sn or last_write["sn"] == target_sn:
                return {
                    "state": "ready",
                    "ready": True,
                    "pid": pid,
                    "sn": last_write["sn"],
                    "model": last_write["model"],
                    "time": last_write["time"],
                    "label": "已就绪 (%s)" % last_write["time"],
                }
            return {
                "state": "mismatch",
                "ready": False,
                "pid": pid,
                "sn": last_write["sn"],
                "model": last_write["model"],
                "time": last_write["time"],
                "label": "SN不一致",
            }
    return {
        "state": "waiting",
        "ready": False,
        "pid": app_pids[0],
        "sn": "",
        "model": "",
        "time": "",
        "label": "等待注入...",
    }


def probe(sn, model):
    if not sn:
        return {"ok": False, "error": "SN 不能为空"}
    if not os.path.exists(PROBE_SCRIPT):
        return {"ok": False, "error": "common_validate_probe.py 不存在"}
    exe = PYTHON if os.path.exists(PYTHON) else sys.executable
    cmd = [exe, PROBE_SCRIPT, "--sn", sn]
    if model:
        cmd += ["--model", model]
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=90,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as e:
        return {"ok": False, "error": repr(e)}
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    keys = []
    m = re.search(r"EventKeys=\[([^\]]*)\]", out)
    if m:
        keys = [x.strip().strip("'\"") for x in m.group(1).split(",") if x.strip()]
    result = None
    m2 = re.search(r"Result=([^ ]+)", out)
    if m2:
        result = m2.group(1)
    loc = None
    m3 = re.search(r"Location='([^']*)'", out)
    if m3:
        loc = m3.group(1)
    state = None
    m4 = re.search(r'"RedeemState":\s*(\d+)', out)
    if m4:
        state = int(m4.group(1))
    req = None
    m5 = re.search(r'"RequestTime":\s*"([^"]+)"', out)
    if m5:
        req = m5.group(1)
    log("probe sn=%s model=%s keys=%s" % (sn, model, keys))
    return {
        "ok": bool(keys),
        "event_keys": keys,
        "result": result,
        "location": loc,
        "redeem_state": state,
        "request_time": req,
        "raw": out[-4000:],
    }


def status():
    cfg = load_cfg()
    dpid = read_pid(DAEMON_PID)
    drun = bool(dpid and pid_alive(dpid))
    epid = None
    for m in re.finditer(r"engine started pid=(\d+)", read_text(DAEMON_LOG)):
        epid = int(m.group(1))
    erun = bool(epid and pid_alive(epid))
    wpid = read_pid(REDEEM_PID)
    wrun = bool(wpid and pid_alive(wpid))
    app_pids = find_pids("AsusMyASUS.exe")
    return {
        "daemon": {"pid": dpid, "running": drun},
        "engine": {"pid": epid, "running": erun},
        "app": {"pids": app_pids},
        "inject": inject_status(app_pids, cfg),
        "config": {
            "sn": cfg.get("sn", ""),
            "model": cfg.get("model", ""),
            "cn": cfg.get("cn", ""),
        },
        "worker": {"pid": wpid, "running": wrun},
        "stats": session_stats(),
        "last_link": last_activation_link(),
    }


def start_worker(interval=3.0, attempts=0, submit_delay=1.5):
    cfg = load_cfg()
    sn, model, cn = cfg.get("sn", ""), cfg.get("model", ""), cfg.get("cn", "")
    if not sn or not cn:
        return {"ok": False, "error": "daemon_config.json 里没有 SN 或 CN"}
    wpid = read_pid(REDEEM_PID)
    if wpid and pid_alive(wpid):
        return {"ok": False, "error": "worker already running pid=%s" % wpid}
    try:
        os.remove(REDEEM_STOP)
    except Exception:
        pass
    try:
        interval = max(0.1, min(60.0, float(interval)))
    except Exception:
        interval = 3.0
    try:
        attempts = max(0, int(attempts))
    except Exception:
        attempts = 0
    try:
        submit_delay = max(0.1, min(5.0, float(submit_delay)))
    except Exception:
        submit_delay = 1.5
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        REDEEM_SCRIPT,
        "-cn",
        cn,
        "-sn",
        sn,
        "-model",
        model,
        "-maxAttempts",
        str(attempts),
        "-interval",
        str(interval),
        "-submitDelay",
        str(submit_delay),
    ]
    p = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW,
        close_fds=True,
    )
    try:
        with open(REDEEM_PID, "w", encoding="utf-8") as f:
            f.write(str(p.pid))
    except Exception:
        pass
    log(
        "worker start pid=%d interval=%s submit=%s attempts=%s"
        % (p.pid, interval, submit_delay, attempts)
    )
    return {"ok": True, "pid": p.pid}


def stop_worker():
    try:
        with open(REDEEM_STOP, "w", encoding="utf-8") as f:
            f.write("stop")
    except Exception as e:
        return {"ok": False, "error": repr(e)}
    wpid = read_pid(REDEEM_PID)
    for _ in range(50):
        if not (wpid and pid_alive(wpid)):
            break
        time.sleep(0.1)
    wpid = read_pid(REDEEM_PID)
    if wpid and pid_alive(wpid):
        subprocess.run(
            ["taskkill", "/PID", str(wpid), "/F"],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
        )
    for path in (REDEEM_PID, REDEEM_STOP):
        try:
            os.remove(path)
        except Exception:
            pass
    log("worker stop pid=%s" % wpid)
    return {"ok": True}


def switch(sn, model, cn):
    if not sn or not model or not cn:
        return {"ok": False, "error": "SN / MODEL / CN 不能为空"}
    stop_worker()
    cmd = [
        sys.executable,
        DAEMON_SCRIPT,
        "switch",
        "--sn",
        sn,
        "--model",
        model,
        "--cn",
        cn,
    ]
    r = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
        timeout=30,
    )
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    log("switch sn=%s model=%s cn=%s rc=%s" % (sn, model, cn, r.returncode))
    return {"ok": r.returncode == 0, "output": out}


def daemon_start():
    dpid = read_pid(DAEMON_PID)
    if dpid and pid_alive(dpid):
        return {"ok": True, "already": True, "pid": dpid}
    exe = PYTHONW if os.path.exists(PYTHONW) else sys.executable
    subprocess.Popen(
        [exe, DAEMON_SCRIPT, "start"],
        creationflags=CREATE_NO_WINDOW,
        close_fds=True,
    )
    log("daemon start requested")
    return {"ok": True}


def daemon_stop():
    r = subprocess.run(
        [sys.executable, DAEMON_SCRIPT, "stop"],
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
        timeout=30,
    )
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    log("daemon stop rc=%s" % r.returncode)
    return {"ok": r.returncode == 0, "output": out}


def clear_log():
    try:
        open(REDEEM_LOG, "w", encoding="utf-8").close()
        log("redeem log cleared")
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": repr(e)}


HTML = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Redeem Console</title>
<style>
:root{--bg:#0b0e14;--panel:#141923;--line:#232b3a;--text:#e6ebf5;--muted:#8b97ad;--good:#43d17a;--warn:#f5b942;--bad:#ff6b6b;--accent:#5aa9ff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 "Segoe UI",system-ui,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:24px}
h1{font-size:20px;margin:0 0 4px}
.sub{color:var(--muted);margin-bottom:18px}
.grid{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin-bottom:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.card .k{color:var(--muted);font-size:12px}
.card .v{font-size:18px;font-weight:600;margin-top:2px;word-break:break-all}
.ok{color:var(--good)} .warn{color:var(--warn)} .bad{color:var(--bad)}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:14px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
label{color:var(--muted);font-size:12px}
input{background:#0f1420;border:1px solid var(--line);color:var(--text);border-radius:8px;padding:8px 10px;outline:none;min-width:0}
input:focus{border-color:var(--accent)}
button{background:#1d2a40;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:8px 14px;cursor:pointer}
button:hover{border-color:var(--accent)}
button.primary{background:#1e5aa8;border-color:#2b6fc4}
button.danger{background:#5a1f28;border-color:#8a2d3a}
button:disabled{opacity:.5;cursor:not-allowed}
.mono{font-family:Consolas,"Cascadia Mono",monospace}
#log{height:360px;overflow:auto;white-space:pre-wrap;background:#080b11;border:1px solid var(--line);border-radius:8px;padding:10px;font-family:Consolas,"Cascadia Mono",monospace;font-size:12px}
.hint{color:var(--muted);font-size:12px;margin-top:8px}
.split{display:grid;grid-template-columns:1.2fr .8fr;gap:14px}
@media(max-width:900px){.grid{grid-template-columns:repeat(2,1fr)}.split{grid-template-columns:1fr}}
</style>
</head>
<body>
<div class="wrap">
  <h1>Redeem Console</h1>
  <div class="sub">仅本机 <span class="mono">127.0.0.1</span> · 注入守护 + 连续兑换 worker</div>

  <div class="grid">
    <div class="card"><div class="k">MyASUS</div><div class="v" id="app">-</div></div>
    <div class="card"><div class="k">守护器</div><div class="v" id="daemon">-</div></div>
    <div class="card"><div class="k">注入引擎</div><div class="v" id="engine">-</div></div>
    <div class="card"><div class="k">注入状态</div><div class="v" id="inject">-</div></div>
    <div class="card"><div class="k">兑换 Worker</div><div class="v" id="worker">-</div></div>
  </div>

  <div class="panel">
    <div class="row">
      <span>当前目标：</span><span class="mono" id="active">-</span>
    </div>
    <div class="row" style="margin-top:10px">
      <span>Attempts <b id="attempts">0</b></span>
      <span>Failures <b id="failures">0</b></span>
      <span>Interval <b id="interval">-</b></span>
    </div>
    <div class="row" style="margin-top:8px">
      <span class="mono" id="last">-</span>
    </div>
    <div class="row" style="margin-top:8px">
      <span>最近激活链接：</span><span class="mono" id="lastLink" style="word-break:break-all">暂无</span>
      <button onclick="copyLink()">复制</button>
    </div>
  </div>

  <div class="panel">
    <div class="row">
      <b>券类型查询（Probe）</b>
      <label>SN</label><input id="probeSn" placeholder="SN" style="width:190px">
      <label>型号</label><input id="probeModel" placeholder="MODEL" style="width:120px">
      <button onclick="probeCoupon()">查询券类型</button>
      <span id="probeResult" class="mono">-</span>
    </div>
    <div class="hint">只读查询，不会兑换；Pro → Gemini_AI_Pro，Plus → Google_AI_Plus。</div>
  </div>

  <div class="split">
    <div class="panel">
      <div class="row">
        <label>间隔(秒)</label><input id="intv" type="number" min="0.1" max="60" step="0.1" value="3" style="width:90px">
        <label>次数(0=无限)</label><input id="attemptsInput" type="number" min="0" max="100000" step="1" value="0" style="width:100px">
        <label>提交前停留(秒)</label><input id="submitDelay" type="number" min="0.1" max="5" step="0.1" value="1.5" style="width:100px">
        <button class="primary" onclick="startRedeem()">开始兑换</button>
        <button class="danger" onclick="stopRedeem()">暂停兑换</button>
        <button onclick="clearLog()">清空日志</button>
      </div>
      <div class="hint">建议先等上方「注入状态」变绿再进券页开始兑换；连续遇到后端/MemberToken 异常时 worker 会自动退避。</div>
      <div class="row" style="margin-top:14px">
        <label>SN</label><input id="sn" placeholder="SN" style="width:190px">
        <label>型号</label><input id="model" placeholder="MODEL" style="width:120px">
        <label>CN</label><input id="cn" placeholder="CN" style="width:80px">
        <button onclick="doSwitch()">切换目标</button>
      </div>
      <div class="row" style="margin-top:10px">
        <button onclick="post('/api/daemon/start',{})">启动守护</button>
        <button onclick="post('/api/daemon/stop',{})">停止守护</button>
      </div>
      <div class="hint">切换目标会先暂停 worker；守护器约 2 秒内重启注入引擎。</div>
    </div>
    <div class="panel">
      <div class="row"><b>实时日志</b><span class="hint" id="logHint"></span></div>
      <pre id="log" class="mono"></pre>
    </div>
  </div>
</div>
<script>
const $ = id => document.getElementById(id);
let filled = false;
async function refresh(){
  try{
    const s = await (await fetch('/api/status', {cache:'no-store'})).json();
    $('app').textContent = s.app.pids.length ? s.app.pids.join(', ') : '未运行';
    $('daemon').textContent = s.daemon.running ? s.daemon.pid : '未运行';
    $('daemon').className = 'v ' + (s.daemon.running ? 'ok' : 'bad');
    $('engine').textContent = s.engine.running ? s.engine.pid : '未运行';
    $('engine').className = 'v ' + (s.engine.running ? 'ok' : 'bad');
    const inj = s.inject || {state:'no_app', label:'-'};
    $('inject').textContent = inj.label || '-';
    $('inject').className = 'v ' + (inj.state === 'ready' ? 'ok' : (inj.state === 'waiting' || inj.state === 'mismatch' ? 'warn' : 'bad'));
    $('worker').textContent = s.worker.running ? s.worker.pid : '已暂停';
    $('worker').className = 'v ' + (s.worker.running ? 'ok' : 'bad');
    $('active').textContent = s.config.sn + ' / ' + s.config.model + ' / ' + s.config.cn;
    $('attempts').textContent = s.stats.attempts;
    $('failures').textContent = s.stats.failures;
    $('interval').textContent = s.stats.interval == null ? '-' : s.stats.interval + 's';
    $('last').textContent = s.stats.last || '-';
    $('lastLink').textContent = s.last_link || '暂无';
    if(!filled){
      if(!$('sn').value) $('sn').value = s.config.sn;
      if(!$('model').value) $('model').value = s.config.model;
      if(!$('cn').value) $('cn').value = s.config.cn;
      if(!$('probeSn').value) $('probeSn').value = s.config.sn;
      if(!$('probeModel').value) $('probeModel').value = s.config.model;
      filled = true;
    }
    const log = await (await fetch('/api/logs?name=redeem&tail=120', {cache:'no-store'})).text();
    const pre = $('log');
    const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
    pre.textContent = log;
    if(atBottom) pre.scrollTop = pre.scrollHeight;
  }catch(e){
    $('last').textContent = '连接失败：' + e;
  }
}
async function post(path, body){
  try{
    const r = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body||{})});
    const j = await r.json();
    if(!j.ok) alert(j.error || j.output || '操作失败');
    refresh();
  }catch(e){ alert('请求失败：' + e); }
}
function startRedeem(){
  const interval = parseFloat($('intv').value) || 3;
  const attempts = parseInt($('attemptsInput').value) || 0;
  const submitDelay = parseFloat($('submitDelay').value) || 1.5;
  post('/api/redeem/start', {interval, attempts, submitDelay});
}
function stopRedeem(){ post('/api/redeem/stop', {}); }
function clearLog(){ post('/api/logs/clear', {}); }
function doSwitch(){
  post('/api/switch', {sn:$('sn').value.trim(), model:$('model').value.trim(), cn:$('cn').value.trim()});
}
async function probeCoupon(){
  const sn=$('probeSn').value.trim(), model=$('probeModel').value.trim();
  $('probeResult').textContent='查询中...';
  try{
    const r=await fetch('/api/probe',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({sn,model})});
    const j=await r.json();
    if(!j.ok){ $('probeResult').textContent='失败: '+(j.error||j.raw||'unknown'); return; }
    $('probeResult').textContent=(j.event_keys.join(', ')||'无券') + (j.redeem_state != null ? ' (RedeemState=' + j.redeem_state + ')' : '');
    if(!$('sn').value) $('sn').value=sn;
    if(!$('model').value) $('model').value=model;
  }catch(e){ $('probeResult').textContent='请求失败: '+e; }
}
function copyLink(){
  const t=$('lastLink').textContent;
  if(!t || t==='暂无'){ alert('还没有激活链接'); return; }
  navigator.clipboard.writeText(t).then(()=>alert('已复制'),()=>alert('复制失败'));
}
setInterval(refresh, 1000);
refresh();
</script>
</body>
</html>'''


class Handler(BaseHTTPRequestHandler):
    server_version = "MyASUSDashboard/1.0"

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            self._send(200, HTML, "text/html; charset=utf-8")
            return
        if u.path == "/api/status":
            self._send(200, status())
            return
        if u.path == "/api/logs":
            q = parse_qs(u.query)
            name = (q.get("name") or ["redeem"])[0]
            try:
                n = max(1, min(500, int((q.get("tail") or ["100"])[0])))
            except Exception:
                n = 100
            path = {"redeem": REDEEM_LOG, "daemon": DAEMON_LOG, "dashboard": DASH_LOG, "inject": INJECT_LOG}.get(name, REDEEM_LOG)
            lines = read_text(path).splitlines()[-n:]
            self._send(200, "\n".join(lines), "text/plain; charset=utf-8")
            return
        self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            data = {}
        try:
            if u.path == "/api/redeem/start":
                res = start_worker(
                    data.get("interval", 3.0),
                    data.get("attempts", 0),
                    data.get("submitDelay", 1.5),
                )
            elif u.path == "/api/redeem/stop":
                res = stop_worker()
            elif u.path == "/api/switch":
                res = switch(
                    str(data.get("sn", "")).strip(),
                    str(data.get("model", "")).strip(),
                    str(data.get("cn", "")).strip(),
                )
            elif u.path == "/api/daemon/start":
                res = daemon_start()
            elif u.path == "/api/daemon/stop":
                res = daemon_stop()
            elif u.path == "/api/logs/clear":
                res = clear_log()
            elif u.path == "/api/probe":
                res = probe(
                    str(data.get("sn", "")).strip(),
                    str(data.get("model", "")).strip(),
                )
            else:
                res = {"ok": False, "error": "not found"}
        except Exception as e:
            res = {"ok": False, "error": repr(e)}
        self._send(200, res)

    def log_message(self, fmt, *args):
        try:
            line = "[%s] %s %s" % (time.strftime("%H:%M:%S"), self.address_string(), fmt % args)
            rotate(DASH_LOG)
            with open(DASH_LOG, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    log("dashboard start http://%s:%d" % (args.host, args.port))
    srv = Server((args.host, args.port), Handler)
    print("MyASUS dashboard: http://%s:%d" % (args.host, args.port), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        log("dashboard stop")


if __name__ == "__main__":
    sys.exit(main())
