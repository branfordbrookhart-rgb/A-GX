from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
EXPORT_DIR = PROJECT_ROOT / "exports"
LOCAL_DIR = PROJECT_ROOT / ".local"
DB_PATH = DATA_DIR / "a_share_strategy.duckdb"
CONFIG_PATH = LOCAL_DIR / "config.json"
SYNC_PAUSE_PATH = LOCAL_DIR / "sync_pause.flag"


def ensure_app_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> Dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {}
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def save_config(config: Dict[str, Any]) -> None:
    ensure_app_dirs()
    CONFIG_PATH.write_text(
        json.dumps(config, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def get_tushare_token() -> Optional[str]:
    token = load_config().get("tushare_token")
    return token or None


def save_tushare_token(token: str) -> None:
    config = load_config()
    config["tushare_token"] = token.strip()
    save_config(config)


def request_sync_pause() -> None:
    ensure_app_dirs()
    SYNC_PAUSE_PATH.write_text("pause", encoding="utf-8")


def clear_sync_pause() -> None:
    if SYNC_PAUSE_PATH.exists():
        SYNC_PAUSE_PATH.unlink()


def is_sync_paused() -> bool:
    return SYNC_PAUSE_PATH.exists()
