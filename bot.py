
import os
import re
import time
import hashlib
import logging
import threading
import requests
import telebot

from flask import Flask, request
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, Update

# ---------------- SETTINGS ----------------

BOT_TOKEN = os.environ["BOT_TOKEN"]
BOT_USERNAME = os.getenv("BOT_USERNAME", "Search_48hours_bot")

SUPABASE_URL = os.environ["SUPABASE_URL"].rstrip("/")
SUPABASE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]

if SUPABASE_URL.endswith("/rest/v1"):
    SUPABASE_URL = SUPABASE_URL[:-8]

SUPABASE_TABLE = SUPABASE_URL + "/rest/v1/movies"

CHANNEL_IDS = os.getenv("CHANNEL_IDS", os.getenv("CHANNEL_ID", ""))
ALLOWED_CHANNELS = {
    x.strip() for x in CHANNEL_IDS.split(",") if x.strip()
}

PRIVATE_CHANNEL_LINKS = [
    "https://t.me/+95rFGvWeWeUxYzU9",
    "https://t.me/+d07mN9MUE_04OGQ1",
    "https://t.me/+Ed-2z4Hs8thmMDll"
]

DELETE_AFTER_SECONDS = 600

logging.basicConfig(level=logging.INFO)

bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)

SUPABASE_HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json"
}

# ---------------- AUTO DELETE ----------------

def delete_group_message_later(chat_id, message_id):
    def delete_message():
        try:
            bot.delete_message(chat_id, message_id)
            logging.info("Group message auto-deleted")
        except Exception as e:
            logging.error(f"Auto delete failed: {e}")

    timer = threading.Timer(DELETE_AFTER_SECONDS, delete_message)
    timer.daemon = True
    timer.start()


def send_group_message(chat_id, text, **kwargs):
    sent = bot.send_message(chat_id, text, **kwargs)

    if sent.chat.type in ("group", "supergroup"):
        delete_group_message_later(sent.chat.id, sent.message_id)

    return sent


# Use this helper if a movie file ever needs to be sent into a group.
# Private-chat movie files are deliberately NOT auto-deleted.
def send_group_file(chat_id, file_id, file_type, reply_markup=None):
    if file_type == "video":
        sent = bot.send_video(chat_id, file_id, reply_markup=reply_markup)
    elif file_type == "audio":
        sent = bot.send_audio(chat_id, file_id, reply_markup=reply_markup)
    elif file_type == "animation":
        sent = bot.send_animation(chat_id, file_id, reply_markup=reply_markup)
    elif file_type == "photo":
        sent = bot.send_photo(chat_id, file_id, reply_markup=reply_markup)
    else:
        sent = bot.send_document(chat_id, file_id, reply_markup=reply_markup)

    if sent.chat.type in ("group", "supergroup"):
        delete_group_message_later(sent.chat.id, sent.message_id)

    return sent


# ---------------- SUPABASE ----------------

def save_movie(title, file_id, file_type):
    try:
        movie_key = hashlib.sha256(
            f"{title}-{file_id}".encode()
        ).hexdigest()[:16]

        data = {
            "movie_key": movie_key,
            "title": title,
            "file_id": file_id,
            "file_type": file_type
        }

        response = requests.post(
            SUPABASE_TABLE,
            headers={
                **SUPABASE_HEADERS,
                "Prefer": "return=representation"
            },
            json=data,
            timeout=20
        )

        if response.status_code not in (200, 201):
            logging.error(f"Supabase save error: {response.text}")
            return None

        logging.info(f"Movie saved: {title}")
        return movie_key

    except Exception as e:
        logging.error(f"Save movie error: {e}")
        return None


def search_movies(query):
    try:
        response = requests.get(
            SUPABASE_TABLE,
            headers=SUPABASE_HEADERS,
            params={
                "select": "movie_key,title",
                "title": f"ilike.*{query}*",
                "limit": "100"
            },
            timeout=20
        )

        if response.status_code != 200:
            logging.error(f"Search error: {response.text}")
            return []

        return response.json()

    except Exception as e:
        logging.error(f"Search movies error: {e}")
        return []


def get_movie(movie_key):
    try:
        response = requests.get(
            SUPABASE_TABLE,
            headers=SUPABASE_HEADERS,
            params={
                "select": "*",
                "movie_key": f"eq.{movie_key}",
                "limit": "1"
            },
            timeout=20
        )

        if response.status_code != 200:
            logging.error(f"Get movie error: {response.text}")
            return None

        rows = response.json()
        return rows[0] if rows else None

    except Exception as e:
        logging.error(f"Get movie error: {e}")
        return None


# ---------------- CHANNEL FILE INDEXING ----------------

@bot.channel_post_handler(
    content_types=["video", "document", "audio", "animation", "photo"]
)
def receive_channel_movie(message):
    if ALLOWED_CHANNELS and str(message.chat.id) not in ALLOWED_CHANNELS:
        return

    file_id = None
    file_type = message.content_type

    if file_type == "photo":
        file_id = message.photo[-1].file_id
    else:
        media = getattr(message, file_type, None)
        if media:
            file_id = media.file_id

    if not file_id:
        return

    title = (message.caption or "").strip()

    if not title:
        if file_type == "document":
            title = message.document.file_name or "Movie"
        else:
            title = f"Movie {message.message_id}"

    save_movie(title, file_id, file_type)


# ---------------- GROUP SEARCH BUTTONS ----------------

def make_movie_keyboard(movies):
    keyboard = InlineKeyboardMarkup(row_width=1)

    for movie in movies:
        movie_key = movie["movie_key"]
        title = movie["title"][:60]

        link = (
            f"https://t.me/{BOT_USERNAME}"
            f"?start=m_{movie_key}"
        )

        keyboard.add(
            InlineKeyboardButton(title, url=link)
        )

    return keyboard


@bot.message_handler(
    func=lambda message:
        message.chat.type in ("group", "supergroup")
        and bool(message.text)
        and not message.text.startswith("/")
)
def group_movie_search(message):
    query = message.text.strip()

    if len(query) < 2:
        return

    movies = search_movies(query)

    if not movies:
        send_group_message(
            message.chat.id,
            "Movie ಸಿಗಲಿಲ್ಲ. 😔"
        )
        return

    keyboard = make_movie_keyboard(movies)

    send_group_message(
        message.chat.id,
        "🎬 Movie Search Results:",
        reply_markup=keyboard
    )


# ---------------- PRIVATE MOVIE DELIVERY ----------------

def make_channel_keyboard():
    keyboard = InlineKeyboardMarkup(row_width=1)

    keyboard.add(
        InlineKeyboardButton("Channel 1", url=PRIVATE_CHANNEL_LINKS[0]),
        InlineKeyboardButton("Channel 2", url=PRIVATE_CHANNEL_LINKS[1]),
        InlineKeyboardButton("Channel 3", url=PRIVATE_CHANNEL_LINKS[2])
    )

    return keyboard


def send_movie(chat_id, movie_key):
    movie = get_movie(movie_key)

    if not movie:
        bot.send_message(chat_id, "Movie ಸಿಗಲಿಲ್ಲ. 😔")
        return

    file_id = movie["file_id"]
    file_type = movie["file_type"]
    keyboard = make_channel_keyboard()

    try:
        if file_type == "video":
            bot.send_video(
                chat_id, file_id, reply_markup=keyboard
            )

        elif file_type == "audio":
            bot.send_audio(
                chat_id, file_id, reply_markup=keyboard
            )

        elif file_type == "animation":
            bot.send_animation(
                chat_id, file_id, reply_markup=keyboard
            )

        elif file_type == "photo":
            bot.send_photo(
                chat_id, file_id, reply_markup=keyboard
            )

        else:
            bot.send_document(
                chat_id, file_id, reply_markup=keyboard
            )

    except Exception as e:
        logging.error(f"Send movie error: {e}")
        bot.send_message(chat_id, "Movie ಕಳುಹಿಸಲು ಆಗಲಿಲ್ಲ. 😔")


# ---------------- START COMMAND ----------------

@bot.message_handler(commands=["start"])
def start_command(message):
    parts = message.text.split(maxsplit=1)

    if len(parts) > 1 and parts[1].startswith("m_"):
        movie_key = parts[1][2:]
        send_movie(message.chat.id, movie_key)
        return

    bot.send_message(
        message.chat.id,
        "Welcome! 🎬\n"
        "ಗ್ರೂಪ್‌ನಲ್ಲಿ Movie Name ಹುಡುಕಿ.\n"
        "Result Button ಒತ್ತಿ ಇಲ್ಲಿ Movie ಪಡೆಯಿರಿ."
    )


# ---------------- WEBHOOK ----------------

WEBHOOK_SECRET = os.getenv(
    "WEBHOOK_SECRET",
    hashlib.sha256(BOT_TOKEN.encode()).hexdigest()
)

@app.route("/", methods=["GET"])
def home():
    return "Movie Bot is running!"


@app.route("/webhook", methods=["POST"])
def telegram_webhook():
    secret = request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token", ""
    )

    if secret != WEBHOOK_SECRET:
        return "Unauthorized", 403

    try:
        json_data = request.get_json(force=True)
        update = Update.de_json(json_data)
        bot.process_new_updates([update])
        return "OK", 200

    except Exception as e:
        logging.error(f"Webhook error: {e}")
        return "Error", 500


# ---------------- REGISTER WEBHOOK ----------------

RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")

if RENDER_URL:
    webhook_url = RENDER_URL + "/webhook"

    try:
        bot.remove_webhook()
        time.sleep(1)

        bot.set_webhook(
            url=webhook_url,
            secret_token=WEBHOOK_SECRET,
            allowed_updates=["message", "channel_post"]
        )

        logging.info("Telegram webhook registered")

    except Exception as e:
        logging.error(f"Webhook registration error: {e}")
