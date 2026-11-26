# BotCloner — Avtomatik Bot va Sayt Klonlovchi Telegram Bot

`/start` bosilgandan so'ng foydalanuvchidan `https://...` yoki `@username` havolasini so'raydigan, `1% → 100%` gacha to'liq tahlil qiladigan, so'ngra `@BotFather` tokenini olib klon botni ishga tushiradigan va **tokensiz/maxfiy ma'lumotlarsiz** manba kodini ZIP qilib beradigan bot.

## 📁 Tuzilishi
- `bot.py` — Asosiy Telegram bot (`aiogram 3`), `1%..100%` jonli progress, token kiritish, ishga tushirish va `📦 Kodni olish`
- `scanner.py` — Telethon va aiohttp orqali `@bot` va `https://` saytlarni skanerlash
- `generator.py` — Skaner natijasidan tayyor mustaqil `aiogram 3` (+ kerak bo'lsa `FastAPI`) loyiha yaratish
- `exporter.py` — Xavfsiz ZIP eksport (`.env`, `.db`, `.session`, tokenlar va API hash'larni avtomatik tozalaydi)
- `runner.py` — Tokenni Telegram `getMe` orqali tekshirish va PM2/fon jarayonida ishga tushirish
- `database.py` — `cloner.db` (`aiosqlite`, raw tokenlarni bazada saqlamaydi)

## 🚀 Ishga tushirish
1. `/root/BotCloner/.env` fayliga `BOT_TOKEN` ni yozing.
2. `pm2 start /root/BotCloner/ecosystem.config.js && pm2 save` yoki `./start.sh`.
