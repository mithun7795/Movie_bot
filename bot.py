import os
import re
import secrets
import hashlib
import logging
import threading
import requests
import html
import unicodedata
from collections import OrderedDict

from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import telebot
from flask import Flask, request
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton


# ---------------- SETTINGS ----------------

BOT_TOKEN = os.getenv("BOT_TOKEN")
BOT_USERNAME = os.getenv("BOT_USERNAME", "Search_48hours_bot").lstrip("@")
BOT_BRAND = f"@{BOT_USERNAME}"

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

HTTP.headers.update({"User-Agent": "MovieBot/1.0"})


# ---------------- PAGINATION SETTINGS ----------------

MOVIES_PER_PAGE = 7

SEARCH_CACHE = OrderedDict()
SEARCH_CACHE_LOCK = threading.Lock()
MAX_SEARCH_CACHE = 500


def save_search_cache(movies):
    token = secrets.token_hex(5)

    with SEARCH_CACHE_LOCK:
        SEARCH_CACHE[token] = movies
        SEARCH_CACHE.move_to_end(token)

        while len(SEARCH_CACHE) > MAX_SEARCH_CACHE:
            SEARCH_CACHE.popitem(last=False)

    return token


def get_search_cache(token):
    with SEARCH_CACHE_LOCK:
        movies = SEARCH_CACHE.get(token)

        if movies is not None:
            SEARCH_CACHE.move_to_end(token)

        return movies


# ---------------- BRAND / ID CLEANING ----------------

def remove_all_ids(text):
    text = str(text or "")

    # Remove Telegram links
    text = re.sub(
        r"(?:https?://)?t\.me/[^\s]+",
        " ",
        text,
        flags=re.IGNORECASE,
    )

    # Remove Telegram usernames
    text = re.sub(
        r"@[A-Za-z0-9_]{3,}",
        " ",
        text,
    )

    # Remove channel/user ID labels
    text = re.sub(
        r"\b(?:channel|user|telegram)?\s*id\s*[:=#-]?\s*-?\d+\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )

    # Remove Telegram channel numeric IDs
    text = re.sub(
        r"(?<!\d)-100\d{8,}(?!\d)",
        " ",
        text,
    )

    # Remove old branding
    text = re.sub(
        r"DVITTALKANNADAMOVIE",
        " ",
        text,
        flags=re.IGNORECASE,
    )

    text = re.sub(r"\s+", " ", text).strip()

    return text


# ---------------- AUTO DELETE ----------------

DELETE_AFTER_SECONDS = 120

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
                message_id,
            )

            if notify_chat_id:
                bot.send_message(
                    notify_chat_id,
                    "⏳ ಈ ಫೈಲ್ ಆಟೋಮೆಟಿಕ್ ಆಗಿ ಡಿಲೀಟ್ ಆಗಿದೆ.\n\n"
                    "ಮತ್ತೆ ಬೇಕಾದರೆ Groupನಲ್ಲಿ Movie ಹೆಸರು ಹುಡುಕಿ.\n\n"
                    "⏳ This file has been automatically deleted."
                )

        except Exception:
            logging.exception(
                "AUTO DELETE FAILED: chat=%s message=%s",
                chat_id,
                message_id,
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

        return (
            f'<a href="tg://user?id={user.id}">'
            f'{html.escape(name)}</a>'
        )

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


# ---------------- SUPABASE ----------------

SUPABASE_TABLE = f"{SUPABASE_URL}/rest/v1/movies"

SUPABASE_HEADERS = {
    "apikey": SUPABASE_KEY,
    "Content-Type": "application/json",
}

if not SUPABASE_KEY.startswith("sb_secret_"):
    SUPABASE_HEADERS["Authorization"] = f"Bearer {SUPABASE_KEY}"


# ---------------- MOVIE NAME NORMALIZATION ----------------

def normalize_movie_text(text):
    text = unicodedata.normalize("NFKC", str(text or ""))
    text = text.casefold()

    return " ".join(
        re.findall(r"[\w]+", text, flags=re.UNICODE)
    )


def canonical_search_text(text):
    return normalize_movie_text(text)


def clean_movie_name(title):
    title = remove_all_ids(title)
    title = title.strip()

    title = title.split(" | ", 1)[0].strip()

    title = re.sub(
        r"\.(mp4|mkv|avi|mov|m4v|mpeg|mpg|wmv|webm)$",
        "",
        title,
        flags=re.IGNORECASE,
    )

    title = title.replace("_", " ").replace("-", " ")

    title = re.sub(
        r"(?<!\d)(?:19|20)\d{2}(?!\d).*$",
        "",
        title,
    )

    title = re.sub(
        r"\b(?:kannada|kannad|kan|tamil|telugu|hindi|malayalam|english|"
        r"dual audio|proper|hdrip|webrip|web dl|bluray|brrip|"
        r"dvdrip|480p|720p|1080p|2160p|4k)\b.*$",
        "",
        title,
        flags=re.IGNORECASE,
    )

    title = re.sub(r"[\[\](){}]", " ", title)
    title = re.sub(r"\s+", " ", title)

    return title.strip(" ._-|｜") or "Movie"


# STRICT: only the complete movie name is searchable.
def get_title_aliases(title):
    cleaned = clean_movie_name(title)
    full_name = canonical_search_text(cleaned)

    if not full_name or full_name == "movie":
        return set()

    return {full_name}


# ---------------- LANGUAGE / YEAR ----------------

LANGUAGE_PATTERNS = [
    ("Kannada", r"kannada|kannad|\bkan\b|ಕನ್ನಡ"),
    ("Tamil", r"tamil|தமிழ்"),
    ("Telugu", r"telugu|తెలుగు"),
    ("Hindi", r"hindi|ಹಿಂದಿ|हिन्दी|हिंदी"),
    ("Malayalam", r"malayalam|മലയാളം"),
    ("English", r"english"),
]

LANGUAGE_DISPLAY_NAMES = {
    "Kannada": "ಕನ್ನಡ",
    "Tamil": "ತಮಿಳು",
    "Telugu": "ತೆಲುಗು",
    "Hindi": "ಹಿಂದಿ",
    "Malayalam": "ಮಲಯಾಳಂ",
    "English": "ಇಂಗ್ಲಿಷ್",
}


def detect_language(title):
    text = str(title or "")

    for language, pattern in LANGUAGE_PATTERNS:
        if re.search(pattern, text, flags=re.IGNORECASE):
            return language

    if re.search(r"[\u0C80-\u0CFF]", text):
        return "Kannada"

    if re.search(r"[\u0B80-\u0BFF]", text):
        return "Tamil"

    if re.search(r"[\u0C00-\u0C7F]", text):
        return "Telugu"

    if re.search(r"[\u0D00-\u0D7F]", text):
        return "Malayalam"

    if re.search(r"[\u0900-\u097F]", text):
        return "Hindi"

    return "Language N/A"


def detect_year(title):
    match = re.search(
        r"(?<!\d)(?:19|20)\d{2}(?!\d)",
        str(title or "")
    )
    return match.group(0) if match else "Year N/A"


def parse_search_query(query):
    text = str(query or "").strip()

    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", text)
    year = year_match.group(1) if year_match else None

    language = None

    for language_name, pattern in LANGUAGE_PATTERNS:
        if re.search(pattern, text, flags=re.IGNORECASE):
            language = language_name
            text = re.sub(
                pattern,
                " ",
                text,
                flags=re.IGNORECASE,
            )
            break

    if year:
        text = re.sub(
            rf"\b{re.escape(year)}\b",
            " ",
            text,
            count=1,
        )

    text = re.sub(
        r"\b(?:proper|hdrip|webrip|web[\s._-]*dl|bluray|brrip|"
        r"dvdrip|480p|720p|1080p|2160p|4k)\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )

    text = re.sub(r"[|｜,()\[\]{}]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()

    return text, year, language


# ---------------- EXACT MOVIE MATCH ----------------

def get_search_match_level(query_name, stored_title):
    query_name = canonical_search_text(query_name)

    if not query_name:
        return 0

    aliases = get_title_aliases(stored_title)

    if query_name in aliases:
        return 2

    return 0


# ---------------- FILE SIZE ----------------

def format_file_size(size_bytes):
    try:
        size_bytes = int(size_bytes)
    except (TypeError, ValueError):
        return "Size N/A"

    if size_bytes <= 0:
        return "Size N/A"

    return f"{size_bytes / (1024 * 1024):.0f} MB"


# ---------------- BUTTON TITLE ----------------

def make_movie_button_title(movie):
    stored_title = movie.get("title", "Movie")

    parts = [
        part.strip()
        for part in str(stored_title).split(" | ")
    ]

    movie_name = clean_movie_name(parts[0])

    language = (
        parts[1]
        if len(parts) > 1
        else detect_language(parts[0])
    )

    year = (
        parts[2]
        if len(parts) > 2
        else detect_year(parts[0])
    )

    size = parts[3] if len(parts) > 3 else "Size N/A"

    label = f"🎬 {movie_name} | {year} | {language} | {size}"

    if len(label) > 64:
        fixed = f"🎬 | {year} | {language} | {size}"
        available = max(1, 64 - len(fixed))
        movie_name = movie_name[:available]
        label = f"🎬 {movie_name} | {year} | {language} | {size}"

    return label[:64]


# ---------------- SAVE MOVIE ----------------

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


# ---------------- FULL MOVIE SEARCH ----------------

def search_movies(query):
    movie_name, requested_year, requested_language = parse_search_query(query)

    normalized_query = normalize_movie_text(movie_name)

    if len(normalized_query.replace(" ", "")) < 3:
        logging.info("Search ignored: query too short")
        return []

    matched_movies = []

    offset = 0
    page_size = 1000

    try:
        while True:
            response = HTTP.get(
                SUPABASE_TABLE,
                headers=SUPABASE_HEADERS,
                params={
                    "select": "movie_key,title,file_id,file_type",
                    "order": "created_at.desc",
                    "limit": page_size,
                    "offset": offset,
                },
                timeout=(10, 30),
            )

            response.raise_for_status()
            results = response.json()

            if not results:
                break

            for movie in results:
                stored_title = movie.get("title", "")

                if requested_year:
                    if detect_year(stored_title) != requested_year:
                        continue

                if requested_language:
                    if detect_language(stored_title).casefold() != requested_language.casefold():
                        continue

                match_level = get_search_match_level(
                    movie_name,
                    stored_title,
                )

                if match_level:
                    movie["_match_level"] = match_level
                    matched_movies.append(movie)

            if len(results) < page_size:
                break

            offset += page_size

        matched_movies.sort(
            key=lambda movie: -movie.get("_match_level", 0)
        )

        for movie in matched_movies:
            movie.pop("_match_level", None)

        logging.info(
            "FULL NAME SEARCH: query=%s year=%s language=%s matches=%s",
            normalized_query,
            requested_year,
            requested_language,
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


# ---------------- PAGINATION KEYBOARD ----------------

HOW_TO_URL = "https://t.me/+d7zXcVyVpycyZGZl"


def make_movie_keyboard(movies, cache_token, page):
    keyboard = InlineKeyboardMarkup()

    keyboard.add(
        InlineKeyboardButton(
            text="▶ How to download movies🤔",
            url=HOW_TO_URL,
            style="primary",
        )
    )

    total_pages = max(
        1,
        (len(movies) + MOVIES_PER_PAGE - 1) // MOVIES_PER_PAGE,
    )

    start = page * MOVIES_PER_PAGE
    end = start + MOVIES_PER_PAGE

    page_movies = movies[start:end]

    for movie in page_movies:
        movie_key = movie.get("movie_key")

        if not movie_key:
            continue

        url = f"https://t.me/{BOT_USERNAME}?start=m_{movie_key}"

        keyboard.add(
            InlineKeyboardButton(
                text=make_movie_button_title(movie),
                url=url,
                style="success",
            )
        )

    navigation = []

    if page > 0:
        navigation.append(
            InlineKeyboardButton(
                text="⬅️ Previous",
                callback_data=f"page:{cache_token}:{page - 1}",
            )
        )

    if page < total_pages - 1:
        navigation.append(
            InlineKeyboardButton(
                text="➡️ Next Page",
                callback_data=f"page:{cache_token}:{page + 1}",
            )
        )

    if navigation:
        keyboard.row(*navigation)

    return keyboard


def search_all_movies(query):
    movies = search_movies(query)
    return movies if movies else []


# ---------------- SEND SEARCH RESULTS ----------------

def send_search_results(chat_id, message, query, group=False):
    movies = search_all_movies(query)

    if not movies:
        text = (
            "🎬 This movie is currently unavailable. "
            "I will update you if I find it. Please wait.\n\n"
            "🎬 ಈ ಮೂವಿ ಸದ್ಯಕ್ಕೆ ಲಭ್ಯವಿಲ್ಲ. "
            "ಸಿಕ್ಕಿದರೆ ಅಪ್‌ಡೇಟ್ ಮಾಡುತ್ತೇನೆ. ದಯವಿಟ್ಟು ಕಾಯಿರಿ."
        )

        if group:
            send_group_reply(message, text)
        else:
            send_auto_delete_message(chat_id, text)

        return

    cache_token = save_search_cache(movies)

    total_pages = max(
        1,
        (len(movies) + MOVIES_PER_PAGE - 1) // MOVIES_PER_PAGE,
    )

    keyboard = make_movie_keyboard(
        movies,
        cache_token,
        0,
    )

    result_text = (
        f"🎬 ಒಟ್ಟು {len(movies)} Movie result(s) ಸಿಕ್ಕಿವೆ.\n"
        f"📄 Page 1 / {total_pages}\n"
        "ನಿಮಗೆ ಬೇಕಾದ Movie ಬಟನ್ ಒತ್ತಿ."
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


# ---------------- NEXT / PREVIOUS BUTTON HANDLER ----------------

@bot.callback_query_handler(
    func=lambda call: bool(call.data) and call.data.startswith("page:")
)
def pagination_callback(call):
    try:
        parts = call.data.split(":")

        if len(parts) != 3:
            bot.answer_callback_query(
                call.id,
                "Invalid page request.",
            )
            return

        cache_token = parts[1]
        page = int(parts[2])

        movies = get_search_cache(cache_token)

        if movies is None:
            bot.answer_callback_query(
                call.id,
                "Search expired. ಮತ್ತೆ Movie ಹೆಸರು ಹುಡುಕಿ.",
                show_alert=True,
            )
            return

        total_pages = max(
            1,
            (len(movies) + MOVIES_PER_PAGE - 1) // MOVIES_PER_PAGE,
        )

        if page < 0 or page >= total_pages:
            bot.answer_callback_query(
                call.id,
                "ಈ Page ಲಭ್ಯವಿಲ್ಲ.",
            )
            return

        keyboard = make_movie_keyboard(
            movies,
            cache_token,
            page,
        )

        result_text = (
            f"🎬 ಒಟ್ಟು {len(movies)} Movie result(s) ಸಿಕ್ಕಿವೆ.\n"
            f"📄 Page {page + 1} / {total_pages}\n"
            "ನಿಮಗೆ ಬೇಕಾದ Movie ಬಟನ್ ಒತ್ತಿ."
        )

        bot.edit_message_text(
            result_text,
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )

        bot.answer_callback_query(
            call.id,
            f"Page {page + 1}",
        )

    except Exception:
        logging.exception("Pagination failed")

        try:
            bot.answer_callback_query(
                call.id,
                "Page ಬದಲಾಯಿಸಲು ಆಗಲಿಲ್ಲ. ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.",
                show_alert=True,
            )
        except Exception:
            pass


# ---------------- CHANNEL FILES ----------------

def is_valid_movie_title(title):
    cleaned = clean_movie_name(title)
    normalized = normalize_movie_text(cleaned)

    invalid_names = {
        "",
        "movie",
        "video",
        "file",
        "document",
        "telegram",
        "unknown",
        "untitled",
    }

    if normalized in invalid_names:
        return False

    if re.fullmatch(
        r"(?:video|file|document|movie|telegram)[ _-]*\d*",
        cleaned.strip(),
        flags=re.IGNORECASE,
    ):
        return False

    return len(normalized.replace(" ", "")) >= 2


def process_channel_movie(message):
    channel_id = str(message.chat.id)

    if CHANNEL_IDS and channel_id not in CHANNEL_IDS:
        logging.warning(
            "Channel ignored: %s is not in CHANNEL_IDS",
            channel_id,
        )
        return

    file_id = None
    file_type = None
    file_name = None
    file_size = None

    if message.video:
        file_id = message.video.file_id
        file_type = "video"
        file_name = getattr(message.video, "file_name", None)
        file_size = getattr(message.video, "file_size", None)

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
        file_name = getattr(message.animation, "file_name", None)
        file_size = getattr(message.animation, "file_size", None)

    if not file_id:
        logging.info("Channel post has no supported file")
        return

    caption = remove_all_ids(message.caption or "")
    file_name = remove_all_ids(file_name or "")

    filename_title = clean_movie_name(file_name)
    caption_title = clean_movie_name(caption)

    if is_valid_movie_title(filename_title):
        movie_name = filename_title
        title_source = "filename"

    elif is_valid_movie_title(caption_title):
        movie_name = caption_title
        title_source = "caption"

    else:
        logging.warning(
            "Movie skipped: no valid movie title. filename=%s caption=%s",
            file_name,
            caption,
        )
        return

    metadata_text = remove_all_ids(f"{caption} {file_name}")

    language = detect_language(metadata_text)
    year = detect_year(metadata_text)
    size_label = format_file_size(file_size)

    stored_title = (
        f"{movie_name} | {language} | {year} | {size_label}"
    )

    logging.info(
        "INDEXING MOVIE: title=%s source=%s",
        stored_title,
        title_source,
    )

    if save_movie(stored_title, file_id, file_type):
        logging.info("Channel movie indexed: %s", stored_title)


@bot.channel_post_handler(
    content_types=["video", "document", "audio", "animation"]
)
def receive_channel_movie(message):
    try:
        logging.info(
            "CHANNEL POST RECEIVED: chat_id=%s message_id=%s",
            message.chat.id,
            message.message_id,
        )

        process_channel_movie(message)

    except Exception:
        logging.exception("Channel movie handler failed")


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

    if len(re.sub(r"\s+", "", query)) < 3:
        return

    try:
        send_search_results(
            message.chat.id,
            message,
            query,
            group=True,
        )

    except Exception:
        logging.exception("Group movie search handler failed")

        send_group_reply(
            message,
            "Search error. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ.",
        )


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

    if len(re.sub(r"\s+", "", query)) < 3:
        return

    try:
        send_search_results(
            message.chat.id,
            message,
            query,
            group=False,
        )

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
        bot.send_message(
            chat_id,
            "❌ Movie ಸಿಗಲಿಲ್ಲ. ಮತ್ತೆ Groupನಲ್ಲಿ ಹುಡುಕಿ.",
        )
        return

    file_id = movie["file_id"]
    file_type = movie["file_type"]

    file_caption = (
        "👇👇👇👇👇\n\n"
        "📢 ಫಾರ್ವರ್ಡ್ ಮಾಡಿ, ಬೇಗ ಡೌನ್‌ಲೋಡ್ ಮಾಡಿಕೊಳ್ಳಿ!\n"
        "⏳ ಬೋಟ್‌ನಲ್ಲಿ ಕೇವಲ 1 ನಿಮಿಷ ಮಾತ್ರ ಇರುತ್ತದೆ. "
        "ನಂತರ ಆಟೋಮೆಟಿಕ್ ಡಿಲೀಟ್ ಆಗುತ್ತದೆ.\n\n"
        "📢 Forward it and download quickly!\n"
        "⏳ Available in the bot for only 1 minute. "
        "After that, it will be automatically deleted.\n\n"
        f"🤖 {BOT_BRAND}"
    )

    keyboard = InlineKeyboardMarkup(row_width=1)

    keyboard.add(
        InlineKeyboardButton(
            "🎦 New Movie Channel Join",
            url="https://t.me/+95rFGvWeWeUxYzU9",
        ),
        InlineKeyboardButton(
            "🎦 New Latest Movies",
            url="https://t.me/+d07mN9MUE_04OGQ1",
        ),
        InlineKeyboardButton(
            "📹 Videos Channel",
            url="https://t.me/+Ed-2z4Hs8thmMDll",
        ),
        InlineKeyboardButton(
            "🤝 Share Group Link 🔁",
            url=(
                "https://t.me/share/url?"
                "url=https%3A%2F%2Ft.me%2F%2BlHDgsmPc3LkwYjFl"
                "&text=Join%20movies%20group"
            ),
            style="success",
        ),
    )

    try:
        if file_type == "video":
            sent = bot.send_video(
                chat_id,
                file_id,
                caption=file_caption,
                reply_markup=keyboard,
            )

        elif file_type == "audio":
            sent = bot.send_audio(
                chat_id,
                file_id,
                caption=file_caption,
                reply_markup=keyboard,
            )

        elif file_type == "animation":
            sent = bot.send_animation(
                chat_id,
                file_id,
                caption=file_caption,
                reply_markup=keyboard,
            )

        else:
            sent = bot.send_document(
                chat_id,
                file_id,
                caption=file_caption,
                reply_markup=keyboard,
            )

        delete_message_later(
            sent.chat.id,
            sent.message_id,
            notify_chat_id=chat_id,
        )

    except Exception:
        logging.exception("File sending failed")

        bot.send_message(
            chat_id,
            "ಫೈಲ್ ಕಳುಹಿಸಲು ಆಗಲಿಲ್ಲ. ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.",
        )


# ---------------- START COMMAND ----------------

@bot.message_handler(commands=["start"])
def start_command(message):
    logging.info(
        "START COMMAND: chat_id=%s",
        message.chat.id,
    )

    parts = message.text.split(maxsplit=1)

    if len(parts) > 1:
        payload = parts[1].strip()

        if payload.startswith("m_"):
            send_movie(
                message.chat.id,
                payload[2:],
            )
            return

    bot.send_message(
        message.chat.id,
        "ನಮಸ್ಕಾರ! 👋\n\n"
        "ಇಲ್ಲಿ Movie ಹೆಸರು ಕಳುಹಿಸಿ.\n"
        "ನಿಮಗೆ Movie ಬಟನ್‌ಗಳು ಬರುತ್ತವೆ. ಬೇಕಾದ Movie ಬಟನ್ ಒತ್ತಿ.\n\n"
        f"🤖 {BOT_BRAND}",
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
    methods=["POST"],
)
def telegram_webhook():
    supplied_secret = request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token",
        "",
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

RENDER_URL = os.getenv(
    "RENDER_EXTERNAL_URL",
    "",
).rstrip("/")

if RENDER_URL:
    try:
        bot.set_webhook(
            url=f"{RENDER_URL}/telegram/{WEBHOOK_SECRET}",
            secret_token=WEBHOOK_SECRET,
            allowed_updates=[
                "message",
                "channel_post",
                "callback_query",
            ],
        )

        logging.info("Telegram webhook registered")

    except Exception:
        logging.exception("Webhook registration failed")
