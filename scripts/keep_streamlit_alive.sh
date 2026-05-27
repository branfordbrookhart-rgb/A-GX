#!/bin/zsh
set -euo pipefail

ROOT="/Users/gengshuoyang/Desktop/GX"
APP_CMD="$ROOT/.venv/bin/streamlit run app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true --browser.gatherUsageStats false"

cd "$ROOT"

while true; do
  if curl -fsS --max-time 2 http://127.0.0.1:8501 >/dev/null 2>&1; then
    sleep 3
    continue
  fi

  echo "[$(date '+%Y-%m-%d %H:%M:%S')] streamlit not reachable, starting..."
  /bin/zsh -lc "$APP_CMD" || true
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] streamlit exited, retry in 2s"
  sleep 2
done
