#!/usr/bin/env python3
"""OpenDive Windows 一键启动器。

做三件事（不启动任何本地大模型服务）：
  1. 结束旧的 OpenDive 客户端 / 网关进程（保证每次读取最新的 .env 配置）；
  2. 启动本机 HTTPS + WSS 网关（server/gateway.py，端口 8151）；
  3. 启动 PyQt5 托盘客户端（client/opendive_app.py）。

大模型推理服务由 .env 的 OPENDIVE_VLLM_URL / OPENDIVE_VLLM_MODEL 指向任意 OpenAI 兼容接口。
"""
from __future__ import annotations

import os
import socket
import subprocess
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv" / "Scripts"
PY = VENV / "python.exe"
LOGS = ROOT / "logs"
LOGS.mkdir(exist_ok=True)

CREATE_NO_WINDOW = 0x08000000
LOG_FILE = LOGS / "launcher.log"


def log(msg: str) -> None:
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except OSError:
        pass


def port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((host, port)) == 0


def stop_old(pattern: str) -> None:
    """Kill processes whose command line contains `pattern` (python/pythonw only)."""
    ps = (
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and "
        f"$_.CommandLine -like '*{pattern}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW, timeout=30,
        )
    except Exception as e:  # noqa: BLE001
        log(f"stop_old({pattern}) failed: {e}")


def child_env() -> dict[str, str]:
    env = os.environ.copy()
    prepend = f"{ROOT / 'bin'}{os.pathsep}{VENV}"
    env["PATH"] = prepend + os.pathsep + env.get("PATH", "")
    env["PYTHONUTF8"] = "1"
    return env


def wait_port(port: int, timeout_s: float) -> bool:
    end = time.time() + timeout_s
    while time.time() < end:
        if port_open("127.0.0.1", port):
            return True
        time.sleep(0.3)
    return False


def spawn(cmd: list[str], log_name: str) -> None:
    out = open(LOGS / log_name, "ab", buffering=0)
    subprocess.Popen(
        cmd, cwd=str(ROOT), env=child_env(), stdin=subprocess.DEVNULL,
        stdout=out, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW,
    )


def main() -> None:
    log("---- launcher start ----")
    stop_old("opendive_app.py")
    stop_old("start_gateway_win.py")
    time.sleep(0.4)

    spawn([str(PY), str(ROOT / "start_gateway_win.py")], "gateway.log")
    gw_ok = wait_port(8151, 20.0)
    log(f"gateway listening={gw_ok}")

    spawn([str(PY), str(ROOT / "client" / "opendive_app.py")], "client.log")
    log("client spawned")
    log("---- launcher done ----")


if __name__ == "__main__":
    main()
