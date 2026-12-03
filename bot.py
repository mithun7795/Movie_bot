
import os
import re
import secrets
import hashlib
import logging
import threading
import requests
import html
import telebot

from flask import Flask, request
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

# ---------------- SETTINGS ----------------

BOT_TOKEN = os.getenv("BOT_TOKEN")
BOT_USERNAME = os.getenv("BOT_USERNAME", "Search_48hours_bot").lstrip("@")

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")

raw_channels = (
    os.getenv("CHANNEL_IDS", "") + "," +
    os.getenv("CHANNEL_ID", "")
)

CHANNEL_IDS = {
    item.strip()
    for item in re.split(r"[,;\s]+", raw_channels)
    if item.strip()
}

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing")

if not SUPABASE_URL or not SUPABASE_KEY:
    raise RuntimeError("Supabase URL or Secret Key is missing")

if SUPABASE_URL.endswith("/rest/v1"):
    SUPABASE_URL = SUPABASE_URL[:-8]

bot = telebot.TeleBot(BOT_TOKEN, threaded=False)
app = Flask(__name__)

logging.basicConfig(level=logging.INFO)

# ---------------- AUTO DELETE ----------------

DELETE_AFTER_SECONDS = 300

AUTO_DELETE_TIMERS = set()
AUTO_DELETE_LOCK = threading.Lock()


def delete_message_later(chat_id, message_id, notify_chat_id=None):
    timer = None

    def delete_message():
        try:
            bot.delete_message(chat_id, message_id)

            logging.info(
                "AUTO DELETE SUCCESS: chat=%s message=%s",
                chat_id,
                message_id
            )

            if notify_chat_id:
                bot.send_message(
                    notify_chat_id,
                    "⏳ ಈ ಫೈಲ್ 5 ನಿಮಿಷ ಮುಗಿದ ಕಾರಣ ಡಿಲೀಟ್ ಆಗಿದೆ.\n\n"
                    "ಮತ್ತೆ ಬೇಕಾದರೆ Groupನಲ್ಲಿ Movie ಹೆಸರು ಹುಡುಕಿ.\n\n"
                    "⏳ This file has been automatically deleted "
                    "after 5 minutes."
                )

        except Exception as error:
            logging.warning(
                "AUTO DELETE FAILED: chat=%s message=%s error=%s",
                chat_id,
                message_id,
                error
            )

        finally:
            with AUTO_DELETE_LOCK:
                AUTO_DELETE_TIMERS.discard(timer)

    timer = threading.Timer(
        DELETE_AFTER_SECONDS,
        delete_message
    )
    timer.daemon = True

    with AUTO_DELETE_LOCK:
        AUTO_DELETE_TIMERS.add(timer)

    timer.start()


def send_auto_delete_message(chat_id, text, **kwargs):
    sent = bot.send_message(chat_id, text, **kwargs)

    delete_message_later(
        sent.chat.id,
        sent.message_id
    )

    return sent


def send_group_message(chat_id, text, **kwargs):
    return send_auto_delete_message(
        chat_id,
        text,
        **kwargs
    )


# ---------------- GROUP USER MENTION ----------------

def get_user_mention(message):
    user = message.from_user

    if user:
        name = user.first_name or "ಸ್ನೇಹಿತ"

        if user.last_name:
            name += " " + user.last_name

        safe_name = html.escape(name)

        return (
            f'<a href="tg://user?id={user.id}">'
            f'{safe_name}</a>'
        )

    return "ಸ್ನೇಹಿತ"


def send_group_reply(message, text, **kwargs):
    mention = get_user_mention(message)
    full_text = f"{mention}, {text}"

    return send_group_message(
        message.chat.id,
        full_text,
        reply_to_message_id=message.message_id,
        parse_mode="HTML",
        **kwargs
    )


# ---------------- MOVIE NAME / LANGUAGE / YEAR / SIZE ----------------

def normalize_movie_text(text):
    text = str(text or "").casefold()

    # Hyphen, underscore and spaces are treated equally
    text = re.sub(r"[_\-\W]+", " ", text, flags=re.UNICODE)

    return " ".join(text.split())


def clean_movie_name(title):
    title = str(title or "").strip()

    # Remove existing metadata suffix
    title = title.split(" | ", 1)[0].strip()

    # Remove file extension
    title = re.sub(
        r"\.(mkv|mp4|avi|mov|m4v|mpeg|mpg|webm)$",
        "",
        title,
        flags=re.IGNORECASE
    )

    # Remove uploader prefix such as @newrockers1_
    title = re.sub(
        r"^@[\w.]+[_\-\s]+",
        "",
        title,
        flags=re.UNICODE
    )

    # Remove leading separators
    title = re.sub(r"^[\W_]+", "", title, flags=re.UNICODE)

    # Remove year and everything after it
    title = re.sub(
        r"\b(19\d{2}|20\d{2})\b.*$",
        "",
        title,
        flags=re.IGNORECASE
    )

    # Remove language / quality suffix if no year was found
    title = re.sub(
        r"\b(kannada|telugu|tamil|hindi|malayalam|marathi|english|"
        r"bengali|punjabi|gujarati|urdu|480p|720p|1080p|2160p|"
        r"4k|8k|hdrip|webrip|web-dl|bluray|brrip|dvdrip|"
        r"x264|x265|hevc|aac|h264|h265)\b.*$",
        "",
        title,
        flags=re.IGNORECASE
    )

    title = re.sub(r"[_-]+", " ", title)

    return " ".join(title.split()).strip()


def detect_movie_language(title):
    text = str(title or "").casefold()

    languages = [
        ("Kannada", r"\bkannada\b|ಕನ್ನಡ"),
        ("Telugu", r"\btelugu\b|తెలుగు|ತೆಲುಗು"),
        ("Tamil", r"\btamil\b|தமிழ்|தமிழு"),
        ("Hindi", r"\bhindi\b|हिंदी|हिन्दी"),
        ("Malayalam", r"\bmalayalam\b|മലയാളം"),
        ("Marathi", r"\bmarathi\b|मराठी"),
        ("English", r"\benglish\b|ಇಂಗ್ಲಿಷ್"),
        ("Bengali", r"\bbengali\b|বাংলা"),
        ("Punjabi", r"\bpunjabi\b|ਪੰਜਾਬੀ"),
        ("Gujarati", r"\bgujarati\b|ગુજરાતી"),
        ("Urdu", r"\burdu\b|اردو")
    ]

    for language, pattern in languages:
        if re.search(pattern, text, re.IGNORECASE):
            return language

    return "Unknown"


def detect_movie_year(title):
    match = re.search(
        r"\b(19\d{2}|20\d{2})\b",
        str(title or "")
    )

    return match.group(1) if match else "Year N/A"


def format_file_size(size):
    try:
        size = int(size)
    except (TypeError, ValueError):
        return "Size N/A"

    if size <= 0:
        return "Size N/A"

    if size >= 1024 ** 3:
        return f"{size / (1024 ** 3):.1f} GB"

    return f"{size / (1024 ** 2):.0f} MB"


def make_movie_button_title(title):
    parts = str(title or "Movie").rsplit(" | ", 3)

    if len(parts) == 4:
        movie_name, language, year, file_size = parts
    else:
        movie_name = str(title or "Movie")
        language = detect_movie_language(movie_name)
        year = detect_movie_year(movie_name)
        file_size = "Size N/A"

    movie_name = clean_movie_name(movie_name)

    suffix = f" | {language} | {year} | {file_size}"
    available_name_length = max(
        1,
        64 - len("🎬 ") - len(suffix)
    )

    return f"🎬 {movie_name[:available_name_length]}{suffix}"


# ---------------- SUPABASE ----------------

SUPABASE_TABLE = f"{SUPABASE_URL}/rest/v1/movies"

SUPABASE_HEADERS = {
    "apikey": SUPABASE_KEY,
    "Content-Type": "application/json"
}

if not SUPABASE_KEY.startswith("sb_secret_"):
    SUPABASE_HEADERS["Authorization"] = f"Bearer {SUPABASE_KEY}"


def save_movie(title, file_id, file_type):
    movie_key = secrets.token_hex(5)

    data = {
        "movie_key": movie_key,
        "title": title[:500],
        "file_id": file_id,
        "file_type": file_type
    }

    try:
        response = requests.post(
            SUPABASE_TABLE,
            headers=SUPABASE_HEADERS,
            json=data,
            timeout=20
        )

        response.raise_for_status()

        logging.info("Movie saved: %s", title)
        return True

    except Exception:
        logging.exception("Supabase save failed")
        return False


def search_movies(query):
    search_name = normalize_movie_text(query)

    if not search_name:
        logging.info("Search ignored: empty query")
        return []

    matched_movies = []
    page_size = 1000
    offset = 0

    try:
        while True:
            response = requests.get(
                SUPABASE_TABLE,
                headers={
                    **SUPABASE_HEADERS,
                    "Range-Unit": "items",
                    "Range": f"{offset}-{offset + page_size - 1}"
                },
                params={
                    "select": "movie_key,title,file_id,file_type",
                    "order": "created_at.desc",
                    "limit": page_size
                },
                timeout=20
            )

            response.raise_for_status()
            results = response.json()

            for movie in results:
                stored_title = str(movie.get("title", ""))

                original_name = stored_title.split(" | ", 1)[0].strip()

                # Extract only the actual movie name
                movie_name = clean_movie_name(original_name)

                normalized_title = normalize_movie_text(movie_name)

                # Full movie name must match exactly
                if normalized_title == search_name:
                    matched_movies.append(movie)

            if len(results) < page_size:
                break

            offset += page_size

        logging.info(
            "FULL NAME SEARCH: query=%s matches=%s",
            query,
            len(matched_movies)
        )

        return matched_movies

    except Exception:
        logging.exception("Movie search failed")
        return None


def get_movie(movie_key):
    try:
        response = requests.get(
            SUPABASE_TABLE,
            headers=SUPABASE_HEADERS,
            params={
                "select": "movie_key,title,file_id,file_type",
                "movie_key": f"eq.{movie_key}",
                "limit": 1
            },
            timeout=20
        )

        response.raise_for_status()
        results = response.json()

        return results[0] if results else None

    except Exception:
        logging.exception("Movie fetch failed")
        return None


# ---------------- CHANNEL FILES ----------------

@bot.channel_post_handler(
    content_types=["video", "document", "audio", "animation"]
)
def receive_channel_movie(message):
    channel_id = str(message.chat.id)

    if CHANNEL_IDS and channel_id not in CHANNEL_IDS:
        logging.warning(
            "Channel ignored: received=%s configured=%s",
            channel_id,
            CHANNEL_IDS
        )
        return

    file_id = None
    file_type = None
    file_name = None
    file_size = None

    if message.video:
        file_id = message.video.file_id
        file_type = "video"
        file_size = message.video.file_size
        file_name = getattr(message.video, "file_name", None)

    elif message.document:
        file_id = message.document.file_id
        file_type = "document"
        file_name = message.document.file_name
        file_size = message.document.file_size

    elif message.audio:
        file_id = message.audio.file_id
        file_type = "audio"
        file_name = message.audio.file_name
        file_size = message.audio.file_size

    elif message.animation:
        file_id = message.animation.file_id
        file_type = "animation"
        file_size = message.animation.file_size

    if not file_id:
        logging.warning("Channel post has no supported file")
        return

    # Keep the original uploaded filename
    original_title = file_name or message.caption or "Movie"

    language = detect_movie_language(original_title)
    year = detect_movie_year(original_title)
    size_text = format_file_size(file_size)

    # Store display information without changing original filename
    title = (
        f"{original_title} | {language} | "
        f"{year} | {size_text}"
    )

    if save_movie(title, file_id, file_type):
        logging.info("Channel movie indexed: %s", title)


# ---------------- MOVIE BUTTONS ----------------

HOW_TO_URL = "https://t.me/+d7zXcVyVpycyZGZl"


def make_movie_keyboard(movies):
    keyboard = InlineKeyboardMarkup()

    keyboard.add(
        InlineKeyboardButton(
            text="▶ How to download movies🤔",
            url=HOW_TO_URL,
            style="primary"
        )
    )

    for movie in movies:
        title = movie.get("title", "Movie")
        movie_key = movie.get("movie_key")

        if not movie_key:
            continue

        url = (
            f"https://t.me/{BOT_USERNAME}"
            f"?start=m_{movie_key}"
        )

        keyboard.add(
            InlineKeyboardButton(
                text=make_movie_button_title(title),
                url=url,
                style="success"
            )
        )

    return keyboard


# ---------------- GROUP SEARCH ----------------

@bot.message_handler(
    func=lambda message: (
        message.chat.type in ["group", "supergroup"]
        and bool(message.text)
        and not message.text.startswith("/")
    ),
    content_types=["text"]
)
def group_movie_search(message):
    query = message.text.strip()

    if len(normalize_movie_text(query).replace(" ", "")) < 3:
        return

    movies = search_movies(query)

    if movies is None:
        send_group_reply(
            message,
            "Search error. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ."
        )
        return

    if not movies:
        send_group_reply(
            message,
            "🎬 This movie is currently unavailable. I will update you if I find it. Please wait.\n\n"
            "🎬 ಈ ಮೂವಿ ಸದ್ಯಕ್ಕೆ ಲಭ್ಯವಿಲ್ಲ. ಸಿಕ್ಕಿದರೆ ಅಪ್‌ಡೇಟ್ ಮಾಡುತ್ತೇನೆ. ದಯವಿಟ್ಟು ಕಾಯಿರಿ."
        )
        return

    keyboard = make_movie_keyboard(movies)

    if not keyboard.keyboard:
        send_group_reply(
            message,
            "❌ Movie ಸಿಗಲಿಲ್ಲ."
        )
        return

    send_group_reply(
        message,
        f"🎬 {len(movies)} Movie result(s) ಸಿಕ್ಕಿವೆ.\n"
        "ನಿಮಗೆ ಬೇಕಾದ Movie ಬಟನ್ ಒತ್ತಿ.",
        reply_markup=keyboard,
        disable_web_page_preview=True
    )


# ---------------- PRIVATE CHAT MOVIE SEARCH ----------------

@bot.message_handler(
    func=lambda message: (
        message.chat.type == "private"
        and bool(message.text)
        and not message.text.startswith("/")
    ),
    content_types=["text"]
)
def private_movie_search(message):
    query = message.text.strip()

    if len(normalize_movie_text(query).replace(" ", "")) < 3:
        return

    movies = search_movies(query)

    if movies is None:
        send_auto_delete_message(
            message.chat.id,
            "Search error. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ."
        )
        return

    if not movies:
        send_auto_delete_message(
            message.chat.id,
            "🎬 This movie is currently unavailable. I will update you if I find it. Please wait.\n\n"
            "🎬 ಈ ಮೂವಿ ಸದ್ಯಕ್ಕೆ ಲಭ್ಯವಿಲ್ಲ. ಸಿಕ್ಕಿದರೆ ಅಪ್‌ಡೇಟ್ ಮಾಡುತ್ತೇನೆ. ದಯವಿಟ್ಟು ಕಾಯಿರಿ."
        )
        return

    keyboard = make_movie_keyboard(movies)

    if not keyboard.keyboard:
        send_auto_delete_message(
            message.chat.id,
            "❌ Movie ಸಿಗಲಿಲ್ಲ."
        )
        return

    send_auto_delete_message(
        message.chat.id,
        f"🎬 {len(movies)} Movie result(s) ಸಿಕ್ಕಿವೆ.\n"
        "ನಿಮಗೆ ಬೇಕಾದ Movie ಬಟನ್ ಒತ್ತಿ.",
        reply_markup=keyboard,
        disable_web_page_preview=True
    )


# ---------------- PRIVATE CHAT FILE SENDING ----------------

def send_movie(chat_id, movie_key):
    movie = get_movie(movie_key)

    if not movie:
        bot.send_message(
            chat_id,
            "❌ Movie ಸಿಗಲಿಲ್ಲ. ಮತ್ತೆ Groupನಲ್ಲಿ ಹುಡುಕಿ."
        )
        return

    file_id = movie["file_id"]
    file_type = movie["file_type"]

    file_caption = (
        "👇👇👇👇👇\n\n"
        "📢 ಫಾರ್ವರ್ಡ್ ಮಾಡಿ, ಬೇಗ ಡೌನ್‌ಲೋಡ್ ಮಾಡಿಕೊಳ್ಳಿ!\n"
        "⏳ ಬೋಟ್‌ನಲ್ಲಿ ಕೇವಲ 5 ನಿಮಿಷ ಮಾತ್ರ ಇರುತ್ತದೆ. "
        "ನಂತರ ಆಟೋಮೆಟಿಕ್ ಡಿಲೀಟ್ ಆಗುತ್ತದೆ.\n\n"
        "📢 Forward it and download quickly!\n"
        "⏳ Available in the bot for only 5 minutes. "
        "After that, it will be automatically deleted."
    )

    keyboard = InlineKeyboardMarkup(row_width=1)

    keyboard.add(
        InlineKeyboardButton(
            "📢 Private Channel 1",
            url="https://t.me/+95rFGvWeWeUxYzU9",
            style="primary"
        ),
        InlineKeyboardButton(
            "📢 Private Channel 2",
            url="https://t.me/+d07mN9MUE_04OGQ1",
            style="success"
        ),
        InlineKeyboardButton(
            "📢 Private Channel 3",
            url="https://t.me/+Ed-2z4Hs8thmMDll",
            style="danger"
        ),
        InlineKeyboardButton(
            "🤝 Share Group Link 🔁",
            url=(
                "https://t.me/share/url"
                "?url=https%3A%2F%2Ft.me%2F%2BlHDgsmPc3LkwYjFl"
                "&text=Join%20movies%20group"
            ),
            style="success"
        )
    )

    try:
        if file_type == "video":
            sent = bot.send_video(
                chat_id,
                file_id,
                caption=file_caption,
                reply_markup=keyboard
            )

        elif file_type == "audio":
            sent = bot.send_audio(
                chat_id,
                file_id,
                caption=file_caption,
                reply_markup=keyboard
            )

        elif file_type == "animation":
            sent = bot.send_animation(
                chat_id,
                file_id,
                caption=file_caption,
                reply_markup=keyboard
            )

        else:
            sent = bot.send_document(
                chat_id,
                file_id,
                caption=file_caption,
                reply_markup=keyboard
            )

        delete_message_later(
            sent.chat.id,
            sent.message_id,
            notify_chat_id=chat_id
        )

    except Exception:
        logging.exception("File sending failed")

        bot.send_message(
            chat_id,
            "ಫೈಲ್ ಕಳುಹಿಸಲು ಆಗಲಿಲ್ಲ. ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ."
        )


# ---------------- START COMMAND ----------------

@bot.message_handler(commands=["start"])
def start_command(message):
    parts = message.text.split(maxsplit=1)

    if len(parts) > 1 and parts[1].startswith("m_"):
        movie_key = parts[1][2:]
        send_movie(message.chat.id, movie_key)

    else:
        bot.send_message(
            message.chat.id,
            "ನಮಸ್ಕಾರ! 👋\n\n"
            "ಇಲ್ಲಿ Movie ಹೆಸರು ಕಳುಹಿಸಿ.\n"
            "ನಿಮಗೆ Movie ಬಟನ್‌ಗಳು ಬರುತ್ತವೆ. "
            "ಬೇಕಾದ Movie ಬಟನ್ ಒತ್ತಿ."
        )


# ---------------- WEBHOOK / RENDER ----------------

@app.route("/", methods=["GET"])
def home():
    return "Movie Bot is running!", 200


WEBHOOK_SECRET = hashlib.sha256(
    BOT_TOKEN.encode()
).hexdigest()[:40]


@app.route(
    f"/telegram/{WEBHOOK_SECRET}",
    methods=["POST"]
)
def telegram_webhook():
    supplied_secret = request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token",
        ""
    )

    if supplied_secret != WEBHOOK_SECRET:
        return "Unauthorized", 403

    try:
        update = telebot.types.Update.de_json(
            request.get_data().decode("utf-8")
        )

        bot.process_new_updates([update])

        return "OK", 200

    except Exception:
        logging.exception("Webhook error")
        return "Error", 500


# ---------------- REGISTER WEBHOOK ----------------

RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")

if RENDER_URL:
    try:
        bot.set_webhook(
            url=f"{RENDER_URL}/telegram/{WEBHOOK_SECRET}",
            secret_token=WEBHOOK_SECRET,
            allowed_updates=[
                "message",
                "channel_post",
                "callback_query"
            ]
        )

        logging.info("Telegram webhook registered")

    except Exception:
        logging.exception("Webhook registration failed")
