#!/usr/bin/env python3
"""One-time interactive Telegram authorization for Jarvis (read-only).
Get api_id and api_hash at https://my.telegram.org -> API development tools.
"""
import asyncio
import json
import os
from pathlib import Path
from telethon import TelegramClient

BASE_DIR = Path(__file__).resolve().parent
SESSION = str(BASE_DIR / "tg_jarvis")
CREDS = BASE_DIR / "tg_creds.json"


async def main():
    os.umask(0o077)
    if CREDS.exists():
        creds = json.loads(CREDS.read_text(encoding="utf-8"))
        api_id, api_hash = int(creds["api_id"]), creds["api_hash"]
        print("Использую сохранённые api_id/api_hash из tg_creds.json")
    else:
        print("Получи api_id и api_hash на https://my.telegram.org (API development tools)")
        api_id = int(input("api_id: ").strip())
        api_hash = input("api_hash: ").strip()
        CREDS.write_text(json.dumps({"api_id": api_id, "api_hash": api_hash}), encoding="utf-8")
        os.chmod(CREDS, 0o600)

    client = TelegramClient(SESSION, api_id, api_hash)
    await client.start()
    me = await client.get_me()
    print(f"Готово! Авторизован как {me.first_name} (@{me.username}). Джарвис теперь умеет читать непрочитанные в Telegram!")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
