
import os
import telebot
from flask import Flask, request

TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = int(os.environ["CHANNEL_ID"])
RENDER_URL = os.environ["RENDER_EXTERNAL_URL"].rstrip("/")

bot = telebot.TeleBot(TOKEN, threaded=False)
app = Flask(__name__)

# Movie list
movies = []

def save_movie(message):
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

    if file_id and title.strip():
        movies.append({
            "title": title.lower(),
            "file_id": file_id,
            "type": file_type
        })

# Start
@bot.message_handler(commands=["start"])
def start(message):
    bot.reply_to(
        message,
        "ನಮಸ್ಕಾರ! 🎬 Movie Bot ಸ್ವಾಗತ!\n"
        "ಸಿನಿಮಾ ಹೆಸರು ಮಾತ್ರ ಕಳುಹಿಸಿ."
    )

# New movies from channel
@bot.channel_post_handler(
    content_types=["document", "video"]
)
def channel_movie(message):
    if message.chat.id == CHANNEL_ID:
        save_movie(message)

# Old movies forwarded to bot private chat
@bot.message_handler(
    content_types=["document", "video"],
    func=lambda m: m.chat.type == "private"
)
def import_movie(message):
    save_movie(message)
    bot.reply_to(message, "Movie ಉಳಿಸಲಾಗಿದೆ! ✅")

# Search movie
def search_movie(chat_id, query):
    query = query.strip().lower()

    if not query:
        return

    for movie in reversed(movies):
        if query in movie["title"]:
            if movie["type"] == "document":
                bot.send_document(chat_id, movie["file_id"])
            else:
                bot.send_video(chat_id, movie["file_id"])
            return

    bot.send_message(chat_id, "Movie ಸಿಗಲಿಲ್ಲ 😔")

# /movie command
@bot.message_handler(commands=["movie"])
def movie_command(message):
    query = message.text.replace("/movie", "", 1).strip()
    search_movie(message.chat.id, query)

# Group search by name only
@bot.message_handler(
    func=lambda m:
    m.chat.type in ["group", "supergroup"]
    and bool(m.text)
    and not m.text.startswith("/")
)
def group_search(message):
    search_movie(message.chat.id, message.text)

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
    allowed_updates=["message", "channel_post"]
)
