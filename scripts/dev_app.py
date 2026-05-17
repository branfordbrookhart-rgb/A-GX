#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
STREAMLIT = ROOT / ".venv" / "bin" / "streamlit"
HOST = "127.0.0.1"
PORT = 8501
URL = f"http://{HOST}:{PORT}"


def port_is_ready(timeout: float = 1.5) -> bool:
    try:
        with urlopen(URL, timeout=timeout) as response:
            return 200 <= getattr(response, "status", 200) < 500
    except URLError:
        return False
    except Exception:
        return False


def launch_streamlit() -> int:
    if not STREAMLIT.exists():
        raise FileNotFoundError(
            f"找不到 Streamlit 可执行文件：{STREAMLIT}\n"
            "请先在项目根目录执行：.venv/bin/pip install -r requirements.txt"
        )

    os.execv(
        str(STREAMLIT),
        [
            str(STREAMLIT),
            "run",
            "app.py",
            "--server.address",
            HOST,
            "--server.port",
            str(PORT),
            "--server.headless",
            "true",
        ],
    )


def cmd_status() -> int:
    if port_is_ready():
        print(f"已运行：{URL}")
        return 0
    print(f"未运行：{URL}")
    return 1


def cmd_start() -> int:
    if port_is_ready():
        print(f"已在运行：{URL}")
        return 0

    print(f"正在启动：{URL}")
    launch_streamlit()
    return 0


def _list_listeners_on_port() -> list[int]:
    try:
        result = subprocess.run(
            [
                "lsof",
                "-tiTCP:8501",
                "-sTCP:LISTEN",
            ],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return []
    if result.returncode != 0 or not result.stdout.strip():
        return []
    pids: list[int] = []
    for line in result.stdout.splitlines():
        try:
            pids.append(int(line.strip()))
        except ValueError:
            continue
    return pids


def cmd_restart() -> int:
    pids = _list_listeners_on_port()
    if pids:
        print(f"正在停止端口 {PORT} 上的进程：{', '.join(str(pid) for pid in pids)}")
        for pid in pids:
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                continue
            except Exception as exc:
                print(f"停止进程 {pid} 失败：{exc}")
    return cmd_start()


def main() -> int:
    parser = argparse.ArgumentParser(description="一键检查并启动本地 Streamlit 页面")
    parser.add_argument(
        "command",
        nargs="?",
        choices=("status", "start", "restart"),
        default="start",
        help="默认 start；status 只检查；restart 先停再启",
    )
    args = parser.parse_args()

    if args.command == "status":
        return cmd_status()
    if args.command == "restart":
        return cmd_restart()
    return cmd_start()


if __name__ == "__main__":
    raise SystemExit(main())
