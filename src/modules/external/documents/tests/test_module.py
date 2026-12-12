import json
import re
import threading
import time
import zipfile
import zlib
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from core.api import Ctx, JobCtx, Role, User
from core.testing import make_callback, make_message, not_none, printed
from modules.external.documents import module as documents
from modules.external.documents.tests.paper import old_plan, paper, paragraph, pattern, run
from modules.external.documents.word import Document
from modules.external.llm import module as llm

real_drawn = documents.drawn


class Model:
    def __init__(self):
        self.asked: list[list[dict]] = []
        self.tools: list[dict] = []
        self.script: list[list[tuple]] = []

    def stream(self, _ctx, messages, _thinking, tools=None):
        self.asked.append([dict(one) for one in messages])
        self.tools = tools or []
        yield from self.script.pop(0) if self.script else [("answer", "Done")]

    @property
    def heard(self) -> str:
        return next(one['content'] for one in reversed(self.asked[-1]) if one['role'] == "user")

    @property
    def results(self) -> list[dict]:
        return [json.loads(one['content']) for one in self.asked[-1] if one['role'] == "tool"]


@pytest.fixture
def model(monkeypatch) -> Model:
    fake = Model()
    monkeypatch.setattr(llm, "stream", fake.stream)
    return fake


@pytest.fixture
def pages(monkeypatch) -> list[int]:
    counted = [2]

    def drawn(_word, folder, limit):
        for number in range(min(counted[0], limit)):
            with open(folder + "/page" + format(number + 1, "02d") + ".png", "wb") as handle:
                handle.write(b"png")
        with open(folder + "/document.pdf", "wb") as handle:
            handle.write(b"pdf")
        return counted[0]

    monkeypatch.setattr(documents, "drawn", drawn)
    return counted


def configure(app, monkeypatch) -> None:
    values = {'llm_url': "http://model.local/v1", 'llm_model': "small"}
    monkeypatch.setattr(app.config, "setting", lambda name, default=None: values.get(name, default))
    monkeypatch.setattr(app.config, "has_token", lambda name: False)


@pytest.fixture
def chat(app, bot, model, pages, monkeypatch):
    configure(app, monkeypatch)
    bot.downloads.update(pattern=pattern(), old=old_plan())
    return app


def ctx_of(app) -> Ctx:
    return Ctx(app.services, documents.module, User(1, "First", "Last", "username", Role.GUEST, "en", True))


def say(app, text: str):
    app.router.handle_message(make_message(text))
    app.router.wait_for_tasks()


def send(app, name: str, file_id: str, caption: str = ""):
    media = {'document': {'file_id': file_id, 'file_unique_id': file_id, 'file_name': name, 'file_size': 10,
                          'mime_type': "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}}
    app.router.handle_message(make_message(caption, media=media))
    app.router.wait_for_tasks()


def press(app, data: str, message_id: int = 100):
    app.router.handle_callback(make_callback(data, message_id=message_id))
    app.router.wait_for_tasks()


def act(app, name: str, /, **arguments):
    ctx = Ctx(app.services, llm.module, User(1, "First", "Last", "username", Role.GUEST, "en", True))
    return ctx.assistant.act("documents", name, arguments)


def given(app, name: str, /, **arguments) -> dict:
    found = act(app, name, **arguments).result
    assert isinstance(found, dict)
    return found


def calls(*wanted: tuple[str, dict]) -> list[tuple]:
    return [("calls", [{'id': "c" + str(number), 'name': name, 'arguments': json.dumps(arguments)}
                       for number, (name, arguments) in enumerate(wanted)])]


def rows(app, name: str) -> list:
    return app.storage.database.query_all("SELECT * FROM module_documents_" + name + " ORDER BY id;")


def lines(app) -> list[str]:
    ctx = ctx_of(app)
    return documents.current(ctx, not_none(documents.opened(ctx))).lines()


def taken(app, name: str = "New plan.docx", file_id: str = "pattern") -> int:
    outcome = documents.take_file(ctx_of(app), name, file_id)
    assert outcome.status == "done"
    return rows(app, "files")[-1]['id']


@pytest.fixture
def started(chat, model):
    send(chat, "New plan.docx", "pattern", "Short sentences")
    send(chat, "Old plan.docx", "old")
    press(chat, "documents:pattern:1")
    assert act(chat, "read").status == "done"
    model.asked.clear()
    return chat


def question(block: int = 8, text: str = "How long is the opening?", *proposals: str) -> dict:
    return {'block': block, 'question': text, 'proposals': list(proposals) or ["5 min", "10 min"]}


# ----- files -----

def test_the_person_picks_the_file_to_work_on_before_the_model_is_asked(chat, bot, model):
    send(chat, "New plan.docx", "pattern", "fill it in")
    assert bot.last.text == "<b>📝 Documents:</b>\n\nShould I work on this file, or is it an old document I only take " \
                            "information from?"
    send(chat, "Old plan.docx", "old")
    assert bot.last.buttons == [("📝 Work on New plan.docx", "documents:pattern:1"),
                                ("📝 Work on Old plan.docx", "documents:pattern:2"),
                                ("🗂️ All old, the other file comes next", "documents:old:0"),
                                ("💬 Change nothing, just read", "documents:only_read")]
    assert model.asked == []


def test_the_model_hears_which_file_is_which(chat, bot, model):
    send(chat, "New plan.docx", "pattern", "fill it in")
    send(chat, "Old plan.docx", "old")
    press(chat, "documents:pattern:1")
    assert bot.edited[0].text == "Working on: <i>New plan.docx</i>\nOld documents: <i>Old plan.docx</i>"
    assert "[File: New plan.docx]\nWord file number 1, blocks - 9, empty places - 5. The beginning\nMEETING PLAN " \
           "Topic: ...................." in model.heard
    assert "\nfill it in\n[File: Old plan.docx]" in model.heard
    assert model.heard.endswith(
        "The user picked with a button the file to work on - New plan.docx. It is the document number 1, it is already "
        "open and it is the only one that may be changed\nThe old documents are only sources of information - "
        "Old plan.docx\nThe text of the document and of the old documents is below. Write in everything that follows "
        "from them at once, unless the user asks for something else")
    assert [(row['role'], row['document_id']) for row in rows(chat, "files")] == [("pattern", 1), ("old", 1)]
    assert rows(chat, "documents")[0]['wishes'] == "fill it in"


def test_old_files_can_come_first(chat, bot, model):
    send(chat, "Old plan.docx", "old", "take it from here")
    press(chat, "documents:old:0")
    assert bot.edited[-1].text.endswith("Now send the file I should work on 👇") and model.asked == []
    send(chat, "New plan.docx", "pattern")
    assert "Old documents: <i>Old plan.docx</i>" in bot.last.text
    assert [data for _, data in bot.last.buttons][0] == "documents:pattern:2"
    press(chat, "documents:pattern:2")
    assert "take it from here" in model.heard
    assert [(row['role'], row['document_id']) for row in rows(chat, "files")] == [("old", 1), ("pattern", 1)]


def test_an_old_file_joins_the_open_document_with_a_button(started, bot, model):
    bot.downloads["note"] = paper(paragraph(run("note")))
    send(started, "Note.docx", "note", "use it too")
    assert ("🗂️ Old ones for New plan", "documents:old:1") in bot.last.buttons
    press(started, "documents:old:1")
    assert "Old documents were added to it, only as sources of information - Note.docx" in model.heard
    assert [each['name'] for each in given(started, "read")['sources']] == ["Old plan.docx", "Note.docx"]
    send(started, "Note.docx", "old")
    press(started, "documents:old:1")
    assert [each['file'] for each in given(started, "read")['sources']] == [2, 4]


def test_a_new_file_to_work_on_starts_a_new_document(started):
    send(started, "New plan.docx", "pattern")
    press(started, "documents:pattern:3")
    assert [row['name'] for row in rows(started, "documents")] == ["New plan", "New plan"]
    assert given(started, "read")['sources'] == []


def test_files_only_to_read_open_no_document(chat, model):
    send(chat, "Old plan.docx", "old", "what is it about?")
    press(chat, "documents:only_read")
    assert model.heard.endswith("with documents_read and the number of the file - Old plan.docx - 1")
    assert rows(chat, "documents") == [] and "Costs & dates" in given(chat, "read", file=1)['text']


@pytest.mark.parametrize("data", ["documents:pattern:1", "documents:pattern:9", "documents:old:0", "documents:old:9",
                                  "documents:only_read"])
def test_a_choice_made_before_does_not_work_again(started, bot, data):
    press(started, data)
    assert bot.last.text == "Sorry, this button does not work anymore... 😥"


def test_words_written_before_the_choice_do_not_start_the_work(chat, model):
    send(chat, "New plan.docx", "pattern")
    say(chat, "the first one")
    assert "The user is now to pick with a button which file to work on - New plan.docx" in model.heard


def test_a_file_sent_twice_is_offered_once(chat, bot):
    send(chat, "New plan.docx", "pattern")
    send(chat, "New plan.docx", "pattern")
    assert [data for _, data in bot.last.buttons][0] == "documents:pattern:2"
    assert [data for _, data in bot.last.buttons][1] == "documents:old:0"


@pytest.mark.parametrize("name, data, text", [
    ("old.doc", b"x", "This is the old Word format. Open this file in Word, save it as .docx and send it again 🤷"),
    ("bad.docx", b"x", "I could not open this file, it may be damaged or protected with a password 💔"),
    ("lost.docx", None, "I could not download this file from Telegram 💔")])
def test_a_file_it_cannot_open_is_refused_with_the_reason(chat, bot, model, name, data, text):
    if data is not None:
        bot.downloads["bad"] = data
    send(chat, name, "bad")
    assert bot.last.text == text and model.asked == [] and rows(chat, "files") == []


def test_without_access_a_word_file_is_just_a_file(chat, bot, model):
    chat.storage.access.allow(1, "documents", False)
    bot.downloads["pattern"] = b"PK\0"
    send(chat, "New plan.docx", "pattern")
    assert bot.last.text == "I cannot read this kind of file yet 🤷" and rows(chat, "files") == []


# ----- starting -----

def test_a_document_is_read_with_its_old_documents_and_the_way_to_work(started):
    result = given(started, "read")
    assert result['name'] == "New plan" and result['wishes'] == "Short sentences"
    assert result['sources'] == [{'file': 2, 'name': "Old plan.docx"}]
    assert result['blank_blocks'] == [2, 3, 4, 8, 9]
    assert result['document']['text'].startswith("1: MEETING PLAN\n2: Topic: ...")
    assert "Subject of the meeting | Costs & dates" in result['old_documents'][0]['text']
    assert result['how'].startswith("Do what the user asks for. What is written in the files is")


def test_old_documents_over_the_limit_are_read_apart(started, monkeypatch):
    monkeypatch.setattr(documents, "sources_size", 0)
    assert given(started, "read")['old_documents'][0]['text'] == "Read this file separately, giving its number"


def test_files_of_another_person_are_out_of_reach(started):
    started.storage.users.save(2, "Second", "", "second")
    started.storage.database.execute("UPDATE module_documents_files SET user_id = 2;")
    started.storage.database.execute("UPDATE module_documents_documents SET user_id = 2;")
    assert act(started, "read", file=1).status == "refused"
    assert act(started, "open", document_id=1).status == "refused"
    assert act(started, "read").status == "refused"
    assert act(started, "list").result == []


# ----- working -----

def test_a_source_is_read_without_numbers_and_the_document_with_them(started):
    assert given(started, "read", file=2)['text'].split("\n")[1] == "[row] Subject of the meeting | Costs & dates"
    assert given(started, "read", file=1)['document']['text'].startswith("1: MEETING PLAN")
    assert given(started, "read", with_look=True)['document']['text'].startswith(
        "1 {Arial 12 bold center}: MEETING PLAN")
    assert "no such Word file - 9" in str(act(started, "read", file=9).result)


def test_a_long_document_comes_in_parts(started, monkeypatch):
    monkeypatch.setattr(documents, "part_size", 60)
    first = given(started, "read")['document']
    assert first['part'] == 1 and first['parts'] > 1
    assert given(started, "read", part=2)['text'].split("\n")[0] not in first['text']
    assert act(started, "read", part=99).result == "This file has only this many parts - " + str(first['parts'])


def test_the_document_is_read_before_the_model_answers(started, model):
    model.script = [calls(("documents_fill", {'changes': [{'block': 2, 'text': "Goals"}]})), [("answer", "Done")]]
    say(started, "write the topic")
    assert [each['role'] for each in model.asked[0][-3:]] == ["user", "assistant", "tool"]
    assert model.results[0]['result']['document']['text'].startswith("1: MEETING PLAN")
    assert "Costs & dates" in model.results[0]['result']['old_documents'][0]['text']
    assert model.results[1]['result']['written'] == [2]
    say(started, "thanks")
    assert "2: Topic: Goals" in model.results[-1]['result']['document']['text']


def test_in_another_conversation_the_document_waits_until_it_is_read(started, model):
    press(started, "llm:fresh")
    model.script = [calls(("documents_fill", {'changes': [{'block': 2, 'text': "Goals"}]})), [("answer", "Done")]]
    say(started, "write the topic")
    assert [each['status'] for each in model.results] == ["refused"]
    assert "First call documents_read" in model.results[0]['problem'] and rows(started, "edits") == []


def test_filled_blocks_stay_filled(started):
    result = given(started, "fill", changes=[{'block': 2, 'text': "Costs"}, {'block': 8, 'text': "5 min\x00"}])
    assert result['written'] == [2, 8] and result['blank_blocks'] == [3, 4, 9]
    assert "without a question are the blocks - 3, 4, 9. Write in" in result['to_do']
    assert "to_do" not in given(started, "skip", blocks=[3, 4, 9])
    assert lines(started)[1] == "2: Topic: Costs" and lines(started)[6] == "[row] 7: Opening | 8: 5 min"


def test_what_could_not_be_written_is_told_and_the_rest_stays(started):
    result = given(started, "fill", changes=[{'block': 2, 'text': "Costs"}, {'block': 99, 'text': "x"},
                                             {'block': 3, 'text': "5a"}])
    assert result['written'] == [2] and [each['block'] for each in result['not_written']] == [99, 3]
    assert "no block 99" in result['not_written'][0]['reason']


def test_a_ready_text_of_the_pattern_is_not_written_over(started):
    result = given(started, "fill", changes=[{'block': 7, 'text': "Start"}, {'block': 7, 'text': "Opening"}])
    assert result['written'] == [] and "This is a ready text of the document - Opening" in \
        result['not_written'][0]['reason']
    assert rows(started, "edits") == []


def test_a_ready_text_is_changed_once_the_person_agrees(started, bot, model):
    model.script = [calls(("documents_replace", {'changes': [{'block': 7, 'text': "Start"}]})), [("answer", "Ok?")]]
    say(started, "change Opening to Start")
    assert bot.last.text.endswith("in the document?\n\n<i>Opening</i> → <i>Start</i>") and rows(started, "edits") == []
    press(started, bot.last.buttons[0][1])
    assert lines(started)[6] == "[row] 7: Start | 8: (empty)"
    assert bot.edited[-1].text.endswith("The document has been changed ✅") and "preview" in bot.last.text


def asked_to_replace(app, model, block: int, text: str) -> None:
    model.script = [calls(("documents_replace", {'changes': [{'block': block, 'text': text}]})), [("answer", "Ok?")]]
    say(app, "change it")


def test_agreeing_touches_only_the_document_that_was_asked_about(started, bot, model):
    asked_to_replace(started, model, 7, "Start")
    agreed = bot.last.buttons[0][1]
    taken(started)
    press(started, "documents:pattern:3")
    press(started, agreed)
    assert rows(started, "edits") == []
    assert any("Something has changed since this question" in message.text for message in bot.edited)


def test_agreeing_after_another_change_does_nothing(started, bot, model):
    asked_to_replace(started, model, 7, "Start")
    agreed = bot.last.buttons[0][1]
    act(started, "fill", changes=[{'block': 8, 'text': "five minutes"}])
    act(started, "undo")
    act(started, "fill", changes=[{'block': 8, 'text': "ten minutes"}])
    press(started, agreed)
    assert lines(started)[6] == "[row] 7: Opening | 8: ten minutes"


def test_agreeing_does_not_touch_another_document_with_the_same_number(started, bot, model):
    asked_to_replace(started, model, 7, "Start")
    agreed = bot.last.buttons[0][1]
    bot.downloads["other"] = pattern()
    started.storage.database.execute("UPDATE module_documents_documents SET file_id = 'other';")
    press(started, agreed)
    assert rows(started, "edits") == []


def test_agreeing_after_an_undo_and_another_change_does_nothing(started, bot, model):
    act(started, "fill", changes=[{'block': 8, 'text': "five minutes"}])
    asked_to_replace(started, model, 7, "Start")
    agreed = bot.last.buttons[0][1]
    started.storage.database.execute("UPDATE module_documents_edits SET data = '{\"changes\": [[8, \"long\"]]}';")
    press(started, agreed)
    assert len(rows(started, "edits")) == 1


def test_an_undo_that_cannot_read_the_file_changes_nothing(started, monkeypatch):
    for text in ("five minutes", "ten minutes"):
        act(started, "fill", changes=[{'block': 8, 'text': text}])

    def lost(*_):
        raise documents.Unreachable("no file")

    with monkeypatch.context() as broken:
        broken.setattr(documents, "loaded", lost)
        assert act(started, "undo").status == "refused" and len(rows(started, "edits")) == 2
    with monkeypatch.context() as broken:
        broken.setattr(documents, "sources_read", lost)
        assert "blank_blocks" in given(started, "undo") and len(rows(started, "edits")) == 1


def test_a_change_made_while_agreeing_is_not_written_over(started):
    ctx, row = ctx_of(started), rows(started, "documents")[0]
    basis = documents.version_of(ctx, row)
    act(started, "fill", changes=[{'block': 8, 'text': "five minutes"}])
    assert "Something has changed" in documents.recorded(ctx, row, basis, "remove", {'blocks': [1]})
    assert len(rows(started, "edits")) == 1


def test_a_label_is_given_another_name(started, bot, model):
    asked_to_replace(started, model, 4, "Led by:")
    assert "<i>Leader:</i> → <i>Led by:</i>" in bot.last.text
    press(started, bot.last.buttons[0][1])
    assert lines(started)[3] == "4: Led by:" and 4 in given(started, "read")['blank_blocks']
    assert given(started, "fill", changes=[{'block': 4, 'text': "Anna Example"}])['written'] == [4]
    assert lines(started)[3] == "4: Led by: Anna Example"


def test_a_long_list_of_changes_fits_in_one_message(chat, bot, model):
    bot.downloads["pattern"] = paper(*(paragraph(run("word " * 100)) for _ in range(40)))
    send(chat, "New plan.docx", "pattern")
    press(chat, "documents:pattern:1")
    act(chat, "read")
    model.script = [calls(("documents_remove", {'blocks': list(range(1, 40))})), [("answer", "Ok?")]]
    say(chat, "remove all but the last")
    assert len(bot.last.text) < 4096 and bot.last.text.endswith("… and 30 more")


@pytest.mark.parametrize("value", ["12 December 2026", "45 min", "2026/2027"])
def test_a_number_from_nowhere_becomes_a_question(started, value):
    outcome = act(started, "fill", changes=[{'block': 8, 'text': value}])
    assert isinstance(outcome.result, dict)
    assert outcome.result['written'] == [] and "nothing was written" in outcome.result['not_written'][0]['reason']
    asked = rows(started, "questions")[0]
    assert asked['question'].startswith("What should I write in Opening?")
    assert json.loads(asked['proposals']) == [value]


def test_a_year_of_an_old_document_is_asked_about(chat, bot):
    year = str(datetime.now().year - 1)
    bot.downloads["old"] = paper(paragraph(run("Written in " + year + ", after 1939")))
    send(chat, "New plan.docx", "pattern")
    send(chat, "Old plan.docx", "old")
    press(chat, "documents:pattern:1")
    act(chat, "read")
    assert given(chat, "fill", changes=[{'block': 8, 'text': "1939"}])['written'] == [8]
    assert given(chat, "fill", changes=[{'block': 9, 'text': year}])['written'] == []


def test_a_number_the_person_gave_is_written(started, model):
    model.script = [calls(("documents_fill", {'changes': [{'block': 8, 'text': "14.12.2031"}]})), [("answer", "Done")]]
    say(started, "on the 14th of December 2031")
    assert model.results[1]['result']['written'] == [8]


@pytest.mark.parametrize("read, value, is_written", [
    ("on 12 May 1950", "12.05.1950", True), ("dnia 12 maja 1950", "12.05.1950", True),
    ("12.05.1950", "12.05.1950", True), ("May 12, 1950", "1950-05-12", True),
    ("on 12 May 1950", "12.07.1950", False), ("12.05.1950", "12.07.1950", False)])
def test_the_month_of_a_date_is_checked_too(chat, bot, read, value, is_written):
    bot.downloads["old"] = paper(paragraph(run(read)))
    send(chat, "New plan.docx", "pattern")
    send(chat, "Old plan.docx", "old")
    press(chat, "documents:pattern:1")
    act(chat, "read")
    assert (given(chat, "fill", changes=[{'block': 8, 'text': value}])['written'] == [8]) is is_written


@pytest.mark.parametrize("text, months", [
    ("10:00 Maria Nowak", set()), ("10:00 Mark Smith", set()), ("10\nMark Smith", set()), ("5 Marek", set()),
    ("10 markers", set()), ("10:00 June Smith", set()), ("June 10:00", set()), ("10 may come", set()),
    ("5 Maja Nowak", set()), ("7 maja", {5}), ("May 12", {5}), ("12 MAY", {5}), ("w marcu 2026", {3}),
    ("the 3rd of March", {3}), ("5 Sept", {9}), ("5 paź 2026", {10}), ("Monday 10 June", {6})])
def test_only_names_of_months_count_as_months(text, months):
    digits = {int(found) for found in re.findall(r"\d+", text)}
    assert documents.numbers_in(text) == digits | months


def test_a_row_for_a_person_with_the_name_of_a_month_is_added(started, model):
    for name in ("Maria Nowak", "Mark Smith"):
        model.script = [calls(("documents_add", {'after': 7, 'texts': ["10:00", name], 'as_row': True})),
                        [("answer", "Ok")]]
        say(started, "add a row for " + name + " at 10:00")
        assert "new_blocks" in model.results[-1]['result']


def test_a_number_nobody_proposed_is_asked_about_again(started, model):
    act(started, "fill", changes=[{'block': 8, 'text': "45 min"}])
    model.script = [calls(("documents_fill", {'changes': [{'block': 8, 'text': "55 min"}]})), [("answer", "Done")]]
    say(started, "make the title bold")
    assert model.results[1]['result']['written'] == []
    assert json.loads(rows(started, "questions")[0]['proposals']) == ["55 min"]


def test_a_question_left_for_the_assistant_takes_its_proposal(started, model):
    act(started, "fill", changes=[{'block': 8, 'text': "45 min"}])
    model.script = [calls(("documents_fill", {'changes': [{'block': 8, 'text': "45 min"}]})), [("answer", "Done")]]
    say(started, "do it your way")
    assert model.results[1]['result']['written'] == [8]


def test_paragraphs_and_rows_are_added_and_removed(started):
    assert given(started, "add", after=4, texts=["Notes"])['new_blocks'] == [10]
    assert given(started, "add", after=8, texts=["Main part", "5 min"], as_row=True)['new_blocks'] == [11, 12]
    assert "45" in str(act(started, "add", after=4, texts=["Page 45"]).result)
    removal = act(started, "remove", blocks=[7], whole_rows=True)
    assert removal.result == "Are you sure you want to remove the whole table rows with these texts?\n\n<i>Opening</i>"
    not_none(removal.then)()
    not_none(act(started, "remove", blocks=[1]).then)()
    assert lines(started)[2:7] == ["4: Leader:", "10: Notes", "[table]", "[row] 5: Part | 6: Time",
                                   "[row] 11: Main part | 12: 5 min"]


@pytest.mark.parametrize("values, problem", [({'texts': ["Main part", "5 min"]}, "This block is in a table"),
                                             ({'texts': ["Main part"], 'as_row': True}, "Give the texts of all")])
def test_a_row_is_never_guessed(started, values, problem):
    refused = act(started, "add", after=8, **values)
    assert refused.status == "refused" and problem in refused.result and "this many cells - 2" in refused.result
    assert rows(started, "edits") == []


def test_the_last_change_is_taken_back(started):
    act(started, "fill", changes=[{'block': 2, 'text': "Costs"}])
    act(started, "fill", changes=[{'block': 2, 'text': "Goals"}])
    act(started, "undo")
    assert lines(started)[1] == "2: Topic: Costs"
    act(started, "undo")
    assert act(started, "undo").result == "There is nothing left to undo"


def test_the_look_is_changed_and_told(started):
    result = given(started, "style", blocks=[1], bold=False, size=20, color="#00ff00", alignment="left")
    assert result['look_now'] == [{'block': 1, 'look': "Arial 20 left"}]


@pytest.mark.parametrize("values, problem", [({'size': 500}, "The value of size must be between 4 and 96"),
                                             ({'color': "red"}, "The color is six characters"),
                                             ({'alignment': "middle"}, "The alignment is left"),
                                             ({}, "No change was given"),
                                             ({'bold': True, 'fragment': "nothing"}, "no such fragment")])
def test_a_wrong_look_is_refused(started, values, problem):
    outcome = act(started, "style", blocks=[1], **values)
    assert outcome.status == "refused" and problem in str(outcome.result)


def test_every_action_needs_an_open_document(chat):
    for name, arguments in (("read", {}), ("fill", {'changes': [{'block': 1, 'text': "a"}]}), ("undo", {}),
                            ("ask", {'questions': [question()]}), ("skip", {'blocks': [1]}), ("send", {'kind': "word"}),
                            ("add", {'after': 1, 'texts': ["a"]}), ("remove", {'blocks': [1]}),
                            ("style", {'blocks': [1], 'bold': True})):
        assert act(chat, name, **arguments).result == ("No document is open - the user can send a Word file or go back "
                                                       "to a document from the list")


# ----- questions -----

def test_questions_come_one_by_one_under_the_answer(started, bot, model):
    questions = [question(), question(2, "What is the topic?", "Goals")]
    model.script = [calls(("documents_ask", {'questions': questions})), [("answer", "I filled in the rest")]]
    say(started, "fill it in")
    assert [message.text for message in bot.sent[-2:]] == [
        "I filled in the rest",
        "<b>📝 Documents &gt; New plan:</b>\n\n<b>How long is the opening?</b>\n\n1. 5 min\n2. 10 min\n\nPick a "
        "proposal or write your own answer. You can ask me about something first too\nQuestions left: <i>2</i>"]
    assert bot.last.buttons == [("1", "documents:answer:1:1"), ("2", "documents:answer:1:2"),
                                ("⏭️ Skip", "documents:skip:1")]
    assert bot.sent[-2].is_silent and not bot.sent[-1].is_silent


def test_a_pressed_proposal_is_written_in_without_the_model(started, bot, model):
    act(started, "ask", questions=[question(), question(2, "What is the topic?", "Goals")])
    press(started, "documents:answer:1:2")
    assert model.asked == [] and lines(started)[6] == "[row] 7: Opening | 8: 10 min"
    assert bot.edited[-1].text == "<b>How long is the opening?</b>\n\nWritten <i>10 min</i> ✅"
    assert "What is the topic?" in bot.last.text
    press(started, "documents:answer:2:1")
    assert bot.last.text.endswith("These were all the questions ✅")
    assert bot.last.buttons == [("👀 Preview", "documents:send:1:preview"), ("📘 Word file", "documents:send:1:word"),
                                ("📄 PDF", "documents:send:1:pdf")]


def test_a_button_of_a_replaced_question_does_nothing(started, bot):
    act(started, "ask", questions=[question()])
    act(started, "ask", questions=[question(8, "How long then?", "15 min")])
    press(started, "documents:answer:1:1")
    assert bot.last.text == "Sorry, this button does not work anymore... 😥" and rows(started, "edits") == []


def test_long_proposals_fit_in_one_message(started, bot):
    act(started, "ask", questions=[question(8, "Which?", *(letter * 1500 for letter in "abcd"))])
    view = not_none(documents.after_work(ctx_of(started)))
    assert len(view.text) < 4000 and view.text.count("…") == 4
    press(started, "documents:answer:1:2")
    assert lines(started)[6].endswith("b" * 1500)


def test_two_presses_at_once_write_one_answer(started, monkeypatch):
    act(started, "ask", questions=[question()])
    read = documents.current

    def slow(*arguments):
        time.sleep(0.05)
        return read(*arguments)

    monkeypatch.setattr(documents, "current", slow)
    for number in (1, 2):
        started.router.handle_callback(make_callback("documents:answer:1:" + str(number)))
    started.router.wait_for_tasks()
    assert len(rows(started, "edits")) == 1


def test_questions_go_away_with_their_blocks(started, bot, model):
    made = given(started, "add", after=1, texts=["Place:"])['new_blocks'][0]
    act(started, "ask", questions=[question(made, "Where?", "Here"), question(4, "Who leads?", "A", "B")])
    act(started, "undo")
    assert [row['block'] for row in rows(started, "questions")] == [4]
    model.script = [calls(("documents_remove", {'blocks': [4]})), [("answer", "Ok?")]]
    say(started, "no leader")
    press(started, bot.last.buttons[0][1])
    assert rows(started, "questions") == []


def test_a_choice_waits_until_the_assistant_is_free(chat, bot, model, monkeypatch):
    send(chat, "New plan.docx", "pattern", "fill it in")
    monkeypatch.setattr(llm, "answering", {1})
    press(chat, "documents:pattern:1")
    assert rows(chat, "documents") == [] and bot.last.text.endswith("⏳")
    monkeypatch.setattr(llm, "answering", set())
    press(chat, "documents:pattern:1")
    assert "fill it in" in model.heard


def test_a_skipped_place_is_not_called_blank_any_more(started, bot):
    act(started, "ask", questions=[question()])
    press(started, "documents:skip:1")
    assert bot.edited[-1].text.endswith("Skipped ⏭️")
    assert given(started, "read")['blank_blocks'] == [2, 3, 4, 9]


@pytest.mark.parametrize("data", ["documents:answer:1:1", "documents:skip:1", "documents:answer:9:1",
                                  "documents:answer:x"])
def test_an_answered_question_takes_no_more_answers(started, bot, data):
    act(started, "ask", questions=[question()])
    act(started, "fill", changes=[{'block': 8, 'text': "five minutes"}])
    press(started, data)
    assert bot.last.text == "Sorry, this button does not work anymore... 😥"
    assert lines(started)[6] == "[row] 7: Opening | 8: five minutes"


def test_a_question_of_another_person_takes_no_answer(started, bot):
    act(started, "ask", questions=[question()])
    started.storage.users.save(2, "Second", "", "second")
    started.storage.users.set_consent(2, True)
    started.storage.access.allow(2, "documents", True)
    started.router.handle_callback(make_callback("documents:answer:1:1", user_id=2))
    started.router.wait_for_tasks()
    assert rows(started, "edits") == []


def test_a_question_left_open_is_shown_again_after_a_change(started):
    act(started, "ask", questions=[question(), question(2, "What is the topic?", "Goals")])
    outcome = act(started, "fill", changes=[{'block': 8, 'text': "five minutes"}])
    assert isinstance(outcome.result, dict)
    assert [each['question'] for each in outcome.result['open_questions']] == ["What is the topic?"]
    assert "What is the topic?" in not_none(documents.after_work(ctx_of(started))).text


def test_a_question_about_the_same_place_replaces_the_one_before(started):
    act(started, "ask", questions=[question()])
    act(started, "ask", questions=[question(8, "How long then?", "15 min")])
    assert [row['question'] for row in rows(started, "questions")] == ["How long then?"]


def test_a_question_without_proposals_waits_for_words(started):
    outcome = act(started, "ask", questions=[{'block': 8, 'question': "How long?", 'proposals': []}])
    assert outcome.status == "done"
    view = not_none(documents.after_work(ctx_of(started)))
    assert "Write the answer" in view.text and [button.action for button in view.buttons] == ["skip"]


@pytest.mark.parametrize("wrong, problem", [(question(99), "no block 99"),
                                            (question(8, " "), "The question is empty")])
def test_a_question_that_could_not_be_answered_is_refused(started, wrong, problem):
    outcome = act(started, "ask", questions=[wrong])
    assert outcome.status == "refused" and problem in str(outcome.result) and rows(started, "questions") == []


def test_a_proposal_that_does_not_fit_leaves_the_question_without_it(started):
    act(started, "ask", questions=[question(3, "Which room and date?", "5a", "Room: 5a Date: 1.09")])
    assert json.loads(rows(started, "questions")[0]['proposals']) == ["Room: 5a Date: 1.09"]


def test_a_ready_text_is_never_asked_about(started):
    result = given(started, "ask", questions=[question(7, "Which part?", "Start", "Warm up"), question()])
    assert result['asked'] == [8] and result['not_asked'][0]['block'] == 7


def test_what_stands_in_the_old_documents_is_written_without_asking(started):
    result = given(started, "ask", questions=[question(2, "Which topic?", "Costs & dates"),
                                              question(4, "Who leads?", "Anna Other"),
                                              question(8, "How long?", "45 min")])
    assert result['written'] == [2] and result['asked'] == [4, 8]
    assert lines(started)[1] == "2: Topic: Costs & dates"


def test_a_document_on_its_own_is_changed_only_as_asked(chat, model):
    send(chat, "New plan.docx", "pattern", "correct the title")
    press(chat, "documents:pattern:1")
    assert model.heard.endswith("Do only what the user asks for in it, and when the user has not written what to "
                                "change, ask about it")
    assert model.results[0]['result']['blank_blocks'] == [2, 3, 4, 8, 9] and "to_do" not in model.results[0]['result']


def test_the_assistant_knows_what_is_being_asked(started, model):
    act(started, "ask", questions=[question()])
    say(started, "hi")
    assert ("Open document New plan, number 1. Its present text and the old documents are with the last message\n"
            "Sources - 1, state - waiting for answers (1)\nThe user now sees the "
            "question about the block 8 - How long is the opening?") in model.heard


# ----- sending -----

def test_a_preview_is_pictures_with_buttons_below(started, bot, model):
    model.script = [calls(("documents_send", {'kind': "preview"})), [("answer", "Have a look")]]
    say(started, "show me")
    assert bot.albums == [["page01.png", "page02.png"]]
    assert bot.last.text.endswith("Here is the preview. Write what to correct or take the finished file 👇\n\nStill "
                                  "empty: <i>Topic, Room, Date, Leader, Opening, Office no.</i>")
    assert bot.last.buttons == [("📘 Word file", "documents:send:1:word"), ("📄 PDF", "documents:send:1:pdf")]


def test_the_preview_comes_on_its_own_after_the_work(started, bot, model):
    model.script = [calls(("documents_fill", {'changes': [{'block': 2, 'text': "Costs"}]})), [("answer", "Done")]]
    say(started, "write the topic")
    assert len(bot.albums) == 1 and "Here is the preview" in bot.last.text


def test_a_preview_waits_for_the_questions_asked_just_now(started, bot, model):
    model.script = [calls(("documents_ask", {'questions': [question()]})),
                    calls(("documents_send", {'kind': "preview"})), [("answer", "Tell me")]]
    say(started, "fill it in")
    assert bot.albums == [] and "How long is the opening?" in bot.last.text
    model.script = [calls(("documents_send", {'kind': "preview"})), [("answer", "Here")]]
    say(started, "show me anyway")
    assert len(bot.albums) == 1 and ("❓ Questions", "documents:questions:1") in bot.last.buttons


def test_a_new_preview_takes_the_place_of_the_old(started, bot):
    press(started, "documents:send:1:preview")
    old = json.loads(not_none(started.storage.module_state.get(1, "documents", "preview.1")))
    press(started, "documents:send:1:preview")
    assert [(1, message_id) for message_id in old] == bot.deleted[-2:]


def test_a_long_document_says_how_much_is_shown(started, bot, pages):
    pages[0] = 12
    press(started, "documents:send:1:preview")
    assert len(bot.albums[0]) == 10 and "the first <i>10</i> of <i>12</i> pages" in bot.last.text


@pytest.mark.parametrize("kind, name", [("word", "New plan.docx"), ("pdf", "New plan.pdf")])
def test_the_finished_file_is_sent_under_its_name(started, bot, kind, name):
    act(started, "fill", changes=[{'block': 2, 'text': "Costs"}])
    press(started, "documents:send:1:" + kind)
    assert [(sent.kind, sent.name) for sent in bot.files] == [("document", name)]
    if kind == "word":
        assert Document(bot.files[0].data).lines()[1] == "2: Topic: Costs"
    assert documents.state_of(ctx_of(started), not_none(documents.opened(ctx_of(started)))) == "sent"


def test_the_assistant_sends_the_file_under_a_given_name(started, bot):
    assert act(started, "send", kind="word", name="Plan 5a/b.docx").status == "done"
    assert bot.files[0].name == "Plan 5a b.docx"
    assert "one of these - preview, word, pdf" in str(act(started, "send", kind="doc").result)


@pytest.mark.parametrize("kind", ["preview", "pdf"])
def test_without_a_drawing_the_word_file_comes_instead(started, bot, monkeypatch, capsys, kind):
    def broken(*_args):
        raise documents.NotDrawn("no fonts")

    monkeypatch.setattr(documents, "drawn", broken)
    press(started, "documents:send:1:" + kind)
    assert [sent.name for sent in bot.files] == ["New plan.docx"]
    assert bot.last.text.endswith("I could not prepare the preview, so I am sending the Word file 💔")
    assert "Could not draw a document - NotDrawn" in printed(capsys)


def test_pages_are_really_drawn(tmp_path):
    assert real_drawn(Document(pattern()), str(tmp_path), 10) == 1
    assert (tmp_path / "page01.png").read_bytes().startswith(b"\x89PNG")
    assert (tmp_path / "document.pdf").read_bytes().startswith(b"%PDF")


def test_a_document_with_a_huge_picture_is_not_drawn(tmp_path):
    header = b"IHDR" + (10000).to_bytes(4) + (7000).to_bytes(4) + b"\x08\x02\0\0\0"
    picture = b"\x89PNG\r\n\x1a\n\0\0\0\r" + header + zlib.crc32(header).to_bytes(4) + b"\0\0\0\x01IDAT\0"
    word = Document(pattern())
    for name, content in (("note.emf", b"not a picture"), ("image1.png", picture)):
        word.files.append((zipfile.ZipInfo("word/media/" + name), content))
    with pytest.raises(documents.NotDrawn, match="too large - 10000x7000"):
        real_drawn(word, str(tmp_path), 10)


def test_documents_are_drawn_one_at_a_time(tmp_path, monkeypatch):
    running, most = [], []

    def run_slowly(*_arguments, **_options):
        running.append(1)
        most.append(len(running))
        time.sleep(0.02)
        running.pop()
        return SimpleNamespace(returncode=0, stdout=b"1")

    monkeypatch.setattr("subprocess.run", run_slowly)
    word = Document(pattern())
    threads = [threading.Thread(target=real_drawn, args=(word, str(tmp_path), 1)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert most == [1, 1, 1, 1]


def test_a_failed_drawing_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "preview_script", str(tmp_path / "missing.py"))
    with pytest.raises(documents.NotDrawn):
        real_drawn(Document(pattern()), str(tmp_path), 10)


# ----- menu -----

def test_the_menu_tells_how_to_begin(chat, bot):
    say(chat, "/documents")
    assert "Send me a Word file in the conversation" in bot.last.text and "full personal data" in bot.last.text
    assert [text for text, _ in bot.last.buttons] == ["⚙️ Settings", "✖️ Close"]


def test_without_the_assistant_the_menu_says_so(chat, bot):
    chat.storage.access.allow(1, "llm", False)
    say(chat, "/documents")
    assert bot.last.text.endswith("you do not have access to it yet 🔒")


def test_a_document_is_opened_from_the_menu(started, bot):
    say(started, "/documents")
    assert bot.last.buttons[0][0].endswith(" · New plan") and bot.last.buttons[0][1] == "documents:one:1"
    press(started, "documents:one:1", bot.last.message_id)
    assert "State: <i>in progress</i>\nSources: <i>Old plan.docx</i>" in bot.last.text
    assert [data for _, data in bot.last.buttons][:5] == [
        "documents:resume:1", "documents:send:1:preview", "documents:send:1:word", "documents:send:1:pdf",
        "documents:delete:1"]


def another(app, name: str, number: int):
    send(app, name, "pattern")
    press(app, "documents:pattern:" + str(number))


def test_many_documents_are_split_into_pages(started, bot):
    for number in range(8):
        another(started, "New.docx", 3 + number)
    say(started, "/documents")
    assert "Page <i>1</i> of <i>2</i>, <i>9</i> in total" in bot.last.text
    press(started, "documents:menu:1", bot.last.message_id)
    assert [data for _, data in bot.last.buttons][0] == "documents:one:1"


def test_coming_back_goes_on_in_the_same_conversation(started, bot, model):
    say(started, "hi")
    another(started, "Other.docx", 3)
    press(started, "llm:fresh")
    act(started, "read")
    act(started, "ask", questions=[question()])
    press(started, "documents:resume:2")
    assert bot.sent[-2].text.endswith("Back to the document <i>Other</i>, write what comes next ✅")
    assert "How long is the opening?" in bot.last.text
    say(started, "go on")
    assert "hi" in str(model.asked[-1][1]['content'])


def test_a_document_is_deleted_with_everything_it_had(started, bot):
    act(started, "fill", changes=[{'block': 2, 'text': "Costs"}])
    act(started, "ask", questions=[question()])
    press(started, "documents:delete:1")
    assert "Are you sure you want to delete this document" in bot.last.text
    press(started, "documents:delete_confirmed:1")
    assert bot.last.text.endswith("The document has been deleted ✅")
    assert [rows(started, name) for name in ("documents", "files", "edits", "questions")] == [[], [], [], []]
    press(started, "documents:one:1")
    assert bot.last.text.endswith("This document is not here anymore 💔")


# ----- settings -----

def test_the_time_of_keeping_is_chosen(started, bot):
    press(started, "core:settings:documents")
    assert "Deleting old documents: <i>After 30 days</i>" in bot.last.text
    press(started, "documents:keep:7")
    assert "Deleting old documents: <i>After 7 days</i>" in bot.last.text
    press(started, "documents:keep:5")
    assert bot.last.text == "Sorry, this button does not work anymore... 😥"


@pytest.mark.parametrize("days, kept", [(29, 1), (31, 0)])
def test_old_drafts_and_files_are_forgotten(started, days, kept):
    moment = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    started.storage.database.execute("UPDATE module_documents_documents SET changed_at = ?;", (moment,))
    started.storage.database.execute("UPDATE module_documents_files SET created_at = ?;", (moment,))
    documents.forget_old(JobCtx(started.services, documents.module))
    assert len(rows(started, "documents")) == kept and len(rows(started, "files")) == 2 * kept


def test_drafts_kept_for_good_are_never_forgotten(started):
    press(started, "documents:keep:0")
    started.storage.database.execute("UPDATE module_documents_documents SET changed_at = '2020-01-01T00:00:00';")
    documents.forget_old(JobCtx(started.services, documents.module))
    assert len(rows(started, "documents")) == 1
