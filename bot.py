import os
import telebot
from flask import Flask, request

TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = int(os.environ["CHANNEL_ID"])
RENDER_URL = os.environ["RENDER_EXTERNAL_URL"]

bot = telebot.TeleBot(TOKEN, threaded=False)
app = Flask(__name__)
movies = []

@bot.message_handler(commands=["start"])
def start(message):
    bot.reply_to(message, "ನಮಸ್ಕಾರ! 🎬 Movie Bot ಸ್ವಾಗತ!")

@bot.channel_post_handler(func=lambda m: True)
def save_movie(message):
    title = message.text or message.caption or ""
    movies.append((message.message_id, title))

@bot.message_handler(commands=["movie"])
def search_movie(message):
    query = message.text.replace("/movie", "", 1).strip().lower()
    for msg_id, title in reversed(movies):
        if query and query in title.lower():
            bot.copy_message(message.chat.id, CHANNEL_ID, msg_id)
            return
    bot.reply_to(message, "Movie ಸಿಗಲಿಲ್ಲ 😔")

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

bot.set_webhook(RENDER_URL + "/webhook")
@bot.message_handler(func=lambda m: m.chat.type in ["group", "supergroup"] and bool(m.text) and not m.text.startswith("/"))
def group_search(message):
    query = message.text.strip().lower()
    for msg_id, title in reversed(movies):
        if query in title.lower():
            bot.copy_message(message.chat.id, CHANNEL_ID, msg_id)
            return
    bot.reply_to(message, "Movie ಸಿಗಲಿಲ್ಲ 😔")
