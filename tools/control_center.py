# -*- coding: utf-8 -*-
"""OpenDive 控制中心（Windows 图形界面，可打包为独立 EXE）。

功能：
  - 一键配置本机：全新 Windows 电脑上从零自动装好 Python 3.12、依赖、语音模型、FFmpeg、证书、.env 与桌面快捷方式；
  - 一键启动 / 停止 OpenDive（本机 HTTPS 网关 + PyQt5 托盘客户端），不启动任何大模型；
  - 实时状态：模型服务（OpenAI 兼容接口）可达性、网关、客户端进程；
  - 参数设置：模型接口地址、模型名、网关地址/端口、访问令牌，写入 <安装目录>\\.env；
  - 原理说明：客户端 / 网关 / 模型服务 的职责与数据流；
  - 运行日志：查看 gateway.log / client.log / launcher.log / setup.log。
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import psutil
from PyQt5 import QtCore, QtGui, QtWidgets

import bootstrap


# --------------------------------------------------------------------------- #
# 路径与配置
# --------------------------------------------------------------------------- #
def detect_root() -> Path:
    """确定安装根目录。

    - 开发模式：tools 的上一级；
    - EXE 模式：EXE 所在目录（如果它已经是安装目录）；
    - 否则（比如把 EXE 单独放到「下载」文件夹里双击）：优先使用 D:\\OpenDive，
      没有 D 盘时退回 EXE 所在目录；可用环境变量 OPENDIVE_HOME 强制指定。
    """
    override = os.environ.get("OPENDIVE_HOME", "").strip()
    if override:
        return Path(override)
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
    else:
        exe_dir = Path(__file__).resolve().parent.parent
    if bootstrap.is_install_root(exe_dir):
        return exe_dir
    if Path("D:/").exists():
        return Path("D:/OpenDive")
    return exe_dir


ROOT = detect_root()
VENV = ROOT / ".venv" / "Scripts"
PYTHON = VENV / "python.exe"
ENV_PATH = ROOT / ".env"
LOG_DIR = ROOT / "logs"
ICON_PATH = ROOT / "bin" / "opendive.ico"
CREATE_NO_WINDOW = 0x08000000


def trace(msg: str) -> None:
    """轻量运行轨迹（logs/trace.log），用于排查启动卡住问题；超过 256KB 自动轮转。"""
    try:
        LOG_DIR.mkdir(exist_ok=True)
        p = LOG_DIR / "trace.log"
        if p.is_file() and p.stat().st_size > 262144:
            try:
                p.replace(LOG_DIR / "trace.old.log")
            except OSError:
                pass
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}][t{threading.get_ident() % 100000}] {msg}\n")
    except OSError:
        pass


VP_DIR = Path.home() / ".opendive"
VP_STATE = VP_DIR / "voiceprint.json"
VP_CLI = ROOT / "tools" / "voiceprint_cli.py"
VP_MODELS = (
    ("eres2netv2", "client/models/3dspeaker_eres2netv2.onnx", 70_000_000, "ERes2NetV2（3D-Speaker 中文 16k · 192 维）"),
    ("campplus", "client/models/3dspeaker_campplus.onnx", 28_000_000, "CAM++（3D-Speaker 中文 16k · 192 维）"),
)
VP_LEVELS = (
    ("loose", "宽松（更容易放行）"),
    ("standard", "标准（推荐）"),
    ("strict", "严格（只认非常像的声音）"),
)
VP_LEVEL_NAMES = {"loose": "宽松", "standard": "标准", "strict": "严格"}
VP_LEVEL_THRESH = {
    "eres2netv2": {"loose": (0.36, 0.22), "standard": (0.45, 0.28), "strict": (0.55, 0.35)},
    "campplus": {"loose": (0.42, 0.25), "standard": (0.48, 0.30), "strict": (0.56, 0.36)},
}

DEFAULTS = {
    "OPENDIVE_VLLM_URL": "http://127.0.0.1:8145/v1",
    "OPENDIVE_VLLM_MODEL": "Qwen4-35B-A3B-FP8",
    "OPENDIVE_VLLM_API_KEY": "",
    "OPENDIVE_GATEWAY_HOST": "127.0.0.1",
    "OPENDIVE_GATEWAY_PORT": "8151",
    "OPENDIVE_TOKEN": "",
    "OPENDIVE_CPU_GATEWAY": "1",
    "OPENDIVE_ASR_MODEL": "",
    "OPENDIVE_ASR_BACKEND": "cpu",
    "OPENDIVE_ASR_THREADS": "4",
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if ENV_PATH.is_file():
        for raw in ENV_PATH.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k:
                cfg[k] = v
    if not cfg.get("OPENDIVE_TOKEN"):
        cfg["OPENDIVE_TOKEN"] = secrets.token_hex(32)
    if not cfg.get("OPENDIVE_CPU_GATEWAY"):
        cfg["OPENDIVE_CPU_GATEWAY"] = "1"
    if not cfg.get("OPENDIVE_GATEWAY_HOST"):
        cfg["OPENDIVE_GATEWAY_HOST"] = "127.0.0.1"
    if not cfg.get("OPENDIVE_GATEWAY_PORT"):
        cfg["OPENDIVE_GATEWAY_PORT"] = "8151"
    return cfg


def save_config(cfg: dict) -> None:
    host = cfg["OPENDIVE_GATEWAY_HOST"].strip() or "127.0.0.1"
    port = str(int(cfg["OPENDIVE_GATEWAY_PORT"]))
    cfg["OPENDIVE_GATEWAY_HOST"] = host
    cfg["OPENDIVE_GATEWAY_PORT"] = port
    cfg["OPENDIVE_SERVER"] = f"wss://{host}:{port}/ws/skydive-native"
    text = (
        "# OpenDive 本地单机配置（由「OpenDive 控制中心」维护，也可手动编辑）\n"
        f"OPENDIVE_SERVER={cfg['OPENDIVE_SERVER']}\n"
        f"OPENDIVE_TOKEN={cfg['OPENDIVE_TOKEN']}\n"
        f"OPENDIVE_VLLM_URL={cfg['OPENDIVE_VLLM_URL'].rstrip('/')}\n"
        f"OPENDIVE_VLLM_MODEL={cfg['OPENDIVE_VLLM_MODEL']}\n"
        f"OPENDIVE_VLLM_API_KEY={cfg.get('OPENDIVE_VLLM_API_KEY', '')}\n"
        f"OPENDIVE_GATEWAY_HOST={host}\n"
        f"OPENDIVE_GATEWAY_PORT={port}\n"
        f"OPENDIVE_CPU_GATEWAY={cfg.get('OPENDIVE_CPU_GATEWAY', '1')}\n"
        f"OPENDIVE_ASR_MODEL={cfg.get('OPENDIVE_ASR_MODEL', '')}\n"
        f"OPENDIVE_ASR_BACKEND={cfg.get('OPENDIVE_ASR_BACKEND', 'cpu')}\n"
        f"OPENDIVE_ASR_THREADS={cfg.get('OPENDIVE_ASR_THREADS', '4')}\n"
    )
    ENV_PATH.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- #
# 进程与服务控制（纯逻辑，不依赖 Qt）
# --------------------------------------------------------------------------- #
def port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=0.5):
            return True
    except OSError:
        return False


def pids_matching(needle: str) -> list[int]:
    """按命令行关键字查找 python 进程。

    只对 python*.exe / py*.exe 读取命令行：系统里其他进程（受保护进程、大内存进程）
    读取命令行很慢，全部遍历可能让启动卡住数秒甚至更久。
    """
    hitle = needle.lower()
    me = os.getpid()
    pids: list[int] = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            pid = p.info.get("pid")
            if not pid or pid == me:
                continue
            name = (p.info.get("name") or "").lower()
            if not (name.startswith("python") or name in ("py.exe", "pyw.exe")):
                continue
            cmd = " ".join(p.cmdline() or [])
        except (psutil.Error, OSError):
            continue
        if hitle in cmd.lower():
            pids.append(pid)
    return pids


def kill_matching(needle: str, timeout: float = 3.0) -> None:
    procs = []
    for pid in pids_matching(needle):
        try:
            procs.append(psutil.Process(pid))
        except psutil.NoSuchProcess:
            continue
    if procs:
        trace(f"kill {needle}: {[p.pid for p in procs]}")
    for p in procs:
        try:
            p.terminate()
        except psutil.NoSuchProcess:
            pass
    deadline = time.time() + timeout
    for p in procs:
        try:
            p.wait(timeout=max(0.1, deadline - time.time()))
        except psutil.TimeoutExpired:
            try:
                p.kill()
            except psutil.NoSuchProcess:
                pass
        except psutil.NoSuchProcess:
            pass
    if procs:
        trace(f"kill done {needle}")


def child_env() -> dict:
    env = os.environ.copy()
    env["PATH"] = f"{ROOT / 'bin'}{os.pathsep}{VENV}{os.pathsep}" + env.get("PATH", "")
    env["PYTHONUTF8"] = "1"
    return env


def spawn(cmd: list[str], log_name: str) -> None:
    LOG_DIR.mkdir(exist_ok=True)
    out = open(LOG_DIR / log_name, "ab", buffering=0)
    trace(f"spawn {cmd}")
    p = subprocess.Popen(
        cmd,
        cwd=str(ROOT),
        env=child_env(),
        stdin=subprocess.DEVNULL,
        stdout=out,
        stderr=subprocess.STDOUT,
        creationflags=CREATE_NO_WINDOW,
    )
    trace(f"spawned pid={p.pid}")


def gateway_healthy(cfg: dict, timeout: float = 1.5) -> bool:
    """网关端口已监听且 /api/health 返回 OpenDive-Gateway 才算真正就绪。"""
    host = str(cfg.get("OPENDIVE_GATEWAY_HOST", "127.0.0.1")).strip() or "127.0.0.1"
    if host in ("0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    port = int(cfg.get("OPENDIVE_GATEWAY_PORT", "8151"))
    ctx = ssl._create_unverified_context()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    try:
        with opener.open(f"https://{host}:{port}/api/health", timeout=timeout) as r:
            body = r.read(400).decode("utf-8", "replace")
            return "OpenDive-Gateway" in body
    except Exception:  # noqa: BLE001
        return False


def wait_gateway(cfg: dict, timeout: float) -> bool:
    """轮询直到网关 HTTP 健康检查通过（只看端口会被其他程序或半启动状态骗过）。"""
    t0 = time.time()
    end = t0 + timeout
    n = 0
    last_err = ""
    while True:
        n += 1
        if gateway_healthy(cfg):
            trace(f"gateway healthy after {n} probes / {time.time() - t0:.1f}s")
            return True
        if time.time() >= end:
            break
        time.sleep(0.25)
    trace(f"gateway NOT healthy after {timeout:.0f}s ({n} probes)")
    return False


def _spawn_gateway() -> None:
    spawn([str(PYTHON), str(ROOT / "start_gateway_win.py")], "gateway.log")


def restart_gateway(cfg: dict, wait: float = 30.0) -> bool:
    """杀掉旧网关 → 重新拉起 → 等到健康检查通过（失败也不重复杀进程，只继续等）。"""
    trace(f"restart_gateway wait={wait}")
    kill_matching("start_gateway_win.py")
    _spawn_gateway()
    if wait_gateway(cfg, wait):
        return True
    # 首次启动或杀毒软件扫描时可能偏慢：继续多等一会儿，不再重启进程
    return wait_gateway(cfg, 10.0)


def ensure_gateway(cfg: dict, wait: float = 30.0) -> bool:
    """网关已经健康就直接复用，不重启；否则拉起一个新的。"""
    if gateway_healthy(cfg):
        trace("ensure_gateway: already healthy")
        return True
    kill_matching("start_gateway_win.py")
    _spawn_gateway()
    if wait_gateway(cfg, wait):
        return True
    return wait_gateway(cfg, 10.0)


# 「仅重启网关」按钮沿用这个名字
start_gateway = restart_gateway


def gateway_log_tail(n: int = 3) -> str:
    try:
        lines = [x.strip() for x in (LOG_DIR / "gateway.log").read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
        return " | ".join(lines[-n:])[-220:]
    except OSError:
        return ""


def start_client() -> None:
    kill_matching("opendive_app.py")
    spawn([str(PYTHON), str(ROOT / "client" / "opendive_app.py")], "client.log")


def stop_client() -> None:
    kill_matching("opendive_app.py")


def stop_gateway() -> None:
    kill_matching("start_gateway_win.py")


def stop_all() -> None:
    stop_client()
    stop_gateway()


def start_all(cfg: dict, restart_gateway_flag: bool = False) -> tuple[bool, str]:
    """启动/确保 OpenDive 运行。客户端总是重启（加载最新配置/令牌），网关默认复用已健康的实例。"""
    trace(f"start_all: restart_gateway_flag={restart_gateway_flag}")
    stop_client()
    if restart_gateway_flag:
        gw_ok = restart_gateway(cfg)
    else:
        gw_ok = ensure_gateway(cfg)
    trace(f"start_all: gw_ok={gw_ok}, start_client")
    start_client()
    if gw_ok:
        return True, "已启动网关与客户端。右下角托盘出现云朵图标后，左键点击或按 Alt+D 唤醒。"
    tail = gateway_log_tail(2)
    extra = f"\n网关日志最后输出：{tail}" if tail else ""
    return False, "网关未能在限定时间内就绪，请查看 gateway.log。" + extra


def fetch_status(cfg: dict) -> dict:
    host = cfg.get("OPENDIVE_GATEWAY_HOST", "127.0.0.1")
    port = int(cfg.get("OPENDIVE_GATEWAY_PORT", "8151"))
    st: dict = {
        "gateway_proc": bool(pids_matching("start_gateway_win.py")),
        "client_proc": bool(pids_matching("opendive_app.py")),
        "gateway_up": port_open(host, port),
        "health": None,
        "model_ok": False,
        "model_ids": [],
        "model_error": "",
        "cfg": dict(cfg),
    }
    direct = urllib.request.ProxyHandler({})  # 本机回环地址不走系统代理
    if st["gateway_up"]:
        ctx = ssl._create_unverified_context()
        try:
            opener = urllib.request.build_opener(direct, urllib.request.HTTPSHandler(context=ctx))
            with opener.open(f"https://{host}:{port}/api/health", timeout=3.0) as r:
                st["health"] = json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:  # noqa: BLE001
            st["health"] = {"error": str(e)}

    base = (cfg.get("OPENDIVE_VLLM_URL") or DEFAULTS["OPENDIVE_VLLM_URL"]).rstrip("/")
    api_key = (cfg.get("OPENDIVE_VLLM_API_KEY") or "").strip()
    try:
        opener = urllib.request.build_opener(direct)
        req = urllib.request.Request(base + "/models")
        if api_key:
            req.add_header("Authorization", "Bearer " + api_key)
        with opener.open(req, timeout=1.5) as r:
            raw = json.loads(r.read().decode("utf-8", "replace"))
            ids = [str(m.get("id")) for m in raw.get("data", []) if isinstance(m, dict) and m.get("id")]
            st["model_ok"] = 200 <= getattr(r, "status", 200) < 300
            st["model_ids"] = ids
    except Exception as e:  # noqa: BLE001
        st["model_error"] = f"{type(e).__name__}: {e}"
    return st


def tail_file(path: Path, max_bytes: int = 60000) -> str:
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
            data = f.read()
        return data.decode("utf-8", "replace")
    except FileNotFoundError:
        return f"（暂无 {path.name}）"
    except OSError as e:
        return f"（读取失败：{e}）"


# --------------------------------------------------------------------------- #
# Qt 界面
# --------------------------------------------------------------------------- #
QSS = """
QWidget { background:#0b1220; color:#e2e8f0; font-family:'Microsoft YaHei UI','Segoe UI',sans-serif; font-size:13px; }
QLabel#bannerTitle { font-size:22px; font-weight:800; color:#ffffff; background:transparent; }
QLabel#bannerSub { font-size:12px; color:#dbeafe; background:transparent; }
QFrame#banner { background:qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #0891b2, stop:0.55 #2563eb, stop:1 #4f46e5); border-radius:12px; }
QFrame#card { background:#0f1a2e; border:1px solid #1e3a5f; border-radius:10px; }
QLabel#cardTitle { color:#7dd3fc; font-weight:700; background:transparent; }
QLabel#cardState { font-size:15px; font-weight:700; background:transparent; }
QLabel#cardDetail { color:#94a3b8; font-size:12px; background:transparent; }
QLineEdit, QPlainTextEdit, QTextBrowser, QComboBox { background:#0f172a; border:1px solid #334155; border-radius:6px; padding:6px; color:#e2e8f0; selection-background-color:#0284c7; }
QLineEdit:focus, QPlainTextEdit:focus { border:1px solid #22d3ee; }
QPushButton { background:#1e293b; border:1px solid #334155; border-radius:8px; padding:8px 14px; color:#e2e8f0; }
QPushButton:hover { background:#27364d; }
QPushButton:disabled { color:#64748b; }
QPushButton#primary { background:qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #06b6d4, stop:1 #4f46e5); border:none; font-weight:700; color:#ffffff; padding:10px 20px; }
QPushButton#primary:hover { background:qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #22d3ee, stop:1 #6366f1); }
QPushButton#primary:disabled { background:#1e293b; color:#64748b; }
QPushButton#danger { background:#5b1a1a; border:1px solid #b91c1c; }
QPushButton#danger:disabled { background:#241417; color:#64748b; }
QTabWidget::pane { border:none; top:-1px; }
QTabBar::tab { background:#0f172a; color:#94a3b8; padding:8px 18px; margin-right:4px; border-radius:6px; }
QTabBar::tab:selected { background:#1e293b; color:#22d3ee; font-weight:700; }
QGroupBox { border:1px solid #1e3a5f; border-radius:10px; margin-top:12px; padding:12px 10px 10px 10px; background:#0f1a2e; }
QGroupBox::title { subcontrol-origin: margin; left:12px; padding:0 6px; color:#7dd3fc; font-weight:700; }
QCheckBox { background:transparent; spacing:8px; color:#e2e8f0; }
QCheckBox::indicator { width:16px; height:16px; border:1px solid #64748b; border-radius:4px; background:#0f172a; }
QCheckBox::indicator:checked { background:#06b6d4; border:1px solid #22d3ee; }
QCheckBox::indicator:disabled { border:1px solid #334155; }
QCheckBox:disabled { color:#64748b; }
"""

PRINCIPLE_HTML = """
<html><body style="color:#e2e8f0; font-family:'Microsoft YaHei UI'; font-size:13px; line-height:1.65;">
<h3 style="color:#22d3ee;">OpenDive 是怎么工作的</h3>
<p>整个软件由 <b>三块</b> 组成，全部跑在你这台电脑上：</p>
<table cellpadding="6" cellspacing="0" style="border-collapse:collapse;">
<tr><td style="color:#7dd3fc; width:120px; vertical-align:top;"><b>① 桌面客户端</b></td>
<td><code>D:\\OpenDive\\client\\opendive_app.py</code>（PyQt5 托盘程序）<br>
负责：托盘图标与悬浮云朵球、<b>本地语音</b>（Silero VAD 检测说话 → Qwen3-ASR-0.6B-Q8_0 准确识别语音 → ERes2NetV2 声纹判断是不是主人）、<b>抓屏</b>（FFmpeg 以 2 fps 抓 1080p 画面，H.264 编码后经 WSS 发给网关）、<b>UI 自动化</b>（读取窗口控件树）、<b>执行动作</b>（模拟键盘鼠标、切窗口、打开应用、本地快捷指令）和记忆库。<br>
默认托盘待机：不开麦克风、不抓屏。</td></tr>
<tr><td style="color:#7dd3fc; vertical-align:top;"><b>② 本地网关</b></td>
<td><code>D:\\OpenDive\\server\\gateway.py</code>（FastAPI，HTTPS + WSS，端口 8151）<br>
负责：接收客户端发来的文字指令、声纹分数、画面帧（解码 H.264）与控件树；拼装成提示词发给模型服务；解析模型返回的 JSON 动作并最多执行 10 步（状态账本防迷路）；支持喊停急停、中途纠偏、下一任务排队、敏感操作审批。<br>
网关<b>不跑大模型</b>，只做编排，CPU 占用很低。</td></tr>
<tr><td style="color:#7dd3fc; vertical-align:top;"><b>③ 模型服务</b></td>
<td>任意 <b>OpenAI 兼容</b> 的本地推理服务（<code>/v1/chat/completions</code>，需支持图片输入 <code>image_url</code>）。<br>
网关默认去 <code>http://127.0.0.1:8145/v1</code> 找模型 <code>Qwen4-35B-A3B-FP8</code>，可在「参数设置」里改成你自己的端口与模型名。<br>
<b>控制中心不会替你启动模型</b>：模型服务没开时，界面和语音都在，但发指令后模型规划会失败并提示异常。</td></tr>
</table>
<h4 style="color:#22d3ee;">一次对话的数据流</h4>
<pre style="background:#0f172a; color:#a5f3fc; padding:10px; border-radius:8px; white-space:pre-wrap;">你点击托盘 / 按 Alt+D 唤醒
→ 客户端：麦克风 → VAD 切句 → Qwen3-ASR 转文字 → ERes2NetV2 声纹校验（音频不离开本机）
→ 客户端 → 网关(8151)：约 150 字节文字 + 声纹分数 + 最近一帧 1080p 画面 + UI 控件树
→ 网关 → 模型服务：截图 + 控件列表 + 你的话 + 记忆 → 要求返回 JSON 动作
→ 模型：返回 JSON（点击坐标 / 输入文字 / 滚动 / 画圈 / 讲解卡片 / 是否在对我说话 …）
→ 网关：校验、更新步骤账本，下发给客户端执行
→ 客户端：Win32 模拟键鼠执行，屏幕上画红圈和讲解卡片；随后抓新一帧继续下一步（最多 10 步）</pre>
<h4 style="color:#22d3ee;">操作方式</h4>
<ul>
<li><b>启动</b>：本控制中心点「一键启动」或双击桌面「OpenDive 控制中心」→ 右下角托盘出现蓝色云朵图标。</li>
<li><b>唤醒 / 待机</b>：左键单击托盘图标；或按 <code>Alt+D</code> 直接在屏幕上圈选问题区域让它讲解。右键托盘可调设置和退出。</li>
<li><b>急停 / 纠偏</b>：按 <code>Esc</code> 清除标注或急停；执行过程中直接说话即可打断或追加要求。</li>
<li><b>本地快捷指令</b>（打开计算器/记事本/浏览器、调音量、滚屏、复制粘贴等）不走模型，由客户端直接完成。</li>
</ul>
<h4 style="color:#22d3ee;">全新电脑的一键初始化</h4>
<p>如果这台电脑从未配置过任何环境，打开本控制中心（或桌面「OpenDive 一键配置」快捷方式），在「一键配置」标签点一下「一键配置本机」，程序会在后台自动完成全部本机设置，所有内容只写入安装目录，不改动系统 Python 和环境变量：</p>
<pre style="background:#0f172a; color:#a5f3fc; padding:10px; border-radius:8px; white-space:pre-wrap;">① 准备安装目录（bin / certs / logs / client\\models 等）
② 下载 uv（包管理器）→ &lt;安装目录&gt;\\bin\\uv.exe
③ 用 uv 安装 Python 3.12 独立运行时 → &lt;安装目录&gt;\\.python，并创建虚拟环境 .venv
④ 下载 OpenDive 源码（GitHub 加速镜像，失败自动回退）
⑤ 通过国内 PyPI 镜像安装客户端 + 网关全部依赖（PyQt5、sherpa-onnx、FastAPI 等，另装 pylnk3、cryptography）
⑥ 多线程下载端侧语音/声纹模型（Silero VAD、ERes2NetV2、CAM++、SenseVoice 回退）
⑦ 多线程下载 FFmpeg（约 120 MB）并解压出 bin\\ffmpeg.exe
⑧ 生成应用图标、本地网关自签 TLS 证书、随机访问令牌 .env、两个启动器脚本
⑨ 在桌面创建「OpenDive 控制中心」和「OpenDive 一键配置」两个标准快捷方式
⑩ 清理全部下载缓存与临时文件</pre>
<p>每一步都是幂等的：已完成的会自动跳过，所以再次点击「一键配置本机」只会补齐缺失的部分，也可用来修复被误删的文件。配置过程与结果记录在 <code>logs\\setup.log</code>。配置完成后可勾选自动启动，或回「控制台」点「一键启动 OpenDive」。</p>
<h4 style="color:#22d3ee;">参数与文件位置</h4>
<ul>
<li><code>D:\\OpenDive\\.env</code>：所有配置（模型地址、模型名、网关地址/端口、访问令牌）。在「参数设置」里保存会自动重写并重启网关/客户端。</li>
<li><code>D:\\OpenDive\\logs\\</code>：gateway.log（网关日志）、client.log（客户端日志）、launcher.log（启动记录）、setup.log（一键配置日志）。</li>
<li><code>D:\\OpenDive\\client\\models\\</code>：端侧 VAD / 声纹模型与 SenseVoice 回退模型；Qwen3-ASR GGUF 路径由 .env 中的 OPENDIVE_ASR_MODEL 指定。</li>
<li><code>D:\\OpenDive\\bin\\ffmpeg.exe</code>：抓屏与 H.264 编码用。</li>
<li><code>D:\\OpenDive\\.venv</code>：Python 3.12 独立环境（客户端 + 网关依赖）。</li>
</ul>
<p style="color:#94a3b8;">隐私：默认待机时不开麦不抓屏；唤醒后音频在本机识别，只有文字、画面、控件信息与声纹分数会发到网关和模型服务。</p>
</body></html>
"""


class StatusThread(QtCore.QThread):
    status = QtCore.pyqtSignal(dict)

    def __init__(self, cfg_holder: dict, parent=None):
        super().__init__(parent)
        self.cfg_holder = cfg_holder
        self._stop = False

    def run(self) -> None:
        while not self._stop:
            try:
                st = fetch_status(self.cfg_holder["cfg"])
                self.status.emit(st)
            except Exception:  # noqa: BLE001
                pass
            for _ in range(20):
                if self._stop:
                    return
                time.sleep(0.1)

    def stop(self) -> None:
        self._stop = True


class ProbeThread(QtCore.QThread):
    """后台检测本机各组件配置状态（full=True 时会做依赖导入校验）。"""

    done = QtCore.pyqtSignal(list)

    def __init__(self, root: Path, full: bool, parent=None):
        super().__init__(parent)
        self.root = root
        self.full = full

    def run(self) -> None:
        try:
            items = bootstrap.probe(self.root, full=self.full)
        except Exception:  # noqa: BLE001
            items = []
        self.done.emit(items)


class SetupThread(QtCore.QThread):
    """后台执行一键配置（bootstrap.run_setup），通过信号把日志/进度送回界面。"""

    log_line = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, str)
    finished_setup = QtCore.pyqtSignal(bool, str)

    def __init__(self, root: Path, opts: dict, parent=None):
        super().__init__(parent)
        self.root = root
        self.opts = opts
        self.cancel_event = threading.Event()

    def run(self) -> None:  # noqa: D401
        try:
            ok, msg = bootstrap.run_setup(
                self.root,
                self.opts,
                on_log=self.log_line.emit,
                on_progress=self.progress.emit,
                cancel=self.cancel_event,
            )
        except Exception as e:  # noqa: BLE001
            ok, msg = False, f"未预期的错误：{type(e).__name__}: {e}"
        self.finished_setup.emit(ok, msg)

    def cancel(self) -> None:
        self.cancel_event.set()


class ControlCenter(QtWidgets.QMainWindow):
    # 后台线程完成后通过这个信号切回主线程（工作线程里 QTimer.singleShot 不会触发）
    _done_sig = QtCore.pyqtSignal(object)
    _vp_line_sig = QtCore.pyqtSignal(str)
    _vp_done_sig = QtCore.pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.cfg_holder = {"cfg": self.cfg}
        self._busy = False
        self._setup_running = False
        self.setup_thread: SetupThread | None = None
        self.probe_thread: ProbeThread | None = None
        self._first_probe = True
        self.setup_rows: dict[str, tuple] = {}
        self._vp_running = False
        self._vp_syncing = False
        self._done_sig.connect(self._on_done_cb)
        self._vp_line_sig.connect(self._on_vp_line)
        self._vp_done_sig.connect(self._on_vp_done)

        self.setWindowTitle("OpenDive 控制中心")
        self.resize(1020, 820)
        self.setMinimumSize(920, 720)
        if ICON_PATH.is_file():
            self.setWindowIcon(QtGui.QIcon(str(ICON_PATH)))

        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(16, 16, 16, 12)
        root.setSpacing(12)

        # 顶部横幅
        banner = QtWidgets.QFrame()
        banner.setObjectName("banner")
        bl = QtWidgets.QVBoxLayout(banner)
        bl.setContentsMargins(18, 12, 18, 12)
        t1 = QtWidgets.QLabel("OpenDive 控制中心")
        t1.setObjectName("bannerTitle")
        t2 = QtWidgets.QLabel("全新电脑一键配置 + 本机网关与桌面语音视觉客户端的启动与参数面板（不启动大模型）")
        t2.setObjectName("bannerSub")
        bl.addWidget(t1)
        bl.addWidget(t2)
        root.addWidget(banner)

        self.tabs = QtWidgets.QTabWidget()
        root.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_dashboard(), "控制台")
        self.tabs.addTab(self._build_setup(), "一键配置")
        self.tabs.addTab(self._build_settings(), "参数设置")
        self.tabs.addTab(self._build_voiceprint(), "声纹")
        self.tabs.addTab(self._build_principle(), "原理说明")
        self.tabs.addTab(self._build_logs(), "运行日志")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # 状态轮询线程
        self.status_thread = StatusThread(self.cfg_holder, self)
        self.status_thread.status.connect(self._apply_status)
        self.status_thread.start()

        # 日志自动刷新
        self.log_timer = QtCore.QTimer(self)
        self.log_timer.timeout.connect(self._refresh_log)
        self.log_timer.start(2000)

        self._log("OpenDive 控制中心已就绪。安装目录：" + str(ROOT))
        self._apply_status({})

        # 启动后检测本机配置状态（首次未配置会自动跳到「一键配置」）
        QtCore.QTimer.singleShot(150, lambda: self._probe_setup_async(full=True))

    # ------------------------------------------------------------------ #
    def _build_dashboard(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(12)

        cards = QtWidgets.QHBoxLayout()
        cards.setSpacing(12)
        self.card_model = self._make_card("模型服务（OpenAI 兼容）")
        self.card_gateway = self._make_card("本地网关 :8151")
        self.card_client = self._make_card("桌面客户端（托盘）")
        cards.addWidget(self.card_model[0], 1)
        cards.addWidget(self.card_gateway[0], 1)
        cards.addWidget(self.card_client[0], 1)
        lay.addLayout(cards)

        self.setup_hint = QtWidgets.QLabel("")
        self.setup_hint.setWordWrap(True)
        self.setup_hint.setVisible(False)
        self.setup_hint.setStyleSheet(
            "color:#fef3c7; background:#3b2a0f; border:1px solid #92400e; border-radius:8px; padding:9px 12px; font-size:13px;"
        )
        lay.addWidget(self.setup_hint)

        self.model_hint = QtWidgets.QLabel("")
        self.model_hint.setWordWrap(True)
        self.model_hint.setStyleSheet("color:#fbbf24; background:#1e293b; border:1px solid #78350f; border-radius:8px; padding:8px 10px;")
        lay.addWidget(self.model_hint)

        btns = QtWidgets.QHBoxLayout()
        btns.setSpacing(10)
        self.btn_start = QtWidgets.QPushButton("▶  一键启动 OpenDive")
        self.btn_start.setObjectName("primary")
        self.btn_start.clicked.connect(self._on_start)
        self.btn_stop = QtWidgets.QPushButton("■  停止全部")
        self.btn_stop.setObjectName("danger")
        self.btn_stop.clicked.connect(self._on_stop)
        self.btn_restart_gw = QtWidgets.QPushButton("↻  仅重启网关")
        self.btn_restart_gw.clicked.connect(self._on_restart_gateway)
        self.btn_open_logs = QtWidgets.QPushButton("📂  打开日志目录")
        self.btn_open_logs.clicked.connect(lambda: os.startfile(str(LOG_DIR)))
        btns.addWidget(self.btn_start)
        btns.addWidget(self.btn_stop)
        btns.addWidget(self.btn_restart_gw)
        btns.addStretch(1)
        btns.addWidget(self.btn_open_logs)
        lay.addLayout(btns)

        tips = QtWidgets.QGroupBox("使用步骤")
        tl = QtWidgets.QVBoxLayout(tips)
        tl.setSpacing(6)
        for txt in (
            "0. 全新电脑 / 首次使用：先到「一键配置」标签点一下「一键配置本机」，自动装好 Python、依赖、语音模型、FFmpeg、证书与桌面快捷方式。",
            "1. 启动你自己的本地模型服务（OpenAI 兼容接口）；暂时没有模型也可以先启动界面，体验托盘与本地语音。",
            "2. 在「参数设置」确认模型接口地址和模型名，点「保存并应用」。",
            "3. 点「一键启动 OpenDive」→ 右下角托盘出现蓝色云朵图标。",
            "4. 左键点击托盘图标唤醒（或按 Alt+D 屏幕红笔圈选）；说话下指令；Esc 清除标注 / 急停。",
            "5. 右键托盘图标可调整监听与审批设置或退出客户端。",
        ):
            lb = QtWidgets.QLabel(txt)
            lb.setWordWrap(True)
            lb.setStyleSheet("color:#cbd5e1; background:transparent;")
            tl.addWidget(lb)
        lay.addWidget(tips)

        lay.addStretch(1)
        return w

    @staticmethod
    def _make_card(title: str):
        frame = QtWidgets.QFrame()
        frame.setObjectName("card")
        v = QtWidgets.QVBoxLayout(frame)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(6)
        tt = QtWidgets.QLabel(title)
        tt.setObjectName("cardTitle")
        state = QtWidgets.QLabel("● 检测中…")
        state.setObjectName("cardState")
        detail = QtWidgets.QLabel("")
        detail.setObjectName("cardDetail")
        detail.setWordWrap(True)
        v.addWidget(tt)
        v.addWidget(state)
        v.addWidget(detail)
        v.addStretch(1)
        return frame, state, detail

    def _build_setup(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(10)

        intro = QtWidgets.QGroupBox("一键配置本机（全新电脑从零开始，不需要手动安装任何东西）")
        il = QtWidgets.QVBoxLayout(intro)
        il.setSpacing(8)
        desc = QtWidgets.QLabel(
            "点一下「一键配置本机」，程序会自动依次完成下面的全部设置，已经完成的项目自动跳过。\n"
            "所有内容都装在安装目录内（不修改系统 Python、不改系统环境变量）；首次配置需联网下载约 800 MB，视网速约 3~10 分钟。"
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color:#cbd5e1; background:transparent;")
        il.addWidget(desc)

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(2, 1)
        order = ["env", "source", "deps", "models", "ffmpeg", "files", "shortcut"]
        for row_idx, key in enumerate(order):
            dot = QtWidgets.QLabel("●")
            dot.setFixedWidth(20)
            dot.setStyleSheet("color:#94a3b8; font-size:15px; font-weight:700; background:transparent;")
            title = QtWidgets.QLabel("…")
            title.setStyleSheet("color:#e2e8f0; font-weight:600; background:transparent;")
            title.setMinimumWidth(270)
            detail = QtWidgets.QLabel("检测中…")
            detail.setStyleSheet("color:#94a3b8; font-size:12px; background:transparent;")
            detail.setWordWrap(True)
            grid.addWidget(dot, row_idx, 0, QtCore.Qt.AlignTop)
            grid.addWidget(title, row_idx, 1, QtCore.Qt.AlignTop)
            grid.addWidget(detail, row_idx, 2, QtCore.Qt.AlignTop)
            self.setup_rows[key] = (dot, title, detail)
        il.addLayout(grid)
        lay.addWidget(intro)

        opts_box = QtWidgets.QGroupBox("配置选项")
        ol = QtWidgets.QHBoxLayout(opts_box)
        self.chk_shortcut = QtWidgets.QCheckBox("创建桌面快捷方式（OpenDive 控制中心 / OpenDive 一键配置）")
        self.chk_shortcut.setChecked(True)
        self.chk_autostart = QtWidgets.QCheckBox("配置完成后自动启动 OpenDive（网关 + 托盘客户端）")
        self.chk_autostart.setChecked(True)
        ol.addWidget(self.chk_shortcut)
        ol.addWidget(self.chk_autostart)
        ol.addStretch(1)
        lay.addWidget(opts_box)

        btns = QtWidgets.QHBoxLayout()
        btns.setSpacing(10)
        self.btn_setup = QtWidgets.QPushButton("🪄  一键配置本机")
        self.btn_setup.setObjectName("primary")
        self.btn_setup.clicked.connect(self._on_setup)
        self.btn_recheck = QtWidgets.QPushButton("↻  重新检测")
        self.btn_recheck.clicked.connect(lambda: self._probe_setup_async(full=True))
        self.btn_cancel_setup = QtWidgets.QPushButton("取消配置")
        self.btn_cancel_setup.setObjectName("danger")
        self.btn_cancel_setup.setEnabled(False)
        self.btn_cancel_setup.clicked.connect(self._on_setup_cancel)
        btns.addWidget(self.btn_setup)
        btns.addWidget(self.btn_recheck)
        btns.addWidget(self.btn_cancel_setup)
        btns.addStretch(1)
        lay.addLayout(btns)

        prog_row = QtWidgets.QHBoxLayout()
        self.setup_bar = QtWidgets.QProgressBar()
        self.setup_bar.setRange(0, 100)
        self.setup_bar.setValue(0)
        self.setup_bar.setTextVisible(True)
        self.setup_bar.setFixedHeight(20)
        self.setup_bar.setStyleSheet(
            "QProgressBar { background:#0f172a; border:1px solid #334155; border-radius:6px; text-align:center; color:#e2e8f0; }"
            "QProgressBar::chunk { background:qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #06b6d4, stop:1 #4f46e5); border-radius:5px; }"
        )
        self.lbl_setup_status = QtWidgets.QLabel("等待开始")
        self.lbl_setup_status.setStyleSheet("color:#cbd5e1; background:transparent;")
        self.lbl_setup_status.setMinimumWidth(240)
        prog_row.addWidget(self.setup_bar, 1)
        prog_row.addWidget(self.lbl_setup_status)
        lay.addLayout(prog_row)

        self.setup_log = QtWidgets.QPlainTextEdit()
        self.setup_log.setReadOnly(True)
        self.setup_log.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
        self.setup_log.setFont(QtGui.QFont("Consolas", 9))
        self.setup_log.setPlaceholderText("点「一键配置本机」后，这里会实时显示每一步的执行日志……")
        lay.addWidget(self.setup_log, 1)
        return w

    def _build_settings(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(12)

        box = QtWidgets.QGroupBox("模型服务与网关参数（保存后写入 D:\\OpenDive\\.env）")
        form = QtWidgets.QFormLayout(box)
        form.setLabelAlignment(QtCore.Qt.AlignRight)
        form.setSpacing(10)

        self.ed_url = QtWidgets.QLineEdit()
        self.ed_url.setPlaceholderText("例如 http://127.0.0.1:8145/v1")
        self.ed_model = QtWidgets.QLineEdit()
        self.ed_model.setPlaceholderText("例如 Qwen4-35B-A3B-FP8")

        # 模型 API Key（部分本地服务如 Basalt 要求 Authorization: Bearer <key>）
        self.ed_key = QtWidgets.QLineEdit()
        self.ed_key.setEchoMode(QtWidgets.QLineEdit.Password)
        self.ed_key.setPlaceholderText("模型服务要求鉴权时填写（如 Basalt 的 API Key）；不需要则留空")
        key_row = QtWidgets.QHBoxLayout()
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.addWidget(self.ed_key, 1)
        chk_show_key = QtWidgets.QCheckBox("显示")
        chk_show_key.toggled.connect(
            lambda on: self.ed_key.setEchoMode(QtWidgets.QLineEdit.Normal if on else QtWidgets.QLineEdit.Password)
        )
        key_row.addWidget(chk_show_key)
        key_wrap = QtWidgets.QWidget()
        key_wrap.setStyleSheet("background:transparent;")
        key_wrap.setLayout(key_row)
        self.ed_host = QtWidgets.QLineEdit()
        self.ed_port = QtWidgets.QLineEdit()
        self.ed_token = QtWidgets.QLineEdit()
        self.ed_token.setEchoMode(QtWidgets.QLineEdit.Password)

        token_row = QtWidgets.QHBoxLayout()
        token_row.addWidget(self.ed_token, 1)
        chk_show = QtWidgets.QCheckBox("显示")
        chk_show.toggled.connect(lambda on: self.ed_token.setEchoMode(QtWidgets.QLineEdit.Normal if on else QtWidgets.QLineEdit.Password))
        btn_copy = QtWidgets.QPushButton("复制")
        btn_copy.clicked.connect(self._copy_token)
        btn_regen = QtWidgets.QPushButton("重新生成")
        btn_regen.clicked.connect(self._regen_token)
        token_row.addWidget(chk_show)
        token_row.addWidget(btn_copy)
        token_row.addWidget(btn_regen)
        token_wrap = QtWidgets.QWidget()
        token_wrap.setStyleSheet("background:transparent;")
        token_wrap.setLayout(token_row)

        form.addRow("模型接口地址", self.ed_url)
        form.addRow("模型名称", self.ed_model)
        form.addRow("模型 API Key", key_wrap)
        form.addRow("网关监听地址", self.ed_host)
        form.addRow("网关端口", self.ed_port)
        form.addRow("访问令牌", token_wrap)
        lay.addWidget(box)

        info = QtWidgets.QGroupBox("本机环境（只读）")
        il = QtWidgets.QFormLayout(info)
        il.setLabelAlignment(QtCore.Qt.AlignRight)
        for k, v in (
            ("安装目录", str(ROOT)),
            ("Python 环境", str(PYTHON)),
            ("端侧 VAD / 声纹 / 回退模型", str(ROOT / "client" / "models")),
            ("FFmpeg", str(ROOT / "bin" / "ffmpeg.exe")),
            ("配置文件", str(ENV_PATH)),
            ("日志目录", str(LOG_DIR)),
        ):
            lb = QtWidgets.QLabel(v)
            lb.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            lb.setStyleSheet("color:#cbd5e1; background:transparent;")
            il.addRow(k, lb)
        lay.addWidget(info)

        row = QtWidgets.QHBoxLayout()
        self.btn_save = QtWidgets.QPushButton("💾  保存并应用（重启网关/客户端使生效）")
        self.btn_save.setObjectName("primary")
        self.btn_save.clicked.connect(self._on_save)
        self.btn_reload = QtWidgets.QPushButton("放弃修改")
        self.btn_reload.clicked.connect(self._load_fields)
        row.addWidget(self.btn_save)
        row.addWidget(self.btn_reload)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)

        self._load_fields()
        return w

    # ------------------------------------------------------------------ #
    # 声纹识别
    # ------------------------------------------------------------------ #
    @staticmethod
    def _vp_detect_model() -> tuple[str | None, str, int]:
        for key, rel, min_size, title in VP_MODELS:
            fp = ROOT / rel
            try:
                if fp.is_file() and fp.stat().st_size >= min_size:
                    return key, title, int(fp.stat().st_size)
            except OSError:
                continue
        return None, "", 0

    def _vp_read_state(self) -> dict:
        key, _title, _size = self._vp_detect_model()
        st = {"enabled": True, "level": "standard", "enrolled": False, "model": key or "eres2netv2", "updated_at": 0}
        try:
            data = json.loads(VP_STATE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k in ("enabled", "level", "enrolled", "model", "updated_at"):
                    if k in data:
                        st[k] = data[k]
        except (OSError, ValueError):
            pass
        if st["level"] not in VP_LEVEL_NAMES:
            st["level"] = "standard"
        if st["model"] not in VP_LEVEL_THRESH:
            st["model"] = key or "eres2netv2"
        return st

    def _vp_write_state(self, st: dict) -> None:
        try:
            VP_DIR.mkdir(parents=True, exist_ok=True)
            st = dict(st)
            st["updated_at"] = time.time()
            tmp = VP_STATE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(VP_STATE)
        except OSError as e:
            self._vp_append(f"写入声纹设置失败：{e}")

    def _build_voiceprint(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(10)

        box = QtWidgets.QGroupBox("声纹识别（端侧说话人识别：只响应你的声音，过滤陌生人与电视/视频声）")
        v = QtWidgets.QVBoxLayout(box)
        v.setSpacing(8)
        desc = QtWidgets.QLabel(
            "采用 3D-Speaker ERes2NetV2 声纹模型（192 维，端侧 CPU 约 50ms，录音不出本机）。"
            "录入约 6 秒后保存一条「主人声纹模板」；之后说话时按相似度三区判定：本人放行，不确定的交大模型结合上下文判断，陌生人直接忽略。"
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color:#cbd5e1; background:transparent;")
        v.addWidget(desc)

        form = QtWidgets.QFormLayout()
        form.setLabelAlignment(QtCore.Qt.AlignRight)
        form.setSpacing(8)
        self.lbl_vp_model = QtWidgets.QLabel("检测中…")
        self.lbl_vp_state = QtWidgets.QLabel("检测中…")
        self.lbl_vp_thresh = QtWidgets.QLabel("")
        for lb in (self.lbl_vp_model, self.lbl_vp_state, self.lbl_vp_thresh):
            lb.setWordWrap(True)
            lb.setStyleSheet("background:transparent;")
        form.addRow("声纹模型：", self.lbl_vp_model)
        form.addRow("声纹状态：", self.lbl_vp_state)
        form.addRow("判定阈值：", self.lbl_vp_thresh)
        v.addLayout(form)

        opts = QtWidgets.QHBoxLayout()
        opts.setSpacing(14)
        self.chk_vp_enable = QtWidgets.QCheckBox("启用声纹识别（过滤陌生人的声音 / 电视声）")
        self.chk_vp_enable.setChecked(True)
        self.chk_vp_enable.toggled.connect(self._on_vp_option_changed)
        self.cmb_vp_level = QtWidgets.QComboBox()
        for key, label in VP_LEVELS:
            self.cmb_vp_level.addItem(label, key)
        self.cmb_vp_level.currentIndexChanged.connect(self._on_vp_option_changed)
        opts.addWidget(self.chk_vp_enable)
        opts.addSpacing(10)
        opts.addWidget(QtWidgets.QLabel("识别档位："))
        opts.addWidget(self.cmb_vp_level)
        opts.addStretch(1)
        v.addLayout(opts)
        lay.addWidget(box)

        btns = QtWidgets.QHBoxLayout()
        btns.setSpacing(10)
        self.btn_vp_enroll = QtWidgets.QPushButton("🎙  录入我的声纹（约 6 秒）")
        self.btn_vp_enroll.setObjectName("primary")
        self.btn_vp_enroll.clicked.connect(self._on_vp_enroll)
        self.btn_vp_test = QtWidgets.QPushButton("🧪  测试声纹匹配（约 3 秒）")
        self.btn_vp_test.clicked.connect(self._on_vp_test)
        self.btn_vp_reset = QtWidgets.QPushButton("🔄  重置声纹")
        self.btn_vp_reset.setObjectName("danger")
        self.btn_vp_reset.clicked.connect(self._on_vp_reset)
        self.btn_vp_refresh = QtWidgets.QPushButton("↻  刷新状态")
        self.btn_vp_refresh.clicked.connect(self._refresh_vp_state)
        for b in (self.btn_vp_enroll, self.btn_vp_test, self.btn_vp_reset):
            btns.addWidget(b)
        btns.addStretch(1)
        btns.addWidget(self.btn_vp_refresh)
        lay.addLayout(btns)

        prog_row = QtWidgets.QHBoxLayout()
        self.vp_bar = QtWidgets.QProgressBar()
        self.vp_bar.setRange(0, 100)
        self.vp_bar.setValue(0)
        self.vp_bar.setFixedHeight(18)
        self.vp_bar.setStyleSheet(
            "QProgressBar { background:#0f172a; border:1px solid #334155; border-radius:6px; text-align:center; color:#e2e8f0; }"
            "QProgressBar::chunk { background:qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #06b6d4, stop:1 #4f46e5); border-radius:5px; }"
        )
        self.lbl_vp_progress = QtWidgets.QLabel("等待操作")
        self.lbl_vp_progress.setMinimumWidth(320)
        self.lbl_vp_progress.setStyleSheet("color:#cbd5e1; background:transparent;")
        prog_row.addWidget(self.vp_bar, 1)
        prog_row.addWidget(self.lbl_vp_progress)
        lay.addLayout(prog_row)

        self.vp_log = QtWidgets.QPlainTextEdit()
        self.vp_log.setReadOnly(True)
        self.vp_log.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
        self.vp_log.setFont(QtGui.QFont("Consolas", 9))
        self.vp_log.setPlaceholderText("录入 / 测试的输出会显示在这里……")
        lay.addWidget(self.vp_log, 1)

        tips = QtWidgets.QGroupBox("使用提示")
        tl = QtWidgets.QVBoxLayout(tips)
        tl.setSpacing(4)
        for txt in (
            "1. 首次使用：点「录入我的声纹」→ 用平时对 OpenDive 说话的音量和距离，连续说 4~6 秒（例如从 1 数到 20，或随便读一段文字）。",
            "2. 录入后无需重启客户端：托盘菜单与语音过滤会自动切换为「已录入·标准」并开始按你的声纹过滤。",
            "3. 「测试声纹匹配」可随时验证：本人相似度一般 ≥ 0.5；陌生人通常 < 0.3。",
            "4. 戴耳机 / 换房间后若识别过严，可把档位调为「宽松」；电视或旁人声音常被放行，可调为「严格」。",
            "5. 隐私：只保存 192 个数字的声纹向量（~/.opendive/owner_voiceprint_*.npy），不保存任何录音；「重置声纹」可随时删除。",
            "6. 录音时如果客户端正开着麦克风（唤醒状态），建议先在托盘右键「休眠回托盘」，避免两个程序争用麦克风。",
        ):
            lb = QtWidgets.QLabel(txt)
            lb.setWordWrap(True)
            lb.setStyleSheet("color:#cbd5e1; background:transparent;")
            tl.addWidget(lb)
        lay.addWidget(tips)

        self._refresh_vp_state()
        # 小屏幕 / 高缩放下内容可能超出窗口高度，放进滚动区域避免底部提示被裁掉
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; } QScrollArea > QWidget > QWidget { background: transparent; }")
        scroll.setWidget(w)
        return scroll

    def _on_tab_changed(self, idx: int) -> None:
        if idx == 3:
            self._refresh_vp_state()

    def _vp_append(self, text: str) -> None:
        if not hasattr(self, "vp_log"):
            return
        self.vp_log.appendPlainText(f"[{time.strftime('%H:%M:%S')}] {text}")

    def _vp_set_busy(self, busy: bool) -> None:
        self._vp_running = busy
        for wdg in (self.btn_vp_enroll, self.btn_vp_test, self.btn_vp_reset, self.btn_vp_refresh, self.chk_vp_enable, self.cmb_vp_level):
            wdg.setEnabled(not busy)

    def _refresh_vp_state(self) -> None:
        if not hasattr(self, "lbl_vp_model"):
            return
        key, title, size = self._vp_detect_model()
        st = self._vp_read_state()
        eff_model = key or st.get("model") or "eres2netv2"
        self._vp_syncing = True
        try:
            if key:
                self.lbl_vp_model.setText(f"{title} · 已就绪（{size / 1048576:.1f} MB）")
                self.lbl_vp_model.setStyleSheet("color:#34d399; background:transparent; font-weight:600;")
            else:
                self.lbl_vp_model.setText("缺失：client\\models\\3dspeaker_eres2netv2.onnx —— 请到「一键配置」点「一键配置本机」下载")
                self.lbl_vp_model.setStyleSheet("color:#f87171; background:transparent; font-weight:600;")
            prof = VP_DIR / f"owner_voiceprint_{eff_model}.npy"
            enrolled = bool(st.get("enrolled")) and prof.is_file()
            enabled = bool(st.get("enabled", True))
            level = st.get("level", "standard")
            if not enabled:
                self.lbl_vp_state.setText("已暂停（不拦截任何声音）")
                self.lbl_vp_state.setStyleSheet("color:#94a3b8; background:transparent; font-weight:600;")
            elif enrolled:
                try:
                    ts = time.strftime("%m-%d %H:%M", time.localtime(float(st.get("updated_at") or 0) or prof.stat().st_mtime))
                except OSError:
                    ts = ""
                self.lbl_vp_state.setText(f"已录入声纹 ✓  档位：{VP_LEVEL_NAMES[level]}" + (f"  （{ts}）" if ts else ""))
                self.lbl_vp_state.setStyleSheet("color:#34d399; background:transparent; font-weight:600;")
            else:
                self.lbl_vp_state.setText("尚未录入 —— 当前为自动学习模式（客户端收到 2 条有效指令后才会形成声纹）")
                self.lbl_vp_state.setStyleSheet("color:#fbbf24; background:transparent; font-weight:600;")
            owner_t, stranger_t = VP_LEVEL_THRESH[eff_model][level]
            self.lbl_vp_thresh.setText(
                f"相似度 ≥ {owner_t:.2f} 判为本人 · < {stranger_t:.2f} 判为陌生人 · 之间为不确定（档位：{VP_LEVEL_NAMES[level]}）"
            )
            self.lbl_vp_thresh.setStyleSheet("color:#94a3b8; background:transparent;")
            self.chk_vp_enable.setChecked(enabled)
            idx = self.cmb_vp_level.findData(level)
            if idx >= 0:
                self.cmb_vp_level.setCurrentIndex(idx)
        finally:
            self._vp_syncing = False

    def _on_vp_option_changed(self, *_a) -> None:
        if getattr(self, "_vp_syncing", False):
            return
        key = self._vp_detect_model()[0] or "eres2netv2"
        st = self._vp_read_state()
        st["enabled"] = bool(self.chk_vp_enable.isChecked())
        lvl = self.cmb_vp_level.currentData() or "standard"
        st["level"] = lvl
        st["model"] = key
        self._vp_write_state(st)
        self._vp_append(f"已更新声纹设置：{'启用' if st['enabled'] else '暂停'}，档位 {VP_LEVEL_NAMES[lvl]}（客户端自动热加载，无需重启）")
        self._refresh_vp_state()

    def _on_vp_enroll(self) -> None:
        if self._vp_running:
            return
        if not self._vp_detect_model()[0]:
            QtWidgets.QMessageBox.warning(
                self,
                "声纹模型缺失",
                "还没有声纹模型文件（client\\models\\3dspeaker_eres2netv2.onnx）。\n请先到「一键配置」点「一键配置本机」自动下载。",
            )
            return
        ret = QtWidgets.QMessageBox.question(
            self,
            "录入我的声纹",
            "接下来会录制约 6 秒的声音。\n请用平时对 OpenDive 说话的音量和距离，连续说几句话（例如从 1 数到 20，或随便读一段文字）。\n\n"
            "如果客户端正处于唤醒状态，建议先在托盘右键「休眠回托盘」以免争用麦克风。\n\n现在开始录音吗？",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.Yes,
        )
        if ret == QtWidgets.QMessageBox.Yes:
            self._vp_run("enroll")

    def _on_vp_test(self) -> None:
        if self._vp_running:
            return
        self._vp_run("test")

    def _on_vp_reset(self) -> None:
        if self._vp_running:
            return
        ret = QtWidgets.QMessageBox.question(
            self,
            "重置声纹",
            "确定要删除已保存的主人声纹模板吗？删除后需要重新录入（或回到自动学习）。",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        if ret == QtWidgets.QMessageBox.Yes:
            self._vp_run("reset")

    def _vp_run(self, action: str) -> None:
        if self._vp_running:
            return
        self._vp_set_busy(True)
        self.vp_bar.setValue(0)
        self.lbl_vp_progress.setText("准备中…")
        self._vp_append(f"$ voiceprint_cli.py {action}")
        trace(f"vp_run action={action} python={PYTHON} exists={Path(PYTHON).is_file()} cli={VP_CLI} exists={VP_CLI.is_file()}")

        def work() -> None:
            result: dict | None = None
            seen: list[str] = []
            try:
                env = os.environ.copy()
                env["PYTHONUTF8"] = "1"
                env["PYTHONIOENCODING"] = "utf-8"
                rc = -1
                for attempt in range(1, 4):
                    result = None
                    seen = []
                    proc = subprocess.Popen(
                        [str(PYTHON), str(VP_CLI), action],
                        cwd=str(ROOT),
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=CREATE_NO_WINDOW,
                    )
                    assert proc.stdout is not None
                    for raw in iter(proc.stdout.readline, ""):
                        line = raw.rstrip("\r\n")
                        if not line:
                            continue
                        seen.append(line)
                        if line.startswith("RESULT "):
                            try:
                                result = json.loads(line[7:])
                            except ValueError:
                                result = None
                        elif line.startswith("PROGRESS "):
                            self._vp_line_sig.emit(line)
                        else:
                            self._vp_line_sig.emit("LOG " + line)
                    rc = proc.wait(timeout=20)
                    trace(f"vp_run action={action} attempt={attempt} rc={rc} lines={len(seen)} result={'yes' if result else 'no'}")
                    if result or seen or rc == 0:
                        break
                    # 子进程没有任何输出就退出：多为瞬时启动失败（安全软件/系统忙），稍等重试
                    if attempt < 3:
                        time.sleep(0.8)
                if not result:
                    tail = " / ".join(seen[-4:]).strip()
                    if tail:
                        detail = f"子进程输出：{tail[:400]}"
                    else:
                        detail = "子进程没有任何输出，可能解释器被安全软件拦截或系统瞬时拒绝启动，请重试。"
                    result = {"ok": False, "message": f"声纹程序没有返回结果（退出码 {rc}）。{detail}"}
            except BaseException as e:  # noqa: BLE001
                trace(f"vp_run action={action} exception={type(e).__name__}: {e}")
                result = {"ok": False, "message": f"无法运行声纹程序：{type(e).__name__}: {e}"}
            result["_action"] = action
            self._vp_done_sig.emit(result)

        threading.Thread(target=work, daemon=True).start()

    def _on_vp_line(self, line: str) -> None:
        if line.startswith("PROGRESS "):
            parts = line.split(" ", 2)
            try:
                self.vp_bar.setValue(max(0, min(100, int(float(parts[1]) * 100))))
            except (ValueError, IndexError):
                pass
            if len(parts) > 2:
                self.lbl_vp_progress.setText(parts[2][:60])
        elif line.startswith("LOG "):
            self._vp_append(line[4:])
        else:
            self._vp_append(line)

    def _on_vp_done(self, result: dict) -> None:
        self._vp_set_busy(False)
        ok = bool(result.get("ok"))
        action = str(result.get("_action") or "")
        msg = str(result.get("message") or "")
        self.vp_bar.setValue(100 if ok else 0)
        self.lbl_vp_progress.setText(("完成 ✓  " if ok else "未完成 ✗  ") + msg[:56])
        self._vp_append(("✓ " if ok else "✗ ") + msg)
        self._refresh_vp_state()
        selftest = getattr(self, "_vp_selftest", None)
        if selftest:
            try:
                LOG_DIR.mkdir(exist_ok=True)
                (LOG_DIR / "vp_selftest.json").write_text(
                    json.dumps({"selftest": selftest, "action": action, "ok": ok, "message": msg, "raw": result}, ensure_ascii=False, indent=1),
                    encoding="utf-8",
                )
            except OSError:
                pass
            trace(f"vp_selftest done action={action} ok={ok} msg={msg[:160]}")
            return
        if ok and action in ("enroll", "test"):
            QtWidgets.QMessageBox.information(self, "声纹识别", msg)
        elif not ok:
            QtWidgets.QMessageBox.warning(self, "声纹识别", msg or "操作未完成，请查看下方日志。")

    def _build_principle(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 12, 0, 0)
        tb = QtWidgets.QTextBrowser()
        tb.setOpenExternalLinks(False)
        tb.setHtml(PRINCIPLE_HTML)
        lay.addWidget(tb)
        return w

    def _build_logs(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 12, 0, 0)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("日志文件："))
        self.cmb_log = QtWidgets.QComboBox()
        self.cmb_log.addItems(["gateway.log", "client.log", "launcher.log", "setup.log"])
        self.cmb_log.currentIndexChanged.connect(self._refresh_log)
        row.addWidget(self.cmb_log)
        btn_refresh = QtWidgets.QPushButton("立即刷新")
        btn_refresh.clicked.connect(self._refresh_log)
        row.addWidget(btn_refresh)
        row.addStretch(1)
        lay.addLayout(row)
        self.log_view = QtWidgets.QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
        f = QtGui.QFont("Consolas", 10)
        self.log_view.setFont(f)
        lay.addWidget(self.log_view, 1)
        self._refresh_log()
        return w

    # ------------------------------------------------------------------ #
    def _log(self, text: str) -> None:
        try:
            LOG_DIR.mkdir(exist_ok=True)
            with open(LOG_DIR / "launcher.log", "a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [控制中心] {text}\n")
        except OSError:
            pass
        self._refresh_log()

    def _load_fields(self) -> None:
        self.ed_url.setText(self.cfg.get("OPENDIVE_VLLM_URL", DEFAULTS["OPENDIVE_VLLM_URL"]))
        self.ed_model.setText(self.cfg.get("OPENDIVE_VLLM_MODEL", DEFAULTS["OPENDIVE_VLLM_MODEL"]))
        self.ed_key.setText(self.cfg.get("OPENDIVE_VLLM_API_KEY", ""))
        self.ed_host.setText(self.cfg.get("OPENDIVE_GATEWAY_HOST", "127.0.0.1"))
        self.ed_port.setText(str(self.cfg.get("OPENDIVE_GATEWAY_PORT", "8151")))
        self.ed_token.setText(self.cfg.get("OPENDIVE_TOKEN", ""))

    def _copy_token(self) -> None:
        QtWidgets.QApplication.clipboard().setText(self.ed_token.text().strip())
        self._log("访问令牌已复制到剪贴板")

    def _regen_token(self) -> None:
        self.ed_token.setText(secrets.token_hex(32))
        self._log("已生成新的随机访问令牌，点击「保存并应用」后生效")

    def _refresh_log(self) -> None:
        if not hasattr(self, "log_view"):
            return
        name = self.cmb_log.currentText()
        txt = tail_file(LOG_DIR / name)
        self.log_view.setPlainText(txt)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _set_buttons(self, enabled: bool) -> None:
        self._busy = not enabled
        for b in (self.btn_start, self.btn_stop, self.btn_restart_gw, self.btn_save, self.btn_setup, self.btn_recheck):
            b.setEnabled(enabled and not self._setup_running)
        for c in (self.chk_shortcut, self.chk_autostart):
            c.setEnabled(enabled and not self._setup_running)

    # ------------------------------------------------------------------ #
    # 一键配置本机
    # ------------------------------------------------------------------ #
    def _probe_setup_async(self, full: bool = False) -> None:
        if self._setup_running:
            return
        th = ProbeThread(ROOT, full, self)
        th.done.connect(self._apply_probe)
        self.probe_thread = th
        th.start()

    def _apply_probe(self, items: list) -> None:
        if not items:
            return
        for it in items:
            row = self.setup_rows.get(it["key"])
            if not row:
                continue
            dot, title, detail = row
            dot.setText("✓" if it["ok"] else "✗")
            dot.setStyleSheet(
                "color:#34d399; font-size:14px; font-weight:800; background:transparent;"
                if it["ok"]
                else "color:#f87171; font-size:14px; font-weight:800; background:transparent;"
            )
            title.setText(it["title"])
            detail.setText(it["detail"])
            title.setStyleSheet(
                ("color:#e2e8f0; font-weight:600; background:transparent;" if it["ok"] else "color:#fca5a5; font-weight:600; background:transparent;")
            )
        all_ok = all(it["ok"] for it in items if it["key"] in self.setup_rows)
        if all_ok:
            self.setup_hint.setVisible(False)
        else:
            missing = [it["title"].split("（")[0] for it in items if not it["ok"]]
            self.setup_hint.setText(
                "检测到本机尚未完成初始化配置（缺少：" + "、".join(missing)[:90] + "）。"
                "请先切到「一键配置」标签，点一下「一键配置本机」即可自动完成全部环境准备。"
            )
            self.setup_hint.setVisible(True)
            if self._first_probe and not self._setup_running:
                self.tabs.setCurrentIndex(1)
        self._first_probe = False

    def _on_setup_log(self, text: str) -> None:
        try:
            LOG_DIR.mkdir(exist_ok=True)
            with open(LOG_DIR / "setup.log", "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError:
            pass
        if hasattr(self, "setup_log"):
            self.setup_log.appendPlainText(text)
            sb = self.setup_log.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _on_setup_progress(self, percent: int, text: str) -> None:
        if hasattr(self, "setup_bar"):
            self.setup_bar.setValue(percent)
            self.lbl_setup_status.setText((text or "")[:60])

    def _on_setup(self) -> None:
        if self._busy or self._setup_running:
            return
        self.tabs.setCurrentIndex(1)
        self._setup_running = True
        self._set_buttons(False)
        self.btn_cancel_setup.setEnabled(True)
        self.setup_bar.setValue(0)
        self.lbl_setup_status.setText("正在准备…")
        self.setup_log.clear()
        try:
            (LOG_DIR / "setup.log").write_text("", encoding="utf-8")
        except OSError:
            pass
        opts = {"shortcut": self.chk_shortcut.isChecked()}
        th = SetupThread(ROOT, opts, self)
        self.setup_thread = th
        th.log_line.connect(self._on_setup_log)
        th.progress.connect(self._on_setup_progress)
        th.finished_setup.connect(self._on_setup_finished)
        th.start()

    def _on_autosetup(self) -> None:
        """桌面「OpenDive 一键配置」快捷方式带 --autosetup 启动时自动触发。"""
        self.tabs.setCurrentIndex(1)
        if self._setup_running:
            return
        self._log("「OpenDive 一键配置」快捷方式启动：自动执行一键配置")
        self._on_setup()

    def _on_setup_cancel(self) -> None:
        if self.setup_thread is not None and self.setup_thread.isRunning():
            self.setup_thread.cancel()
            self._on_setup_log(">>> 收到取消请求，正在安全中止（最多等当前下载块结束）…")
            self.btn_cancel_setup.setEnabled(False)

    def _on_setup_finished(self, ok: bool, msg: str) -> None:
        self._setup_running = False
        self.btn_cancel_setup.setEnabled(False)
        self._set_buttons(True)
        self.setup_bar.setValue(100 if ok else self.setup_bar.value())
        self.lbl_setup_status.setText("全部完成 ✓" if ok else "未完成，请查看日志")
        self._on_setup_log(("\n✓ " if ok else "\n✗ ") + msg.replace("\n", "\n  "))

        # 重新读取配置（首次配置时 .env 刚被创建，含随机令牌）
        self.cfg = load_config()
        self.cfg_holder["cfg"] = self.cfg
        self._load_fields()
        self._probe_setup_async(full=False)

        if not ok:
            QtWidgets.QMessageBox.warning(
                self,
                "一键配置未完成",
                msg + "\n\n请查看下方日志定位原因（常见为网络波动），排除后再次点击「一键配置本机」重试，已完成的步骤会自动跳过。",
            )
            return
        if self.chk_autostart.isChecked():
            self.setup_bar.setValue(100)
            self.lbl_setup_status.setText("配置完成，正在启动 OpenDive…")
            self._set_buttons(False)
            cfg = self.cfg

            def work():
                try:
                    ok2, msg2 = start_all(cfg)
                except BaseException as e:  # noqa: BLE001
                    ok2, msg2 = False, f"{type(e).__name__}: {e}"
                self._done(lambda: self._msg(ok2, ("一键配置已完成，并已自动启动 OpenDive。\n" if ok2 else "一键配置已完成，但启动时出现问题：\n") + msg2))

            threading.Thread(target=work, daemon=True).start()
        else:
            QtWidgets.QMessageBox.information(
                self,
                "一键配置完成",
                msg + "\n\n以后随时双击桌面的「OpenDive 控制中心」或「OpenDive 一键配置」即可。",
            )

    def _refresh_log(self) -> None:
        if not hasattr(self, "log_view"):
            return
        name = self.cmb_log.currentText()
        txt = tail_file(LOG_DIR / name)
        self.log_view.setPlainText(txt)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _on_start(self) -> None:
        if self._busy:
            return
        if not bootstrap.is_ready(ROOT, ignore=("shortcut",)):
            ret = QtWidgets.QMessageBox.question(
                self,
                "尚未完成本机配置",
                "检测到本机环境还没有配置完整（缺少 Python 环境、依赖、语音模型或 FFmpeg 等）。\n\n"
                "是否现在开始「一键配置本机」？配置完成后会自动启动 OpenDive。",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.Yes,
            )
            if ret == QtWidgets.QMessageBox.Yes:
                self.chk_autostart.setChecked(True)
                self._on_setup()
            return
        self._log("请求：一键启动")
        self._set_buttons(False)
        cfg = self.cfg_holder["cfg"]
        trace("_on_start: launching worker")

        def work():
            trace("worker: enter")
            try:
                ok, msg = start_all(cfg)
                trace(f"worker: start_all returned ok={ok}")
            except BaseException as e:  # noqa: BLE001
                ok, msg = False, f"启动失败：{type(e).__name__}: {e}"
                trace(f"worker: exception {type(e).__name__}: {e}")
            self._done(lambda: self._msg(ok, msg))

        threading.Thread(target=work, daemon=True).start()
        trace("_on_start: worker started")

    def _on_stop(self) -> None:
        if self._busy:
            return
        self._log("请求：停止全部")
        self._set_buttons(False)

        def work():
            try:
                stop_all()
            except BaseException as e:  # noqa: BLE001
                err = f"停止时出错：{type(e).__name__}: {e}"
                self._done(lambda m=err: self._msg(False, m))
                return
            self._done(lambda: self._msg(True, "已停止客户端与网关。"))

        threading.Thread(target=work, daemon=True).start()

    def _on_restart_gateway(self) -> None:
        if self._busy:
            return
        self._log("请求：仅重启网关")
        self._set_buttons(False)
        cfg = self.cfg_holder["cfg"]

        def work():
            try:
                ok = start_gateway(cfg)
                txt = "网关已重启。" if ok else "网关未能就绪：\n" + (gateway_log_tail(2) or "请查看 gateway.log。")
            except BaseException as e:  # noqa: BLE001
                ok, txt = False, f"重启网关失败：{type(e).__name__}: {e}"
            self._done(lambda: self._msg(ok, txt))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, cb) -> None:
        """后台线程调用：经信号切回主线程，恢复按钮并执行回调。"""
        trace("_done: emit")
        self._done_sig.emit(cb)

    def _on_done_cb(self, cb) -> None:
        trace("_on_done_cb: set_buttons")
        self._set_buttons(True)
        try:
            cb()
        except BaseException as e:  # noqa: BLE001
            trace(f"_on_done_cb: cb raised {type(e).__name__}: {e}")
        finally:
            trace("_on_done_cb: cb returned")

    def _msg(self, ok: bool, text: str) -> None:
        trace(f"_msg ok={ok} text={text[:40]!r}")
        self._log(text)
        trace("_msg: log written")
        if ok:
            QtWidgets.QMessageBox.information(self, "OpenDive 控制中心", text)
        else:
            QtWidgets.QMessageBox.warning(self, "OpenDive 控制中心", text)

    def _on_save(self) -> None:
        if self._busy:
            return
        url = self.ed_url.text().strip()
        model = self.ed_model.text().strip()
        api_key = self.ed_key.text().strip()
        host = self.ed_host.text().strip()
        port_txt = self.ed_port.text().strip()
        token = self.ed_token.text().strip()
        if not url.lower().startswith(("http://", "https://")):
            QtWidgets.QMessageBox.warning(self, "参数有误", "模型接口地址需以 http:// 或 https:// 开头，例如 http://127.0.0.1:8145/v1")
            return
        if not model:
            QtWidgets.QMessageBox.warning(self, "参数有误", "模型名称不能为空。")
            return
        if not host:
            QtWidgets.QMessageBox.warning(self, "参数有误", "网关监听地址不能为空（本机填 127.0.0.1）。")
            return
        try:
            port = int(port_txt)
            assert 1 <= port <= 65535
        except Exception:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(self, "参数有误", "网关端口需为 1~65535 的整数。")
            return
        # 网关端口不能与模型服务端口相同（例如 Basalt 占用 8080）
        try:
            _mu = urllib.parse.urlsplit(url)
            model_port = _mu.port or (443 if _mu.scheme == "https" else 80)
            model_host = (_mu.hostname or "").lower()
        except ValueError:
            model_port, model_host = 0, ""
        if port == model_port and model_host in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
            QtWidgets.QMessageBox.warning(
                self,
                "端口冲突",
                f"「网关端口」不能和模型服务端口相同（{port} 已被本地模型服务占用）。\n\n"
                f"OpenDive 网关是另一套服务，需要单独端口，请把「网关端口」保持为 8151；\n"
                f"「模型接口地址」填模型自己的地址即可：http://127.0.0.1:{model_port}/v1",
            )
            return
        cur_host = str(self.cfg_holder["cfg"].get("OPENDIVE_GATEWAY_HOST", "127.0.0.1"))
        cur_port = int(self.cfg_holder["cfg"].get("OPENDIVE_GATEWAY_PORT", "8151"))
        if (host, port) != (cur_host, cur_port) and port_open(host, port):
            QtWidgets.QMessageBox.warning(
                self,
                "端口被占用",
                f"端口 {port} 已被其他程序占用，OpenDive 网关无法监听。\n请换一个端口（默认 8151）。",
            )
            return
        if not token:
            token = secrets.token_hex(32)
        cfg = dict(self.cfg_holder["cfg"])
        cfg.update(
            {
                "OPENDIVE_VLLM_URL": url.rstrip("/"),
                "OPENDIVE_VLLM_MODEL": model,
                "OPENDIVE_VLLM_API_KEY": api_key,
                "OPENDIVE_GATEWAY_HOST": host,
                "OPENDIVE_GATEWAY_PORT": str(port),
                "OPENDIVE_TOKEN": token,
            }
        )
        save_config(cfg)
        self.cfg_holder["cfg"] = cfg
        self.cfg = cfg
        self._load_fields()
        self._log(f"配置已保存：模型 {url.rstrip('/')} / {model}；网关 wss://{host}:{port}")

        was_running = bool(pids_matching("start_gateway_win.py")) or bool(pids_matching("opendive_app.py"))
        if was_running:
            self._set_buttons(False)

            def work():
                try:
                    ok, msg = start_all(cfg, restart_gateway_flag=True)
                except BaseException as e:  # noqa: BLE001
                    err = f"{type(e).__name__}: {e}"
                    self._done(lambda m=err: self._msg(False, "配置已保存，但重启网关/客户端时出错：\n" + m))
                    return
                self._done(lambda: self._msg(ok, "配置已保存，并已重启网关与客户端生效。\n" + msg))

            threading.Thread(target=work, daemon=True).start()
        else:
            QtWidgets.QMessageBox.information(self, "已保存", "配置已保存到 .env。下次点击「一键启动」时生效。")

    # ------------------------------------------------------------------ #
    def _apply_status(self, st: dict) -> None:
        cfg = self.cfg_holder["cfg"]
        # 模型服务卡片
        _, state, detail = self.card_model
        if st.get("model_ok"):
            state.setText("● 已连接")
            state.setStyleSheet("color:#34d399; background:transparent;")
            ids = ", ".join(st.get("model_ids") or []) or "（未返回模型名）"
            detail.setText(f"{cfg.get('OPENDIVE_VLLM_URL')}\n可用模型：{ids}\n当前配置：{cfg.get('OPENDIVE_VLLM_MODEL')}")
            self.model_hint.setVisible(False)
        else:
            state.setText("● 未连接")
            state.setStyleSheet("color:#f87171; background:transparent;")
            detail.setText(f"{cfg.get('OPENDIVE_VLLM_URL')}\n{fetch_err(st)}")
            self.model_hint.setText(
                "模型服务当前不可达：OpenDive 可以正常启动界面、托盘与本地语音，但发出需要 AI 规划的指令时会提示异常。"
                "需要时请先启动你自己的本地模型服务（OpenAI 兼容接口），再回到「参数设置」确认地址与模型名。"
            )
            self.model_hint.setVisible(True)

        # 网关卡片
        _, state, detail = self.card_gateway
        health = st.get("health") or {}
        if st.get("gateway_up"):
            state.setText("● 运行中")
            state.setStyleSheet("color:#34d399; background:transparent;")
            vlm_ok = health.get("vlm_ok") if isinstance(health, dict) else None
            detail.setText(
                f"wss://{cfg.get('OPENDIVE_GATEWAY_HOST')}:{cfg.get('OPENDIVE_GATEWAY_PORT')}\n"
                f"模型接口检查：{'通过' if vlm_ok else '未通过'}（vlm_ok={vlm_ok}）\n"
                f"网关看到的模型：{health.get('vlm_url')} / {health.get('vlm_model')}"
            )
        else:
            state.setText("● 未运行")
            state.setStyleSheet("color:#94a3b8; background:transparent;")
            detail.setText(f"端口 {cfg.get('OPENDIVE_GATEWAY_PORT')} 未监听。点「一键启动」或「仅重启网关」。")

        # 客户端卡片
        _, state, detail = self.card_client
        if st.get("client_proc"):
            state.setText("● 运行中")
            state.setStyleSheet("color:#34d399; background:transparent;")
            detail.setText("PyQt5 托盘客户端已启动。\n左键托盘云朵图标唤醒；Alt+D 屏幕圈选；Esc 急停。")
        else:
            state.setText("● 未运行")
            state.setStyleSheet("color:#94a3b8; background:transparent;")
            detail.setText("尚未启动客户端。点「一键启动 OpenDive」。")

    def closeEvent(self, ev) -> None:  # noqa: N802
        th = self.setup_thread
        if th is not None and th.isRunning():
            ret = QtWidgets.QMessageBox.question(
                self,
                "正在配置本机",
                "一键配置仍在进行中，确定取消并退出吗？\n（已下载完成的部分会保留，下次再点「一键配置本机」会从断点继续补齐）",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No,
            )
            if ret != QtWidgets.QMessageBox.Yes:
                ev.ignore()
                return
            th.cancel()
            if not th.wait(3000):
                th.terminate()
                th.wait(800)
            try:
                bootstrap.cleanup_temps(ROOT, log=lambda _m: None)
            except Exception:  # noqa: BLE001
                pass
        try:
            self.status_thread.stop()
            self.status_thread.wait(1500)
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(ev)


def fetch_err(st: dict) -> str:
    err = st.get("model_error") or ""
    low = err.lower()
    if "timed out" in low or "timeout" in low:
        return "原因：连接超时（该端口没有模型服务，或服务尚未启动）"
    if "refused" in low or "10061" in low or "组策略" in err:
        return "原因：端口拒绝连接（模型服务未启动）"
    if "401" in err or "unauthorized" in low or "authentication" in low:
        return "原因：模型服务要求 API Key（401 未授权），请在「参数设置」填写模型 API Key"
    if "404" in low or "not found" in low:
        return "原因：地址路径不对（OpenAI 兼容地址一般以 /v1 结尾）"
    return f"原因：{err[:160]}" if err else "原因：无法连接"


def _diag_uv() -> None:
    """调试用：OpenDiveControl.exe --diag-uv，在不同环境组合下测试 uv 启动，结果写入 logs/diag_uv.txt。"""
    import json
    import subprocess

    uv = str(ROOT / "bin" / "uv.exe")
    base = os.environ.copy()
    out: dict = {"frozen": bool(getattr(sys, "frozen", False)), "exe": sys.executable, "cwd": os.getcwd(), "uv": uv}

    def trial(tag: str, env: dict | None, flags: int = 0, cwd: str | None = None) -> None:
        try:
            p = subprocess.Popen(
                [uv, "--version"], env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace", creationflags=flags,
            )
            o, _ = p.communicate(timeout=20)
            out[tag] = [p.returncode, (o or "")[:120]]
        except Exception as e:  # noqa: BLE001
            out[tag] = ["ERR", f"{type(e).__name__}: {e}"]

    trial("01_inherit", None)
    trial("02_inherit_nowin", None, 0x08000000)
    e = dict(base); e.pop("__COMPAT_LAYER", None); trial("03_no_compatlayer", e)
    e = {k: v for k, v in base.items() if k.upper() not in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY") and not k.upper().startswith("PYTHON")}
    trial("04_no_proxy_python", e)
    e = dict(base)
    for k in list(e):
        ku = k.upper()
        if ku.startswith(("_PYI", "SANDBOX_", "CODEBUDDY_", "WORKBUDDY_", "WBNET_", "LSBOX", "NODE_")) or k in (
            "QML2_IMPORT_PATH", "QT_PLUGIN_PATH", "BASH_ENV", "__COMPAT_LAYER", "IN_DOCKER", "TERM",
            "MSYSTEM", "MSYS", "SHLVL", "OLDPWD", "ELECTRON_RUN_AS_NODE", "TRACEPARENT", "BAGGAGE", "AI_DOC_PAPER_PYTHON",
        ):
            e.pop(k, None)
    trial("05_sanitized", e)
    e = dict(base); e["PATH"] = r"C:\Windows\System32;C:\Windows;C:\Windows\System32\Wbem"; trial("06_cleanpath", e)
    e = {k: base[k] for k in ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "USERNAME", "COMPUTERNAME", "OS", "PATHEXT") if k in base}
    e["PATH"] = r"C:\Windows\System32;C:\Windows;C:\Windows\System32\Wbem"
    trial("07_minimal", e)
    trial("08_cwd_temp", dict(base), 0, os.environ.get("TEMP"))
    trial("09_comspec", dict(base), 0, None)
    # 通过 cmd /c 启动对照
    try:
        p = subprocess.run(f'"{uv}" --version', shell=True, capture_output=True, text=True, timeout=20)
        out["10_shell"] = [p.returncode, ((p.stdout or "") + (p.stderr or ""))[:120]]
    except Exception as e:  # noqa: BLE001
        out["10_shell"] = ["ERR", f"{type(e).__name__}: {e}"]
    (ROOT / "logs" / "diag_uv.txt").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


_SINGLE_MUTEX: list = []


def _already_running_and_focus() -> bool:
    """只允许一个控制中心实例：已有实例在运行时，把它窗口提到前台并返回 True。"""
    try:
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        handle = k32.CreateMutexW(None, False, "Local\\OpenDiveControlCenter_SingleInstance")
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            u32 = ctypes.windll.user32
            hwnd = u32.FindWindowW(None, "OpenDive 控制中心")
            if hwnd:
                u32.ShowWindow(hwnd, 9)  # SW_RESTORE
                u32.SetForegroundWindow(hwnd)
            return True
        _SINGLE_MUTEX.append(handle)  # 保持句柄存活到进程退出
    except Exception:  # noqa: BLE001
        pass
    return False


def main() -> None:
    if "--diag-uv" in sys.argv:
        _diag_uv()
        return
    if _already_running_and_focus():
        return
    autosetup = "--autosetup" in sys.argv
    QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_EnableHighDpiScaling, True)
    app = QtWidgets.QApplication(sys.argv)
    app.setStyleSheet(QSS)
    app.setWindowIcon(QtGui.QIcon(str(ICON_PATH)) if ICON_PATH.is_file() else app.windowIcon())
    win = ControlCenter()
    win.show()
    if "--settings" in sys.argv:
        win.tabs.setCurrentIndex(2)
    elif "--voiceprint" in sys.argv:
        win.tabs.setCurrentIndex(3)
    if "--vp-selftest" in sys.argv:
        # 调试用：OpenDiveControl.exe --vp-selftest status|enroll|test|reset，自动触发一次声纹操作并把结果写入 logs/vp_selftest.json
        i = sys.argv.index("--vp-selftest")
        act = sys.argv[i + 1] if i + 1 < len(sys.argv) else "status"
        win.tabs.setCurrentIndex(3)
        win._vp_selftest = act
        QtCore.QTimer.singleShot(1500, lambda: win._vp_run(act))
    if autosetup:
        QtCore.QTimer.singleShot(900, win._on_autosetup)
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
