
import os
import secrets
import telebot
from flask import Flask, request
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = int(os.environ["CHANNEL_ID"])
RENDER_URL = os.environ["RENDER_EXTERNAL_URL"].rstrip("/")

bot = telebot.TeleBot(TOKEN, threaded=False)
app = Flask(__name__)

movies = []
search_sessions = {}

PAGE_SIZE = 5


def get_movie_info(message):
    title = message.caption or message.text or ""
    file_id = None
    file_type = None

    if message.document:
        file_id = message.document.file_id
        file_type = "document"
        title += " " + (message.document.file_name or "")

    elif message.video:
        file_id = message.video.file_id
        file_type = "video"
        title += " " + (message.video.file_name or "")

    return title.strip(), file_id, file_type


def save_movie(message):
    title, file_id, file_type = get_movie_info(message)

    if not file_id:
        return False

    # Avoid duplicate files
    if any(m["file_id"] == file_id for m in movies):
        return True

    movies.append({
        "title": title or "Movie",
        "file_id": file_id,
        "type": file_type
    })

    return True


@bot.message_handler(commands=["start"])
def start(message):
    bot.reply_to(
        message,
        "ನಮಸ್ಕಾರ! 🎬 Movie Bot ಸ್ವಾಗತ!\n"
        "Group‌ನಲ್ಲಿ Movie ಹೆಸರು ಕಳುಹಿಸಿ.\n"
        "Send a movie name to search."
    )


# Save new movies from channel
@bot.channel_post_handler(content_types=["document", "video"])
def channel_movie(message):
    if message.chat.id == CHANNEL_ID:
        save_movie(message)


# Import old movies by forwarding to bot private chat
@bot.message_handler(
    content_types=["document", "video"],
    func=lambda m: m.chat.type == "private"
)
def import_movie(message):
    if save_movie(message):
        bot.reply_to(message, "Movie Saved Successfully! ✅")


def make_keyboard(token, page):
    results = search_sessions[token]["results"]
    total_pages = (len(results) + PAGE_SIZE - 1) // PAGE_SIZE

    start = page * PAGE_SIZE
    end = start + PAGE_SIZE

    keyboard = InlineKeyboardMarkup(row_width=1)

    for position in range(start, min(end, len(results))):
        movie_index = results[position]
        movie = movies[movie_index]

        name = movie["title"]
        if len(name) > 55:
            name = name[:52] + "..."

        keyboard.add(
            InlineKeyboardButton(
                text=f"🎬 {name}",
                callback_data=f"get:{token}:{position}"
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
    keyboard.row(
        InlineKeyboardButton(
            "📩 Open Bot / Start",
            url="https://t.me/Search_48hours_bot"
        )
    )
    return keyboard


def search_movie(chat_id, query):
    query = query.strip().lower()

    if not query:
        return

    results = [
        i for i, movie in enumerate(movies)
        if query in movie["title"].lower()
    ]

    if not results:
        bot.send_message(
            chat_id,
            "Movie ಸಿಗಲಿಲ್ಲ 😔\n"
            "Movie Not Found."
        )
        return

    token = secrets.token_hex(3)

    search_sessions[token] = {
        "results": results
    }

    total_pages = (len(results) + PAGE_SIZE - 1) // PAGE_SIZE

    text = (
        f"🎬 Search Results: {query}\n"
        f"Total Movies: {len(results)}\n"
        f"Page: 1/{total_pages}\n\n"
        "ನಿಮ್ಮ Movie ಆಯ್ಕೆಮಾಡಿ 👇"
    )

    bot.send_message(
        chat_id,
        text,
        reply_markup=make_keyboard(token, 0)
    )


# Search using /movie command
@bot.message_handler(commands=["movie"])
def movie_command(message):
    query = message.text.replace("/movie", "", 1).strip()
    search_movie(message.chat.id, query)


# Search by typing movie name in group
@bot.message_handler(
    func=lambda m:
    m.chat.type in ["group", "supergroup"]
    and bool(m.text)
    and not m.text.startswith("/")
)
def group_search(message):
    search_movie(message.chat.id, message.text)


# Pagination buttons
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

        results = search_sessions[token]["results"]
        total_pages = (len(results) + PAGE_SIZE - 1) // PAGE_SIZE

        if page < 0 or page >= total_pages:
            return

        text = (
            f"🎬 Search Results\n"
            f"Total Movies: {len(results)}\n"
            f"Page: {page + 1}/{total_pages}\n\n"
            "ನಿಮ್ಮ Movie ಆಯ್ಕೆಮಾಡಿ 👇"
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


# Send selected movie
@bot.callback_query_handler(
    func=lambda c: c.data and c.data.startswith("get:")
)
def movie_callback(call):
    try:
        _, token, position = call.data.split(":")
        position = int(position)

        if token not in search_sessions:
            bot.answer_callback_query(
                call.id,
                "Search expired. Search again."
            )
            return

        results = search_sessions[token]["results"]

        if position < 0 or position >= len(results):
            return

        movie = movies[results[position]]

        bot.answer_callback_query(call.id, "Sending Movie... 🎬")

        if movie["type"] == "document":
            bot.send_document(
                call.from_user.id,
                movie["file_id"]
            )
        else:
            bot.send_video(
                call.from_user.id,
                movie["file_id"]
            )

    except Exception as e:
        print("Movie send error:", e)
        bot.answer_callback_query(call.id, "Movie send failed!")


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
