import os
import telebot

TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]

bot = telebot.TeleBot(TOKEN)

@bot.message_handler(func=lambda m: True)
def search_movie(message):
    query = message.text.strip().replace("/movie", "").strip()

    if not query:
        bot.reply_to(message, "ಸಿನಿಮಾ ಹೆಸರು ಕಳುಹಿಸಿ.")
        return

    bot.reply_to(message, "ಹುಡುಕುತ್ತಿದ್ದೇನೆ: " + query)

bot.infinity_polling() 
