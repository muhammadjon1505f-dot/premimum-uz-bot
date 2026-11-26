#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
if [ -f .env ]; then
  set -a
  source .env
  set +a
fi
if [ -z "$BOT_TOKEN" ] || [ "$BOT_TOKEN" = "YOUR_BOT_TOKEN_HERE" ]; then
  echo "[XATO] BOT_TOKEN o'rnatilmagan! .env fayliga @BotFather tokenini yozing."
  exit 1
fi
python3 bot.py
