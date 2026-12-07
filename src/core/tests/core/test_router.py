import sys
import threading
from types import SimpleNamespace

import pytest
import telebot
from telebot.apihelper import ApiTelegramException

from core.api import Button, Module, Role, View
from core import middleware
from core.config import Config
from core.registry import Registry
from core.router import Router
from core.testing import FakeBot, make_callback, make_message, not_none, printed

module1 = Module(name="module1")


@module1.command("command1")
def command1(_ctx) -> str:
    return "text1"


@module1.command("command2", role=Role.ADMIN)
def command2(_ctx) -> str:
    return "text2"


@module1.view("view1")
def view1(ctx) -> View:
    return View("screen1", buttons=[Button(ctx.t("core:yes_button"), "action1")])


@module1.view("view2", parent="view1")
def view2(_ctx) -> View:
    return View("screen2")


@module1.command("menu")
def menu(ctx) -> View:
    return view1(ctx)


@module1.callback("action1")
def action1(ctx) -> View:
    return view2(ctx)


@module1.state("view1")
def state1(ctx) -> str:
    return "state1 got " + ctx.text


@module1.view("asking", parent="view1")
def asking(_ctx) -> View:
    return View("question")


@module1.callback("ask")
def ask(ctx) -> View:
    return asking(ctx)


@module1.state("asking")
def answering(ctx) -> View:
    return ctx.retry("wrong") if ctx.text == "no" else view1(ctx)


@module1.match(lambda text: text.startswith("http"), priority=10)
def matcher1(_ctx) -> str:
    return "matcher1"


@module1.match(lambda text: False, media=("photo",))
def photos(ctx) -> str:
    return "photos got a " + ctx.kind + " with " + ctx.text


photo = {'file_id': "photo1", 'file_unique_id': "p1", 'width': 90, 'height': 60}
voice = {'file_id': "voice1", 'file_unique_id': "v1", 'duration': 3}

slow_started = threading.Event()
slow_may_finish = threading.Event()
slow_thread_names: list[str] = []


@module1.command("slow", is_background=True)
def slow(_ctx) -> str:
    slow_thread_names.append(threading.current_thread().name)
    slow_started.set()
    slow_may_finish.wait(2)
    return "slow done"


@module1.command("quick")
def quick(_ctx) -> str:
    slow_thread_names.append(threading.current_thread().name)
    return "quick done"


@module1.command("boom")
def boom(_ctx) -> str:
    raise RuntimeError("boom")


@pytest.fixture
def bot(services):
    services.bot = FakeBot()
    return services.bot


@pytest.fixture
def router(services, bot):
    services.catalog.load_core()
    services.catalog.add("module1", "en", {'name': "Module one"})
    services.registry = Registry()
    services.registry.add(module1)
    return Router(services)


@pytest.fixture
def settled(services):
    services.storage.users.save(1, "First", "Last", "username")
    services.storage.users.set_consent(1, True)
    services.storage.settings.set_language(1, "en")
    return 1


def core_text(services, key, language="en") -> str:
    return services.catalog.text("core", key, language)


def accepted(services, language="en") -> str:
    return (core_text(services, "consent.accepted.text", language) + "\n"
            + core_text(services, "consent.accepted.ready", language))


def declined(services, language="en") -> str:
    return (core_text(services, "consent.declined.text", language) + "\n"
            + core_text(services, "consent.declined.goodbye", language))


def denied(services, language="en") -> str:
    return (core_text(services, "permission_denied.text", language) + "\n\n"
            + core_text(services, "permission_denied.hint", language))


def agreement(services, language="en") -> str:
    return middleware.consent_view(services, language).text


def test_unknown_command(router, bot, services, settled):
    router.handle_message(make_message("/nope"))
    assert bot.last.text == core_text(services, "unknown_command")


def test_known_command_runs(router, bot, settled):
    router.handle_message(make_message("/command1"))
    assert bot.last.text == "text1"


def test_command_with_a_bot_mention_runs(router, bot, settled):
    router.handle_message(make_message("/command1@SomeBot"))
    assert bot.last.text == "text1"


def test_command_above_the_user_role_is_refused(router, bot, services, settled):
    router.handle_message(make_message("/command2"))
    assert bot.last.text == denied(services)


def test_command_runs_for_an_admin(router, bot, services, settled):
    services.storage.users.set_role(settled, Role.ADMIN)
    router.handle_message(make_message("/command2"))
    assert bot.last.text == "text2"


def test_a_new_user_is_asked_for_consent(router, bot, services):
    router.handle_message(make_message("/command1"))
    assert bot.last.text == agreement(services)
    assert [data for _, data in bot.last.buttons] == [
        "core:consent_language:pl", "core:consent_accept", "core:consent_decline"]


def test_a_new_user_is_registered(router, services):
    router.handle_message(make_message("/command1"))
    assert services.storage.users.exists(1)


def test_consent_is_asked_in_the_telegram_language(router, bot, services):
    router.handle_message(make_message("/command1", language_code="pl"))
    assert bot.last.text == agreement(services, "pl")


def test_accepting_consent_unlocks_the_bot(router, bot, services):
    router.handle_message(make_message("/command1"))
    router.handle_callback(make_callback("core:consent_accept"))
    assert services.storage.users.has_consent(1)
    assert bot.last.text == accepted(services)
    bot.clear()
    router.handle_message(make_message("/command1"))
    assert bot.last.text == "text1"


def test_declining_consent_keeps_the_bot_locked(router, bot, services):
    router.handle_message(make_message("/command1"))
    router.handle_callback(make_callback("core:consent_decline"))
    assert not services.storage.users.has_consent(1)
    assert bot.last.text == declined(services)


def test_switching_the_consent_language_edits_the_message(router, bot, services):
    router.handle_message(make_message("/command1"))
    router.handle_callback(make_callback("core:consent_language:pl", message_id=500))
    assert bot.edited[0].message_id == 500
    assert bot.edited[0].text == agreement(services, "pl")


def test_switching_the_consent_language_is_remembered(router, bot, services):
    router.handle_message(make_message("/command1"))
    router.handle_callback(make_callback("core:consent_language:pl", message_id=bot.last.message_id))
    assert services.storage.settings.get_language(1) == "pl"
    router.handle_callback(make_callback("core:consent_accept"))
    assert bot.last.text == accepted(services, "pl")


def test_consent_in_the_telegram_language_is_remembered(router, bot, services):
    router.handle_message(make_message("/command1", language_code="pl"))
    router.handle_callback(make_callback("core:consent_accept", language_code="pl"))
    assert services.storage.settings.get_language(1) == "pl"
    assert bot.last.text == accepted(services, "pl")


def test_a_banned_user_is_stopped(router, bot, services, settled):
    services.storage.users.set_role(settled, Role.BANNED)
    router.handle_message(make_message("/command1"))
    assert bot.last.text == core_text(services, "banned_info")


def test_opening_a_screen_pushes_it_on_the_stack(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    top = not_none(services.storage.navigation.current(1))
    assert top['module'] == "module1" and top['view'] == "view1"
    assert not_none(services.storage.navigation.current(1))['message_id'] == bot.last.message_id
    assert bot.last.buttons[-1] == (core_text(services, "close_button"), "core:close")


def test_going_deeper_rewrites_the_same_message(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    screen = bot.last.message_id
    router.handle_callback(make_callback("module1:action1", message_id=screen))
    assert bot.deleted == []
    assert len(bot.sent) == 1 and [one.message_id for one in bot.edited] == [screen]
    assert not_none(services.storage.navigation.current(1))['message_id'] == screen
    assert services.storage.navigation.current(1) is not None
    assert not_none(services.storage.navigation.current(1))['view'] == "view2"


def test_going_back_restores_the_parent(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("module1:action1", message_id=bot.last.message_id))
    router.handle_callback(make_callback("core:back", message_id=bot.last.message_id))
    assert bot.last.text == "<b>Module one:</b>\n\nscreen1"
    assert services.storage.navigation.current(1) is not None
    assert not_none(services.storage.navigation.current(1))['view'] == "view1"
    assert not_none(services.storage.navigation.current(1))['message_id'] == bot.last.message_id


def test_a_button_on_an_unreachable_message_is_refused(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("module1:action1", is_reachable=False))
    assert bot.last.text == core_text(services, "not_working_buttons")
    assert services.storage.navigation.current(1) is not None


def test_going_back_from_the_root_closes_the_menu(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("core:back", message_id=bot.last.message_id))
    assert bot.last.text == core_text(services, "menu_closed")
    assert services.storage.navigation.current(1) is None


def test_going_back_from_an_old_message_is_refused(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("core:back", message_id=999))
    assert bot.last.text == core_text(services, "not_working_buttons")
    assert services.storage.navigation.current(1) is not None


def test_a_command_without_a_screen_closes_the_open_one(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    screen = bot.last.message_id
    router.handle_message(make_message("/command1"))
    assert bot.deleted == [(1, screen)]
    assert services.storage.navigation.current(1) is None
    assert bot.last.text == "text1"


def test_a_command_with_a_screen_starts_a_new_message(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    screen = bot.last.message_id
    router.handle_message(make_message("/menu"))
    assert bot.deleted == [(1, screen)]
    assert bot.edited == [] and len(bot.sent) == 2
    assert not_none(services.storage.navigation.current(1))['message_id'] == bot.last.message_id


def test_an_answer_moves_the_screen_below_what_the_user_wrote(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("module1:ask", message_id=bot.last.message_id))
    screen = bot.last.message_id
    router.handle_message(make_message("value1"))
    assert bot.deleted == [(1, screen)]
    assert bot.last.text == "<b>Module one:</b>\n\nscreen1" and bot.last.message_id != screen
    assert not_none(services.storage.navigation.current(1))['message_id'] == bot.last.message_id


def test_an_answer_that_is_not_understood_asks_again(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("module1:ask", message_id=bot.last.message_id))
    router.handle_message(make_message("no"))
    assert bot.last.text == "<b>Module one:</b>\n\nwrong\n\nquestion"
    assert not_none(services.storage.navigation.current(1))['view'] == "asking"
    assert bot.last.buttons[-1] == (core_text(services, "close_button"), "core:close")


def test_state_handler_takes_the_message_on_its_screen(router, bot, settled):
    router.handle_message(make_message("/menu"))
    router.handle_message(make_message("value1"))
    assert bot.last.text == "state1 got value1"


def test_matcher_runs_when_no_screen_claims_the_message(router, bot, settled):
    router.handle_message(make_message("https://example.com"))
    assert bot.last.text == "matcher1"


def test_a_screen_state_wins_over_a_matcher(router, bot, settled):
    router.handle_message(make_message("/menu"))
    router.handle_message(make_message("https://example.com"))
    assert bot.last.text == "state1 got https://example.com"


def test_unmatched_message_falls_back(router, bot, services, settled):
    router.handle_message(make_message("value1"))
    assert bot.last.text == core_text(services, "unknown_message")


def test_a_matcher_takes_the_kinds_of_media_it_names_whatever_the_caption(router, bot, settled):
    router.handle_message(make_message("caption1", media={'photo': [photo]}))
    assert bot.last.text == "photos got a photo with caption1"


def test_media_nobody_takes_falls_back(router, bot, services, settled):
    router.handle_message(make_message("https://example.com", media={'voice': voice}))
    assert bot.last.text == core_text(services, "unknown_message")


def test_a_caption_is_never_a_command(router, bot, services, settled):
    router.handle_message(make_message("/menu", media={'voice': voice}))
    assert bot.last.text == core_text(services, "unknown_message")


def test_media_skips_the_screen_waiting_for_text(router, bot, settled):
    router.handle_message(make_message("/menu"))
    router.handle_message(make_message("caption1", media={'photo': [photo]}))
    assert bot.last.text == "photos got a photo with caption1"


def test_an_unknown_callback_is_refused(router, bot, services, settled):
    router.handle_callback(make_callback("module1:action9"))
    assert bot.last.text == core_text(services, "not_working_buttons")


def test_a_callback_of_an_unknown_module_is_refused(router, bot, services, settled):
    router.handle_callback(make_callback("module9:action1"))
    assert bot.last.text == core_text(services, "not_working_buttons")


def test_malformed_callback_data_is_refused(router, bot, services, settled):
    router.handle_callback(make_callback("module1"))
    assert bot.last.text == core_text(services, "not_working_buttons")


def test_every_callback_is_answered(router, bot, settled):
    router.handle_callback(make_callback("module1:action1"))
    assert bot.answered == [("1", None)]


def test_a_background_handler_does_not_block_the_router(router, bot, settled):
    slow_started.clear()
    slow_may_finish.clear()
    router.handle_message(make_message("/slow"))
    assert slow_started.wait(1)
    assert bot.sent == []
    slow_may_finish.set()
    for _ in range(200):
        if bot.sent:
            break
        threading.Event().wait(0.01)
    assert bot.last.text == "slow done"


def test_a_background_handler_runs_off_the_calling_thread(router, bot, settled):
    slow_thread_names.clear()
    slow_started.clear()
    slow_may_finish.set()
    router.handle_message(make_message("/slow"))
    assert slow_started.wait(1)
    assert slow_thread_names[0] == "task-module1"
    assert slow_thread_names[0] != threading.current_thread().name


def test_a_normal_handler_runs_on_the_calling_thread(router, bot, settled):
    slow_thread_names.clear()
    router.handle_message(make_message("/quick"))
    assert slow_thread_names == [threading.current_thread().name]
    assert bot.last.text == "quick done"


def test_a_failing_handler_does_not_kill_the_bot(router, bot, services, settled, capsys):
    router.handle_message(make_message("/boom"))
    assert bot.last.text == core_text(services, "error")
    assert "Handler failed in 'module1' - RuntimeError: user 1." in printed(capsys)
    router.handle_message(make_message("/command1"))
    assert bot.last.text == "text1"


def test_a_banned_user_gets_nothing_but_the_ban_notice(router, bot, services, settled):
    services.storage.users.set_role(settled, Role.BANNED)
    for incoming in ["/command1", "/nope", "value1", "https://example.com"]:
        bot.clear()
        router.handle_message(make_message(incoming))
        assert bot.last.text == core_text(services, "banned_info")


def test_a_banned_user_cannot_press_buttons(router, bot, services, settled):
    services.storage.users.set_role(settled, Role.BANNED)
    for data in ["module1:action1", "core:back", "core:consent_accept"]:
        bot.clear()
        router.handle_callback(make_callback(data))
        assert bot.last.text == core_text(services, "banned_info")


def test_a_user_without_consent_is_asked_before_anything_else(router, bot, services):
    for incoming in ["/nope", "value1", "https://example.com"]:
        bot.clear()
        router.handle_message(make_message(incoming))
        assert bot.last.text == agreement(services)


def test_a_user_without_consent_can_still_answer_the_consent(router, bot, services):
    router.handle_message(make_message("/command1"))
    bot.clear()
    router.handle_callback(make_callback("core:consent_accept"))
    assert bot.last.text == accepted(services)


@module1.view("view3")
def view3(ctx) -> View:
    return View("screen3 for " + str(ctx.arguments), argument="42")


@module1.view("view4", parent="view3")
def view4(_ctx) -> View:
    return View("screen4")


@module1.callback("deeper")
def deeper(ctx) -> View:
    return view4(ctx)


@module1.command("parametrised")
def parametrised(ctx) -> View:
    return view3(ctx)


@module1.match(lambda text: text == "boom-matcher")
def broken_matcher(_ctx) -> str:
    return "never"


def test_a_screen_is_reopened_with_what_it_remembered(router, bot, services, settled):
    router.handle_message(make_message("/parametrised"))
    assert not_none(services.storage.navigation.current(1))['argument'] == "42"
    router.handle_callback(make_callback("module1:deeper", message_id=bot.last.message_id))
    assert bot.last.text == "<b>Module one:</b>\n\nscreen4"
    router.handle_callback(make_callback("core:back", message_id=bot.last.message_id))
    assert bot.last.text == "<b>Module one:</b>\n\nscreen3 for ('42',)"


def test_a_message_without_a_sender_is_ignored(router, bot, settled):
    message = make_message("value1")
    message.from_user = None
    router.handle_message(message)
    assert bot.sent == []


def test_a_screen_without_a_state_handler_falls_through_to_matchers(router, bot, settled):
    router.handle_message(make_message("/parametrised"))
    router.handle_message(make_message("https://example.com"))
    assert bot.last.text == "matcher1"


def test_a_failing_matcher_is_skipped(router, bot, services, settled, capsys):
    def explode(_text):
        raise RuntimeError("boom")

    services.registry.get("module1").matchers.insert(
        0, type(services.registry.get("module1").matchers[0])(
            explode, broken_matcher, Role.GUEST, 99, 0, False))
    router.handle_message(make_message("value1"))
    assert "Matcher failed in 'module1' - RuntimeError: user 1." in printed(capsys)
    assert bot.last.text == core_text(services, "unknown_message")
    services.registry.get("module1").matchers.pop(0)


def test_an_unknown_core_action_is_refused(router, bot, services, settled):
    router.handle_callback(make_callback("core:nonsense"))
    assert bot.last.text == core_text(services, "not_working_buttons")


def test_going_back_from_a_module_that_is_gone_closes_the_screen(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    services.storage.navigation.set_current(1, "module9", "gone", None, bot.last.message_id)
    router.handle_callback(make_callback("core:back", message_id=bot.last.message_id))
    assert bot.last.text == core_text(services, "not_working_buttons")
    assert services.storage.navigation.current(1) is None


def test_going_back_to_a_view_that_is_gone_closes_the_screen(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    services.storage.navigation.set_current(1, "module1", "orphan", None, bot.last.message_id)
    router.handle_callback(make_callback("core:back", message_id=bot.last.message_id))
    assert bot.last.text == core_text(services, "menu_closed")
    assert services.storage.navigation.current(1) is None


def test_a_handler_returning_something_odd_sends_nothing(router, bot, settled):
    user = router.load_user(not_none(make_message("value1").from_user))
    router.present(user, "module1", 42)
    router.present(user, "module1", None)
    assert bot.sent == []


def test_an_undeletable_screen_does_not_break_navigation(router, bot, services, settled, monkeypatch):
    router.handle_message(make_message("/menu"))

    def refuse(*_args, **_kwargs):
        raise ApiTelegramException("deleteMessage", "",
                                   {'error_code': 400, 'description': "message can't be deleted"})

    monkeypatch.setattr(bot, "delete_message", refuse)
    router.handle_callback(make_callback("module1:action1", message_id=bot.last.message_id))
    assert services.storage.navigation.current(1) is not None
    assert bot.last.text == "<b>Module one:</b>\n\nscreen2"


@module1.view("picture", parent="view1")
def picture(_ctx) -> View:
    return View("numbers", photo=b"png")


@module1.callback("draw")
def draw(ctx) -> View:
    return picture(ctx)


@module1.command("snapshot")
def snapshot(_ctx) -> View:
    return View("result", photo=b"png", buttons=[Button("Save", "action1")])


def test_a_screen_can_be_a_photo_in_place_of_the_last_one(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    menu_id = bot.last.message_id
    router.handle_callback(make_callback("module1:draw", message_id=menu_id))
    assert bot.last.photo == b"png" and bot.last.text == "<b>Module one:</b>\n\nnumbers"
    assert "core:back" in [data for _, data in bot.last.buttons]
    assert bot.deleted == [(1, menu_id)]
    assert not_none(services.storage.navigation.current(1))['message_id'] == bot.last.message_id


def test_going_back_from_a_photo_writes_the_screen_anew(router, bot, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("module1:draw", message_id=bot.last.message_id))
    picture_id = bot.last.message_id
    router.handle_callback(make_callback("core:back", message_id=picture_id))
    assert bot.last.photo is None and bot.last.text == "<b>Module one:</b>\n\nscreen1"
    assert bot.last.message_id != picture_id and (1, picture_id) in bot.deleted


def test_a_photo_answer_carries_its_text_and_buttons(router, bot, settled):
    router.handle_message(make_message("/snapshot"))
    assert bot.last.photo == b"png" and bot.last.text == "<b>Module one:</b>\n\nresult"
    assert bot.last.buttons == [("Save", "module1:action1")]


def test_the_registered_handlers_route_an_update(router, services, settled):
    real_bot = telebot.TeleBot("0:aaa", validate_token=False)
    router.register(real_bot)
    real_bot.message_handlers[0]['function'](make_message("/command1"))
    assert services.bot.last.text == "text1"


def test_register_hooks_the_router_into_telebot(services, bot):
    real_bot = telebot.TeleBot("0:aaa", validate_token=False)
    router = Router(services)
    router.register(real_bot)
    assert len(real_bot.message_handlers) == 1
    assert len(real_bot.callback_query_handlers) == 1
    assert {"text", "photo", "voice", "location"} <= set(real_bot.message_handlers[0]['filters']['content_types'])


def test_a_command_starts_a_fresh_navigation(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("module1:action1", message_id=bot.last.message_id))
    assert services.storage.navigation.current(1) is not None
    router.handle_message(make_message("/menu"))
    assert services.storage.navigation.current(1) is not None
    assert not_none(services.storage.navigation.current(1))['view'] == "view1"


def test_a_repeated_command_does_not_stack_the_same_screen(router, bot, services, settled):
    for _ in range(3):
        router.handle_message(make_message("/menu"))
    assert services.storage.navigation.current(1) is not None
    router.handle_callback(make_callback("core:back", message_id=bot.last.message_id))
    assert bot.last.text == core_text(services, "menu_closed")


def test_a_command_button_also_starts_fresh(router, bot, services, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("module1:action1", message_id=bot.last.message_id))
    router.handle_callback(make_callback("core:command:menu", message_id=bot.last.message_id))
    assert services.storage.navigation.current(1) is not None


def with_admin(services) -> None:
    services.storage.users.save(2, "Admin", "Person", "admin")
    services.storage.users.set_role(2, Role.ADMIN)


def told_admin(bot) -> list:
    return [message for message in bot.sent if message.chat_id == 2]


def test_a_new_user_is_announced_after_accepting_consent(router, bot, services, settled):
    with_admin(services)
    bot.clear()
    router.handle_message(make_message("/start", user_id=3))
    assert told_admin(bot) == []
    router.handle_callback(make_callback("core:consent_accept", user_id=3))
    assert len(told_admin(bot)) == 1
    assert "ID: <i>3</i>" in told_admin(bot)[0].text


def test_a_user_who_does_not_accept_is_not_announced(router, bot, services, settled):
    with_admin(services)
    bot.clear()
    router.handle_message(make_message("/start", user_id=3))
    router.handle_callback(make_callback("core:consent_language:pl", user_id=3, message_id=bot.last.message_id))
    router.handle_callback(make_callback("core:consent_decline", user_id=3))
    router.handle_message(make_message("/start", user_id=3))
    assert told_admin(bot) == []


def test_accepting_again_is_not_announced_again(router, bot, services, settled):
    with_admin(services)
    router.handle_message(make_message("/start", user_id=3))
    router.handle_callback(make_callback("core:consent_accept", user_id=3))
    bot.clear()
    router.handle_callback(make_callback("core:consent_accept", user_id=3))
    router.handle_message(make_message("value1", user_id=3))
    assert told_admin(bot) == []


def test_an_admin_who_turned_alerts_off_is_left_alone(router, bot, services, settled):
    with_admin(services)
    services.storage.settings.set_admin_alerts(2, False)
    bot.clear()
    router.handle_message(make_message("/start", user_id=3))
    router.handle_callback(make_callback("core:consent_accept", user_id=3))
    assert told_admin(bot) == []


def test_the_announcement_speaks_the_admin_language(router, bot, services, settled):
    with_admin(services)
    services.storage.settings.set_language(2, "pl")
    bot.clear()
    router.handle_message(make_message("/start", user_id=3))
    router.handle_callback(make_callback("core:consent_accept", user_id=3))
    assert told_admin(bot)[0].text.startswith("Bot poznał nowego użytkownika")


def test_a_matcher_sees_the_text_not_the_message(router, bot, services, settled):
    seen = []
    module1.matchers.insert(0, type(module1.matchers[0])(
        lambda text: seen.append(text) or False, matcher1, Role.GUEST, 99, 0, False))
    router.handle_message(make_message("value1"))
    module1.matchers.pop(0)
    assert seen == ["value1"]


def test_a_personal_matcher_sees_the_person_and_their_data(router, bot, services, settled):
    seen = []

    def mine(ctx) -> bool:
        seen.append((ctx.user.id, ctx.text, ctx.state.get("word")))
        return ctx.text == ctx.state.get("word")

    module1.matchers.insert(0, type(module1.matchers[0])(
        mine, matcher1, Role.GUEST, 99, 0, False, (), True))
    services.storage.module_state.set(1, "module1", "word", "hello")
    router.handle_message(make_message("value1"))
    assert bot.last.text == core_text(services, "unknown_message")
    router.handle_message(make_message("hello"))
    module1.matchers.pop(0)
    assert seen == [(1, "value1", "hello"), (1, "hello", "hello")]
    assert bot.last.text == "matcher1"


@pytest.fixture
def named(tmp_path, services, bot):
    """A Router whose configuration names someone as the Bot owner."""

    def build(username: str, user_id: str = "") -> Router:
        (tmp_path / "config.yaml").write_text(
            "bot_name: Bot\ntelegram_username: " + username + "\ntelegram_id: " + user_id + "\n", encoding='utf8')
        services.config = Config()
        services.catalog.load_core()
        services.registry = Registry()
        services.registry.add(module1)
        return Router(services)

    return build


def test_the_person_named_in_the_config_becomes_the_first_admin(named, services):
    named("username").handle_message(make_message("/command1", user_id=7))
    assert services.storage.users.get_role(7) == Role.ADMIN


def test_a_leading_at_sign_and_letter_case_are_ignored(named, services):
    named('"@USERNAME"').handle_message(make_message("/command1", user_id=7))
    assert services.storage.users.get_role(7) == Role.ADMIN


def test_somebody_else_is_not_promoted(named, services):
    named("someone").handle_message(make_message("/command1", user_id=7))
    assert services.storage.users.get_role(7) == Role.GUEST


def test_the_id_in_the_config_matters_more_than_the_name(named, services):
    router = named("username", "8")
    router.handle_message(make_message("/command1", user_id=7))
    assert services.storage.users.get_role(7) == Role.GUEST
    router.handle_message(make_message("/command1", user_id=8))
    assert services.storage.users.get_role(8) == Role.ADMIN


def test_an_id_left_as_in_the_example_is_ignored(named, services):
    named("username", "XYZ").handle_message(make_message("/command1", user_id=7))
    assert services.storage.users.get_role(7) == Role.ADMIN


def test_a_mistyped_id_does_not_fall_back_to_the_name(named, services, capsys):
    named("username", "12a4").handle_message(make_message("/command1", user_id=7))
    assert services.storage.users.get_role(7) == Role.GUEST
    assert "telegram_id in config.yaml is not a number" in printed(capsys)


def test_nobody_is_promoted_when_an_admin_is_already_there(named, services):
    services.storage.users.save(9, "First", "Last", "admin1")
    services.storage.users.set_role(9, Role.ADMIN)
    named("username").handle_message(make_message("/command1", user_id=7))
    assert services.storage.users.get_role(7) == Role.GUEST


def test_an_admin_stored_with_the_old_number_is_promoted_again(named, services):
    services.storage.users.save(7, "First", "Last", "username")
    services.storage.database.execute("UPDATE users SET role = 2 WHERE id = 7;")
    assert services.storage.users.get_role(7) == Role.GUEST
    named("username").handle_message(make_message("/command1", user_id=7))
    assert services.storage.users.get_role(7) == Role.ADMIN


def test_nothing_happens_without_a_username_in_the_config(named, services):
    named("  ").handle_message(make_message("/command1", user_id=7))
    assert services.storage.users.get_by_role(Role.ADMIN) == []


def test_the_promotion_happens_only_once(named, services):
    router = named("username")
    router.handle_message(make_message("/command1", user_id=7))
    services.storage.users.set_role(7, Role.GUEST)
    router.handle_message(make_message("/command1", user_id=7))
    assert services.storage.users.get_role(7) == Role.GUEST


def refusing_bot(services, description: str):
    def refuse(*_arguments, **_values):
        raise ApiTelegramException("answerCallbackQuery", description,
                                   {'error_code': 400, 'description': description})

    services.bot.answer_callback_query = refuse
    return services.bot


def test_a_button_press_that_can_no_longer_be_answered_is_still_handled(router, services, settled):
    refusing_bot(services, "query is too old")
    router.handle_callback(make_callback("module1:action1"))
    assert "screen2" in services.bot.last.text


def test_the_failure_to_answer_is_logged(router, services, settled, capsys):
    refusing_bot(services, "query is too old")
    router.handle_callback(make_callback("module1:action1"))
    assert "Could not answer a button press" in printed(capsys)


def test_a_broken_handler_never_reaches_the_polling_thread(router, capsys):
    def explode(_update) -> None:
        raise RuntimeError("boom")

    router.guarded(explode)(make_message("/command1"))
    assert "Handling an update failed - RuntimeError." in printed(capsys)


def test_a_working_handler_passes_through_the_guard(router):
    seen = []
    router.guarded(seen.append)("update1")
    assert seen == ["update1"]


def test_a_deep_screen_offers_back_home_and_a_way_out(router, bot, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("module1:action1", message_id=bot.last.message_id))
    assert [data for _, data in bot.last.buttons] == ["core:back", "core:home", "core:close"]


def test_home_walks_all_the_way_up(router, services, bot, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("module1:action1", message_id=bot.last.message_id))
    assert services.storage.navigation.current(1) is not None
    router.handle_callback(make_callback("core:home", message_id=bot.last.message_id))
    assert services.storage.navigation.current(1) is not None
    assert not_none(services.storage.navigation.current(1))['view'] == "view1"


def test_closing_leaves_the_menu_behind(router, services, bot, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("core:close", message_id=bot.last.message_id))
    assert services.storage.navigation.current(1) is None
    assert bot.last.text == core_text(services, "menu_closed")


def test_home_from_a_button_that_is_no_longer_the_screen_is_refused(router, services, bot, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("core:home", message_id=999))
    assert bot.last.text == core_text(services, "not_working_buttons")


def test_closing_a_button_that_is_no_longer_the_screen_is_refused(router, services, bot, settled):
    router.handle_message(make_message("/menu"))
    router.handle_callback(make_callback("core:close", message_id=999))
    assert bot.last.text == core_text(services, "not_working_buttons")


@pytest.mark.parametrize("text, kind", [
    ("my secret diary", "text"), ("/command1 my secret", "/command1"), ("/my_secret", "unknown command"),
    ("/", "unknown command")])
def test_the_log_never_carries_what_was_written(router, settled, capsys, text, kind):
    router.handle_message(make_message(text))
    out = printed(capsys)
    assert "Message (" + kind + "): user 1." in out
    assert "secret" not in out and "First" not in out


@pytest.mark.parametrize("data, button", [
    ("module1:action1:80kg", "module1:action1"), ("core:close", "core:close"), ("module1:80kg", "unknown"),
    ("80kg", "unknown")])
def test_the_log_names_the_button_without_its_arguments(router, settled, capsys, data, button):
    router.handle_callback(make_callback(data))
    out = printed(capsys)
    assert "Callback (" + button + "): user 1." in out and "80kg" not in out


def test_tasks_started_at_once_stay_within_the_limit(router, settled, monkeypatch):
    released, running = threading.Event(), []
    monkeypatch.setattr("core.router.task_limit", 3)
    person = router.load_user(not_none(make_message("hi").from_user))
    known = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        starts = [threading.Thread(target=router.start_task, args=(
            module1, lambda _ctx: running.append(1) or released.wait(5) and None, SimpleNamespace(user=person), person))
            for _ in range(30)]
        for start in starts:
            start.start()
        for start in starts:
            start.join()
    finally:
        sys.setswitchinterval(known)
    released.set()
    router.wait_for_tasks()
    assert len(running) == 3


def test_too_many_tasks_of_one_person_are_refused(router, bot, services, settled, monkeypatch):
    released = threading.Event()
    monkeypatch.setattr("core.router.task_limit", 2)
    person = router.load_user(not_none(make_message("hi").from_user))
    other = router.load_user(not_none(make_message("hi", user_id=2).from_user))
    for owner in (person, person, person, other):
        router.start_task(module1, lambda _ctx: released.wait(5) and None, SimpleNamespace(user=owner), owner)
    released.set()
    router.wait_for_tasks()
    assert [(one.chat_id, one.text) for one in bot.sent] == [(1, core_text(services, "too_many_tasks"))]
