"""Configuration for BotCloner Builder Bot."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.exists():
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


_DOTENV = _load_dotenv(BASE_DIR / ".env")


def _get_env(key: str, default: str = "") -> str:
    val = os.getenv(key)
    if val is not None and val != "":
        return val
    return _DOTENV.get(key, default)


BOT_TOKEN: str = _get_env("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE").strip()
DB_PATH: str = _get_env("DB_PATH", str(BASE_DIR / "cloner.db")).strip()
CLONES_DIR: Path = Path(_get_env("CLONES_DIR", str(BASE_DIR / "cloned_bots"))).resolve()
CLONES_DIR.mkdir(parents=True, exist_ok=True)

_raw_admins = _get_env("ADMIN_IDS", "8191930658,8893717129")
ADMIN_IDS: list[int] = [int(x.strip()) for x in _raw_admins.split(",") if x.strip().isdigit()]

# Telethon credentials (stored only on server, never exported into clones)
TELETHON_API_ID: int = int(_get_env("TELETHON_API_ID", "38883376"))
TELETHON_API_HASH: str = _get_env("TELETHON_API_HASH", "67909afdf0fe6c23e6af29985f645297").strip()
TELETHON_STRING_SESSION: str = _get_env("TELETHON_STRING_SESSION", "").strip()
TELETHON_SESSION: str = _get_env(
    "TELETHON_SESSION", str(BASE_DIR / "sessions" / "telethon_session")
).strip()

BASE_WEB_PORT: int = int(_get_env("BASE_WEB_PORT", "8810"))
