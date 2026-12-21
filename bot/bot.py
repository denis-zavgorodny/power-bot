import signal
import telebot
import time
from telebot import types
import requests
from dotenv import dotenv_values
from sqlalchemy.orm import sessionmaker
from threading import Event, Thread

from broadcast import Broadcaster, create_tables
from configuration import is_maintenance_mode, enable_maintenance_mode, disable_maintenance_mode
from db import engine, subscribe, get_all_subscribers, get_subscriber, unsubscribe
from logger import get_logger

from pooling import pooling_status, parse_power_state, STATE_ON, STATE_UNKNOWN, STATUS_REQUEST_TIMEOUT
from text_messages import GREATING_TEXT, ELECTRICITY_OK, ELECTRICITY_FAIL, ELECTRICITY_UNKNOWN, ELECTRICITY_NO_CONNECTION, THANKS_FOR_SUBSCRIPTION, \
    YOU_HAVE_SUBSCRIBED, SUBSCRIPTION_WITH_ERROR, UNSIBSCRIBE_MESSAGE, UNSIBSCRIBE_MESSAGE_NO_USER, ELECTRICITY_BACK, \
    ELECTRICITY_GONE, MAINTENANCE_MODE_ON, MAINTENANCE_MODE_SET_ON, MAINTENANCE_MODE_OFF, MAINTENANCE_MODE_SET_OFF, BOT_DEFAULT_ERROR_MESSAGE

logger = get_logger()

config = dotenv_values(".env")
bot = telebot.TeleBot(config.get("BOT_TOKEN"))

# Notifications are recorded in bot.db before they are sent, so a restart in
# the middle of one finishes it instead of repeating or dropping it.
create_tables(engine)
broadcaster = Broadcaster(sessionmaker(bind=engine),
                          send=lambda chat_id, text: bot.send_message(chat_id, text))

# Set by SIGTERM/SIGINT: the polling loop ends after the broadcast in progress.
stop_event = Event()
# bot.delete_my_commands()

GET_STATUS_BUTTON = {"text": "Що по світлу?", "code": "1"}
SUBSCRIBE_BUTTON = {"text": "Підписатись", "code": "2"}
UNSUBSCRIBE_BUTTON = {"text": "Відписатись", "code": "3"}


def get_markup(chat_id):
    # subscription = get_subscriber(chat_id)

    first_button = types.InlineKeyboardButton(text=GET_STATUS_BUTTON["text"], callback_data=GET_STATUS_BUTTON["code"])

    # if subscription is None:
    #     second_button = types.InlineKeyboardButton(text=SUBSCRIBE_BUTTON["text"], callback_data=SUBSCRIBE_BUTTON["code"])
    # else:
    #     second_button = types.InlineKeyboardButton(text=UNSUBSCRIBE_BUTTON["text"], callback_data=UNSUBSCRIBE_BUTTON["code"])

    markup = types.InlineKeyboardMarkup()
    markup.row(first_button)

    return markup


@bot.message_handler(commands=['start', 'help'])
def send_welcome(message):
    chat_id = message.chat.id

    bot.reply_to(message, GREATING_TEXT, reply_markup=get_markup(chat_id))


@bot.message_handler(commands=['menu'])
def send_menu(message):
    chat_id = message.chat.id

    bot.reply_to(message, "Чим я можу допомогти?", reply_markup=get_markup(chat_id))


@bot.message_handler(commands=['status'])
def send_status(message):
    bot.reply_to(message, get_status())


@bot.message_handler(commands=['subscribe'])
def send_subscribe(message):
    bot.reply_to(message, subscribe_user(message))


@bot.message_handler(commands=['unsubscribe'])
def send_unsubscribe(message):
    bot.reply_to(message, unsubscribe_user(message))


@bot.message_handler(commands=['maintenance'])
def maintenance_mode(message):
    bot.reply_to(message, print_maintenance_mode(message))


@bot.message_handler(commands=['maintenance_on'])
def maintenance_mode(message):
    bot.reply_to(message, set_maintenance_mode_on(message))


@bot.message_handler(commands=['maintenance_off'])
def maintenance_mode(message):
    bot.reply_to(message, set_maintenance_mode_off(message))

@bot.callback_query_handler(func=lambda call: True)
def handle_query(call):
    if call.data == GET_STATUS_BUTTON["code"]:
        bot.send_message(call.message.chat.id, get_status())
    elif call.data == SUBSCRIBE_BUTTON["code"]:
        text = subscribe_user(call.message)
        bot.send_message(call.message.chat.id, text)
    elif call.data == UNSUBSCRIBE_BUTTON["code"]:
        text = unsubscribe_user(call.message)
        bot.send_message(call.message.chat.id, text)

    bot.answer_callback_query(call.id)  # Acknowledge the callback query

@bot.message_handler(commands=['ping'])
def send_welcome(message):
    notify(False)


def get_status():
    try:
        # A timeout keeps a stalled request from holding one of the bot's
        # two handler threads forever.
        response = requests.get(config.get("GET_STATUS_ENDPOINT"), timeout=STATUS_REQUEST_TIMEOUT)
        res = response.json()

        message = res.get("message")
        if message is None:
            message = ""

        state = parse_power_state(res)

        if state == STATE_UNKNOWN:
            return ELECTRICITY_NO_CONNECTION
        elif state == STATE_ON:
            return ELECTRICITY_OK.format(message)
        else:
            return ELECTRICITY_FAIL.format(message)

    except Exception as e:
        logger.error(f"Get status request failed: {e}")
        return ELECTRICITY_UNKNOWN


def subscribe_user(message):
    chat_id = message.chat.id
    try:
        chat_id = message.chat.id
        username = message.from_user.username

        subscription = get_subscriber(chat_id)

        if subscription is None:
            subscribe(chat_id, username)
            return THANKS_FOR_SUBSCRIPTION
        else:
            return YOU_HAVE_SUBSCRIBED
    except Exception as e:
        logger.error(f"Subscribe request failed for chat_id #{chat_id}: {e}")
        return SUBSCRIPTION_WITH_ERROR


def unsubscribe_user(message):
    chat_id = message.chat.id

    try:
        if unsubscribe(chat_id):
            return UNSIBSCRIBE_MESSAGE
        else:
            return UNSIBSCRIBE_MESSAGE_NO_USER
    except Exception as e:
        logger.error(f"Unsubscribe request failed for chat_id #{chat_id}: {e}")


def set_maintenance_mode(message):
    chat_id = message.chat.id

    try:
        if is_maintenance_mode():
            return MAINTENANCE_MODE_ON
        else:
            enable_maintenance_mode()
            return MAINTENANCE_MODE_OFF
    except Exception as e:
        logger.error(f"Set maintenance mode request failed for chat_id #{chat_id}: {e}")
        return BOT_DEFAULT_ERROR_MESSAGE


def print_maintenance_mode(message):
    chat_id = message.chat.id

    try:
        if is_maintenance_mode():
            return MAINTENANCE_MODE_ON
        else:
            return MAINTENANCE_MODE_OFF
    except Exception as e:
        logger.error(f"Set maintenance mode request failed for chat_id #{chat_id}: {e}")
        return BOT_DEFAULT_ERROR_MESSAGE


def set_maintenance_mode_on(message):
    chat_id = message.chat.id

    try:
        if is_maintenance_mode():
            return MAINTENANCE_MODE_ON
        else:
            enable_maintenance_mode()
            return MAINTENANCE_MODE_SET_ON
    except Exception as e:
        logger.error(f"Set maintenance mode request failed for chat_id #{chat_id}: {e}")
        return BOT_DEFAULT_ERROR_MESSAGE


def set_maintenance_mode_off(message):
    chat_id = message.chat.id

    logger.error(f"is_maintenance_mode() #{is_maintenance_mode()}")
    try:
        if is_maintenance_mode():
            disable_maintenance_mode()
            return MAINTENANCE_MODE_SET_OFF
        else:
            return MAINTENANCE_MODE_OFF
    except Exception as e:
        logger.error(f"Set maintenance mode request failed for chat_id #{chat_id}: {e}")
        return BOT_DEFAULT_ERROR_MESSAGE


def notify(has_electricity: bool):
    message = ELECTRICITY_BACK if has_electricity is True else ELECTRICITY_GONE

    if is_maintenance_mode():
        logger.info(f"Notification is not sent. Maintenance mode is active")
        return

    chat_ids = [user.chat_id for user in get_all_subscribers()]
    broadcaster.broadcast(message, chat_ids)


def request_stop(signum, frame):
    logger.info(f"Signal {signum} received: stopping after the current broadcast")
    stop_event.set()


# Start the bot polling in a separate thread
def start_bot():
    # infinity_polling restarts polling after any error (polling(non_stop=True)
    # can stop on some); timeouts are seconds for Telegram's long polling.
    bot.infinity_polling(timeout=20, long_polling_timeout=20)


if __name__ == '__main__':
    # systemd stops the service with SIGTERM; finish a broadcast first.
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    # Start the bot in a separate thread
    bot_thread = Thread(target=start_bot, daemon=True)
    bot_thread.start()
    logger.info("Bot started")

    broadcaster.resume_unfinished()
    pooling_status(config.get("GET_STATUS_ENDPOINT"), notify, stop_event=stop_event)

    bot.stop_polling()
    logger.info("Bot stopped")
