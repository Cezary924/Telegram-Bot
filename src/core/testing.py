import os
from dataclasses import dataclass

import telebot
from telebot.apihelper import ApiTelegramException

from core.context import file_senders
from core.db.storage import Storage
from core.utils import not_none

__all__ = ["FakeBot", "SentFile", "SentMessage", "make_callback", "make_message", "make_storage",
           "not_none", "printed", "reachable_date"]


def printed(capsys) -> str:
    return capsys.readouterr().out


def make_storage() -> Storage:
    return Storage(":memory:")


# Telegram marks a message the bot can no longer reach by dating it 0, and telebot turns
# such a message into InaccessibleMessage - so a reachable fake needs any real timestamp.
# This one is the first commit of this repository, 2023-04-14 13:15:48 +02:00.
reachable_date = 1681470948


def make_message(text: str, user_id: int = 1, message_id: int = 100,
                 language_code: str = "en", forward_from: int | None = None,
                 is_forwarded: bool = False, media: dict | None = None) -> telebot.types.Message:
    payload: dict = {
        'message_id': message_id,
        'from': {'id': user_id, 'is_bot': False, 'first_name': "First", 'last_name': "Last",
                 'username': "username", 'language_code': language_code},
        'chat': {'id': user_id, 'type': "private", 'first_name': "First"},
        'date': reachable_date}
    if media is None:
        payload['text'] = text
    else:
        payload.update(media)
        if text:
            payload['caption'] = text
    if forward_from is not None:
        payload['forward_origin'] = {
            'type': "user", 'date': reachable_date,
            'sender_user': {'id': forward_from, 'is_bot': False, 'first_name': "Someone"}}
    if forward_from is None and is_forwarded:
        payload['forward_origin'] = {'type': "hidden_user", 'date': reachable_date,
                                     'sender_user_name': "Someone"}
    return telebot.types.Message.de_json(payload)


def make_callback(data: str, user_id: int = 1, message_id: int = 100,
                  is_reachable: bool = True, language_code: str = "en") -> telebot.types.CallbackQuery:
    return telebot.types.CallbackQuery.de_json({
        'id': "1",
        'from': {'id': user_id, 'is_bot': False, 'first_name': "First", 'username': "username",
                 'language_code': language_code},
        'message': {'message_id': message_id, 'from': {'id': 9, 'is_bot': True, 'first_name': "Bot"},
                    'chat': {'id': user_id, 'type': "private"},
                    'date': reachable_date if is_reachable else 0, 'text': "screen"},
        'chat_instance': "x", 'data': data})


@dataclass
class SentMessage:
    chat_id: int
    text: str
    message_id: int
    parse_mode: str | None = None
    markup: telebot.types.InlineKeyboardMarkup | None = None
    is_silent: bool = False
    photo: bytes | None = None

    @property
    def buttons(self) -> list[tuple[str, str | None]]:
        if self.markup is None:
            return []
        return [(button.text, button.callback_data)
                for row in self.markup.keyboard for button in row]


@dataclass
class SentFile:
    chat_id: int
    kind: str
    name: str
    caption: str | None = None
    is_silent: bool = False
    data: bytes = b""


def file_recorder(kind: str):
    def send(self, chat_id: int, file, caption: str | None = None,
             disable_notification: bool = False) -> telebot.types.Message:
        self.files.append(SentFile(chat_id, kind, os.path.basename(getattr(file, 'name', "")),
                                   caption, disable_notification, file.read()))
        self._message_id += 1
        return make_message("", chat_id, self._message_id)

    return send


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[SentMessage] = []
        self.files: list[SentFile] = []
        self.albums: list[list[str]] = []
        self.edited: list[SentMessage] = []
        self.shown: list[SentMessage] = []
        self.deleted: list[tuple[int, int]] = []
        self.unbuttoned: list[tuple[int, int]] = []
        self.answered: list[tuple[str, str | None]] = []
        self.commands: dict[str, list[str]] = {}
        self.downloads: dict[str, bytes] = {}
        self.is_polling = True
        self._message_id = 1000

    def send_message(self, chat_id: int, text: str, parse_mode: str | None = None,
                     reply_markup=None, disable_notification: bool = False) -> telebot.types.Message:
        self._message_id += 1
        message = SentMessage(chat_id, text, self._message_id, parse_mode, reply_markup,
                              disable_notification)
        self.sent.append(message)
        self.shown.append(message)
        return make_message(text, chat_id, self._message_id)

    def send_photo(self, chat_id: int, photo, caption: str | None = None, disable_notification: bool = False,
                   parse_mode: str | None = None, reply_markup=None) -> telebot.types.Message:
        if not isinstance(photo, bytes):
            return file_recorder("photo")(self, chat_id, photo, caption, disable_notification)
        self._message_id += 1
        message = SentMessage(chat_id, caption or "", self._message_id, parse_mode, reply_markup,
                              disable_notification, photo)
        self.sent.append(message)
        self.shown.append(message)
        return make_message(caption or "", chat_id, self._message_id)

    def edit_message_text(self, text: str, chat_id: int, message_id: int,
                          parse_mode: str | None = None, reply_markup=None) -> None:
        if any(sent.message_id == message_id and sent.photo is not None for sent in self.sent):
            raise ApiTelegramException("editMessageText", "", {
                'error_code': 400, 'description': "Bad Request: there is no text in the message to edit"})
        message = SentMessage(chat_id, text, message_id, parse_mode, reply_markup)
        self.edited.append(message)
        self.shown.append(message)

    def delete_message(self, chat_id: int, message_id: int) -> None:
        self.deleted.append((chat_id, message_id))

    def edit_message_reply_markup(self, chat_id: int, message_id: int, reply_markup=None) -> None:
        if reply_markup is None:
            self.unbuttoned.append((chat_id, message_id))

    def get_file(self, file_id: str) -> telebot.types.File:
        if file_id not in self.downloads:
            raise ApiTelegramException("getFile", "", {'error_code': 400, 'description': "file not found"})
        return telebot.types.File(file_id, file_id, len(self.downloads[file_id]), "files/" + file_id)

    def download_file(self, file_path: str) -> bytes:
        return self.downloads[file_path.removeprefix("files/")]

    def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> None:
        self.answered.append((callback_query_id, text))

    def set_my_commands(self, commands, language_code: str | None = None) -> None:
        self.commands[language_code or ""] = [command.command for command in commands]

    def stop_polling(self) -> None:
        self.is_polling = False

    @property
    def last(self) -> SentMessage:
        return self.shown[-1]

    def texts(self) -> list[str]:
        return [message.text for message in self.sent]

    def send_media_group(self, chat_id: int, media: list) -> list[telebot.types.Message]:
        self.albums.append([os.path.basename(getattr(one.media.file, 'name', "")) for one in media])
        sent = []
        for _ in media:
            self._message_id += 1
            sent.append(make_message("", chat_id, self._message_id))
        return sent

    def clear(self) -> None:
        self.albums.clear()
        self.sent.clear()
        self.shown.clear()
        self.files.clear()
        self.edited.clear()
        self.deleted.clear()
        self.unbuttoned.clear()
        self.answered.clear()


for file_kind, sender_name in file_senders.items():
    if not hasattr(FakeBot, sender_name):
        setattr(FakeBot, sender_name, file_recorder(file_kind))
