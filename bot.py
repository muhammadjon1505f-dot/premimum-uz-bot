#!/usr/bin/env python3
"""BotCloner — Interactive Telegram Bot that clones @username / https:// links 1%..100%,
launches with user's token, and exports sanitized source code without leaking secrets."""

import asyncio
import html
import logging
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import config
import database as db
import exporter
import generator
import runner
import scanner
import verifier

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("botcloner.bot")

dp = Dispatcher(storage=MemoryStorage())


class CloneFlow(StatesGroup):
    waiting_link = State()
    waiting_token = State()


def _progress_bar(pct: int) -> str:
    filled = max(0, min(10, pct // 10))
    return "█" * filled + "░" * (10 - filled)


def _home_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Yangi bot klonlash", callback_data="cloner:new")],
            [InlineKeyboardButton(text="📂 Mening botlarim", callback_data="cloner:list")],
        ]
    )


def _clone_actions_kb(clone: Dict) -> InlineKeyboardMarkup:
    cid = clone["id"]
    rows = []
    if clone.get("has_token") and clone.get("bot_username"):
        rows.append(
            [InlineKeyboardButton(text=f"🤖 @{clone['bot_username']}", url=f"https://t.me/{clone['bot_username']}")]
        )
        if clone.get("status") == "running":
            rows.append([InlineKeyboardButton(text="🛑 To'xtatish", callback_data=f"cloner:stop:{cid}")])
        else:
            rows.append([InlineKeyboardButton(text="▶️ Ishga tushirish", callback_data=f"cloner:start:{cid}")])
    else:
        rows.append([InlineKeyboardButton(text="🔑 Token berib ishga tushirish", callback_data=f"cloner:asktok:{cid}")])

    rows.append([InlineKeyboardButton(text="📦 Kodni olish (Tokensiz ZIP)", callback_data=f"cloner:code:{cid}")])
    rows.append([InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="cloner:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await db.upsert_user(
        message.from_user.id, message.from_user.first_name or "", message.from_user.username or ""
    )
    await state.set_state(CloneFlow.waiting_link)
    await message.answer(
        "🤖 <b>Bot Klonlovchi va Yaratuvchi</b>\n\n"
        "Menga klon qilinadigan bot yoki sayt havolasini yuboring:\n"
        "• <code>@username</code> (masalan: <code>@MOONum_TGBot</code>)\n"
        "• <code>https://t.me/...</code> yoki <code>https://...</code>\n\n"
        "Men uni <b>1% dan 100% gacha</b> to'liq tahlil qilib, tayyor kodini yozib beraman!",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="📂 Mening botlarim", callback_data="cloner:list")]]
        ),
    )


@dp.callback_query(F.data == "cloner:home")
async def cb_home(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(CloneFlow.waiting_link)
    await call.message.edit_text(
        "🤖 <b>Bot Klonlovchi</b>\n\nKlon qilish uchun <code>@username</code> yoki <code>https://...</code> havola yuboring:",
        reply_markup=_home_kb(),
    )
    await call.answer()


@dp.callback_query(F.data == "cloner:new")
async def cb_new(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(CloneFlow.waiting_link)
    await call.message.answer(
        "🔗 Klon qilinadigan bot <code>@username</code> yoki <code>https://...</code> havolasini yuboring:"
    )
    await call.answer()


@dp.callback_query(F.data == "cloner:list")
async def cb_list(call: CallbackQuery) -> None:
    clones = await db.get_user_clones(call.from_user.id)
    if not clones:
        await call.answer("Sizda hali klonlangan botlar yo'q.", show_alert=True)
        return
    rows = []
    for c in clones:
        st = "🟢" if c["status"] == "running" else "⚪"
        uname = f"@{c['bot_username']}" if c.get("bot_username") else c["target_input"]
        rows.append([InlineKeyboardButton(text=f"{st} #{c['id']} · {uname}", callback_data=f"cloner:view:{c['id']}")])
    rows.append([InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="cloner:home")])
    await call.message.edit_text("📂 <b>Mening klonlangan botlarim:</b>", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await call.answer()


def _clone_summary_text(c: Dict) -> str:
    st_badge = "🟢 running" if c.get("status") == "running" else f"⚪ {c.get('status', 'stopped')}"
    return (
        f"🤖 <b>Loyiha #{c['id']}</b>\n"
        f"🎯 Manba: <code>{html.escape(c['target_input'])}</code>\n"
        f"📊 Holat: <b>{st_badge}</b>\n"
        f"📋 Menyular: <b>{c['menus_count']} ta</b>"
    )


async def _stop_conflicting_clones(bot_username: str, exclude_id: int) -> None:
    """Stop any other running clone using the same bot username to avoid TelegramConflictError."""
    if not bot_username:
        return
    for old in await db.find_running_clones_by_username(bot_username, exclude_id=exclude_id):
        await runner.stop_project(old["project_dir"], old["pm2_name"])
        await db.update_clone(old["id"], status="stopped")


@dp.callback_query(F.data.startswith("cloner:view:"))
async def cb_view(call: CallbackQuery) -> None:
    cid = int(call.data.split(":")[2])
    c = await db.get_clone(cid, owner_id=call.from_user.id)
    if not c:
        await call.answer("Topilmadi.", show_alert=True)
        return
    if c.get("status") == "running" and not await runner.is_project_running(c["pm2_name"]):
        await db.update_clone(cid, status="stopped")
        c = await db.get_clone(cid, owner_id=call.from_user.id) or c
    await call.message.edit_text(_clone_summary_text(c), reply_markup=_clone_actions_kb(c))
    await call.answer()


@dp.message(CloneFlow.waiting_link)
async def handle_target_link(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    kind, normalized = scanner.parse_target_input(raw)
    if not kind:
        await message.answer(
            "❌ Noto'g'ri havola! Iltimos <code>@username</code> (masalan <code>@ProYordamchi_bot</code>) "
            "yoki <code>https://...</code> yuboring."
        )
        return

    status_msg = await message.answer(
        f"🔍 <b>Tahlil boshlandi:</b> <code>{html.escape(raw)}</code>\n\n"
        f"[{_progress_bar(1)}] <b>1%</b>\n"
        "⏳ Tayyorlanmoqda..."
    )

    last_update = {"pct": 0, "ts": 0.0}

    async def on_progress(pct: int, stage: str) -> None:
        now = time.time()
        if pct < 100 and pct == last_update["pct"]:
            return
        if pct < 100 and (now - last_update["ts"]) < 0.7 and pct not in (1, 2):
            return
        last_update["pct"] = pct
        last_update["ts"] = now
        try:
            await status_msg.edit_text(
                f"🔍 <b>Tahlil qilinmoqda:</b> <code>{html.escape(raw)}</code>\n\n"
                f"[{_progress_bar(pct)}] <b>{pct}%</b>\n"
                f"⚙️ {html.escape(stage)}"
            )
        except TelegramBadRequest:
            pass

    slug = generator.make_slug(normalized, suffix=int(time.time()) % 100000)
    project_dir = config.CLONES_DIR / slug
    assets_dir = project_dir / "assets"

    try:
        blueprint = await scanner.scan_target(raw, assets_dir, on_progress)
        web_port = await db.next_web_port() if (assets_dir / "index.html").exists() else 0
        await on_progress(97, "Loyiha kodi yozilmoqda...")
        generator.generate_project(blueprint, project_dir, slug=slug, web_port=web_port)
        menus_count = len(blueprint.get("menus", {}))
        clone_id = await db.create_clone_record(
            owner_id=message.from_user.id,
            target_input=raw,
            target_type=blueprint.get("target_type", kind),
            slug=slug,
            project_dir=str(project_dir),
            web_port=web_port,
            menus_count=menus_count,
        )
        await on_progress(100, "Tayyor!")
    except Exception as e:
        logger.exception("Scan/generate failed for %s", raw)
        await status_msg.edit_text(f"❌ Klonlashda xatolik yuz berdi: <code>{html.escape(str(e))}</code>")
        return

    await state.set_state(CloneFlow.waiting_token)
    await state.update_data(clone_id=clone_id)
    clone = await db.get_clone(clone_id)

    webapp_line = "🌐 Web App: <b>✅ Ulangan</b>\n" if blueprint.get("has_webapp") else ""
    await status_msg.edit_text(
        f"✅ <b>100% Tayyor!</b>\n\n"
        f"🎯 Manba: <code>{html.escape(raw)}</code>\n"
        f"📋 Aniqlangan menyular: <b>{menus_count} ta</b>\n"
        f"{webapp_line}\n"
        f"🔑 <b>Endi ishga tushirish uchun @BotFather dan olingan BOT TOKEN ni yuboring:</b>\n"
        f"<i>(Yoki hoziroq «Kodni olish» tugmasi orqali tokensiz toza ZIP kodni yuklab oling.)</i>",
        reply_markup=_clone_actions_kb(clone),
    )


@dp.callback_query(F.data.startswith("cloner:asktok:"))
async def cb_ask_token(call: CallbackQuery, state: FSMContext) -> None:
    cid = int(call.data.split(":")[2])
    c = await db.get_clone(cid, owner_id=call.from_user.id)
    if not c:
        await call.answer("Topilmadi.", show_alert=True)
        return
    await state.set_state(CloneFlow.waiting_token)
    await state.update_data(clone_id=cid)
    await call.message.answer(
        f"🔑 Loyiha <b>#{cid}</b> uchun @BotFather dan olingan <b>BOT_TOKEN</b> ni yuboring:"
    )
    await call.answer()


@dp.message(CloneFlow.waiting_token)
async def handle_bot_token(message: Message, state: FSMContext) -> None:
    raw_tok = (message.text or "").strip()
    # Immediately try deleting user's token message from chat history for security
    try:
        await message.delete()
    except Exception:
        pass

    data = await state.get_data()
    cid = data.get("clone_id")
    clone = await db.get_clone(cid, owner_id=message.from_user.id) if cid else None
    if not clone:
        await state.set_state(CloneFlow.waiting_link)
        await message.answer("❌ Loyiha topilmadi. Qaytadan havola yuboring.")
        return

    wait_msg = await message.answer("🔐 Token tekshirilmoqda va bot ishga tushirilmoqda...")

    cloner_bot_id = config.BOT_TOKEN.split(":", 1)[0].strip()
    if raw_tok.split(":", 1)[0].strip() == cloner_bot_id:
        await wait_msg.edit_text(
            "❌ <b>Siz kloner botning o'z tokenini yubordingiz!</b>\n\n"
            "Iltimos @BotFather dan <b>yangi alohida bot</b> yaratib, o'sha botning tokenini yuboring:"
        )
        return

    ok, bot_info, err = await runner.validate_bot_token(raw_tok)
    if not ok or not bot_info:
        await wait_msg.edit_text(
            f"❌ <b>Token yaroqsiz:</b> {html.escape(err)}\n\nIltimos to'g'ri token yuboring:"
        )
        return

    bot_uname = bot_info.get("username", "")
    await _stop_conflicting_clones(bot_uname, exclude_id=cid)
    runner.write_project_env(
        project_dir=clone["project_dir"],
        bot_token=raw_tok,
        bot_username=bot_uname,
        admin_id=message.from_user.id,
        web_port=clone.get("web_port", 0),
    )
    started, start_msg = await runner.start_project(clone["project_dir"], clone["pm2_name"])
    await db.update_clone(
        cid,
        bot_username=bot_uname,
        has_token=1,
        status="running" if started else "stopped",
    )
    await state.set_state(CloneFlow.waiting_link)
    updated = await db.get_clone(cid)

    if started:
        await wait_msg.edit_text(
            f"🚀 <b>Bot ishga tushirildi!</b>\n\n"
            f"🤖 Bot: @{html.escape(bot_uname)}\n"
            f"⚙️ Holat: 🟢 {html.escape(start_msg)}\n"
            f"🔍 <i>Asl bot ({html.escape(clone['target_input'])}) bilan barcha tugma va joylari solishtirilmoqda...</i>",
            reply_markup=_clone_actions_kb(updated),
        )
        parity = await verifier.verify_clone_parity(clone["target_input"], bot_uname, clone["project_dir"])
        parity_txt = verifier.format_parity_report(parity)
        await wait_msg.edit_text(
            f"🚀 <b>Bot muvaffaqiyatli ishga tushirildi!</b>\n\n"
            f"🤖 Bot: @{html.escape(bot_uname)}\n"
            f"⚙️ Holat: 🟢 {html.escape(start_msg)}\n\n"
            f"{parity_txt}\n\n"
            f"🔒 <i>Xavfsizlik: «Kodni olish» tugmasi bosilganda token va shaxsiy ma'lumotlar ZIP ichiga qo'shilmaydi.</i>",
            reply_markup=_clone_actions_kb(updated),
        )
    else:
        await wait_msg.edit_text(
            f"⚠️ Token saqlandi, lekin ishga tushirishda muammo bo'ldi: {html.escape(start_msg)}",
            reply_markup=_clone_actions_kb(updated),
        )


@dp.callback_query(F.data.startswith("cloner:start:"))
async def cb_start_clone(call: CallbackQuery) -> None:
    cid = int(call.data.split(":")[2])
    c = await db.get_clone(cid, owner_id=call.from_user.id)
    if not c or not c.get("has_token"):
        await call.answer("Avval token kiriting!", show_alert=True)
        return
    await call.answer("⏳ Bot ishga tushirilmoqda...")
    await _stop_conflicting_clones(c.get("bot_username", ""), exclude_id=cid)
    ok, msg = await runner.start_project(c["project_dir"], c["pm2_name"])
    await db.update_clone(cid, status="running" if ok else "stopped")
    c2 = await db.get_clone(cid)
    note = f"\n\n{'🟢' if ok else '⚠️'} {html.escape(msg)}"
    if ok and c2.get("bot_username"):
        parity = await verifier.verify_clone_parity(c2["target_input"], c2["bot_username"], c2["project_dir"])
        note += "\n\n" + verifier.format_parity_report(parity)
    try:
        await call.message.edit_text(_clone_summary_text(c2) + note, reply_markup=_clone_actions_kb(c2))
    except TelegramBadRequest:
        await call.message.answer(_clone_summary_text(c2) + note, reply_markup=_clone_actions_kb(c2))


@dp.callback_query(F.data.startswith("cloner:stop:"))
async def cb_stop_clone(call: CallbackQuery) -> None:
    cid = int(call.data.split(":")[2])
    c = await db.get_clone(cid, owner_id=call.from_user.id)
    if not c:
        return
    await call.answer("🛑 To'xtatilmoqda...")
    await runner.stop_project(c["project_dir"], c["pm2_name"])
    await db.update_clone(cid, status="stopped")
    c2 = await db.get_clone(cid)
    try:
        await call.message.edit_text(_clone_summary_text(c2) + "\n\n🛑 Bot to'xtatildi.", reply_markup=_clone_actions_kb(c2))
    except TelegramBadRequest:
        pass


@dp.callback_query(F.data.startswith("cloner:code:"))
async def cb_get_code(call: CallbackQuery) -> None:
    cid = int(call.data.split(":")[2])
    c = await db.get_clone(cid, owner_id=call.from_user.id)
    if not c:
        await call.answer("Loyiha topilmadi.", show_alert=True)
        return
    await call.answer("📦 Toza ZIP arxiv tayyorlanmoqda...")

    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
        zip_path = Path(tmp.name)

    try:
        exporter.build_sanitized_zip(c["project_dir"], zip_path)
        await call.message.answer_document(
            FSInputFile(zip_path, filename=f"{c['slug']}_source.zip"),
            caption=(
                f"📦 <b>{html.escape(c['slug'])}</b> manba kodi\n\n"
                f"🔒 <i>Bot token, .env, ma'lumotlar bazasi va maxfiy kalitlar olib tashlangan (.env.example qo'shilgan).</i>"
            ),
        )
    finally:
        if zip_path.exists():
            zip_path.unlink(missing_ok=True)


async def _keep_alive_pinger() -> None:
    """Render.com bepul servisini 24/7 uyg'oq saqlash uchun self-ping."""
    import aiohttp
    render_url = os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("KEEP_ALIVE_URL")
    if not render_url:
        return
    ping_url = f"{render_url.rstrip('/')}/healthz"
    logger.info("Render Keep-Alive pinger ishga tushdi: %s", ping_url)
    async with aiohttp.ClientSession() as session:
        while True:
            await asyncio.sleep(480)  # har 8 daqiqada
            try:
                async with session.get(ping_url, timeout=10) as resp:
                    logger.debug("Render ping javobi: %s", resp.status)
            except Exception as e:
                logger.debug("Render ping xatosi: %s", e)


async def main() -> None:
    if not config.BOT_TOKEN or config.BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        logger.error("BOT_TOKEN .env faylida o'rnatilmagan!")
        sys.exit(1)
    await db.init_db()

    # Render va 24/7 Hosting uchun Health-Check Serveri
    try:
        from web_server import start_health_server_in_background
        port = int(os.environ.get("PORT", 8815))
        start_health_server_in_background(port=port)
        logger.info("Render HTTP Health-Check server port %d da ishga tushdi", port)
    except Exception as e:
        logger.warning("Web server ishga tushmadi: %s", e)

    bot = Bot(token=config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await bot.set_my_commands(
        [BotCommand(command="start", description="🤖 Botni ishga tushirish")]
    )
    asyncio.create_task(_keep_alive_pinger())
    logger.info("BotCloner ishga tushdi!")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
