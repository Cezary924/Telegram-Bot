import pytest

from core.context import Ctx, User
from core.module import Module, Outcome
from core.roles import Role
from core.testing import FakeBot, not_none, printed
from core.ui.keyboard import Button
from core.ui.view import View


def person(role: Role = Role.GUEST) -> User:
    return User(1, "First", "Last", "username", role, "en", True)


@pytest.fixture
def saved() -> list[tuple[int, str]]:
    return []


@pytest.fixture
def notes(saved):
    module = Module(name="notes", is_guarded=True)

    @module.action("add", parameters={'text': str, 'count': int}, is_confirmed=True)
    def add(ctx, text: str, count: int) -> Outcome:
        if not text.strip():
            return Outcome.refused("empty")
        return Outcome.ask("add " + text + "?", lambda: saved.append((ctx.user.id, text * count)) or "added")

    @module.action("rename", parameters={'text': str, 'count': int}, optional=["count"])
    def rename(_ctx, text: str, count: int | None) -> Outcome:
        return Outcome.done("{}:{}".format(text, count))

    @module.action("count")
    def how_many(ctx) -> Outcome:
        return Outcome.done({'user': ctx.user.id, 'count': len(saved)})

    @module.action("touch")
    def touch(_ctx) -> Outcome:
        return Outcome.ask("touch?", lambda: "touched")

    @module.action("swap", is_confirmed=True)
    def swap(_ctx) -> Outcome:
        return Outcome.ask("swap?", lambda: saved.append((0, "swapped")) or "swapped", basis=str(len(saved)))

    @module.action("purge", role=Role.ADMIN, is_confirmed=True)
    def purge(_ctx) -> Outcome:
        return Outcome.ask("purge?", lambda: "purged")

    @module.action("broken")
    def broken(_ctx) -> Outcome:
        raise RuntimeError("bug")

    @module.action("mark", parameters={'places': [{'line': int, 'words': [str]}]})
    def mark(_ctx, places: list[dict]) -> Outcome:
        return Outcome.done(places)

    @module.file(".txt")
    def read(ctx, name: str, file_id: str) -> Outcome:
        if file_id == "broken":
            raise RuntimeError("bug")
        return Outcome.done(name + " for " + str(ctx.user.id))

    @module.context()
    def summary(_ctx) -> str:
        return "\n".join("line &lt;" + str(number) + "&gt;" for number in range(8)) + "\n\n"

    return module


@pytest.fixture
def assistant(services, user, notes):
    services.catalog.load_core()
    services.registry.add(notes)
    services.registry.add(Module(name="talker", is_assistant=True))
    services.storage.access.allow(user, "notes", True)
    return Ctx(services, not_none(services.registry.get("talker")), person()).assistant


def test_only_a_module_that_declared_it_reaches_the_assistant(services):
    ctx = Ctx(services, Module(name="module1"), person())
    with pytest.raises(PermissionError):
        _ = ctx.assistant


def test_the_actions_are_those_of_modules_the_user_may_use(assistant, services, user):
    assert [action.tool for _, action in assistant.actions()] == ["notes_add", "notes_rename", "notes_count",
                                                                  "notes_touch", "notes_swap", "notes_broken",
                                                                  "notes_mark"]
    services.storage.access.allow(user, "notes", False)
    assert assistant.actions() == []
    assert [module.name for module in assistant.modules()] == ["talker"]


def test_an_admin_gets_the_actions_for_admins(assistant, services, user):
    services.storage.users.set_role(user, Role.ADMIN)
    admin = Ctx(services, not_none(services.registry.get("talker")), person(Role.ADMIN)).assistant
    assert "notes_purge" in [action.tool for _, action in admin.actions()]


def test_a_confirmed_action_only_asks_at_first(assistant, saved):
    outcome = assistant.act("notes", "add", {'text': "milk", 'count': 2})
    assert (outcome.status, outcome.result) == ("asking", "add milk?")
    assert saved == []


def test_a_confirmed_action_runs_once_confirmed(assistant, saved):
    assert assistant.act("notes", "add", {'text': "milk", 'count': "2"}, is_confirmed=True) == Outcome.done("added")
    assert saved == [(1, "milkmilk")]


def test_an_action_that_needs_no_confirmation_runs_at_once(assistant):
    assert assistant.act("notes", "touch", {}) == Outcome.done("touched")


def test_a_question_whose_basis_has_changed_is_not_carried_out(assistant, saved):
    asked = assistant.act("notes", "swap", {})
    assert asked.status == "asking" and asked.basis == "0"
    saved.append((1, "other"))
    refused = assistant.act("notes", "swap", {}, is_confirmed=True, basis=asked.basis)
    assert refused.status == "refused" and "Something has changed since this question" in refused.result
    assert assistant.act("notes", "swap", {}, is_confirmed=True, basis="1").status == "done"
    assert saved == [(1, "other"), (0, "swapped")]


def test_a_read_only_action_runs_as_the_user(assistant):
    assert assistant.act("notes", "count", {'user': 2}) == Outcome.done({'user': 1, 'count': 0})


def test_the_module_validates_the_values(assistant, saved):
    assert assistant.act("notes", "add", {'text': " ", 'count': 1}, is_confirmed=True) == Outcome.refused("empty")
    assert saved == []


@pytest.mark.parametrize("arguments", [{'text': "milk"}, {'text': "milk", 'count': "two"},
                                       {'text': "milk", 'count': 1.5}, {'text': "milk", 'count': True},
                                       {'text': ["milk"], 'count': 1}])
def test_arguments_that_do_not_fit_are_refused(assistant, saved, arguments):
    outcome = assistant.act("notes", "add", arguments, is_confirmed=True)
    assert outcome == Outcome.refused("These arguments do not fit, the action takes text (string), count (integer)")
    assert saved == []


@pytest.mark.parametrize("module_name, action_name", [("notes", "missing"), ("missing", "add"), ("notes", "purge")])
def test_an_action_out_of_reach_is_refused(assistant, module_name, action_name):
    assert assistant.act(module_name, action_name, {}, is_confirmed=True) == \
        Outcome.refused("The Bot has no such action for you")


def test_access_taken_away_stops_a_confirmed_action(assistant, services, user, saved):
    services.storage.access.allow(user, "notes", False)
    assert assistant.act("notes", "add", {'text': "milk", 'count': 1}, is_confirmed=True).status == "refused"
    assert saved == []


def test_a_failing_action_is_refused_and_logged(assistant, capsys):
    assert assistant.act("notes", "broken", {}) == Outcome.refused("Error. Please, try again later.")
    assert "Action failed in 'notes' - RuntimeError: user 1." in printed(capsys)


def test_the_context_is_plain_and_short(assistant, monkeypatch):
    assert assistant.context("notes") == "\n".join("line <" + str(number) + ">" for number in range(5))
    monkeypatch.setattr("core.assistant.context_size", 10)
    assert assistant.context("notes") == "line <0>\nl"


def test_the_context_needs_access(assistant, services, user):
    services.storage.access.allow(user, "notes", False)
    assert assistant.context("notes") == ""
    assert assistant.context("talker") == "" and assistant.context("missing") == ""


def failing(_ctx):
    raise ZeroDivisionError("division by zero")


def test_a_failing_context_is_left_out(assistant, notes, capsys):
    notes.summary = failing
    assert assistant.context("notes") == ""
    assert "Context failed in 'notes' - ZeroDivisionError: user 1." in printed(capsys)


def test_an_optional_argument_left_out_comes_as_none(assistant):
    assert assistant.act("notes", "rename", {'text': "a"}) == Outcome.done("a:None")
    assert assistant.act("notes", "rename", {'text': "a", 'count': None}) == Outcome.done("a:None")
    assert assistant.act("notes", "rename", {'text': "a", 'count': "2"}) == Outcome.done("a:2")


def test_a_required_argument_is_still_required_beside_optional_ones(assistant):
    assert assistant.act("notes", "rename", {'count': 2}) == Outcome.refused(
        "These arguments do not fit, the action takes text (string), count (integer, optional)")


def test_the_things_in_a_list_are_checked_too(assistant):
    places = [{'line': "3", 'words': ["a"], 'more': "x"}, {'line': 4, 'words': []}]
    assert assistant.act("notes", "mark", {'places': places}).result == [{'line': 3, 'words': ["a"]},
                                                                         {'line': 4, 'words': []}]
    assert assistant.act("notes", "mark", {'places': []}) == Outcome.done([])


@pytest.mark.parametrize("places", ["a", {'line': 1}, ["a"], [{'line': 1}], [{'line': "a", 'words': []}],
                                    [{'line': 1, 'words': "a"}], [{'line': 1, 'words': [["a"]]}]])
def test_a_list_that_does_not_fit_is_refused(assistant, places):
    assert assistant.act("notes", "mark", {'places': places}) == Outcome.refused(
        "These arguments do not fit, the action takes places ([{line: integer, words: [string, ...]}, ...])")


def test_a_file_goes_to_the_module_that_reads_it(assistant, services, user, notes):
    assert assistant.reader("A.TXT") is notes and assistant.reader("a.doc") is None and assistant.reader("") is None
    assert assistant.read("A.TXT", "file1") == Outcome.done("A.TXT for 1")
    services.storage.access.allow(user, "notes", False)
    assert assistant.reader("a.txt") is None
    assert assistant.read("a.txt", "file1") == Outcome.refused("The Bot has no such action for you")


def test_a_file_that_breaks_its_reader_is_refused_and_logged(assistant, capsys):
    assert assistant.read("a.txt", "broken") == Outcome.refused("Error. Please, try again later.")
    assert "Reading a file failed in 'notes' - RuntimeError: user 1." in printed(capsys)


def test_a_view_is_shown_as_the_module_it_belongs_to(assistant, services):
    services.bot = FakeBot()
    assert assistant.show("notes", View("text1", buttons=[Button("button1", "action1")]))
    assert services.bot.last.buttons == [("button1", "notes:action1")] and services.bot.last.text.endswith("text1")


def test_a_view_can_be_built_when_it_is_shown(assistant, services, capsys):
    services.bot = FakeBot()
    assert assistant.show("notes", lambda ctx: View("for " + str(ctx.user.id)))
    assert services.bot.last.text.endswith("for 1")
    assert not assistant.show("notes", lambda ctx: None) and not assistant.show("notes", failing)
    assert len(services.bot.sent) == 1
    assert "Showing a view failed in 'notes' - ZeroDivisionError: user 1." in printed(capsys)


def test_an_action_is_due_when_its_module_says_so(assistant, services, user, notes, capsys):
    for name, when in (("ready", lambda ctx: ctx.user.id == 1), ("late", lambda ctx: None), ("faulty", failing)):
        notes.action(name, when=when)(lambda ctx: Outcome.done(""))
    due = {action.name: assistant.is_due(notes, action) for action in notes.actions[-4:]}
    assert due == {'mark': False, 'ready': True, 'late': False, 'faulty': False}
    assert "Action failed in 'notes' - ZeroDivisionError: user 1." in printed(capsys)
    services.storage.access.allow(user, "notes", False)
    assert not assistant.is_due(notes, notes.actions[-3])
