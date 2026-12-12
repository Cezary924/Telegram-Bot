import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from functools import wraps

from core.api import Button, Ctx, JobCtx, Module, Outcome, View, bold, escape, italic, labelled, plain
from modules.external.documents.word import Broken, Document, Wrong, alignments

module = Module(name="documents", place=25, is_guarded=True, requires=["llm"],
                icons={'name': "📝", 'settings_button': "⚙️", 'resume': "▶️", 'preview': "👀", 'word': "📘", 'pdf': "📄",
                       'delete': "🗑️", 'questions': "❓", 'skip': "⏭️", 'document': "📝", 'previous': "⬅️", 'next': "➡️",
                       'roles.pattern': "📝", 'roles.all_old': "🗂️", 'roles.to_open': "🗂️", 'roles.only_read': "💬"},
                endings={'how': "😊", 'deleted': "✅", 'resumed': "✅", 'gone': "💔", 'no_assistant': "🔒",
                         'old_format': "🤷", 'unreadable': "💔", 'broken': "💔", 'answered': "✅", 'all_answered': "✅",
                         'skipped': "⏭️", 'roles.waiting': "👇", 'replaced': "✅", 'no_preview': "💔", 'ready': "👇"})

open_key = "open"
preview_prefix = "preview."
page_size = 8
date_format = "%Y-%m-%d %H:%M"
keep_choices = [0, 7, 30, 90]
default_keep = 30
forget_every = 60 * 60
part_size = 8000
sources_size = 16000
tray_hours = 24
opening_size = 300
listed_limit = 30
blanks_limit = 60
proposals_limit = 4
question_size = 300
proposal_size = 1500
shown_size = 3000
name_size = 80
title_size = 40
summary_size = 110
text_size = 10000
preview_pages = 10
preview_timeout = 180
preview_script = os.path.join(os.path.dirname(__file__), "preview.py")
kinds = ("preview", "word", "pdf")
look_names = ("bold", "italic", "underline", "size", "font", "color", "alignment", "space_before", "space_after",
              "line_spacing")
look_limits = {'size': (4, 96), 'space_before': (0, 200), 'space_after': (0, 200), 'line_spacing': (0.5, 4)}
color_pattern = re.compile(r"#?([0-9A-Fa-f]{6})")
counted = re.compile(r"^\s*\d+[.)]\s+", re.MULTILINE)
months = {name: number for number, names in enumerate((
    "styczeń stycznia styczniu sty january jan", "luty lutego lutym lut february feb", "marzec marca marcu mar march",
    "kwiecień kwietnia kwietniu kwi april apr", "maj maja maju may", "czerwiec czerwca czerwcu cze june jun",
    "lipiec lipca lipcu lip july jul", "sierpień sierpnia sierpniu sie august aug",
    "wrzesień września wrześniu wrz september sept sep", "październik października październiku paź october oct",
    "listopad listopada listopadzie lis november nov", "grudzień grudnia grudniu gru december dec"), 1)
    for name in names.split()}
month_names = "(" + "|".join(sorted(months, key=len, reverse=True)) + ")"
month_pattern = re.compile(r"(?<![\d:.,/])\d{1,2}(?:st|nd|rd|th)?[ \xa0]+(?:of[ \xa0]+)?" + month_names + r"\b|\b"
                           + month_names + r"\b\.?[ \xa0]+(?:\d{1,2}|\d{4})(?![\d:])", re.IGNORECASE)
namesakes = ("may", "Maja")
years_around = 2
forbidden = re.compile(r"[\\/:*?\"<>|\x00-\x1f]+")
unwritable = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


changing: dict[int, threading.RLock] = {}
drawing = threading.Lock()


class Unreachable(Exception):
    pass


class NotDrawn(Exception):
    pass


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def one_by_one(handler: Callable) -> Callable:
    @wraps(handler)
    def waiting(ctx: Ctx, *arguments, **values):
        with changing.setdefault(ctx.user.id, threading.RLock()):
            return handler(ctx, *arguments, **values)

    return waiting


def table(ctx: Ctx | JobCtx, name: str = "documents") -> str:
    return ctx.db.table(name)


def shortened(text: str, size: int) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= size else line[:size - 1].rstrip() + "…"


def cut(text: str, size: int) -> str:
    return text if len(text) <= size else text[:size - 1].rstrip() + "…"


def when(moment: str) -> str:
    return datetime.fromisoformat(moment).strftime(date_format)


def titled(name: str) -> str:
    return shortened(forbidden.sub(" ", re.sub(r"\.docx?$", "", name.strip(), flags=re.IGNORECASE)), name_size)


# ----- documents -----

def documents_of(ctx: Ctx) -> list[sqlite3.Row]:
    return ctx.db.query_all("SELECT * FROM " + table(ctx) + " WHERE user_id = ? ORDER BY changed_at DESC, id DESC;",
                            (ctx.user.id,))


def document_of(ctx: Ctx, number: int) -> sqlite3.Row | None:
    return ctx.db.query_one("SELECT * FROM " + table(ctx) + " WHERE id = ? AND user_id = ?;", (number, ctx.user.id))


def opened(ctx: Ctx) -> sqlite3.Row | None:
    kept = ctx.state.get(open_key) or ""
    return document_of(ctx, int(kept)) if kept.isdigit() else None


def file_of(ctx: Ctx, number: int) -> sqlite3.Row | None:
    return ctx.db.query_one("SELECT * FROM " + table(ctx, "files") + " WHERE id = ? AND user_id = ?;",
                            (number, ctx.user.id))


def sources_of(ctx: Ctx, number: int) -> list[sqlite3.Row]:
    return ctx.db.query_all("SELECT * FROM " + table(ctx, "files") + " WHERE document_id = ? AND role = 'old' "
                            "ORDER BY id;", (number,))


def open_questions(ctx: Ctx, number: int) -> list[sqlite3.Row]:
    return ctx.db.query_all("SELECT * FROM " + table(ctx, "questions") + " WHERE document_id = ? AND state = 'open' "
                            "ORDER BY id;", (number,))


def use(ctx: Ctx, number: int) -> None:
    ctx.state.set(open_key, str(number))


def touch(ctx: Ctx, number: int) -> None:
    ctx.db.execute("UPDATE " + table(ctx) + " SET changed_at = ?, sent_at = NULL WHERE id = ? AND user_id = ?;",
                   (now(), number, ctx.user.id))


def tray(ctx: Ctx) -> list[sqlite3.Row]:
    since = (datetime.now() - timedelta(hours=tray_hours)).isoformat(timespec="seconds")
    return ctx.db.query_all("SELECT * FROM " + table(ctx, "files") + " WHERE user_id = ? AND document_id IS NULL "
                            "AND role IN ('new', 'old') AND created_at > ? ORDER BY id;", (ctx.user.id, since))


def give_role(ctx: Ctx, files: list[sqlite3.Row], role: str, document: int | None = None) -> None:
    for row in files:
        ctx.db.execute("UPDATE " + table(ctx, "files") + " SET role = ?, document_id = ? WHERE id = ?;",
                       (role, document, row['id']))


def loaded(ctx: Ctx, file_id: str) -> Document:
    data = ctx.download(file_id)
    if data is None:
        raise Unreachable("Telegram gave no file")
    return Document(data)


def edits_of(ctx: Ctx, number: int) -> list[tuple[str, dict]]:
    return [(row['kind'], json.loads(row['data'])) for row in ctx.db.query_all(
        "SELECT kind, data FROM " + table(ctx, "edits") + " WHERE document_id = ? ORDER BY id;", (number,))]


def edit(word: Document, kind: str, data: dict) -> list[int]:
    if kind == "fill":
        for block, text in data['changes']:
            word.fill(block, text)
    elif kind == "replace":
        for block, text in data['changes']:
            word.replace(block, text)
    elif kind == "add":
        return word.add_after(data['after'], data['texts'], data['like'])
    elif kind == "add_row":
        return word.add_row(data['after'], data['texts'])
    elif kind == "remove":
        word.remove(data['blocks'])
    elif kind == "remove_rows":
        word.remove_rows(data['blocks'])
    elif kind == "style":
        word.style(data['blocks'], data['look'], data['fragment'], data['like'])
    return []


def version_of(ctx: Ctx, row: sqlite3.Row) -> str:
    content = json.dumps([row['id'], row['file_id'], row['created_at'], edits_of(ctx, row['id'])], ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()


def current(ctx: Ctx, row: sqlite3.Row, undone: int = 0) -> Document:
    word, edits = loaded(ctx, row['file_id']), edits_of(ctx, row['id'])
    for kind, data in edits[:len(edits) - undone]:
        edit(word, kind, data)
    return word


def changed(ctx: Ctx, row: sqlite3.Row, word: Document, kind: str, data: dict) -> list[int]:
    made = edit(word, kind, data)
    ctx.db.execute("INSERT INTO " + table(ctx, "edits") + " (document_id, kind, data) VALUES (?, ?, ?);",
                   (row['id'], kind, json.dumps(data, ensure_ascii=False)))
    touch(ctx, row['id'])
    ctx.log("Document " + str(row['id']) + " changed - " + kind)
    return made


def settle(ctx: Ctx, number: int, blocks: list[int], state: str) -> None:
    for block in blocks:
        ctx.db.execute("UPDATE " + table(ctx, "questions") + " SET state = ? WHERE document_id = ? AND block = ? "
                       "AND state = 'open';", (state, number, block))


def forget_missing(ctx: Ctx, number: int, word: Document) -> None:
    for row in ctx.db.query_all("SELECT id, block FROM " + table(ctx, "questions") + " WHERE document_id = ?;",
                                (number,)):
        if row['block'] not in word.blocks:
            ctx.db.execute("DELETE FROM " + table(ctx, "questions") + " WHERE id = ?;", (row['id'],))


def left_blank(ctx: Ctx, number: int, word: Document) -> list[int]:
    skipped = {row['block'] for row in ctx.db.query_all(
        "SELECT block FROM " + table(ctx, "questions") + " WHERE document_id = ? AND state = 'skipped';", (number,))}
    return [block for block in word.blanks() if block not in skipped]


def explained(ctx: Ctx, error: Exception) -> str:
    if isinstance(error, Wrong):
        return ctx.t("wrong." + error.key, **error.values)
    ctx.error("Could not open a document - " + type(error).__name__, str(error))
    return ctx.t("broken" if isinstance(error, Broken) else "unreadable")


# ----- files -----

@module.file(".docx", ".doc")
def take_file(ctx: Ctx, name: str, file_id: str) -> Outcome:
    if name.lower().endswith(".doc"):
        return Outcome.refused(ctx.t("old_format"))
    try:
        word = loaded(ctx, file_id)
    except (Broken, Unreachable) as error:
        return Outcome.refused(explained(ctx, error))
    give_role(ctx, [row for row in tray(ctx) if row['name'] == name], "replaced")
    number = ctx.db.execute("INSERT INTO " + table(ctx, "files") + " (user_id, role, name, file_id, created_at) "
                            "VALUES (?, 'new', ?, ?, ?);", (ctx.user.id, name, file_id, now())).lastrowid
    ctx.log("Word file " + str(number) + " taken")
    opening = shortened(" ".join(word.lines(is_numbered=False)), opening_size)
    return Outcome.done(ctx.t("file", file=number, blocks=len(word.blocks), blanks=len(word.blanks())) + "\n"
                        + escape(opening), view=roles(ctx))


# ----- roles of files -----

def names_of(files: list[sqlite3.Row]) -> str:
    return ", ".join(row['name'] for row in files)


def roles(ctx: Ctx) -> View:
    files, row = tray(ctx), opened(ctx)
    fresh = [each for each in files if each['role'] == "new"]
    old = [each for each in files if each['role'] == "old"]
    text = ctx.t("roles.one" if len(fresh) == 1 else "roles.many")
    if old:
        text += "\n\n" + labelled(ctx.t("roles.old"), names_of(old))
    buttons = [Button(ctx.t("roles.pattern", name=shortened(each['name'], title_size)), "pattern", each['id'])
               for each in fresh]
    if row is not None:
        buttons.append(Button(ctx.t("roles.to_open", name=shortened(row['name'], title_size)), "old", row['id']))
    buttons.append(Button(ctx.t("roles.all_old"), "old", 0))
    buttons.append(Button(ctx.t("roles.only_read"), "only_read"))
    return View(text=text, buttons=buttons)


def decided(ctx: Ctx, said: str, note: str = "") -> None:
    if ctx.message is not None:
        ctx.edit(ctx.message.message_id, said)
    if note:
        ctx.ask("llm", "go_on", note)


def is_busy(ctx: Ctx) -> bool:
    if not ctx.ask("llm", "is_busy"):
        return False
    ctx.reply(View(ctx.t("llm:busy")))
    return True


@module.callback("pattern", is_background=True)
def choose_pattern(ctx: Ctx) -> View | None:
    if is_busy(ctx):
        return None
    files = tray(ctx)
    chosen = next((row for row in files if row['id'] == wanted_number(ctx)), None)
    if chosen is None:
        return View(ctx.t("core:not_working_buttons"), heading=None)
    old = [row for row in files if row['id'] != chosen['id']]
    title = titled(chosen['name']) or bare(ctx, "document")
    number = ctx.db.execute("INSERT INTO " + table(ctx) + " (user_id, name, file_id, wishes, conversation, created_at, "
                            "changed_at) VALUES (?, ?, ?, ?, ?, ?, ?);",
                            (ctx.user.id, title, chosen['file_id'],
                             cleaned(ctx.ask("llm", "held_words") or ""), ctx.ask("llm", "keep", title) or 0, now(),
                             now())).lastrowid
    give_role(ctx, [chosen], "pattern", number)
    give_role(ctx, old, "old", number)
    use(ctx, number)
    ctx.log("Document " + str(number) + " started")
    said = labelled(ctx.t("roles.working_on"), chosen['name'])
    note = bare(ctx, "roles.note_pattern", name=chosen['name'], document=number)
    if old:
        said += "\n" + labelled(ctx.t("roles.old"), names_of(old))
        note += "\n" + bare(ctx, "roles.note_old", names=names_of(old))
    decided(ctx, said, note + "\n" + bare(ctx, "roles.note_start" if old else "roles.note_alone"))
    return None


@module.callback("old", is_background=True)
def choose_old(ctx: Ctx) -> View | None:
    if is_busy(ctx):
        return None
    files, number = tray(ctx), wanted_number(ctx)
    row = document_of(ctx, number)
    if not files or (number and row is None):
        return View(ctx.t("core:not_working_buttons"), heading=None)
    said = labelled(ctx.t("roles.old"), names_of(files))
    if row is None:
        give_role(ctx, files, "old")
        decided(ctx, said + "\n\n" + ctx.t("roles.waiting"))
        return None
    names = [each['name'] for each in files]
    give_role(ctx, [each for each in sources_of(ctx, row['id']) if each['name'] in names], "replaced")
    give_role(ctx, files, "old", row['id'])
    use(ctx, row['id'])
    ctx.ask("llm", "keep", row['name'])
    touch(ctx, row['id'])
    ctx.log("Document " + str(row['id']) + " got old files")
    decided(ctx, labelled(ctx.t("roles.working_on"), row['name']) + "\n" + said,
            bare(ctx, "roles.note_pattern", name=row['name'], document=row['id']) + "\n"
            + bare(ctx, "roles.note_more", names=names_of(files)) + "\n" + bare(ctx, "roles.note_start"))
    return None


@module.callback("only_read", is_background=True)
def choose_reading(ctx: Ctx) -> View | None:
    if is_busy(ctx):
        return None
    files = tray(ctx)
    if not files:
        return View(ctx.t("core:not_working_buttons"), heading=None)
    give_role(ctx, files, "read")
    decided(ctx, labelled(ctx.t("roles.reading"), names_of(files)),
            bare(ctx, "roles.note_read", names=", ".join(row['name'] + " - " + str(row['id']) for row in files)))
    return None


# ----- assistant -----

def parts_of(lines: list[str]) -> list[str]:
    parts, part = [], ""
    for line in lines:
        if part and len(part) + len(line) + 1 > part_size:
            parts.append(part)
            part = ""
        part = part + "\n" + line if part else line
    return parts + [part] if part or not parts else parts


def reading(ctx: Ctx, lines: list[str], part: int) -> dict:
    pieces = parts_of(lines)
    if not 1 <= part <= len(pieces):
        raise Wrong("no_part", parts=len(pieces))
    return {'part': part, 'parts': len(pieces), 'text': pieces[part - 1] or bare(ctx, "nothing_written")}


def bare(ctx: Ctx, key: str, **values) -> str:
    return plain(ctx.t(key, **values))


def standing(ctx: Ctx, row: sqlite3.Row, word: Document) -> dict:
    questions = open_questions(ctx, row['id'])
    blank, asked = left_blank(ctx, row['id'], word), [each['block'] for each in questions]
    found: dict = {'blank_blocks': blank[:blanks_limit]}
    if sources_of(ctx, row['id']) and any(block not in asked for block in blank):
        found['to_do'] = bare(ctx, "to_do", blocks=", ".join(str(block) for block in blank if block not in asked))
    if questions:
        found['open_questions'] = [{'block': each['block'], 'question': each['question'],
                                    'proposals': json.loads(each['proposals'])} for each in questions]
    return found


def about(ctx: Ctx, row: sqlite3.Row) -> dict:
    files = [{'file': each['id'], 'name': each['name']} for each in sources_of(ctx, row['id'])]
    return {'document_id': row['id'], 'name': row['name'], 'sources': files} | \
        ({'wishes': row['wishes']} if row['wishes'] else {})


def is_at_hand(ctx: Ctx) -> bool:
    row = opened(ctx)
    return row is not None and row['conversation'] == ctx.ask("llm", "conversation")


def turn(ctx: Ctx) -> str:
    return ctx.ask("llm", "turn") or ""


def numbers_in(text: str) -> set[int]:
    return {int(found) for found in re.findall(r"\d+", text)} | \
        {months[found.casefold()] for pair in month_pattern.findall(text) for found in pair
         if found and found not in namesakes}


def words_in(text: str) -> set[str]:
    return {found.casefold() for found in re.findall(r"\w+", text)}


def words_of_sources(ctx: Ctx, row: sqlite3.Row) -> set[str]:
    return {word for each in sources_of(ctx, row['id'])
            for word in words_in("\n".join(loaded(ctx, each['file_id']).lines(is_numbered=False)))}


def sources_read(ctx: Ctx, row: sqlite3.Row) -> tuple[list[dict], set[int]]:
    texts, numbers, left = [], set(), sources_size
    for each in sources_of(ctx, row['id']):
        lines = loaded(ctx, each['file_id']).lines(is_numbered=False)
        numbers |= numbers_in("\n".join(lines))
        found = {'file': each['id'], 'name': each['name']} | \
            (reading(ctx, lines, 1) if left > 0 else {'text': bare(ctx, "read_apart")})
        left -= len(found['text'])
        texts.append(found)
    return texts, numbers


def overview(ctx: Ctx, row: sqlite3.Row, has_look: bool = False) -> Outcome:
    try:
        word = current(ctx, row)
        sources, numbers = sources_read(ctx, row)
        found = about(ctx, row) | {'how': bare(ctx, "guide")} | standing(ctx, row, word) | \
            {'document': reading(ctx, word.lines(has_look=has_look), 1), 'old_documents': sources}
    except (Broken, Unreachable, Wrong) as error:
        return Outcome.refused(explained(ctx, error))
    ctx.db.execute("UPDATE " + table(ctx) + " SET read_turn = ?, numbers = ? WHERE id = ?;",
                   (turn(ctx), json.dumps(sorted(numbers)), row['id']))
    return Outcome.done(found, view=next_question(ctx, row))


def worked_on(ctx: Ctx) -> sqlite3.Row:
    row = opened(ctx)
    if row is None:
        raise Wrong("nothing_open")
    if row['read_turn'] != turn(ctx):
        raise Wrong("not_read")
    return row


def agreed_on(ctx: Ctx) -> sqlite3.Row:
    row = opened(ctx)
    if row is None or not ctx.is_pressed:
        return worked_on(ctx)
    return row


@one_by_one
def worked(ctx: Ctx, kind: str, data: dict, blocks: list[int] | None = None) -> Outcome:
    try:
        row = worked_on(ctx)
        word = current(ctx, row)
        made = changed(ctx, row, word, kind, data)
    except (Broken, Unreachable, Wrong) as error:
        return Outcome.refused(explained(ctx, error))
    settle(ctx, row['id'], blocks or [], "answered")
    told: dict = {'new_blocks': made} if made else {}
    if kind == "style":
        told['look_now'] = [{'block': number, 'look': word.described(word.block(number))} for number in data['blocks']]
    return Outcome.done(told | standing(ctx, row, word), view=after_work)


def unfounded(ctx: Ctx, row: sqlite3.Row, word: Document, text: str, allowed: set[int] | None = None) -> list[int]:
    said = numbers_in("\n".join([ctx.ask("llm", "said") or "", row['wishes'], *word.lines(is_numbered=False)])) | \
        (allowed or set())
    known, year = set(json.loads(row['numbers'])), datetime.now().year
    return sorted(number for number in numbers_in(counted.sub("", text))
                  if number not in said and (abs(number - year) <= years_around or number not in known))


def after_work(ctx: Ctx) -> View | None:
    row = opened(ctx)
    return None if row is None else next_question(ctx, row) or preview(ctx, row)


def wanted_preview(ctx: Ctx) -> View | None:
    row = opened(ctx)
    if row is None:
        return None
    is_asked_now = any(each['turn'] == turn(ctx) for each in open_questions(ctx, row['id']))
    return next_question(ctx, row) if is_asked_now else preview(ctx, row)


def preview(ctx: Ctx, row: sqlite3.Row) -> View | None:
    try:
        return deliver(ctx, row, current(ctx, row), "preview")
    except (Broken, Unreachable, Wrong) as error:
        return View(text=explained(ctx, error))


def put_question(ctx: Ctx, number: int, block: int, question: str, proposals: list[str], state: str = "open") -> None:
    ctx.db.execute("DELETE FROM " + table(ctx, "questions") + " WHERE document_id = ? AND block = ?;", (number, block))
    ctx.db.execute("INSERT INTO " + table(ctx, "questions") + " (document_id, block, question, proposals, state, turn) "
                   "VALUES (?, ?, ?, ?, ?, ?);",
                   (number, block, question, json.dumps(proposals, ensure_ascii=False), state, turn(ctx)))


def cleaned(text: str) -> str:
    return unwritable.sub("", text.replace("\r\n", "\n"))[:text_size]


def listed(ctx: Ctx, lines: Sequence[str]) -> str:
    kept, size = [], 0
    for line in lines:
        size += len(line)
        if kept and size > shown_size:
            return "\n".join(kept) + "\n" + ctx.t("more", total=len(lines) - len(kept))
        kept.append(line)
    return "\n".join(kept)


@module.action("list")
def act_list(ctx: Ctx) -> Outcome:
    return Outcome.done([{'document_id': row['id'], 'name': row['name'], 'changed': when(row['changed_at']),
                          'state': plain(state_of(ctx, row))} for row in documents_of(ctx)[:listed_limit]])


@module.action("open", parameters={'document_id': int}, is_step=True)
def act_open(ctx: Ctx, document_id: int) -> Outcome:
    row = document_of(ctx, document_id)
    if row is None:
        return Outcome.refused(ctx.t("gone"))
    use(ctx, row['id'])
    keep_conversation(ctx, row, ctx.ask("llm", "keep", row['name']))
    return overview(ctx, row)


@module.action("read", parameters={'file': int, 'part': int, 'with_look': bool},
               optional=["file", "part", "with_look"], is_step=True, when=is_at_hand)
def act_read(ctx: Ctx, file: int | None, part: int | None, with_look: bool | None) -> Outcome:
    row = opened(ctx)
    try:
        source = file_of(ctx, file) if file else None
        if file and not (source is not None and row is not None and source['document_id'] == row['id']
                         and source['role'] == "pattern"):
            if source is None:
                raise Wrong("no_file", files=file)
            return Outcome.done({'file': source['id'], 'name': source['name']} | reading(
                ctx, loaded(ctx, source['file_id']).lines(is_numbered=False), part or 1))
        if row is None:
            raise Wrong("nothing_open")
        if (part or 1) == 1:
            return overview(ctx, row, bool(with_look))
        return Outcome.done(reading(ctx, current(ctx, row).lines(has_look=bool(with_look)), part or 1))
    except (Broken, Unreachable, Wrong) as error:
        return Outcome.refused(explained(ctx, error))


@module.action("fill", parameters={'changes': [{'block': int, 'text': str}]}, is_step=True)
@one_by_one
def act_fill(ctx: Ctx, changes: list[dict]) -> Outcome:
    if not changes:
        return Outcome.refused(ctx.t("wrong.no_change"))
    try:
        row = worked_on(ctx)
        word = current(ctx, row)
    except (Broken, Unreachable, Wrong) as error:
        return Outcome.refused(explained(ctx, error))
    proposed = {each['block']: numbers_in(each['question'] + "\n" + each['proposals'])
                for each in open_questions(ctx, row['id']) if each['turn'] != turn(ctx)}
    wanted, left = [], []
    for block, text in [(each['block'], cleaned(each['text'])) for each in changes]:
        try:
            word.check(block, text)
            lost = word.lost(block, text)
            if lost:
                raise Wrong("ready_text", text=shortened(lost, question_size))
            if unfounded(ctx, row, word, text, proposed.get(block)):
                place = word.place_of(block)
                put_question(ctx, row['id'], block, plain(ctx.t("question.check_place", place=place) if place
                                                          else ctx.t("question.check")), [text[:proposal_size]])
                raise Wrong("unfounded")
            if word.block(block).text.strip() != text.strip():
                wanted.append([block, text])
        except Wrong as error:
            left.append({'block': block, 'reason': plain(explained(ctx, error))})
    if wanted:
        changed(ctx, row, word, "fill", {'changes': wanted})
        settle(ctx, row['id'], [block for block, _ in wanted], "answered")
    told = {'written': [block for block, _ in wanted]} | ({'not_written': left} if left else {})
    return Outcome.done(told | standing(ctx, row, word), view=after_work)


@module.action("replace", parameters={'changes': [{'block': int, 'text': str}]}, is_confirmed=True)
@one_by_one
def act_replace(ctx: Ctx, changes: list[dict]) -> Outcome:
    wanted = [(int(each['block']), cleaned(each['text'])) for each in changes]
    try:
        row = agreed_on(ctx)
        word = current(ctx, row)
        wanted = [(block, text) for block, text in wanted if word.block(block).text.strip() != text.strip()]
        if not wanted:
            raise Wrong("no_change")
        before = [word.block(block).text for block, _ in wanted]
        edit(word, "replace", {'changes': wanted})
        after = [word.block(block).text for block, _ in wanted]
    except (Broken, Unreachable, Wrong) as error:
        return Outcome.refused(explained(ctx, error))
    lines = [italic(shortened(old, question_size) or "-") + " → " + italic(shortened(new, question_size) or "-")
             for old, new in zip(before, after)]
    basis = version_of(ctx, row)
    return Outcome.ask(ctx.t("replace_sure") + "\n\n" + listed(ctx, lines),
                       lambda: recorded(ctx, row, basis, "replace", {'changes': wanted}), after_work, basis)


@one_by_one
def recorded(ctx: Ctx, row: sqlite3.Row, basis: str, kind: str, data: dict) -> str:
    if version_of(ctx, row) != basis:
        return ctx.t("core:assistant.outdated")
    word = current(ctx, row)
    changed(ctx, row, word, kind, data)
    forget_missing(ctx, row['id'], word)
    settle(ctx, row['id'], data['blocks'] if 'blocks' in data else [block for block, _ in data['changes']], "answered")
    return ctx.t("replaced")


def fits(word: Document, block: int, text: str) -> bool:
    try:
        word.check(block, text)
        return True
    except Wrong:
        return False


@module.action("ask", parameters={'questions': [{'block': int, 'question': str, 'proposals': [str]}]}, is_step=True)
@one_by_one
def act_ask(ctx: Ctx, questions: list[dict]) -> Outcome:
    if not questions:
        return Outcome.refused(ctx.t("wrong.no_question"))
    prepared: list[tuple[int, str, list[str]]] = []
    wanted: list[tuple[int, str]] = []
    left: list[dict] = []
    try:
        row = worked_on(ctx)
        word = current(ctx, row)
        known = words_of_sources(ctx, row)
        for each in questions:
            block, question = int(each['block']), shortened(each['question'], question_size)
            given = dict.fromkeys(cleaned(text).strip()[:proposal_size] for text in each['proposals'])
            if not question:
                raise Wrong("no_question")
            if word.lost(block, ""):
                left.append({'block': block, 'reason': bare(ctx, "wrong.ready_text", text=word.block(block).text)})
                continue
            proposals = [text for text in given if text and fits(word, block, text)][:proposals_limit]
            if len(proposals) == 1 and words_in(proposals[0]) <= known | words_in(word.block(block).text) and \
                    not unfounded(ctx, row, word, proposals[0]):
                wanted.append((block, proposals[0]))
            else:
                prepared.append((block, question, proposals))
        if wanted:
            changed(ctx, row, word, "fill", {'changes': wanted})
    except (Broken, Unreachable, Wrong) as error:
        return Outcome.refused(explained(ctx, error))
    settle(ctx, row['id'], [block for block, _ in wanted], "answered")
    for block, question, proposals in prepared:
        put_question(ctx, row['id'], block, question, proposals)
    touch(ctx, row['id'])
    told: dict = {'asked': [block for block, _, _ in prepared]}
    if wanted:
        told |= {'written': [block for block, _ in wanted], 'why_written': bare(ctx, "found_in_sources")}
    if left:
        told['not_asked'] = left
    return Outcome.done(told | standing(ctx, row, word) | ({'note': bare(ctx, "asked")} if prepared else {}),
                        view=after_work)


@module.action("skip", parameters={'blocks': [int]}, is_step=True)
@one_by_one
def act_skip(ctx: Ctx, blocks: list[int]) -> Outcome:
    try:
        row = worked_on(ctx)
        word = current(ctx, row)
        for block in blocks:
            word.block(block)
    except (Broken, Unreachable, Wrong) as error:
        return Outcome.refused(explained(ctx, error))
    for block in blocks:
        put_question(ctx, row['id'], block, "", [], "skipped")
    return Outcome.done(standing(ctx, row, word), view=after_work)


@module.action("add", parameters={'after': int, 'texts': [str], 'as_row': bool, 'like': int},
               optional=["as_row", "like"], is_step=True)
@one_by_one
def act_add(ctx: Ctx, after: int, texts: list[str], as_row: bool | None, like: int | None) -> Outcome:
    if not texts:
        return Outcome.refused(ctx.t("wrong.no_change"))
    try:
        row = worked_on(ctx)
        word = current(ctx, row)
        if as_row is None and word.block(after).cell is not None:
            raise Wrong("row_or_not", cells=word.cells_in_row(after))
        if as_row and len(texts) < word.cells_in_row(after):
            raise Wrong("few_cells", cells=word.cells_in_row(after))
        numbers = unfounded(ctx, row, word, "\n".join(texts))
        if numbers:
            raise Wrong("unknown_numbers", numbers=", ".join(str(number) for number in numbers))
    except (Broken, Unreachable, Wrong) as error:
        return Outcome.refused(explained(ctx, error))
    return worked(ctx, "add_row" if as_row else "add",
                  {'after': after, 'texts': [cleaned(text) for text in texts], 'like': like or None})


@module.action("remove", parameters={'blocks': [int], 'whole_rows': bool}, optional=["whole_rows"], is_confirmed=True)
@one_by_one
def act_remove(ctx: Ctx, blocks: list[int], whole_rows: bool | None) -> Outcome:
    if not blocks:
        return Outcome.refused(ctx.t("wrong.no_change"))
    kind, data = "remove_rows" if whole_rows else "remove", {'blocks': list(dict.fromkeys(blocks))}
    try:
        row = agreed_on(ctx)
        word = current(ctx, row)
        gone_texts = [word.block(number).text for number in blocks]
        edit(word, kind, data)
    except (Broken, Unreachable, Wrong) as error:
        return Outcome.refused(explained(ctx, error))
    lines = [italic(shortened(text, question_size)) for text in gone_texts if text.strip()]
    basis = version_of(ctx, row)
    question = ctx.t("remove_rows_sure" if whole_rows else "remove_sure")
    return Outcome.ask(question + "\n\n" + listed(ctx, lines or ["-"]),
                       lambda: recorded(ctx, row, basis, kind, data), after_work, basis)


def look_of(values: dict) -> dict:
    look = {name: value for name, value in values.items() if value is not None and value != ""}
    for name, (low, high) in look_limits.items():
        if name in look and not low <= look[name] <= high:
            raise Wrong("number", name=name, low=low, high=high)
    if look.get('alignment', "left") not in alignments:
        raise Wrong("alignment")
    if 'color' in look:
        found = color_pattern.fullmatch(str(look['color']))
        if found is None:
            raise Wrong("color")
        look['color'] = found.group(1).upper()
    return look


@module.action("style", parameters={'blocks': [int], 'fragment': str, 'like': int, 'bold': bool, 'italic': bool,
                                    'underline': bool, 'size': float, 'font': str, 'color': str, 'alignment': str,
                                    'space_before': float, 'space_after': float, 'line_spacing': float},
               optional=["fragment", "like", *look_names], is_step=True)
def act_style(ctx: Ctx, blocks: list[int], fragment: str | None, like: int | None, **values) -> Outcome:
    try:
        look = look_of(values)
    except Wrong as error:
        return Outcome.refused(explained(ctx, error))
    if not blocks or not (look or like):
        return Outcome.refused(ctx.t("wrong.no_change"))
    return worked(ctx, "style", {'blocks': blocks, 'look': look, 'fragment': fragment or "", 'like': like or None})


@module.action("undo", is_step=True)
@one_by_one
def act_undo(ctx: Ctx) -> Outcome:
    row = opened(ctx)
    if row is None:
        return Outcome.refused(ctx.t("wrong.nothing_open"))
    if not edits_of(ctx, row['id']):
        return Outcome.refused(ctx.t("wrong.no_undo"))
    try:
        word = current(ctx, row, undone=1)
    except (Broken, Unreachable) as error:
        return Outcome.refused(explained(ctx, error))
    ctx.db.execute("DELETE FROM " + table(ctx, "edits") + " WHERE id = (SELECT MAX(id) FROM " + table(ctx, "edits") +
                   " WHERE document_id = ?);", (row['id'],))
    touch(ctx, row['id'])
    forget_missing(ctx, row['id'], word)
    ctx.log("Document " + str(row['id']) + " changed - undo")
    outcome = overview(ctx, row)
    return Outcome.done(outcome.result if outcome.status == "done" else standing(ctx, row, word), view=after_work)


@module.action("send", parameters={'kind': str, 'name': str}, optional=["name"], is_step=True)
def act_send(ctx: Ctx, kind: str, name: str | None) -> Outcome:
    row = opened(ctx)
    if row is None:
        return Outcome.refused(ctx.t("wrong.nothing_open"))
    if kind not in kinds:
        return Outcome.refused(ctx.t("wrong.kind", kinds=", ".join(kinds)))
    if titled(name or ""):
        ctx.db.execute("UPDATE " + table(ctx) + " SET name = ? WHERE id = ?;", (titled(name or ""), row['id']))
        row = opened(ctx) or row
    try:
        word = current(ctx, row)
        if kind == "preview":
            return Outcome.done({'sent': kind, 'note': bare(ctx, "sent")} | standing(ctx, row, word),
                                view=wanted_preview)
        view = deliver(ctx, row, word, kind)
    except (Broken, Unreachable, Wrong) as error:
        return Outcome.refused(explained(ctx, error))
    return Outcome.done({'sent': kind, 'note': bare(ctx, "sent_file")} | standing(ctx, row, word), view=view)


@module.context()
def summary(ctx: Ctx) -> str:
    row = opened(ctx)
    waiting = [each for each in tray(ctx) if each['role'] == "new"]
    choosing = [ctx.t("summary.choosing", files=names_of(waiting))] if waiting else []
    if row is None:
        return "\n".join(choosing)
    questions = open_questions(ctx, row['id'])
    lines = [ctx.t("summary.at_hand" if is_at_hand(ctx) else "summary.open", name=row['name'], id=row['id']),
             ctx.t("summary.sources", total=len(sources_of(ctx, row['id'])), state=plain(state_of(ctx, row)))]
    lines += choosing
    if questions:
        lines.append(ctx.t("summary.asking", block=questions[0]['block'],
                           question=shortened(questions[0]['question'], summary_size)))
    return "\n".join(lines)


# ----- questions -----

def heading_of(ctx: Ctx, row: sqlite3.Row) -> str:
    return ctx.t("name") + escape(" > ") + escape(row['name'])


def next_question(ctx: Ctx, row: sqlite3.Row) -> View | None:
    questions = open_questions(ctx, row['id'])
    if not questions:
        return None
    asked = questions[0]
    proposals = json.loads(asked['proposals'])
    size = shown_size // max(1, len(proposals))
    choices = "\n".join(str(number) + ". " + escape(cut(text, size)) for number, text in enumerate(proposals, 1))
    buttons = [Button(str(number), "answer", asked['id'], number) for number in range(1, len(proposals) + 1)]
    text = [bold(asked['question']), choices, ctx.t("question.hint" if proposals else "question.typed") + "\n"
            + labelled(ctx.t("question.left"), len(questions))]
    return View(text="\n\n".join(part for part in text if part), heading=heading_of(ctx, row),
                buttons=buttons + [Button(ctx.t("skip"), "skip", asked['id'])], columns=max(1, len(proposals)))


def asked_about(ctx: Ctx) -> tuple[sqlite3.Row, sqlite3.Row] | None:
    number = wanted_number(ctx)
    asked = ctx.db.query_one("SELECT * FROM " + table(ctx, "questions") + " WHERE id = ? AND state = 'open';",
                             (number,))
    row = document_of(ctx, asked['document_id']) if asked is not None else None
    return None if asked is None or row is None else (asked, row)


def following(ctx: Ctx, row: sqlite3.Row, asked: sqlite3.Row, said: str) -> View:
    if ctx.message is not None:
        ctx.edit(ctx.message.message_id, bold(asked['question']) + "\n\n" + said)
    return next_question(ctx, row) or View(text=ctx.t("all_answered"), buttons=sending_buttons(ctx, row, "preview"))


@module.callback("answer", is_background=True)
@one_by_one
def answer(ctx: Ctx) -> View:
    found = asked_about(ctx)
    number = int(ctx.arguments[1]) if len(ctx.arguments) > 1 and ctx.arguments[1].isdigit() else 0
    if found is None or not 1 <= number <= len(json.loads(found[0]['proposals'])):
        return View(ctx.t("core:not_working_buttons"), heading=None)
    asked, row = found
    text = json.loads(asked['proposals'])[number - 1]
    try:
        changed(ctx, row, current(ctx, row), "fill", {'changes': [[asked['block'], text]]})
    except (Broken, Unreachable, Wrong) as error:
        return View(text=explained(ctx, error))
    settle(ctx, row['id'], [asked['block']], "answered")
    return following(ctx, row, asked, ctx.t("answered", answer=italic(text)))


@module.callback("skip", is_background=True)
@one_by_one
def skip(ctx: Ctx) -> View:
    found = asked_about(ctx)
    if found is None:
        return View(ctx.t("core:not_working_buttons"), heading=None)
    asked, row = found
    settle(ctx, row['id'], [asked['block']], "skipped")
    return following(ctx, row, asked, ctx.t("skipped"))


@module.callback("questions")
def show_questions(ctx: Ctx) -> View:
    row = document_of(ctx, wanted_number(ctx))
    if row is None:
        return gone(ctx)
    use(ctx, row['id'])
    return next_question(ctx, row) or View(text=ctx.t("all_answered"), buttons=sending_buttons(ctx, row, "preview"))


# ----- sending -----

def drawn(word: Document, folder: str, limit: int) -> int:
    source = os.path.join(folder, "source.docx")
    with open(source, "wb") as handle:
        handle.write(word.saved(is_preview=True))
    try:
        with drawing:
            done = subprocess.run([sys.executable, preview_script, source, folder, str(limit)], capture_output=True,
                                  timeout=preview_timeout)
    except (OSError, subprocess.SubprocessError) as error:
        raise NotDrawn(type(error).__name__ + " " + str(error)) from error
    if done.returncode != 0:
        raise NotDrawn(done.stderr.decode("utf-8", "replace")[-300:])
    return int(done.stdout)


def sending_buttons(ctx: Ctx, row: sqlite3.Row, *more: str) -> list[Button]:
    buttons = [Button(ctx.t(kind), "send", row['id'], kind) for kind in (*more, "word", "pdf")]
    if open_questions(ctx, row['id']):
        buttons.append(Button(ctx.t("questions"), "questions", row['id']))
    return buttons


def deliver(ctx: Ctx, row: sqlite3.Row, word: Document, kind: str) -> View | None:
    with ctx.workspace() as path:
        view = None
        try:
            if kind == "preview":
                return shown(ctx, row, word, path)
            if kind == "pdf":
                drawn(word, path, 0)
        except Exception as error:
            ctx.error("Could not draw a document - " + type(error).__name__, str(error))
            kind, view = "word", View(text=ctx.t("no_preview"))
        target = os.path.join(path, row['name'] + (".docx" if kind == "word" else ".pdf"))
        if kind == "word":
            with open(target, "wb") as handle:
                handle.write(word.saved())
        else:
            os.replace(os.path.join(path, "document.pdf"), target)
        ctx.send_file(target, "document")
    ctx.db.execute("UPDATE " + table(ctx) + " SET sent_at = ? WHERE id = ?;", (now(), row['id']))
    ctx.log("Document " + str(row['id']) + " sent")
    return view


def shown(ctx: Ctx, row: sqlite3.Row, word: Document, path: str) -> View:
    pages = drawn(word, path, preview_pages)
    names: list[str] = os.listdir(path)
    sent = ctx.send_album([os.path.join(path, name) for name in sorted(names) if name.endswith(".png")])
    for message_id in json.loads(ctx.state.get(preview_prefix + str(row['id'])) or "[]"):
        ctx.remove(message_id)
    ctx.state.set(preview_prefix + str(row['id']), json.dumps(sent))
    ctx.log("Document " + str(row['id']) + " shown")
    text = ctx.t("ready") if pages <= preview_pages else \
        ctx.t("ready_part", shown=italic(preview_pages), pages=italic(pages))
    blank = [word.place_of(number) or str(number) for number in left_blank(ctx, row['id'], word)]
    if blank:
        text += "\n\n" + labelled(ctx.t("still_blank"), shortened(", ".join(dict.fromkeys(blank)), question_size))
    return View(text=text, heading=heading_of(ctx, row),
                buttons=sending_buttons(ctx, row), columns=2)


@module.callback("send", is_background=True)
def send(ctx: Ctx) -> View | None:
    row = document_of(ctx, wanted_number(ctx))
    kind = ctx.arguments[1] if len(ctx.arguments) > 1 else ""
    if row is None or kind not in kinds:
        return gone(ctx)
    use(ctx, row['id'])
    try:
        return deliver(ctx, row, current(ctx, row), kind)
    except (Broken, Unreachable, Wrong) as error:
        return View(text=explained(ctx, error))


# ----- menu -----

def wanted_number(ctx: Ctx) -> int:
    return int(ctx.arguments[0]) if ctx.arguments and ctx.arguments[0].isdigit() else 0


def state_of(ctx: Ctx, row: sqlite3.Row) -> str:
    questions = len(open_questions(ctx, row['id']))
    if questions:
        return ctx.t("state.questions", total=questions)
    return ctx.t("state.sent" if row['sent_at'] else "state.working")


def label(row: sqlite3.Row) -> str:
    return when(row['changed_at']) + " · " + escape(shortened(row['name'], title_size))


def details(ctx: Ctx, row: sqlite3.Row) -> str:
    sources = ", ".join(each['name'] for each in sources_of(ctx, row['id']))
    lines = [labelled(ctx.t("labels.name"), row['name']), labelled(ctx.t("labels.started"), when(row['created_at'])),
             labelled(ctx.t("labels.changed"), when(row['changed_at'])),
             labelled(ctx.t("labels.state"), state_of(ctx, row))]
    return "\n".join(lines + ([labelled(ctx.t("labels.sources"), sources)] if sources else []))


def gone(ctx: Ctx) -> View:
    ctx.close_screen()
    return View(text=ctx.t("gone"))


@module.command("documents")
def command_documents(ctx: Ctx) -> View:
    return menu(ctx)


@module.callback("menu")
def open_menu(ctx: Ctx) -> View:
    return menu(ctx)


@module.view("menu")
def menu(ctx: Ctx) -> View:
    if not ctx.has_module("llm"):
        return View(text=ctx.t("no_assistant"))
    rows = documents_of(ctx)
    pages = max(1, -(-len(rows) // page_size))
    page = min(wanted_number(ctx), pages - 1)
    buttons = [Button(label(row), "one", row['id']) for row in rows[page * page_size:(page + 1) * page_size]]
    if pages > 1:
        buttons.append(Button(ctx.t("previous"), "menu", max(0, page - 1)))
        buttons.append(Button(ctx.t("next"), "menu", min(pages - 1, page + 1)))
    buttons.append(Button.settings(ctx.t("settings_button"), module.name))
    pick = ctx.t("pick.text") + "\n" + ctx.t("pick.page", page=italic(page + 1), pages=italic(pages),
                                             total=italic(len(rows)))
    return View(text=ctx.t("how") + "\n\n" + ctx.t("privacy") + ("\n\n" + pick if rows else ""), buttons=buttons,
                argument=str(page))


@module.callback("one")
def open_one(ctx: Ctx) -> View:
    return one(ctx)


@module.view("one", parent="menu", title="document")
def one(ctx: Ctx) -> View:
    row = document_of(ctx, wanted_number(ctx))
    if row is None:
        return gone(ctx)
    return View(text=details(ctx, row),
                buttons=[Button(ctx.t("resume"), "resume", row['id'])] + sending_buttons(ctx, row, "preview")
                + [Button(ctx.t("delete"), "delete", row['id'])],
                argument=str(row['id']))


def keep_conversation(ctx: Ctx, row: sqlite3.Row, conversation: int | None) -> None:
    ctx.db.execute("UPDATE " + table(ctx) + " SET conversation = ? WHERE id = ?;", (conversation or 0, row['id']))


@module.callback("resume")
def resume(ctx: Ctx) -> View:
    row = document_of(ctx, wanted_number(ctx))
    if row is None:
        return gone(ctx)
    use(ctx, row['id'])
    keep_conversation(ctx, row, ctx.ask("llm", "keep", row['name'], row['conversation']))
    ctx.close_screen()
    ctx.log("Document " + str(row['id']) + " resumed")
    asked = next_question(ctx, row)
    resumed = View(text=ctx.t("resumed", name=italic(row['name'])))
    if asked is None:
        return resumed
    ctx.reply(resumed)
    return asked


@module.callback("delete")
def open_delete(ctx: Ctx) -> View:
    return removal(ctx)


@module.view("delete", parent="one", title="delete")
def removal(ctx: Ctx) -> View:
    row = document_of(ctx, wanted_number(ctx))
    if row is None:
        return gone(ctx)
    return View(text=ctx.t("sure") + "\n\n" + details(ctx, row),
                buttons=[Button(ctx.t("core:yes_button"), "delete_confirmed", row['id'])], argument=str(row['id']))


@module.callback("delete_confirmed")
def confirm_delete(ctx: Ctx) -> View:
    row = document_of(ctx, wanted_number(ctx))
    if row is None:
        return gone(ctx)
    ctx.db.execute("DELETE FROM " + table(ctx) + " WHERE id = ? AND user_id = ?;", (row['id'], ctx.user.id))
    ctx.state.delete(preview_prefix + str(row['id']))
    ctx.close_screen()
    ctx.log("Document " + str(row['id']) + " deleted")
    return View(text=ctx.t("deleted"))


# ----- settings -----

def kept_days(ctx: Ctx) -> int:
    row = ctx.db.query_one("SELECT keep_days FROM " + table(ctx, "settings") + " WHERE user_id = ?;", (ctx.user.id,))
    return row['keep_days'] if row is not None else default_keep


def keeping_name(ctx: Ctx, days: int) -> str:
    return ctx.t("keep_days", days=days) if days else ctx.t("keep_always")


@module.settings()
def settings(ctx: Ctx) -> View:
    return View(text=ctx.t("settings_text") + "\n\n" + labelled(ctx.t("labels.keeping"),
                                                                keeping_name(ctx, kept_days(ctx))),
                buttons=[Button(keeping_name(ctx, days), "keep", days) for days in keep_choices], columns=2)


@module.callback("keep")
def set_keeping(ctx: Ctx) -> View:
    wanted = ctx.arguments[0] if ctx.arguments else ""
    if not wanted.isdigit() or int(wanted) not in keep_choices:
        return View(ctx.t("core:not_working_buttons"), heading=None)
    ctx.db.execute("INSERT INTO " + table(ctx, "settings") + " (user_id, keep_days) VALUES (?, ?) "
                   "ON CONFLICT(user_id) DO UPDATE SET keep_days = excluded.keep_days;", (ctx.user.id, int(wanted)))
    ctx.log("Documents kept for " + wanted + " days")
    return settings(ctx)


# ----- forgetting -----

@module.job(interval=forget_every, name="forget")
def forget_old(ctx: JobCtx) -> None:
    kept = {row['user_id']: row['keep_days']
            for row in ctx.db.query_all("SELECT user_id, keep_days FROM " + table(ctx, "settings") + ";")}
    moment = datetime.now()
    removed = 0
    for name, column, only in (("documents", "changed_at", ""), ("files", "created_at", " WHERE document_id IS NULL")):
        for row in ctx.db.query_all("SELECT id, user_id, " + column + " AS last FROM " + table(ctx, name) + only + ";"):
            days = kept.get(row['user_id'], default_keep)
            if days and row['last'] < (moment - timedelta(days=days)).isoformat(timespec="seconds"):
                removed += ctx.db.execute("DELETE FROM " + table(ctx, name) + " WHERE id = ?;", (row['id'],)).rowcount
    if removed:
        ctx.log("Forgot " + str(removed) + " old documents and files")
