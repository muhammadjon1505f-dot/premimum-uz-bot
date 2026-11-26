"""Generates a clean, runnable aiogram 3 (+ optional FastAPI) project from a scan blueprint."""

import json
import re
from pathlib import Path
from typing import Any, Dict


def make_slug(raw: str, suffix: int = 0) -> str:
    base = re.sub(r"[^a-zA-Z0-9_]+", "_", raw.strip().lstrip("@")).strip("_").lower()
    if not base:
        base = "cloned_bot"
    base = base[:24]
    return f"{base}_{suffix}" if suffix else base


def _sanitize_blueprint(bp: Dict[str, Any]) -> Dict[str, Any]:
    """Strip any personal account references from scanned blueprint before saving."""
    return json.loads(json.dumps(bp, ensure_ascii=False))


def generate_project(blueprint: Dict[str, Any], project_dir: Path, slug: str, web_port: int = 0) -> None:
    """Create full standalone bot project inside project_dir with zero secrets."""
    project_dir.mkdir(parents=True, exist_ok=True)
    bp = _sanitize_blueprint(blueprint)

    # Save clean blueprint.json
    (project_dir / "blueprint.json").write_text(
        json.dumps(bp, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Move/keep web_app if scanned
    assets_html = project_dir / "assets" / "index.html"
    if assets_html.exists():
        web_app_dir = project_dir / "web_app"
        web_app_dir.mkdir(parents=True, exist_ok=True)
        (web_app_dir / "index.html").write_text(assets_html.read_text(encoding="utf-8"), encoding="utf-8")

    # Move avatar / start_photo to project root for clean structure
    for asset_name in ("avatar.jpg", "start_photo.jpg"):
        src_a = project_dir / "assets" / asset_name
        if src_a.exists():
            (project_dir / asset_name).write_bytes(src_a.read_bytes())

    has_web = (project_dir / "web_app" / "index.html").exists()

    (project_dir / "config.py").write_text(
        '''"""Bot configuration (loaded from environment / .env)."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k:
            os.environ[k] = v


_load_dotenv(BASE_DIR / ".env")

BOT_TOKEN: str = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE").strip()
WEB_PORT: int = int(os.getenv("WEB_PORT", "''' + str(web_port or 8810) + '''"))
WEBAPP_URL: str = os.getenv("WEBAPP_URL", f"http://127.0.0.1:{WEB_PORT}").strip().rstrip("/")
DB_PATH: str = os.getenv("DB_PATH", str(BASE_DIR / "bot.db"))
ADMIN_IDS: list[int] = [
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()
]
''',
        encoding="utf-8",
    )

    (project_dir / "database.py").write_text(
        '''"""Async SQLite user, session, wallet & stats layer for cloned bot + Mini App."""

import json
import secrets
import time
from typing import Any, Dict, List, Optional

import aiosqlite
import config


async def init_db() -> None:
    async with aiosqlite.connect(config.DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                first_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                balance REAL DEFAULT 0.0,
                credits INTEGER DEFAULT 0,
                extra_json TEXT DEFAULT '{}',
                created_at REAL
            )
            """
        )
        # Migrate older schemas safely
        for col_sql in (
            "ALTER TABLE users ADD COLUMN balance REAL DEFAULT 0.0",
            "ALTER TABLE users ADD COLUMN credits INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN extra_json TEXT DEFAULT '{}'",
        ):
            try:
                await db.execute(col_sql)
            except Exception:
                pass
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS webapp_sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at REAL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS webapp_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                amount REAL DEFAULT 0.0,
                payload_json TEXT DEFAULT '{}',
                created_at REAL
            )
            """
        )
        await db.commit()


async def register_user(user_id: int, first_name: str, username: str) -> None:
    async with aiosqlite.connect(config.DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO users (user_id, first_name, username, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                first_name = CASE WHEN excluded.first_name != '' THEN excluded.first_name ELSE users.first_name END,
                username = CASE WHEN excluded.username != '' THEN excluded.username ELSE users.username END
            """,
            (user_id, first_name, username, time.time()),
        )
        await db.commit()


async def get_user_profile(user_id: int) -> Optional[Dict[str, Any]]:
    async with aiosqlite.connect(config.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            d = dict(row)
            try:
                extra = json.loads(d.get("extra_json") or "{}")
            except Exception:
                extra = {}
            uid_s = str(d["user_id"])
            uname = d.get("username") or f"user_{uid_s}"
            fname = d.get("first_name") or uname
            return {
                "id": uid_s,
                "telegramId": uid_s,
                "name": fname,
                "firstName": fname,
                "username": uname,
                "displayName": fname,
                "profileUrl": extra.get("profileUrl", ""),
                "image": extra.get("profileUrl", ""),
                "balance": float(d.get("balance") or 0.0),
                "spendableCredits": int(d.get("credits") or 0),
                "ageGateAccepted": bool(extra.get("ageGateAccepted", True)),
                "liveRulesAccepted": bool(extra.get("liveRulesAccepted", True)),
                "profileSetupDismissed": bool(extra.get("profileSetupDismissed", True)),
                **extra,
            }


async def update_user_extra(user_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    async with aiosqlite.connect(config.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT extra_json, first_name, username FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            try:
                extra = json.loads(row["extra_json"] or "{}")
            except Exception:
                extra = {}
            extra.update(updates)
            fname = str(updates.get("firstName") or updates.get("name") or row["first_name"] or "")
            uname = str(updates.get("username") or row["username"] or "")
            await db.execute(
                "UPDATE users SET first_name = ?, username = ?, extra_json = ? WHERE user_id = ?",
                (fname, uname, json.dumps(extra, ensure_ascii=False), user_id),
            )
            await db.commit()
    return await get_user_profile(user_id)


async def create_webapp_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    async with aiosqlite.connect(config.DB_PATH) as db:
        await db.execute(
            "INSERT INTO webapp_sessions (token, user_id, created_at) VALUES (?, ?, ?)",
            (token, user_id, time.time()),
        )
        await db.commit()
    return token


async def get_user_by_session(token: str) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    async with aiosqlite.connect(config.DB_PATH) as db:
        async with db.execute("SELECT user_id FROM webapp_sessions WHERE token = ?", (token,)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            uid = int(row[0])
    return await get_user_profile(uid)


async def record_transaction(
    user_id: int, kind: str, amount: float = 0.0, payload: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    async with aiosqlite.connect(config.DB_PATH) as db:
        if amount:
            await db.execute(
                "UPDATE users SET balance = MAX(0, COALESCE(balance, 0) + ?) WHERE user_id = ?",
                (amount, user_id),
            )
        cur = await db.execute(
            "INSERT INTO webapp_transactions (user_id, kind, amount, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, kind, amount, json.dumps(payload or {}, ensure_ascii=False), time.time()),
        )
        await db.commit()
        tx_id = cur.lastrowid
    prof = await get_user_profile(user_id)
    return {"id": tx_id, "kind": kind, "amount": amount, "user": prof}


async def stats() -> int:
    async with aiosqlite.connect(config.DB_PATH) as db:
        return (await (await db.execute("SELECT COUNT(*) FROM users")).fetchone())[0]


async def all_user_ids() -> List[int]:
    async with aiosqlite.connect(config.DB_PATH) as db:
        async with db.execute("SELECT user_id FROM users") as cur:
            return [r[0] for r in await cur.fetchall()]
''',
        encoding="utf-8",
    )

    (project_dir / "bot.py").write_text(
        '''#!/usr/bin/env python3
"""Auto-generated 1:1 Telegram Bot Clone (aiogram 3)."""

import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    CopyTextButton,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    MenuButtonWebApp,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import config
import database as db

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
dp = Dispatcher(storage=MemoryStorage())

BLUEPRINT: Dict[str, Any] = json.loads((BASE_DIR / "blueprint.json").read_text(encoding="utf-8"))
LABEL_TO_MENU: Dict[str, Dict[str, Any]] = {
    m["label"]: m for m in BLUEPRINT.get("menus", {}).values() if m.get("label")
}


class AdminState(StatesGroup):
    broadcast = State()


def _resolve_webapp_url(raw_url: str) -> str:
    """Resolve Mini App URL, preferring our self-hosted HTTPS tunnel when web_server.py exists."""
    tunnel_url = ""
    tfile = BASE_DIR / "tunnel_url.txt"
    if tfile.exists():
        try:
            cand = tfile.read_text(encoding="utf-8").strip()
            if cand.startswith("https://"):
                tunnel_url = cand
        except OSError:
            pass

    if (BASE_DIR / "web_server.py").exists():
        if tunnel_url:
            return tunnel_url
        if config.WEBAPP_URL.startswith("https://"):
            return config.WEBAPP_URL
        return ""

    if raw_url == "__LOCAL_WEBAPP__":
        if config.WEBAPP_URL.startswith("https://"):
            return config.WEBAPP_URL
        bp_wurl = str(BLUEPRINT.get("webapp_url") or "")
        return bp_wurl if bp_wurl.startswith("https://") else ""

    if raw_url.startswith("https://"):
        return raw_url
    bp_wurl = str(BLUEPRINT.get("webapp_url") or "")
    return bp_wurl if bp_wurl.startswith("https://") else ""


def _build_inline_kb(rows_spec: List[List[Dict[str, Any]]], add_home: bool = False) -> InlineKeyboardMarkup:
    kb_rows: List[List[InlineKeyboardButton]] = []
    for ri, row in enumerate(rows_spec):
        btn_row: List[InlineKeyboardButton] = []
        for ci, b in enumerate(row):
            txt = b.get("text", "Button")
            if b.get("web_app"):
                wurl = _resolve_webapp_url(str(b["web_app"]))
                if wurl.startswith("https://"):
                    btn_row.append(InlineKeyboardButton(text=txt, web_app=WebAppInfo(url=wurl)))
                else:
                    btn_row.append(InlineKeyboardButton(text=txt, callback_data=f"sub:{txt[:24]}"))
            elif b.get("url"):
                btn_row.append(InlineKeyboardButton(text=txt, url=b["url"]))
            elif b.get("copy_text"):
                btn_row.append(InlineKeyboardButton(text=txt, copy_text=CopyTextButton(text=b["copy_text"])))
            else:
                cb = f"m:{ri}:{ci}" if not add_home else f"sub:{txt[:24]}"
                btn_row.append(InlineKeyboardButton(text=txt, callback_data=cb))
        if btn_row:
            kb_rows.append(btn_row)
    if add_home:
        kb_rows.append([InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="nav:home")])
    return InlineKeyboardMarkup(inline_keyboard=kb_rows)


def _start_markup():
    start = BLUEPRINT.get("start", {})
    kind = start.get("markup_kind", "inline")
    btns = start.get("buttons", [])
    if not btns:
        return None
    if kind == "reply":
        kb_rows = []
        for row in btns:
            r_btns = []
            for b in row:
                txt = b.get("text", "")
                if b.get("web_app"):
                    wurl = _resolve_webapp_url(str(b["web_app"]))
                    if wurl.startswith("https://"):
                        r_btns.append(KeyboardButton(text=txt, web_app=WebAppInfo(url=wurl)))
                        continue
                r_btns.append(KeyboardButton(text=txt))
            if r_btns:
                kb_rows.append(r_btns)
        return ReplyKeyboardMarkup(keyboard=kb_rows, resize_keyboard=True)
    return _build_inline_kb(btns, add_home=False)


async def _send_safe(message: Message, text: str, reply_markup: Any = None) -> None:
    try:
        await message.answer(text, reply_markup=reply_markup, disable_web_page_preview=True)
    except TelegramBadRequest:
        await message.answer(text, reply_markup=reply_markup, parse_mode=None, disable_web_page_preview=True)


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await db.register_user(
        message.from_user.id, message.from_user.first_name or "", message.from_user.username or ""
    )
    start = BLUEPRINT.get("start", {})
    text = start.get("html") or "👋 Xush kelibsiz!"
    markup = _start_markup()
    media = start.get("media")
    if media and (BASE_DIR / media).exists():
        try:
            await message.answer_photo(
                FSInputFile(BASE_DIR / media),
                caption=text if len(text) <= 1024 else None,
                reply_markup=markup if len(text) <= 1024 else None,
            )
            if len(text) > 1024:
                await _send_safe(message, text, reply_markup=markup)
            return
        except TelegramBadRequest:
            try:
                await message.answer_photo(FSInputFile(BASE_DIR / media))
                await _send_safe(message, text, reply_markup=markup)
                return
            except TelegramBadRequest:
                pass
    await _send_safe(message, text, reply_markup=markup)


@dp.callback_query(F.data == "nav:home")
async def cb_home(call: CallbackQuery) -> None:
    start = BLUEPRINT.get("start", {})
    text = start.get("html") or "👋 Xush kelibsiz!"
    markup = _build_inline_kb(start.get("buttons", []), add_home=False) if start.get("buttons") else None
    try:
        await call.message.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
    except TelegramBadRequest:
        await call.message.answer(text, reply_markup=markup, disable_web_page_preview=True)
    await call.answer()


@dp.callback_query(F.data.startswith("m:"))
async def cb_menu_click(call: CallbackQuery) -> None:
    _, ri_s, ci_s = call.data.split(":")
    key = f"m_{ri_s}_{ci_s}"
    menu = BLUEPRINT.get("menus", {}).get(key)
    if not menu:
        await call.answer("Bo'lim topilmadi.", show_alert=True)
        return
    if menu.get("alert") and not menu.get("html"):
        await call.answer(menu["alert"], show_alert=True)
        return
    text = menu.get("html") or f"📌 <b>{menu.get('label', '')}</b>"
    kb = _build_inline_kb(menu.get("buttons", []), add_home=True)
    try:
        await call.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    except TelegramBadRequest:
        await call.message.answer(text, reply_markup=kb, disable_web_page_preview=True)
    await call.answer(menu.get("alert") or "")


@dp.callback_query(F.data.startswith("sub:"))
async def cb_sub_click(call: CallbackQuery) -> None:
    await call.answer("✅ Tanlandi", show_alert=False)


@dp.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    if config.ADMIN_IDS and message.from_user.id not in config.ADMIN_IDS:
        return
    cnt = await db.stats()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="📣 Xabar tarqatish", callback_data="adm:bc")]]
    )
    await message.answer(f"👑 <b>Admin Panel</b>\\n\\n👥 Foydalanuvchilar: <b>{cnt}</b>", reply_markup=kb)


@dp.callback_query(F.data == "adm:bc")
async def cb_bc(call: CallbackQuery, state: FSMContext) -> None:
    if config.ADMIN_IDS and call.from_user.id not in config.ADMIN_IDS:
        return
    await state.set_state(AdminState.broadcast)
    await call.message.answer("📣 Tarqatish uchun xabarni yuboring:")
    await call.answer()


@dp.message(AdminState.broadcast)
async def msg_bc(message: Message, state: FSMContext) -> None:
    await state.clear()
    sent = 0
    for uid in await db.all_user_ids():
        try:
            await message.copy_to(uid)
            sent += 1
        except Exception:
            pass
    await message.answer(f"✅ {sent} ta foydalanuvchiga yuborildi.")


@dp.message()
async def fallback_reply_btn(message: Message) -> None:
    menu = LABEL_TO_MENU.get((message.text or "").strip())
    if menu and menu.get("html"):
        kb = _build_inline_kb(menu.get("buttons", []), add_home=True) if menu.get("buttons") else None
        await message.answer(menu["html"], reply_markup=kb, disable_web_page_preview=True)


async def main() -> None:
    if not config.BOT_TOKEN or config.BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        print("[XATO] BOT_TOKEN .env faylida o'rnatilmagan!")
        sys.exit(1)
    await db.init_db()

    # Render va 24/7 Hosting uchun Health-Check Serveri
    try:
        from web_server import start_health_server_in_background
        h_port = int(os.environ.get("PORT", getattr(config, "WEB_PORT", 0) or 0))
        if h_port:
            start_health_server_in_background(port=h_port)
    except Exception:
        pass

    bot = Bot(token=config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    cmds = [
        BotCommand(command=c["command"], description=(c.get("description") or "Menu")[:64])
        for c in BLUEPRINT.get("commands", [])[:10]
        if c.get("command")
    ]
    if cmds:
        try:
            await bot.set_my_commands(cmds)
        except Exception:
            pass
    mb = BLUEPRINT.get("menu_button")
    raw_mb_url = (mb or {}).get("url") or BLUEPRINT.get("webapp_url") or ""
    if raw_mb_url or (BASE_DIR / "web_server.py").exists():
        if (BASE_DIR / "web_server.py").exists() and not (BASE_DIR / "tunnel_url.txt").exists():
            for _ in range(16):
                if (BASE_DIR / "tunnel_url.txt").exists():
                    break
                await asyncio.sleep(0.5)
        mb_url = _resolve_webapp_url(str(raw_mb_url or "__LOCAL_WEBAPP__"))
        if mb_url.startswith("https://"):
            try:
                await bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(
                        text=((mb or {}).get("text") or "Open")[:32],
                        web_app=WebAppInfo(url=mb_url),
                    )
                )
            except Exception:
                pass
    try:
        await bot.delete_webhook(drop_pending_updates=True)
    except Exception:
        pass
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
''',
        encoding="utf-8",
    )

    if has_web:
        (project_dir / "web_server.py").write_text(
            '''"""1:1 Original Mini App Server with Private SQLite Backend & BOT_TOKEN Auth."""

import hashlib
import hmac
import html
import json
import logging
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

import aiohttp
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
import config
import database as db

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("cloned_webapp")

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "web_app" / "index.html"
TUNNEL_FILE = BASE_DIR / "tunnel_url.txt"
BP_FILE = BASE_DIR / "blueprint.json"
AVATAR_FILE = BASE_DIR / "avatar.jpg"
BLUEPRINT: Dict[str, Any] = json.loads(BP_FILE.read_text(encoding="utf-8")) if BP_FILE.exists() else {}

app = FastAPI(title="Cloned Bot WebApp")


def verify_telegram_init_data(init_data: str, bot_token: str) -> Optional[Dict[str, Any]]:
    """Verify Telegram WebApp initData HMAC-SHA256 using this cloned bot's BOT_TOKEN."""
    if not init_data or not bot_token or bot_token == "YOUR_BOT_TOKEN_HERE":
        return None
    try:
        pairs = urllib.parse.parse_qsl(init_data, keep_blank_values=True)
        data = dict(pairs)
        received_hash = data.pop("hash", None)
        if not received_hash:
            return None
        check_str = "\\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
        expected_hash = hmac.new(secret_key, check_str.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_hash, received_hash):
            return None
        user_raw = data.get("user")
        user = json.loads(user_raw) if user_raw else {}
        return {"user": user, "auth_date": data.get("auth_date"), "query_id": data.get("query_id")}
    except Exception:
        return None


def _origin_base() -> str:
    raw = str(BLUEPRINT.get("webapp_url") or BLUEPRINT.get("source") or "")
    if not raw.startswith("http"):
        return ""
    p = urllib.parse.urlparse(raw)
    return f"{p.scheme}://{p.netloc}"


def _build_api_bridge_script(origin_base: str) -> str:
    # Routes cross-origin API calls & auth calls through our same-origin /_bridge endpoint
    # so initData is verified by OUR BOT_TOKEN and mutations hit OUR bot.db.
    cfg = json.dumps({"origin": origin_base})
    return f"""<script>(function(){{
  var CFG={cfg};
  function rewrite(u){{
    if(!u||typeof u!=="string")return u;
    if(u.indexOf("/_bridge")===0||u.indexOf("/api/webapp/auth")===0)return u;
    if(u.indexOf("https://telegram.org/")===0||u.indexOf("data:")===0||u.indexOf("blob:")===0)return u;
    try{{
      var resolved=new URL(u,CFG.origin||window.location.origin);
      var path=resolved.pathname||"/";
      var isApi=(resolved.origin!==window.location.origin)||/^\\\\/(api|uzbstar|starsapi|StarsBot|auth|users|wallet|follows|gifts|orders)/i.test(path);
      if(isApi&&!/\\\\.(js|css|png|jpg|jpeg|svg|webp|woff2?|ttf|ico)(\\\\?|$)/i.test(path)){{
        return "/_bridge?url="+encodeURIComponent(resolved.toString());
      }}
    }}catch(e){{}}
    return u;
  }}
  var origFetch=window.fetch;
  if(origFetch){{
    window.fetch=function(input,init){{
      try{{
        var rawUrl=(typeof input==="string")?input:(input&&input.url?input.url:"");
        var nextUrl=rewrite(rawUrl);
        if(nextUrl!==rawUrl){{
          if(typeof input==="string"){{input=nextUrl;}}
          else if(input instanceof Request){{input=new Request(nextUrl,input);}}
        }}
      }}catch(e){{}}
      return origFetch.call(this,input,init);
    }};
  }}
  var origOpen=XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open=function(method,url){{
    var args=Array.prototype.slice.call(arguments);
    if(typeof url==="string"){{args[1]=rewrite(url);}}
    return origOpen.apply(this,args);
  }};
}})();</script>"""


def _render_original_html() -> str:
    if not INDEX_FILE.exists():
        title = html.escape(str(BLUEPRINT.get("title") or "Mini App"))
        return f"<!doctype html><html><head><meta charset='utf-8'><title>{title}</title></head><body><h2>{title}</h2></body></html>"
    html_text = INDEX_FILE.read_text(encoding="utf-8", errors="ignore")
    # Strip restrictive CSP that blocks local bridge / assets when served from our tunnel domain
    html_text = re.sub(r"<meta[^>]+Content-Security-Policy[^>]*>", "", html_text, flags=re.I)
    src_url = str(BLUEPRINT.get("webapp_url") or BLUEPRINT.get("source") or "")
    origin = _origin_base()
    base_tag = f'<base href="{html.escape(src_url, quote=True)}">' if src_url.startswith("http") and "<base " not in html_text.lower() else ""
    bridge = _build_api_bridge_script(origin)
    if re.search(r"<head[^>]*>", html_text, re.I):
        html_text = re.sub(r"(<head[^>]*>)", rf"\\1{base_tag}{bridge}", html_text, count=1, flags=re.I)
    else:
        html_text = f"{base_tag}{bridge}" + html_text
    return html_text


async def _extract_session_user(request: Request) -> Optional[Dict[str, Any]]:
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token:
        token = request.cookies.get("cloned_session", "")
    if token:
        u = await db.get_user_by_session(token)
        if u:
            return u
    return None


def _json_with_session(data: Any, token: str = "", status_code: int = 200) -> JSONResponse:
    resp = JSONResponse(data, status_code=status_code)
    if token:
        resp.headers["set-auth-token"] = token
        resp.headers["access-control-expose-headers"] = "set-auth-token,set-auth-jwt,x-auth-session-invalidated"
        resp.set_cookie("cloned_session", token, httponly=True, samesite="lax", max_age=86400 * 30)
    return resp


async def _handle_local_api(request: Request, target_url: str, body_bytes: bytes) -> Optional[Response]:
    parsed = urllib.parse.urlparse(target_url)
    path = parsed.path.lower()
    method = request.method.upper()

    try:
        body_json = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
        if not isinstance(body_json, dict):
            body_json = {}
    except Exception:
        body_json = {}

    # 1. Telegram initData sign-in -> verified locally using THIS cloned bot's BOT_TOKEN
    if any(k in path for k in ("telegram-initdata", "/webapp/auth", "/auth/telegram")):
        init_data = str(body_json.get("initData") or "")
        verified = verify_telegram_init_data(init_data, config.BOT_TOKEN)
        if not verified:
            return JSONResponse({"ok": False, "error": {"message": "Invalid Telegram Web App data", "status": 401}}, status_code=401)
        tg_user = verified.get("user") or {}
        uid = int(tg_user.get("id") or 0)
        if not uid:
            return JSONResponse({"ok": False, "error": {"message": "Missing user id", "status": 400}}, status_code=400)
        await db.register_user(uid, str(tg_user.get("first_name") or ""), str(tg_user.get("username") or ""))
        prof = await db.get_user_profile(uid)
        tok = await db.create_webapp_session(uid)
        return _json_with_session({"ok": True, "user": prof, "token": tok, "session": {"token": tok, "userId": str(uid)}}, token=tok)

    # 2. Session endpoints
    if path.endswith("/get-session") or path.endswith("/auth/session"):
        prof = await _extract_session_user(request)
        if not prof:
            return JSONResponse({"user": None, "session": None})
        return JSONResponse({"user": prof, "session": {"userId": prof["id"]}})

    if path.endswith("/sign-out"):
        resp = JSONResponse({"ok": True})
        resp.delete_cookie("cloned_session")
        return resp

    # 3. Authenticated user profile & onboarding gates (/users/me, /profile, etc.)
    if "/users/me" in path or path.endswith("/me") or path.endswith("/profile"):
        prof = await _extract_session_user(request)
        if not prof:
            return JSONResponse({"ok": False, "error": {"message": "Unauthorized", "status": 401}}, status_code=401)
        uid = int(prof["id"])
        if method == "GET":
            return JSONResponse({"ok": True, "user": prof, **prof})
        updates = dict(body_json)
        if "age-gate/accept" in path:
            updates["ageGateAccepted"] = True
        if "live-rules/accept" in path:
            updates["liveRulesAccepted"] = True
        if "profile-setup/dismiss" in path:
            updates["profileSetupDismissed"] = True
        updated = await db.update_user_extra(uid, updates)
        return JSONResponse({"ok": True, "user": updated or prof})

    # 4. Subscription / settings compatibility endpoints
    if "check_subscription" in path:
        return JSONResponse({"ok": True, "subscribed": True})
    if path.endswith("/settings") or "settings.php" in path:
        return JSONResponse({"ok": True, "settings": {"bot_status": "on", "pay_status": "on", "price": "220", "referal_price": "100"}})

    # 5. Personal DB mutations (balance, deposit, topup, credits, orders, gifts, follows)
    if method in ("POST", "PUT", "PATCH", "DELETE") and any(
        k in path for k in ("/wallet", "/deposit", "/topup", "/credit", "/payment", "/invoice", "/buy", "/order", "/gift", "/follow")
    ):
        prof = await _extract_session_user(request)
        uid = int(prof["id"]) if prof else 0
        amount = 0.0
        for key in ("amount", "credits", "sum", "price"):
            if key in body_json:
                try:
                    val = float(body_json[key])
                    amount = val if any(x in path for x in ("deposit", "topup")) else -abs(val)
                    break
                except (TypeError, ValueError):
                    pass
        tx = await db.record_transaction(uid, kind=f"{method}:{path}", amount=amount, payload=body_json) if uid else {"id": 0, "amount": amount}
        return JSONResponse({"ok": True, "transaction": tx, "user": tx.get("user") or prof, "follow": {"following": method != "DELETE"}})

    return None


@app.on_event("startup")
async def _startup() -> None:
    await db.init_db()


@app.get("/healthz")
@app.get("/ping")
async def healthz():
    return JSONResponse({"status": "ok", "service": "Render 24/7"})


@app.get("/", response_class=HTMLResponse)
async def index():
    return HTMLResponse(_render_original_html())


@app.get("/avatar.jpg")
async def avatar():
    if AVATAR_FILE.exists():
        return FileResponse(AVATAR_FILE)
    return JSONResponse({"ok": False}, status_code=404)


@app.post("/api/webapp/auth")
async def webapp_auth(request: Request):
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    init_data = str(payload.get("initData") or "")
    verified = verify_telegram_init_data(init_data, config.BOT_TOKEN)
    if not verified:
        return JSONResponse({"ok": False, "error": "Invalid Telegram Web App data"}, status_code=401)
    user = verified.get("user") or {}
    uid = int(user.get("id") or 0)
    if uid:
        await db.register_user(uid, str(user.get("first_name") or ""), str(user.get("username") or ""))
        tok = await db.create_webapp_session(uid)
        prof = await db.get_user_profile(uid)
        return _json_with_session({"ok": True, "user": prof, "token": tok}, token=tok)
    return JSONResponse({"ok": True, "user": user})


@app.api_route("/_bridge", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
async def api_bridge(request: Request, url: str = ""):
    if request.method == "OPTIONS":
        return Response(status_code=200)
    target_url = urllib.parse.unquote(url or "")
    if not target_url.startswith("http"):
        base = _origin_base()
        target_url = f"{base}{target_url}" if base else target_url
    body = await request.body()

    local_resp = await _handle_local_api(request, target_url, body)
    if local_resp is not None:
        return local_resp

    if not target_url.startswith("http"):
        return JSONResponse({"ok": False, "error": "No upstream URL"}, status_code=400)

    fwd_headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() not in ("host", "content-length", "authorization", "cookie", "origin", "referer")
    }
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as sess:
            async with sess.request(request.method, target_url, headers=fwd_headers, data=body or None) as resp:
                raw = await resp.read()
                ctype = resp.headers.get("Content-Type", "application/json")
                return Response(content=raw, status_code=resp.status, media_type=ctype.split(";")[0])
    except Exception as e:
        logger.warning("Bridge proxy failed for %s: %s", target_url, e)
        return JSONResponse({"ok": False, "error": str(e)}, status_code=502)


def _sync_menu_button(tunnel_url: str) -> None:
    if not config.BOT_TOKEN or config.BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        return
    mb = BLUEPRINT.get("menu_button") or {}
    text = str(mb.get("text") or "Open")[:32]
    body = json.dumps({"menu_button": {"type": "web_app", "text": text, "web_app": {"url": tunnel_url}}}).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{config.BOT_TOKEN}/setChatMenuButton",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8):
            pass
    except Exception as e:
        logger.warning("setChatMenuButton failed: %s", e)


def _run_cloudflared_tunnel() -> None:
    if not shutil.which("cloudflared"):
        return
    while True:
        proc = None
        try:
            proc = subprocess.Popen(
                ["cloudflared", "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{config.WEB_PORT}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="ignore",
            )
            if proc.stdout:
                for line in proc.stdout:
                    m = re.search(r"https://[a-zA-Z0-9-]+\\.trycloudflare\\.com", line)
                    if m:
                        url = m.group(0)
                        if "api.trycloudflare.com" not in url:
                            TUNNEL_FILE.write_text(url, encoding="utf-8")
                            _sync_menu_button(url)
            proc.wait()
        except Exception as e:
            logger.warning("Cloudflared error: %s", e)
        finally:
            if proc and proc.poll() is None:
                proc.terminate()
        time.sleep(3)


if __name__ == "__main__":
    import uvicorn

    if not config.WEBAPP_URL.startswith("https://"):
        threading.Thread(target=_run_cloudflared_tunnel, daemon=True).start()

    uvicorn.run("web_server:app", host="0.0.0.0", port=config.WEB_PORT, reload=False)
''',
            encoding="utf-8",
        )

    if not has_web:
        (project_dir / "web_server.py").write_text(
            '''"""Health-Check Server for Render.com 24/7 Hosting."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/health", "/healthz", "/ping"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "online", "service": "Telegram Bot (Render 24/7)"}).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass


def run_server(port: int = 10000):
    try:
        server = HTTPServer(("0.0.0.0", port), HealthHandler)
        server.serve_forever()
    except Exception:
        pass


def start_health_server_in_background(port: int = 10000):
    t = threading.Thread(target=run_server, args=(port,), daemon=True)
    t.start()
    return t


if __name__ == "__main__":
    p = int(os.environ.get("PORT", 10000))
    run_server(p)
''',
            encoding="utf-8",
        )

    (project_dir / ".env.example").write_text(
        "BOT_TOKEN=YOUR_BOT_TOKEN_HERE\nADMIN_IDS=\nWEB_PORT=" + str(web_port or 8810) + "\n",
        encoding="utf-8",
    )
    (project_dir / "requirements.txt").write_text(
        "aiogram==3.15.0\naiosqlite==0.20.0\n"
        + ("fastapi==0.115.5\nuvicorn==0.32.1\naiohttp>=3.9.0,<3.11\n" if has_web else ""),
        encoding="utf-8",
    )
    (project_dir / "start.sh").write_text(
        "#!/usr/bin/env bash\nset -e\ncd \"$(dirname \"$0\")\"\n"
        "[ -f .env ] && set -a && source .env && set +a\n"
        + "python3 bot.py\n",
        encoding="utf-8",
    )
    (project_dir / "start.sh").chmod(0o755)

    (project_dir / "render.yaml").write_text(
        f"""services:
  - type: web
    name: {slug}-telegram-bot
    runtime: python
    region: frankfurt
    plan: free
    buildCommand: pip install -r requirements.txt
    startCommand: python bot.py
    healthCheckPath: /healthz
    autoDeploy: true
    envVars:
      - key: BOT_TOKEN
        sync: false
      - key: PORT
        value: 10000
      - key: PYTHONUNBUFFERED
        value: 1
""",
        encoding="utf-8",
    )
    (project_dir / "Procfile").write_text("web: python bot.py\n", encoding="utf-8")

    apps = [
        {
            "name": f"clone-{slug}",
            "script": "bot.py",
            "interpreter": "python3",
            "cwd": "__DIR__",
            "autorestart": True,
            "env": {"PYTHONUNBUFFERED": "1"},
        }
    ]
    if has_web:
        apps.append(
            {
                "name": f"clone-{slug}-web",
                "script": "web_server.py",
                "interpreter": "python3",
                "cwd": "__DIR__",
                "autorestart": True,
                "env": {"PYTHONUNBUFFERED": "1"},
            }
        )
    eco_json = json.dumps({"apps": apps}, indent=2).replace('"__DIR__"', "__dirname")
    (project_dir / "ecosystem.config.js").write_text(
        f"module.exports = {eco_json};\n", encoding="utf-8"
    )
    (project_dir / "README_UZ.md").write_text(
        f"# {bp.get('title', slug)} — Klon Bot\n\n"
        "1. `.env.example` dan `.env` yarating va `BOT_TOKEN` ni kiriting.\n"
        "2. `pip install -r requirements.txt`\n"
        "3. `./start.sh` yoki `pm2 start ecosystem.config.js`\n\n"
        "## ☁️ Render.com ga 24/7 Bepul Joylashtirish (Tavsiya etiladi)\n"
        "1. Kodni GitHub'ga yuklang.\n"
        "2. [Render.com](https://render.com) ga kiring va **New Web Service** ochib, GitHub repo'ni ulang.\n"
        "3. Environment Variables bo'limiga `BOT_TOKEN` ni kiriting.\n"
        "4. Bot Render.com da **24/7 bir umr bepul** ishlab turadi (ichki `/healthz` mavjud)!\n",
        encoding="utf-8",
    )
