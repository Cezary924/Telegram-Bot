import base64
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import partial
from typing import Callable
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

from core.api import Action, Button, Ctx, Html, JobCtx, Module, Outcome, UserState, View, bold, escape, italic, \
    labelled, plain
from core.web import Blocked, check_address, proxies

module = Module(name="llm", place=20, is_guarded=True, is_assistant=True,
                config_keys=["llm_url", "llm_model", "llm_prompt"], tokens=["llm_key", "firecrawl_key"],
                icons={'name': "🤖", 'title': "🤖", 'new': "🆕", 'continue': "▶️", 'settings_button': "⚙️",
                       'thinking_mode': "💭", 'thinking_on': "💭", 'thinking_off': "⚡", 'waiting': "🔍",
                       'writing': "✍️", 'thinking': "💭", 'reasoning': "💭", 'history': "📜", 'resume': "▶️",
                       'export': "📄", 'delete': "🗑️", 'modules': "🧩",
                       'keeping': "⏳", 'wipe': "🗑️", 'conversation': "💬", 'previous': "⬅️", 'next': "➡️"},
                endings={'how': "😊", 'fresh_done': "✅", 'failed': "💔", 'empty': "🤷", 'not_configured': "🔧",
                         'busy': "⏳", 'resumed': "✅", 'deleted': "✅", 'wiped': "✅", 'gone': "💔",
                         'too_big': "📦", 'unreadable': "💔", 'unsupported': "🤷", 'confirm': "👇",
                         'cancelled': "❌", 'too_long': "💔"})

priority = -100
continue_within = 15 * 60
ask_within = 60 * 60
work_continue_within = 24 * 60 * 60
work_ask_within = 30 * 24 * 60 * 60
history_messages = 20
history_characters = 10000
edit_every = 3.0
tick = 1.5
message_limit = 4096
part_size = 3500
live_tail = 3500
thinking_tail = 300
timeouts = (10, 900)
conversation_key = "conversation"
window_key = "window"
last_key = "last_at"
work_key = "work"
turn_key = "turn"
said_key = "said"
said_size = 10000
held_key = "held"
thinking_key = "thinking"
pending_prefix = "pending."
page_size = 8
title_size = 40
opening_size = 300
keep_choices = [0, 7, 30, 90]
default_keep = 90
forget_every = 60 * 60
date_format = "%Y-%m-%d %H:%M"
media_kinds = ("photo", "document", "sticker", "animation", "location", "venue", "contact", "poll", "dice")
filed_kinds = ("animation", "document")
frames_per_film = 4
frame_scale = "scale='min(768,iw)':-2"
writing_size = 1024 * 1024
writing_characters = 12000
description_size = 300
album_wait = 1.5
convert_timeout = 120
tool_rounds = 6
step_rounds = 20
kept_size = 2000
seen_key = "seen"
seen_size = 50
search_url = "https://api.firecrawl.dev/v2/search"
regions = {'pl': ("Poland", "pl-PL,pl;q=0.9,en;q=0.8")}
default_region = ("", "en-US,en;q=0.9")
search_results = 5
previewed = 2
preview_size = 1500
snippet_size = 300
web_timeouts = (5, 15)
web_deadline = 25
web_size = 2 * 1024 * 1024
web_part = 6000
web_redirects = 5
web_kinds = ("text/html", "application/xhtml+xml", "text/plain")
browser = {'User-Agent': "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/139.0.0.0 Safari/537.36",
           'Accept': "text/html,application/xhtml+xml;q=0.9,text/plain;q=0.8,*/*;q=0.5"}
dropped_tags = ["script", "style", "noscript", "template", "svg", "iframe", "nav", "header", "footer", "aside", "form"]
main_parts = "article, main, [role=main], #content, #main, .post-content, .entry-content, .article-body"
main_size = 200
block_tags = ["address", "article", "blockquote", "br", "dd", "div", "dl", "dt", "figcaption", "h1", "h2", "h3", "h4",
              "h5", "h6", "hr", "li", "main", "ol", "p", "pre", "section", "table", "tr", "ul"]
link_pattern = re.compile(r"https?://[^\s<>\"']+")
link_ends = ".,;:!?)]}'\""
confirm_within = 24 * 60 * 60
action_prefix = "action."
action_role = "action"
speakers = {'user': "export_you", action_role: "export_action"}
off_prefix = "off."
note_size = 300
thinking_limit = 20000
loop_least = {'thinking': 400, 'answer': 600}
loop_span = 200
loop_run = 6
loop_times = 3
loop_new = 2
loop_check = 200
few_size = 600
few_signs = 8
answer_limit = 20000
on_mark = "✅ "
off_mark = "⬜ "
weekdays = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
private_pattern = re.compile("|".join([
    r"\b(?:looking at|according to|as per|per|based on|follow(?:ing)?|check(?:ing)?|implied by|against)"
    r" (?:(?:the|all|my|these|those|prompt|developer|system) )*(?:instructions?|guidelines|rules)\b",
    r"\binstructions? (?:also |here |above |don't |do not |doesn't )*"
    r"(?:say|specif|state|mention|require|tell|list|impl)",
    r"\[(?:the user|użytkownik):",
    r"system[ -]?(?:prompt|message|instruction|note|rule)s?", r"\bpromp[tc]", r"systemow",
    r"\bthe system (?:says|said|tells|told|wants|asks|asked|instructs|instructed|requires|notes|mentions|states)",
    r"developer (?:message|instruction|prompt)s?",
    r"\b(?:my|these|those|system|given|above|earlier|previous|the) (?:instructions|guidelines|rules) "
    r"(?:say|said|tell|told|state|stated|ask|asked|require|required|mention|mentioned|forbid|want)",
    r"\baccording to (?:the|my|these) (?:instructions|guidelines|rules|context)",
    r"\b(?:my|these|those|system|given|developer) (?:instructions|guidelines)",
    r"\bI(?:['’]m| am| was|['’]ve been| have been) (?:told|instructed|not allowed|forbidden)",
    r"\bI (?:must not|mustn['’]t|should not|shouldn['’]t|cannot|can['’]t) (?:reveal|mention|show|disclose)",
    r"\bnot to (?:reveal|mention|show|disclose)", r"\bonly for me\b", r"\btool names?\b", r"\bnames? of the tools\b",
    r"(?:moje|moich|moimi|te|tych|tymi|zgodnie z) (?:instrukcj|zasad|wytyczn)",
    r"(?:instrukcj|zasad|wytyczn)\w* (?:mówi|każ|zabrani|wymag|nakaz|zakaz|pozwal)",
    r"\b(?:kazano|napisano|powiedziano|polecono) mi",
    r"\b(?:nie wolno mi|nie mogę|nie powinienem|nie powinnam|mam nie|żeby nie) (?:ujawni|zdradz|pokaz|wspomin|podawa)",
    r"\btylko dla mnie\b", r"\bnazw\w* narzędzi"]), re.IGNORECASE)
number_pattern = re.compile(r"(?<![\d.,:])(?:\d{1,3}(?:[ \u00a0\u202f.,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
                            r"(?![.,:]?\d)")
clock_pattern = re.compile(r"(?<![\d.,:])(\d{1,2})[:.](\d{2})(?::\d{2}(?:\.\d+)?)?(?![.,:]?\d)")
day_pattern = re.compile(r"\d{4}-(\d{2})-(\d{2})")
opening_pattern = re.compile(r"(?<![\d.])\d+\.\d+(?=\.\d)")
named_day = re.compile(r"(?=\b(\d{1,2})(?:st|nd|rd|th|\.)?\s+([^\W\d_]{3})|\b([^\W\d_]{3})[^\W\d_]*\.?\s+(\d{1,2})\b)")
month_names = ("sty jan", "lut feb", "mar", "kwi apr", "maj may", "cze jun", "lip jul", "sie aug", "wrz sep", "paź oct",
               "lis nov", "gru dec")
scales = (1, 10 ** 3, 10 ** 6, 10 ** 9)
overflow_pattern = re.compile(r"prompt is too long|maximum context|too many tokens|n_ctx|exceed\w*[^.]*\bcontext"
                              r"|context[ _](?:length|size|window)", re.IGNORECASE)
sentence_end = re.compile(r"(?<=[.!?…])\s+")
answering: set[int] = set()
answering_lock = threading.Lock()
albums: dict[str, list[dict]] = {}
albums_lock = threading.Lock()
settling_lock = threading.Lock()


def table(ctx: Ctx | JobCtx) -> str:
    return ctx.db.table("messages")


def settings_table(ctx: Ctx | JobCtx) -> str:
    return ctx.db.table("settings")


def contexts_table(ctx: Ctx) -> str:
    return ctx.db.table("contexts")


def is_chat(text: str) -> bool:
    return bool(text.strip()) and not text.startswith("/")


def seconds_since(ctx: Ctx) -> float | None:
    last = ctx.state.get(last_key)
    if not last:
        return None
    try:
        return (datetime.now() - datetime.fromisoformat(last)).total_seconds()
    except ValueError:
        return None


def current(ctx: Ctx) -> int:
    value = ctx.state.get(conversation_key) or "0"
    return int(value) if value.isdigit() else 0


def fresh(ctx: Ctx) -> int:
    row = ctx.db.query_one("SELECT MAX(conversation) AS top FROM " + table(ctx) + " WHERE user_id = ?;",
                           (ctx.user.id,))
    number = max(current(ctx), (row['top'] if row is not None else None) or 0) + 1
    ctx.state.set(conversation_key, str(number))
    ctx.state.set(last_key, datetime.now().isoformat(timespec="seconds"))
    return number


@module.expose("keep")
def keep_open(ctx: Ctx, title: str, conversation: int | None = None) -> int:
    if conversation is not None:
        if conversation_of(ctx, conversation) is None:
            conversation = fresh(ctx)
        ctx.state.set(conversation_key, str(conversation))
        ctx.state.set(last_key, datetime.now().isoformat(timespec="seconds"))
    number = conversation or current(ctx)
    ctx.state.set(work_key, json.dumps({'conversation': number, 'title': title}, ensure_ascii=False))
    return number


@module.expose("conversation")
def conversation_now(ctx: Ctx) -> int:
    return current(ctx)


@module.expose("turn")
def turn_of(ctx: Ctx) -> str:
    return ctx.state.get(turn_key) or ""


def kept_in(state: UserState, key: str) -> dict:
    try:
        kept = json.loads(state.get(key) or "{}")
    except ValueError:
        return {}
    return kept if isinstance(kept, dict) else {}


@module.expose("said")
def said_by_person(ctx: Ctx) -> str:
    kept = kept_in(ctx.state, said_key)
    return kept['text'] if kept.get('conversation') == current(ctx) else ""


@module.expose("is_busy")
def is_busy(ctx: Ctx) -> bool:
    return ctx.user.id in answering


def held(ctx: Ctx) -> dict:
    kept = kept_in(ctx.state, held_key)
    is_fresh = kept.get('at', "") > (datetime.now() - timedelta(seconds=work_continue_within)).isoformat()
    return kept if is_fresh else {'items': [], 'words': []}


def hold(ctx: Ctx, items: list[dict], words: list[str]) -> None:
    kept, moment = held(ctx), datetime.now().isoformat(timespec="seconds")
    ctx.state.set(held_key, json.dumps({'items': kept['items'] + items, 'words': kept['words'] + words, 'at': moment},
                                       ensure_ascii=False))
    ctx.state.set(last_key, moment)


@module.expose("held_words")
def held_words(ctx: Ctx) -> str:
    return "\n".join(held(ctx)['words'])


@module.expose("go_on", is_writing=True)
def go_on(ctx: Ctx, words: str) -> None:
    kept = held(ctx)
    ctx.state.delete(held_key)
    problem = answer_in(ctx, current(ctx), kept['items'] + [{'kind': "text", 'text': words}], kept['words'])
    if problem is not None:
        hold(ctx, kept['items'], kept['words'])
        ctx.reply(problem)


def work_title(ctx: Ctx) -> str:
    kept = kept_in(ctx.state, work_key)
    return kept['title'] if kept.get('conversation') == current(ctx) else ""


def remember(ctx: Ctx, conversation: int, role: str, content: str) -> int:
    return ctx.db.execute("INSERT INTO " + table(ctx) + " (user_id, conversation, role, content, created_at) "
                          "VALUES (?, ?, ?, ?, ?);",
                          (ctx.user.id, conversation, role, content,
                           datetime.now().isoformat(timespec="seconds"))).lastrowid or 0


def for_history(said: dict) -> dict:
    if 'result' not in said:
        return said
    result = said['result']
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
    return said if len(text) <= kept_size else said | {'result': shortened(text, kept_size), 'cut': True}


def remember_action(ctx: Ctx, conversation: int, tool: str, arguments: dict, said: dict, call: str = "") -> None:
    done = {'tool': tool, 'arguments': arguments, 'said': for_history(said)} | ({'call': call} if call else {})
    remember(ctx, conversation, action_role, json.dumps(done, ensure_ascii=False, default=str))


def heard(ctx: Ctx, moment: str, context: str | None, content: str) -> str:
    about = "" if context is None else \
        "[" + bare(ctx, "prompt.context") + ":\n" + (context or bare(ctx, "prompt.nothing")) + "]\n\n"
    return "[" + bare(ctx, "prompt.now") + ": " + clock(ctx, moment) + "]\n" + about + content


def replayed(ctx: Ctx, row: sqlite3.Row, context: str | None) -> list[dict]:
    if row['role'] == "user":
        return [{'role': "user", 'content': heard(ctx, row['created_at'], context, row['content'])}]
    if row['role'] != action_role:
        return [{'role': row['role'], 'content': row['content']}]
    done = json.loads(row['content'])
    call = done.get('call') or "call_" + str(row['id'])
    return [{'role': "assistant", 'content': None,
             'tool_calls': [{'id': call, 'type': "function",
                             'function': {'name': done['tool'],
                                          'arguments': json.dumps(done['arguments'], ensure_ascii=False)}}]},
            {'role': "tool", 'tool_call_id': call, 'name': done['tool'],
             'content': json.dumps(done['said'], ensure_ascii=False)}]


def weight(row: sqlite3.Row) -> int:
    return len(row['content']) + len(row['context'] or "")


def trimmed(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    kept, total = [], 0
    for row in reversed(rows):
        total += weight(row)
        if kept and (len(kept) >= history_messages // 2 or total > history_characters // 2):
            break
        kept.append(row)
    kept.reverse()
    return kept[next((index for index, row in enumerate(kept) if row['role'] == "user"), 0):]


def window(ctx: Ctx, conversation: int) -> list[sqlite3.Row]:
    kept = (ctx.state.get(window_key) or "").split(":")
    start = int(kept[1]) if len(kept) == 2 and kept[0] == str(conversation) and kept[1].isdigit() else 0
    rows = ctx.db.query_all("SELECT m.id, m.role, m.content, m.created_at, c.content AS context FROM " + table(ctx) +
                            " m LEFT JOIN " + contexts_table(ctx) + " c ON c.message_id = m.id "
                            "WHERE m.user_id = ? AND m.conversation = ? AND m.id >= ? ORDER BY m.id;",
                            (ctx.user.id, conversation, start))
    if len(rows) <= history_messages and sum(weight(row) for row in rows) <= history_characters:
        return rows
    rows = trimmed(rows)
    ctx.state.set(window_key, str(conversation) + ":" + str(rows[0]['id']))
    return rows


# ----- media -----

class Unreadable(Exception):
    pass


class TooBig(Exception):
    pass


class Unsupported(Exception):
    pass


class Refused(Exception):
    pass


def coordinates(location) -> str:
    return format(location.latitude, ".5f") + ", " + format(location.longitude, ".5f")


def item_of(ctx: Ctx) -> dict:
    kind = ctx.kind
    item: dict = {'kind': kind, 'text': ctx.text.strip()}
    if ctx.message is None or kind == "text":
        return item
    sent = getattr(ctx.message, kind)
    if kind == "photo":
        item.update(file_id=sent[-1].file_id, size=sent[-1].file_size or 0)
    elif kind == "sticker":
        item.update(file_id=sent.file_id, size=sent.file_size or 0, emoji=sent.emoji or "",
                    form="video" if sent.is_video else "animated" if sent.is_animated else "static")
    elif kind in filed_kinds:
        item.update(file_id=sent.file_id, size=sent.file_size or 0, mime=getattr(sent, 'mime_type', None) or "",
                    name=getattr(sent, 'file_name', None) or "", duration=getattr(sent, 'duration', None) or 0)
    elif kind == "location":
        item['details'] = coordinates(sent)
    elif kind == "venue":
        item['details'] = ", ".join(part for part in (sent.title, sent.address, coordinates(sent.location)) if part)
    elif kind == "contact":
        item['details'] = " ".join(part for part in (sent.first_name, sent.last_name, sent.phone_number) if part)
    elif kind == "poll":
        item['details'] = sent.question + ": " + " / ".join(option.text for option in sent.options)
    elif kind == "dice":
        item['details'] = sent.emoji + " " + str(sent.value)
    return item


def family(item: dict) -> str:
    kind, mime = item['kind'], item.get('mime', "")
    if kind == "photo" or (kind == "sticker" and item['form'] == "static") or \
            (kind == "document" and mime.startswith("image/")):
        return "picture"
    if kind == "animation" or (kind == "sticker" and item['form'] == "video"):
        return "film"
    if kind == "document" and mime.startswith(("video/", "audio/")):
        return "recording"
    return "file" if kind == "document" else "words"


def gathered(ctx: Ctx) -> list[dict]:
    item = item_of(ctx)
    group = ctx.message.media_group_id if ctx.message is not None else None
    if not group:
        return [item]
    with albums_lock:
        is_first = group not in albums
        albums.setdefault(group, []).append(item)
    if not is_first:
        return []
    time.sleep(album_wait)
    with albums_lock:
        return albums.pop(group)


def pending_items(stored: str) -> list[dict]:
    try:
        items = json.loads(stored)
    except ValueError:
        items = None
    return items if isinstance(items, list) else [{'kind': "text", 'text': stored}]


def note(ctx: Ctx, item: dict, description: str = "", body: str = "") -> str:
    if item['kind'] == "text":
        return item['text']
    about = ", ".join(part for part in (item.get('emoji', ""), item.get('name', ""), item.get('details', ""),
                                        description) if part)
    head = "[" + str(ctx.t("media." + item['kind'])) + (": " + about if about else "") + "]"
    return "\n".join(part for part in (head, body, item['text']) if part)


def converted(ctx: Ctx, data: bytes, arguments: list[str], output: str) -> list[bytes]:
    with ctx.workspace() as path:
        source = os.path.join(path, "source")
        with open(source, "wb") as handle:
            handle.write(data)
        try:
            done = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", source, *arguments,
                                   os.path.join(path, output)], capture_output=True, timeout=convert_timeout)
        except (OSError, subprocess.SubprocessError) as error:
            raise Unreadable(type(error).__name__ + " " + str(error)) from error
        if done.returncode != 0:
            raise Unreadable(done.stderr.decode("utf-8", "replace")[-300:])
        results = []
        names: list[str] = os.listdir(path)
        for name in sorted(names):
            if name != "source":
                with open(os.path.join(path, name), "rb") as handle:
                    results.append(handle.read())
        return results


def picture_part(data: bytes, mime: str) -> dict:
    return {'type': "image_url", 'image_url': {'url': "data:" + mime + ";base64," + base64.b64encode(data).decode()}}


def parts_for(ctx: Ctx, item: dict, showing: dict[str, View | Callable]) -> tuple[str, list[dict]]:
    kind, what = item['kind'], family(item)
    if what == "words":
        return note(ctx, item), []
    if what == "recording":
        raise Unsupported(item['mime'])
    if item.get('size', 0) > ctx.download_limit:
        raise TooBig(kind)
    reader = ctx.assistant.reader(item.get('name', "")) if what == "file" else None
    if reader is not None and is_open(ctx, reader.name):
        outcome = ctx.assistant.read(item['name'], item['file_id'])
        if outcome.status != "done":
            raise Refused(str(outcome.result))
        if outcome.view is not None:
            showing[reader.name] = outcome.view
        return note(ctx, item, body=plain(str(outcome.result))), []
    data = ctx.download(item['file_id'])
    if data is None:
        raise Unreadable("Telegram gave no file")
    if what == "picture":
        if kind == "photo" or item.get('mime') in ("image/jpeg", "image/png"):
            return note(ctx, item), [picture_part(data, item.get('mime') or "image/jpeg")]
        return note(ctx, item), [picture_part(picture, "image/png") for picture in
                                 converted(ctx, data, ["-frames:v", "1", "-vf", frame_scale], "picture.png")]
    if what == "film":
        rate = "fps=" + str(frames_per_film) + "/" + str(item['duration']) if item.get('duration') else "fps=2"
        frames = converted(ctx, data, ["-vf", rate + "," + frame_scale, "-frames:v", str(frames_per_film)],
                           "frame%d.jpg")
        return note(ctx, item), [picture_part(frame, "image/jpeg") for frame in frames]
    if len(data) > writing_size or b"\0" in data:
        raise Unsupported(item.get('mime') or kind)
    try:
        writing = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise Unsupported(item.get('mime') or kind) from error
    return note(ctx, item, body=writing[:writing_characters]), []


def describe(ctx: Ctx, item: dict, parts: list[dict]) -> str:
    asked = [{'role': "user", 'content': [{'type': "text", 'text': str(ctx.t("describe." + family(item)))}] + parts}]
    said = ""
    try:
        for kind, piece in stream(ctx, asked, False):
            if kind == "answer" and isinstance(piece, str):
                said += piece
    except (requests.RequestException, ValueError) as error:
        ctx.error("The language model did not describe a " + item['kind'] + " - " + type(error).__name__, str(error))
        return ""
    return " ".join(said.split())[:description_size]


def is_thinking(ctx: Ctx) -> bool:
    return ctx.state.get(thinking_key) != "0"


def gather(calls: dict[int, dict], pieces: list[dict]) -> None:
    for piece in pieces:
        index = piece.get('index')
        call = calls.setdefault(index if isinstance(index, int) else len(calls),
                                {'id': "", 'name': "", 'arguments': ""})
        function = piece.get('function') or {}
        given = function.get('arguments') or ""
        call['id'] = call['id'] or piece.get('id') or ""
        call['name'] = call['name'] or function.get('name') or ""
        call['arguments'] += given if isinstance(given, str) else json.dumps(given, ensure_ascii=False)


def reading(event: dict) -> dict:
    timings, usage = event.get('timings') or {}, event.get('usage') or {}
    took = timings.get('prompt_ms', usage.get('timing_prompt_processing'))
    found = {'tokens': usage.get('prompt_tokens'), 'computed': timings.get('prompt_n'),
             'cached': timings.get('cache_n', (usage.get('prompt_tokens_details') or {}).get('cached_tokens')),
             'seconds': round(took / 1000, 2) if isinstance(took, (int, float)) else None}
    return {key: value for key, value in found.items() if value is not None}


class ModelError(ValueError):
    pass


class TooLong(ModelError):
    pass


def problem_of(said: str) -> ModelError:
    return (TooLong if overflow_pattern.search(said) else ModelError)(said[:note_size])


def stream(ctx: Ctx, messages: list[dict], thinking: bool,
           tools: list[dict] | None = None) -> Iterator[tuple[str, str | list[dict]]]:
    headers = {'Extra-Usage': "true"}
    if ctx.has_token("llm_key"):
        headers['Authorization'] = "Bearer " + ctx.token("llm_key")
    payload = {'model': ctx.setting("llm_model") or "", 'messages': messages, 'stream': True,
               'stream_options': {'include_usage': True}, 'chat_template_kwargs': {'enable_thinking': thinking}}
    if not thinking:
        payload['reasoning_effort'] = "none"
    if tools:
        payload['tools'] = tools
    url = (ctx.setting("llm_url") or "").rstrip("/") + "/chat/completions"
    calls: dict[int, dict] = {}
    finished, read = "", {}
    with requests.post(url, json=payload, headers=headers, stream=True, timeout=timeouts) as response:
        if response.status_code in (400, 413) and overflow_pattern.search(response.text):
            raise problem_of(response.text)
        response.raise_for_status()
        for raw in response.iter_lines():
            line = raw.decode("utf-8", "replace")
            if not line.startswith("data:"):
                continue
            data = line[len("data:"):].strip()
            if data == "[DONE]":
                break
            event = json.loads(data)
            if event.get('error'):
                raise problem_of(json.dumps(event['error'], ensure_ascii=False))
            read |= reading(event)
            first = (event.get('choices') or [{}])[0]
            delta = first.get('delta') or {}
            if delta.get('tool_calls'):
                gather(calls, delta['tool_calls'])
                yield "tool", ""
            thought = delta.get('reasoning_content') or delta.get('reasoning') or ""
            if thought:
                yield "thinking", thought
            if delta.get('content'):
                yield "answer", delta['content']
            finished = first.get('finish_reason') or finished
    if read:
        ctx.log("Prompt " + ", ".join(key + " " + str(value) for key, value in read.items()))
    if finished == "tool_calls" and calls:
        yield "calls", [call | {'id': call['id'] or "call_" + uuid.uuid4().hex[:12]}
                        for _, call in sorted(calls.items())]


# ----- web -----

def normal(url: str) -> str:
    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))


def links_in(text: str) -> list[str]:
    return [found.rstrip(link_ends) for found in link_pattern.findall(text)]


def seen(ctx: Ctx) -> list[str]:
    try:
        known = json.loads(ctx.state.get(seen_key) or "[]")
    except ValueError:
        return []
    return known if isinstance(known, list) else []


def remember_seen(ctx: Ctx, urls: list[str]) -> None:
    added = [normal(url) for url in urls]
    if added:
        known = [url for url in seen(ctx) if url not in added] + added
        ctx.state.set(seen_key, json.dumps(known[-seen_size:]))


def body_of(response: requests.Response) -> bytes:
    chunks, size, until = [], 0, time.monotonic() + web_deadline
    for chunk in response.iter_content(64 * 1024):
        chunks.append(chunk)
        size += len(chunk)
        if size >= web_size or time.monotonic() > until:
            break
    return b"".join(chunks)[:web_size]


def downloaded(ctx: Ctx, url: str) -> tuple[str, str, bytes]:
    headers = browser | {'Accept-Language': regions.get(ctx.user.language, default_region)[1]}
    with requests.Session() as session:
        session.trust_env = False
        session.proxies = proxies()
        for _ in range(web_redirects + 1):
            check_address(url)
            with session.get(url, headers=headers, timeout=web_timeouts, stream=True, allow_redirects=False) as got:
                if got.is_redirect:
                    url = urljoin(url, got.headers['location'])
                    continue
                if got.status_code >= 400:
                    raise Blocked("status", code=got.status_code)
                kind = got.headers.get('content-type', "").split(";")[0].strip().lower()
                if kind not in web_kinds:
                    raise Blocked("kind")
                return url, kind, body_of(got)
    raise Blocked("redirects")


def tidy(text: str) -> str:
    return "\n".join(line for line in (" ".join(each.split()) for each in text.splitlines()) if line)


def page_text(data: bytes, kind: str) -> tuple[str, str]:
    if kind == "text/plain":
        return "", tidy(data.decode("utf-8", "replace"))
    soup = BeautifulSoup(data, "html.parser")
    title = " ".join(soup.title.get_text().split()) if soup.title else ""
    for found in soup(dropped_tags):
        found.decompose()
    root = next((found for found in soup.select(main_parts) if len(found.get_text(strip=True)) >= main_size),
                soup.body or soup)
    for found in root.find_all(["td", "th"]):
        found.insert_after(" | ")
    for found in root.find_all(block_tags):
        found.insert_after("\n")
    return title, tidy(root.get_text())


def found_in(payload) -> list[dict]:
    data = payload.get('data') if isinstance(payload, dict) else None
    listed = data.get('web') if isinstance(data, dict) else data
    results = []
    for item in listed if isinstance(listed, list) else []:
        url = str(item.get('url') or "") if isinstance(item, dict) else ""
        if urlsplit(url).scheme not in ("http", "https"):
            continue
        results.append({'title': " ".join(str(item.get('title') or "").split()), 'url': url,
                        'snippet': shortened(str(item.get('description') or ""), snippet_size)})
        if len(results) == search_results:
            break
    return results


def searched_for(ctx: Ctx, query: str) -> list[dict]:
    place = regions.get(ctx.user.language, default_region)[0]
    body = {'query': query, 'limit': search_results} | ({'location': place} if place else {})
    got = requests.post(search_url, json=body, timeout=web_timeouts)
    if got.status_code in (401, 402, 429) and ctx.has_token("firecrawl_key"):
        ctx.log("Firecrawl searches with the key - " + str(got.status_code))
        got = requests.post(search_url, json=body, headers={'Authorization': "Bearer " + ctx.token("firecrawl_key")},
                            timeout=web_timeouts)
    if got.status_code in (401, 402, 429):
        raise Blocked("blocked")
    got.raise_for_status()
    return found_in(got.json())


def preview(ctx: Ctx, result: dict) -> tuple[dict, str]:
    try:
        address, kind, data = downloaded(ctx, result['url'])
    except (Blocked, requests.RequestException):
        return result, ""
    text = page_text(data, kind)[1]
    if len(text) > preview_size:
        text = text[:preview_size - 1].rstrip() + "…"
    return (result | {'text': text} if text else result), address


def previews(ctx: Ctx, results: list[dict]) -> tuple[list[dict], list[str]]:
    with ThreadPoolExecutor(previewed) as pool:
        read = list(pool.map(partial(preview, ctx), results[:previewed]))
    return [result for result, _ in read] + results[previewed:], [address for _, address in read if address]


def refused(ctx: Ctx, error: Exception) -> Outcome:
    if isinstance(error, Blocked):
        if error.key in ("blocked", "unreachable"):
            ctx.error("The web refused - " + error.key)
        return Outcome.refused(ctx.t("web." + error.key, **error.values))
    ctx.error("The web did not answer - " + type(error).__name__, str(error))
    return Outcome.refused(ctx.t("web.unreachable"))


@module.action("search", parameters={'query': str})
def act_search(ctx: Ctx, query: str) -> Outcome:
    if not query.strip():
        return Outcome.refused(ctx.t("web.nothing"))
    try:
        results = searched_for(ctx, query.strip())
    except (Blocked, requests.RequestException) as error:
        return refused(ctx, error)
    if not results:
        return Outcome.refused(ctx.t("web.nothing"))
    results, addresses = previews(ctx, results)
    remember_seen(ctx, [result['url'] for result in results] + addresses)
    return Outcome.done(results)


@module.action("fetch", parameters={'url': str, 'part': int}, optional=["part"])
def act_fetch(ctx: Ctx, url: str, part: int | None) -> Outcome:
    wanted = normal(url)
    if wanted not in seen(ctx):
        return Outcome.refused(ctx.t("web.unknown"))
    try:
        address, kind, data = downloaded(ctx, wanted)
    except (Blocked, requests.RequestException) as error:
        return refused(ctx, error)
    title, text = page_text(data, kind)
    pieces = parts_of(text, web_part, "\n")
    number = part or 1
    if not pieces:
        return Outcome.refused(ctx.t("web.empty"))
    if not 1 <= number <= len(pieces):
        return Outcome.refused(ctx.t("web.no_part", parts=len(pieces)))
    remember_seen(ctx, [address])
    return Outcome.done({'url': address, 'title': title, 'part': number, 'parts': len(pieces),
                         'text': pieces[number - 1]})


# ----- assistant -----

def bare(ctx: Ctx, key: str) -> str:
    return plain(ctx.t(key))


def bare_of(ctx: Ctx, found: Module, key: str) -> str:
    return bare(ctx, found.name + ":" + key)


def is_open(ctx: Ctx, name: str) -> bool:
    return ctx.state.get(off_prefix + name) != "1"


def sharing(ctx: Ctx) -> list[Module]:
    acting = {found.name for found, _ in ctx.assistant.actions()}
    return [found for found in ctx.assistant.modules()
            if found.name != module.name and (found.name in acting or found.summary is not None)]


def offered(ctx: Ctx) -> list[tuple[Module, Action]]:
    return [(found, action) for found, action in ctx.assistant.actions() if is_open(ctx, found.name)]


def tools_for(ctx: Ctx, actions: list[tuple[Module, Action]]) -> list[dict]:
    return [{'type': "function",
             'function': {'name': action.tool, 'description': bare(ctx, found.name + ":" + action.description),
                          'parameters': action.schema(partial(bare_of, ctx, found))}}
            for found, action in actions]


def entry(ctx: Ctx, found: Module) -> str:
    command = next((each.name for each in found.commands if ctx.user.role >= each.role), "")
    if not command:
        return ""
    return "/" + command + " - " + bare(ctx, found.name + ":" + found.title) + " - " + \
        bare(ctx, found.name + ":" + found.description)


def clock(ctx: Ctx, moment: str) -> str:
    now = datetime.fromisoformat(moment).astimezone()
    offset = now.strftime("%z")
    return now.strftime(date_format) + ", " + bare(ctx, "weekdays." + weekdays[now.weekday()]) + ", " + \
        (now.tzname() or "") + " (UTC" + offset[:3] + ":" + offset[3:] + ")"


def others(ctx: Ctx) -> list[Module]:
    return [found for found in ctx.assistant.modules() if found.name != module.name]


def prompt(ctx: Ctx, actions: list[tuple[Module, Action]]) -> str:
    listed = [line for line in (entry(ctx, found) for found in others(ctx)) if line]
    owners = {found.name for found, _ in actions}
    parts = [(ctx.setting("llm_prompt") or "").strip(),
             bare(ctx, "prompt.rules"),
             bare(ctx, "prompt.modules") + ":\n" + "\n".join(listed) if listed else "",
             bare(ctx, "prompt.actions") if owners - {module.name} else "",
             bare(ctx, "prompt.web") if module.name in owners else ""]
    return "\n\n".join(part for part in parts if part)


def whom(ctx: Ctx) -> str:
    name = " ".join(part for part in (ctx.user.first_name, ctx.user.last_name) if part)
    return "[" + bare(ctx, "prompt.user") + ": " + name + ", " + bare(ctx, "core:language_label") + "]\n"


def context_of(ctx: Ctx) -> str:
    known = [(found, ctx.assistant.context(found.name)) for found in others(ctx)
             if found.summary is not None and is_open(ctx, found.name)]
    return "\n".join("[" + bare(ctx, found.name + ":" + found.title) + "]\n" + text for found, text in known if text)


def told(outcome: Outcome) -> dict:
    if outcome.status == "done":
        result = outcome.result
        return {'status': "done", 'result': result if isinstance(result, (list, dict)) else plain(result)}
    if outcome.status == "asking":
        return {'status': "pending_confirmation", 'summary': plain(str(outcome.result))}
    return {'status': "refused", 'problem': plain(str(outcome.result))}


def action_note(tool: str, said: dict) -> str:
    detail = said.get('result', said.get('summary', said.get('problem', "")))
    text = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    return "[" + tool + " - " + said['status'] + ": " + shortened(text, note_size) + "]"


def arguments_of(call: dict) -> dict:
    try:
        arguments = json.loads(call['arguments'] or "{}")
    except ValueError:
        return {}
    return arguments if isinstance(arguments, dict) else {}


def expired() -> str:
    return (datetime.now() - timedelta(seconds=confirm_within)).isoformat(timespec="seconds")


def forget_pending(ctx: Ctx) -> None:
    oldest = expired()
    for key, value in ctx.state.all().items():
        if key.startswith(action_prefix) and json.loads(value or "{}").get('at', "") < oldest:
            ctx.state.delete(key)


def perform(ctx: Ctx, conversation: int, found: Module, action: Action, call: dict, done: list[tuple],
            asking: dict[str, View], showing: dict[str, View | Callable]) -> dict:
    arguments = arguments_of(call)
    outcome = ctx.assistant.act(found.name, action.name, arguments)
    said = told(outcome)
    asked = action.tool + ":" + json.dumps(arguments, ensure_ascii=False, sort_keys=True).lower()
    if outcome.status == "asking":
        if asked in asking or str(outcome.result) in [str(view.text) for view in asking.values()]:
            return said
        forget_pending(ctx)
        key, title = uuid.uuid4().hex[:12], ctx.t(found.name + ":" + found.title)
        ctx.state.set(action_prefix + key, json.dumps({'module': found.name, 'action': action.name, 'tool': action.tool,
                                                       'arguments': arguments, 'conversation': conversation,
                                                       'title': title, 'question': outcome.result,
                                                       'basis': outcome.basis,
                                                       'at': datetime.now().isoformat(timespec="seconds")},
                                                      ensure_ascii=False))
        asking[asked] = View(text=str(outcome.result), heading=title, columns=2,
                             buttons=[Button(ctx.t("core:yes_button"), "confirm", key),
                                      Button(ctx.t("core:no_button"), "cancel", key)])
    if outcome.view is not None and outcome.status == "done":
        showing[found.name] = outcome.view
    done.append((action.tool, arguments, said, call['id']))
    ctx.log("Action " + action.tool + " " + said['status'])
    if found.name != module.name or said['status'] != "done":
        return said
    notes = [bare(ctx, "prompt." + key) for key in (("found", "source") if action.name == "search" else ("source",))]
    return said | {'note': ". ".join(notes)}


def wired(call: dict) -> dict:
    return {'id': call['id'], 'type': "function",
            'function': {'name': call['name'], 'arguments': json.dumps(arguments_of(call), ensure_ascii=False)}}


def inline(text: str) -> str:
    lines = []
    for line in escape(text).split("\n"):
        heading = re.match(r"^#{1,6}\s+(.*)$", line)
        line = "<b>" + heading.group(1) + "</b>" if heading else re.sub(r"^(\s*)[*-]\s+", r"\1• ", line)
        lines.append(line)
    html = "\n".join(lines)
    html = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", html)
    return re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", html)


def to_html(text: str) -> str:
    pieces = re.split(r"```[^\n]*\n?(.*?)```", text, flags=re.DOTALL)
    return "".join("<pre>" + escape(piece.strip("\n")) + "</pre>" if number % 2 else inline(piece)
                   for number, piece in enumerate(pieces))


def parts_of(text: str, size: int = part_size, separator: str = "\n\n") -> list[str]:
    parts, part = [], ""
    for paragraph in text.split(separator):
        while len(paragraph) > size:
            if part:
                parts.append(part)
                part = ""
            parts.append(paragraph[:size])
            paragraph = paragraph[size:]
        if part and len(part) + len(paragraph) + len(separator) > size:
            parts.append(part)
            part = ""
        part = part + separator + paragraph if part else paragraph
    if part:
        parts.append(part)
    return parts


def tail(text: str, size: int) -> str:
    return text if len(text) <= size else "…" + text[-size:]


def discreet(thinking: str) -> str:
    kept = []
    for line in thinking.split("\n"):
        shown = " ".join(sentence for sentence in sentence_end.split(line) if not private_pattern.search(sentence))
        if shown.strip() or not line.strip():
            kept.append(shown)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def loops(said: dict, kind: str) -> bool:
    text = said[kind]
    if len(said['thinking']) > thinking_limit or (len(text) > few_size and len(set(text[-few_size:])) < few_signs):
        return True
    words = re.findall(r"\w+", text.lower())
    if len(words) < loop_least[kind]:
        return False
    runs = list(zip(*(words[start:] for start in range(loop_run))))
    counted = Counter(runs[:-loop_span])
    return sum(counted[run] < loop_times for run in runs[-loop_span:]) <= loop_new


def unseen(answer: str, messages: list[dict], done: list[tuple]) -> bool:
    if not any(tool.startswith(module.name + "_") and said['status'] == "done" for tool, _, said, _ in done):
        return False
    read, text = json.dumps(messages, ensure_ascii=False, default=str), link_pattern.sub("", answer)
    known = {value for number in number_pattern.findall(read) for value in readings(number)}
    known |= {float(number) for number in opening_pattern.findall(read)}
    days = {(int(day), int(month)) for month, day in day_pattern.findall(read)} | named_days(read)
    clocks = clocks_in(read) | clocks_in(re.sub(r"\s?[-–]\s?", ":", read)) | \
        {hour % 12 * 60 for hour in range(24) if hour in known}
    return any(not is_known(number, known, days, clocks) for number in number_pattern.findall(text)
               if re.search(r"[.,]", number)) or not clocks_in(text.replace(".", " ")) <= clocks


def named_days(text: str) -> set[tuple[int, int]]:
    found = [(day or later, (name or earlier).lower()) for day, name, earlier, later in named_day.findall(text)]
    return {(int(day), month) for day, name in found for month, names in enumerate(month_names, 1)
            if name in names.split()}


def clocks_in(text: str) -> set[int]:
    return {int(hour) % 12 * 60 + int(minute) for hour, minute in clock_pattern.findall(text)}


def readings(number: str) -> set[float]:
    parts = re.split(r"[.,]", re.sub(r"[^\d.,]", "", number))
    whole, broken = float("".join(parts)), float("".join(parts[:-1]) + "." + parts[-1])
    if len(parts) == 1:
        return {whole}
    return {broken} if len(parts[-1]) != 3 else {whole, broken} if len(parts) == 2 else {whole}


def is_known(number: str, known: set[float], days: set[tuple[int, int]], clocks: set[int]) -> bool:
    parts = re.split(r"[.,]", number)
    is_day = len(parts) == 2 and parts[0].isdigit() and (int(parts[0]), int(parts[1])) in days
    if is_day or clocks_in(number) & clocks:
        return True
    return any(abs(value / scale - found) <= 10 ** -len(parts[-1]) for found in readings(number) for value in known
               for scale in scales)


def without_questions(answer: str, questions: list[str]) -> str:
    asked = [[bare_line(line) for line in question.split("\n")] for question in questions]
    starts, known = {lines[0] for lines in asked}, {line for lines in asked for line in lines} | {""}
    kept, is_asking = [], False
    for line in answer.split("\n"):
        is_asking = bare_line(line) in (known if is_asking else starts)
        kept.append("" if is_asking else line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def bare_line(line: str) -> str:
    return re.sub(r"[\W_]+", " ", plain(line)).strip().lower()


def live_text(ctx: Ctx, thinking: str, answer: str, frame: int) -> str:
    dots = "." * (frame % 3 + 1)
    if answer.strip():
        return ctx.t("writing") + dots + "\n\n" + escape(tail(answer, live_tail))
    shown = discreet(thinking)
    if shown:
        return ctx.t("thinking") + dots + "\n\n" + italic(tail(shown, thinking_tail))
    return ctx.t("waiting") + dots


def folded(ctx: Ctx, thinking: str, room: int) -> str:
    shown = discreet(thinking)
    if not shown or room < 200:
        return ""
    title = ctx.t("reasoning")
    return "\n<blockquote expandable>" + escape(title + "\n" + tail(shown, room - len(title) - 60)) + "</blockquote>"


def delivered(ctx: Ctx, thinking: str, answer: str) -> list[str]:
    parts = [to_html(part) for part in parts_of(answer.strip())]
    return parts[:-1] + [parts[-1] + folded(ctx, thinking, message_limit - len(parts[-1]) - 100)]


def exchanged(calls: list[dict], results: list[dict]) -> list[dict]:
    return [{'role': "assistant", 'content': None, 'tool_calls': [wired(call) for call in calls]}] + \
        [{'role': "tool", 'tool_call_id': call['id'], 'name': call['name'],
          'content': json.dumps(result, ensure_ascii=False, default=str)} for call, result in zip(calls, results)]


def done_ahead(ctx: Ctx, found: Module, action: Action) -> list[dict]:
    if not ctx.assistant.is_due(found, action):
        return []
    outcome = ctx.assistant.act(found.name, action.name, {})
    ctx.log("Action " + action.tool + " done ahead")
    return exchanged([{'id': "call_" + uuid.uuid4().hex[:8], 'name': action.tool, 'arguments': "{}"}], [told(outcome)])


def talk(ctx: Ctx, conversation: int, asked: int, live: int | None, attached: list[dict]) -> None:
    actions = offered(ctx)
    tools = {action.tool: (found, action) for found, action in actions}
    described = tools_for(ctx, actions)
    rows, known = window(ctx, conversation), context_of(ctx)
    contexts, began = {row['id']: row['context'] for row in rows}, ctx.state.get(window_key)

    def opened() -> list[dict]:
        if known != next((contexts[row['id']] for row in reversed(rows) if contexts[row['id']] is not None), ""):
            ctx.db.execute("INSERT INTO " + contexts_table(ctx) + " (message_id, content) VALUES (?, ?);",
                           (asked, known))
            contexts[asked] = known
        history = [message for row in rows for message in replayed(ctx, row, contexts[row['id']])]
        spoken = [message for message in history if message['role'] == "user"]
        if spoken:
            spoken[0]['content'] = whom(ctx) + spoken[0]['content']
            if attached:
                spoken[-1]['content'] = [{'type': "text", 'text': spoken[-1]['content']}] + attached
        return history

    system, past = {'role': "system", 'content': prompt(ctx, actions)}, opened()
    messages: list[dict] = [system, *past]
    thinks = is_thinking(ctx)
    rounds, failures, done, asking, showing, first = [{'thinking': "", 'answer': ""}], [], [], {}, {}, []

    def is_shortened() -> bool:
        turns = [index for index, row in enumerate(rows) if index and row['role'] == "user"]
        if not turns:
            return False
        del rows[:next((index for index in turns if index >= len(rows) // 2), turns[-1])]
        ctx.state.set(window_key, str(conversation) + ":" + str(rows[0]['id']))
        ctx.log("The history was shortened to " + str(len(rows)))
        fresher = opened()
        messages[1:1 + len(past)] = fresher
        past[:] = fresher
        return True

    def spoken_by_model(thinking: bool) -> Iterator[tuple[str, str | list[dict]]]:
        while True:
            has_begun = False
            try:
                for heard_now in stream(ctx, messages, thinking, described):
                    has_begun = True
                    yield heard_now
                return
            except TooLong:
                if has_begun or not is_shortened():
                    raise

    def read() -> None:
        is_waiting, is_refused, is_stuck, repeated, steps = False, False, False, 0, 0
        try:
            messages.extend(message for found, action in actions for message in done_ahead(ctx, found, action))
            for number in range(tool_rounds + step_rounds + 2):
                calls: list[dict] = []
                may_call, has_answer = number - steps < tool_rounds and not is_waiting and not is_refused, False
                is_looping, written = False, {'thinking': "", 'answer': ""}
                for kind, piece in spoken_by_model(thinks and not is_stuck):
                    latest = rounds[-1]
                    if isinstance(piece, list):
                        calls = [call for call in piece if call['name'] in tools]
                    elif kind != "tool":
                        latest[kind] += piece
                        written[kind] += piece
                        size = len(written[kind])
                        if size // loop_check > (size - len(piece)) // loop_check and loops(written, kind):
                            is_looping = True
                            break
                        has_answer = has_answer or (kind == "answer" and bool(piece.strip()))
                        if len(written['answer']) > answer_limit:
                            ctx.log("The answer was cut")
                            latest['answer'] += "…"
                            break
                    elif latest['answer'].strip():
                        rounds.append({'thinking': "", 'answer': ""})
                    elif latest['thinking'].strip() and not latest['thinking'].endswith("\n\n"):
                        latest['thinking'] = latest['thinking'].rstrip() + "\n\n"
                is_empty = not calls and not has_answer and not asking and not showing and not is_stuck
                if is_looping or is_empty:
                    ctx.log("The model went in circles" if is_looping else "The model answered nothing")
                    if is_stuck:
                        if first:
                            rounds[-1] = {'thinking': "", 'answer': ""}
                        return
                    rounds[-1], is_stuck = {'thinking': "", 'answer': ""}, True
                    continue
                if not calls and may_call and not first and unseen(rounds[-1]['answer'], messages, done):
                    first.append(rounds[-1])
                    messages.extend([{'role': "assistant", 'content': rounds[-1]['answer'].strip()},
                                     {'role': "user", 'content': bare(ctx, "prompt.unseen")}])
                    rounds[-1] = {'thinking': "", 'answer': ""}
                    continue
                if not calls or (not may_call and (has_answer or is_refused)):
                    return
                if may_call:
                    waiting = len(asking)
                    results = [perform(ctx, conversation, *tools[call['name']], call, done, asking, showing)
                               for call in calls]
                    steps += steps < step_rounds and all(tools[call['name']][1].is_step for call in calls)
                    repeated += len(asking) == waiting and all(
                        result['status'] == "pending_confirmation" for result in results)
                    is_waiting = repeated > 1
                else:
                    results = [{'status': "refused", 'problem': bare(ctx, "prompt.answer_now")} for _ in calls]
                    is_refused = True
                messages.extend(exchanged(calls, results))
        except Exception as error:
            failures.append(error)
        finally:
            if first and (failures or not rounds[-1]['answer'].strip()):
                ctx.log("The first answer stays" + "".join(" - " + type(error).__name__ for error in failures))
                rounds[-1] = first[0]
                failures.clear()

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    shown, frame, edited = 0, 0, time.monotonic()
    while True:
        reader.join(tick)
        if not reader.is_alive():
            break
        frame += 1
        if shown < len(rounds) - 1:
            finish(ctx, live, delivered(ctx, rounds[shown]['thinking'], rounds[shown]['answer']), is_final=False)
            shown += 1
            live, edited = ctx.reply_live(live_text(ctx, "", "", frame), is_silent=True), time.monotonic()
            continue
        newest = rounds[shown]
        if live is not None and (not newest['answer'].strip() or time.monotonic() - edited >= edit_every):
            ctx.edit(live, live_text(ctx, newest['thinking'], newest['answer'], frame))
            edited = time.monotonic()
    for each in rounds if asking else []:
        each['answer'] = without_questions(each['answer'], [str(view.text) for view in asking.values()])
    is_last = not asking and not showing
    answers = [] if failures else [each['answer'].strip() for each in rounds if each['answer'].strip()]
    for tool, arguments, said, called in done:
        remember_action(ctx, conversation, tool, arguments, said, called)
    if answers:
        remember(ctx, conversation, "assistant", "\n\n".join(answers))
    if failures and isinstance(failures[0], TooLong) and not done:
        ctx.db.execute("DELETE FROM " + table(ctx) + " WHERE id = ? AND user_id = ?;", (asked, ctx.user.id))
        ctx.state.set(window_key, began)
    if failures:
        ctx.error("The language model did not answer - " + type(failures[0]).__name__, str(failures[0]))
        finish(ctx, live, [ctx.t("too_long" if isinstance(failures[0], TooLong) else "failed")], is_final=is_last)
    elif not answers and showing and not asking:
        if live is not None:
            ctx.remove(live)
    elif not answers:
        finish(ctx, live, [ctx.t("confirm" if asking else "empty")], is_final=is_last)
    else:
        left = rounds[shown:]
        ending = max(index for index, each in enumerate(left) if index == 0 or each['answer'].strip())
        for index, each in enumerate(left):
            target = live if index == 0 else None
            if each['answer'].strip():
                finish(ctx, target, delivered(ctx, each['thinking'], each['answer']),
                       is_final=index == ending and is_last)
            elif target is not None:
                finish(ctx, target, [ctx.t("confirm" if asking else "empty")], is_final=index == ending and is_last)
        ctx.log("Answered in conversation " + str(conversation))
    for view in asking.values():
        ctx.reply(view)
    for name, view in showing.items():
        ctx.assistant.show(name, view)


def finish(ctx: Ctx, live: int | None, parts: list[str], is_final: bool = True) -> None:
    if live is not None and not ctx.remove(live) and ctx.edit(live, parts[0]):
        parts = parts[1:]
    for number, part in enumerate(parts, 1):
        ctx.reply_live(part, is_silent=not is_final or number < len(parts))


def answer_in(ctx: Ctx, conversation: int, items: list[dict], words: list[str] | None = None) -> View | None:
    with answering_lock:
        if ctx.user.id in answering:
            return View(text=ctx.t("busy"))
        answering.add(ctx.user.id)
    try:
        answered = respond(ctx, conversation, items,
                           [item['text'] for item in items if item['text']] if words is None else words)
    finally:
        with answering_lock:
            answering.discard(ctx.user.id)
    if answered is None:
        return None
    asked, prepared = answered
    if any(parts for _, _, parts in prepared):
        texts = [note(ctx, item, describe(ctx, item, parts)) if parts else text for item, text, parts in prepared]
        ctx.db.execute("UPDATE " + table(ctx) + " SET content = ? WHERE id = ? AND user_id = ?;",
                       ("\n".join(texts), asked, ctx.user.id))
    return None


def respond(ctx: Ctx, conversation: int, items: list[dict],
            words: list[str]) -> tuple[int, list[tuple[dict, str, list[dict]]]] | None:
    live = ctx.reply_live(live_text(ctx, "", "", 0), is_silent=True)
    showing: dict[str, View | Callable] = {}
    try:
        prepared = [(item, *parts_for(ctx, item, showing)) for item in items]
    except (TooBig, Unsupported, Unreadable, Refused) as error:
        problem = str(error) if isinstance(error, Refused) else \
            ctx.t("too_big" if isinstance(error, TooBig) else
                  "unsupported" if isinstance(error, Unsupported) else "unreadable")
        ctx.error("Could not take a " + items[0]['kind'] + " - " + type(error).__name__, str(error))
        finish(ctx, live, [problem])
        return None
    if showing:
        hold(ctx, [item if parts else {'kind': "text", 'text': text} for item, text, parts in prepared], words)
        if live is not None:
            ctx.remove(live)
        for name, view in showing.items():
            ctx.assistant.show(name, view)
        return None
    asked = remember(ctx, conversation, "user", "\n".join(text for _, text, _ in prepared))
    ctx.state.set(turn_key, str(asked))
    ctx.state.set(said_key, json.dumps({'conversation': conversation,
                                        'text': "\n".join([said_by_person(ctx)] + words)[-said_size:]},
                                       ensure_ascii=False))
    remember_seen(ctx, links_in("\n".join(words)))
    ctx.state.set(last_key, datetime.now().isoformat(timespec="seconds"))
    talk(ctx, conversation, asked, live, [part for _, _, parts in prepared for part in parts])
    return asked, prepared


@module.command("llm")
def command_llm(ctx: Ctx) -> View:
    return menu(ctx)


@module.view("menu")
def menu(ctx: Ctx) -> View:
    return View(text=ctx.t("how"), buttons=[Button(ctx.t("new"), "fresh"),
                                            Button(ctx.t("history"), "history"),
                                            Button.settings(ctx.t("settings_button"), module.name)])


@module.callback("fresh")
def start_fresh(ctx: Ctx) -> View:
    fresh(ctx)
    ctx.close_screen()
    ctx.log("Conversation started anew")
    return View(text=ctx.t("fresh_done"))


@module.match(is_chat, priority=priority, is_background=True, media=media_kinds)
def take_message(ctx: Ctx) -> View | None:
    if not ctx.setting("llm_url"):
        ctx.error("There is no llm_url in config.yaml")
        return View(text=ctx.t("not_configured"))
    items = gathered(ctx)
    if not items:
        return None
    since = seconds_since(ctx)
    title = work_title(ctx)
    if since is None or since > (work_ask_within if title else ask_within):
        return answer_in(ctx, fresh(ctx), items)
    if since < (work_continue_within if title else continue_within):
        return answer_in(ctx, current(ctx), items)
    asked = str(ctx.message.message_id) if ctx.message is not None else "0"
    ctx.state.set(pending_prefix + asked, json.dumps(items, ensure_ascii=False))
    return choice(ctx, asked, int(since // 60))


@module.view("choice")
def choice(ctx: Ctx, asked: str = "", minutes: int = 0) -> View:
    asked = asked or (ctx.arguments[-1] if ctx.arguments else "")
    title = work_title(ctx)
    return View(text=ctx.t("ask_work", title=italic(title)) if title else ctx.t("ask", minutes=minutes),
                buttons=[Button(ctx.t("continue"), "pick", "continue", asked),
                         Button(ctx.t("new"), "pick", "new", asked)],
                argument=asked, columns=2)


@module.callback("pick", is_background=True)
def pick(ctx: Ctx) -> View | None:
    kind, asked = (ctx.arguments + ("", ""))[:2]
    stored = ctx.state.get(pending_prefix + asked)
    if kind not in ("continue", "new") or not stored:
        return View(ctx.t("core:not_working_buttons"), heading=None)
    ctx.state.delete(pending_prefix + asked)
    ctx.close_screen()
    return answer_in(ctx, current(ctx) if kind == "continue" else fresh(ctx), pending_items(stored))


@module.callback("confirm", is_background=True)
def confirm(ctx: Ctx) -> View | None:
    return settle(ctx, True)


@module.callback("cancel")
def cancel(ctx: Ctx) -> View | None:
    return settle(ctx, False)


def settle(ctx: Ctx, is_confirmed: bool) -> View | None:
    key = ctx.arguments[0] if ctx.arguments else ""
    with settling_lock:
        stored = ctx.state.get(action_prefix + key)
        ctx.state.delete(action_prefix + key)
    pending = json.loads(stored or "{}")
    if not pending or pending.get('at', "") < expired() or ctx.message is None:
        return View(ctx.t("core:not_working_buttons"), heading=None)
    if is_confirmed:
        outcome = ctx.assistant.act(pending['module'], pending['action'], pending['arguments'], is_confirmed=True,
                                    basis=pending.get('basis', ""))
        view = outcome.view
        said = told(outcome) | ({'status': "confirmed"} if outcome.status == "done" else {})
        text = str(outcome.result)
    else:
        view, said = None, {'status': "cancelled", 'summary': plain(pending['question'])}
        text = pending['question'] + "\n\n" + ctx.t("cancelled")
    shown = bold(Html(pending['title']), ":") + "\n\n" + text
    remember_action(ctx, pending['conversation'], pending['tool'], pending['arguments'], said)
    ctx.log("Action " + pending['tool'] + " " + said['status'])
    if not ctx.edit(ctx.message.message_id, shown):
        ctx.reply(View(shown, heading=None))
    if view is not None:
        ctx.assistant.show(pending['module'], view)
    return None


# ----- history -----

def conversations(ctx: Ctx, number: int | None = None) -> list[sqlite3.Row]:
    only = " AND m.conversation = ?" if number is not None else ""
    return ctx.db.query_all(
        "SELECT m.conversation, MIN(m.created_at) AS started, MAX(m.created_at) AS last, "
        "SUM(m.role != '" + action_role + "') AS total, "
        "(SELECT f.content FROM " + table(ctx) + " f WHERE f.user_id = m.user_id AND f.conversation = m.conversation "
        "AND f.role = 'user' ORDER BY f.id LIMIT 1) AS opening FROM " + table(ctx) + " m WHERE m.user_id = ?" + only +
        " GROUP BY m.conversation ORDER BY MAX(m.id) DESC;", (ctx.user.id,) + ((number,) if number is not None else ()))


def conversation_of(ctx: Ctx, number: int) -> sqlite3.Row | None:
    rows = conversations(ctx, number)
    return rows[0] if rows else None


def wanted_number(ctx: Ctx) -> int:
    return int(ctx.arguments[0]) if ctx.arguments and ctx.arguments[0].isdigit() else 0


def when(moment: str) -> str:
    try:
        return datetime.fromisoformat(moment).strftime(date_format)
    except (TypeError, ValueError):
        return moment or ""


def shortened(text: str, size: int) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= size else line[:size - 1].rstrip() + "…"


def label(row: sqlite3.Row) -> str:
    return when(row['started']) + " · " + escape(shortened(row['opening'], title_size))


def details(ctx: Ctx, row: sqlite3.Row) -> str:
    return "\n".join([labelled(ctx.t("labels.started"), when(row['started'])),
                      labelled(ctx.t("labels.last"), when(row['last'])),
                      labelled(ctx.t("labels.messages"), row['total']),
                      labelled(ctx.t("labels.opening"), shortened(row['opening'], opening_size))])


def gone(ctx: Ctx) -> View:
    ctx.close_screen()
    return View(text=ctx.t("gone"))


def forget_words(state: UserState, conversation: int | None) -> None:
    for key in (said_key, work_key):
        if kept_in(state, key).get('conversation') == conversation:
            state.delete(key)


def forget(ctx: Ctx, number: int | None = None) -> int:
    only = " AND conversation = ?" if number is not None else ""
    removed = ctx.db.execute("DELETE FROM " + table(ctx) + " WHERE user_id = ?" + only + ";",
                             (ctx.user.id,) + ((number,) if number is not None else ())).rowcount
    if number is None or number == current(ctx):
        for key in (last_key, said_key, held_key, work_key):
            ctx.state.delete(key)
    forget_words(ctx.state, number)
    return removed


@module.callback("history")
def open_history(ctx: Ctx) -> View:
    return history_screen(ctx)


@module.view("history", parent="menu", title="history")
def history_screen(ctx: Ctx) -> View:
    rows = conversations(ctx)
    if not rows:
        return View(text=ctx.t("history_empty"))
    pages = max(1, -(-len(rows) // page_size))
    page = min(wanted_number(ctx), pages - 1)
    buttons = [Button(label(row), "one", row['conversation'])
               for row in rows[page * page_size:(page + 1) * page_size]]
    if pages > 1:
        buttons.append(Button(ctx.t("previous"), "history", max(0, page - 1)))
        buttons.append(Button(ctx.t("next"), "history", min(pages - 1, page + 1)))
    return View(text=ctx.t("pick.text") + "\n"
                + ctx.t("pick.page", page=italic(page + 1), pages=italic(pages), total=italic(len(rows))),
                buttons=buttons, argument=str(page))


@module.callback("one")
def open_one(ctx: Ctx) -> View:
    return one(ctx)


@module.view("one", parent="history", title="conversation")
def one(ctx: Ctx) -> View:
    number = wanted_number(ctx)
    row = conversation_of(ctx, number)
    if row is None:
        return gone(ctx)
    return View(text=details(ctx, row),
                buttons=[Button(ctx.t("resume"), "resume", number),
                         Button(ctx.t("export"), "export", number),
                         Button(ctx.t("delete"), "delete", number)],
                argument=str(number))


@module.callback("resume")
def resume(ctx: Ctx) -> View:
    number = wanted_number(ctx)
    if conversation_of(ctx, number) is None:
        return gone(ctx)
    ctx.state.set(conversation_key, str(number))
    ctx.state.set(last_key, datetime.now().isoformat(timespec="seconds"))
    ctx.close_screen()
    ctx.log("Conversation " + str(number) + " resumed")
    return View(text=ctx.t("resumed"))


def speaker(ctx: Ctx, role: str) -> str:
    return ctx.t(speakers.get(role, "export_assistant"))


def readable(row: sqlite3.Row) -> str:
    if row['role'] != action_role:
        return row['content']
    done = json.loads(row['content'])
    return action_note(done['tool'], done['said'])


def transcript(ctx: Ctx, number: int) -> str:
    rows = ctx.db.query_all("SELECT role, content, created_at FROM " + table(ctx) +
                            " WHERE user_id = ? AND conversation = ? ORDER BY id;", (ctx.user.id, number))
    entries = ["[" + when(row['created_at']) + "] " + speaker(ctx, row['role']) + "\n" + readable(row) for row in rows]
    return "\n\n".join(entries) + "\n"


@module.callback("export")
def export(ctx: Ctx) -> View | None:
    number = wanted_number(ctx)
    row = conversation_of(ctx, number)
    if row is None:
        return gone(ctx)
    with ctx.workspace() as path:
        name = os.path.join(path, ctx.t("export_file") + " " + when(row['started']).replace(":", "-") + ".txt")
        with open(name, "w", encoding="utf-8") as handle:
            handle.write(transcript(ctx, number))
        ctx.send_file(name, "document")
    ctx.log("Conversation " + str(number) + " exported")
    return None


@module.callback("delete")
def open_delete(ctx: Ctx) -> View:
    return removal(ctx)


@module.view("delete", parent="one", title="delete")
def removal(ctx: Ctx) -> View:
    number = wanted_number(ctx)
    row = conversation_of(ctx, number)
    if row is None:
        return gone(ctx)
    return View(text=ctx.t("sure") + "\n\n" + details(ctx, row),
                buttons=[Button(ctx.t("core:yes_button"), "delete_confirmed", number)],
                argument=str(number))


@module.callback("delete_confirmed")
def confirm_delete(ctx: Ctx) -> View:
    number = wanted_number(ctx)
    if conversation_of(ctx, number) is None:
        return gone(ctx)
    forget(ctx, number)
    ctx.close_screen()
    ctx.log("Conversation " + str(number) + " deleted")
    return View(text=ctx.t("deleted"))


# ----- settings -----

def kept_days(ctx: Ctx) -> int:
    row = ctx.db.query_one("SELECT keep_days FROM " + settings_table(ctx) + " WHERE user_id = ?;", (ctx.user.id,))
    return row['keep_days'] if row is not None else default_keep


def keeping_name(ctx: Ctx, days: int) -> str:
    return ctx.t("keep_days", days=days) if days else ctx.t("keep_always")


@module.settings()
def settings(ctx: Ctx) -> View:
    now = "\n".join([labelled(ctx.t("labels.thinking"),
                              ctx.t("thinking_on" if is_thinking(ctx) else "thinking_off")),
                     labelled(ctx.t("labels.keeping"), keeping_name(ctx, kept_days(ctx)))])
    return View(text=ctx.t("settings_text") + "\n\n" + now,
                buttons=[Button(ctx.t("thinking_mode"), "thinking_mode"),
                         Button(ctx.t("keeping"), "keeping"),
                         Button(ctx.t("modules"), "modules"),
                         Button(ctx.t("wipe"), "wipe")])


@module.callback("thinking_mode")
def open_thinking_mode(ctx: Ctx) -> View:
    return thinking_mode(ctx)


@module.view("thinking_mode", parent="settings", title="thinking_mode")
def thinking_mode(ctx: Ctx) -> View:
    now = labelled(ctx.t("labels.thinking"), ctx.t("thinking_on" if is_thinking(ctx) else "thinking_off"))
    return View(text=ctx.t("thinking_mode_text") + "\n\n" + now,
                buttons=[Button(ctx.t("thinking_off"), "thinking", "0"),
                         Button(ctx.t("thinking_on"), "thinking", "1")], columns=2)


@module.callback("thinking")
def set_thinking(ctx: Ctx) -> View:
    wanted = ctx.arguments[0] if ctx.arguments else ""
    if wanted not in ("0", "1"):
        return View(ctx.t("core:not_working_buttons"), heading=None)
    ctx.state.set(thinking_key, wanted)
    ctx.log("Thinking turned " + ("on" if wanted == "1" else "off"))
    return settings(ctx)


@module.callback("keeping")
def open_keeping(ctx: Ctx) -> View:
    return keeping(ctx)


@module.view("keeping", parent="settings", title="keeping")
def keeping(ctx: Ctx) -> View:
    now = labelled(ctx.t("labels.keeping"), keeping_name(ctx, kept_days(ctx)))
    return View(text=ctx.t("keeping_text") + "\n\n" + now,
                buttons=[Button(keeping_name(ctx, days), "keep", days) for days in keep_choices], columns=2)


@module.callback("keep")
def set_keeping(ctx: Ctx) -> View:
    wanted = ctx.arguments[0] if ctx.arguments else ""
    if not wanted.isdigit() or int(wanted) not in keep_choices:
        return View(ctx.t("core:not_working_buttons"), heading=None)
    ctx.db.execute("INSERT INTO " + settings_table(ctx) + " (user_id, keep_days) VALUES (?, ?) "
                   "ON CONFLICT(user_id) DO UPDATE SET keep_days = excluded.keep_days;", (ctx.user.id, int(wanted)))
    ctx.log("History kept for " + wanted + " days")
    return settings(ctx)


@module.callback("modules")
def open_modules(ctx: Ctx) -> View:
    return modules_screen(ctx)


@module.view("modules", parent="settings", title="modules")
def modules_screen(ctx: Ctx) -> View:
    found = sharing(ctx)
    if not found:
        return View(text=ctx.t("modules_empty"))
    return View(text=ctx.t("modules_text"),
                buttons=[Button(mark(ctx, each.name) + ctx.t(each.name + ":" + each.title), "share", each.name)
                         for each in found])


def mark(ctx: Ctx, name: str) -> str:
    return on_mark if is_open(ctx, name) else off_mark


@module.callback("share")
def share(ctx: Ctx) -> View:
    wanted = ctx.arguments[0] if ctx.arguments else ""
    if wanted not in [each.name for each in sharing(ctx)]:
        return View(ctx.t("core:not_working_buttons"), heading=None)
    if is_open(ctx, wanted):
        ctx.state.set(off_prefix + wanted, "1")
    else:
        ctx.state.delete(off_prefix + wanted)
    ctx.log("Assistant " + ("let into " if is_open(ctx, wanted) else "kept out of ") + wanted)
    return modules_screen(ctx)


@module.callback("wipe")
def open_wipe(ctx: Ctx) -> View:
    return wipe(ctx)


@module.view("wipe", parent="settings", title="wipe")
def wipe(ctx: Ctx) -> View:
    total = len(conversations(ctx))
    if not total:
        return View(text=ctx.t("history_empty"))
    return View(text=ctx.t("wipe_sure") + "\n\n" + labelled(ctx.t("labels.conversations"), total),
                buttons=[Button(ctx.t("core:yes_button"), "wipe_confirmed")])


@module.callback("wipe_confirmed")
def confirm_wipe(ctx: Ctx) -> View:
    removed = forget(ctx)
    ctx.close_screen()
    ctx.log("History wiped, " + str(removed) + " messages")
    return View(text=ctx.t("wiped"))


# ----- forgetting -----

@module.job(interval=forget_every, name="forget")
def forget_old(ctx: JobCtx) -> None:
    kept = {row['user_id']: row['keep_days']
            for row in ctx.db.query_all("SELECT user_id, keep_days FROM " + settings_table(ctx) + ";")}
    now = datetime.now()
    removed = 0
    for row in ctx.db.query_all("SELECT user_id, conversation, MAX(created_at) AS last FROM " + table(ctx) +
                                " GROUP BY user_id, conversation;"):
        days = kept.get(row['user_id'], default_keep)
        if days and row['last'] < (now - timedelta(days=days)).isoformat(timespec="seconds"):
            removed += ctx.db.execute("DELETE FROM " + table(ctx) + " WHERE user_id = ? AND conversation = ?;",
                                      (row['user_id'], row['conversation'])).rowcount
            forget_words(ctx.state_of(row['user_id']), row['conversation'])
    if removed:
        ctx.log("Forgot " + str(removed) + " old messages")
