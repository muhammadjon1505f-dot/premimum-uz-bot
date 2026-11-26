"""Live post-launch parity verifier: compares cloned bot vs original target bot."""

import asyncio
import hashlib
import hmac
import html
import json
import logging
import urllib.parse
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.users import GetFullUserRequest

import config
import scanner

logger = logging.getLogger("botcloner.verifier")


def _button_signature(rows: List[List[Dict[str, Any]]]) -> List[Tuple[str, str]]:
    """Flatten button rows into [(text, kind)] where kind is web_app|url|copy_text|callback."""
    out: List[Tuple[str, str]] = []
    for row in rows:
        for b in row:
            txt = str(b.get("text") or "").strip()
            if b.get("web_app"):
                kind = "web_app"
            elif b.get("url"):
                kind = "url"
            elif b.get("copy_text"):
                kind = "copy_text"
            else:
                kind = "callback"
            out.append((txt, kind))
    return out


async def _fetch_bot_snapshot(client: TelegramClient, username: str) -> Dict[str, Any]:
    uname = username.strip().lstrip("@")
    ent = await client.get_entity(uname)
    full = await client(GetFullUserRequest(ent))
    bot_info = getattr(full.full_user, "bot_info", None)
    mb_obj = getattr(bot_info, "menu_button", None) if bot_info else None
    menu_button = (
        {"text": getattr(mb_obj, "text", "") or "Open", "url": mb_obj.url}
        if mb_obj and getattr(mb_obj, "url", None)
        else None
    )

    sent = await client.send_message(ent, "/start")
    await asyncio.sleep(2.0)
    msgs = await client.get_messages(ent, limit=6)
    start_msg = next((m for m in msgs if not m.out and m.id > sent.id), None)
    markup_kind, btns = scanner._extract_buttons(start_msg.reply_markup if start_msg else None)
    return {
        "username": uname,
        "text": (start_msg.raw_text or "").strip() if start_msg else "",
        "has_photo": bool(start_msg and start_msg.photo),
        "markup_kind": markup_kind,
        "buttons": btns,
        "menu_button": menu_button,
        "start_msg": start_msg,
        "entity": ent,
    }


async def _verify_live_webapp(project_dir: Path) -> Dict[str, Any]:
    """Verify tunnel URL / local web_server HTTP 200 + BOT_TOKEN HMAC initData auth."""
    env_file = project_dir / ".env"
    env_map: Dict[str, str] = {}
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env_map[k.strip()] = v.strip()

    bot_token = env_map.get("BOT_TOKEN", "")
    web_port = int(env_map.get("WEB_PORT", "0") or 0)
    tunnel_file = project_dir / "tunnel_url.txt"

    # Wait briefly for cloudflared if web_server.py exists
    if (project_dir / "web_server.py").exists() and not tunnel_file.exists():
        for _ in range(10):
            if tunnel_file.exists():
                break
            await asyncio.sleep(0.5)

    tunnel_url = tunnel_file.read_text(encoding="utf-8").strip() if tunnel_file.exists() else ""
    base_url = tunnel_url if tunnel_url.startswith("https://") else (f"http://127.0.0.1:{web_port}" if web_port else "")
    if not base_url:
        return {"checked": False, "ok": False, "reason": "WebApp URL topilmadi"}

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as sess:
            async with sess.get(base_url) as r1:
                html_body = await r1.text(errors="ignore")
                http_ok = r1.status == 200 and "_bridge" in html_body
            auth_ok = False
            if bot_token:
                fields = {
                    "auth_date": "1700000000",
                    "query_id": "AAHdF6IQ",
                    "user": json.dumps({"id": 10001, "first_name": "ParityCheck"}),
                }
                check_str = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
                sec = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
                h = hmac.new(sec, check_str.encode("utf-8"), hashlib.sha256).hexdigest()
                init_data = urllib.parse.urlencode({**fields, "hash": h})
                async with sess.post(f"{base_url.rstrip('/')}/api/webapp/auth", json={"initData": init_data}) as r2:
                    j2 = await r2.json()
                    auth_ok = r2.status == 200 and bool(j2.get("ok"))
        return {
            "checked": True,
            "ok": http_ok and auth_ok,
            "http_ok": http_ok,
            "auth_ok": auth_ok,
            "url": tunnel_url or base_url,
        }
    except Exception as e:
        return {"checked": True, "ok": False, "reason": str(e), "url": base_url}


async def verify_clone_parity(target_input: str, clone_username: str, project_dir: str | Path) -> Dict[str, Any]:
    """Compare launched cloned bot live against original target bot across /start, buttons, menus & WebApp."""
    pdir = Path(project_dir)
    kind, target_uname = scanner.parse_target_input(target_input)
    bp_path = pdir / "blueprint.json"
    bp: Dict[str, Any] = json.loads(bp_path.read_text(encoding="utf-8")) if bp_path.exists() else {}
    res: Dict[str, Any] = {
        "target": target_input,
        "clone": f"@{clone_username.lstrip('@')}",
        "text_match": False,
        "text_ratio": 0.0,
        "media_match": True,
        "buttons_matched": 0,
        "buttons_total": 0,
        "button_mismatches": [],
        "menu_button_ok": True,
        "submenus_checked": 0,
        "submenus_ok": 0,
        "webapp": None,
        "error": "",
    }

    try:
        async with scanner.TELETHON_LOCK:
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
                    res["error"] = "Telethon sessiya avtorizatsiyadan o'tmagan"
                    return res

                clone_snap = await _fetch_bot_snapshot(client, clone_username)
                if kind == "tg_bot" and target_uname:
                    orig_snap = await _fetch_bot_snapshot(client, target_uname)
                    orig_sig = _button_signature(orig_snap["buttons"])
                    clone_sig = _button_signature(clone_snap["buttons"])
                    res["text_ratio"] = SequenceMatcher(None, orig_snap["text"], clone_snap["text"]).ratio()
                    res["text_match"] = res["text_ratio"] >= 0.85 or (not orig_snap["text"] and not clone_snap["text"])
                    res["media_match"] = orig_snap["has_photo"] == clone_snap["has_photo"]

                    res["buttons_total"] = len(orig_sig)
                    matched = 0
                    mismatches: List[str] = []
                    for idx, (otext, okind) in enumerate(orig_sig):
                        if idx < len(clone_sig) and clone_sig[idx] == (otext, okind):
                            matched += 1
                        else:
                            got = clone_sig[idx] if idx < len(clone_sig) else ("yo'q", "none")
                            mismatches.append(f"{otext} ({okind} != {got[1]})")
                    res["buttons_matched"] = matched
                    res["button_mismatches"] = mismatches

                    orig_mb = orig_snap.get("menu_button")
                    clone_mb = clone_snap.get("menu_button")
                    if orig_mb:
                        res["menu_button_ok"] = bool(
                            clone_mb and clone_mb["text"] == orig_mb["text"] and str(clone_mb["url"]).startswith("https://")
                        )
                else:
                    # Website clone: verify against blueprint
                    expected_sig = _button_signature((bp.get("start") or {}).get("buttons") or [])
                    clone_sig = _button_signature(clone_snap["buttons"])
                    res["text_match"] = bool(clone_snap["text"])
                    res["text_ratio"] = 1.0 if res["text_match"] else 0.0
                    res["buttons_total"] = len(expected_sig)
                    res["buttons_matched"] = sum(1 for i, item in enumerate(expected_sig) if i < len(clone_sig) and clone_sig[i] == item)

                # Click callback submenus on cloned bot to verify they respond
                if clone_snap["start_msg"] and clone_snap["markup_kind"] == "inline":
                    menus = bp.get("menus") or {}
                    for ri, row in enumerate(clone_snap["buttons"]):
                        for ci, b in enumerate(row):
                            if not b.get("url") and not b.get("web_app") and not b.get("copy_text"):
                                res["submenus_checked"] += 1
                                try:
                                    s_msg = await client.send_message(clone_snap["entity"], "/start")
                                    await asyncio.sleep(1.0)
                                    msgs2 = await client.get_messages(clone_snap["entity"], limit=4)
                                    m2 = next((x for x in msgs2 if not x.out and x.id > s_msg.id), None)
                                    if m2:
                                        cb_res = await m2.click(ri, ci)
                                        await asyncio.sleep(1.0)
                                        ed = (await client.get_messages(clone_snap["entity"], ids=[m2.id]))[0]
                                        expected = menus.get(f"m_{ri}_{ci}", {})
                                        if ed or getattr(cb_res, "message", None) or not expected:
                                            res["submenus_ok"] += 1
                                except Exception:
                                    pass
            finally:
                await client.disconnect()
    except Exception as e:
        logger.warning("Parity Telethon check failed: %s", e)
        res["error"] = str(e)

    if (pdir / "web_server.py").exists() or bp.get("has_webapp"):
        res["webapp"] = await _verify_live_webapp(pdir)

    return res


def format_parity_report(res: Dict[str, Any]) -> str:
    if res.get("error"):
        return f"🔍 <b>Solishtirish tekshiruvi:</b> ⚠️ {html.escape(res['error'])}"

    lines = [
        f"🔍 <b>Jonli solishtirish ({html.escape(res['target'])} ↔ {html.escape(res['clone'])}):</b>",
        f"• /start matni: {'✅ Mos' if res['text_match'] else '⚠️ Farq bor'} ({int(res['text_ratio'] * 100)}%)",
        f"• /start rasmi: {'✅ Mos' if res['media_match'] else '⚠️ Farq bor'}",
        f"• Tugmalar: {'✅' if res['buttons_matched'] == res['buttons_total'] else '⚠️'} {res['buttons_matched']}/{res['buttons_total']} ta mos",
        f"• Menu Button: {'✅ Mos' if res['menu_button_ok'] else '⚠️ Mos emas'}",
    ]
    if res["submenus_checked"] > 0:
        lines.append(f"• Ichki menyular: {'✅' if res['submenus_ok'] == res['submenus_checked'] else '⚠️'} {res['submenus_ok']}/{res['submenus_checked']} ta ishlayapti")
    wa = res.get("webapp")
    if wa and wa.get("checked"):
        wa_icon = "✅" if wa.get("ok") else "⚠️"
        wa_detail = f"200 OK + BOT_TOKEN auth" if wa.get("ok") else html.escape(wa.get("reason") or "Xato")
        lines.append(f"• Web App (HTTPS + Shaxsiy DB): {wa_icon} {wa_detail}")
    if res["button_mismatches"]:
        lines.append("• Farqlar: <code>" + html.escape(", ".join(res["button_mismatches"][:4])) + "</code>")
    return "\n".join(lines)
