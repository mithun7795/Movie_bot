import os
import re
import secrets
import hashlib
import logging
import threading
import requests
import html
import io
from urllib.parse import quote
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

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

# ---------------- HTTP SESSION / RETRIES ----------------

HTTP = requests.Session()
retry_config = Retry(
    total=3,
    connect=3,
    read=2,
    backoff_factor=1.0,
    status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET", "POST"],
    raise_on_status=False,
)
adapter = HTTPAdapter(max_retries=retry_config)
HTTP.mount("https://", adapter)
HTTP.mount("http://", adapter)
HTTP.headers.update({"User-Agent": "MovieBot/1.0 (licensed-public-domain-search)"})

# ---------------- AUTO DELETE ----------------

DELETE_AFTER_SECONDS = 300
AUTO_DELETE_TIMERS = set()
AUTO_DELETE_LOCK = threading.Lock()


def delete_message_later(chat_id, message_id, notify_chat_id=None):
    timer = None

    def delete_message():
        try:
            bot.delete_message(chat_id, message_id)
            logging.info("AUTO DELETE SUCCESS: chat=%s message=%s", chat_id, message_id)
            if notify_chat_id:
                bot.send_message(
                    notify_chat_id,
                    "⏳ ಈ ಫೈಲ್ 5 ನಿಮಿಷ ಮುಗಿದ ಕಾರಣ ಡಿಲೀಟ್ ಆಗಿದೆ.\n\n"
                    "ಮತ್ತೆ ಬೇಕಾದರೆ Groupನಲ್ಲಿ Movie ಹೆಸರು ಹುಡುಕಿ.\n\n"
                    "⏳ This file has been automatically deleted after 5 minutes."
                )
        except Exception:
            logging.exception("AUTO DELETE FAILED: chat=%s message=%s", chat_id, message_id)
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
        return f'<a href="tg://user?id={user.id}">{html.escape(name)}</a>'
    return "ಸ್ನೇಹಿತ"


def send_group_reply(message, text, **kwargs):
    full_text = f"{get_user_mention(message)}, {text}"
    return send_group_message(
        message.chat.id,
        full_text,
        reply_to_message_id=message.message_id,
        parse_mode="HTML",
        **kwargs
    )


# ---------------- MOVIE LANGUAGE / YEAR / SIZE ----------------

def normalize_movie_text(text):
    text = str(text or "").casefold()
    text = re.sub(r"[^\w]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def clean_movie_name(title):
    title = str(title or "").strip()

    # Remove file extension
    title = re.sub(
        r"\.(mkv|mp4|avi|mov|m4v|mpeg|mpg|webm)$",
        "",
        title,
        flags=re.IGNORECASE,
    )

    # Remove uploader prefix such as @newrockers1_
    title = re.sub(
        r"^@[\w.]+[_\-\s]+",
        "",
        title,
        flags=re.UNICODE,
    )

    # Remove leading underscores and separators
    title = re.sub(r"^[\W_]+", "", title, flags=re.UNICODE)

    # Remove year and everything after it
    title = re.sub(
        r"\b(19\d{2}|20\d{2})\b.*$",
        "",
        title,
        flags=re.IGNORECASE,
    )

    # Remove language and release-quality information
    title = re.sub(
        r"\b(kannada|telugu|tamil|hindi|malayalam|marathi|english|"
        r"bengali|punjabi|gujarati|urdu|480p|720p|1080p|2160p|"
        r"4k|8k|hdrip|webrip|web-dl|bluray|brrip|dvdrip|"
        r"x264|x265|hevc|aac|h264|h265)\b.*$",
        "",
        title,
        flags=re.IGNORECASE,
    )

    # Treat hyphens and underscores as spaces
    title = re.sub(r"[_-]+", " ", title)
    return " ".join(title.split()).strip()


def detect_movie_language(title):
    text = str(title or "").casefold()

    languages = [
        ("Kannada", r"\bkannada\b|ಕನ್ನಡ"),
        ("Telugu", r"\btelugu\b|తెలుగు|ತೆಲುಗು"),
        ("Tamil", r"\btamil\b|தமிழ்|ತಮಿಳு"),
        ("Hindi", r"\bhindi\b|हिंदी|हिन्दी"),
        ("Malayalam", r"\bmalayalam\b|മലയാളം"),
        ("Marathi", r"\bmarathi\b|मराठी"),
        ("English", r"\benglish\b|ಇಂಗ್ಲಿಷ್"),
        ("Bengali", r"\bbengali\b|বাংলা"),
        ("Punjabi", r"\bpunjabi\b|ਪੰਜਾਬੀ"),
        ("Gujarati", r"\bgujarati\b|ગુજરાતી"),
        ("Urdu", r"\burdu\b|اردو"),
    ]

    for language, pattern in languages:
        if re.search(pattern, text, re.IGNORECASE):
            return language

    return "Unknown"


def detect_movie_year(title):
    match = re.search(r"\b(19\d{2}|20\d{2})\b", str(title or ""))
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
    available_name_length = max(1, 64 - len("🎬 ") - len(suffix))

    return f"🎬 {movie_name[:available_name_length]}{suffix}"


# ---------------- SUPABASE ----------------

SUPABASE_TABLE = f"{SUPABASE_URL}/rest/v1/movies"
SUPABASE_HEADERS = {
    "apikey": SUPABASE_KEY,
    "Content-Type": "application/json",
}
if not SUPABASE_KEY.startswith("sb_secret_"):
    SUPABASE_HEADERS["Authorization"] = f"Bearer {SUPABASE_KEY}"


def save_movie(title, file_id, file_type):
    data = {
        "movie_key": secrets.token_hex(5),
        "title": title[:500],
        "file_id": file_id,
        "file_type": file_type,
    }
    try:
        response = HTTP.post(
            SUPABASE_TABLE,
            headers=SUPABASE_HEADERS,
            json=data,
            timeout=(10, 25),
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
        logging.info("Search ignored: query empty")
        return []

    matched_movies = []
    page_size = 1000
    offset = 0

    try:
        while True:
            response = HTTP.get(
                SUPABASE_TABLE,
                headers={
                    **SUPABASE_HEADERS,
                    "Range-Unit": "items",
                    "Range": f"{offset}-{offset + page_size - 1}",
                },
                params={
                    "select": "movie_key,title,file_id,file_type",
                    "order": "created_at.desc",
                    "limit": page_size,
                },
                timeout=(10, 25),
            )
            response.raise_for_status()

            results = response.json()

            for movie in results:
                stored_title = str(movie.get("title", ""))

                # Extract original uploaded filename
                original_name = stored_title.split(" | ", 1)[0].strip()

                # Clean uploader prefix, language, year and quality tags
                movie_name = clean_movie_name(original_name)

                normalized_title = normalize_movie_text(movie_name)

                # Exact complete movie name match only
                if normalized_title == search_name:
                    matched_movies.append(movie)

            if len(results) < page_size:
                break

            offset += page_size

        logging.info(
            "Exact movie search: query=%s matches=%s",
            query,
            len(matched_movies),
        )

        return matched_movies

    except Exception:
        logging.exception("Movie search failed")
        return None


def get_movie(movie_key):
    try:
        response = HTTP.get(
            SUPABASE_TABLE,
            headers=SUPABASE_HEADERS,
            params={
                "select": "movie_key,title,file_id,file_type",
                "movie_key": f"eq.{movie_key}",
                "limit": 1,
            },
            timeout=(10, 25),
        )
        response.raise_for_status()
        results = response.json()
        return results[0] if results else None
    except Exception:
        logging.exception("Movie fetch failed")
        return None


# ---------------- LEGAL INTERNET ARCHIVE SEARCH ----------------

ARCHIVE_SEARCH_URL = "https://archive.org/advancedsearch.php"
ARCHIVE_METADATA_URL = "https://archive.org/metadata/"
MAX_ARCHIVE_FILE_BYTES = 48 * 1024 * 1024

ALLOWED_LICENSE_MARKERS = (
    "publicdomain",
    "public domain",
    "creativecommons.org/publicdomain",
    "creativecommons.org/licenses/zero/1.0",
    "creativecommons.org/licenses/by/",
    "creativecommons.org/licenses/by-sa/",
    "creativecommons.org/licenses/by/4.0",
    "creativecommons.org/licenses/by-sa/4.0",
)


def archive_is_allowed(metadata):
    license_url = str(metadata.get("licenseurl", "")).casefold()
    rights = str(metadata.get("rights", "")).casefold()
    license_text = license_url + " " + rights
    return any(marker in license_text for marker in ALLOWED_LICENSE_MARKERS)


def get_archive_metadata(identifier):
    try:
        response = HTTP.get(
            ARCHIVE_METADATA_URL + quote(identifier, safe=""),
            timeout=(12, 30),
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("metadata"), dict):
            return None
        return data
    except requests.exceptions.SSLError:
        logging.exception("Internet Archive SSL error for %s", identifier)
        return None
    except requests.exceptions.RequestException:
        logging.exception("Internet Archive request failed for %s", identifier)
        return None
    except Exception:
        logging.exception("Internet Archive metadata error for %s", identifier)
        return None


def choose_archive_video_file(files):
    candidates = []
    for item in files or []:
        name = item.get("name", "")
        fmt = str(item.get("format", "")).casefold()
        if not name or name.endswith(("_thumb.jpg", "_files.xml")):
            continue
        if not name.casefold().endswith((".mp4", ".m4v", ".mpeg", ".mpg", ".avi", ".mov")):
            continue
        try:
            size = int(item.get("size", 0))
        except (TypeError, ValueError):
            continue
        if size <= 0 or size > MAX_ARCHIVE_FILE_BYTES:
            continue
        candidates.append((size, name, fmt))

    if not candidates:
        return None
    candidates.sort(key=lambda x: (not x[1].casefold().endswith(".mp4"), x[0]))
    return candidates[0][1]


def archive_search_movies(query, limit=8):
    search_name = normalize_movie_text(query)

    if not search_name:
        return []

    phrase = search_name
    safe_words = search_name.split()

    queries = [
        f'mediatype:movies AND title:"{phrase}"',
        "mediatype:movies AND " + " AND ".join(f"title:{word}" for word in safe_words),
        f'mediatype:movies AND title:({phrase})',
    ]

    found = []
    seen = set()

    for archive_query in queries:
        try:
            response = HTTP.get(
                ARCHIVE_SEARCH_URL,
                params=[
                    ("q", archive_query),
                    ("fl[]", "identifier"),
                    ("fl[]", "title"),
                    ("rows", "30"),
                    ("page", "1"),
                    ("output", "json"),
                ],
                timeout=(12, 35),
            )
            response.raise_for_status()
            payload = response.json()
            docs = payload.get("response", {}).get("docs", [])
        except requests.exceptions.SSLError:
            logging.exception("Internet Archive search SSL error")
            continue
        except requests.exceptions.RequestException:
            logging.exception("Internet Archive search request failed")
            continue
        except Exception:
            logging.exception("Internet Archive search response error")
            continue

        for doc in docs:
            identifier = doc.get("identifier")
            if not identifier or identifier in seen:
                continue
            seen.add(identifier)

            archive_item = get_archive_metadata(identifier)
            if not archive_item:
                continue

            metadata = archive_item.get("metadata", {})

            if not archive_is_allowed(metadata):
                continue

            title = str(metadata.get("title") or doc.get("title") or identifier)

            if normalize_movie_text(clean_movie_name(title)) != search_name:
                continue

            video_file = choose_archive_video_file(archive_item.get("files", []))
            if not video_file:
                continue

            file_size = 0
            for archive_file in archive_item.get("files", []):
                if archive_file.get("name") == video_file:
                    try:
                        file_size = int(archive_file.get("size", 0))
                    except (TypeError, ValueError):
                        file_size = 0
                    break

            language = detect_movie_language(title)
            year = detect_movie_year(title)
            size_text = format_file_size(file_size)

            found.append({
                "identifier": identifier,
                "title": title[:80],
                "filename": video_file,
                "display_title": f"{title} | {language} | {year} | {size_text}",
            })

            if len(found) >= limit:
                return found

    return found


def make_archive_start_payload(identifier):
    payload = "a_" + identifier
    if len(payload) <= 64 and re.fullmatch(r"[A-Za-z0-9_-]+", payload):
        return payload
    return None


# ---------------- MOVIE BUTTONS ----------------

HOW_TO_URL = "https://t.me/+d7zXcVyVpycyZGZl"


def make_movie_keyboard(movies, archive_movies=None):
    keyboard = InlineKeyboardMarkup()
    keyboard.add(
        InlineKeyboardButton(
            text="▶ How to download movies🤔",
            url=HOW_TO_URL,
            style="primary",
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
                text=make_movie_button_title(title),
                url=url,
                style="success",
            )
        )

    for movie in archive_movies or []:
        payload = make_archive_start_payload(movie["identifier"])
        if not payload:
            logging.warning("Archive identifier too long for Telegram start payload")
            continue

        url = f"https://t.me/{BOT_USERNAME}?start={payload}"
        display_title = movie.get("display_title", movie.get("title", "Movie"))
        parts = display_title.rsplit(" | ", 3)

        if len(parts) == 4:
            movie_name, language, year, file_size = parts
            movie_name = clean_movie_name(movie_name)

            suffix = f" | {language} | {year} | {file_size}"
            available_name_length = max(1, 64 - len("🎬 ") - len(suffix))
            button_title = f"🎬 {movie_name[:available_name_length]}{suffix}"
        else:
            button_title = f"🎬 {display_title[:55]}"

        keyboard.add(
            InlineKeyboardButton(
                text=button_title,
                url=url,
                style="success",
            )
        )

    return keyboard


def search_all_movies(query):
    channel_movies = search_movies(query)

    if channel_movies is None:
        logging.warning("Supabase search failed; trying licensed Archive search")
        channel_movies = []

    if channel_movies:
        return channel_movies, []

    archive_movies = archive_search_movies(query)
    return [], archive_movies


def send_search_results(chat_id, message, query, group=False):
    movies, archive_movies = search_all_movies(query)

    if not movies and not archive_movies:
        text = (
            "🎬 This movie is currently unavailable. I will update you if I find it. Please wait.\n\n"
            "🎬 ಈ ಮೂವಿ ಸದ್ಯಕ್ಕೆ ಲಭ್ಯವಿಲ್ಲ. ಸಿಕ್ಕಿದರೆ ಅಪ್‌ಡೇಟ್ ಮಾಡುತ್ತೇನೆ. ದಯವಿಟ್ಟು ಕಾಯಿರಿ."
        )
        if group:
            send_group_reply(message, text)
        else:
            send_auto_delete_message(chat_id, text)
        return

    keyboard = make_movie_keyboard(movies, archive_movies)
    if not keyboard.keyboard:
        text = "❌ Movie ಸಿಗಲಿಲ್ಲ."
        if group:
            send_group_reply(message, text)
        else:
            send_auto_delete_message(chat_id, text)
        return

    total = len(movies) + len(archive_movies)
    result_text = (
        f"🎬 {total} Movie result(s) ಸಿಕ್ಕಿವೆ.\n"
        "ನಿಮಗೆ ಬೇಕಾದ Movie ಬಟನ್ ಒತ್ತಿ.\n\n"
        "ಗಮನಿಸಿ: Archive ಫಲಿತಾಂಶಗಳು Public Domain ಅಥವಾ ಮುಕ್ತ ಪರವಾನಗಿ ಇರುವ ಫೈಲ್‌ಗಳು ಮಾತ್ರ."
    )
    if group:
        send_group_reply(
            message,
            result_text,
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )
    else:
        send_auto_delete_message(
            chat_id,
            result_text,
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )


# ---------------- CHANNEL FILES ----------------

@bot.channel_post_handler(content_types=["video", "document", "audio", "animation"])
def receive_channel_movie(message):
    channel_id = str(message.chat.id)
    if CHANNEL_IDS and channel_id not in CHANNEL_IDS:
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
        return

    # Keep original uploaded filename unchanged
    original_title = file_name or message.caption or "Movie"

    language = detect_movie_language(original_title)
    year = detect_movie_year(original_title)
    size_text = format_file_size(file_size)

    title = f"{original_title} | {language} | {year} | {size_text}"

    if save_movie(title, file_id, file_type):
        logging.info("Channel movie indexed: %s", title)


# ---------------- GROUP SEARCH ----------------

@bot.message_handler(
    func=lambda message: (
        message.chat.type in ["group", "supergroup"]
        and bool(message.text)
        and not message.text.startswith("/")
    ),
    content_types=["text"],
)
def group_movie_search(message):
    query = message.text.strip()

    if len(normalize_movie_text(query).replace(" ", "")) < 3:
        return

    try:
        send_search_results(message.chat.id, message, query, group=True)
    except Exception:
        logging.exception("Group movie search handler failed")
        send_group_reply(message, "Search error. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ.")


# ---------------- PRIVATE CHAT MOVIE SEARCH ----------------

@bot.message_handler(
    func=lambda message: (
        message.chat.type == "private"
        and bool(message.text)
        and not message.text.startswith("/")
    ),
    content_types=["text"],
)
def private_movie_search(message):
    query = message.text.strip()

    if len(normalize_movie_text(query).replace(" ", "")) < 3:
        return

    try:
        send_search_results(message.chat.id, message, query, group=False)
    except Exception:
        logging.exception("Private movie search handler failed")
        send_auto_delete_message(
            message.chat.id,
            "Search error. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ.",
        )


# ---------------- PRIVATE CHAT FILE SENDING ----------------

def send_movie(chat_id, movie_key):
    movie = get_movie(movie_key)
    if not movie:
        bot.send_message(chat_id, "❌ Movie ಸಿಗಲಿಲ್ಲ. ಮತ್ತೆ Groupನಲ್ಲಿ ಹುಡುಕಿ.")
        return

    file_id = movie["file_id"]
    file_type = movie["file_type"]

    file_caption = (
        "👇👇👇👇👇\n\n"
        "📢 ಫಾರ್ವರ್ಡ್ ಮಾಡಿ, ಬೇಗ ಡೌನ್‌ಲೋಡ್ ಮಾಡಿಕೊಳ್ಳಿ!\n"
        "⏳ ಬೋಟ್‌ನಲ್ಲಿ ಕೇವಲ 5 ನಿಮಿಷ ಮಾತ್ರ ಇರುತ್ತದೆ. ನಂತರ ಆಟೋಮೆಟಿಕ್ ಡಿಲೀಟ್ ಆಗುತ್ತದೆ.\n\n"
        "📢 Forward it and download quickly!\n"
        "⏳ Available in the bot for only 5 minutes. After that, it will be automatically deleted."
    )

    keyboard = InlineKeyboardMarkup(row_width=1)
    keyboard.add(
        InlineKeyboardButton("📢 Private Channel 1", url="https://t.me/+95rFGvWeWeUxYzU9"),
        InlineKeyboardButton("📢 Private Channel 2", url="https://t.me/+d07mN9MUE_04OGQ1"),
        InlineKeyboardButton("📢 Private Channel 3", url="https://t.me/+Ed-2z4Hs8thmMDll"),
        InlineKeyboardButton(
            "🤝 Share Group Link 🔁",
            url="https://t.me/share/url?url=https%3A%2F%2Ft.me%2F%2BlHDgsmPc3LkwYjFl&text=Join%20movies%20group",
        ),
    )

    try:
        if file_type == "video":
            sent = bot.send_video(chat_id, file_id, caption=file_caption, reply_markup=keyboard)
        elif file_type == "audio":
            sent = bot.send_audio(chat_id, file_id, caption=file_caption, reply_markup=keyboard)
        elif file_type == "animation":
            sent = bot.send_animation(chat_id, file_id, caption=file_caption, reply_markup=keyboard)
        else:
            sent = bot.send_document(chat_id, file_id, caption=file_caption, reply_markup=keyboard)

        delete_message_later(sent.chat.id, sent.message_id, notify_chat_id=chat_id)

    except Exception:
        logging.exception("File sending failed")
        bot.send_message(chat_id, "ಫೈಲ್ ಕಳುಹಿಸಲು ಆಗಲಿಲ್ಲ. ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.")


def send_archive_movie(chat_id, identifier):
    archive_item = get_archive_metadata(identifier)

    if not archive_item:
        bot.send_message(
            chat_id,
            "Archive ಫೈಲ್ ಈಗ ಲಭ್ಯವಿಲ್ಲ. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ.\n\n"
            "Archive file is temporarily unavailable. Please try again later.",
        )
        return

    metadata = archive_item.get("metadata", {})

    if not archive_is_allowed(metadata):
        bot.send_message(chat_id, "ಈ ಫೈಲ್‌ಗೆ ಮರುಹಂಚಿಕೆ ಪರವಾನಗಿ ದೃಢಪಟ್ಟಿಲ್ಲ.")
        return

    filename = choose_archive_video_file(archive_item.get("files", []))

    if not filename:
        bot.send_message(chat_id, "ಅನುಮತಿ ಇರುವ, ಕಳುಹಿಸಬಹುದಾದ ವೀಡಿಯೊ ಫೈಲ್ ಸಿಗಲಿಲ್ಲ.")
        return

    file_url = (
        f"https://archive.org/download/{quote(identifier, safe='')}/"
        f"{quote(filename, safe='')}"
    )

    response = None

    try:
        response = HTTP.get(file_url, stream=True, timeout=(15, 90))
        response.raise_for_status()

        content_length = response.headers.get("Content-Length")
        if content_length and int(content_length) > MAX_ARCHIVE_FILE_BYTES:
            bot.send_message(chat_id, "ಈ ಫೈಲ್ Telegram ಮೂಲಕ ಕಳುಹಿಸಲು ತುಂಬಾ ದೊಡ್ಡದಾಗಿದೆ.")
            return

        buffer = io.BytesIO()
        total = 0

        for chunk in response.iter_content(chunk_size=1024 * 256):
            if not chunk:
                continue

            total += len(chunk)

            if total > MAX_ARCHIVE_FILE_BYTES:
                bot.send_message(chat_id, "ಈ ಫೈಲ್ Telegram ಮೂಲಕ ಕಳುಹಿಸಲು ತುಂಬಾ ದೊಡ್ಡದಾಗಿದೆ.")
                return

            buffer.write(chunk)

        if total == 0:
            bot.send_message(chat_id, "ಫೈಲ್ ಖಾಲಿಯಾಗಿದೆ ಅಥವಾ ಡೌನ್‌ಲೋಡ್ ಆಗಲಿಲ್ಲ.")
            return

        buffer.seek(0)
        buffer.name = os.path.basename(filename) or "movie.mp4"

        caption = (
            "📚 Internet Archive – Public Domain / Openly Licensed\n\n"
            "ಈ ಫೈಲ್‌ನ ಹಕ್ಕು/ಪರವಾನಗಿ ವಿವರಗಳನ್ನು Archive ದಾಖಲೆಯಿಂದ ಪರಿಶೀಲಿಸಲಾಗಿದೆ.\n"
            "The file is from an openly licensed Archive item."
        )

        sent = bot.send_document(chat_id, buffer, caption=caption)
        delete_message_later(sent.chat.id, sent.message_id, notify_chat_id=chat_id)

    except requests.exceptions.SSLError:
        logging.exception("Archive download SSL error: %s", identifier)
        bot.send_message(chat_id, "Archive ಸಂಪರ್ಕದಲ್ಲಿ SSL ದೋಷ ಬಂದಿದೆ. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.")

    except requests.exceptions.RequestException:
        logging.exception("Archive download failed: %s", identifier)
        bot.send_message(chat_id, "Archive ಫೈಲ್ ಡೌನ್‌ಲೋಡ್ ಆಗಲಿಲ್ಲ. ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.")

    except Exception:
        logging.exception("Archive file send failed: %s", identifier)
        bot.send_message(chat_id, "ಫೈಲ್ ಕಳುಹಿಸಲು ಆಗಲಿಲ್ಲ. ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.")

    finally:
        if response is not None:
            response.close()


# ---------------- START COMMAND ----------------

@bot.message_handler(commands=["start"])
def start_command(message):
    parts = message.text.split(maxsplit=1)

    if len(parts) > 1:
        payload = parts[1].strip()

        if payload.startswith("m_"):
            send_movie(message.chat.id, payload[2:])
            return

        if payload.startswith("a_"):
            identifier = payload[2:]

            if re.fullmatch(r"[A-Za-z0-9_-]{1,62}", identifier):
                send_archive_movie(message.chat.id, identifier)
            else:
                bot.send_message(message.chat.id, "Invalid Archive item.")
            return

    bot.send_message(
        message.chat.id,
        "ನಮಸ್ಕಾರ! 👋\n\n"
        "ಇಲ್ಲಿ Movie ಹೆಸರು ಕಳುಹಿಸಿ.\n"
        "ನಿಮಗೆ Movie ಬಟನ್‌ಗಳು ಬರುತ್ತವೆ. ಬೇಕಾದ Movie ಬಟನ್ ಒತ್ತಿ."
    )


# ---------------- WEBHOOK / RENDER ----------------

@app.route("/", methods=["GET"])
def home():
    return "Movie Bot is running!", 200


WEBHOOK_SECRET = hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:40]


@app.route(f"/telegram/{WEBHOOK_SECRET}", methods=["POST"])
def telegram_webhook():
    supplied_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")

    if supplied_secret != WEBHOOK_SECRET:
        return "Unauthorized", 403

    try:
        update = telebot.types.Update.de_json(request.get_data().decode("utf-8"))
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
            allowed_updates=["message", "channel_post", "callback_query"],
        )
        logging.info("Telegram webhook registered")

    except Exception:
        logging.exception("Webhook registration failed")
