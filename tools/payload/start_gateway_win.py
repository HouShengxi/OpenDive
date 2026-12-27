#!/usr/bin/env python3
"""Windows launcher for the OpenDive gateway (uvicorn + TLS), reading D:\\OpenDive\\.env.

Equivalent to `server/scripts/start_gateway.sh` but works natively on Windows.
Usage: .venv\\Scripts\\python.exe start_gateway_win.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def load_env(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def port_listening(host: str, port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((host, port)) == 0


def is_our_gateway(host: str, port: int) -> bool:
    """确认监听该端口的确实是 OpenDive 网关（而不是 Basalt 等其他程序）。"""
    import ssl
    import urllib.request

    ctx = ssl._create_unverified_context()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx)
    )
    for h in ([host] if host not in ("0.0.0.0", "::") else ["127.0.0.1"]):
        try:
            with opener.open(f"https://{h}:{port}/api/health", timeout=1.5) as r:
                body = r.read(400).decode("utf-8", "replace")
                if "OpenDive-Gateway" in body:
                    return True
        except Exception:  # noqa: BLE001
            continue
    return False


def main() -> None:
    load_env(ROOT / ".env")
    port = int(os.environ.get("OPENDIVE_GATEWAY_PORT", "8151"))
    host = os.environ.get("OPENDIVE_GATEWAY_HOST", "127.0.0.1")
    if port_listening(host, port):
        if is_our_gateway(host, port):
            print(f"[OpenDive] gateway already listening on {host}:{port}", flush=True)
            return
        print(
            f"[OpenDive] 端口 {host}:{port} 已被其他程序占用（不是 OpenDive 网关），无法启动。\n"
            f"[OpenDive] 请在「参数设置」把网关端口改为其他端口（默认 8151），模型服务保持它自己的端口。",
            flush=True,
        )
        raise SystemExit(2)

    os.environ.setdefault("OPENDIVE_CPU_GATEWAY", "1")
    os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")
    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    import uvicorn

    cert_dir = ROOT / "certs"
    print(f"[OpenDive] starting gateway on {host}:{port} -> {os.environ.get('OPENDIVE_VLLM_URL')}", flush=True)
    uvicorn.run(
        "server.gateway:app",
        host=host,
        port=port,
        log_level="info",
        ssl_keyfile=str(cert_dir / "server.key"),
        ssl_certfile=str(cert_dir / "server.crt"),
        ws_max_size=16777216,
        ws_per_message_deflate=False,
    )


if __name__ == "__main__":
    main()
