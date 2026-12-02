import os
import re
import secrets
import hashlib
import logging
import threading
import requests
import html
import telebot
import tempfile

from urllib.parse import quote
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


# ---------------- MOVIE SEARCH ----------------

def search_movies(query):
    query = query.strip()

    # ಕನಿಷ್ಠ 3 ಅಕ್ಷರ ಇರಬೇಕು
    clean_query = re.sub(r"\s+", "", query)

    if len(clean_query) < 3:
        logging.info("Search ignored: query too short")
        return []

    search_words = re.findall(r"\w+", query.casefold())

    if not search_words:
        return []

    # ಉದ್ದವಾದ ಪದವನ್ನು Supabaseನಲ್ಲಿ ಹುಡುಕು
    search_word = max(search_words, key=len)

    try:
        response = requests.get(
            SUPABASE_TABLE,
            headers=SUPABASE_HEADERS,
            params={
                "select": "movie_key,title,file_id,file_type",
                "title": f"ilike.*{search_word}*",
                "order": "created_at.desc",
                "limit": 100
            },
            timeout=20
        )

        response.raise_for_status()
        results = response.json()

        matched_movies = []

        for movie in results:
            title = movie.get("title", "").casefold()

            normalized_title = " ".join(
                re.findall(r"\w+", title)
            )

            if all(
                word in normalized_title
                for word in search_words
            ):
                matched_movies.append(movie)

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


# ---------------- PERMITTED INTERNET ARCHIVE SEARCH ----------------
# Only explicit Public Domain, CC0, CC BY and CC BY-SA license URLs are accepted.
# NC and unclear/missing licenses are excluded.
# Telegram hosted Bot API upload limit is 50 MB; this bot uses a 48 MB safety cap.

ARCHIVE_SEARCH_URL = "https://archive.org/advancedsearch.php"
ARCHIVE_METADATA_URL = "https://archive.org/metadata/"
ARCHIVE_MAX_BYTES = 48 * 1024 * 1024

ALLOWED_CC_LICENSES = {
    "by": {"1.0", "2.0", "2.5", "3.0", "4.0"},
    "by-sa": {"1.0", "2.0", "2.5", "3.0", "4.0"}
}


def archive_license_allowed(license_url):
    if not isinstance(license_url, str):
        return False

    license_url = license_url.strip().lower().rstrip("/")
    if not license_url:
        return False

    # Public Domain Mark and CC0
    if license_url in {
        "https://creativecommons.org/publicdomain/mark/1.0",
        "http://creativecommons.org/publicdomain/mark/1.0",
        "https://creativecommons.org/publicdomain/zero/1.0",
        "http://creativecommons.org/publicdomain/zero/1.0"
    }:
        return True

    match = re.search(
        r"creativecommons\.org/licenses/(by|by-sa)/([0-9.]+)$",
        license_url
    )

    if not match:
        return False

    license_name, version = match.groups()
    return version in ALLOWED_CC_LICENSES.get(license_name, set())


def get_archive_metadata(identifier):
    response = requests.get(
        f"{ARCHIVE_METADATA_URL}{quote(identifier, safe='')}",
        timeout=20
    )
    response.raise_for_status()
    return response.json()


def search_archive_movies(query):
    query = query.strip()
    search_words = re.findall(r"[\w-]+", query.casefold())
    if len(re.sub(r"\s+", "", query)) < 3 or not search_words:
        return []

    # Search title terms broadly, then require every searched word in the
    # returned title. This is less restrictive than an exact full-title phrase.
    safe_words = [word.replace('"', "") for word in search_words[:8]]
    title_terms = " OR ".join(f'"{word}"' for word in safe_words)
    archive_query = f'mediatype:movies AND title:({title_terms})'

    try:
        response = requests.get(
            ARCHIVE_SEARCH_URL,
            params=[
                ("q", archive_query),
                ("fl[]", "identifier"),
                ("fl[]", "title"),
                ("rows", "50"),
                ("page", "1"),
                ("output", "json")
            ],
            timeout=25
        )
        response.raise_for_status()
        docs = response.json().get("response", {}).get("docs", [])

        archive_movies = []
        seen = set()

        for item in docs:
            identifier = item.get("identifier")
            title = item.get("title") or "Internet Archive Movie"
            normalized_title = " ".join(re.findall(r"[\w-]+", title.casefold()))

            if not identifier or identifier in seen:
                continue
            if not all(word in normalized_title for word in search_words):
                continue
            seen.add(identifier)

            try:
                metadata = get_archive_metadata(identifier)
                item_metadata = metadata.get("metadata", {})
                license_url = item_metadata.get("licenseurl", "")

                if not archive_license_allowed(license_url):
                    continue

                files = metadata.get("files", [])
                eligible_file = None

                for archive_file in files:
                    filename = archive_file.get("name", "")
                    extension = os.path.splitext(filename)[1].lower()
                    size_text = archive_file.get("size", "0")

                    if extension not in {
                        ".mp4", ".m4v", ".mpeg", ".mpg",
                        ".mkv", ".mov", ".webm", ".ogv"
                    }:
                        continue

                    try:
                        size = int(size_text)
                    except (TypeError, ValueError):
                        continue

                    if 0 < size <= ARCHIVE_MAX_BYTES:
                        eligible_file = archive_file
                        break

                if not eligible_file:
                    continue

                archive_movies.append({
                    "archive_identifier": identifier,
                    "title": title,
                    "archive_license": license_url,
                    "archive_filename": eligible_file.get("name", ""),
                    "archive_size": int(eligible_file.get("size", "0"))
                })

            except Exception:
                logging.exception(
                    "Internet Archive item skipped: %s",
                    identifier
                )

        return archive_movies

    except Exception:
        logging.exception("Internet Archive search failed")
        return []


def search_all_movies(query):
    local_movies = search_movies(query)
    archive_movies = search_archive_movies(query)

    if local_movies is None and not archive_movies:
        return None

    return (local_movies or []) + archive_movies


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

def add_ott_buttons(keyboard, query):
    """Add official streaming-service search links; never download OTT files."""
    safe_query = quote(query or "", safe="")
    keyboard.add(
        InlineKeyboardButton(
            text="📺 JioCinema / JioHotstar",
            url="https://www.hotstar.com/in",
            style="primary"
        ),
        InlineKeyboardButton(
            text="📺 ZEE5 Search",
            url=f"https://www.zee5.com/global/search?q={safe_query}",
            style="primary"
        )
    )
    return keyboard


def make_movie_keyboard(movies, query=""):
    keyboard = InlineKeyboardMarkup()

    keyboard.add(
        InlineKeyboardButton(
            text="▶ How to download movies🤔",
            url="https://t.me/+d7zXcVyVpycyZGZl",
            style="primary"
        )
    )

    for movie in movies:
        title = movie.get("title", "Movie")

        if movie.get("archive_identifier"):
            identifier = movie["archive_identifier"]
            url = f"https://t.me/{BOT_USERNAME}?start=ia_{identifier}"
        else:
            movie_key = movie.get("movie_key")
            if not movie_key:
                continue
            url = f"https://t.me/{BOT_USERNAME}?start=m_{movie_key}"

        keyboard.add(
            InlineKeyboardButton(
                text=f"🎬 {title[:55]}",
                url=url,
                style="success"
            )
        )

    add_ott_buttons(keyboard, query)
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

    movies = search_all_movies(query)

    if movies is None:
        send_group_reply(
            message,
            "Search error. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ."
        )
        return

    if not movies:
        keyboard = add_ott_buttons(InlineKeyboardMarkup(), query)
        send_group_reply(
            message,
            "🎬 ಈ ಬಾಟ್‌ನ ಫೈಲ್‌ಗಳಲ್ಲಿ ಸಿನಿಮಾ ಸಿಗಲಿಲ್ಲ. ಅಧಿಕೃತ OTT ನಲ್ಲಿ ಹುಡುಕಿ.\n\n"
            "🎬 Movie not found in bot files. Search official OTT services below.",
            reply_markup=keyboard,
            disable_web_page_preview=True
        )
        return

    keyboard = make_movie_keyboard(movies, query)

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

    if not query:
        return

    movies = search_all_movies(query)

    if movies is None:
        send_auto_delete_message(
            message.chat.id,
            "Search error. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ."
        )
        return

    if not movies:
        keyboard = add_ott_buttons(InlineKeyboardMarkup(), query)
        send_auto_delete_message(
            message.chat.id,
            "🎬 ಈ ಬಾಟ್‌ನ ಫೈಲ್‌ಗಳಲ್ಲಿ ಸಿನಿಮಾ ಸಿಗಲಿಲ್ಲ. ಅಧಿಕೃತ OTT ನಲ್ಲಿ ಹುಡುಕಿ.\n\n"
            "🎬 Movie not found in bot files. Search official OTT services below.",
            reply_markup=keyboard,
            disable_web_page_preview=True
        )
        return

    keyboard = make_movie_keyboard(movies, query)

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


# ---------------- INTERNET ARCHIVE FILE DELIVERY ----------------

def make_archive_delivery_keyboard():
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

    return keyboard


def send_archive_movie(chat_id, identifier):
    temp_path = None

    try:
        metadata = get_archive_metadata(identifier)
        item_metadata = metadata.get("metadata", {})
        license_url = item_metadata.get("licenseurl", "")

        # Re-check the license at delivery time.
        if not archive_license_allowed(license_url):
            bot.send_message(
                chat_id,
                "❌ ಈ ಫೈಲ್‌ಗೆ ಮರುಹಂಚಿಕೆ ಅನುಮತಿ ಸ್ಪಷ್ಟವಾಗಿಲ್ಲ.\n"
                "Redistribution permission could not be verified."
            )
            return

        files = metadata.get("files", [])
        selected_file = None

        for archive_file in files:
            filename = archive_file.get("name", "")
            extension = os.path.splitext(filename)[1].lower()

            if extension not in {
                ".mp4", ".m4v", ".mpeg", ".mpg",
                ".mkv", ".mov", ".webm", ".ogv"
            }:
                continue

            try:
                size = int(archive_file.get("size", "0"))
            except (TypeError, ValueError):
                continue

            if 0 < size <= ARCHIVE_MAX_BYTES:
                selected_file = archive_file
                break

        if not selected_file:
            bot.send_message(
                chat_id,
                "❌ ಅನುಮತಿ ಇರುವ ಫೈಲ್ ಸಿಕ್ಕಿದೆ, ಆದರೆ Telegramಗೆ ಕಳುಹಿಸಲು "
                "ಅಗತ್ಯವಾದ ಗಾತ್ರ/ವಿಡಿಯೋ ಫೈಲ್ ಲಭ್ಯವಿಲ್ಲ.\n"
                "The permitted file is unavailable or exceeds the bot upload size limit."
            )
            return

        filename = selected_file["name"]
        extension = os.path.splitext(filename)[1].lower()
        download_url = (
            f"https://archive.org/download/"
            f"{quote(identifier, safe='')}/{quote(filename, safe='')}"
        )

        with requests.get(
            download_url,
            stream=True,
            timeout=(15, 45)
        ) as response:
            response.raise_for_status()

            content_length = response.headers.get("Content-Length")
            if content_length:
                try:
                    if int(content_length) > ARCHIVE_MAX_BYTES:
                        bot.send_message(
                            chat_id,
                            "❌ ಫೈಲ್ Telegram ಮಿತಿಗಿಂತ ದೊಡ್ಡದಾಗಿದೆ."
                        )
                        return
                except ValueError:
                    pass

            with tempfile.NamedTemporaryFile(
                delete=False,
                suffix=extension
            ) as temp_file:
                temp_path = temp_file.name
                downloaded = 0

                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if not chunk:
                        continue

                    downloaded += len(chunk)

                    if downloaded > ARCHIVE_MAX_BYTES:
                        raise ValueError("Archive file exceeds upload size limit")

                    temp_file.write(chunk)

        title = item_metadata.get("title", identifier)
        license_name = license_url

        caption = (
            f"🎬 {str(title)[:180]}\n\n"
            "📜 License / ಪರವಾನಗಿ:\n"
            f"{license_name}\n\n"
            "👇👇👇👇👇\n"
            "📢 ಫಾರ್ವರ್ಡ್ ಮಾಡಿ, ಬೇಗ ಡೌನ್‌ಲೋಡ್ ಮಾಡಿಕೊಳ್ಳಿ!\n"
            "⏳ ಬೋಟ್‌ನಲ್ಲಿ ಕೇವಲ 5 ನಿಮಿಷ ಮಾತ್ರ ಇರುತ್ತದೆ. "
            "ನಂತರ ಆಟೋಮೆಟಿಕ್ ಡಿಲೀಟ್ ಆಗುತ್ತದೆ.\n\n"
            "📢 Forward and download quickly!\n"
            "⏳ Automatically deleted after 5 minutes."
        )

        keyboard = make_archive_delivery_keyboard()

        with open(temp_path, "rb") as file_handle:
            if extension in {".mp4", ".m4v"}:
                sent = bot.send_video(
                    chat_id,
                    file_handle,
                    caption=caption[:1024],
                    reply_markup=keyboard,
                    timeout=120
                )
            else:
                sent = bot.send_document(
                    chat_id,
                    file_handle,
                    caption=caption[:1024],
                    reply_markup=keyboard,
                    timeout=120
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
            "❌ ಈ ಫೈಲ್ ಕಳುಹಿಸಲು ಆಗಲಿಲ್ಲ. ಬೇರೆ ಫಲಿತಾಂಶ ಪ್ರಯತ್ನಿಸಿ.\n"
            "Could not send this file. Please try another result."
        )

    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logging.exception("Temporary archive file cleanup failed")


# ---------------- START COMMAND ----------------

@bot.message_handler(commands=["start"])
def start_command(message):
    parts = message.text.split(maxsplit=1)

    if len(parts) > 1 and parts[1].startswith("m_"):
        movie_key = parts[1][2:]
        send_movie(message.chat.id, movie_key)

    elif len(parts) > 1 and parts[1].startswith("ia_"):
        identifier = parts[1][3:]
        if identifier and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", identifier):
            send_archive_movie(message.chat.id, identifier)
        else:
            bot.send_message(
                message.chat.id,
                "❌ Archive movie ID ಸರಿಯಾಗಿಲ್ಲ."
            )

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
