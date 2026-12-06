
import os
import re
import shutil
import asyncio
import tempfile
import threading
import logging

from flask import Flask
from telethon import TelegramClient, events, types

BOT_TOKEN = os.getenv("BOT_TOKEN")
API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH")

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)


@app.route("/")
def home():
    return "Username Remover Bot is running!"


def run_bot():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    client = TelegramClient(
        "username_remover",
        API_ID,
        API_HASH,
        loop=loop
    )

    @client.on(events.NewMessage(
        incoming=True,
        pattern=r"^/start$"
    ))
    async def start(event):
        await event.reply(
            "👋 Welcome to Username Remover Bot!\n\n"
            "📁 Forward your file here.\n"
            "I will remove @username from its filename.\n\n"
            "✅ Send one file at a time."
        )

    @client.on(events.NewMessage(incoming=True))
    async def remove_username(event):
        media = event.file

        if not media:
            return

        if not media.name:
            await event.reply("❌ File name not found.")
            return

        old_name = os.path.basename(media.name)

        new_name = re.sub(
            r"@[A-Za-z0-9_]+", "", old_name
        )
        new_name = re.sub(r"\s+", " ", new_name)
        new_name = re.sub(r"[_-]{2,}", "_", new_name)
        new_name = new_name.strip(" ._-") or "file"

        folder = tempfile.mkdtemp()
        file_path = os.path.join(folder, new_name)

        try:
            await event.reply("⏳ Downloading file...")

            logging.info("Downloading: %s", old_name)

            await client.download_media(
                event.message,
                file=file_path
            )

            if not os.path.exists(file_path):
                raise Exception("Download failed")

            file_size = os.path.getsize(file_path)
            logging.info(
                "Download complete: %s bytes", file_size
            )

            await event.reply("⬆️ Uploading file...")

            uploaded_file = await client.upload_file(
                file_path,
                file_name=new_name,
                part_size_mb=512
            )

            await client.send_file(
                event.chat_id,
                uploaded_file,
                caption=f"✅ Filename cleaned:\n{new_name}",
                force_document=True,
                attributes=[
                    types.DocumentAttributeFilename(new_name)
                ],
                mime_type="application/octet-stream"
            )

            logging.info("File processed: %s", new_name)

        except Exception:
            logging.exception("File processing failed")
            await event.reply(
                "❌ File processing failed. Please try again."
            )

        finally:
            shutil.rmtree(folder, ignore_errors=True)

    client.start(bot_token=BOT_TOKEN)

    logging.info("Username Remover Bot started")
    client.run_until_disconnected()


if not BOT_TOKEN or not API_ID or not API_HASH:
    raise RuntimeError(
        "BOT_TOKEN, API_ID and API_HASH are required"
    )


threading.Thread(
    target=run_bot,
    daemon=True
).start()
