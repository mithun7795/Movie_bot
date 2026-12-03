import os
import re
import secrets
import hashlib
import logging
import threading
import requests
import html
from urllib.parse import quote
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import telebot
from flask import Flask, request
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

\# ---------------- SETTINGS ----------------

BOT_TOKEN = os.getenv("BOT_TOKEN")
BOT_USERNAME = os.getenv("BOT_USERNAME", "Search_48hours_bot").lstrip("@")

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")

raw_channels = (
&#x20;   os.getenv("CHANNEL_IDS", "") + "," +
&#x20;   os.getenv("CHANNEL_ID", "")
)

CHANNEL_IDS = {
&#x20;   item.strip()
&#x20;   for item in re.split(r"[,;\s]+", raw_channels)
&#x20;   if item.strip()
}

if not BOT_TOKEN:
&#x20;   raise RuntimeError("BOT_TOKEN is missing")

if not SUPABASE_URL or not SUPABASE_KEY:
&#x20;   raise RuntimeError("Supabase URL or Secret Key is missing")

if SUPABASE_URL.endswith("/rest/v1"):
&#x20;   SUPABASE_URL = SUPABASE_URL[:-8]

bot = telebot.TeleBot(BOT_TOKEN, threaded=False)
app = Flask(\_\_name\_\_)

logging.basicConfig(
&#x20;   level=logging.INFO,
&#x20;   format="%(asctime)s %(levelname)s %(message)s"
)

\# ---------------- HTTP SESSION / RETRIES ----------------

HTTP = requests.Session()

retry_config = Retry(
&#x20;   total=3,
&#x20;   connect=3,
&#x20;   read=2,
&#x20;   backoff_factor=1.0,
&#x20;   status_forcelist=[429, 500, 502, 503, 504],
&#x20;   allowed_methods=["GET", "POST"],
&#x20;   raise_on_status=False,
)

adapter = HTTPAdapter(max_retries=retry_config)
HTTP.mount("https\://", adapter)
HTTP.mount("http\://", adapter)
HTTP.headers.update({"User-Agent": "MovieBot/1.0"})

\# ---------------- AUTO DELETE ----------------

DELETE_AFTER_SECONDS = 300
AUTO_DELETE_TIMERS = set()
AUTO_DELETE_LOCK = threading.Lock()


def delete_message_later(chat_id, message_id, notify_chat_id=None):
&#x20;   timer = None

&#x20;   def delete_message():
&#x20;       try:
&#x20;           bot.delete_message(chat_id, message_id)

&#x20;           logging.info(
&#x20;               "AUTO DELETE SUCCESS: chat=%s message=%s",
&#x20;               chat_id,
&#x20;               message_id
&#x20;           )

&#x20;           if notify_chat_id:
&#x20;               bot.send_message(
&#x20;                   notify_chat_id,
&#x20;                   "⏳ ಈ ಫೈಲ್ 5 ನಿಮಿಷ ಮುಗಿದ ಕಾರಣ ಡಿಲೀಟ್ ಆಗಿದೆ.\n\n"
&#x20;                   "ಮತ್ತೆ ಬೇಕಾದರೆ Groupನಲ್ಲಿ Movie ಹೆಸರು ಹುಡುಕಿ.\n\n"
&#x20;                   "⏳ This file has been automatically deleted after 5 minutes."
&#x20;               )

&#x20;       except Exception:
&#x20;           logging.exception(
&#x20;               "AUTO DELETE FAILED: chat=%s message=%s",
&#x20;               chat_id,
&#x20;               message_id
&#x20;           )

&#x20;       finally:
&#x20;           with AUTO_DELETE_LOCK:
&#x20;               AUTO_DELETE_TIMERS.discard(timer)

&#x20;   timer = threading.Timer(DELETE_AFTER_SECONDS, delete_message)
&#x20;   timer.daemon = True

&#x20;   with AUTO_DELETE_LOCK:
&#x20;       AUTO_DELETE_TIMERS.add(timer)

&#x20;   timer.start()


def send_auto_delete_message(chat_id, text, \*\*kwargs):
&#x20;   sent = bot.send_message(chat_id, text, \*\*kwargs)
&#x20;   delete_message_later(sent.chat.id, sent.message_id)
&#x20;   return sent


def send_group_message(chat_id, text, \*\*kwargs):
&#x20;   return send_auto_delete_message(chat_id, text, \*\*kwargs)


\# ---------------- GROUP USER MENTION ----------------

def get_user_mention(message):
&#x20;   user = message.from_user

&#x20;   if user:
&#x20;       name = user.first_name or "ಸ್ನೇಹಿತ"

&#x20;       if user.last_name:
&#x20;           name += " " + user.last_name

&#x20;       return f'\<a href="tg://user?id={user.id}">{html.escape(name)}\</a>'

&#x20;   return "ಸ್ನೇಹಿತ"


def send_group_reply(message, text, \*\*kwargs):
&#x20;   full_text = f"{get_user_mention(message)}, {text}"

&#x20;   return send_group_message(
&#x20;       message.chat.id,
&#x20;       full_text,
&#x20;       reply_to_message_id=message.message_id,
&#x20;       parse_mode="HTML",
&#x20;       \*\*kwargs
&#x20;   )


\# ---------------- SUPABASE ----------------

SUPABASE_TABLE = f"{SUPABASE_URL}/rest/v1/movies"

SUPABASE_HEADERS = {
&#x20;   "apikey": SUPABASE_KEY,
&#x20;   "Content-Type": "application/json",
}

if not SUPABASE_KEY.startswith("sb_secret\_"):
&#x20;   SUPABASE_HEADERS["Authorization"] = f"Bearer {SUPABASE_KEY}"


def normalize_movie_text(text):
&#x20;   """Normalize spaces, underscores and hyphens for exact title comparison."""
&#x20;   text = str(text or "").casefold().replace("\_", " ").replace("-", " ")
&#x20;   return " ".join(re.findall(r"[\w]+", text, flags=re.UNICODE))


def clean_movie_name(title):
&#x20;   """Remove uploader prefix, extension and common release metadata."""
&#x20;   title = str(title or "Movie").strip()

&#x20;   title = title.split(" | ", 1)[0].strip()

&#x20;   title = re.sub(
&#x20;       r"^@[^\s\_]+[\_-]+",
&#x20;       "",
&#x20;       title,
&#x20;       flags=re.IGNORECASE
&#x20;   )

&#x20;   title = re.sub(
&#x20;       r"\\.(mp4|mkv|avi|mov|m4v|mpeg|mpg|wmv|webm)$",
&#x20;       "",
&#x20;       title,
&#x20;       flags=re.IGNORECASE
&#x20;   )

&#x20;   title = title.replace("\_", " ").replace("-", " ")

&#x20;   title = re.sub(r"\b(?:19|20)\d{2}\b.\*$", "", title)

&#x20;   title = re.sub(
&#x20;       r"\b(?:kannada|kan|ಕನ್ನಡ|tamil|தமிழ்|telugu|తెలుగు|hindi|ಹಿಂದಿ|malayalam|മലയാളം|english|dual audio|proper|hdrip|webrip|web dl|bluray|brrip|dvdrip|480p|720p|1080p|2160p|4k)\b.\*$",
&#x20;       "",
&#x20;       title,
&#x20;       flags=re.IGNORECASE
&#x20;   )

&#x20;   title = re.sub(r"[\\[\\]\(){}]", " ", title)
&#x20;   title = re.sub(r"\s+", " ", title).strip(" .\_-|")

&#x20;   return title or "Movie"


def detect_language(title):
&#x20;   checks = [
&#x20;       ("Kannada", r"kannada|\bkan\b|ಕನ್ನಡ"),
&#x20;       ("Tamil", r"tamil|தமிழ்"),
&#x20;       ("Telugu", r"telugu|తెలుగు"),
&#x20;       ("Hindi", r"hindi|ಹಿಂದಿ"),
&#x20;       ("Malayalam", r"malayalam|മലയാളം"),
&#x20;       ("English", r"english"),
&#x20;   ]

&#x20;   for language, pattern in checks:
&#x20;       if re.search(pattern, str(title), flags=re.IGNORECASE):
&#x20;           return language

&#x20;   return "Language N/A"


def detect_year(title):
&#x20;   match = re.search(r"\b(?:19|20)\d{2}\b", str(title))
&#x20;   return match.group(0) if match else "Year N/A"


def format_file_size(size_bytes):
&#x20;   try:
&#x20;       size_bytes = int(size_bytes)
&#x20;   except (TypeError, ValueError):
&#x20;       return "Size N/A"

&#x20;   if size_bytes <= 0:
&#x20;       return "Size N/A"

&#x20;   return f"{size_bytes / (1024 \* 1024):.0f} MB"


def make_movie_button_title(movie):
&#x20;   stored_title = movie.get("title", "Movie")
&#x20;   parts = [part.strip() for part in str(stored_title).split(" | ")]

&#x20;   movie_name = clean_movie_name(parts[0])
&#x20;   language = parts[1] if len(parts) > 1 else detect_language(parts[0])
&#x20;   year = parts[2] if len(parts) > 2 else detect_year(parts[0])
&#x20;   size = parts[3] if len(parts) > 3 else "Size N/A"

&#x20;   label = f"🎬 {movie_name} | {language} | {year} | {size}"

&#x20;   return label[:64]


def save_movie(title, file_id, file_type):
&#x20;   data = {
&#x20;       "movie_key": secrets.token_hex(5),
&#x20;       "title": title[:500],
&#x20;       "file_id": file_id,
&#x20;       "file_type": file_type,
&#x20;   }

&#x20;   try:
&#x20;       response = HTTP.post(
&#x20;           SUPABASE_TABLE,
&#x20;           headers=SUPABASE_HEADERS,
&#x20;           json=data,
&#x20;           timeout=(10, 25),
&#x20;       )

&#x20;       response.raise_for_status()

&#x20;       logging.info("Movie saved: %s", title)
&#x20;       return True

&#x20;   except Exception:
&#x20;       logging.exception("Supabase save failed")
&#x20;       return False


def search_movies(query):
&#x20;   query = query.strip()
&#x20;   normalized_query = normalize_movie_text(query)

&#x20;   if len(normalized_query.replace(" ", "")) < 3:
&#x20;       logging.info("Search ignored: query too short")
&#x20;       return []

&#x20;   search_words = normalized_query.split()
&#x20;   search_word = max(search_words, key=len)

&#x20;   matched_movies = []
&#x20;   offset = 0
&#x20;   page_size = 1000

&#x20;   try:
&#x20;       while True:
&#x20;           response = HTTP.get(
&#x20;               SUPABASE_TABLE,
&#x20;               headers=SUPABASE_HEADERS,
&#x20;               params={
&#x20;                   "select": "movie_key,title,file_id,file_type",
&#x20;                   "title": f"ilike.\*{search_word}\*",
&#x20;                   "order": "created_at.desc",
&#x20;                   "limit": page_size,
&#x20;                   "offset": offset,
&#x20;               },
&#x20;               timeout=(10, 30),
&#x20;           )

&#x20;           response.raise_for_status()
&#x20;           results = response.json()

&#x20;           if not results:
&#x20;               break

&#x20;           for movie in results:
&#x20;               stored_name = clean_movie_name(movie.get("title", ""))

&#x20;               if normalize_movie_text(stored_name) == normalized_query:
&#x20;                   matched_movies.append(movie)

&#x20;           if len(results) < page_size:
&#x20;               break

&#x20;           offset += page_size

&#x20;       logging.info(
&#x20;           "FULL NAME SEARCH: query=%s matches=%s",
&#x20;           normalized_query,
&#x20;           len(matched_movies),
&#x20;       )

&#x20;       return matched_movies

&#x20;   except Exception:
&#x20;       logging.exception("Movie search failed")
&#x20;       return None


def get_movie(movie_key):
&#x20;   try:
&#x20;       response = HTTP.get(
&#x20;           SUPABASE_TABLE,
&#x20;           headers=SUPABASE_HEADERS,
&#x20;           params={
&#x20;               "select": "movie_key,title,file_id,file_type",
&#x20;               "movie_key": f"eq.{movie_key}",
&#x20;               "limit": 1,
&#x20;           },
&#x20;           timeout=(10, 25),
&#x20;       )

&#x20;       response.raise_for_status()
&#x20;       results = response.json()

&#x20;       return results[0] if results else None

&#x20;   except Exception:
&#x20;       logging.exception("Movie fetch failed")
&#x20;       return None


\# ---------------- MOVIE BUTTONS ----------------

HOW_TO_URL = "[https://t.me/+d7zXcVyVpycyZGZl](https://t.me/+d7zXcVyVpycyZGZl)"


def make_movie_keyboard(movies):
&#x20;   keyboard = InlineKeyboardMarkup()

&#x20;   keyboard.add(
&#x20;       InlineKeyboardButton(
&#x20;           text="▶ How to download movies🤔",
&#x20;           url=HOW_TO_URL,
&#x20;           style="primary",
&#x20;       )
&#x20;   )

&#x20;   for movie in movies:
&#x20;       movie_key = movie.get("movie_key")

&#x20;       if not movie_key:
&#x20;           continue

&#x20;       url = f"[https://t.me/{BOT_USERNAME}?start=m\_{movie_key](https://t.me/{BOT_USERNAME}?start=m_{movie_key)}"

&#x20;       keyboard.add(
&#x20;           InlineKeyboardButton(
&#x20;               text=make_movie_button_title(movie),
&#x20;               url=url,
&#x20;               style="success",
&#x20;           )
&#x20;       )

&#x20;   return keyboard


def search_all_movies(query):
&#x20;   movies = search_movies(query)
&#x20;   return movies if movies else []


def send_search_results(chat_id, message, query, group=False):
&#x20;   movies = search_all_movies(query)

&#x20;   if not movies:
&#x20;       text = (
&#x20;           "🎬 This movie is currently unavailable. I will update you if I find it. Please wait.\n\n"
&#x20;           "🎬 ಈ ಮೂವಿ ಸದ್ಯಕ್ಕೆ ಲಭ್ಯವಿಲ್ಲ. ಸಿಕ್ಕಿದರೆ ಅಪ್‌ಡೇಟ್ ಮಾಡುತ್ತೇನೆ. ದಯವಿಟ್ಟು ಕಾಯಿರಿ."
&#x20;       )

&#x20;       if group:
&#x20;           send_group_reply(message, text)
&#x20;       else:
&#x20;           send_auto_delete_message(chat_id, text)

&#x20;       return

&#x20;   keyboard = make_movie_keyboard(movies)

&#x20;   if not keyboard.keyboard:
&#x20;       text = "❌ Movie ಸಿಗಲಿಲ್ಲ."

&#x20;       if group:
&#x20;           send_group_reply(message, text)
&#x20;       else:
&#x20;           send_auto_delete_message(chat_id, text)

&#x20;       return

&#x20;   result_text = (
&#x20;       f"🎬 {len(movies)} Movie result(s) ಸಿಕ್ಕಿವೆ.\n"
&#x20;       "ನಿಮಗೆ ಬೇಕಾದ Movie ಬಟನ್ ಒತ್ತಿ."
&#x20;   )

&#x20;   if group:
&#x20;       send_group_reply(
&#x20;           message,
&#x20;           result_text,
&#x20;           reply_markup=keyboard,
&#x20;           disable_web_page_preview=True,
&#x20;       )
&#x20;   else:
&#x20;       send_auto_delete_message(
&#x20;           chat_id,
&#x20;           result_text,
&#x20;           reply_markup=keyboard,
&#x20;           disable_web_page_preview=True,
&#x20;       )


\# ---------------- CHANNEL FILES ----------------

@bot.channel_post_handler(
&#x20;   content_types=["video", "document", "audio", "animation"]
)
def receive_channel_movie(message):

&#x20;   \# Log every new supported channel file before checking CHANNEL_IDS.
&#x20;   logging.info(
&#x20;       "CHANNEL POST RECEIVED: chat_id=%s type=%s message_id=%s",
&#x20;       message.chat.id,
&#x20;       message.content_type,
&#x20;       message.message_id
&#x20;   )

&#x20;   channel_id = str(message.chat.id)

&#x20;   if CHANNEL_IDS and channel_id not in CHANNEL_IDS:
&#x20;       logging.warning(
&#x20;           "CHANNEL POST IGNORED: channel_id=%s allowed_channel_ids=%s",
&#x20;           channel_id,
&#x20;           CHANNEL_IDS
&#x20;       )
&#x20;       return

&#x20;   file_id = None
&#x20;   file_type = None
&#x20;   file_name = None
&#x20;   file_size = None

&#x20;   if message.video:
&#x20;       file_id = message.video.file_id
&#x20;       file_type = "video"
&#x20;       file_name = getattr(message.video, "file_name", None)
&#x20;       file_size = getattr(message.video, "file_size", None)

&#x20;   elif message.document:
&#x20;       file_id = message.document.file_id
&#x20;       file_type = "document"
&#x20;       file_name = message.document.file_name
&#x20;       file_size = message.document.file_size

&#x20;   elif message.audio:
&#x20;       file_id = message.audio.file_id
&#x20;       file_type = "audio"
&#x20;       file_name = message.audio.file_name
&#x20;       file_size = message.audio.file_size

&#x20;   elif message.animation:
&#x20;       file_id = message.animation.file_id
&#x20;       file_type = "animation"
&#x20;       file_name = getattr(message.animation, "file_name", None)
&#x20;       file_size = getattr(message.animation, "file_size", None)

&#x20;   if not file_id:
&#x20;       logging.warning("CHANNEL POST HAS NO FILE ID")
&#x20;       return

&#x20;   source_title = message.caption or file_name or "Movie"

&#x20;   movie_name = clean_movie_name(source_title)
&#x20;   language = detect_language(source_title)
&#x20;   year = detect_year(source_title)
&#x20;   size_label = format_file_size(file_size)

&#x20;   stored_title = f"{movie_name} | {language} | {year} | {size_label}"

&#x20;   logging.info(
&#x20;       "CHANNEL FILE PROCESSING: title=%s type=%s",
&#x20;       stored_title,
&#x20;       file_type
&#x20;   )

&#x20;   if save_movie(stored_title, file_id, file_type):
&#x20;       logging.info("Channel movie indexed: %s", stored_title)
&#x20;   else:
&#x20;       logging.error("CHANNEL FILE NOT SAVED TO SUPABASE: %s", stored_title)


\# ---------------- GROUP SEARCH ----------------

@bot.message_handler(
&#x20;   func=lambda message: (
&#x20;       message.chat.type in ["group", "supergroup"]
&#x20;       and bool(message.text)
&#x20;       and not message.text.startswith("/")
&#x20;   ),
&#x20;   content_types=["text"],
)
def group_movie_search(message):
&#x20;   query = message.text.strip()

&#x20;   if len(re.sub(r"\s+", "", query)) < 3:
&#x20;       return

&#x20;   try:
&#x20;       send_search_results(message.chat.id, message, query, group=True)

&#x20;   except Exception:
&#x20;       logging.exception("Group movie search handler failed")
&#x20;       send_group_reply(message, "Search error. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ.")


\# ---------------- PRIVATE CHAT MOVIE SEARCH ----------------

@bot.message_handler(
&#x20;   func=lambda message: (
&#x20;       message.chat.type == "private"
&#x20;       and bool(message.text)
&#x20;       and not message.text.startswith("/")
&#x20;   ),
&#x20;   content_types=["text"],
)
def private_movie_search(message):
&#x20;   query = message.text.strip()

&#x20;   if len(re.sub(r"\s+", "", query)) < 3:
&#x20;       return

&#x20;   try:
&#x20;       send_search_results(message.chat.id, message, query, group=False)

&#x20;   except Exception:
&#x20;       logging.exception("Private movie search handler failed")

&#x20;       send_auto_delete_message(
&#x20;           message.chat.id,
&#x20;           "Search error. ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಪ್ರಯತ್ನಿಸಿ.",
&#x20;       )


\# ---------------- PRIVATE CHAT FILE SENDING ----------------

def send_movie(chat_id, movie_key):
&#x20;   movie = get_movie(movie_key)

&#x20;   if not movie:
&#x20;       bot.send_message(chat_id, "❌ Movie ಸಿಗಲಿಲ್ಲ. ಮತ್ತೆ Groupನಲ್ಲಿ ಹುಡುಕಿ.")
&#x20;       return

&#x20;   file_id = movie["file_id"]
&#x20;   file_type = movie["file_type"]

&#x20;   file_caption = (
&#x20;       "👇👇👇👇👇\n\n"
&#x20;       "📢 ಫಾರ್ವರ್ಡ್ ಮಾಡಿ, ಬೇಗ ಡೌನ್‌ಲೋಡ್ ಮಾಡಿಕೊಳ್ಳಿ!\n"
&#x20;       "⏳ ಬೋಟ್‌ನಲ್ಲಿ ಕೇವಲ 5 ನಿಮಿಷ ಮಾತ್ರ ಇರುತ್ತದೆ. ನಂತರ ಆಟೋಮೆಟಿಕ್ ಡಿಲೀಟ್ ಆಗುತ್ತದೆ.\n\n"
&#x20;       "📢 Forward it and download quickly!\n"
&#x20;       "⏳ Available in the bot for only 5 minutes. After that, it will be automatically deleted."
&#x20;   )

&#x20;   keyboard = InlineKeyboardMarkup(row_width=1)

&#x20;   keyboard.add(
&#x20;       InlineKeyboardButton(
&#x20;           "📢 Private Channel 1",
&#x20;           url="[https://t.me/+95rFGvWeWeUxYzU9](https://t.me/+95rFGvWeWeUxYzU9)"
&#x20;       ),
&#x20;       InlineKeyboardButton(
&#x20;           "📢 Private Channel 2",
&#x20;           url="[https://t.me/+d07mN9MUE_04OGQ1](https://t.me/+d07mN9MUE_04OGQ1)"
&#x20;       ),
&#x20;       InlineKeyboardButton(
&#x20;           "📢 Private Channel 3",
&#x20;           url="[https://t.me/+Ed-2z4Hs8thmMDll](https://t.me/+Ed-2z4Hs8thmMDll)"
&#x20;       ),
&#x20;       InlineKeyboardButton(
&#x20;           "🤝 Share Group Link 🔁",
&#x20;           url="[https://t.me/share/url?url=https%3A%2F%2Ft.me%2F%2BlHDgsmPc3LkwYjFl&text=Join%20movies%20group](https://t.me/share/url?url=https%3A%2F%2Ft.me%2F%2BlHDgsmPc3LkwYjFl\&text=Join%20movies%20group)",
&#x20;           style="success",
&#x20;       ),
&#x20;   )

&#x20;   try:
&#x20;       if file_type == "video":
&#x20;           sent = bot.send_video(
&#x20;               chat_id,
&#x20;               file_id,
&#x20;               caption=file_caption,
&#x20;               reply_markup=keyboard
&#x20;           )

&#x20;       elif file_type == "audio":
&#x20;           sent = bot.send_audio(
&#x20;               chat_id,
&#x20;               file_id,
&#x20;               caption=file_caption,
&#x20;               reply_markup=keyboard
&#x20;           )

&#x20;       elif file_type == "animation":
&#x20;           sent = bot.send_animation(
&#x20;               chat_id,
&#x20;               file_id,
&#x20;               caption=file_caption,
&#x20;               reply_markup=keyboard
&#x20;           )

&#x20;       else:
&#x20;           sent = bot.send_document(
&#x20;               chat_id,
&#x20;               file_id,
&#x20;               caption=file_caption,
&#x20;               reply_markup=keyboard
&#x20;           )

&#x20;       delete_message_later(
&#x20;           sent.chat.id,
&#x20;           sent.message_id,
&#x20;           notify_chat_id=chat_id
&#x20;       )

&#x20;   except Exception:
&#x20;       logging.exception("File sending failed")
&#x20;       bot.send_message(chat_id, "ಫೈಲ್ ಕಳುಹಿಸಲು ಆಗಲಿಲ್ಲ. ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.")


\# ---------------- START COMMAND ----------------

@bot.message_handler(commands=["start"])
def start_command(message):
&#x20;   parts = message.text.split(maxsplit=1)

&#x20;   if len(parts) > 1:
&#x20;       payload = parts[1].strip()

&#x20;       if payload.startswith("m\_"):
&#x20;           send_movie(message.chat.id, payload[2:])
&#x20;           return

&#x20;   bot.send_message(
&#x20;       message.chat.id,
&#x20;       "ನಮಸ್ಕಾರ! 👋\n\n"
&#x20;       "ಇಲ್ಲಿ Movie ಹೆಸರು ಕಳುಹಿಸಿ.\n"
&#x20;       "ನಿಮಗೆ Movie ಬಟನ್‌ಗಳು ಬರುತ್ತವೆ. ಬೇಕಾದ Movie ಬಟನ್ ಒತ್ತಿ."
&#x20;   )


\# ---------------- WEBHOOK / RENDER ----------------

@app.route("/", methods=["GET"])
def home():
&#x20;   return "Movie Bot is running!", 200


WEBHOOK_SECRET = hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:40]


@app.route(f"/telegram/{WEBHOOK_SECRET}", methods=["POST"])
def telegram_webhook():
&#x20;   supplied_secret = request.headers.get(
&#x20;       "X-Telegram-Bot-Api-Secret-Token",
&#x20;       ""
&#x20;   )

&#x20;   if supplied_secret != WEBHOOK_SECRET:
&#x20;       return "Unauthorized", 403

&#x20;   try:
&#x20;       update = telebot.types.Update.de_json(
&#x20;           request.get_data().decode("utf-8")
&#x20;       )

&#x20;       bot.process_new_updates([update])
&#x20;       return "OK", 200

&#x20;   except Exception:
&#x20;       logging.exception("Webhook error")
&#x20;       return "Error", 500


\# ---------------- REGISTER WEBHOOK ----------------

RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")

if RENDER_URL:
&#x20;   try:
&#x20;       bot.set_webhook(
&#x20;           url=f"{RENDER_URL}/telegram/{WEBHOOK_SECRET}",
&#x20;           secret_token=WEBHOOK_SECRET,
&#x20;           allowed_updates=["message", "channel_post", "callback_query"],
&#x20;       )

&#x20;       logging.info("Telegram webhook registered")

&#x20;   except Exception:
&#x20;       logging.exception("Webhook registration failed")
