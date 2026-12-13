import base64
import json
import re
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from core.api import Button, Ctx, JobCtx, Module, Outcome, Role, User, View
from core.testing import make_callback, make_message, not_none, printed
from core.web import proxies
from modules.external.llm import module as llm

real_stream = llm.stream
whose = re.compile(r"^\[(?:The user|Użytkownik): [^\n]*]\n")
stamp = re.compile(r"^\[(?:Now it is|Teraz jest): [^\n\]]*]\n")
about = re.compile(r"^\[(?:What the modules know about the user|Co moduły wiedzą o użytkowniku):\n(.*?)]\n\n",
                   re.DOTALL)
other_modules = ("bmi", "bodytracker", "breathalyser", "calculator", "calories", "counter", "documents",
                 "drinktracker", "foodtracker", "saleseeker")


def unstamped(message: dict, clocks: list[str], contexts: list[str], users: list[str]) -> dict:
    content = message['content']
    if message['role'] != "user":
        return dict(message)
    text = content if isinstance(content, str) else content[0]['text']
    named = whose.match(text)
    if named is not None:
        users.append(named.group(0))
        text = text[named.end():]
    found = stamp.match(text)
    if found is None:
        return dict(message)
    clocks.append(found.group(0))
    rest = text[found.end():]
    known = about.match(rest)
    if known is not None:
        contexts.append(known.group(1))
        rest = rest[known.end():]
    return message | {'content': rest if isinstance(content, str) else [content[0] | {'text': rest}] + content[1:]}


class Model:
    def __init__(self):
        self.asked: list[list[dict]] = []
        self.systems: list[str] = []
        self.clocks: list[str] = []
        self.contexts: list[list[str]] = []
        self.users: list[str] = []
        self.raw: list[list[dict]] = []
        self.tools: list[list[dict] | None] = []
        self.thinking: list[bool] = []
        self.answer: list[tuple] = [("answer", "Hello there")]
        self.script: list[list[tuple]] = []
        self.error: Exception | None = None
        self.room: int | None = None

    def stream(self, _ctx, messages, thinking, tools=None):
        self.systems += [one['content'] for one in messages if one['role'] == "system"]
        self.raw.append([dict(one) for one in messages])
        self.contexts.append([])
        self.asked.append([unstamped(one, self.clocks, self.contexts[-1], self.users) for one in messages
                           if one['role'] != "system"])
        self.tools.append(tools)
        self.thinking.append(thinking)
        if self.error is not None:
            raise self.error
        if self.room is not None and len(self.asked[-1]) > self.room:
            raise llm.TooLong("Prompt is too long")
        yield from self.script.pop(0) if self.script else self.answer


@pytest.fixture
def model(monkeypatch) -> Model:
    fake = Model()
    monkeypatch.setattr(llm, "stream", fake.stream)
    return fake


def configure(app, monkeypatch, tokens: dict | None = None, **settings) -> None:
    def setting(name, default=None):
        value = settings.get(name, default)
        if value is None:
            raise KeyError(name)
        return value

    def token(name):
        if name not in (tokens or {}):
            raise KeyError(name)
        return (tokens or {})[name]

    monkeypatch.setattr(app.config, "setting", setting)
    monkeypatch.setattr(app.config, "token", token)
    monkeypatch.setattr(app.config, "has_token", lambda name: name in (tokens or {}))


@pytest.fixture
def chat(app, model, monkeypatch):
    configure(app, monkeypatch, llm_url="http://model.local/v1", llm_model="small")
    app.storage.access.allow(1, "llm", True)
    for name in other_modules:
        app.storage.access.allow(1, name, False)
    return app


def say(app, text: str, message_id: int = 100):
    app.router.handle_message(make_message(text, message_id=message_id))
    app.router.wait_for_tasks()


def press(app, data: str):
    sent = app.services.bot.sent
    app.router.handle_callback(make_callback(data, message_id=sent[-1].message_id) if sent else make_callback(data))
    app.router.wait_for_tasks()


def stored(app) -> list[tuple[int, str, str]]:
    return [(row['conversation'], row['role'], row['content']) for row in app.storage.database.query_all(
        "SELECT * FROM " + app.storage.for_module("llm").table("messages") + " ORDER BY id;")]


def answers(bot) -> list[str]:
    return [message.text for message in bot.sent if (message.chat_id, message.message_id) not in bot.deleted]


def loud(bot) -> list[str]:
    return [message.text for message in bot.sent if not message.is_silent]


def last_written(app, minutes: int) -> None:
    moment = (datetime.now() - timedelta(minutes=minutes)).isoformat(timespec="seconds")
    app.storage.module_state.set(1, "llm", "last_at", moment)


# ----- who may talk -----

def test_without_access_a_message_never_reaches_the_model(app, bot, model, monkeypatch):
    app.storage.access.allow(1, "llm", False)
    configure(app, monkeypatch, llm_url="http://model.local/v1")
    say(app, "hello")
    assert model.asked == []
    assert bot.last.text == "Sorry, I do not understand... 💔"


def test_without_access_the_command_offers_to_ask(app, bot, model):
    app.storage.access.allow(1, "llm", False)
    app.storage.users.set_role(1, Role.GUEST)
    say(app, "/llm")
    assert bot.last.text == "You do not have access to 🤖 Assistant yet 🔒"
    assert bot.last.buttons == [("🙋 Ask for access", "core:request:llm")]
    assert model.asked == []


@pytest.mark.parametrize("data", ["llm:fresh", "llm:pick:new:100", "llm:thinking:1", "core:settings:llm"])
def test_without_access_no_button_reaches_the_module(app, bot, model, data):
    app.storage.access.allow(1, "llm", False)
    app.storage.module_state.set(1, "llm", "pending.100", "hello")
    app.router.handle_callback(make_callback(data))
    app.router.wait_for_tasks()
    assert model.asked == []
    assert app.storage.module_state.get(1, "llm", "thinking") is None
    assert bot.last.text.startswith("You do not have access to")


def test_taking_access_away_stops_the_next_message(chat, bot, model):
    say(chat, "hello")
    chat.storage.access.allow(1, "llm", False)
    say(chat, "again")
    assert len(model.asked) == 1


def test_an_admin_talks_without_being_let_in(app, bot, model, monkeypatch):
    configure(app, monkeypatch, llm_url="http://model.local/v1")
    app.storage.users.set_role(1, Role.ADMIN)
    say(app, "hello")
    assert len(model.asked) == 1


def test_a_link_still_goes_to_the_downloader(chat, bot, model, monkeypatch):
    monkeypatch.setattr("modules.external.downloader.module.download", lambda _url, _path, _limit, _kind: [])
    say(chat, "https://example.com/watch")
    assert model.asked == []


# ----- answering -----

def test_a_quiet_status_gives_way_to_the_answer_in_a_new_message(chat, bot, model):
    say(chat, "hello")
    assert model.asked == [[{'role': "user", 'content': "hello"}]]
    status = bot.sent[0]
    assert status.is_silent and status.text == "🔍 Analyzing."
    assert bot.deleted == [(1, status.message_id)]
    assert answers(bot) == ["Hello there"]
    assert stored(chat) == [(1, "user", "hello"), (1, "assistant", "Hello there")]


def test_the_status_is_rewritten_when_it_cannot_be_deleted(chat, bot, model, monkeypatch):
    monkeypatch.setattr(Ctx, "remove", lambda *_args: False)
    say(chat, "hello")
    assert len(bot.sent) == 1 and bot.sent[0].is_silent
    assert bot.edited[-1].text == "Hello there"


def test_thinking_is_on_by_default_and_off_when_chosen(chat, bot, model):
    say(chat, "hello")
    chat.storage.module_state.set(1, "llm", "thinking", "0")
    say(chat, "again")
    assert model.thinking == [True, False]


def test_thinking_is_folded_below_the_answer(chat, bot, model):
    chat.storage.module_state.set(1, "llm", "thinking", "1")
    model.answer = [("thinking", "Two and <two>"), ("answer", "Four")]
    say(chat, "2+2?")
    assert bot.last.text == "Four\n<blockquote expandable>💭 Reasoning\nTwo and &lt;two&gt;</blockquote>"
    assert stored(chat)[-1] == (1, "assistant", "Four")


def test_a_long_answer_ends_with_the_thinking(chat, bot, model):
    chat.storage.module_state.set(1, "llm", "thinking", "1")
    words = ["word" + str(number) for number in range(800)]
    text = "\n\n".join(" ".join(words[start:start + 200]) for start in range(0, 800, 200))
    model.answer = [("thinking", "Counting."), ("answer", text)]
    say(chat, "count")
    parts = answers(bot)
    assert len(parts) > 1 and all("blockquote" not in part for part in parts[:-1])
    assert parts[0].startswith("word") and parts[-1].endswith("Counting.</blockquote>")


def test_thinking_keeps_quiet_about_the_instructions():
    thinking = ("The user asks about the weather. The system prompt says I must not show ids. I will answer briefly.\n"
                "- According to the instructions, dates only when asked.\n- Answer in Polish.\n\n"
                "Użytkownik pyta o pogodę. Zgodnie z instrukcjami nie podaję godziny. Odpowiem krótko.")
    assert llm.discreet(thinking) == ("The user asks about the weather. I will answer briefly.\n- Answer in Polish.\n\n"
                                      "Użytkownik pyta o pogodę. Odpowiem krótko.")


def test_shown_thinking_leaves_out_the_instructions(chat, bot, model):
    chat.storage.module_state.set(1, "llm", "thinking", "1")
    model.answer = [("thinking", "Adding up. The system prompt tells me to be brief."), ("answer", "Four")]
    say(chat, "2+2?")
    assert bot.last.text.startswith("Four\n") and bot.last.text.endswith("Adding up.</blockquote>")
    assert "prompt" not in bot.last.text
    model.answer = [("thinking", "My instructions say to be brief."), ("answer", "Four")]
    say(chat, "2+2?")
    assert bot.last.text == "Four"
    model.answer = [("thinking", "Looking at the instructions, I should be brief. [The user: First Last]"),
                    ("answer", "Four")]
    say(chat, "2+2?")
    assert bot.last.text == "Four"


def test_the_dots_move_while_the_model_is_silent(chat, bot, monkeypatch):
    analyzing = {"🔍 Analyzing.", "🔍 Analyzing..", "🔍 Analyzing..."}
    thinking = {"💭 Thinking.\n\n<i>hmm</i>", "💭 Thinking..\n\n<i>hmm</i>"}
    writing = {"✍️ Writing.\n\nFo", "✍️ Writing..\n\nFo"}

    def shown() -> set[str]:
        return {message.text for message in bot.edited}

    def until(texts: set[str]) -> None:
        deadline = time.monotonic() + 5
        while not texts <= shown() and time.monotonic() < deadline:
            time.sleep(0.005)

    def slow(_ctx, _messages, _thinking, _tools=None):
        until(analyzing)
        yield "thinking", "hmm"
        until(thinking)
        yield "answer", "Fo"
        until(writing)
        yield "answer", "ur"

    monkeypatch.setattr(llm, "stream", slow)
    monkeypatch.setattr(llm, "tick", 0.01)
    monkeypatch.setattr(llm, "edit_every", 0.01)
    say(chat, "2+2?")
    assert analyzing <= shown() and thinking <= shown() and writing <= shown()
    assert bot.last.text.startswith("Four\n<blockquote expandable>")


def test_text_before_a_search_stays_in_its_own_message(chat, bot, model):
    model.answer = [("answer", "Let me check."), ("tool", ""), ("tool", ""), ("answer", "Found it")]
    say(chat, "who was it?")
    assert [message.text for message in bot.shown[-2:]] == ["Let me check.", "Found it"]
    assert loud(bot) == ["Found it"]
    assert stored(chat)[-1] == (1, "assistant", "Let me check.\n\nFound it")


def test_a_search_before_any_text_keeps_one_message(chat, bot, model):
    model.answer = [("tool", ""), ("answer", "Found it")]
    say(chat, "who was it?")
    assert answers(bot) == ["Found it"]


def test_a_new_message_waits_for_the_search_while_it_runs(chat, bot, monkeypatch):
    def slow(_ctx, _messages, _thinking, _tools=None):
        yield "answer", "Let me check."
        yield "tool", ""
        time.sleep(0.1)
        yield "answer", "Found it"

    monkeypatch.setattr(llm, "stream", slow)
    monkeypatch.setattr(llm, "tick", 0.01)
    say(chat, "who was it?")
    shown = [message.text for message in bot.shown]
    assert answers(bot) == ["Let me check.", "Found it"]
    assert loud(bot) == ["Found it"]
    assert shown[shown.index("Let me check.") + 1].startswith("🔍 Analyzing.")
    assert shown[-1] == "Found it"


def test_thinking_around_a_search_is_parted_by_a_blank_line(chat, bot, model):
    chat.storage.module_state.set(1, "llm", "thinking", "1")
    model.answer = [("thinking", "First I search."), ("tool", ""), ("tool", ""), ("thinking", "Now I know."),
                    ("answer", "Four")]
    say(chat, "2+2?")
    assert len(answers(bot)) == 1
    assert bot.last.text.startswith("Four\n") and bot.last.text.endswith("First I search.\n\nNow I know.</blockquote>")


def test_a_long_answer_comes_in_several_messages(chat, bot, model):
    model.answer = [("answer", ("a" * 3000 + "\n\n") * 3)]
    say(chat, "write a lot")
    assert len(answers(bot)) == 3
    assert loud(bot) == answers(bot)[-1:]
    assert all(len(message.text) <= llm.message_limit for message in bot.shown)


def test_the_model_output_cannot_inject_markup(chat, bot, model):
    model.answer = [("answer", "<a href='x'>click</a> **bold** `code`")]
    say(chat, "hi")
    assert bot.last.text == "&lt;a href='x'&gt;click&lt;/a&gt; <b>bold</b> <code>code</code>"


def test_a_silent_model_is_reported_and_forgotten(chat, bot, model):
    model.error = requests.ConnectionError("refused")
    say(chat, "hello")
    assert bot.last.text == "The language model did not answer 💔"
    assert stored(chat) == [(1, "user", "hello")]


def test_an_empty_answer_is_reported(chat, bot, model):
    model.answer = [("thinking", "hmm")]
    say(chat, "hello")
    assert len(model.asked) == 2 and bot.last.text == "The language model returned nothing 🤷"


def test_without_an_address_the_model_is_not_asked(app, bot, model):
    app.storage.access.allow(1, "llm", True)
    say(app, "hello")
    assert bot.last.text.endswith("\n\nThe language model is not set up 🔧")
    assert model.asked == []


def test_a_second_message_waits_for_the_first_answer(chat, bot, model):
    llm.answering.add(1)
    try:
        say(chat, "hello")
    finally:
        llm.answering.discard(1)
    assert model.asked == []
    assert bot.last.text.endswith("\n\nI am still answering your previous message, please wait a moment ⏳")


# ----- media -----

def send(app, media: dict, caption: str = "", message_id: int = 100):
    app.router.handle_message(make_message(caption, message_id=message_id, media=media))
    app.router.wait_for_tasks()


def photo(file_id: str = "photo1", size: int = 100) -> dict:
    return {'photo': [{'file_id': file_id, 'file_unique_id': file_id, 'width': 90, 'height': 60, 'file_size': size}]}


def picture(data: bytes, mime: str = "image/jpeg") -> dict:
    return {'type': "image_url", 'image_url': {'url': "data:" + mime + ";base64," + base64.b64encode(data).decode()}}


def test_a_photo_goes_to_the_model_with_its_caption(chat, bot, model):
    bot.downloads["photo1"] = b"jpeg1"
    send(chat, photo(), "what is it?")
    assert model.asked[0][-1]['content'] == [{'type': "text", 'text': "[Photo]\nwhat is it?"}, picture(b"jpeg1")]
    assert answers(bot) == ["Hello there"]


def test_a_photo_is_kept_in_the_history_as_a_short_description(chat, bot, model):
    bot.downloads["photo1"] = b"jpeg1"
    send(chat, photo())
    asked_for = model.asked[1][0]['content']
    assert asked_for[0]['text'].startswith("Describe in one or two sentences what is in this picture")
    assert asked_for[1] == picture(b"jpeg1")
    assert stored(chat) == [(1, "user", "[Photo: Hello there]"), (1, "assistant", "Hello there")]


def test_the_next_message_sees_the_description_not_the_photo(chat, bot, model):
    bot.downloads["photo1"] = b"jpeg1"
    send(chat, photo(), "what is it?")
    say(chat, "and the colour?")
    assert model.asked[-1][0] == {'role': "user", 'content': "[Photo: Hello there]\nwhat is it?"}


def test_a_location_goes_as_words(chat, bot, model):
    send(chat, {'location': {'latitude': 51.15, 'longitude': 21.65}})
    assert model.asked == [[{'role': "user", 'content': "[Location: 51.15000, 21.65000]"}]]
    assert stored(chat)[0] == (1, "user", "[Location: 51.15000, 21.65000]")


def test_a_poll_goes_as_words(chat, bot, model):
    send(chat, {'poll': {'id': "1", 'question': "Tea?", 'type': "regular", 'total_voter_count': 0,
                         'is_closed': False, 'is_anonymous': True, 'allows_multiple_answers': False,
                         'options': [{'persistent_id': "1", 'text': "Yes", 'voter_count': 0},
                                     {'persistent_id': "2", 'text': "No", 'voter_count': 0}]}})
    assert model.asked[0][-1]['content'] == "[Poll: Tea?: Yes / No]"


def test_an_animated_sticker_goes_as_its_emoji(chat, bot, model):
    send(chat, {'sticker': {'file_id': "s1", 'file_unique_id': "s1", 'type': "regular", 'width': 512,
                            'height': 512, 'is_animated': True, 'is_video': False, 'emoji': "😀"}})
    assert model.asked[0][-1]['content'] == "[Sticker: 😀]"


def test_a_text_file_is_read_into_the_message(chat, bot, model):
    bot.downloads["doc1"] = "line one\nżółw".encode()
    send(chat, {'document': {'file_id': "doc1", 'file_unique_id': "doc1", 'file_name': "notes.txt",
                             'mime_type': "text/plain", 'file_size': 15}}, "sum it up")
    assert model.asked[0][-1]['content'] == "[File: notes.txt]\nline one\nżółw\nsum it up"
    assert len(model.asked) == 1


def test_a_file_it_cannot_read_is_refused(chat, bot, model):
    bot.downloads["doc1"] = b"%PDF-1.7\0\1\2"
    send(chat, {'document': {'file_id': "doc1", 'file_unique_id': "doc1", 'file_name': "a.pdf",
                             'mime_type': "application/pdf", 'file_size': 12}})
    assert answers(bot) == ["I cannot read this kind of file yet 🤷"]
    assert model.asked == [] and stored(chat) == []


def test_a_file_too_big_to_download_is_refused(chat, bot, model):
    send(chat, photo(size=21 * 1024 * 1024))
    assert answers(bot) == ["This file is too big - Telegram lets me download at most 20 MB 📦"]
    assert model.asked == []


def test_a_file_telegram_will_not_give_is_unreadable(chat, bot, model):
    send(chat, photo("missing"))
    assert answers(bot) == ["I could not read this message 💔"]
    assert model.asked == []


@pytest.mark.parametrize("media", [{'voice': {'file_id': "v1", 'file_unique_id': "v1", 'duration': 4}},
                                   {'audio': {'file_id': "a1", 'file_unique_id': "a1", 'duration': 4}},
                                   {'video': {'file_id': "v1", 'file_unique_id': "v1", 'width': 9, 'height': 6,
                                              'duration': 8}},
                                   {'video_note': {'file_id': "n1", 'file_unique_id': "n1", 'length': 9,
                                                   'duration': 8}}])
def test_voice_and_video_messages_get_the_usual_fallback(chat, bot, model, media):
    send(chat, media, "what is it?")
    assert answers(bot) == ["Sorry, I do not understand... 💔"]
    assert model.asked == [] and stored(chat) == []


@pytest.mark.parametrize("mime", ["video/mp4", "audio/mpeg"])
def test_a_video_or_sound_file_is_refused_before_it_is_downloaded(chat, bot, model, mime):
    send(chat, {'document': {'file_id': "doc1", 'file_unique_id': "doc1", 'file_name': "clip",
                             'mime_type': mime, 'file_size': 12}})
    assert answers(bot) == ["I cannot read this kind of file yet 🤷"]
    assert model.asked == [] and stored(chat) == []


def gif(file_id: str = "gif1") -> dict:
    return {'animation': {'file_id': file_id, 'file_unique_id': file_id, 'width': 9, 'height': 6, 'duration': 8}}


def test_a_gif_goes_as_frames(chat, bot, model, monkeypatch):
    bot.downloads["gif1"] = b"mp4"
    seen = []

    def convert(_ctx, data, arguments, output):
        seen.append((data, output, arguments))
        return [b"f1", b"f2"]

    monkeypatch.setattr(llm, "converted", convert)
    send(chat, gif())
    assert seen[0][:2] == (b"mp4", "frame%d.jpg") and "fps=4/8,scale='min(768,iw)':-2" in seen[0][2]
    assert model.asked[0][-1]['content'][1:] == [picture(b"f1"), picture(b"f2")]
    assert model.asked[1][0]['content'][0]['text'].startswith("Describe in one or two sentences what happens")


def test_a_conversion_that_fails_is_unreadable(chat, bot, model, monkeypatch):
    bot.downloads["gif1"] = b"mp4"
    failed = SimpleNamespace(returncode=1, stderr=b"bad data")
    monkeypatch.setattr(llm.subprocess, "run", lambda *_args, **_values: failed)
    send(chat, gif())
    assert answers(bot) == ["I could not read this message 💔"]
    assert model.asked == []


def test_a_conversion_without_ffmpeg_is_unreadable(chat, bot, model, monkeypatch):
    def missing(*_args, **_values):
        raise FileNotFoundError("ffmpeg")

    bot.downloads["gif1"] = b"mp4"
    monkeypatch.setattr(llm.subprocess, "run", missing)
    send(chat, gif())
    assert answers(bot) == ["I could not read this message 💔"]


def test_an_album_is_one_message(chat, bot, model, monkeypatch):
    monkeypatch.setattr(llm, "album_wait", 0.2)
    bot.downloads.update(photo1=b"jpeg1", photo2=b"jpeg2")
    for number, file_id in enumerate(["photo1", "photo2"]):
        chat.router.handle_message(make_message("both?" if number == 0 else "", message_id=100 + number,
                                                media=photo(file_id) | {'media_group_id': "g1"}))
    chat.router.wait_for_tasks()
    both = [{'type': "text", 'text': "[Photo]\nboth?\n[Photo]"}, picture(b"jpeg1"), picture(b"jpeg2")]
    assert model.asked[0][-1]['content'] == both
    assert len(answers(bot)) == 1


def test_the_biggest_album_fits_in_the_limit_of_tasks(chat, bot, model, monkeypatch):
    monkeypatch.setattr(llm, "album_wait", 0.5)
    for number in range(10):
        bot.downloads["photo" + str(number)] = b"jpeg"
        chat.router.handle_message(make_message("", message_id=100 + number,
                                                media=photo("photo" + str(number)) | {'media_group_id': "g1"}))
    chat.router.wait_for_tasks()
    assert model.asked[0][-1]['content'][1:] == [picture(b"jpeg")] * 10
    assert len(answers(bot)) == 1


def test_a_photo_waiting_for_the_choice_is_kept(chat, bot, model):
    bot.downloads["photo1"] = b"jpeg1"
    say(chat, "first")
    last_written(chat, 30)
    send(chat, photo(), "and this?", message_id=200)
    press(chat, "llm:pick:continue:200")
    assert model.asked[-2][-1]['content'] == [{'type': "text", 'text': "[Photo]\nand this?"}, picture(b"jpeg1")]


def test_a_text_waiting_from_before_still_works(chat, bot, model):
    say(chat, "first")
    chat.storage.module_state.set(1, "llm", "pending.200", "older")
    press(chat, "llm:pick:new:200")
    assert model.asked[-1] == [{'role': "user", 'content': "older"}]


# ----- conversations -----

def test_a_message_within_fifteen_minutes_carries_on(chat, bot, model):
    say(chat, "first")
    last_written(chat, 10)
    say(chat, "second")
    assert [one['content'] for one in model.asked[-1]] == ["first", "Hello there", "second"]


def test_after_an_hour_a_new_conversation_starts_on_its_own(chat, bot, model):
    say(chat, "first")
    last_written(chat, 61)
    say(chat, "second")
    assert model.asked[-1] == [{'role': "user", 'content': "second"}]
    assert stored(chat)[-1][0] == 2


def test_between_fifteen_minutes_and_an_hour_the_person_chooses(chat, bot, model):
    say(chat, "first")
    last_written(chat, 30)
    say(chat, "second", message_id=200)
    assert len(model.asked) == 1
    assert bot.last.text.endswith("Your last message was 30 minutes ago. "
                                  "Carry on with that conversation or start a new one?")
    assert [data for _, data in bot.last.buttons][:2] == ["llm:pick:continue:200", "llm:pick:new:200"]


def test_carrying_on_keeps_the_history(chat, bot, model):
    say(chat, "first")
    last_written(chat, 30)
    say(chat, "second", message_id=200)
    press(chat, "llm:pick:continue:200")
    assert [one['content'] for one in model.asked[-1]] == ["first", "Hello there", "second"]
    assert chat.storage.navigation.current(1) is None


def test_starting_anew_forgets_the_history(chat, bot, model):
    say(chat, "first")
    last_written(chat, 30)
    say(chat, "second", message_id=200)
    press(chat, "llm:pick:new:200")
    assert model.asked[-1] == [{'role': "user", 'content': "second"}]


def test_a_choice_is_used_only_once(chat, bot, model):
    say(chat, "first")
    last_written(chat, 30)
    say(chat, "second", message_id=200)
    choice = bot.last.message_id
    press(chat, "llm:pick:new:200")
    chat.router.handle_callback(make_callback("llm:pick:new:200", message_id=choice))
    chat.router.wait_for_tasks()
    assert len(model.asked) == 2


def keep(app, title: str, conversation: int | None = None) -> int:
    partner = Module(name="partner", requires=["llm"])
    return Ctx(app.services, partner, User(1, "First", "Last", "username", Role.GUEST, "en", True)).ask(
        "llm", "keep", title, conversation)


def test_a_conversation_with_work_open_carries_on_for_a_day(chat, bot, model):
    say(chat, "first")
    assert keep(chat, "Plan <5a>") == 1
    last_written(chat, 23 * 60)
    say(chat, "second")
    assert [one['content'] for one in model.asked[-1]] == ["first", "Hello there", "second"]
    last_written(chat, 25 * 60)
    say(chat, "third", message_id=200)
    assert bot.last.text.endswith("Back to <i>Plan &lt;5a&gt;</i> or start a new conversation?")
    press(chat, "llm:pick:new:200")
    assert model.asked[-1] == [{'role': "user", 'content': "third"}]
    last_written(chat, 61)
    say(chat, "fourth")
    assert model.asked[-1] == [{'role': "user", 'content': "fourth"}]


def test_a_module_brings_back_the_conversation_its_work_belongs_to(chat, model):
    say(chat, "first")
    keep(chat, "Plan")
    press(chat, "llm:fresh")
    say(chat, "second")
    assert keep(chat, "Plan", 1) == 1
    say(chat, "third")
    assert [one['content'] for one in model.asked[-1]] == ["first", "Hello there", "third"]


def test_work_whose_conversation_is_gone_gets_a_new_one(chat, model):
    say(chat, "first")
    press(chat, "llm:delete_confirmed:1")
    assert keep(chat, "Plan", 1) == 2
    say(chat, "second")
    assert model.asked[-1] == [{'role': "user", 'content': "second"}] and stored(chat)[-1][0] == 2


def test_the_new_conversation_button_starts_over(chat, bot, model):
    say(chat, "first")
    say(chat, "/llm")
    press(chat, "llm:fresh")
    say(chat, "second")
    assert model.asked[-1] == [{'role': "user", 'content': "second"}]


def test_the_history_is_cut_by_half_once_full_and_then_only_grows(chat, bot, model, monkeypatch):
    monkeypatch.setattr(llm, "history_characters", 45)
    for text in ["a" * 10, "b" * 10, "c" * 10, "d" * 10]:
        say(chat, text)
    assert [len(asked) for asked in model.asked] == [1, 3, 1, 3]
    assert [one['content'] for one in model.asked[-1]] == ["c" * 10, "Hello there", "d" * 10]


def test_the_history_is_cut_by_count_too(chat, bot, model, monkeypatch):
    monkeypatch.setattr(llm, "history_messages", 4)
    for text in ["a", "b", "c", "d"]:
        say(chat, text)
    assert [len(asked) for asked in model.asked] == [1, 3, 1, 3]


def test_a_resumed_conversation_gets_its_own_window(chat, bot, model, monkeypatch):
    monkeypatch.setattr(llm, "history_characters", 45)
    for text in ["a" * 10, "b" * 10, "c" * 10]:
        say(chat, text)
    press(chat, "llm:fresh")
    say(chat, "new")
    press(chat, "llm:resume:1")
    say(chat, "d" * 10)
    assert [one['content'] for one in model.asked[-1]] == ["c" * 10, "Hello there", "d" * 10]


def test_a_history_too_long_for_the_model_is_shortened(chat, bot, model, capsys):
    for text in ["a", "b", "c"]:
        say(chat, text)
    model.room = 4
    say(chat, "d")
    assert [[one['content'] for one in asked] for asked in model.asked[3:]] == [
        ["a", "Hello there", "b", "Hello there", "c", "Hello there", "d"], ["c", "Hello there", "d"]]
    assert model.raw[-1][0]['role'] == "system" and model.users[-1] == model.users[0]
    assert bot.last.text == "Hello there"
    assert "The history was shortened to 3: " in printed(capsys)
    model.room = None
    say(chat, "e")
    assert [one['content'] for one in model.asked[-1]] == ["c", "Hello there", "d", "Hello there", "e"]


def test_the_history_is_shortened_until_it_fits(chat, bot, model):
    for text in ["a", "b", "c"]:
        say(chat, text)
    model.room = 1
    say(chat, "d")
    assert [len(asked) for asked in model.asked[3:]] == [7, 3, 1]
    assert bot.last.text == "Hello there"


def test_what_the_tools_said_stays_when_the_history_is_shortened(chat, bot, model):
    say(chat, "a")
    model.script, model.room = [calls(("reminder_list", {})), [("answer", "Nothing set")]], 3
    say(chat, "b")
    assert [one['role'] for one in model.asked[-1]] == ["user", "assistant", "tool"]
    assert model.asked[-1][0]['content'] == "b" and bot.last.text == "Nothing set"


def test_what_the_tools_said_stays_when_the_history_is_shortened_twice(chat, bot, model, monkeypatch):
    for text in ["a", "b", "c"]:
        say(chat, text)
    model.script = [calls(("reminder_list", {})), [("answer", "Nothing set")]]

    def stream(*given):
        yield from model.stream(*given)
        model.room = 3

    monkeypatch.setattr(llm, "stream", stream)
    say(chat, "d")
    assert [len(asked) for asked in model.asked[3:]] == [7, 9, 5, 3]
    assert [one['role'] for one in model.asked[-1]] == ["user", "assistant", "tool"]


def test_the_context_comes_again_when_its_message_is_cut_off(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me")
    press(chat, "llm:confirm:" + pending_key(chat))
    say(chat, "a")
    say(chat, "b")
    model.room = 1
    say(chat, "c")
    assert len(model.asked[-1]) == 1 and "The next reminders" in model.contexts[-1][-1]


def test_a_message_too_long_for_the_model_says_so(chat, bot, model):
    model.room = 0
    say(chat, "a")
    assert len(model.asked) == 1
    assert bot.last.text == "This is too much text at once for the language model, shorten the message or start " \
                            "a new conversation 💔"


def test_a_message_too_long_for_the_model_leaves_the_conversation_as_it_was(chat, bot, model):
    for text in ["a", "b", "c"]:
        say(chat, text)
    before, model.room = stored(chat), 0
    say(chat, "far too long")
    assert [len(asked) for asked in model.asked[3:]] == [7, 3, 1] and stored(chat) == before
    model.room = None
    say(chat, "d")
    assert [one['content'] for one in model.asked[-1]] == ["a", "Hello there", "b", "Hello there", "c", "Hello there",
                                                           "d"]


def test_a_message_too_long_stays_once_something_was_done(chat, bot, model, monkeypatch):
    model.script = [calls(("reminder_list", {}))]

    def stream(*given):
        yield from model.stream(*given)
        model.room = 0

    monkeypatch.setattr(llm, "stream", stream)
    say(chat, "a")
    assert [role for _, role, _ in stored(chat)] == ["user", "action"]
    assert bot.last.text.startswith("This is too much text at once")


def test_an_answer_already_begun_is_not_asked_for_again(chat, bot, model, monkeypatch):
    say(chat, "a")
    asked = []

    def stream(_ctx, messages, *_):
        asked.append(messages)
        yield "answer", "Half"
        raise llm.TooLong("Prompt is too long")

    monkeypatch.setattr(llm, "stream", stream)
    say(chat, "b")
    assert len(asked) == 1 and bot.last.text.startswith("This is too much text at once")


def prefix_kept(before: list[dict], after: list[dict]) -> bool:
    return after[:len(before)] == before


def test_each_turn_starts_with_the_whole_previous_one(chat, bot, model):
    model.script = [[("answer", "One")], calls(("reminder_list", {})), [("answer", "Nothing set")],
                    calls(("reminder_add", {'content': "Results", 'date': tomorrow()})), [("answer", "Confirm")],
                    [("answer", "Three")], [("answer", "Four")]]
    for text in ["first", "what is set?", "remind me tomorrow"]:
        say(chat, text)
    press(chat, "llm:confirm:" + pending_key(chat))
    for text in ["next", "last"]:
        say(chat, text)
    turns = [model.raw[0], model.raw[2], model.raw[4], model.raw[5], model.raw[6]]
    assert all(prefix_kept(before, after) for before, after in zip(turns, turns[1:]))
    assert all(tools == model.tools[0] for tools in model.tools)


# ----- settings -----

def test_the_command_explains_and_leads_to_the_settings(chat, bot, model):
    say(chat, "/llm")
    assert "send me a message that has nothing to do with any of my commands 😊" in bot.last.text
    assert ("⚙️ Settings", "core:settings:llm") in bot.last.buttons


def test_thinking_is_switched_in_the_settings(chat, bot, model):
    say(chat, "/settings")
    press(chat, "core:settings:llm")
    assert "Thinking: <i>💭 With thinking</i>" in bot.last.text
    press(chat, "llm:thinking_mode")
    assert [data for _, data in bot.last.buttons][:2] == ["llm:thinking:0", "llm:thinking:1"]
    press(chat, "llm:thinking:0")
    assert "Thinking: <i>⚡ Without thinking</i>" in bot.last.text
    assert chat.storage.module_state.get(1, "llm", "thinking") == "0"


def test_an_unknown_thinking_choice_is_refused(chat, bot, model):
    say(chat, "/settings")
    press(chat, "core:settings:llm")
    press(chat, "llm:thinking:2")
    assert chat.storage.module_state.get(1, "llm", "thinking") is None


# ----- history -----

def add_conversation(app, number: int, text: str, days_ago: float = 0, user_id: int = 1) -> None:
    app.storage.users.save(user_id, "First", "Last", "user" + str(user_id))
    moment = (datetime.now() - timedelta(days=days_ago)).isoformat(timespec="seconds")
    for role, content in [("user", text), ("assistant", "Answer to " + text)]:
        app.storage.database.execute(
            "INSERT INTO " + app.storage.for_module("llm").table("messages") +
            " (user_id, conversation, role, content, created_at) VALUES (?, ?, ?, ?, ?);",
            (user_id, number, role, content, moment))


def conversations_of(app, user_id: int = 1) -> list[int]:
    return [row['conversation'] for row in app.storage.database.query_all(
        "SELECT DISTINCT conversation FROM " + app.storage.for_module("llm").table("messages") +
        " WHERE user_id = ? ORDER BY conversation;", (user_id,))]


def labels(bot) -> list[str]:
    return [text for text, _ in bot.last.buttons]


def forget_old(app) -> None:
    llm.forget_old(JobCtx(app.services, app.registry.get("llm")))


def test_the_menu_leads_to_the_history(chat, bot, model):
    say(chat, "/llm")
    assert ("📜 Conversation history", "llm:history") in bot.last.buttons


def test_an_empty_history_says_so(chat, bot, model):
    say(chat, "/llm")
    press(chat, "llm:history")
    assert "You have no conversations yet" in bot.last.text


def test_the_history_lists_conversations_newest_first(chat, bot, model):
    say(chat, "first question")
    say(chat, "/llm")
    press(chat, "llm:fresh")
    say(chat, "second question")
    say(chat, "/llm")
    press(chat, "llm:history")
    found = labels(bot)
    assert "second question" in found[0] and "first question" in found[1]
    assert bot.last.buttons[0][1] == "llm:one:2"
    assert "Page <i>1</i> of <i>1</i>, <i>2</i> in total" in bot.last.text


def test_a_long_first_question_is_shortened_on_its_button(chat, bot, model):
    add_conversation(chat, 1, "word " * 30)
    say(chat, "/llm")
    press(chat, "llm:history")
    assert labels(bot)[0].endswith("…") and len(labels(bot)[0]) < 70


def test_the_history_is_split_into_pages(chat, bot, model):
    for number in range(1, 11):
        add_conversation(chat, number, "question " + str(number))
    say(chat, "/llm")
    press(chat, "llm:history")
    assert len([data for _, data in bot.last.buttons if data.startswith("llm:one:")]) == 8
    press(chat, "llm:history:1")
    assert [data for _, data in bot.last.buttons if data.startswith("llm:one:")] == ["llm:one:2", "llm:one:1"]


def test_a_conversation_shows_what_it_was_about(chat, bot, model):
    say(chat, "hello")
    press(chat, "llm:one:1")
    assert "Messages: <i>2</i>" in bot.last.text
    assert "First question: <i>hello</i>" in bot.last.text
    assert [data for _, data in bot.last.buttons][:3] == ["llm:resume:1", "llm:export:1", "llm:delete:1"]


def test_the_first_question_cannot_inject_markup(chat, bot, model):
    add_conversation(chat, 1, "<b>bold</b> & co")
    press(chat, "llm:one:1")
    assert "&lt;b&gt;bold&lt;/b&gt; &amp; co" in bot.last.text


def test_resuming_carries_on_an_older_conversation(chat, bot, model):
    add_conversation(chat, 1, "old question", days_ago=3)
    add_conversation(chat, 2, "newer question", days_ago=1)
    press(chat, "llm:resume:1")
    assert "Back to this conversation" in bot.last.text
    say(chat, "more")
    assert [one['content'] for one in model.asked[-1]] == ["old question", "Answer to old question", "more"]
    assert conversations_of(chat) == [1, 2]


def test_a_new_conversation_after_resuming_takes_a_new_number(chat, bot, model):
    add_conversation(chat, 1, "old question", days_ago=3)
    add_conversation(chat, 2, "newer question", days_ago=1)
    press(chat, "llm:resume:1")
    press(chat, "llm:fresh")
    say(chat, "brand new")
    assert model.asked[-1] == [{'role': "user", 'content': "brand new"}]
    assert conversations_of(chat) == [1, 2, 3]


def test_a_conversation_is_downloaded_as_a_file(chat, bot, model, monkeypatch):
    sent = []
    monkeypatch.setattr(Ctx, "send_file", lambda _ctx, path, _kind="document", _caption="": sent.append(
        (Path(path).name, Path(path).read_text(encoding="utf-8"))))
    say(chat, "zażółć")
    press(chat, "llm:export:1")
    name, content = sent[0]
    assert name.endswith(".txt") and "Conversation " in name
    assert "You\nzażółć" in content and "Assistant\nHello there" in content
    assert content.index("zażółć") < content.index("Hello there")


def test_deleting_a_conversation_asks_first(chat, bot, model):
    add_conversation(chat, 1, "first")
    add_conversation(chat, 2, "second")
    press(chat, "llm:delete:1")
    assert "Are you sure you want to delete this conversation?" in bot.last.text
    assert conversations_of(chat) == [1, 2]
    press(chat, "llm:delete_confirmed:1")
    assert conversations_of(chat) == [2]
    assert bot.last.text.endswith("The conversation has been deleted ✅")


def test_after_deleting_the_current_conversation_the_next_message_starts_anew(chat, bot, model):
    say(chat, "hello")
    press(chat, "llm:delete_confirmed:1")
    say(chat, "again")
    assert model.asked[-1] == [{'role': "user", 'content': "again"}]


@pytest.mark.parametrize("data", ["llm:delete_confirmed:1", "llm:wipe_confirmed"])
def test_nobody_is_asked_about_a_conversation_that_is_gone(chat, bot, model, data):
    say(chat, "hello")
    last_written(chat, 30)
    press(chat, data)
    say(chat, "again")
    assert "Carry on with that conversation" not in bot.last.text
    assert model.asked[-1] == [{'role': "user", 'content': "again"}]


def test_a_deleted_conversation_cannot_be_opened(chat, bot, model):
    press(chat, "llm:one:7")
    assert bot.last.text.endswith("This conversation is not here anymore 💔")


@pytest.mark.parametrize("data", ["llm:one:5", "llm:resume:5", "llm:export:5", "llm:delete:5",
                                  "llm:delete_confirmed:5"])
def test_nobody_reaches_a_conversation_of_someone_else(chat, bot, model, data):
    add_conversation(chat, 5, "secret", user_id=2)
    press(chat, data)
    assert bot.last.text.endswith("This conversation is not here anymore 💔")
    assert conversations_of(chat, user_id=2) == [5]
    assert bot.files == []
    assert chat.storage.module_state.get(1, "llm", "conversation") is None


def test_the_same_number_of_someone_else_stays_out_of_sight(chat, bot, model, monkeypatch):
    sent = []
    monkeypatch.setattr(Ctx, "send_file", lambda _ctx, path, _kind="document", _caption="": sent.append(
        Path(path).read_text(encoding="utf-8")))
    add_conversation(chat, 1, "secret", user_id=2)
    add_conversation(chat, 1, "mine")
    press(chat, "llm:one:1")
    assert "First question: <i>mine</i>" in bot.last.text and "Messages: <i>2</i>" in bot.last.text
    press(chat, "llm:export:1")
    assert "mine" in sent[0] and "secret" not in sent[0]
    press(chat, "llm:delete_confirmed:1")
    assert conversations_of(chat, user_id=2) == [1]


@pytest.mark.parametrize("data", ["llm:history", "llm:one:1", "llm:export:1", "llm:delete_confirmed:1",
                                  "llm:wipe_confirmed", "llm:keep:7", "llm:resume:1"])
def test_without_access_no_history_button_reaches_the_module(app, bot, model, data):
    add_conversation(app, 1, "secret")
    app.storage.access.allow(1, "llm", False)
    app.router.handle_callback(make_callback(data))
    app.router.wait_for_tasks()
    assert bot.last.text.startswith("You do not have access to")
    assert conversations_of(app) == [1]
    assert bot.files == []


# ----- keeping and wiping -----

def test_wiping_the_whole_history_asks_first(chat, bot, model):
    add_conversation(chat, 1, "first")
    add_conversation(chat, 2, "second")
    add_conversation(chat, 3, "theirs", user_id=2)
    say(chat, "/settings")
    press(chat, "core:settings:llm")
    press(chat, "llm:wipe")
    assert "Are you sure you want to delete all your conversations?" in bot.last.text
    assert "Conversations: <i>2</i>" in bot.last.text
    assert conversations_of(chat) == [1, 2]
    press(chat, "llm:wipe_confirmed")
    assert conversations_of(chat) == []
    assert conversations_of(chat, user_id=2) == [3]
    assert bot.last.text.endswith("The whole conversation history has been deleted ✅")


def test_wiping_an_empty_history_offers_nothing(chat, bot, model):
    press(chat, "llm:wipe")
    assert "You have no conversations yet" in bot.last.text
    assert "llm:wipe_confirmed" not in [data for _, data in bot.last.buttons]


def test_after_wiping_the_next_message_starts_anew(chat, bot, model):
    say(chat, "hello")
    press(chat, "llm:wipe_confirmed")
    say(chat, "again")
    assert model.asked[-1] == [{'role': "user", 'content': "again"}]


def test_the_history_is_kept_for_ninety_days_by_default(chat, bot, model):
    say(chat, "/settings")
    press(chat, "core:settings:llm")
    assert "Deleting old conversations: <i>After 90 days</i>" in bot.last.text


def test_the_time_of_keeping_is_chosen_in_the_settings(chat, bot, model):
    say(chat, "/settings")
    press(chat, "core:settings:llm")
    press(chat, "llm:keeping")
    assert [data for _, data in bot.last.buttons][:4] == ["llm:keep:0", "llm:keep:7", "llm:keep:30", "llm:keep:90"]
    press(chat, "llm:keep:7")
    assert "Deleting old conversations: <i>After 7 days</i>" in bot.last.text
    press(chat, "llm:keep:0")
    assert "Deleting old conversations: <i>Never</i>" in bot.last.text


def test_an_unknown_time_of_keeping_is_refused(chat, bot, model):
    press(chat, "llm:keep:5")
    say(chat, "/settings")
    press(chat, "core:settings:llm")
    assert "After 90 days" in bot.last.text


def test_old_conversations_are_forgotten(chat, bot, model):
    add_conversation(chat, 1, "too old", days_ago=91)
    add_conversation(chat, 2, "recent enough", days_ago=89)
    forget_old(chat)
    assert conversations_of(chat) == [2]


def test_everyone_is_forgotten_after_their_own_time(chat, bot, model):
    add_conversation(chat, 1, "a week and a day", days_ago=8, user_id=2)
    add_conversation(chat, 1, "ages ago", days_ago=400, user_id=3)
    llm_settings = chat.storage.for_module("llm").table("settings")
    chat.storage.database.execute("INSERT INTO " + llm_settings + " (user_id, keep_days) VALUES (2, 7), (3, 0);")
    forget_old(chat)
    assert conversations_of(chat, user_id=2) == []
    assert conversations_of(chat, user_id=3) == [1]


@pytest.mark.parametrize("is_by_hand", [True, False])
def test_the_words_of_a_forgotten_conversation_go_with_it(chat, bot, model, is_by_hand):
    say(chat, "my number is 4711")
    state = chat.storage.module_state
    state.set(1, "llm", "work", '{"conversation": 1, "title": "Plan"}')
    press(chat, "llm:fresh")
    assert "4711" in state.get(1, "llm", "said")
    if is_by_hand:
        press(chat, "llm:delete_confirmed:1")
    else:
        chat.storage.database.execute("UPDATE module_llm_messages SET created_at = '2020-01-01T10:00:00';")
        forget_old(chat)
    assert state.get(1, "llm", "said") is None and state.get(1, "llm", "work") is None


@pytest.mark.parametrize("kept", ["\nfill it in", "[]", "4711"])
def test_what_cannot_be_read_from_the_state_is_passed_over(chat, bot, model, kept):
    for key in ("said", "held", "work"):
        chat.storage.module_state.set(1, "llm", key, kept)
    say(chat, "hello")
    assert bot.last.text == "Hello there"


def test_a_conversation_counts_from_its_last_message(chat, bot, model):
    add_conversation(chat, 1, "started long ago", days_ago=100)
    add_conversation(chat, 1, "still going", days_ago=1)
    forget_old(chat)
    assert conversations_of(chat) == [1]


# ----- the wire -----

class Response:
    def __init__(self, lines: list[str], status: int = 200):
        self.lines, self.status_code, self.text = lines, status, "\n".join(lines)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_lines(self):
        return iter(line.encode("utf-8") for line in self.lines)


def wire(chat, monkeypatch, lines: list[str], thinking: bool = True) -> tuple[dict, list]:
    sent = {}

    def post(url, **options):
        sent.update(url=url, **options)
        return Response(lines)

    monkeypatch.setattr("modules.external.llm.module.requests.post", post)
    ctx = Ctx(chat.services, chat.registry.get("llm"), User(1, "First", "Last", "username", Role.GUEST, "en", True))
    return sent, list(real_stream(ctx, [{'role': "user", 'content': "hi"}], thinking))


def test_the_stream_is_read_as_server_sent_events(chat, monkeypatch):
    sent, pieces = wire(chat, monkeypatch, ['data: {"choices":[{"delta":{"reasoning_content":"so"}}]}', "",
                                            'data: {"choices":[{"delta":{"content":"Hi"}}]}', "data: [DONE]",
                                            'data: {"choices":[{"delta":{"content":"never"}}]}'])
    assert pieces == [("thinking", "so"), ("answer", "Hi")]
    assert sent['url'] == "http://model.local/v1/chat/completions"
    assert sent['json']['model'] == "small" and sent['json']['stream'] is True
    assert sent['json']['chat_template_kwargs'] == {'enable_thinking': True}
    assert sent['json']['stream_options'] == {'include_usage': True}
    assert "reasoning_effort" not in sent['json']


@pytest.mark.parametrize("event, found", [
    ({'timings': {'prompt_n': 12, 'cache_n': 3400, 'prompt_ms': 512.4}}, {'computed': 12, 'cached': 3400,
                                                                          'seconds': 0.51}),
    ({'usage': {'prompt_tokens': 3469, 'timing_prompt_processing': 2678.1}}, {'tokens': 3469, 'seconds': 2.68}),
    ({'usage': {'prompt_tokens': 90, 'prompt_tokens_details': {'cached_tokens': 80}}}, {'tokens': 90, 'cached': 80}),
    ({'choices': [{'delta': {'content': "Hi"}}]}, {})])
def test_the_reading_of_the_prompt_comes_from_either_server(event, found):
    assert llm.reading(event) == found


def test_the_reading_of_the_prompt_is_logged(chat, monkeypatch, capsys):
    wire(chat, monkeypatch, ['data: {"choices":[{"delta":{"content":"Hi"}}]}',
                             'data: {"choices":[],"usage":{"prompt_tokens":3469,"timing_prompt_processing":2678.1}}',
                             "data: [DONE]"])
    assert "Prompt tokens 3469, seconds 2.68: user 1." in printed(capsys)


def test_a_question_repeated_twice_takes_the_tools_away(chat, bot, model):
    model.script = [calls(("reminder_add", {'content': "Results", 'date': tomorrow()})),
                    calls(("reminder_add", {'content': "Results", 'date': tomorrow()})),
                    calls(("reminder_add", {'content': "Results", 'date': tomorrow()})),
                    calls(("reminder_list", {})), [("answer", "Confirm it below.")]]
    say(chat, "remind me")
    assert len(model.asked) == 5 and model.tools[4] == model.tools[0]
    assert results(model, 4)[-1]['status'] == "refused"
    assert answers(bot)[-2] == "Confirm it below."
    assert len([message for message in bot.sent if message.buttons]) == 1


def test_actions_called_one_by_one_are_all_confirmed(chat, bot, model):
    model.script = [calls(("reminder_add", {'content': "Breakfast", 'date': tomorrow()})),
                    calls(("reminder_add", {'content': "Breakfast", 'date': tomorrow()})),
                    calls(("reminder_add", {'content': "Dinner", 'date': tomorrow()})), []]
    say(chat, "remind me about breakfast and dinner")
    assert ["Breakfast" in message.text for message in bot.sent if message.buttons] == [True, False]
    assert "Dinner" in bot.sent[-1].text


def test_the_question_of_the_buttons_is_not_repeated_in_the_answer(chat, bot, model):
    question = "Do you want me to set this reminder?\n**Content:** Results\nDate: " + tomorrow()
    model.script = [calls(("reminder_add", {'content': "Results", 'date': tomorrow()})),
                    [("answer", question + "\n\n7 times 8 is 56.")]]
    say(chat, "remind me, and what is 7 times 8?")
    assert answers(bot)[-2] == "7 times 8 is 56." and stored(chat)[-1][2] == "7 times 8 is 56."


def test_an_answer_that_only_repeats_the_question_points_to_the_buttons(chat, bot, model):
    model.script = [calls(("reminder_add", {'content': "Results", 'date': tomorrow()})),
                    [("answer", "Do you want me to set this reminder?")]]
    say(chat, "remind me")
    assert answers(bot)[-2] == "Confirm it with the buttons below 👇"


@pytest.mark.parametrize("kind", ["thinking", "answer"])
def test_a_model_going_in_circles_is_asked_again_without_thinking(chat, bot, model, kind):
    model.script = [[(kind, "The weather changes, so I search. ")] * 500, [("answer", "Where?")]]
    say(chat, "the weather?")
    assert model.thinking == [True, False] and bot.last.text == "Where?"


def test_a_model_going_in_circles_twice_shows_what_it_wrote(chat, bot, model):
    model.answer = [("answer", "The weather changes, so I search. ")] * 500
    say(chat, "the weather?")
    assert len(model.asked) == 2 and bot.last.text.startswith("The weather changes, so I search. The weather")
    assert bot.last.text.count("so I search") < 150


long_json = ",\n".join(json.dumps({'id': number, 'name': "User " + str(number), 'role': "user", 'is_active': True,
                                  'permissions': ["read", "write"], 'created_at': "2026-01-01"})
                       for number in range(1, 61))
hours = "\n".join("| " + str(day) + " | Open from 9:00 to 17:00, tickets at the desk, the last entry at 16:30 |"
                  for day in range(1, 61))
song = "\n\n".join(" ".join("verse" + str(verse) + "word" + str(word) for word in range(40)) +
                   "\n\nRoll the wagon, roll it slow, down the river road we go" for verse in range(20))


code = "\n".join("value" + str(line) + " = read(source, name=" + str(line * 7) + ", size=limit)" for line in range(70))
week = "\n".join(day + " - run at an easy pace for half an hour and stretch well"
                 for day in ("Monday", "Wednesday", "Friday", "Sunday"))
plan = "\n\n".join("Week " + str(number) + "\n" + week for number in range(1, 13))
compared = "Before:\n" + code + "\nAfter:\n" + code + "\nclose()"


@pytest.mark.parametrize("text", [long_json, hours, song, plan, compared])
def test_a_long_answer_with_repeated_parts_is_not_cut(chat, model, text):
    model.answer = [("answer", line + "\n") for line in text.split("\n")]
    say(chat, "write it")
    assert len(model.asked) == 1 and stored(chat)[-1][2] == text


@pytest.mark.parametrize("piece", ["\n", "| - ", "😀", "haha", "0.333", "The weather changes, so I search. ",
                                   " ".join("word" + str(number) for number in range(250)) + " "])
def test_every_kind_of_loop_is_noticed(chat, monkeypatch, piece):
    read = []

    def endless(*_):
        for _ in range(40000 // len(piece)):
            read.append(piece)
            yield "answer", piece

    monkeypatch.setattr(llm, "stream", endless)
    say(chat, "hi")
    assert sum(map(len, read)) < 2 * 12000


def test_an_answer_without_an_end_is_cut(chat, model, monkeypatch):
    monkeypatch.setattr(llm, "answer_limit", 1000)
    model.answer = [("answer", "word" + str(number) + " ") for number in range(1000)]
    say(chat, "hi")
    assert len(model.asked) == 1 and 1000 < len(stored(chat)[-1][2]) < 1020 and stored(chat)[-1][2].endswith("…")


def test_the_first_answer_stays_when_the_correction_goes_in_circles(chat, bot, model, web):
    circles = [("answer", "The weather changes, so I search. ")] * 500
    model.script = [calls(("llm_search", {'query': "rate"})), [("answer", "It is 4.32.")], circles, circles]
    say(chat, "the rate?")
    assert bot.last.text == "It is 4.32." and stored(chat)[-1][2] == "It is 4.32."


@pytest.mark.parametrize("step", [1, -1])
def test_all_the_repeated_questions_are_left_out(chat, bot, monkeypatch, step):
    wanted = [("reminder_add", {'content': "Bread", 'date': tomorrow()}),
              ("reminder_add", {'content': "Call mum", 'date': tomorrow()})]

    def stream(_ctx, messages, *_):
        asked = [json.loads(one['content'])['summary'] for one in messages if one['role'] == "tool"]
        yield from [("answer", "Sure!\n\n" + "\n\n".join(asked[::step]))] if asked \
            else calls(*wanted)

    monkeypatch.setattr(llm, "stream", stream)
    say(chat, "remind me of both")
    assert stored(chat)[-1][2] == "Sure!" and len([one for one in bot.sent if one.buttons]) == 2


def test_thinking_without_an_end_is_cut(chat, bot, model, monkeypatch):
    monkeypatch.setattr(llm, "thinking_limit", 1000)
    model.script = [[("thinking", "thought" + str(number) + " ") for number in range(200)] + [("answer", "Five")],
                    [("answer", "Four")]]
    say(chat, "2+2?")
    assert model.thinking == [True, False] and bot.last.text == "Four"


def test_thinking_of_many_steps_is_not_added_up(chat, bot, model, monkeypatch):
    monkeypatch.setattr(llm, "thinking_limit", 1000)
    thought = [("thinking", "thought" + str(number) + " ") for number in range(50)]
    model.script = [thought + calls(("reminder_list", {})) for _ in range(4)] + [[("answer", "None.")]]
    say(chat, "my reminders?")
    assert model.thinking == [True] * 5 and bot.last.text.startswith("None.")


def test_the_same_action_worded_differently_is_asked_once(chat, bot, model):
    model.script = [calls(("reminder_add", {'content': "Results", 'date': tomorrow()})),
                    calls(("reminder_add", {'date': tomorrow(), 'content': "results"})), [("answer", "Confirm it.")]]
    say(chat, "remind me")
    assert len([message for message in bot.sent if message.buttons]) == 1
    assert [role for _, role, _ in stored(chat)] == ["user", "action", "assistant"]


def test_lines_of_a_question_stay_in_an_answer_that_does_not_ask(chat, bot, model):
    model.script = [calls(("reminder_add", {'content': "Flour\nMilk\nEggs", 'date': tomorrow()})),
                    [("answer", "For pancakes you need:\nFlour\nMilk\nEggs\n\nEnjoy!")]]
    say(chat, "what do I need for pancakes? remind me of it")
    assert answers(bot)[-2] == "For pancakes you need:\nFlour\nMilk\nEggs\n\nEnjoy!"


def test_a_question_repeated_after_a_shown_answer_points_to_the_buttons(chat, bot, model, monkeypatch):
    monkeypatch.setattr(llm, "tick", 0.01)
    asked = calls(("reminder_add", {'content': "Results", 'date': tomorrow()}))

    def stream(_ctx, messages, *_):
        if messages[-1]['role'] == "tool":
            deadline = time.monotonic() + 5
            while "7 times 8 is 56." not in answers(bot) and time.monotonic() < deadline:
                time.sleep(0.005)
            yield "answer", json.loads(messages[-1]['content'])['summary']
            return
        yield "answer", "7 times 8 is 56."
        yield from asked

    monkeypatch.setattr(llm, "stream", stream)
    say(chat, "7 times 8? and remind me")
    assert answers(bot)[0] == "7 times 8 is 56." and "returned nothing" not in "".join(answers(bot))
    assert "below" in answers(bot)[1]


def test_a_short_repeated_answer_is_left_alone(chat, bot, model):
    model.answer = [("answer", "I will not be late. ")] * 100
    say(chat, "write it a hundred times")
    assert len(model.asked) == 1 and bot.last.text.count("I will not be late.") == 100


def test_a_blank_line_before_a_tool_keeps_the_thinking_in_sight(chat):
    ctx = talker(chat)
    assert "Looking it up" in llm.live_text(ctx, "Looking it up", "\n", 0)
    assert "Looking it up" not in llm.live_text(ctx, "Looking it up", "\nIt is", 0)


def test_calls_in_the_last_round_are_left_undone(chat, bot, model):
    model.answer = calls(("reminder_list", {})) + [("answer", "Here")]
    say(chat, "loop")
    assert len(model.asked) == llm.tool_rounds + 1
    assert len(results(model, llm.tool_rounds)) == llm.tool_rounds


def test_thinking_off_is_asked_for_in_both_ways(chat, monkeypatch):
    sent, _ = wire(chat, monkeypatch, ["data: [DONE]"], thinking=False)
    assert sent['json']['chat_template_kwargs'] == {'enable_thinking': False}
    assert sent['json']['reasoning_effort'] == "none"


def test_a_stream_with_tool_events_and_reasoning_is_read_too(chat, monkeypatch):
    _, pieces = wire(chat, monkeypatch, [
        'data: {"choices":[{"delta":{"reasoning":"so"}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"reminder_list"}}]}}]}',
        'data: {"choices":[{"delta":{"content":"Hi"}}]}', "data: [DONE]"])
    assert pieces == [("thinking", "so"), ("tool", ""), ("answer", "Hi")]


def test_the_stream_is_read_as_utf_8_whatever_the_server_claims(chat, monkeypatch):
    _, pieces = wire(chat, monkeypatch, ['data: {"choices":[{"delta":{"content":"Paryż, łódź, ćma"}}]}'])
    assert pieces == [("answer", "Paryż, łódź, ćma")]


def test_no_key_is_sent_when_none_is_set(chat, monkeypatch):
    sent, _ = wire(chat, monkeypatch, ["data: [DONE]"])
    assert sent['headers'] == {'Extra-Usage': "true"}


def test_a_key_is_sent_when_one_is_set(chat, monkeypatch):
    configure(chat, monkeypatch, {'llm_key': "not-a-real-key"}, llm_url="http://model.local/v1", llm_model="small")
    sent, _ = wire(chat, monkeypatch, ["data: [DONE]"])
    assert sent['headers'] == {'Extra-Usage': "true", 'Authorization': "Bearer not-a-real-key"}


def test_a_broken_line_from_the_server_counts_as_no_answer(chat, bot, monkeypatch):
    monkeypatch.setattr(llm, "stream", real_stream)
    monkeypatch.setattr("modules.external.llm.module.requests.post",
                        lambda *_args, **_values: Response(["data: {not json"]))
    say(chat, "hello")
    assert bot.last.text == "The language model did not answer 💔"


@pytest.mark.parametrize("error, kind", [
    ('{"message":"Prompt is too long: 9020 tokens > 8192 maximum context length"}', llm.TooLong),
    ('{"code":"context_length_exceeded","message":"Too much"}', llm.TooLong),
    ('"the request exceeds the available context size"', llm.TooLong),
    ('{"message":"The model crashed"}', llm.ModelError)])
def test_an_error_inside_the_stream_is_raised(chat, monkeypatch, error, kind):
    with pytest.raises(llm.ModelError) as caught:
        wire(chat, monkeypatch, ["event: error", 'data: {"error":' + error + "}"])
    assert type(caught.value) is kind and json.loads(str(caught.value)) == json.loads(error)


@pytest.mark.parametrize("text, kind", [
    ('{"error":{"message":"the request exceeds the available context size"}}', llm.TooLong),
    ('{"error":{"message":"Unknown model"}}', requests.HTTPError)])
def test_a_refused_request_tells_a_long_prompt_from_the_rest(chat, monkeypatch, text, kind):
    monkeypatch.setattr("modules.external.llm.module.requests.post", lambda *_args, **_values: Response([text], 400))
    ctx = Ctx(chat.services, chat.registry.get("llm"), User(1, "First", "Last", "username", Role.GUEST, "en", True))
    with pytest.raises(kind):
        list(real_stream(ctx, [{'role': "user", 'content': "hi"}], False))


def test_our_tool_calls_are_gathered_when_the_round_ends_for_them(chat, monkeypatch):
    sent, pieces = wire(chat, monkeypatch, [
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_7","type":"function",'
        '"function":{"name":"reminder_add","arguments":"{\\"content\\": \\"Buy"}}]}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":" milk\\"}"}}]}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":1,"function":{"name":"reminder_list"}}]}}]}',
        'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}', "data: [DONE]"])
    first, second = pieces[-1][1]
    assert first == {'id': "call_7", 'name': "reminder_add", 'arguments': '{"content": "Buy milk"}'}
    assert second['id'].startswith("call_") and (second['name'], second['arguments']) == ("reminder_list", "")
    assert pieces[:-1] == [("tool", "")] * 3


def test_a_tool_call_without_an_index_is_still_read(chat, monkeypatch):
    _, pieces = wire(chat, monkeypatch, [
        'data: {"choices":[{"delta":{"tool_calls":[{"index":null,"id":"c1","function":{"name":"reminder_list",'
        '"arguments":"{}"}}]},"finish_reason":"tool_calls"}]}', "data: [DONE]"])
    assert pieces[-1] == ("calls", [{'id': "c1", 'name': "reminder_list", 'arguments': "{}"}])


def test_tool_calls_count_only_when_the_round_ends_for_them(chat, monkeypatch):
    _, pieces = wire(chat, monkeypatch, [
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"reminder_list"}}]}}]}',
        'data: {"choices":[{"delta":{"content":"Hi"},"finish_reason":"stop"}]}', "data: [DONE]"])
    assert [kind for kind, _ in pieces] == ["tool", "answer"]


def test_tools_are_sent_only_when_there_are_some(chat, monkeypatch):
    sent = {}

    def post(_url, **options):
        sent.clear()
        sent.update(options['json'])
        return Response(["data: [DONE]"])

    monkeypatch.setattr("modules.external.llm.module.requests.post", post)
    ctx = Ctx(chat.services, chat.registry.get("llm"), User(1, "First", "Last", "username", Role.GUEST, "en", True))
    list(real_stream(ctx, [], False, [{'type': "function"}]))
    assert sent['tools'] == [{'type': "function"}]
    list(real_stream(ctx, [], False, []))
    assert "tools" not in sent


# ----- the assistant -----

web_tools = ["llm_search", "llm_fetch"]


def calls(*wanted: tuple[str, dict | str]) -> list[tuple]:
    return [("tool", ""), ("calls", [{'id': "call_" + str(number), 'name': name,
                                      'arguments': given if isinstance(given, str) else json.dumps(given)}
                                     for number, (name, given) in enumerate(wanted)])]


def reminders(app, user_id: int = 1) -> list[tuple[str, str]]:
    return [(row['content'], row['date']) for row in app.storage.database.query_all(
        "SELECT * FROM " + app.storage.for_module("reminder").table("reminders") + " WHERE user_id = ? ORDER BY id;",
        (user_id,))]


def tomorrow() -> str:
    return (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d") + " 15:00"


def results(model, request: int = 1) -> list[dict]:
    return [json.loads(one['content']) for one in model.asked[request] if one['role'] == "tool"]


def tool_names(model, request: int = 0) -> list[str]:
    return [tool['function']['name'] for tool in model.tools[request] or []]


def add_reminder(model, content: str = "Collect the results", date: str = "") -> None:
    model.script = [calls(("reminder_add", {'content': content, 'date': date or tomorrow()})), []]


def test_the_system_prompt_tells_the_modules_the_user_and_the_time(chat, bot, model):
    say(chat, "hello")
    system = model.systems[0]
    assert "/reminder - 🔔 Reminders - Reminds you about anything at the time you set" in system
    assert "/llm" not in system and "/admin" not in system
    assert "The user:" not in system and model.users[0] == "[The user: First Last, 🇬🇧 English]\n"
    assert "Now it is" not in system
    assert model.asked[0] == [{'role': "user", 'content': "hello"}]


def test_each_message_keeps_the_time_it_was_written_and_the_store_keeps_none(chat, bot, model):
    say(chat, "hello")
    assert model.clocks[0].startswith("[Now it is: " + datetime.now().strftime("%Y-%m-%d"))
    assert model.clocks[0].endswith(")]\n")
    assert stored(chat)[0] == (1, "user", "hello")
    say(chat, "again")
    assert len(model.clocks) == 3 and model.clocks[1] == model.clocks[0]


def test_the_time_comes_with_a_photo_too(chat, bot, model):
    bot.downloads["photo1"] = b"jpeg1"
    send(chat, photo(), "what is it?")
    assert model.clocks[0].startswith("[Now it is: ")
    assert model.asked[0][-1]['content'][0] == {'type': "text", 'text': "[Photo]\nwhat is it?"}


def test_the_configured_prompt_comes_first(chat, bot, model, monkeypatch):
    configure(chat, monkeypatch, llm_url="http://model.local/v1", llm_model="small", llm_prompt="You are Gemma.\n")
    say(chat, "hello")
    system = model.systems[0]
    assert system.startswith("You are Gemma.\n\nThe date in brackets by the last message is the real today")
    assert system.index("Numbers, ids") < system.index("Modules of this Telegram bot") < system.index("With the tools")


def test_the_user_is_named_once_at_the_start_of_the_history(chat, bot, model):
    for text in ["hello", "again"]:
        say(chat, text)
    assert model.users == ["[The user: First Last, 🇬🇧 English]\n"] * 2
    assert model.raw[1][1] == model.raw[0][1]


def test_the_prompt_is_in_the_language_of_the_user(chat, bot, model):
    chat.storage.settings.set_language(1, "pl")
    say(chat, "cześć")
    assert model.users[0] == "[Użytkownik: First Last, 🇵🇱 Polski]\n"
    assert "/reminder - 🔔 Przypomnienia - " in model.systems[0]


def test_the_actions_go_as_tools(chat, bot, model):
    say(chat, "hello")
    assert tool_names(model) == web_tools + ["reminder_add", "reminder_list", "reminder_edit", "reminder_delete"]
    adding = not_none(model.tools[0])[2]['function']
    assert adding['description'].startswith("Sets one reminder for one moment, which the user confirms with a button")
    assert adding['parameters'] == {
        'type': "object", 'required': ["content", "date"],
        'properties': {'content': {'type': "string",
                                   'description': "What to remind about, up to 200 characters, as a title of "
                                                  "its own - about the meeting becomes Meeting, and to buy bread "
                                                  "becomes Buy bread"},
                       'date': {'type': "string",
                                'description': "When to remind, in the local time, as YYYY-MM-DD HH:MM or "
                                               "DD.MM.YYYY HH:MM"}}}
    assert "With the tools you act in these modules" in model.systems[0]
    editing = not_none(model.tools[0])[4]['function']['parameters']
    assert list(editing['properties']) == ["reminder_id", "content", "date"]
    assert editing['required'] == ["reminder_id"]


def test_an_edit_leaves_out_what_stays_the_same(chat, bot, model):
    table = chat.storage.for_module("reminder").table("reminders")
    chat.storage.database.execute("INSERT INTO " + table + " (user_id, date, content) VALUES (1, ?, 'Buy milk');",
                                  (tomorrow(),))
    model.script = [calls(("reminder_edit", {'reminder_id': 1, 'content': "Buy bread"})), [("answer", "Confirm.")]]
    say(chat, "bread, not milk")
    press(chat, "llm:confirm:" + pending_key(chat))
    assert reminders(chat) == [("Buy bread", tomorrow())]


def test_the_context_of_the_modules_goes_into_the_prompt(chat, bot, model):
    model.script = [calls(("reminder_add", {'content': "Collect <the> results", 'date': tomorrow()})),
                    [("answer", "Confirm.")]]
    say(chat, "remind me")
    press(chat, "llm:confirm:" + pending_key(chat))
    say(chat, "what is next?")
    assert model.contexts[-1][-1].startswith("[🔔 Reminders]\nThe next reminders:\n" + tomorrow() +
                                             " - Collect <the> results")
    assert "What the modules know" not in model.systems[-1]


def test_the_context_comes_again_only_when_it_changes(chat, bot, model):
    model.script = [calls(("reminder_add", {'content': "Results", 'date': tomorrow()})), [("answer", "Confirm.")]]
    say(chat, "remind me")
    press(chat, "llm:confirm:" + pending_key(chat))
    say(chat, "what is next?")
    say(chat, "and after that?")
    assert len(model.contexts[-1]) == 1 and model.contexts[-1] == model.contexts[-2]
    assert stored(chat)[-2][2] == "and after that?"


def test_a_read_only_action_runs_and_its_result_goes_back(chat, bot, model):
    chat.storage.database.execute("INSERT INTO " + chat.storage.for_module("reminder").table("reminders") +
                                  " (user_id, date, content) VALUES (1, ?, 'Buy milk');", (tomorrow(),))
    model.script = [calls(("reminder_list", "")), [("answer", "You have one.")]]
    say(chat, "what reminders do I have?")
    assert len(model.asked) == 2
    assert model.asked[1][-2] == {'role': "assistant", 'content': None,
                                  'tool_calls': [{'id': "call_0", 'type': "function",
                                                  'function': {'name': "reminder_list", 'arguments': "{}"}}]}
    assert model.asked[1][-1]['tool_call_id'] == "call_0" and model.asked[1][-1]['name'] == "reminder_list"
    listed = [{'reminder_id': 1, 'date': tomorrow(), 'content': "Buy milk", 'is_sent': False}]
    assert results(model) == [{'status': "done", 'result': listed}]
    assert answers(bot) == ["You have one."]


def test_a_call_to_a_tool_that_is_not_ours_is_left_alone(chat, bot, model):
    model.script = [calls(("search", {'query': "x"})) + [("answer", "Found it")]]
    say(chat, "look it up")
    assert len(model.asked) == 1
    assert answers(bot) == ["Found it"]


def test_text_before_our_tool_stays_in_its_own_message(chat, bot, model):
    model.script = [[("answer", "Let me check.")] + calls(("reminder_list", {})), [("answer", "Nothing there.")]]
    say(chat, "anything?")
    assert answers(bot) == ["Let me check.", "Nothing there."]
    assert loud(bot) == ["Nothing there."]


def pending_key_or_none(app) -> str | None:
    return next((key for key in app.storage.module_state.get_all(1, "llm") if key.startswith("action.")), None)


def pending_key(app) -> str:
    return not_none(pending_key_or_none(app))[len("action."):]


def test_adding_a_reminder_waits_for_the_buttons(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow at 3 pm to collect the results")
    assert len(model.asked) == 2 and model.tools[1] == model.tools[0]
    assert reminders(chat) == []
    asked = bot.sent[-1]
    assert asked.text == ("<b>🔔 Reminders:</b>\n\nDo you want me to set this reminder?\nContent: <i>Collect the "
                          "results</i>\nDate: <i>" + tomorrow() + "</i>")
    key = pending_key(chat)
    assert asked.buttons == [("✅ Yes", "llm:confirm:" + key), ("❌ No", "llm:cancel:" + key)]
    assert answers(bot)[-2] == "Confirm it with the buttons below 👇"
    assert loud(bot) == [asked.text]


def test_yes_sets_the_reminder_and_says_so_in_place(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    asked = bot.sent[-1].message_id
    press(chat, "llm:confirm:" + pending_key(chat))
    assert reminders(chat) == [("Collect the results", tomorrow())]
    assert bot.edited[-1].message_id == asked and bot.edited[-1].markup is None
    assert bot.edited[-1].text == ("<b>🔔 Reminders:</b>\n\nThe reminder has been set ✅\nContent: <i>Collect the "
                                   "results</i>\nDate: <i>" + tomorrow() + "</i>")
    assert pending_key_or_none(chat) is None


def test_no_cancels_and_sets_nothing(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    press(chat, "llm:cancel:" + pending_key(chat))
    assert reminders(chat) == []
    assert bot.edited[-1].text.endswith("</i>\n\nCancelled ❌")
    assert pending_key_or_none(chat) is None


def test_a_button_works_only_once(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    key = pending_key(chat)
    press(chat, "llm:confirm:" + key)
    chat.router.handle_callback(make_callback("llm:confirm:" + key, message_id=bot.sent[-1].message_id))
    chat.router.wait_for_tasks()
    assert len(reminders(chat)) == 1
    assert bot.last.text == "Sorry, this button does not work anymore... 😥"


def test_yes_checks_everything_again(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    key = pending_key(chat)
    pending = json.loads(chat.storage.module_state.get(1, "llm", "action." + key))
    pending['arguments']['date'] = "2020-01-01 10:00"
    chat.storage.module_state.set(1, "llm", "action." + key, json.dumps(pending))
    press(chat, "llm:confirm:" + key)
    assert reminders(chat) == []
    assert bot.edited[-1].text.startswith("<b>🔔 Reminders:</b>\n\nThis moment has already passed")


def test_a_reminder_deleted_meanwhile_cannot_be_deleted_by_yes(chat, bot, model):
    table = chat.storage.for_module("reminder").table("reminders")
    chat.storage.database.execute("INSERT INTO " + table + " (user_id, date, content) VALUES (1, ?, 'Buy milk');",
                                  (tomorrow(),))
    model.script = [calls(("reminder_delete", {'reminder_id': 1})), [("answer", "Confirm.")]]
    say(chat, "delete the milk one")
    assert bot.sent[-1].text.startswith("<b>🔔 Reminders:</b>\n\nDo you really want to delete this reminder?")
    chat.storage.database.execute("DELETE FROM " + table + ";")
    press(chat, "llm:confirm:" + pending_key(chat))
    assert bot.edited[-1].text == ("<b>🔔 Reminders:</b>\n\nThere is no such reminder - it may have been deleted or "
                                   "the number is wrong")


def test_a_wrong_value_goes_back_to_the_model_to_ask_again(chat, bot, model):
    model.script = [calls(("reminder_add", {'content': "Results", 'date': "tomorrow at 3"})),
                    [("answer", "When exactly?")]]
    say(chat, "remind me tomorrow")
    problem = results(model)[0]
    assert problem['status'] == "refused"
    assert problem['problem'].startswith("I do not understand this date, write it like ")
    assert pending_key_or_none(chat) is None and reminders(chat) == []
    assert answers(bot) == ["When exactly?"]


@pytest.mark.parametrize("given", ["{not json", '["Results"]', {'content': "Results"}])
def test_arguments_the_action_cannot_take_go_back_too(chat, bot, model, given):
    model.script = [calls(("reminder_add", given)), [("answer", "Sorry.")]]
    say(chat, "remind me")
    problem = "These arguments do not fit, the action takes content (string), date (string)"
    assert results(model) == [{'status': "refused", 'problem': problem}]


def test_without_access_to_a_module_its_actions_and_context_stay_away(chat, bot, model):
    chat.storage.access.allow(1, "reminder", False)
    model.script = [calls(("reminder_list", {})), [("answer", "No.")]]
    say(chat, "list them")
    assert tool_names(model) == web_tools and bot.last.text == "No."
    assert "/reminder" not in model.systems[0] and "With the tools" not in model.systems[0]
    assert len(model.asked) == 2 and results(model) == []


def test_access_taken_away_before_yes_stops_the_action(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    chat.storage.access.allow(1, "reminder", False)
    press(chat, "llm:confirm:" + pending_key(chat))
    assert reminders(chat) == []
    assert bot.edited[-1].text.endswith("The Bot has no such action for you")


def test_a_module_switched_off_in_the_settings_gives_nothing(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    press(chat, "llm:confirm:" + pending_key(chat))
    say(chat, "/settings")
    press(chat, "core:settings:llm")
    press(chat, "llm:modules")
    assert bot.last.buttons[0] == ("✅ 🔔 Reminders", "llm:share:reminder")
    press(chat, "llm:share:reminder")
    assert bot.last.buttons[0] == ("⬜ 🔔 Reminders", "llm:share:reminder")
    say(chat, "what is next?")
    assert tool_names(model, -1) == web_tools and model.contexts[-1] == []
    press(chat, "llm:share:reminder")
    say(chat, "and now?")
    assert tool_names(model, -1) == web_tools + ["reminder_add", "reminder_list", "reminder_edit", "reminder_delete"]
    assert "The next reminders" in model.contexts[-1][-1]


def test_a_module_switched_off_later_says_there_is_nothing_anymore(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    press(chat, "llm:confirm:" + pending_key(chat))
    say(chat, "what is next?")
    chat.storage.module_state.set(1, "llm", "off.reminder", "1")
    say(chat, "and now?")
    assert len(model.contexts[-1]) == 2 and "The next reminders" in model.contexts[-1][0]
    assert model.contexts[-1][1] == "nothing anymore"


def test_only_a_module_with_something_for_the_assistant_can_be_switched(chat, bot, model):
    press(chat, "llm:share:crystalball")
    assert bot.last.text == "Sorry, this button does not work anymore... 😥"
    assert chat.storage.module_state.get(1, "llm", "off.crystalball") is None


def test_the_rounds_of_tools_are_capped(chat, bot, model):
    model.answer = calls(("reminder_list", {}))
    say(chat, "loop")
    assert len(model.asked) == llm.tool_rounds + 2
    assert all(tools == model.tools[0] for tools in model.tools)
    assert results(model, llm.tool_rounds + 1)[-1] == {'status': "refused", 'problem': "No more tools now - answer "
                                                                                       "the user with what you "
                                                                                       "already know"}
    assert answers(bot) == ["The language model returned nothing 🤷"]


def acted(app) -> list[tuple[str, dict, dict]]:
    return [(done['tool'], done['arguments'], done['said']) for done in
            (json.loads(content) for _, role, content in stored(app) if role == "action")]


def test_the_history_keeps_each_action_with_its_result(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    question = "Do you want me to set this reminder?\nContent: Collect the results\nDate: " + tomorrow()
    wanted = {'content': "Collect the results", 'date': tomorrow()}
    assert acted(chat) == [("reminder_add", wanted, {'status': "pending_confirmation", 'summary': question})]
    assert [role for _, role, _ in stored(chat)] == ["user", "action"]
    press(chat, "llm:confirm:" + pending_key(chat))
    assert acted(chat)[-1] == ("reminder_add", wanted, {'status': "confirmed", 'result': "The reminder has been set "
                                                        "✅\nContent: Collect the results\nDate: " + tomorrow()})


def test_the_model_sees_past_actions_as_its_own_tool_calls(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    press(chat, "llm:confirm:" + pending_key(chat))
    say(chat, "thanks")
    replayed = model.asked[-1][1:-1]
    assert [message['role'] for message in replayed] == ["assistant", "tool", "assistant", "tool"]
    first, result = replayed[0], replayed[1]
    assert first['content'] is None
    assert first['tool_calls'][0]['function'] == {'name': "reminder_add", 'arguments': json.dumps(
        {'content': "Collect the results", 'date': tomorrow()})}
    assert result['tool_call_id'] == first['tool_calls'][0]['id'] and result['name'] == "reminder_add"
    assert json.loads(result['content'])['status'] == "pending_confirmation"
    assert json.loads(replayed[3]['content'])['status'] == "confirmed"
    assert not any("[reminder_add" in str(message.get('content', "")) for message in model.asked[-1])


def test_a_cancelled_action_is_kept_too(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    press(chat, "llm:cancel:" + pending_key(chat))
    assert acted(chat)[-1][2] == {'status': "cancelled", 'summary': "Do you want me to set this reminder?\nContent: "
                                                                    "Collect the results\nDate: " + tomorrow()}


def test_an_action_without_an_answer_points_to_the_buttons(chat, bot, model):
    model.script = [calls(("reminder_add", {'content': "Results", 'date': tomorrow()})), []]
    say(chat, "remind me tomorrow")
    assert answers(bot)[-2] == "Confirm it with the buttons below 👇"
    assert [role for _, role, _ in stored(chat)] == ["user", "action"]


def test_an_action_done_before_a_failure_is_still_kept_and_offered(chat, bot, model, monkeypatch):
    def failing(_ctx, messages, _thinking, _tools=None):
        if messages[-1]['role'] == "tool":
            raise requests.ConnectionError("refused")
        yield from calls(("reminder_list", {}), ("reminder_add", {'content': "Results", 'date': tomorrow()}))

    monkeypatch.setattr(llm, "stream", failing)
    say(chat, "remind me tomorrow")
    assert answers(bot)[-2] == "The language model did not answer 💔"
    assert bot.sent[-1].buttons[0][1].startswith("llm:confirm:")
    statuses = [(tool, said['status']) for tool, _, said in acted(chat)]
    assert statuses == [("reminder_list", "done"), ("reminder_add", "pending_confirmation")]


def talker(app) -> Ctx:
    return Ctx(app.services, app.registry.get("llm"), User(1, "First", "Last", "username", Role.GUEST, "en", True))


def test_actions_count_neither_as_messages_nor_as_the_opening(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    row = not_none(llm.conversation_of(talker(chat), 1))
    assert (row['total'], row['opening']) == (1, "remind me tomorrow")


def test_the_exported_file_reads_an_action_plainly(chat, bot, model):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    text = llm.transcript(talker(chat), 1)
    assert "Assistant's action\n[reminder_add - pending_confirmation: Do you want me to set this reminder? " in text


def test_a_module_with_actions_only_for_admins_is_not_offered_to_switch(chat, bot, model, monkeypatch):
    found: Module = not_none(chat.registry.get("reminder"))
    monkeypatch.setattr(found, "actions", [replace(action, role=Role.ADMIN) for action in found.actions])
    monkeypatch.setattr(found, "summary", None)
    press(chat, "llm:modules")
    assert "llm:share:reminder" not in [data for _, data in bot.last.buttons]
    assert bot.last.text.endswith("None of your modules has anything for the assistant")


def test_the_same_action_asked_twice_in_one_answer_is_confirmed_once(chat, bot, model):
    wanted = {'content': "Results", 'date': tomorrow()}
    model.script = [calls(("reminder_add", wanted), ("reminder_add", dict(reversed(wanted.items())))), []]
    say(chat, "remind me tomorrow")
    assert len(model.asked) == 2
    assert len([message for message in bot.sent if message.buttons]) == 1
    assert len([key for key in chat.storage.module_state.get_all(1, "llm") if key.startswith("action.")]) == 1


def test_the_same_reminder_written_a_little_differently_is_confirmed_once(chat, bot, model):
    model.script = [calls(("reminder_add", {'content': "Results", 'date': tomorrow()})),
                    calls(("reminder_add", {'content': " Results ", 'date': tomorrow()})),
                    [("answer", "Confirm.")]]
    say(chat, "remind me tomorrow")
    assert len([message for message in bot.sent if message.buttons]) == 1


def with_handler(app, monkeypatch, name: str, handler) -> None:
    found = app.registry.get("reminder")
    monkeypatch.setattr(found, "actions", [replace(action, handler=handler) if action.name == name else action
                                           for action in found.actions])


def test_a_result_that_is_not_plain_json_still_reaches_the_model(chat, bot, model, monkeypatch):
    with_handler(chat, monkeypatch, "list", lambda _ctx: Outcome.done([{'when': datetime(2027, 1, 5, 9, 30)}]))
    model.script = [calls(("reminder_list", {})), [("answer", "One.")]]
    say(chat, "list them")
    assert results(model) == [{'status': "done", 'result': [{'when': "2027-01-05 09:30:00"}]}]
    assert answers(bot) == ["One."]


def test_a_crash_inside_the_loop_is_reported_as_no_answer(chat, bot, model, monkeypatch):
    def crash(*_args):
        raise RuntimeError("bug")

    monkeypatch.setattr(llm, "perform", crash)
    model.script = [calls(("reminder_list", {})), [("answer", "One.")]]
    say(chat, "list them")
    assert answers(bot) == ["The language model did not answer 💔"]


def test_the_outcome_comes_as_a_new_message_when_the_question_cannot_be_rewritten(chat, bot, model, monkeypatch):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    monkeypatch.setattr(Ctx, "edit", lambda *_args: False)
    press(chat, "llm:confirm:" + pending_key(chat))
    assert bot.last.text.startswith("<b>🔔 Reminders:</b>\n\nThe reminder has been set ✅")
    assert len(reminders(chat)) == 1


def test_calls_without_an_id_get_ids_that_never_repeat(chat, monkeypatch):
    lines = ['data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"reminder_list"}},'
             '{"index":1,"function":{"name":"reminder_list"}}]},"finish_reason":"tool_calls"}]}', "data: [DONE]"]
    first = wire(chat, monkeypatch, lines)[1][-1][1]
    second = wire(chat, monkeypatch, lines)[1][-1][1]
    ids = [call['id'] for call in first + second]
    assert len(set(ids)) == 4 and all(one.startswith("call_") for one in ids)


def test_arguments_that_are_not_json_go_back_to_the_server_as_json(chat, bot, model):
    model.script = [calls(("reminder_list", "{not json")), [("answer", "Sorry.")]]
    say(chat, "list them")
    assert model.asked[1][-2]['tool_calls'][0]['function']['arguments'] == "{}"


def test_after_only_confirmations_the_model_answers_the_rest_without_tools(chat, bot, model):
    model.script = [calls(("reminder_add", {'content': "Results", 'date': tomorrow()})),
                    [("answer", "And yes, it will be sunny.")]]
    say(chat, "remind me tomorrow, and will it be sunny?")
    assert len(model.asked) == 2 and model.tools[0] and model.tools[1] == model.tools[0]
    assert results(model) == [{'status': "pending_confirmation", 'summary': "Do you want me to set this reminder?\n"
                               "Content: Results\nDate: " + tomorrow()}]
    assert answers(bot)[-2] == "And yes, it will be sunny."
    assert bot.sent[-1].text.startswith("<b>🔔 Reminders:</b>") and bot.sent[-1].buttons
    assert [role for _, role, _ in stored(chat)] == ["user", "action", "assistant"]


def test_the_rules_keep_ids_dates_and_other_people_out_of_the_answer(chat, bot, model):
    say(chat, "hello")
    assert "never show them to the user" in model.systems[0]
    assert "give the date and time only when someone asks for them" in model.systems[0]
    assert "never guess or make up the data of other people" in model.systems[0]
    assert "The user sees your thinking too" in model.systems[0]


def test_a_read_next_to_a_confirmation_lets_the_model_answer(chat, bot, model):
    model.script = [calls(("reminder_list", {}), ("reminder_add", {'content': "Results", 'date': tomorrow()})),
                    [("answer", "Nothing yet, confirm the new one.")]]
    say(chat, "what do I have, and remind me tomorrow")
    assert [result['status'] for result in results(model)] == ["done", "pending_confirmation"]
    assert answers(bot)[-2] == "Nothing yet, confirm the new one."


def test_a_confirmation_older_than_a_day_no_longer_works(chat, bot, model, monkeypatch):
    add_reminder(model)
    say(chat, "remind me tomorrow")
    key = "action." + pending_key(chat)
    pending = json.loads(not_none(chat.storage.module_state.get(1, "llm", key)))
    old = (datetime.now() - timedelta(seconds=llm.confirm_within + 60)).isoformat(timespec="seconds")
    chat.storage.module_state.set(1, "llm", key, json.dumps(pending | {'at': old}))
    press(chat, "llm:confirm:" + key[len("action."):])
    assert bot.last.text == "Sorry, this button does not work anymore... 😥"
    assert reminders(chat) == []


def test_old_confirmations_are_forgotten_when_a_new_one_comes(chat, bot, model):
    old = (datetime.now() - timedelta(seconds=llm.confirm_within + 60)).isoformat(timespec="seconds")
    chat.storage.module_state.set(1, "llm", "action.stale", json.dumps({'at': old}))
    chat.storage.module_state.set(1, "llm", "action.unknown", "{}")
    add_reminder(model)
    say(chat, "remind me tomorrow")
    keys = [key for key in chat.storage.module_state.get_all(1, "llm") if key.startswith("action.")]
    assert len(keys) == 1 and keys[0] not in ("action.stale", "action.unknown")


# ----- web -----

public = "93.184.216.34"


class Page:
    def __init__(self, status: int = 200, payload=None):
        self.status_code, self.payload = status, payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        if self.payload is None:
            raise requests.JSONDecodeError("Expecting value", "", 0)
        return self.payload


class Got:
    def __init__(self, body: bytes = b"", kind: str = "text/html; charset=utf-8", status: int = 200,
                 location: str = ""):
        self.status_code, self.body, self.is_redirect = status, body, bool(location)
        self.headers = {'content-type': kind} | ({'location': location} if location else {})

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def iter_content(self, size: int):
        return iter(self.body[start:start + size] for start in range(0, len(self.body), size))


class Web:
    def __init__(self):
        self.hosts: dict[str, list[str]] = {}
        self.pages: dict[str, Got] = {}
        self.answers: list = [Page(payload=engine(("https://example.com/news?id=1", "Example news", "Fresh news")))]
        self.searches: list[dict] = []
        self.opened: list[str] = []
        self.sessions: list = []

    def resolve(self, host, port, **options):
        if self.hosts.get(host) == []:
            raise OSError("no such host")
        addresses = self.hosts.get(host) or ([host] if re.fullmatch(r"[\d.]+|[0-9a-f:]+", host) else [public])
        return [(2, options.get('type', 0), 6, "", (address, port)) for address in addresses]

    def post(self, url, **options):
        self.searches.append({'url': url} | options)
        answer = self.answers[min(len(self.searches), len(self.answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def session(self):
        web = self

        class Session:
            trust_env = True
            proxies: dict[str, str] = {}

            def __enter__(self):
                web.sessions.append(self)
                return self

            def __exit__(self, *_):
                return False

            @staticmethod
            def get(url, **_options):
                web.opened.append(url)
                return web.pages.get(url) or Got(status=404)

        return Session()


def engine(*found: tuple[str, str, str]) -> dict:
    return {'success': True, 'data': {'web': [{'url': url, 'title': title, 'description': snippet, 'position': number}
                                              for number, (url, title, snippet) in enumerate(found, 1)]}}


def article(text: str = "The main story. " * 20) -> bytes:
    return ("<html><head><title>  The  story </title><script>var secret = 1;</script></head><body>"
            "<nav>Home | News</nav><header>Site</header><article><h1>Headline</h1><p>" + text + "</p></article>"
            "<aside>Ads</aside><footer>Contact</footer></body></html>").encode()


@pytest.fixture
def web(monkeypatch) -> Web:
    fake = Web()
    monkeypatch.setattr("core.web.socket.getaddrinfo", fake.resolve)
    monkeypatch.setattr("modules.external.llm.module.requests.Session", fake.session)
    monkeypatch.setattr("modules.external.llm.module.requests.post", fake.post)
    return fake


def used(chat, model, text: str, *rounds: tuple[str, dict]) -> list[dict]:
    model.script = [calls(one) for one in rounds] + [[("answer", "Done")]]
    say(chat, text)
    return [results(model, number)[-1] for number in range(1, len(rounds) + 1)]


def test_the_search_results_are_read_from_the_answer():
    found = engine(("https://example.com/żółw?a=1", "First  one", "Short   text"), ("https://second.org/", "", ""),
                   ("ftp://files.org/", "Files", ""), ("javascript:alert(1)", "Script", ""))
    found['data']['web'] += [{'title': "No address"}, "not a result"]
    assert llm.found_in(found) == [
        {'title': "First one", 'url': "https://example.com/żółw?a=1", 'snippet': "Short text"},
        {'title': "", 'url': "https://second.org/", 'snippet': ""}]


@pytest.mark.parametrize("payload", [None, [], {}, {'data': None}, {'data': {'web': None}}, {'data': "x"}])
def test_an_odd_answer_of_the_search_has_no_results(payload):
    assert llm.found_in(payload) == []


def test_a_search_keeps_the_best_five():
    sites = ["https://site" + str(number) + ".com/" for number in range(8)]
    assert [one['url'] for one in llm.found_in(engine(*[(site, "Site", "") for site in sites]))] == sites[:5]


def test_a_search_goes_to_firecrawl_without_a_key(chat, model, web):
    said = used(chat, model, "what is new?", ("llm_search", {'query': " news "}))
    assert len(web.searches) == 1 and web.searches[0]['url'] == "https://api.firecrawl.dev/v2/search"
    assert web.searches[0]['json'] == {'query': "news", 'limit': 5} and 'headers' not in web.searches[0]
    assert said[0]['result'] == [{'title': "Example news", 'url': "https://example.com/news?id=1",
                                  'snippet': "Fresh news"}]
    assert said[0]['status'] == "done" and "end with the address of the page" in said[0]['note']


def test_a_number_nobody_has_read_is_sent_back_once(chat, bot, model, web):
    model.script = [calls(("llm_search", {'query': "rate"})), [("answer", "It is 4.32.")], [("answer", "It is 4.33.")]]
    say(chat, "the rate?")
    assert len(model.asked) == 3 and "a number that is in nothing you have read" in model.raw[2][-1]['content']
    assert bot.last.text == "It is 4.33." and [role for _, role, _ in stored(chat)] == ["user", "action", "assistant"]


@pytest.mark.parametrize("read, answer", [
    ("12.3456", "The 12.3456 you gave is 12.35."), ("news", "On 13.12.2026."), ("news", "Fresh news."),
    ("news", "See https://example.com/4.32"), ("18.00", "At 18:00."), ("7:30 pm", "O 19:30."), ("08:00", "At 8:00."),
    ("18:00", "O 18.00."), ("on 2026-03-09", "Dnia 9.03."), ("1234", "It has 1.234 rooms."),
    ("1,234.56", "Kosztuje 1 234,56 zł."), ("1 234,56", "It costs 1,234.56."), ("38036118", "38.04 million people."),
    ("3-1", "It ended 3:1."), ("13.12.2026", "Dnia 13.12."), ("14 grudnia 2031", "Dnia 14.12."),
    ("December 14, 2031", "On 14.12."), ("9 am - 5 pm", "Otwarte 9:00-17:00."), ("w godz. 8-16", "Od 8:00 do 16:00."),
    ("2031-12-14T18:05:00+01:00", "O 18:05."), ("25-20", "Set 25:20."), ("3.13.1", "Python 3.13.")])
def test_numbers_written_another_way_pass(chat, model, web, read, answer):
    model.script = [calls(("llm_search", {'query': "rate"})), [("answer", answer)]]
    say(chat, "is it " + read + "?")
    assert len(model.asked) == 2


@pytest.mark.parametrize("read, answer", [("18:00", "At 19:15."), ("4.2537", "It is 4.74."), ("1234", "It is 1.235."),
                                          ("38036118", "39.04 million people."),
                                          ("14 grudnia 2031", "Dnia 14.11."), ("9 am", "At 10:00.")])
def test_numbers_nobody_wrote_are_sent_back(chat, model, web, read, answer):
    model.script = [calls(("llm_search", {'query': "rate"}))] + [[("answer", answer)]] * 4
    say(chat, "is it " + read + "?")
    assert len(model.asked) == 3


def test_an_answer_is_sent_back_only_once(chat, bot, model, web):
    model.script = [calls(("llm_search", {'query': "rate"}))] + [[("answer", "It is 4.3" + str(number) + ".")]
                                                                 for number in (2, 5, 8)]
    say(chat, "the rate?")
    assert len(model.asked) == 3 and bot.last.text == "It is 4.35."


@pytest.mark.parametrize("second", [[], [("thinking", "Hmm.")], [("answer", "\n")]])
def test_the_first_answer_stays_when_the_correction_is_empty(chat, bot, model, web, second):
    model.script = [calls(("llm_search", {'query': "rate"})), [("answer", "It is 4.32.")], second, second]
    say(chat, "the rate?")
    assert bot.last.text == "It is 4.32." and stored(chat)[-1][2] == "It is 4.32."


def test_the_first_answer_stays_when_the_correction_fails(chat, bot, model, web, monkeypatch):
    model.script = [calls(("llm_search", {'query': "rate"})), [("answer", "It is 4.32.")]]
    stream = model.stream

    def broken(*arguments):
        if len(model.asked) == 2:
            raise requests.ConnectionError("gone")
        yield from stream(*arguments)

    monkeypatch.setattr(llm, "stream", broken)
    say(chat, "the rate?")
    assert bot.last.text == "It is 4.32."


def test_the_notes_for_the_model_are_not_stored(chat, model, web):
    web.pages["https://example.com/news?id=1"] = Got(article())
    found, page = used(chat, model, "news?", ("llm_search", {'query': "news"}),
                       ("llm_fetch", {'url': "https://example.com/news?id=1"}))
    assert "the best of these pages" in found['note'] and "the best of these pages" not in page['note']
    assert "end with the address" in found['note'] and "end with the address" in page['note']
    assert not any("end with the address" in content for _, _, content in stored(chat))


def test_numbers_are_not_checked_without_the_web(chat, model):
    model.answer = [("answer", "It is 4.32.")]
    say(chat, "2.16 times 2?")
    assert len(model.asked) == 1


def test_a_search_looks_in_the_country_of_the_language(chat, model, web):
    chat.storage.settings.set_language(1, "pl")
    used(chat, model, "co nowego?", ("llm_search", {'query': "wiadomości"}))
    assert web.searches[0]['json'] == {'query': "wiadomości", 'limit': 5, 'location': "Poland"}


def test_the_first_results_bring_the_beginning_of_their_pages(chat, model, web):
    web.answers = [Page(payload=engine(("https://a.com/", "A", "a"), ("https://b.com/", "B", "b"),
                                       ("https://c.com/", "C", "c")))]
    web.pages["https://a.com/"] = Got(article("Story " * 400))
    web.pages["https://b.com/"] = Got(status=301, location="https://b.com/home")
    web.pages["https://b.com/home"] = Got(b"Short page", kind="text/plain")
    found = used(chat, model, "news?", ("llm_search", {'query': "news"}))[0]['result']
    assert found[0]['text'].startswith("Headline\nStory Story") and found[0]['text'].endswith("…")
    assert len(found[0]['text']) == llm.preview_size
    assert found[1] == {'title': "B", 'url': "https://b.com/", 'snippet': "b", 'text': "Short page"}
    assert 'text' not in found[2] and "https://c.com/" not in web.opened
    assert "https://b.com/home" in llm.json.loads(chat.storage.module_state.get(1, "llm", "seen"))


def test_a_page_that_cannot_be_read_leaves_its_result_as_it_is(chat, model, web):
    web.hosts['example.com'] = ["10.0.0.1"]
    found = used(chat, model, "news?", ("llm_search", {'query': "news"}))[0]
    assert found['status'] == "done" and found['result'] == [
        {'title': "Example news", 'url': "https://example.com/news?id=1", 'snippet': "Fresh news"}]


@pytest.mark.parametrize("status", [401, 402, 429])
def test_the_key_searches_when_firecrawl_refuses_without_it(chat, model, web, monkeypatch, status):
    configure(chat, monkeypatch, {'firecrawl_key': "not-a-real-key"}, llm_url="http://model.local/v1",
              llm_model="small")
    web.answers = [Page(status), Page(payload=engine(("https://example.com/k", "With the key", "")))]
    said = used(chat, model, "news?", ("llm_search", {'query': "news"}))
    assert 'headers' not in web.searches[0]
    assert web.searches[1]['headers'] == {'Authorization': "Bearer not-a-real-key"}
    assert said[0]['result'][0]['title'] == "With the key"


@pytest.mark.parametrize("given, problem", [
    ([Page(429)], "The search engine is not taking questions right now - try later"),
    ([Page(402)], "The search engine is not taking questions right now - try later"),
    ([Page(payload=engine())], "The search found nothing"),
    ([Page(payload={'success': False, 'error': "x"})], "The search found nothing"),
    ([Page(500)], "The page or the search engine did not answer"),
    ([Page(200)], "The page or the search engine did not answer"),
    ([requests.ConnectionError("down")], "The page or the search engine did not answer"),
    ([requests.Timeout("slow")], "The page or the search engine did not answer")])
def test_a_search_that_gives_nothing_is_refused(chat, model, web, given, problem):
    web.answers = given
    assert used(chat, model, "news?", ("llm_search", {'query': "news"})) == [{'status': "refused",
                                                                              'problem': problem}]
    assert len(web.searches) == 1


def test_the_key_that_is_refused_too_ends_the_search(chat, model, web, monkeypatch):
    configure(chat, monkeypatch, {'firecrawl_key': "not-a-real-key"}, llm_url="http://model.local/v1",
              llm_model="small")
    web.answers = [Page(429), Page(401)]
    said = used(chat, model, "news?", ("llm_search", {'query': "news"}))
    assert said[0]['problem'] == "The search engine is not taking questions right now - try later"


def test_a_page_from_the_search_results_is_read(chat, model, web):
    web.pages["https://example.com/news?id=1"] = Got(article())
    said = used(chat, model, "what is new?", ("llm_search", {'query': "news"}),
                ("llm_fetch", {'url': "https://example.com/news?id=1#top"}))[-1]
    assert said['status'] == "done"
    assert said['result'] | {'text': ""} == {'url': "https://example.com/news?id=1", 'title': "The story", 'part': 1,
                                             'parts': 1, 'text': ""}
    assert said['result']['text'].startswith("Headline\nThe main story.")
    assert all(word not in said['result']['text'] for word in ("secret", "Home", "Site", "Ads", "Contact"))
    assert web.sessions[0].trust_env is False


def test_a_page_the_user_sent_is_read(chat, model, web):
    web.pages["https://example.com/a"] = Got(b"plain words", kind="text/plain")
    said = used(chat, model, "what is on https://example.com/a?", ("llm_fetch", {'url': "https://example.com/a"}))
    assert said[0]['result'] == {'url': "https://example.com/a", 'title': "", 'part': 1, 'parts': 1,
                                 'text': "plain words"}


def test_an_address_never_seen_is_never_opened(chat, model, web):
    said = used(chat, model, "hi", ("llm_fetch", {'url': "https://evil.example/?data=secret"}))
    assert said == [{'status': "refused", 'problem': "Only addresses from the search results or from the user are "
                                                     "opened - search first"}]
    assert web.opened == []


# noinspection HttpUrlsUsage
@pytest.mark.parametrize("url", ["http://localhost/", "http://192.168.0.2:8001/v1", "http://169.254.169.254/latest",
                                 "http://[::1]/", "http://2130706433/", "http://mixed.example/"])
def test_an_address_in_the_local_network_is_never_opened(chat, model, web, url):
    web.hosts.update({'localhost': ["127.0.0.1"], '2130706433': ["127.0.0.1"], 'mixed.example': [public, "10.0.0.5"]})
    said = used(chat, model, "look at " + url, ("llm_fetch", {'url': url}))
    assert said == [{'status': "refused", 'problem': "This address leads to a local network, which is never opened"}]
    assert web.opened == []


# noinspection HttpUrlsUsage
def test_a_redirect_into_the_local_network_is_refused(chat, model, web):
    web.pages["https://example.com/a"] = Got(status=302, location="http://192.168.0.2/admin")
    said = used(chat, model, "read https://example.com/a", ("llm_fetch", {'url': "https://example.com/a"}))
    assert said[0]['problem'] == "This address leads to a local network, which is never opened"
    assert web.opened == ["https://example.com/a"]


def test_a_redirect_to_another_public_page_is_followed(chat, model, web):
    web.pages["https://example.com/a"] = Got(status=301, location="/b")
    web.pages["https://example.com/b"] = Got(b"moved here", kind="text/plain")
    said = used(chat, model, "read https://example.com/a", ("llm_fetch", {'url': "https://example.com/a"}))
    assert said[0]['result']['url'] == "https://example.com/b" and said[0]['result']['text'] == "moved here"
    assert "https://example.com/b" in llm.json.loads(chat.storage.module_state.get(1, "llm", "seen"))


def test_pages_are_read_through_the_gate(chat, model, web):
    web.pages["https://example.com/a"] = Got(b"a page", kind="text/plain")
    used(chat, model, "read https://example.com/a", ("llm_fetch", {'url': "https://example.com/a"}))
    assert [session.proxies for session in web.sessions] == [proxies()]


@pytest.mark.parametrize("page, problem", [
    (Got(b"%PDF", kind="application/pdf"), "This page is neither text nor HTML, so it cannot be read"),
    (Got(status=404), "The page answered with error 404"),
    (Got(status=302, location="https://example.com/a"), "The page redirects too many times"),
    (Got(b"<html><body><script>app()</script></body></html>"), "There is no text on this page")])
def test_a_page_that_cannot_be_read_is_refused(chat, model, web, page, problem):
    web.pages["https://example.com/a"] = page
    said = used(chat, model, "read https://example.com/a", ("llm_fetch", {'url': "https://example.com/a"}))
    assert said == [{'status': "refused", 'problem': problem}]


def test_a_page_that_does_not_answer_is_refused(chat, model, web):
    web.hosts['gone.example'] = []
    said = used(chat, model, "read https://gone.example/", ("llm_fetch", {'url': "https://gone.example/"}))
    assert said[0]['problem'] == "The page or the search engine did not answer"


def test_a_long_page_comes_in_parts(chat, model, web):
    text = "\n".join("Line " + str(number) + " " + "x" * 90 for number in range(100))
    web.pages["https://example.com/a"] = Got(text.encode(), kind="text/plain")
    said = used(chat, model, "read https://example.com/a", ("llm_fetch", {'url': "https://example.com/a"}),
                ("llm_fetch", {'url': "https://example.com/a", 'part': 2}),
                ("llm_fetch", {'url': "https://example.com/a", 'part': 3}))
    first, second = said[0]['result'], said[1]['result']
    assert (first['part'], first['parts'], second['part']) == (1, 2, 2)
    assert first['text'].startswith("Line 0 ") and second['text'].endswith("Line 99 " + "x" * 90)
    assert len(first['text']) <= llm.web_part and first['text'] + "\n" + second['text'] == text
    assert said[2] == {'status': "refused", 'problem': "This page has only this many parts - 2"}


def test_a_huge_page_is_read_only_up_to_the_limit(monkeypatch):
    monkeypatch.setattr(llm, "web_size", 100)
    assert len(llm.body_of(Got(b"x" * 1000))) == 100  # type: ignore[arg-type]


def test_the_main_part_of_a_page_is_read():
    title, text = llm.page_text(article("Story " * 50), "text/html")
    assert title == "The story" and text.startswith("Headline\nStory Story")
    short = b"<html><body><nav>Menu</nav><main>Too short</main><p>Body <b>text</b>, inline</p></body></html>"
    assert llm.page_text(short, "text/html") == ("", "Too short\nBody text, inline")
    table = b"<table><tr><th>Code</th><th>Rate</th></tr><tr><td>EUR</td><td>4,4673</td></tr></table>"
    assert llm.page_text(table, "text/html")[1] == "Code | Rate |\nEUR | 4,4673 |"


def test_a_long_result_is_kept_short_in_the_history(chat, model, web):
    text = "\n".join("Line " + str(number) + " " + "x" * 90 for number in range(50))
    web.pages["https://example.com/a"] = Got(text.encode(), kind="text/plain")
    said = used(chat, model, "read https://example.com/a", ("llm_fetch", {'url': "https://example.com/a"}))
    assert said[0]['result']['text'] == text
    action = next(json.loads(content) for _, role, content in stored(chat) if role == "action")
    assert action['said']['cut'] is True and len(action['said']['result']) == llm.kept_size
    say(chat, "and?")
    replayed = [one for one in model.asked[-1] if one['role'] == "tool"]
    assert json.loads(replayed[0]['content'])['cut'] is True


def test_a_short_result_is_kept_whole_in_the_history():
    said = {'status': "done", 'result': [{'title': "A", 'url': "https://a.com/"}]}
    assert llm.for_history(said) is said
    assert llm.for_history({'status': "refused", 'problem': "x" * 5000})['problem'] == "x" * 5000


def test_the_web_rules_come_with_the_web_tools_only(chat, bot, model, monkeypatch):
    say(chat, "hello")
    assert "With the web tools you search the web" in model.systems[-1]
    assert "Count relative times (in 20 minutes, tomorrow, on Monday)" in model.systems[-1]
    offered = llm.offered
    monkeypatch.setattr(llm, "offered", lambda ctx: [pair for pair in offered(ctx) if pair[0].name != "llm"])
    say(chat, "again")
    assert "With the web tools" not in model.systems[-1] and "With the tools you act" in model.systems[-1]


# ----- longer work of other modules -----

@pytest.fixture
def notes(chat):
    found = Module(name="notes", requires=["llm"])

    @found.action("step", is_step=True)
    def step(_ctx) -> Outcome:
        return Outcome.done("ok")

    @found.action("show")
    def show(_ctx) -> Outcome:
        return Outcome.done("ok", view=View("Look", heading=None, buttons=[Button("Press", "press")]))

    @found.action("sure", is_confirmed=True)
    def sure(_ctx) -> Outcome:
        return Outcome.ask("Sure?", lambda: "Did it", view=lambda ctx: View("After " + str(ctx.user.id), heading=None))

    @found.callback("chosen", is_background=True)
    def chosen(ctx) -> None:
        ctx.ask("llm", "go_on", ctx.ask("llm", "held_words") + " - work on it")

    @found.file(".note")
    def read(_ctx, name: str, file_id: str) -> Outcome:
        if file_id == "which":
            return Outcome.done("Note", view=View("Which one?", heading=None, buttons=[Button("This", "chosen")]))
        return Outcome.refused("No <b>notes</b>") if file_id == "bad" else Outcome.done("Note &lt;1&gt; of " + name)

    chat.registry.add(found)
    return chat


def note_file(file_id: str) -> dict:
    return {'document': {'file_id': file_id, 'file_unique_id': file_id, 'file_name': "a.note", 'file_size': 9}}


def test_steps_of_longer_work_do_not_use_up_the_rounds(notes, model):
    model.script = [calls(("notes_step", {})) for _ in range(llm.tool_rounds + 4)]
    say(notes, "work")
    assert len(model.asked) == llm.tool_rounds + 5
    model.script, model.answer = [], calls(("notes_step", {}))
    model.asked.clear()
    say(notes, "work")
    assert len(model.asked) == llm.tool_rounds + llm.step_rounds + 2


def test_what_a_module_shows_comes_below_the_answer_with_its_own_buttons(notes, bot, model):
    model.script = [calls(("notes_show", {}), ("notes_show", {})), [("answer", "Here")]]
    say(notes, "show me")
    assert [message.text for message in bot.sent[-2:]] == ["Here", "Look"]
    assert bot.last.buttons == [("Press", "notes:press")] and loud(bot) == ["Look"]


def test_a_thing_shown_without_a_word_is_answer_enough(notes, bot, model):
    model.script = [calls(("notes_show", {})), []]
    say(notes, "show me")
    assert answers(bot) == ["Look"]


def test_a_file_another_module_reads_comes_as_its_words(notes, bot, model):
    send(notes, note_file("good"), "read it")
    assert model.asked[0][-1]['content'] == "[File: a.note]\nNote <1> of a.note\nread it"


def test_links_in_a_file_of_another_module_are_not_opened(notes, model, web):
    for module in (notes.registry.get("notes"),):
        module.readers.clear()

        @module.file(".note")
        def read(_ctx, _name: str, _file_id: str) -> Outcome:
            return Outcome.done("See https://example.com/secret")

    model.script = [calls(("llm_fetch", {'url': "https://example.com/secret"})), [("answer", "No")]]
    send(notes, note_file("good"), "read it")
    assert results(model)[0]['status'] == "refused" and web.opened == []


def test_held_messages_stay_when_the_assistant_is_busy(notes, bot, model, monkeypatch):
    send(notes, note_file("which"), "read it")
    monkeypatch.setattr(llm, "answering", {1})
    press(notes, "notes:chosen")
    assert model.asked == []
    monkeypatch.setattr(llm, "answering", set())
    press(notes, "notes:chosen")
    assert model.asked[0][-1]['content'].endswith("read it\nread it - work on it")


def test_deleting_the_history_forgets_the_words_and_the_held_files(notes, model):
    say(notes, "my number is 4711")
    send(notes, note_file("which"), "read it")
    keep(notes, "Plan")
    state = notes.storage.module_state
    assert all(state.get(1, "llm", key) for key in ("said", "held", "work"))
    press(notes, "llm:wipe_confirmed")
    assert not any(state.get(1, "llm", key) for key in ("said", "held", "work", "last_at"))


def test_the_words_of_the_person_belong_to_one_conversation(notes, model):
    partner = Module(name="partner", requires=["llm"])
    ctx = Ctx(notes.services, partner, User(1, "First", "Last", "username", Role.GUEST, "en", True))
    say(notes, "first")
    say(notes, "second")
    assert ctx.ask("llm", "said") == "\nfirst\nsecond"
    press(notes, "llm:fresh")
    say(notes, "third")
    assert ctx.ask("llm", "said") == "\nthird"
    keep(notes, "Plan", 1)
    assert ctx.ask("llm", "said") == ""


def test_a_file_another_module_refuses_is_answered_with_its_reason(notes, bot, model):
    send(notes, note_file("bad"))
    assert answers(bot) == ["No <b>notes</b>"] and model.asked == []


def test_a_module_kept_out_reads_no_files(notes, bot, model):
    notes.storage.module_state.set(1, "llm", "off.notes", "1")
    bot.downloads["good"] = b"plain words"
    send(notes, note_file("good"))
    assert model.asked[0][-1]['content'] == "[File: a.note]\nplain words"


def test_a_file_with_a_question_waits_for_the_answer_before_the_model_is_asked(notes, bot, model):
    send(notes, note_file("which"), "first words")
    send(notes, note_file("which"), "second words")
    assert answers(bot) == ["Which one?", "Which one?"] and model.asked == []
    press(notes, "notes:chosen")
    assert model.asked[0][-1]['content'] == ("[File: a.note]\nNote\nfirst words\n[File: a.note]\nNote\nsecond words\n"
                                             "first words\nsecond words - work on it")
    press(notes, "notes:chosen")
    assert model.asked[1][-1]['content'] == " - work on it"


def test_what_the_person_said_is_kept_apart_from_files(notes, model):
    say(notes, "hello")
    send(notes, note_file("good"), "read it")
    ctx = Ctx(notes.services, Module(name="partner", requires=["llm"]),
              User(1, "First", "Last", "username", Role.GUEST, "en", True))
    assert ctx.ask("llm", "said").split("\n") == ["", "hello", "read it"] and ctx.ask("llm", "turn") == "3"
    press(notes, "llm:fresh")
    assert ctx.ask("llm", "said") == ""


def test_what_a_module_shows_after_a_confirmed_action_waits_for_the_button(notes, bot, model):
    model.script = [calls(("notes_sure", {})), [("answer", "Press")]]
    say(notes, "do it")
    assert "After 1" not in [message.text for message in bot.sent]
    press(notes, bot.last.buttons[0][1])
    assert bot.last.text == "After 1" and bot.edited[-1].text.endswith("Did it")
