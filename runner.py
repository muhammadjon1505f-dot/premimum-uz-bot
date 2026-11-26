"""Token validation, secure .env writing, and cloned bot process lifecycle."""

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import aiohttp

logger = logging.getLogger("botcloner.runner")

TOKEN_RE = re.compile(r"^\d{8,11}:[A-Za-z0-9_-]{35}$")
_FALLBACK_PROCS: Dict[str, subprocess.Popen[bytes]] = {}

# Environment variables belonging to BotCloner or individual bots that must NEVER
# leak from the parent BotCloner process into spawned cloned bot processes.
_SENSITIVE_PARENT_ENV_KEYS = {
    "BOT_TOKEN",
    "BOT_USERNAME",
    "ADMIN_IDS",
    "WEB_PORT",
    "WEBAPP_URL",
    "DB_PATH",
    "CLONES_DIR",
    "BASE_WEB_PORT",
    "TELETHON_API_ID",
    "TELETHON_API_HASH",
    "TELETHON_SESSION",
    "TELETHON_STRING_SESSION",
    "PORT",
    "RENDER_EXTERNAL_URL",
    "KEEP_ALIVE_URL",
}

_FATAL_LOG_MARKERS = (
    ("TelegramConflictError", "Bot tokeni boshqa jarayonda ham ishlayapti (TelegramConflictError)."),
    ("TelegramUnauthorizedError", "Bot tokeni Telegram tomonidan rad etildi (Unauthorized)."),
    ("[XATO]", "Bot konfiguratsiyasida xatolik ([XATO])."),
    ("Traceback (most recent call last)", "Bot ishga tushishda kutilmagan xato bilan to'xtadi."),
)


def clean_subprocess_env() -> Dict[str, str]:
    """Return a copy of os.environ without BotCloner's own bot/session env vars."""
    env = {k: v for k, v in os.environ.items() if k not in _SENSITIVE_PARENT_ENV_KEYS}
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _read_tail_from_offset(path: Path, offset: int) -> str:
    if not path.exists():
        return ""
    try:
        size = path.stat().st_size
        if size <= offset:
            return ""
        start = max(offset, size - 32768)
        with path.open("rb") as f:
            f.seek(start)
            return f.read(32768).decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _detect_log_error(log_text: str) -> Optional[str]:
    for marker, reason in _FATAL_LOG_MARKERS:
        if marker in log_text:
            return reason
    return None


async def _pm2_jlist() -> list[Dict[str, Any]]:
    if not shutil.which("pm2"):
        return []
    proc = await asyncio.create_subprocess_exec(
        "pm2",
        "jlist",
        env=clean_subprocess_env(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate()
    if proc.returncode != 0:
        return []
    try:
        data = json.loads(out.decode("utf-8", errors="ignore") or "[]")
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


async def is_project_running(pm2_name: str) -> bool:
    """Check whether the cloned bot process is currently alive."""
    p = _FALLBACK_PROCS.get(pm2_name)
    if p is not None and p.poll() is None:
        return True
    for app in await _pm2_jlist():
        if app.get("name") == pm2_name:
            return app.get("pm2_env", {}).get("status") == "online"
    return False


async def validate_bot_token(token: str) -> Tuple[bool, Optional[Dict[str, Any]], str]:
    """Validate token via Telegram getMe. Returns (ok, bot_info, error_msg)."""
    clean = (token or "").strip()
    if not TOKEN_RE.match(clean):
        return False, None, "Token formati noto'g'ri. Masalan: 123456789:AA..."
    url = f"https://api.telegram.org/bot{clean}/getMe"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as sess:
            async with sess.get(url) as resp:
                data = await resp.json()
        if data.get("ok") and data.get("result"):
            return True, data["result"], ""
        return False, None, data.get("description", "Token tasdiqlanmadi.")
    except Exception as e:
        return False, None, f"Telegram API bilan aloqa xatosi: {e}"


def write_project_env(
    project_dir: str | Path,
    bot_token: str,
    bot_username: str,
    admin_id: int,
    web_port: int = 0,
) -> Path:
    """Write .env securely (0600) on the server only; never included in exported ZIPs."""
    pdir = Path(project_dir)
    env_file = pdir / ".env"
    lines = [
        f"BOT_TOKEN={bot_token.strip()}",
        f"BOT_USERNAME={bot_username.strip().lstrip('@')}",
        f"ADMIN_IDS={admin_id}",
    ]
    if web_port:
        lines.append(f"WEB_PORT={web_port}")
        lines.append(f"WEBAPP_URL=http://127.0.0.1:{web_port}")
    env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(env_file, 0o600)
    return env_file


def _snapshot_pm2_log_offsets(pm2_name: str) -> Dict[str, int]:
    """Record current byte sizes of PM2 log files for pm2_name before (re)starting."""
    offsets: Dict[str, int] = {}
    pm2_home = Path(os.environ.get("PM2_HOME", str(Path.home() / ".pm2")))
    log_dir = pm2_home / "logs"
    if not log_dir.exists():
        return offsets
    slug = pm2_name.replace("_", "-")
    for pat in (f"{pm2_name}*.log", f"{slug}*.log"):
        for p in log_dir.glob(pat):
            try:
                offsets[str(p.resolve())] = p.stat().st_size
            except OSError:
                pass
    return offsets


async def _pm2_delete_names(pm2_name: str, pdir: Path, env: Dict[str, str]) -> None:
    eco = pdir / "ecosystem.config.js"
    for target in (str(eco) if eco.exists() else None, pm2_name, f"{pm2_name}-web"):
        if not target:
            continue
        proc = await asyncio.create_subprocess_exec(
            "pm2",
            "delete",
            target,
            cwd=str(pdir),
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.communicate()


async def start_project(project_dir: str | Path, pm2_name: str) -> Tuple[bool, str]:
    """Start cloned bot via PM2 (if available) or managed background subprocess, then verify."""
    pdir = Path(project_dir)
    eco = pdir / "ecosystem.config.js"
    clean_env = clean_subprocess_env()

    if shutil.which("pm2") and eco.exists():
        # Delete any previous PM2 registration so stale env vars (e.g. old BOT_TOKEN) are purged.
        await _pm2_delete_names(pm2_name, pdir, clean_env)
        pre_offsets = _snapshot_pm2_log_offsets(pm2_name)

        proc = await asyncio.create_subprocess_exec(
            "pm2",
            "start",
            str(eco),
            cwd=str(pdir),
            env=clean_env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if proc.returncode == 0:
            # Query pm2 jlist ONCE right after start to obtain pid and exact log paths.
            apps = await _pm2_jlist()
            bot_app = next((a for a in apps if a.get("name") == pm2_name), None)
            if not bot_app:
                return False, "PM2 jarayoni ro'yxatdan topilmadi."

            pm2_env = bot_app.get("pm2_env", {})
            err_log = Path(pm2_env["pm_err_log_path"]) if pm2_env.get("pm_err_log_path") else None
            out_log = Path(pm2_env["pm_out_log_path"]) if pm2_env.get("pm_out_log_path") else None

            # Wait up to ~8s for Python + aiogram import and first getUpdates check
            # without spawning repeated heavy `pm2 jlist` Node processes.
            saw_polling = False
            for _ in range(8):
                await asyncio.sleep(1.0)
                new_logs = ""
                for lp in (err_log, out_log):
                    if lp and lp.exists():
                        off = pre_offsets.get(str(lp.resolve()), 0)
                        new_logs += _read_tail_from_offset(lp, off)

                log_err = _detect_log_error(new_logs)
                if log_err:
                    await _pm2_delete_names(pm2_name, pdir, clean_env)
                    return False, log_err

                if "Run polling for bot" in new_logs:
                    if saw_polling:
                        break
                    saw_polling = True

            # Final PM2 status check once polling is up (or timeout reached).
            apps = await _pm2_jlist()
            bot_app = next((a for a in apps if a.get("name") == pm2_name), None)
            if not bot_app:
                return False, "PM2 jarayoni ro'yxatdan topilmadi."
            status = bot_app.get("pm2_env", {}).get("status", "unknown")
            if status != "online":
                await _pm2_delete_names(pm2_name, pdir, clean_env)
                return False, f"Bot PM2 da to'xtab qoldi (holat: {status})."

            save_proc = await asyncio.create_subprocess_exec(
                "pm2",
                "save",
                env=clean_env,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await save_proc.communicate()
            return True, "PM2 orqali ishga tushirildi"
        logger.warning("pm2 start failed (%s), falling back to Popen: %s", proc.returncode, err.decode(errors="ignore"))

    # Fallback: launch python3 bot.py (+ web_server.py if exists)
    await stop_project(project_dir, pm2_name)
    log_path = pdir / "runtime.log"
    start_offset = log_path.stat().st_size if log_path.exists() else 0
    with open(log_path, "ab") as log_f:
        if (pdir / "web_server.py").exists():
            wp = subprocess.Popen(
                ["python3", "web_server.py"], cwd=str(pdir), env=clean_env, stdout=log_f, stderr=log_f
            )
            _FALLBACK_PROCS[f"{pm2_name}-web"] = wp

        bp = subprocess.Popen(["python3", "bot.py"], cwd=str(pdir), env=clean_env, stdout=log_f, stderr=log_f)
        _FALLBACK_PROCS[pm2_name] = bp

    await asyncio.sleep(2.0)
    if bp.poll() is not None:
        log_err = _detect_log_error(_read_tail_from_offset(log_path, start_offset))
        await stop_project(project_dir, pm2_name)
        return False, log_err or f"Bot ishga tushishda to'xtadi (exit={bp.returncode})"

    log_err = _detect_log_error(_read_tail_from_offset(log_path, start_offset))
    if log_err:
        await stop_project(project_dir, pm2_name)
        return False, log_err

    return True, "Fon jarayonida ishga tushirildi"


async def stop_project(project_dir: str | Path, pm2_name: str) -> None:
    pdir = Path(project_dir)
    if shutil.which("pm2"):
        await _pm2_delete_names(pm2_name, pdir, clean_subprocess_env())

    for key in (pm2_name, f"{pm2_name}-web"):
        p = _FALLBACK_PROCS.pop(key, None)
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
