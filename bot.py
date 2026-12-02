import os
import re
import secrets
import hashlib
import logging
import threading
import requests
import html
import tempfile
import urllib.parse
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
        except Exception:
            logging.exception(
                "AUTO DELETE FAILED: chat=%s message=%s",
                chat_id,
                message_id
            )
        finally:
            with AUTO_DELETE_LOCK:
                AUTO_DELETE_TIMERS.discard(timer)

    timer = threading.Timer(DELETE_AFTER_SECONDS, delete_message)
    timer.daemon = True

    with AUTO_DELETE_LOCK:
        AUTO_DELETE_TIMERS.add(timer)

    timer.start()


def send_auto_delete_message(chat_id, text, **kwargs):
    sent = bot.send_message(chat_id, text, **kwargs)
    delete_message_later(sent.chat.id, sent.message_id)
    return sent


def send_group_message(chat_id, text, **kwargs):
    return send_auto_delete_message(chat_id, text, **kwargs)


# ---------------- GROUP USER MENTION ----------------

def get_user_mention(message):
    user = message.from_user

    if user:
        name = user.first_name or "ಸ್ನೇಹಿತ"
        if user.last_name:
            name += " " + user.last_name

        safe_name = html.escape(name)
        return f'<a href="tg://user?id={user.id}">{safe_name}</a>'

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
    query = query.strip().replace("*", "").replace("%", "")

    try:
        response = requests.get(
            SUPABASE_TABLE,
            headers=SUPABASE_HEADERS,
            params={
                "select": "movie_key,title,file_id,file_type",
                "title": f"ilike.*{query}*",
                "order": "created_at.desc",
                "limit": 100
            },
            timeout=20
        )
        response.raise_for_status()
        return response.json()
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


# ---------------- INTERNET ARCHIVE SEARCH ----------------
# Only items with a clear, commercially reusable license are accepted.
# No login/API key is required for public Internet Archive metadata.
# Telegram's standard Bot API upload limit is 50 MB; we use 48 MB as a
# safety margin. Larger files are skipped, not sent as links.

ARCHIVE_SEARCH_LIMIT = 5
ARCHIVE_MAX_FILE_BYTES = 48 * 1024 * 1024
ARCHIVE_SEARCH_URL = "https://archive.org/advancedsearch.php"
ARCHIVE_METADATA_URL = "https://archive.org/metadata/{}"
ARCHIVE_DOWNLOAD_URL = "https://archive.org/download/{}/{}"

ALLOWED_LICENSE_MARKERS = (
    "creativecommons.org/publicdomain/zero/1.0",
    "creativecommons.org/licenses/by/4.0",
    "creativecommons.org/licenses/by-sa/4.0",
    "creativecommons.org/licenses/by/3.0",
    "creativecommons.org/licenses/by-sa/3.0",
    "creativecommons.org/licenses/by/2.5",
    "creativecommons.org/licenses/by-sa/2.5",
    "creativecommons.org/licenses/by/2.0",
    "creativecommons.org/licenses/by-sa/2.0",
    "creativecommons.org/publicdomain/mark/1.0",
    "creativecommons.org/licenses/publicdomain/1.0"
)

VIDEO_EXTENSIONS = (".mp4", ".m4v", ".webm", ".mov", ".avi", ".mpeg", ".mpg")


def archive_license_allowed(license_url):
    if not license_url:
        return False
    normalized = str(license_url).strip().lower().rstrip("/")
    return any(marker in normalized for marker in ALLOWED_LICENSE_MARKERS)


def archive_search_movies(query):
    query = query.strip()
    if len(query) < 3:
        return []

    # Search movie/video items; license is checked again against full metadata.
    search_query = f'mediatype:movies AND "{query}"'

    try:
        response = requests.get(
            ARCHIVE_SEARCH_URL,
            params={
                "q": search_query,
                "fl[]": ["identifier", "title"],
                "rows": 20,
                "page": 1,
                "output": "json"
            },
            timeout=20
        )
        response.raise_for_status()
        docs = response.json().get("response", {}).get("docs", [])
    except Exception:
        logging.exception("Internet Archive search failed")
        return []

    found = []
    seen = set()

    for item in docs:
        identifier = str(item.get("identifier", "")).strip()
        title = str(item.get("title", "Internet Archive movie")).strip()

        if not identifier or identifier in seen:
            continue
        # Telegram deep-link start payload must stay within 64 characters.
        if len(identifier) > 55 or not re.fullmatch(r"[A-Za-z0-9._-]+", identifier):
            continue

        try:
            meta_response = requests.get(
                ARCHIVE_METADATA_URL.format(urllib.parse.quote(identifier, safe="")),
                timeout=20
            )
            meta_response.raise_for_status()
            metadata = meta_response.json()
            item_metadata = metadata.get("metadata", {})
            license_url = item_metadata.get("licenseurl", "")

            if isinstance(license_url, list):
                license_url = license_url[0] if license_url else ""

            if not archive_license_allowed(license_url):
                continue

            files = metadata.get("files", [])
            selected_file = None

            for archive_file in files:
                filename = str(archive_file.get("name", ""))
                lower_name = filename.lower()
                if not lower_name.endswith(VIDEO_EXTENSIONS):
                    continue

                # Skip encrypted/restricted and non-original derivatives.
                if archive_file.get("private") == "true":
                    continue

                try:
                    size = int(archive_file.get("size", 0))
                except (TypeError, ValueError):
                    continue

                if size <= 0 or size > ARCHIVE_MAX_FILE_BYTES:
                    continue

                selected_file = {
                    "name": filename,
                    "size": size
                }
                break

            if not selected_file:
                continue

            found.append({
                "archive_id": identifier,
                "title": title[:500],
                "file_name": selected_file["name"],
                "file_size": selected_file["size"],
                "license_url": str(license_url)
            })
            seen.add(identifier)

            if len(found) >= ARCHIVE_SEARCH_LIMIT:
                break

        except Exception:
            logging.exception("Internet Archive item check failed: %s", identifier)

    return found


def get_archive_item(identifier):
    if not identifier or not re.fullmatch(r"[A-Za-z0-9._-]{1,55}", identifier):
        return None

    try:
        response = requests.get(
            ARCHIVE_METADATA_URL.format(urllib.parse.quote(identifier, safe="")),
            timeout=20
        )
        response.raise_for_status()
        metadata = response.json()
        item_metadata = metadata.get("metadata", {})
        license_url = item_metadata.get("licenseurl", "")

        if isinstance(license_url, list):
            license_url = license_url[0] if license_url else ""

        if not archive_license_allowed(license_url):
            return None

        for archive_file in metadata.get("files", []):
            filename = str(archive_file.get("name", ""))
            if not filename.lower().endswith(VIDEO_EXTENSIONS):
                continue
            if archive_file.get("private") == "true":
                continue

            try:
                size = int(archive_file.get("size", 0))
            except (TypeError, ValueError):
                continue

            if 0 < size <= ARCHIVE_MAX_FILE_BYTES:
                return {
                    "identifier": identifier,
                    "title": str(item_metadata.get("title", identifier))[:500],
                    "file_name": filename,
                    "file_size": size,
                    "license_url": str(license_url)
                }

    except Exception:
        logging.exception("Internet Archive metadata lookup failed")

    return None


def send_archive_movie(chat_id, identifier):
    archive_item = get_archive_item(identifier)

    if not archive_item:
        bot.send_message(
            chat_id,
            "❌ ಅನುಮತಿಯಿರುವ ಅಥವಾ 48 MB ಒಳಗಿನ ಡೌನ್‌ಲೋಡ್ ಫೈಲ್ ಸಿಗಲಿಲ್ಲ.\n\n"
            "❌ No clearly licensed downloadable file under 48 MB was found."
        )
        return

    file_url = ARCHIVE_DOWNLOAD_URL.format(
        urllib.parse.quote(identifier, safe=""),
        urllib.parse.quote(archive_item["file_name"], safe="/")
    )

    temp_path = None

    try:
        with requests.get(file_url, stream=True, timeout=(20, 90)) as response:
            response.raise_for_status()

            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > ARCHIVE_MAX_FILE_BYTES:
                bot.send_message(chat_id, "❌ ಫೈಲ್ 48 MB ಗಿಂತ ದೊಡ್ಡದಾಗಿದೆ. ಕಳುಹಿಸಲು ಸಾಧ್ಯವಿಲ್ಲ.")
                return

            suffix = os.path.splitext(archive_item["file_name"])[1] or ".mp4"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp_file:
                temp_path = temp_file.name
                total = 0

                for chunk in response.iter_content(chunk_size=1024 * 256):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > ARCHIVE_MAX_FILE_BYTES:
                        raise ValueError("Archive file exceeds Telegram upload limit")
                    temp_file.write(chunk)

        caption = (
            "🌐 Internet Archive\n"
            f"🎬 {archive_item['title'][:180]}\n\n"
            "📜 License: " + archive_item["license_url"] + "\n"
            "⏳ ಈ ಫೈಲ್ ಬೋಟ್‌ನಲ್ಲಿ 5 ನಿಮಿಷ ಮಾತ್ರ ಇರುತ್ತದೆ.\n"
            "⏳ This file is available in the bot for 5 minutes."
        )

        keyboard = InlineKeyboardMarkup(row_width=1)
        keyboard.add(
            InlineKeyboardButton(
                "📚 Internet Archive source",
                url=f"https://archive.org/details/{urllib.parse.quote(identifier, safe='')}"
            )
        )

        with open(temp_path, "rb") as uploaded_file:
            if os.path.splitext(archive_item["file_name"])[1].lower() in (".mp4", ".m4v", ".mov"):
                sent = bot.send_video(
                    chat_id,
                    uploaded_file,
                    caption=caption[:1024],
                    reply_markup=keyboard,
                    supports_streaming=True
                )
            else:
                sent = bot.send_document(
                    chat_id,
                    uploaded_file,
                    caption=caption[:1024],
                    reply_markup=keyboard
                )

        delete_message_later(
            sent.chat.id,
            sent.message_id,
            notify_chat_id=chat_id
        )

    except Exception:
        logging.exception("Internet Archive file delivery failed")
        bot.send_message(
            chat_id,
            "❌ ಫೈಲ್ ಡೌನ್‌ಲೋಡ್ ಅಥವಾ ಕಳುಹಿಸುವಲ್ಲಿ ತೊಂದರೆ ಆಯಿತು.\n"
            "❌ Could not download or send this file."
        )
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logging.exception("Temporary Archive file cleanup failed")


# ---------------- CHANNEL FILES ----------------

@bot.channel_post_handler(
    content_types=["video", "document", "audio", "animation"]
)
def receive_channel_movie(message):
    channel_id = str(message.chat.id)

    if CHANNEL_IDS and channel_id not in CHANNEL_IDS:
        return

    file_id = None
    file_type = None
    file_name = None

    if message.video:
        file_id = message.video.file_id
        file_type = "video"
    elif message.document:
        file_id = message.document.file_id
        file_type = "document"
        file_name = message.document.file_name
    elif message.audio:
        file_id = message.audio.file_id
        file_type = "audio"
        file_name = message.audio.file_name
    elif message.animation:
        file_id = message.animation.file_id
        file_type = "animation"

    if not file_id:
        return

    title = message.caption or file_name or "Movie"
    if save_movie(title, file_id, file_type):
        logging.info("Channel movie indexed: %s", title)


# ---------------- MOVIE BUTTONS ----------------

def make_movie_keyboard(movies, archive_movies=None):
    keyboard = InlineKeyboardMarkup()

    keyboard.add(
        InlineKeyboardButton(
            text="▶ How to download movies🤔",
            url="https://t.me/+d7zXcVyVpycyZGZl"
        )
    )

    for movie in movies:
        title = movie.get("title", "Movie")
        movie_key = movie.get("movie_key")

        if not movie_key:
            continue

        url = f"https://t.me/{BOT_USERNAME}?start=m_{movie_key}"
        keyboard.add(
            InlineKeyboardButton(
                text=f"🎬 {title[:55]}",
                url=url
            )
        )

    for archive_movie in (archive_movies or []):
        identifier = archive_movie.get("archive_id")
        title = archive_movie.get("title", "Archive movie")

        if not identifier:
            continue

        url = f"https://t.me/{BOT_USERNAME}?start=ia_{identifier}"
        keyboard.add(
            InlineKeyboardButton(
                text=f"🌐 {title[:50]}",
                url=url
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

    if not query:
        return

    movies = search_movies(query)
    if movies is None:
        send_group_reply(
            message,
            "Search error. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ."
        )
        return

    archive_movies = archive_search_movies(query)
    movies = movies or []

    if not movies and not archive_movies:
        send_group_reply(
            message,
            "❌ Movie ಸಿಗಲಿಲ್ಲ. ಬೇರೆ ಹೆಸರಿನಲ್ಲಿ ಹುಡುಕಿ."
        )
        return

    keyboard = make_movie_keyboard(movies, archive_movies)

    if not keyboard.keyboard:
        send_group_reply(message, "❌ Movie ಸಿಗಲಿಲ್ಲ.")
        return

    total_results = len(movies) + len(archive_movies)
    send_group_reply(
        message,
        f"🎬 {total_results} Movie result(s) ಸಿಕ್ಕಿವೆ.\n"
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

    if not query:
        return

    movies = search_movies(query)
    if movies is None:
        send_auto_delete_message(
            message.chat.id,
            "Search error. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ."
        )
        return

    archive_movies = archive_search_movies(query)
    movies = movies or []

    if not movies and not archive_movies:
        send_auto_delete_message(
            message.chat.id,
            "❌ Movie ಸಿಗಲಿಲ್ಲ. ಬೇರೆ ಹೆಸರಿನಲ್ಲಿ ಹುಡುಕಿ."
        )
        return

    keyboard = make_movie_keyboard(movies, archive_movies)
    if not keyboard.keyboard:
        send_auto_delete_message(
            message.chat.id,
            "❌ Movie ಸಿಗಲಿಲ್ಲ."
        )
        return

    total_results = len(movies) + len(archive_movies)
    send_auto_delete_message(
        message.chat.id,
        f"🎬 {total_results} Movie result(s) ಸಿಕ್ಕಿವೆ.\n"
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
            url="https://t.me/+95rFGvWeWeUxYzU9"
        ),
        InlineKeyboardButton(
            "📢 Private Channel 2",
            url="https://t.me/+d07mN9MUE_04OGQ1"
        ),
        InlineKeyboardButton(
            "📢 Private Channel 3",
            url="https://t.me/+Ed-2z4Hs8thmMDll"
        ),
        InlineKeyboardButton(
            "🤝 Share Group Link 🔁",
            url=(
                "https://t.me/share/url"
                "?url=https%3A%2F%2Ft.me%2F%2BlHDgsmPc3LkwYjFl"
                "&text=Join%20movies%20group"
            )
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

    elif len(parts) > 1 and parts[1].startswith("ia_"):
        identifier = parts[1][3:]
        send_archive_movie(message.chat.id, identifier)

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
        "X-Telegram-Bot-Api-Secret-Token", ""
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
