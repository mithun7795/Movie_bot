
import os
import secrets
import telebot
from flask import Flask, request
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = int(os.environ["CHANNEL_ID"])
RENDER_URL = os.environ["RENDER_EXTERNAL_URL"].rstrip("/")

BOT_USERNAME = "Search_48hours_bot"
PAGE_SIZE = 5

bot = telebot.TeleBot(TOKEN, threaded=False)
app = Flask(__name__)

movies = {}
search_sessions = {}


def get_movie_info(message):
    title = message.caption or message.text or ""
    file_id = None
    file_type = None
    filename = ""

    if message.document:
        file_id = message.document.file_id
        file_type = "document"
        filename = message.document.file_name or ""

    elif message.video:
        file_id = message.video.file_id
        file_type = "video"
        filename = message.video.file_name or ""

    title = (title + " " + filename).strip()

    return title or "Movie", file_id, file_type


def save_movie(message):
    title, file_id, file_type = get_movie_info(message)

    if not file_id:
        return False

    for movie in movies.values():
        if movie["file_id"] == file_id:
            return True

    movie_key = secrets.token_hex(5)

    movies[movie_key] = {
        "title": title,
        "file_id": file_id,
        "type": file_type
    }

    return True


def send_movie(chat_id, movie_key):
    movie = movies.get(movie_key)

    if not movie:
        bot.send_message(
            chat_id,
            "Movie ಸಿಗಲಿಲ್ಲ. Please search again."
        )
        return

    if movie["type"] == "document":
        bot.send_document(
            chat_id,
            movie["file_id"]
        )
    else:
        bot.send_video(
            chat_id,
            movie["file_id"]
        )


@bot.message_handler(commands=["start"])
def start(message):
    parts = message.text.split(maxsplit=1)

    if len(parts) > 1:
        payload = parts[1].strip()

        if payload.startswith("m_"):
            movie_key = payload[2:]
            send_movie(message.chat.id, movie_key)
            return

    bot.reply_to(
        message,
        "ನಮಸ್ಕಾರ! 🎬 Movie Bot ಸ್ವಾಗತ!\n\n"
        "ಗ್ರೂಪ್‌ನಲ್ಲಿ Movie ಆಯ್ಕೆಮಾಡಿ.\n"
        "ಅಥವಾ Movie ಹೆಸರು ಹುಡುಕಿ.\n\n"
        "Welcome to Movie Bot!"
    )


@bot.channel_post_handler(
    content_types=["document", "video"]
)
def channel_movie(message):
    if message.chat.id == CHANNEL_ID:
        save_movie(message)


@bot.message_handler(
    content_types=["document", "video"],
    func=lambda m: m.chat.type == "private"
)
def import_movie(message):
    if save_movie(message):
        bot.reply_to(
            message,
            "Movie Saved Successfully! ✅"
        )


def make_keyboard(token, page):
    results = search_sessions[token]
    total_pages = (len(results) + PAGE_SIZE - 1) // PAGE_SIZE

    start_index = page * PAGE_SIZE
    end_index = start_index + PAGE_SIZE

    keyboard = InlineKeyboardMarkup(row_width=1)

    for movie_key in results[start_index:end_index]:
        movie = movies.get(movie_key)

        if not movie:
            continue

        name = movie["title"]

        if len(name) > 50:
            name = name[:47] + "..."

        movie_url = (
            f"https://t.me/{BOT_USERNAME}"
            f"?start=m_{movie_key}"
        )

        keyboard.add(
            InlineKeyboardButton(
                text=f"🎬 {name}",
                url=movie_url
            )
        )

    navigation = []

    if page > 0:
        navigation.append(
            InlineKeyboardButton(
                "⬅️ Previous",
                callback_data=f"page:{token}:{page - 1}"
            )
        )

    if page < total_pages - 1:
        navigation.append(
            InlineKeyboardButton(
                "Next ➡️",
                callback_data=f"page:{token}:{page + 1}"
            )
        )

    if navigation:
        keyboard.row(*navigation)

    return keyboard


def search_movie(chat_id, query):
    query = query.strip().lower()

    if not query:
        return

    results = [
        key for key, movie in movies.items()
        if query in movie["title"].lower()
    ]

    if not results:
        bot.send_message(
            chat_id,
            "Movie ಸಿಗಲಿಲ್ಲ 😔\nMovie Not Found."
        )
        return

    token = secrets.token_hex(3)
    search_sessions[token] = results

    total_pages = (len(results) + PAGE_SIZE - 1) // PAGE_SIZE

    text = (
        f"🎬 Search Results: {query}\n"
        f"Total Movies: {len(results)}\n"
        f"Page: 1/{total_pages}\n\n"
        "Movie Button ಕ್ಲಿಕ್ ಮಾಡಿ 👇"
    )

    bot.send_message(
        chat_id,
        text,
        reply_markup=make_keyboard(token, 0)
    )


@bot.message_handler(commands=["movie"])
def movie_command(message):
    query = message.text.replace("/movie", "", 1).strip()
    search_movie(message.chat.id, query)


@bot.message_handler(
    func=lambda m:
    m.chat.type in ["group", "supergroup"]
    and bool(m.text)
    and not m.text.startswith("/")
)
def group_search(message):
    search_movie(message.chat.id, message.text)


@bot.callback_query_handler(
    func=lambda c: c.data and c.data.startswith("page:")
)
def page_callback(call):
    try:
        _, token, page = call.data.split(":")
        page = int(page)

        if token not in search_sessions:
            bot.answer_callback_query(
                call.id,
                "Search expired. Search again."
            )
            return

        results = search_sessions[token]
        total_pages = (len(results) + PAGE_SIZE - 1) // PAGE_SIZE

        if page < 0 or page >= total_pages:
            return

        text = (
            f"🎬 Search Results\n"
            f"Total Movies: {len(results)}\n"
            f"Page: {page + 1}/{total_pages}\n\n"
            "Movie Button ಕ್ಲಿಕ್ ಮಾಡಿ 👇"
        )

        bot.edit_message_text(
            text,
            call.message.chat.id,
            call.message.message_id,
            reply_markup=make_keyboard(token, page)
        )

        bot.answer_callback_query(call.id)

    except Exception as e:
        print("Page error:", e)
        bot.answer_callback_query(call.id, "Error!")


@app.route("/", methods=["GET"])
def home():
    return "Movie Bot Running!"


@app.route("/webhook", methods=["POST"])
def webhook():
    update = telebot.types.Update.de_json(
        request.get_data().decode("utf-8")
    )
    bot.process_new_updates([update])
    return "OK", 200


bot.set_webhook(
    url=RENDER_URL + "/webhook",
    allowed_updates=[
        "message",
        "channel_post",
        "callback_query"
    ]
)
