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


# ---------------- LEGAL FREE FILE SEARCH ----------------
# Internet Archive: only Public Domain / CC0 / CC BY / CC BY-SA items.
# Files are sent as files, not as external download links.

ARCHIVE_RESULTS = {}
ARCHIVE_RESULTS_LOCK = threading.Lock()
ARCHIVE_MAX_FILE_SIZE = 48 * 1024 * 1024

ALLOWED_LICENSE_MARKERS = (
    "publicdomain",
    "public domain",
    "creativecommons.org/publicdomain/zero",
    "creativecommons.org/licenses/by/",
    "creativecommons.org/licenses/by-sa/"
)


def is_allowed_archive_license(value):
    value = (value or "").strip().lower()
    return any(marker in value for marker in ALLOWED_LICENSE_MARKERS)


def search_archive_movies(query):
    query = query.strip()
    query_words = re.findall(r"\w+", query.casefold())

    if len("".join(query_words)) < 3 or not query_words:
        return []

    # Archive.org uses Lucene syntax. Search both the full phrase and
    # individual title words; the old parenthesized title query was too strict.
    safe_words = [re.sub(r"[^a-zA-Z0-9_-]", "", word) for word in query_words]
    safe_words = [word for word in safe_words if word]
    if not safe_words:
        return []

    queries = []
    phrase = " ".join(safe_words)
    queries.append(f'mediatype:movies AND title:"{phrase}"')
    queries.append(
        "mediatype:movies AND " +
        " AND ".join(f"title:{word}" for word in safe_words)
    )

    docs_by_identifier = {}

    try:
        for archive_query in queries:
            response = requests.get(
                "https://archive.org/advancedsearch.php",
                params=[
                    ("q", archive_query),
                    ("fl[]", "identifier"),
                    ("fl[]", "title"),
                    ("fl[]", "licenseurl"),
                    ("fl[]", "mediatype"),
                    ("rows", "25"),
                    ("output", "json")
                ],
                timeout=25,
                headers={"User-Agent": "MovieBot/1.0"}
            )
            response.raise_for_status()
            payload = response.json()

            for doc in payload.get("response", {}).get("docs", []):
                identifier = doc.get("identifier")
                if identifier:
                    docs_by_identifier[identifier] = doc

        found = []

        for identifier, doc in docs_by_identifier.items():
            title = doc.get("title") or identifier
            normalized_title = " ".join(
                re.findall(r"\w+", title.casefold())
            )

            # Require all search words in the title to avoid unrelated matches.
            if not all(word in normalized_title for word in query_words):
                continue

            metadata_response = requests.get(
                f"https://archive.org/metadata/{quote(identifier, safe='')}",
                timeout=25,
                headers={"User-Agent": "MovieBot/1.0"}
            )
            metadata_response.raise_for_status()
            metadata = metadata_response.json()
            meta = metadata.get("metadata", {})

            license_values = [
                doc.get("licenseurl", ""),
                meta.get("licenseurl", ""),
                meta.get("license", ""),
                meta.get("rights", "")
            ]
            if isinstance(meta.get("rights"), list):
                license_values.extend(meta.get("rights"))

            # Accept only explicit Public Domain / CC0 / CC BY / CC BY-SA labels.
            if not any(
                is_allowed_archive_license(str(value))
                for value in license_values
                if value
            ):
                continue

            selected_file = None
            for item in metadata.get("files", []):
                name = item.get("name", "")
                fmt = (item.get("format") or "").lower()

                try:
                    size = int(item.get("size", "0"))
                except (TypeError, ValueError):
                    continue

                is_video = (
                    name.lower().endswith(
                        (".mp4", ".m4v", ".mpeg", ".mpg", ".webm")
                    )
                    or "mpeg4" in fmt
                    or "h.264" in fmt
                    or "web video" in fmt
                )

                if is_video and 0 < size <= ARCHIVE_MAX_FILE_SIZE:
                    selected_file = {"name": name, "size": size}
                    break

            if not selected_file:
                continue

            archive_key = "ia_" + secrets.token_hex(6)
            item = {
                "movie_key": archive_key,
                "title": title,
                "identifier": identifier,
                "filename": selected_file["name"],
                "license": next(
                    (
                        str(value) for value in license_values
                        if value and is_allowed_archive_license(str(value))
                    ),
                    "Public Domain / Creative Commons"
                ),
                "creator": meta.get("creator", "Unknown"),
                "year": meta.get("year", "")
            }

            with ARCHIVE_RESULTS_LOCK:
                ARCHIVE_RESULTS[archive_key] = item

            found.append({
                "movie_key": archive_key,
                "title": title,
                "file_type": "archive"
            })

            if len(found) >= 8:
                break

        logging.info(
            "Internet Archive search: query=%r results=%s",
            query,
            len(found)
        )
        return found

    except Exception:
        logging.exception("Internet Archive search failed")
        return []


def get_archive_movie(movie_key):
    with ARCHIVE_RESULTS_LOCK:
        return ARCHIVE_RESULTS.get(movie_key)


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

def make_movie_keyboard(movies):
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

    return keyboard


# ---------------- COMBINED MOVIE SEARCH ----------------

def search_all_movies(query):
    channel_movies = search_movies(query)
    search_error = channel_movies is None

    if channel_movies is None:
        channel_movies = []

    # Search Archive as an additional source; keep channel results too.
    archive_movies = search_archive_movies(query)

    combined = channel_movies + archive_movies
    return combined, search_error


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

    movies, search_error = search_all_movies(query)

    if search_error and not movies:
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

    if not query:
        return

    movies, search_error = search_all_movies(query)

    if search_error and not movies:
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

def send_archive_movie(chat_id, movie):
    file_url = (
        "https://archive.org/download/"
        + quote(movie["identifier"], safe="")
        + "/"
        + quote(movie["filename"], safe="")
    )

    temp_path = None

    try:
        with requests.get(
            file_url,
            stream=True,
            timeout=(20, 120),
            headers={"User-Agent": "MovieBot/1.0"}
        ) as response:
            response.raise_for_status()

            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > ARCHIVE_MAX_FILE_SIZE:
                raise ValueError("File exceeds Telegram upload limit")

            suffix = os.path.splitext(movie["filename"])[1] or ".mp4"
            with tempfile.NamedTemporaryFile(
                delete=False,
                suffix=suffix
            ) as temp_file:
                temp_path = temp_file.name
                total = 0

                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > ARCHIVE_MAX_FILE_SIZE:
                        raise ValueError("File exceeds Telegram upload limit")
                    temp_file.write(chunk)

        file_caption = (
            "🎬 " + movie.get("title", "Movie") + "\n\n"
            "📜 License: " + movie.get("license", "Open license") + "\n"
            "👤 Creator: " + str(movie.get("creator", "Unknown")) + "\n\n"
            "👇👇👇👇👇\n\n"
            "📢 ಫಾರ್ವರ್ಡ್ ಮಾಡಿ, ಬೇಗ ಡೌನ್‌ಲೋಡ್ ಮಾಡಿಕೊಳ್ಳಿ!\n"
            "⏳ ಬೋಟ್‌ನಲ್ಲಿ ಕೇವಲ 5 ನಿಮಿಷ ಮಾತ್ರ ಇರುತ್ತದೆ. "
            "ನಂತರ ಆಟೋಮೆಟಿಕ್ ಡಿಲೀಟ್ ಆಗುತ್ತದೆ.\n\n"
            "📢 Forward it and download quickly!\n"
            "⏳ Available in the bot for only 5 minutes. "
            "After that, it will be automatically deleted."
        )

        keyboard = make_delivery_keyboard()

        with open(temp_path, "rb") as file_obj:
            sent = bot.send_document(
                chat_id,
                file_obj,
                caption=file_caption[:1024],
                reply_markup=keyboard
            )

        delete_message_later(
            sent.chat.id,
            sent.message_id,
            notify_chat_id=chat_id
        )

    except Exception:
        logging.exception("Archive file download/send failed")
        bot.send_message(
            chat_id,
            "ಈ ಉಚಿತ ಫೈಲ್ ಈಗ ಕಳುಹಿಸಲು ಸಾಧ್ಯವಾಗಲಿಲ್ಲ. ಬೇರೆ ಫಲಿತಾಂಶ ಪ್ರಯತ್ನಿಸಿ.\n\n"
            "This free file could not be sent right now. Try another result."
        )

    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logging.exception("Temporary file cleanup failed")


def make_delivery_keyboard():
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


def send_movie(chat_id, movie_key):
    # First check the existing Supabase channel-file database.
    movie = get_movie(movie_key)

    if not movie and movie_key.startswith("ia_"):
        archive_movie = get_archive_movie(movie_key)
        if archive_movie:
            send_archive_movie(chat_id, archive_movie)
            return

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

    keyboard = make_delivery_keyboard()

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
