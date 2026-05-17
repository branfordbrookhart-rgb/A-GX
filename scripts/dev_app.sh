#!/bin/zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STREAMLIT="$ROOT/.venv/bin/streamlit"
HOST="127.0.0.1"
PORT="8501"
URL="http://${HOST}:${PORT}"

port_is_ready() {
  curl -fs "$URL" >/dev/null 2>&1
}

case "${1:-start}" in
  status)
    if port_is_ready; then
      echo "已运行：$URL"
      exit 0
    fi
    echo "未运行：$URL"
    exit 1
    ;;
  restart)
    if command -v lsof >/dev/null 2>&1; then
      local_pids="$(lsof -tiTCP:${PORT} -sTCP:LISTEN || true)"
      if [[ -n "${local_pids}" ]]; then
        echo "正在停止端口 ${PORT} 上的进程：${local_pids}"
        kill -TERM ${local_pids} || true
        sleep 1
      fi
    fi
    ;;
esac

if port_is_ready; then
  echo "已在运行：$URL"
  exit 0
fi

if [[ ! -x "$STREAMLIT" ]]; then
  echo "找不到 Streamlit 可执行文件：$STREAMLIT"
  echo "请先在项目根目录执行：.venv/bin/pip install -r requirements.txt"
  exit 1
fi

echo "正在启动：$URL"
exec "$STREAMLIT" run app.py --server.address "$HOST" --server.port "$PORT" --server.headless true
