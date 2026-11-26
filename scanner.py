"""Live Telegram bot & website scanner with 1%..100% progress callbacks."""

import asyncio
import html
import logging
import re
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import aiohttp
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.users import GetFullUserRequest

import config

logger = logging.getLogger("botcloner.scanner")

ProgressCB = Callable[[int, str], Awaitable[None]]

TELETHON_LOCK = _TELETHON_LOCK = asyncio.Lock()
_TG_LINK_RE = re.compile(r"^(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z0-9_]{3,64})(?:[/?].*)?$", re.I)


def parse_target_input(raw: str) -> Tuple[Optional[str], Optional[str]]:
    """Classify user input as ('tg_bot', username) or ('web_site', https_url)."""
    txt = (raw or "").strip()
    if not txt:
        return None, None
    if txt.startswith("@") and re.fullmatch(r"@[A-Za-z0-9_]{3,64}", txt):
        return "tg_bot", txt.lstrip("@")
    m = _TG_LINK_RE.match(txt)
    if m:
        uname = m.group(1)
        if uname.lower() not in {"joinchat", "s", "addstickers", "proxy"}:
            return "tg_bot", uname
    if re.match(r"^https?://[^\s]+$", txt, re.I):
        return "web_site", txt
    if re.fullmatch(r"[A-Za-z0-9_]{4,64}(?:bot|Bot|BOT)", txt):
        return "tg_bot", txt
    return None, None


def entities_to_html(raw_text: str, entities: Any) -> str:
    """Convert Telethon message raw_text + entities into Telegram HTML."""
    if not raw_text:
        return ""
    if not entities:
        return html.escape(raw_text)

    # Telegram offsets are in UTF-16 code units
    utf16 = raw_text.encode("utf-16-le")
    total_units = len(utf16) // 2

    def slice_u16(start: int, end: int) -> str:
        s = max(0, min(start, total_units)) * 2
        e = max(0, min(end, total_units)) * 2
        return utf16[s:e].decode("utf-16-le", errors="ignore")

    opens: Dict[int, List[str]] = {}
    closes: Dict[int, List[str]] = {}
    for ent in entities:
        etype = type(ent).__name__
        st = ent.offset
        en = ent.offset + ent.length
        open_tag, close_tag = "", ""
        if etype == "MessageEntityBold":
            open_tag, close_tag = "<b>", "</b>"
        elif etype == "MessageEntityItalic":
            open_tag, close_tag = "<i>", "</i>"
        elif etype == "MessageEntityCode":
            open_tag, close_tag = "<code>", "</code>"
        elif etype == "MessageEntityPre":
            open_tag, close_tag = "<pre>", "</pre>"
        elif etype == "MessageEntityUnderline":
            open_tag, close_tag = "<u>", "</u>"
        elif etype == "MessageEntityStrike":
            open_tag, close_tag = "<s>", "</s>"
        elif etype == "MessageEntitySpoiler":
            open_tag, close_tag = "<tg-spoiler>", "</tg-spoiler>"
        elif etype == "MessageEntityTextUrl":
            url = html.escape(getattr(ent, "url", "") or "", quote=True)
            open_tag, close_tag = f'<a href="{url}">', "</a>"
        elif etype == "MessageEntityCustomEmoji":
            doc_id = getattr(ent, "document_id", None)
            if doc_id:
                open_tag, close_tag = f'<tg-emoji emoji-id="{doc_id}">', "</tg-emoji>"
        if open_tag:
            opens.setdefault(st, []).append(open_tag)
            closes.setdefault(en, []).insert(0, close_tag)

    boundaries = sorted(set([0, total_units] + list(opens.keys()) + list(closes.keys())))
    out: List[str] = []
    for idx, pos in enumerate(boundaries):
        if pos in closes:
            out.extend(closes[pos])
        if pos in opens:
            out.extend(opens[pos])
        if idx + 1 < len(boundaries):
            nxt = boundaries[idx + 1]
            if nxt > pos:
                out.append(html.escape(slice_u16(pos, nxt)))
    return "".join(out)


def _extract_buttons(reply_markup: Any) -> Tuple[str, List[List[Dict[str, Any]]]]:
    if not reply_markup or not hasattr(reply_markup, "rows"):
        return "none", []
    kind = "reply" if "ReplyKeyboard" in type(reply_markup).__name__ else "inline"
    rows: List[List[Dict[str, Any]]] = []
    for row in reply_markup.rows:
        btn_row: List[Dict[str, Any]] = []
        for btn in getattr(row, "buttons", []):
            info: Dict[str, Any] = {"text": getattr(btn, "text", "") or ""}
            btype = getattr(btn, "type", None)
            btype_name = type(btype).__name__ if btype is not None else ""
            btn_name = type(btn).__name__

            # Newer Telethon KeyboardInlineButton wraps details inside btn.type
            if btype_name == "InlineButtonTypeWebView" and getattr(btype, "url", None):
                info["web_app"] = btype.url
            elif btype_name in ("InlineButtonTypeUrl", "InlineButtonTypeUrlAuth") and getattr(btype, "url", None):
                info["url"] = btype.url
            elif btype_name == "InlineButtonTypeCopy" and getattr(btype, "copy_text", None):
                info["copy_text"] = btype.copy_text
            elif btype_name == "InlineButtonTypeSwitchInline":
                info["switch_inline"] = getattr(btype, "query", "") or ""
            else:
                # Legacy/direct Telethon button attributes
                if btn_name in ("KeyboardButtonWebView", "KeyboardButtonSimpleWebView") and getattr(btn, "url", None):
                    info["web_app"] = btn.url
                elif getattr(btn, "web_app", None):
                    info["web_app"] = getattr(btn.web_app, "url", None) or str(btn.web_app)
                elif getattr(btn, "url", None):
                    info["url"] = btn.url
                if getattr(btn, "copy_text", None):
                    ct = btn.copy_text
                    info["copy_text"] = getattr(ct, "text", None) or str(ct)

            if getattr(btn, "icon_custom_emoji_id", None):
                info["icon_custom_emoji_id"] = btn.icon_custom_emoji_id
            btn_row.append(info)
        if btn_row:
            rows.append(btn_row)
    return kind, rows


async def _fetch_web_page(url: str) -> Dict[str, Any]:
    result: Dict[str, Any] = {"url": url, "title": urlparse(url).netloc, "description": "", "html": ""}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as sess:
            async with sess.get(url, headers={"User-Agent": "Mozilla/5.0"}) as resp:
                if resp.status == 200:
                    body = await resp.text(errors="ignore")
                    result["html"] = body
                    tm = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
                    if tm:
                        result["title"] = re.sub(r"\s+", " ", tm.group(1)).strip()
                    dm = re.search(
                        r'<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']', body, re.I | re.S
                    )
                    if dm:
                        result["description"] = dm.group(1).strip()
    except Exception as e:
        logger.warning("Web fetch failed for %s: %s", url, e)
    return result


async def scan_target(
    raw_input: str, assets_dir: Path, progress_cb: ProgressCB
) -> Dict[str, Any]:
    """Scan a @bot or https:// URL and return a structured blueprint."""
    kind, target = parse_target_input(raw_input)
    if not kind or not target:
        raise ValueError("Havola yoki @username noto'g'ri formatda.")

    assets_dir.mkdir(parents=True, exist_ok=True)
    await progress_cb(1, "Ulanish tayyorlanmoqda...")
    await asyncio.sleep(0.25)
    await progress_cb(2, "Nishon tekshirilmoqda...")

    if kind == "web_site":
        return await _scan_website(target, assets_dir, progress_cb)
    return await _scan_telegram_bot(target, assets_dir, progress_cb)


async def _scan_website(url: str, assets_dir: Path, progress_cb: ProgressCB) -> Dict[str, Any]:
    await progress_cb(18, "Sayt HTML sahifasi yuklanmoqda...")
    page = await _fetch_web_page(url)
    await progress_cb(52, "Sahifa tuzilmasi va havolalar ajratilmoqda...")

    html_body = page["html"] or (
        f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(page['title'])}</title></head>"
        f"<body><h1>{html.escape(page['title'])}</h1><p>{html.escape(page['description'])}</p></body></html>"
    )
    (assets_dir / "index.html").write_text(html_body, encoding="utf-8")

    # Find linked Telegram bot if present
    tg_match = re.search(r"https?://t\.me/([A-Za-z0-9_]+bot)", html_body, re.I)
    await progress_cb(80, "Bot va Mini App kodi generatsiya qilinmoqda...")

    return {
        "target_type": "web_site",
        "source": url,
        "title": page["title"],
        "description": page["description"] or f"WebApp: {url}",
        "webapp_url": url,
        "has_webapp": True,
        "menu_button": {"text": "🚀 Ilovani ochish", "url": "__LOCAL_WEBAPP__"},
        "linked_bot": tg_match.group(1) if tg_match else "",
        "start": {
            "html": f"🌐 <b>{html.escape(page['title'])}</b>\n\n{html.escape(page['description'] or url)}",
            "markup_kind": "inline",
            "buttons": [[{"text": "🚀 Ilovani ochish", "web_app": "__LOCAL_WEBAPP__"}]],
            "media": None,
        },
        "menus": {},
        "commands": [{"command": "start", "description": "Botni ishga tushirish"}],
    }


async def _scan_telegram_bot(username: str, assets_dir: Path, progress_cb: ProgressCB) -> Dict[str, Any]:
    async with _TELETHON_LOCK:
        sess = (
            StringSession(config.TELETHON_STRING_SESSION)
            if getattr(config, "TELETHON_STRING_SESSION", "")
            else config.TELETHON_SESSION
        )
        if isinstance(sess, str):
            Path(sess).parent.mkdir(parents=True, exist_ok=True)
        client = TelegramClient(sess, config.TELETHON_API_ID, config.TELETHON_API_HASH)
        await client.connect()
        try:
            if not await client.is_user_authorized():
                raise RuntimeError("Serverdagi Telethon sessiyasi avtorizatsiyadan o'tmagan.")

            await progress_cb(12, f"@{username} profili olinmoqda...")
            bot_ent = await client.get_entity(username)
            full = await client(GetFullUserRequest(bot_ent))
            bot_info = getattr(full.full_user, "bot_info", None)

            title = getattr(bot_ent, "first_name", "") or username
            description = (bot_info.description if bot_info else "") or full.full_user.about or ""
            commands = [
                {"command": c.command, "description": c.description}
                for c in (bot_info.commands or [])
            ] if bot_info else [{"command": "start", "description": "Start"}]

            menu_btn_obj = getattr(bot_info, "menu_button", None) if bot_info else None
            menu_button = None
            if menu_btn_obj and getattr(menu_btn_obj, "url", None):
                menu_button = {
                    "text": getattr(menu_btn_obj, "text", None) or "Open",
                    "url": menu_btn_obj.url,
                }

            await progress_cb(24, "Avatar va tavsif rasmlari yuklanmoqda...")
            try:
                av = await client.download_profile_photo(bot_ent, file=str(assets_dir / "avatar.jpg"))
            except Exception:
                av = None

            await progress_cb(36, "/start buyrug'i yuborilmoqda...")
            sent = await client.send_message(bot_ent, "/start")
            await asyncio.sleep(2.2)
            msgs = await client.get_messages(bot_ent, limit=6)
            start_msg = next((m for m in msgs if not m.out and m.id > sent.id), None)

            start_media = None
            if start_msg and start_msg.photo:
                try:
                    p = await client.download_media(start_msg.photo, file=str(assets_dir / "start_photo.jpg"))
                    if p:
                        start_media = "start_photo.jpg"
                except Exception:
                    pass

            markup_kind, start_btns = _extract_buttons(start_msg.reply_markup if start_msg else None)
            start_html = (
                entities_to_html(start_msg.raw_text or "", start_msg.entities)
                if start_msg
                else f"👋 <b>{html.escape(title)}</b>"
            )

            # Check for WebApp URL in buttons or menu_button
            webapp_url = ""
            for row in start_btns:
                for b in row:
                    if b.get("web_app"):
                        webapp_url = b["web_app"]
                        break
                if webapp_url:
                    break
            if not webapp_url and menu_button and menu_button.get("url"):
                webapp_url = menu_button["url"]

            menus: Dict[str, Dict[str, Any]] = {}
            if start_msg and markup_kind == "inline" and start_btns:
                coords: List[Tuple[int, int, str]] = []
                for ri, row in enumerate(start_btns):
                    for ci, b in enumerate(row):
                        if not b.get("url") and not b.get("web_app") and not b.get("copy_text"):
                            coords.append((ri, ci, b["text"]))

                total_btns = max(1, len(coords))
                for idx, (ri, ci, label) in enumerate(coords[:14]):
                    pct = 42 + int(((idx + 1) / min(total_btns, 14)) * 42)
                    await progress_cb(pct, f"Menyu tekshirilmoqda: {label[:28]}...")

                    s2 = await client.send_message(bot_ent, "/start")
                    await asyncio.sleep(1.3)
                    m2s = await client.get_messages(bot_ent, limit=4)
                    m2 = next((m for m in m2s if not m.out and m.id > s2.id), None)
                    if not m2:
                        continue
                    try:
                        cb_res = await m2.click(ri, ci)
                        await asyncio.sleep(1.3)
                        edited = (await client.get_messages(bot_ent, ids=[m2.id]))[0]
                        _, sub_btns = _extract_buttons(edited.reply_markup if edited else None)
                        if not webapp_url:
                            for srow in sub_btns:
                                for sb in srow:
                                    if sb.get("web_app"):
                                        webapp_url = sb["web_app"]
                                        break
                                if webapp_url:
                                    break
                        menus[f"m_{ri}_{ci}"] = {
                            "label": label,
                            "alert": getattr(cb_res, "message", None) if cb_res else None,
                            "html": entities_to_html(edited.raw_text or "", edited.entities) if edited else "",
                            "buttons": sub_btns,
                        }
                    except Exception as e:
                        logger.debug("Click %s,%s failed: %s", ri, ci, e)

            if webapp_url:
                await progress_cb(88, "Mini App HTML yuklanmoqda...")
                web_page = await _fetch_web_page(webapp_url)
                if web_page.get("html"):
                    (assets_dir / "index.html").write_text(web_page["html"], encoding="utf-8")

            await progress_cb(94, "Loyiha fayllari yig'ilmoqda...")
            return {
                "target_type": "tg_bot",
                "source": f"@{username}",
                "title": title,
                "description": description,
                "has_avatar": bool(av),
                "has_webapp": bool(webapp_url),
                "webapp_url": webapp_url,
                "menu_button": menu_button,
                "commands": commands,
                "start": {
                    "html": start_html,
                    "markup_kind": markup_kind,
                    "buttons": start_btns,
                    "media": start_media,
                },
                "menus": menus,
            }
        finally:
            await client.disconnect()
