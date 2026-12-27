# -*- coding: utf-8 -*-
"""OpenDive 一键本机初始化（bootstrap）。

用于在「从未配置过任何环境」的 Windows 10/11 x64 电脑上，从零自动完成 OpenDive 运行所需
的全部本机配置，且不修改系统 Python / 不写系统环境变量（全部自包含在安装目录内）：

  1. 准备安装目录结构（bin / certs / logs / client/models / tools），并把控制中心 EXE 复制到安装目录；
  2. 获取 uv（包管理器，放到 <root>\\bin\\uv.exe）；
  3. 安装 Python 3.12 独立运行时（<root>\\.python）并创建虚拟环境 <root>\\.venv；
  4. 获取 OpenDive 源码（client / server / scripts / requirements 等）；
  5. 用国内 PyPI 镜像安装客户端 + 网关依赖（以及 pylnk3、cryptography）；
  6. 下载端侧语音模型：Silero VAD、ERes2NetV2 / CAM++ 声纹、SenseVoice-Small int8 回退；
  7. 下载 FFmpeg（含 gdigrab 抓屏与 libx264 编码）；
  8. 生成图标、自签 TLS 证书、.env 配置与启动器脚本；
  9. 创建桌面快捷方式（OpenDive 控制中心 / OpenDive 一键配置）；
 10. 清理安装过程产生的临时文件。

本模块只依赖标准库，可被 PyQt 界面在后台线程调用，也可直接用系统 Python 运行做冒烟测试。
所有步骤都是幂等的：已配置好的部分会自动跳过。
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) OpenDiveSetup/1.0"}

# --------------------------------------------------------------------------- #
# 下载源（优先国内 GitHub 加速镜像，失败自动回退直连）
# --------------------------------------------------------------------------- #
GH_MIRRORS = ("https://gh-proxy.com/", "https://ghproxy.net/")

REPO_ZIP_URL = "https://github.com/HouShengxi/OpenDive/archive/refs/heads/main.zip"
UV_ZIP_URL = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
# uv 在 PyPI 上以 wheel 形式发布（内含 uv.exe / uvw.exe / uvx.exe），走国内 PyPI 镜像比 GitHub 加速镜像快得多
UV_PYPI_INDEXES = (
    "https://mirrors.aliyun.com/pypi/simple/uv/",
    "https://pypi.tuna.tsinghua.edu.cn/simple/uv/",
)
PYTHON_INSTALL_MIRROR = "https://gh-proxy.com/https://github.com/astral-sh/python-build-standalone/releases/download"
PIP_INDEXES = ("https://mirrors.aliyun.com/pypi/simple/", "https://pypi.tuna.tsinghua.edu.cn/simple/")

SILERO_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
SILERO_HF_URL = "https://hf-mirror.com/R4kSo1997/sherpa-onnx-silero-vad-v5/resolve/main/silero_vad.onnx"
SENSEVOICE_HF_BASE = "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main"
CAMPLUS_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
    "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
)
ERES2NET_FILENAME = "3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common.onnx"
ERES2NET_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + ERES2NET_FILENAME
)
ERES2NET_HF_URL = "https://hf-mirror.com/csukuangfj/speaker-embedding-models/resolve/main/" + ERES2NET_FILENAME
ERES2NET_SHA256 = "eda0bf86422a9725a3523d5a1d3d75dedf340664e0ba65cfc1c7b2a78b6cf0b5"
ERES2NET_SIZE = 71441527
SENSEVOICE_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2"
)
FFMPEG_URLS = (
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://gh-proxy.com/https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
    "ffmpeg-master-latest-win64-gpl.zip",
)

MODEL_RULES = {
    "client/models/silero_vad.onnx": 600_000,
    "client/models/3dspeaker_eres2netv2.onnx": 70_000_000,
    "client/models/3dspeaker_campplus.onnx": 28_000_000,
    "client/models/sense-voice-int8/model.int8.onnx": 200_000_000,
    "client/models/sense-voice-int8/tokens.txt": 200_000,
}
FFMPEG_MIN_SIZE = 20_000_000

EXTRA_PIP = ("pylnk3", "cryptography")
IMPORT_CHECK = (
    "import PyQt5.QtWidgets, PyQt5.QtSvg, fastapi, uvicorn, websockets, httpx, av, "
    "sherpa_onnx, sounddevice, comtypes, PIL, numpy, pylnk3, cryptography"
)

DESKTOP_SHORTCUTS = (
    ("OpenDive 控制中心.lnk", "", "OpenDive 控制中心 — 桌面语音视觉助手"),
    ("OpenDive 一键配置.lnk", "--autosetup", "OpenDive 一键配置 — 自动完成本机全部初始化设置"),
)


class SetupCancelled(Exception):
    pass


# --------------------------------------------------------------------------- #
# 资源与路径
# --------------------------------------------------------------------------- #
def payload_dir() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        p = Path(base) / "payload"
        if p.is_dir():
            return p
    return Path(__file__).resolve().parent / "payload"


def resource(name: str) -> Path:
    return payload_dir() / name


def desktop_dir() -> Path:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as k:
            val, _ = winreg.QueryValueEx(k, "Desktop")
            p = Path(os.path.expandvars(val))
            if p.is_dir():
                return p
    except Exception:  # noqa: BLE001
        pass
    return Path.home() / "Desktop"


def setup_tmp(root: Path) -> Path:
    return root / ".setup_tmp"


def uv_cache_tmp() -> Path:
    return Path(tempfile.gettempdir()) / "OpenDiveSetup" / "uv-cache"


def _fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{n:.1f} GB"


# --------------------------------------------------------------------------- #
# 检测（用于界面清单与幂等判断）
# --------------------------------------------------------------------------- #
def _python_ok(root: Path) -> bool:
    py = root / ".venv" / "Scripts" / "python.exe"
    return py.is_file()


def _source_ok(root: Path) -> bool:
    return all(
        (root / rel).is_file()
        for rel in (
            "client/opendive_app.py",
            "server/gateway.py",
            "scripts/download_models.py",
            "requirements-client.txt",
            "requirements-server.txt",
        )
    )


def _models_ok(root: Path) -> bool:
    try:
        for rel, min_size in MODEL_RULES.items():
            p = root / rel
            if not p.is_file() or p.stat().st_size < min_size:
                return False
        return True
    except OSError:
        return False


def _ffmpeg_ok(root: Path) -> bool:
    p = root / "bin" / "ffmpeg.exe"
    try:
        return p.is_file() and p.stat().st_size > FFMPEG_MIN_SIZE
    except OSError:
        return False


def _files_ok(root: Path) -> bool:
    return all(
        (root / rel).is_file()
        for rel in (
            "certs/server.crt",
            "certs/server.key",
            ".env",
            "start_gateway_win.py",
            "launch_opendive.py",
            "bin/opendive.ico",
        )
    )


def _req_hash(root: Path) -> str:
    h = hashlib.sha256()
    for n in ("requirements-client.txt", "requirements-server.txt"):
        p = root / n
        h.update(p.read_bytes() if p.is_file() else b"")
    h.update(b"|opendive-extras=pylnk3,cryptography|v=2")
    return h.hexdigest()


def _deps_marker(root: Path) -> Path:
    return root / ".venv" / ".opendive_deps.json"


def _deps_marker_ok(root: Path) -> bool:
    m = _deps_marker(root)
    if not m.is_file() or not _python_ok(root):
        return False
    try:
        return json.loads(m.read_text(encoding="utf-8")).get("hash") == _req_hash(root)
    except Exception:  # noqa: BLE001
        return False


def _import_check(root: Path, timeout: float = 90.0) -> tuple[bool, str]:
    py = root / ".venv" / "Scripts" / "python.exe"
    try:
        r = subprocess.run(
            [str(py), "-c", IMPORT_CHECK],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return r.returncode == 0, (r.stdout + r.stderr).strip()[-400:]
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def _shortcut_exists(desktop: Path, root: Path) -> bool:
    for name, _args, _desc in DESKTOP_SHORTCUTS:
        if (desktop / name).is_file():
            return True
    return (desktop / "OpenDive.lnk").is_file()


def probe(root: Path, full: bool = False, desktop: Path | None = None) -> list[dict]:
    """返回各组件当前配置状态（用于界面上的 ✓/✗ 清单）。

    full=False 只做文件级判断，速度很快；full=True 会实际拉起虚拟环境做 import 校验。
    """
    root = Path(root)
    desktop = desktop or desktop_dir()
    items: list[dict] = []

    py_ok = _python_ok(root)
    items.append(
        {
            "key": "env",
            "title": "Python 3.12 独立运行环境（.venv）",
            "ok": py_ok,
            "detail": "已就绪：" + str(root / ".venv") if py_ok else "未安装：将自动下载 Python 3.12 并创建独立虚拟环境",
        }
    )

    src_ok = _source_ok(root)
    items.append(
        {
            "key": "source",
            "title": "OpenDive 源码（客户端 / 网关 / 脚本）",
            "ok": src_ok,
            "detail": "已就绪：" + str(root / "client") if src_ok else "未下载：将自动从仓库获取源码",
        }
    )

    deps_ok = _deps_marker_ok(root)
    deps_detail = "已安装：PyQt5、FastAPI、sherpa-onnx、PyAV 等（及 pylnk3、cryptography）" if deps_ok else ""
    if not deps_ok and full and py_ok:
        ok, out = _import_check(root)
        if ok:
            try:
                _deps_marker(root).write_text(
                    json.dumps({"hash": _req_hash(root), "time": time.strftime("%Y-%m-%d %H:%M:%S")}),
                    encoding="utf-8",
                )
            except OSError:
                pass
            deps_ok = True
            deps_detail = "已安装且导入校验通过"
        else:
            deps_detail = "未安装完整：" + (out[-160:] if out else "缺少依赖")
    if not deps_detail:
        deps_detail = "未安装：将通过国内 PyPI 镜像自动安装"
    items.append({"key": "deps", "title": "Python 依赖（84+ 个包）", "ok": deps_ok, "detail": deps_detail})

    models_ok = _models_ok(root)
    items.append(
        {
            "key": "models",
            "title": "端侧语音模型（Silero VAD / ERes2NetV2 / CAM++ / SenseVoice-Small）",
            "ok": models_ok,
            "detail": "已就绪：约 257 MB，位于 client\\models"
            if models_ok
            else "未下载：将自动下载约 257 MB 语音模型",
        }
    )

    ff_ok = _ffmpeg_ok(root)
    items.append(
        {
            "key": "ffmpeg",
            "title": "FFmpeg（抓屏 gdigrab + H.264 编码）",
            "ok": ff_ok,
            "detail": "已就绪：" + str(root / "bin" / "ffmpeg.exe") if ff_ok else "未下载：将自动下载 FFmpeg 并解压 ffmpeg.exe",
        }
    )

    files_ok = _files_ok(root)
    items.append(
        {
            "key": "files",
            "title": "图标、自签证书、.env 配置与启动器脚本",
            "ok": files_ok,
            "detail": "已生成：certs\\、.env、start_gateway_win.py、launch_opendive.py、bin\\opendive.ico"
            if files_ok
            else "未生成：将自动生成自签 TLS 证书、随机访问令牌与启动脚本",
        }
    )

    lnk_ok = _shortcut_exists(desktop, root)
    items.append(
        {
            "key": "shortcut",
            "title": "桌面快捷方式（OpenDive 控制中心 / 一键配置）",
            "ok": lnk_ok,
            "detail": "已创建：" + str(desktop) if lnk_ok else "未创建：将在桌面生成快捷方式",
        }
    )
    return items


def is_ready(root: Path, desktop: Path | None = None, ignore: tuple = ()) -> bool:
    items = probe(root, full=False, desktop=desktop)
    return all(i["ok"] for i in items if i["key"] not in ignore)


# --------------------------------------------------------------------------- #
# 镜像下载器（多线程 Range 分块 + 断点重试 + 镜像轮换）
# --------------------------------------------------------------------------- #
def gh_urls(url: str) -> list[str]:
    out = [m + url for m in GH_MIRRORS]
    out.append(url)
    return out


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _probe(url: str, timeout: float = 20.0) -> tuple[int, bool]:
    req = urllib.request.Request(url, headers={**UA, "Range": "bytes=0-0"})
    with _opener().open(req, timeout=timeout) as r:
        status = getattr(r, "status", None) or r.getcode()
        cr = r.headers.get("Content-Range") or ""
        cl = r.headers.get("Content-Length") or "0"
        if cr and "/" in cr and cr.rsplit("/", 1)[1].isdigit():
            return int(cr.rsplit("/", 1)[1]), True
        if status == 206:
            return int(cl), True
        return int(cl or 0), False


def download(
    urls: list[str],
    dest: Path,
    *,
    log=print,
    progress=None,
    cancel: threading.Event | None = None,
    min_size: int = 0,
    workers: int = 16,
    chunk: int = 1024 * 1024,
) -> bool:
    """下载 urls[0] 到 dest。dest 已存在且 ≥ min_size 时跳过返回 False。"""
    dest = Path(dest)
    if dest.is_file():
        try:
            if min_size and dest.stat().st_size >= min_size:
                return False
        except OSError:
            pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")

    total, range_ok, src = 0, False, ""
    errors: list[str] = []
    for u in urls:
        try:
            total, range_ok = _probe(u)
            src = u
            break
        except Exception as e:  # noqa: BLE001
            errors.append(f"{u} -> {type(e).__name__}: {e}")
    if not src:
        raise RuntimeError("所有下载源都无法连接：" + "；".join(errors[:3]))

    log(f"下载 {dest.name}（{_fmt_bytes(total) if total else '大小未知'}）← {src}")
    started = time.time()
    done = [0]
    last_report = [0.0]
    lock = threading.Lock()

    def report(force: bool = False) -> None:
        if not progress:
            return
        now = time.time()
        if not force and now - last_report[0] < 0.25:
            return
        last_report[0] = now
        elapsed = max(0.05, now - started)
        speed = done[0] / elapsed
        if total:
            progress(min(1.0, done[0] / total), f"{dest.name}  {_fmt_bytes(done[0])} / {_fmt_bytes(total)}  {_fmt_bytes(speed)}/s")
        else:
            progress(0.3, f"{dest.name}  {_fmt_bytes(done[0])}  {_fmt_bytes(speed)}/s")

    def read_into(resp, fh, start_pos: int, length: int | None) -> int:
        pos, got = start_pos, 0
        while True:
            if cancel is not None and cancel.is_set():
                raise SetupCancelled()
            want = 262144 if length is None else min(262144, length - got)
            if want <= 0:
                break
            block = resp.read(want)
            if not block:
                break
            with lock:
                fh.seek(pos)
                fh.write(block)
                pos += len(block)
                got += len(block)
                done[0] += len(block)
            report()
        return got

    with open(tmp, "wb") as fh:
        if total:
            fh.truncate(total)

        if range_ok and total > chunk * 2:
            pieces = [(a, min(a + chunk - 1, total - 1)) for a in range(0, total, chunk)]
            q: queue.Queue = queue.Queue()
            for idx, piece in enumerate(pieces):
                q.put((idx, piece))
            # 重试时只在镜像间轮换（GitHub 直连在国内基本不可达，留作最后保底）
            pool = [u for u in urls if u != src and "//github.com/" not in u] or [u for u in urls if u != src] or [src]
            failures: list[tuple[int, str]] = []
            fail_lock = threading.Lock()

            def worker() -> None:
                while True:
                    if cancel is not None and cancel.is_set():
                        return
                    try:
                        idx, (a, b) = q.get_nowait()
                    except queue.Empty:
                        return
                    want = b - a + 1
                    success = False
                    last_err = ""
                    for attempt in range(8):
                        if cancel is not None and cancel.is_set():
                            return
                        u = src if attempt == 0 else pool[(idx + attempt - 1) % len(pool)]
                        try:
                            req = urllib.request.Request(u, headers={**UA, "Range": f"bytes={a}-{b}"})
                            with _opener().open(req, timeout=30) as r:
                                status = getattr(r, "status", None) or r.getcode()
                                if status not in (200, 206):
                                    raise RuntimeError(f"HTTP {status}")
                                if status == 200 and want != total:
                                    raise RuntimeError("该源不支持断点 Range")
                                got = read_into(r, fh, a, want)
                            if got != want:
                                raise RuntimeError(f"分块不完整 {got}/{want}")
                            success = True
                            break
                        except SetupCancelled:
                            return
                        except Exception as e:  # noqa: BLE001
                            last_err = f"{type(e).__name__}: {e}"
                            time.sleep(min(4.0, 0.5 * (attempt + 1)))
                    if not success:
                        with fail_lock:
                            failures.append((idx, last_err))
                    q.task_done()

            threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, min(workers, len(pieces))))]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            if cancel is not None and cancel.is_set():
                raise SetupCancelled()
            if failures:
                raise RuntimeError(f"{len(failures)} 个分块下载失败（{failures[0][1]}）")
            report(force=True)
            got_total = total
        else:
            last_err = ""
            got_total = -1
            for attempt in range(4):
                try:
                    with _opener().open(urllib.request.Request(src, headers=UA), timeout=30) as r:
                        done[0] = 0
                        fh.seek(0)
                        fh.truncate(0)
                        got_total = read_into(r, fh, 0, None)
                    break
                except SetupCancelled:
                    raise
                except Exception as e:  # noqa: BLE001
                    last_err = f"{type(e).__name__}: {e}"
                    time.sleep(1.0 + attempt)
            if got_total < 0:
                raise RuntimeError(f"下载失败：{last_err}")
            report(force=True)

    got_size = tmp.stat().st_size
    if total and got_size != total:
        raise RuntimeError(f"文件大小不符：期望 {total} 字节，实际 {got_size} 字节")
    if min_size and got_size < min_size:
        raise RuntimeError(f"文件过小：{got_size} 字节（至少应为 {min_size}）")
    os.replace(tmp, dest)
    secs = max(0.1, time.time() - started)
    log(f"完成 {dest.name}：{_fmt_bytes(got_size)}，用时 {secs:.1f}s，平均 {_fmt_bytes(got_size / secs)}/s")
    return True


# --------------------------------------------------------------------------- #
# 子进程与解压
# --------------------------------------------------------------------------- #
def run_cmd(
    cmd: list[str],
    *,
    env: dict | None = None,
    cwd: Path | None = None,
    log=print,
    timeout: float = 900.0,
    cancel: threading.Event | None = None,
) -> int:
    log("$ " + " ".join(cmd))
    p = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )
    tail: list[str] = []
    assert p.stdout is not None
    for line in p.stdout:
        line = line.rstrip()
        if line:
            log("  " + line[:300])
            tail.append(line)
            tail = tail[-40:]
        if cancel is not None and cancel.is_set():
            p.kill()
            raise SetupCancelled()
    rc = p.wait(timeout=timeout)
    if rc != 0:
        log(f"命令退出码 {rc}")
    return rc


def _uv_path(root: Path) -> Path:
    return root / "bin" / "uv.exe"


def _uv_env(root: Path) -> dict:
    env = os.environ.copy()
    env["UV_PYTHON_INSTALL_DIR"] = str(root / ".python")
    env["UV_PYTHON_INSTALL_MIRROR"] = PYTHON_INSTALL_MIRROR
    env["UV_CACHE_DIR"] = str(uv_cache_tmp())
    env["UV_NO_PROGRESS"] = "1"
    env["PYTHONUTF8"] = "1"
    return env


def _extract_zip_members(zip_path: Path, dest_dir: Path, predicate, strip_top: bool = False) -> list[str]:
    """解压 zip 中符合 predicate(name) 的成员到 dest_dir。"""
    written: list[str] = []
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            name = info.filename
            if strip_top:
                parts = name.split("/", 1)
                if len(parts) < 2 or not parts[1]:
                    continue
                name = parts[1]
            if not predicate(name):
                continue
            target = (dest_dir / name).resolve()
            if not str(target).lower().startswith(str(dest_dir.resolve()).lower()):
                continue
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as fi, open(target, "wb") as fo:
                shutil.copyfileobj(fi, fo, 1024 * 1024)
            written.append(name)
    return written


# --------------------------------------------------------------------------- #
# 各配置步骤
# --------------------------------------------------------------------------- #
def step_dirs(root: Path, log, prog, cancel) -> None:
    for rel in ("bin", "certs", "logs", "client/models", "tools", ".venv"):
        (root / rel).mkdir(parents=True, exist_ok=True)
    prog(0.5, "目录结构已就绪")
    exe_dst = root / "OpenDiveControl.exe"
    if getattr(sys, "frozen", False):
        src = Path(sys.executable).resolve()
        try:
            if src != exe_dst.resolve() and not exe_dst.is_file():
                shutil.copy2(src, exe_dst)
                log(f"已把控制中心复制到安装目录：{exe_dst}")
        except OSError as e:
            log(f"复制控制中心到安装目录失败（可忽略）：{e}")
    prog(1.0, "安装目录已就绪")


def _uv_wheel_url() -> str | None:
    """从国内 PyPI 镜像索引里找到最新的 uv Windows 轮子（内含 uv.exe/uvw.exe/uvx.exe）。"""
    for idx in UV_PYPI_INDEXES:
        try:
            req = urllib.request.Request(idx, headers=UA)
            with _opener().open(req, timeout=15) as r:
                txt = r.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        pairs = re.findall(r'href="([^"#]*?uv-([0-9]+(?:\.[0-9]+)+)-py3-none-win_amd64\.whl)', txt)
        if not pairs:
            continue
        ver, href = max(pairs, key=lambda p: tuple(int(x) for x in p[1].split(".")))
        return urllib.parse.urljoin(idx, html.unescape(href))
    return None


def _extract_wheel_exes(whl_path: Path, dest_dir: Path) -> list[str]:
    """把 uv 轮子里的 *.data/scripts/*.exe 解到 dest_dir 顶层。"""
    written: list[str] = []
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(whl_path) as zf:
        for info in zf.infolist():
            low = info.filename.replace("\\", "/").lower()
            if ".data/scripts/" in low and low.endswith(".exe"):
                name = low.rsplit("/", 1)[1]
                target = dest_dir / name
                with zf.open(info) as fi, open(target, "wb") as fo:
                    shutil.copyfileobj(fi, fo, 1024 * 1024)
                written.append(name)
    return written


def _uv_check(uv: Path, root: Path, log, tries: int = 3) -> int:
    """运行 uv --version；刚写入/刚下载的可执行文件偶尔被杀软短暂占用（退出码 5 等），重试几次。"""
    rc = 1
    for i in range(max(1, tries)):
        rc = run_cmd([str(uv), "--version"], env=_uv_env(root), log=log)
        if rc == 0:
            return 0
        if i + 1 < tries:
            time.sleep(0.8 * (i + 1))
    return rc


def step_uv(root: Path, log, prog, cancel) -> None:
    uv = _uv_path(root)
    if uv.is_file():
        rc = _uv_check(uv, root, log, tries=2)
        if rc == 0:
            log("uv 已存在，跳过下载")
            prog(1.0, "uv 已就绪")
            return
    tmp_dir = setup_tmp(root)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    done = False

    # 首选：国内 PyPI 镜像上的 uv 轮子（通常几秒下完），失败再回退 GitHub 加速镜像的 zip
    wheel_url = _uv_wheel_url()
    if wheel_url:
        zpath = tmp_dir / "uv.whl"
        try:
            log(f"下载 uv（PyPI 国内镜像）：{wheel_url.rsplit('/', 1)[-1]}")
            download([wheel_url], zpath, log=log, progress=lambda f, t: prog(f * 0.8, t),
                     cancel=cancel, workers=8, min_size=5_000_000)
            names = _extract_wheel_exes(zpath, root / "bin")
            log("已解压：" + ", ".join(names))
            if uv.is_file() and _uv_check(uv, root, log, tries=3) == 0:
                done = True
            try:
                zpath.unlink()
            except OSError:
                pass
        except SetupCancelled:
            raise
        except Exception as e:  # noqa: BLE001
            log(f"PyPI 镜像获取 uv 失败（{type(e).__name__}: {e}），改用 GitHub 加速镜像 zip...")

    if not done:
        zpath = tmp_dir / "uv.zip"
        download(gh_urls(UV_ZIP_URL), zpath, log=log, progress=lambda f, t: prog(f * 0.8, t),
                 cancel=cancel, workers=16, chunk=512 * 1024, min_size=5_000_000)
        names = _extract_zip_members(zpath, root / "bin", lambda n: n.lower().endswith(".exe"))
        log("已解压：" + ", ".join(names))
        if not uv.is_file():
            raise RuntimeError("uv.exe 未出现在 " + str(root / "bin"))
        if _uv_check(uv, root, log, tries=4) == 0:
            done = True
        if done:
            try:
                zpath.unlink()
            except OSError:
                pass

    if not done:
        raise RuntimeError("uv.exe 无法运行")
    prog(1.0, "uv 已就绪")


def step_python(root: Path, log, prog, cancel) -> None:
    py = root / ".venv" / "Scripts" / "python.exe"
    if _python_ok(root):
        rc = run_cmd([str(py), "--version"], log=log)
        if rc == 0:
            log("Python 3.12 虚拟环境已存在，跳过")
            prog(1.0, "Python 3.12 环境已就绪")
            return
    if not _uv_path(root).is_file():
        step_uv(root, log, lambda f, t: prog(f * 0.35, t), cancel)
    env = _uv_env(root)
    uv = _uv_path(root)
    log("正在安装 Python 3.12 独立运行时（约 30 MB，来自 python-build-standalone 国内镜像）...")
    rc = run_cmd(
        [
            str(uv),
            "python",
            "install",
            "3.12",
            "--install-dir",
            str(root / ".python"),
            "--mirror",
            PYTHON_INSTALL_MIRROR,
            "--no-bin",
        ],
        env=env,
        log=log,
        cancel=cancel,
    )
    if rc != 0:
        raise RuntimeError("uv 安装 Python 3.12 失败，请检查网络后重试")
    prog(0.65, "Python 3.12 已下载，正在创建虚拟环境 .venv")
    if (root / ".venv").exists():
        shutil.rmtree(root / ".venv", ignore_errors=True)
    rc = run_cmd(
        [str(uv), "venv", "--python", "3.12", "--python-preference", "only-managed", str(root / ".venv")],
        env=env,
        cwd=root,
        log=log,
        cancel=cancel,
    )
    if rc != 0 or not _python_ok(root):
        raise RuntimeError("创建虚拟环境 .venv 失败")
    rc = run_cmd([str(py), "--version"], log=log)
    if rc != 0:
        raise RuntimeError("虚拟环境中的 python.exe 无法运行")
    prog(1.0, "Python 3.12 环境已就绪")


def step_source(root: Path, log, prog, cancel) -> None:
    if _source_ok(root):
        log("OpenDive 源码已存在，跳过下载")
        prog(1.0, "源码已就绪")
        return
    tmp_dir = setup_tmp(root)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    zpath = tmp_dir / "opendive-src.zip"
    download(gh_urls(REPO_ZIP_URL), zpath, log=log, progress=lambda f, t: prog(f * 0.8, t), cancel=cancel, workers=8)
    written = _extract_zip_members(
        zpath,
        root,
        lambda n: n and not n.startswith(".github/") and not n.endswith("/"),
        strip_top=True,
    )
    log(f"已解压源码文件 {len(written)} 个")
    try:
        zpath.unlink()
    except OSError:
        pass
    if not _source_ok(root):
        raise RuntimeError("源码解压不完整，请重试")
    prog(1.0, "源码已就绪")


def step_deps(root: Path, log, prog, cancel) -> None:
    if _deps_marker_ok(root):
        log("Python 依赖已安装（校验通过），跳过")
        prog(1.0, "依赖已就绪")
        return
    if _python_ok(root):
        ok, out = _import_check(root)
        if ok:
            _deps_marker(root).write_text(
                json.dumps({"hash": _req_hash(root), "time": time.strftime("%Y-%m-%d %H:%M:%S")}),
                encoding="utf-8",
            )
            log("检测到依赖已安装且导入正常，写入校验标记后跳过")
            prog(1.0, "依赖已就绪")
            return
    if not _uv_path(root).is_file():
        step_uv(root, log, lambda f, t: prog(f * 0.1, t), cancel)
    if not _python_ok(root):
        raise RuntimeError("虚拟环境尚未就绪，无法安装依赖")
    uv = _uv_path(root)
    py = root / ".venv" / "Scripts" / "python.exe"
    env = _uv_env(root)
    last_out = ""
    for idx, index in enumerate(PIP_INDEXES):
        log(f"正在安装依赖（{len(EXTRA_PIP) + 2} 份清单合并安装，使用 PyPI 镜像：{index}）...")
        cmd = [
            str(uv),
            "pip",
            "install",
            "--python",
            str(py),
            "--index-url",
            index,
            "-r",
            str(root / "requirements-client.txt"),
            "-r",
            str(root / "requirements-server.txt"),
            *EXTRA_PIP,
        ]
        rc = run_cmd(cmd, env=env, cwd=root, log=log, cancel=cancel, timeout=1800)
        if rc == 0:
            break
        last_out = f"镜像 {index} 安装失败（退出码 {rc}），尝试下一个镜像"
        log(last_out)
        if idx == len(PIP_INDEXES) - 1:
            raise RuntimeError("依赖安装失败：" + last_out)
    prog(0.92, "正在校验依赖导入")
    ok, out = _import_check(root)
    if not ok:
        raise RuntimeError("依赖导入校验失败：" + (out or "未知错误"))
    _deps_marker(root).write_text(
        json.dumps({"hash": _req_hash(root), "time": time.strftime("%Y-%m-%d %H:%M:%S")}),
        encoding="utf-8",
    )
    log("依赖安装并校验通过")
    prog(1.0, "依赖已就绪")


def step_models(root: Path, log, prog, cancel) -> None:
    if _models_ok(root):
        log("端侧语音模型已存在，跳过")
        prog(1.0, "语音模型已就绪")
        return
    tmp_dir = setup_tmp(root)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    total_weight = 0.15 + 0.20 + 0.10 + 0.55  # silero + eres2netv2 + campplus + sensevoice
    base = 0.0

    targets = (
        ("client/models/silero_vad.onnx", gh_urls(SILERO_URL) + [SILERO_HF_URL], 600_000, 0.15),
        ("client/models/3dspeaker_eres2netv2.onnx", gh_urls(ERES2NET_URL) + [ERES2NET_HF_URL], 70_000_000, 0.20),
        ("client/models/3dspeaker_campplus.onnx", gh_urls(CAMPLUS_URL), 28_000_000, 0.10),
    )
    for rel, urls, min_size, weight in targets:
        log(f"准备模型 {rel}")
        download(
            urls,
            root / rel,
            log=log,
            progress=lambda f, t, b=base, w=weight: prog(b + f * w, t),
            cancel=cancel,
            min_size=min_size,
            workers=16,
            chunk=512 * 1024,
        )
        base += weight

    sv_dir = root / "client" / "models" / "sense-voice-int8"
    sv_model, sv_tokens = sv_dir / "model.int8.onnx", sv_dir / "tokens.txt"
    sv_ok = sv_model.is_file() and sv_model.stat().st_size >= 200_000_000 and sv_tokens.is_file()
    if not sv_ok:
        # 优先从 hf-mirror 直接下载两个文件（无需解压）；失败再回退 GitHub 压缩包
        try:
            log("准备模型 SenseVoice-Small int8（hf-mirror 直链，约 228 MB）")
            download(
                [SENSEVOICE_HF_BASE + "/model.int8.onnx"],
                sv_model,
                log=log,
                progress=lambda f, t: prog(base + f * 0.52, t),
                cancel=cancel,
                min_size=200_000_000,
                workers=20,
                chunk=1024 * 1024,
            )
            download(
                [SENSEVOICE_HF_BASE + "/tokens.txt"],
                sv_tokens,
                log=log,
                progress=lambda f, t: prog(0.99, t),
                cancel=cancel,
                min_size=200_000,
                workers=2,
                chunk=64 * 1024,
            )
        except SetupCancelled:
            raise
        except Exception as e:  # noqa: BLE001
            if cancel.is_set():
                raise SetupCancelled()
            log(f"hf-mirror 直链下载失败（{e}），改用 GitHub 压缩包方式...")
            tar_path = tmp_dir / "sensevoice.tar.bz2"
            download(
                gh_urls(SENSEVOICE_URL),
                tar_path,
                log=log,
                progress=lambda f, t: prog(base + f * 0.52, t),
                cancel=cancel,
                min_size=150_000_000,
                workers=20,
                chunk=1024 * 1024,
            )
            prog(base + 0.53, "正在解压 SenseVoice 模型...")
            sv_dir.mkdir(parents=True, exist_ok=True)
            wanted = {"model.int8.onnx", "tokens.txt"}
            with tarfile.open(tar_path, "r:bz2") as tf:
                for m in tf:
                    base_name = Path(m.name).name
                    if m.isfile() and base_name in wanted:
                        with tf.extractfile(m) as fi, open(sv_dir / base_name, "wb") as fo:
                            shutil.copyfileobj(fi, fo, 1024 * 1024)
                        log(f"已解压 {base_name}")
                        wanted.discard(base_name)
                        if not wanted:
                            break
            try:
                tar_path.unlink()
            except OSError:
                pass
            if wanted:
                raise RuntimeError("SenseVoice 压缩包中缺少文件：" + ", ".join(sorted(wanted)))
    else:
        log("SenseVoice 模型已存在，跳过")
    if not _models_ok(root):
        raise RuntimeError("语音模型文件不完整，请重试")
    prog(1.0, "语音模型已就绪")


def step_ffmpeg(root: Path, log, prog, cancel) -> None:
    if _ffmpeg_ok(root):
        log("FFmpeg 已存在，跳过")
        prog(1.0, "FFmpeg 已就绪")
        return
    tmp_dir = setup_tmp(root)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    zpath = tmp_dir / "ffmpeg.zip"
    download(
        list(FFMPEG_URLS),
        zpath,
        log=log,
        progress=lambda f, t: prog(f * 0.9, t),
        cancel=cancel,
        min_size=FFMPEG_MIN_SIZE,
        workers=20,
        chunk=2 * 1024 * 1024,
    )
    tmp_ex = tmp_dir / "ffmpeg_extract"
    names = _extract_zip_members(zpath, tmp_ex, lambda n: n.lower().endswith("/bin/ffmpeg.exe") or n.lower() == "ffmpeg.exe")
    if not names:
        raise RuntimeError("FFmpeg 压缩包中未找到 ffmpeg.exe")
    src = tmp_ex / names[0]
    dst = root / "bin" / "ffmpeg.exe"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        try:
            dst.unlink()
        except OSError:
            pass
    shutil.move(str(src), str(dst))
    shutil.rmtree(tmp_ex, ignore_errors=True)
    try:
        zpath.unlink()
    except OSError:
        pass
    rc = run_cmd([str(dst), "-version"], log=log)
    if rc != 0:
        raise RuntimeError("ffmpeg.exe 无法运行")
    log("FFmpeg 已就绪")
    prog(1.0, "FFmpeg 已就绪")


def ensure_env_file(root: Path, log=print) -> bool:
    p = root / ".env"
    if p.is_file():
        return False
    token = secrets.token_hex(32)
    text = (
        "# OpenDive 本地单机配置（由「OpenDive 控制中心 · 一键配置」自动生成，也可手动编辑）\n"
        "OPENDIVE_SERVER=wss://127.0.0.1:8151/ws/skydive-native\n"
        f"OPENDIVE_TOKEN={token}\n"
        "OPENDIVE_VLLM_URL=http://127.0.0.1:8145/v1\n"
        "OPENDIVE_VLLM_MODEL=Qwen4-35B-A3B-FP8\n"
        "OPENDIVE_VLLM_API_KEY=\n"
        "OPENDIVE_GATEWAY_HOST=127.0.0.1\n"
        "OPENDIVE_GATEWAY_PORT=8151\n"
        "OPENDIVE_CPU_GATEWAY=1\n"
    )
    p.write_text(text, encoding="utf-8")
    log("已生成 .env（含随机访问令牌，模型地址默认指向 8145，可在「参数设置」修改）")
    return True


def ensure_gateway_apikey_patch(root: Path, log=print) -> bool:
    """给上游 server/gateway.py 补上 OPENDIVE_VLLM_API_KEY 支持（幂等）。

    上游网关调用模型接口时不带 Authorization 头，像 Basalt 这类要求 API Key 的
    本地服务会直接返回 401。这里做两处最小改动：读取 OPENDIVE_VLLM_API_KEY，
    并把它作为默认请求头挂到 httpx 客户端上。
    """
    p = root / "server" / "gateway.py"
    if not p.is_file():
        return False
    try:
        src = p.read_text(encoding="utf-8")
    except OSError:
        return False
    if "OPENDIVE_VLLM_API_KEY" in src:
        return False
    old_model_line = 'SYSTEM2_MODEL = os.environ.get("OPENDIVE_VLLM_MODEL", "Qwen4-35B-A3B-FP8")'
    old_client_line = "_http = httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=5.0))"
    new_client_block = (
        "_http = httpx.AsyncClient(\n"
        "    timeout=httpx.Timeout(45.0, connect=5.0),\n"
        '    headers={"Authorization": f"Bearer {SYSTEM2_VLLM_API_KEY}"} if SYSTEM2_VLLM_API_KEY else None,\n'
        ")"
    )
    if old_model_line not in src or old_client_line not in src:
        log("提示：gateway.py 结构与预期不同，未能自动补充模型 API Key 支持（可忽略，或手动配置）")
        return False
    patched = src.replace(
        old_model_line,
        old_model_line + '\nSYSTEM2_VLLM_API_KEY = os.environ.get("OPENDIVE_VLLM_API_KEY", "").strip()',
        1,
    ).replace(old_client_line, new_client_block, 1)
    try:
        p.write_text(patched, encoding="utf-8")
    except OSError:
        return False
    log("已为网关补充模型 API Key 支持（OPENDIVE_VLLM_API_KEY → Authorization: Bearer）")
    return True


def step_files(root: Path, log, prog, cancel) -> None:
    changed = False

    # 网关：补充模型 API Key 支持
    if ensure_gateway_apikey_patch(root, log=log):
        changed = True

    # 启动器脚本
    for name in ("start_gateway_win.py", "launch_opendive.py"):
        dst = root / name
        if not dst.is_file():
            shutil.copyfile(resource(name), dst)
            log(f"已写入 {name}")
            changed = True

    # 图标
    ico = root / "bin" / "opendive.ico"
    if not ico.is_file() or ico.stat().st_size < 2000:
        py = root / ".venv" / "Scripts" / "python.exe"
        svg = root / "assets" / "opendive.svg"
        icon_ok = False
        if py.is_file() and svg.is_file():
            try:
                rc = run_cmd([str(py), str(resource("make_icon.py")), str(svg), str(ico)], log=log, timeout=120)
                icon_ok = rc == 0 and ico.is_file() and ico.stat().st_size > 2000
            except OSError:
                icon_ok = False
        if not icon_ok:
            ico.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(resource("opendive.ico"), ico)
            log("已写入默认图标 bin\\opendive.ico")
        else:
            log("已生成图标 bin\\opendive.ico")
        changed = True

    # 自签 TLS 证书
    crt, key = root / "certs" / "server.crt", root / "certs" / "server.key"
    if not (crt.is_file() and key.is_file()):
        py = root / ".venv" / "Scripts" / "python.exe"
        if not py.is_file():
            raise RuntimeError("缺少 Python 环境，无法生成证书")
        rc = run_cmd([str(py), str(resource("make_cert.py")), str(root / "certs")], log=log, timeout=120)
        if rc != 0 or not (crt.is_file() and key.is_file()):
            raise RuntimeError("生成自签 TLS 证书失败")
        log("已生成本地网关自签证书 certs\\server.crt / server.key")
        changed = True

    # .env
    if ensure_env_file(root, log=log):
        changed = True

    log("图标、证书、配置文件与启动器均已就绪" + ("（本次新生成）" if changed else "（跳过）"))
    prog(1.0, "配置文件已就绪")


def create_shortcuts(root: Path, desktop: Path, log=print) -> list[str]:
    exe = root / "OpenDiveControl.exe"
    pyl = root / ".venv" / "Scripts" / "pylnk3.exe"
    icon = root / "bin" / "opendive.ico"
    if not exe.is_file():
        log("未找到 OpenDiveControl.exe（开发模式），跳过桌面快捷方式")
        return []
    if not pyl.is_file():
        raise RuntimeError("缺少 pylnk3.exe，无法创建快捷方式（请重新安装依赖）")
    desktop.mkdir(parents=True, exist_ok=True)
    made: list[str] = []
    for name, args, desc in DESKTOP_SHORTCUTS:
        lnk = desktop / name
        cmd = [str(pyl), "create", str(exe), str(lnk), "--description", desc]
        if icon.is_file():
            cmd += ["--icon", str(icon), "--icon-index", "0"]
        cmd += ["--workdir", str(root)]
        if args:
            cmd += [f"--arguments={args}"]
        rc = run_cmd(cmd, log=log, timeout=60)
        if rc != 0 or not lnk.is_file():
            raise RuntimeError(f"创建快捷方式失败：{name}")
        made.append(str(lnk))
        log(f"已创建桌面快捷方式：{name}" + ("（启动参数 --autosetup）" if args else ""))
    # 清理早期手写的不规范快捷方式（若存在）
    old = desktop / "OpenDive.lnk"
    if old.is_file():
        try:
            old.unlink()
        except OSError:
            pass
    return made


def step_shortcut(root: Path, log, prog, cancel, desktop: Path | None = None) -> None:
    create_shortcuts(root, desktop or desktop_dir(), log=log)
    prog(1.0, "桌面快捷方式已就绪")


def cleanup_temps(root: Path, log=print) -> None:
    removed = 0
    for p in (setup_tmp(root), uv_cache_tmp()):
        if p.exists():
            shutil.rmtree(p, ignore_errors=True)
            removed += 1
            log(f"已清理临时目录：{p}")
    if not removed:
        log("无临时文件需要清理")


# --------------------------------------------------------------------------- #
# 总流程
# --------------------------------------------------------------------------- #
WEB_APP_SOURCE = ["client", ".venv", ".env", "requirements-client.txt"]


def is_install_root(path: Path) -> bool:
    return any((path / m).exists() for m in WEB_APP_SOURCE)


STEPS = (
    ("dirs", "准备安装目录结构", step_dirs, 2),
    ("uv", "获取 uv 包管理器", step_uv, 4),
    ("python", "安装 Python 3.12 独立运行时并创建虚拟环境", step_python, 9),
    ("source", "获取 OpenDive 源码", step_source, 3),
    ("deps", "安装客户端与网关的 Python 依赖", step_deps, 28),
    ("models", "下载端侧语音模型（约 328 MB）", step_models, 30),
    ("ffmpeg", "下载并解压 FFmpeg（约 120 MB）", step_ffmpeg, 15),
    ("files", "生成图标、证书、配置文件与启动器", step_files, 5),
    ("shortcut", "创建桌面快捷方式", step_shortcut, 2),
    ("cleanup", "清理安装临时文件", None, 2),
)


def run_setup(
    root: Path,
    opts: dict | None = None,
    on_log=None,
    on_progress=None,
    cancel: threading.Event | None = None,
) -> tuple[bool, str]:
    """执行一键配置。on_log(str)、on_progress(int 0-100, str) 均为可选回调。"""
    root = Path(root)
    opts = {"shortcut": True, "desktop": None, **(opts or {})}
    cancel = cancel or threading.Event()
    desktop = Path(opts["desktop"]) if opts.get("desktop") else desktop_dir()

    def log(msg: str) -> None:
        if on_log:
            on_log(str(msg))

    weights = [w for *_x, w in STEPS]
    total_w = sum(weights)
    state = {"done": 0.0, "cur_w": 1.0}

    def emit(percent: int, text: str) -> None:
        if on_progress:
            on_progress(int(max(0, min(100, percent))), text)

    def step_prog_for(weight: float, state_ref: dict):
        def p(frac: float, text: str) -> None:
            pct = (state_ref["done"] + max(0.0, min(1.0, frac)) * weight) / total_w * 100.0
            emit(min(99, int(pct)), text)

        return p

    log(f"开始一键配置：安装目录 {root}")
    log(f"桌面快捷方式目录：{desktop}")
    done_w = 0.0
    n = len(STEPS)
    for idx, (key, title, fn, weight) in enumerate(STEPS, start=1):
        if cancel.is_set():
            return False, "已取消一键配置。"
        state["done"] = done_w
        emit(int(done_w / total_w * 100), f"[{idx}/{n}] {title}")
        log(f"\n===== [{idx}/{n}] {title} =====")
        prog = step_prog_for(weight, state)
        try:
            if key == "cleanup":
                cleanup_temps(root, log=log)
                prog(1.0, "已清理临时文件")
            elif key == "shortcut":
                if opts.get("shortcut", True):
                    step_shortcut(root, log, prog, cancel, desktop=desktop)
                else:
                    log("已按设置跳过桌面快捷方式")
                    prog(1.0, "跳过快捷方式")
            else:
                fn(root, log, prog, cancel)
        except SetupCancelled:
            cleanup_temps(root, log=lambda _m: None)
            return False, "已取消一键配置。"
        except Exception as e:  # noqa: BLE001
            log(traceback.format_exc(limit=4))
            log(f"步骤失败：{e}")
            return False, f"步骤「{title}」失败：{e}"
        done_w += weight
    emit(100, "全部配置完成")
    log("\n全部配置完成 ✓")
    return True, "本机环境已全部配置完成：\n• Python 3.12 环境与全部依赖已就绪\n• 端侧语音模型与 FFmpeg 已下载\n• 证书、.env、启动器与桌面快捷方式已生成\n\n现在可以点「一键启动 OpenDive」。"


if __name__ == "__main__":
    # 命令行冒烟测试：python bootstrap.py [安装目录] [--no-shortcut] [--desktop 目录]
    args = sys.argv[1:]
    target = None
    opts_main: dict = {"shortcut": True}
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--no-shortcut":
            opts_main["shortcut"] = False
        elif a == "--desktop" and i + 1 < len(args):
            i += 1
            opts_main["desktop"] = args[i]
        elif not a.startswith("--") and target is None:
            target = Path(a)
        i += 1
    target = target or Path(__file__).resolve().parent.parent
    ok, msg = run_setup(target, opts_main, on_log=print, on_progress=lambda p, t: print(f"[{p:3d}%] {t}"))
    print("\nRESULT:", ok, msg)
    sys.exit(0 if ok else 1)
