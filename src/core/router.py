import sqlite3
from threading import Lock, Thread
from typing import Callable

import telebot
from telebot.apihelper import ApiTelegramException

from core import callbacks, form as forms, middleware
from core.context import User, can_use, controls_for, hub_for, create_context, heading_for, send_to, user_from_row
from core.i18n import core_namespace, default_language
from core.log import print_error, print_log
from core.module import Matcher, Module, settings_hub_view, settings_list_view, settings_origin
from core.roles import Role
from core.services import Services
from core.ui.html import escape, labelled
from core.ui.keyboard import (back_action, close_action, command_action, delete_message, home_action,
                              settings_action)
from core.ui.view import View, render
from core.utils import not_none


task_limit = 8


class Router:
    def __init__(self, services: Services) -> None:
        self._services = services
        self._tasks: list[tuple[int, Thread]] = []
        self._tasks_lock = Lock()
        self._has_admin = False

    @property
    def _bot(self) -> telebot.TeleBot:
        return not_none(self._services.bot, "the bot is not built yet")

    def core_text(self, key: str, language: str) -> str:
        return self._services.catalog.text(core_namespace, key, language)

    def language_for(self, user_id: int, telegram_language: str | None) -> str:
        row = self._services.storage.settings.get(user_id)
        if row is not None:
            return row['language']
        return "pl" if (telegram_language or "").startswith("pl") else default_language

    def promote_first_admin(self, from_user: telebot.types.User) -> None:
        if self._has_admin:
            return
        wanted = self._services.config.telegram_username.strip().lstrip("@")
        wanted_id = self._services.config.telegram_id.strip()
        if not wanted_id.isdigit() and any(sign.isdigit() for sign in wanted_id):
            print_error("The telegram_id in config.yaml is not a number, so nobody becomes the first Admin.")
            self._has_admin = True
            return
        if not wanted and not wanted_id.isdigit() or self._services.storage.users.get_by_role(Role.ADMIN):
            self._has_admin = True
            return
        if wanted_id.isdigit():
            is_wanted = str(from_user.id) == wanted_id
        else:
            is_wanted = (from_user.username or "").casefold() == wanted.casefold()
        if not is_wanted:
            return
        self._services.storage.users.set_role(from_user.id, Role.ADMIN)
        self._has_admin = True
        print_log("The first Admin is now user " + str(from_user.id) + ".")

    def load_user(self, from_user: telebot.types.User) -> User:
        users = self._services.storage.users
        users.save(from_user.id, from_user.first_name or "", from_user.last_name or "", from_user.username or "")
        self.promote_first_admin(from_user)
        language = self.language_for(from_user.id, from_user.language_code)
        return user_from_row(not_none(users.get(from_user.id)), language)

    def alert_admins(self, user: User) -> None:
        settings = self._services.storage.settings
        for admin in self._services.storage.users.get_by_role(Role.ADMIN):
            if not settings.has_admin_alerts(admin['id']):
                continue
            language = settings.get_language(admin['id'])
            text = (self.core_text("new_user.text", language) + ":\n"
                    + labelled(self.core_text("new_user.name", language), user.first_name) + "\n"
                    + labelled(self.core_text("new_user.id", language), user.id))
            send_to(self._services, core_namespace, admin['id'], View(text), source=core_namespace)

    def send(self, user: User, module_name: str, view: View) -> telebot.types.Message:
        heading = heading_for(self._services, module_name, view, user.language)
        controls = controls_for(self._services, module_name, view, user.language)
        text, markup = render(view, module_name, controls, heading)
        return self.deliver(user, view, text, markup)

    def deliver(self, user: User, view: View, text: str, markup) -> telebot.types.Message:
        if view.photo is not None:
            return self._bot.send_photo(user.id, view.photo, caption=text, parse_mode=view.parse_mode,
                                        reply_markup=markup)
        return self._bot.send_message(user.id, text, parse_mode=view.parse_mode, reply_markup=markup)

    def send_core(self, user: User, *keys: str) -> None:
        text = "\n".join(self.core_text(key, user.language) for key in keys)
        self.send(user, core_namespace, View(text))

    def close_screen(self, user: User, is_leaving: bool = True) -> None:
        navigation = self._services.storage.navigation
        current = navigation.current(user.id)
        if current is not None:
            delete_message(self._bot, user.id, current['message_id'])
        navigation.clear(user.id)
        if is_leaving:
            forms.forget(self._services.storage, user.id)

    def show(self, user: User, module_name: str, view: View, anchor: int | None) -> int:
        heading = heading_for(self._services, module_name, view, user.language)
        controls = controls_for(self._services, module_name, view, user.language)
        text, markup = render(view, module_name, controls, heading)
        if anchor is not None and view.photo is None:
            try:
                self._bot.edit_message_text(text, user.id, anchor, parse_mode=view.parse_mode,
                                            reply_markup=markup)
                return anchor
            except ApiTelegramException as error:
                if "not modified" in str(error):
                    return anchor
        shown = self.deliver(user, view, text, markup).message_id
        delete_message(self._bot, user.id, anchor)
        return shown

    def open_screen(self, user: User, module_name: str, view: View, is_typed: bool = False) -> None:
        navigation = self._services.storage.navigation
        current = navigation.current(user.id)
        anchor = current['message_id'] if current is not None else None
        if is_typed:
            self.close_screen(user, is_leaving=False)
            anchor = None
        navigation.remember(user.id, module_name, view.name, view.argument)
        navigation.set_current(user.id, module_name, view.name, view.argument,
                               self.show(user, module_name, view, anchor))
        forms.forget(self._services.storage, user.id, (module_name, view.name))

    def present(self, user: User, module_name: str, result, is_typed: bool = False) -> None:
        if result is None:
            return
        view = View(result, heading=None) if isinstance(result, str) else result
        if not isinstance(view, View):
            return
        if view.is_screen:
            self.open_screen(user, module_name, view, is_typed)
            return
        self.send(user, module_name, view)

    def run(self, module: Module, handler, role: Role, user: User,
            message: telebot.types.Message | None = None, arguments: tuple[str, ...] = (),
            is_background: bool = False, is_typed: bool = False, is_pressed: bool = False) -> None:
        blocked = middleware.check(self._services, user, role, module.name)
        if blocked is not None:
            self.send(user, core_namespace, blocked)
            return
        ctx = create_context(self._services, module, user, message, arguments, is_pressed)
        if is_background:
            self.start_task(module, handler, ctx, user, is_typed)
            return
        self.execute(module, handler, ctx, user, is_typed)

    def start_task(self, module: Module, handler, ctx, user: User, is_typed: bool = False) -> None:
        with self._tasks_lock:
            self._tasks = [(owner, task) for owner, task in self._tasks if task.is_alive()]
            is_allowed = sum(owner == user.id for owner, _ in self._tasks) < task_limit
            if is_allowed:
                task = Thread(target=self.execute, args=(module, handler, ctx, user, is_typed), daemon=True,
                              name="task-" + module.name)
                task.start()
                self._tasks.append((user.id, task))
        if not is_allowed:
            self.send_core(user, "too_many_tasks")

    def wait_for_tasks(self, timeout: float = 5.0) -> None:
        for _, task in list(self._tasks):
            task.join(timeout)

    def execute(self, module: Module, handler, ctx, user: User, is_typed: bool = False) -> None:
        try:
            result = handler(ctx)
            self.present(ctx.user, module.name, result, is_typed)
        except Exception as error:
            print_error("Handler failed in '" + module.name + "' - " + type(error).__name__ + ": " + user.label + ".",
                        str(error))
            self.send_core(user, "error")

    def gate(self, user: User) -> bool:
        blocked = middleware.check(self._services, user, Role.GUEST)
        if blocked is None:
            return True
        self.send(user, core_namespace, blocked)
        return False

    def handle_message(self, message: telebot.types.Message) -> None:
        if message.from_user is None:
            return
        user = self.load_user(message.from_user)
        text = message.text or message.caption or ""
        is_text = message.content_type == "text"
        print_log("Message (" + self.kind_of(message.content_type, text) + "): " + user.label + ".")
        if not self.gate(user):
            return
        if is_text and text.startswith("/"):
            self.handle_command(user, message, text)
            return
        if is_text and self.handle_state(user, message):
            return
        if self.handle_matchers(user, message):
            return
        self.send_core(user, "unknown_message")

    @staticmethod
    def command_name(text: str) -> str:
        return text[1:].split()[0].split("@")[0].lower() if text[1:].strip() else ""

    def kind_of(self, content_type: str, text: str) -> str:
        if content_type != "text" or not text.startswith("/"):
            return content_type
        name = self.command_name(text)
        return "/" + name if self._services.registry.command(name) is not None else "unknown command"

    def button_of(self, data: str) -> str:
        try:
            module_name, action, _ = callbacks.parse(data)
        except ValueError:
            return "unknown"
        is_known = module_name == core_namespace or self._services.registry.callback(module_name, action) is not None
        return module_name + callbacks.separator + action if is_known else "unknown"

    def handle_command(self, user: User, message: telebot.types.Message, text: str) -> None:
        found = self._services.registry.command(self.command_name(text))
        if found is None:
            self.send_core(user, "unknown_command")
            return
        self.close_screen(user)
        module, command = found
        self.run(module, command.handler, command.role, user, message,
                 is_background=command.is_background, is_typed=True)

    def handle_state(self, user: User, message: telebot.types.Message) -> bool:
        current = self._services.storage.navigation.current(user.id)
        if current is None:
            return False
        found = self._services.registry.state(current['module'], current['view'])
        if found is None:
            return False
        module, state = found
        self.run(module, state.handler, state.role, user, message,
                 (current['argument'],) if current['argument'] else (), state.is_background,
                 is_typed=True)
        return True

    def handle_matchers(self, user: User, message: telebot.types.Message) -> bool:
        for module, matcher in self._services.registry.matchers():
            if message.content_type != "text" and message.content_type not in matcher.media:
                continue
            if matcher.is_personal and not self.may_use(module, user):
                continue
            try:
                if message.content_type == "text" and not self.is_matched(module, matcher, user, message):
                    continue
            except Exception as error:
                print_error("Matcher failed in '" + module.name + "' - " +
                            type(error).__name__ + ": " + user.label + ".", str(error))
                continue
            if not self.may_use(module, user):
                continue
            self.run(module, matcher.handler, matcher.role, user, message,
                     is_background=matcher.is_background, is_typed=True)
            return True
        return False

    def may_use(self, module: Module, user: User) -> bool:
        return not module.is_guarded or can_use(self._services, user, module.name)

    def is_matched(self, module: Module, matcher: Matcher, user: User, message: telebot.types.Message) -> bool:
        if matcher.is_personal:
            return bool(matcher.predicate(create_context(self._services, module, user, message)))
        return bool(matcher.predicate(message.text or ""))

    # noinspection PyTypeChecker
    def answer(self, callback: telebot.types.CallbackQuery) -> None:
        try:
            self._bot.answer_callback_query(callback.id)
        except ApiTelegramException as error:
            print_error("Could not answer a button press - " + type(error).__name__ + ".", str(error))

    def handle_callback(self, callback: telebot.types.CallbackQuery) -> None:
        self.answer(callback)
        user = self.load_user(callback.from_user)
        print_log("Callback (" + self.button_of(callback.data or "") + "): " + user.label + ".")
        screen = callback.message
        if not isinstance(screen, telebot.types.Message):
            self.send_core(user, "not_working_buttons")
            return
        try:
            module_name, action, arguments = callbacks.parse(callback.data or "")
        except ValueError:
            self.send_core(user, "not_working_buttons")
            return
        if module_name == core_namespace:
            if middleware.check_banned(self._services, user) is None:
                self.handle_core_callback(user, screen, action, arguments)
            else:
                self.send_core(user, "banned_info")
            return
        if not self.gate(user):
            return
        found = self._services.registry.callback(module_name, action)
        if found is None:
            self.send_core(user, "not_working_buttons")
            return
        module, entry = found
        self.run(module, entry.handler, entry.role, user, screen, tuple(arguments),
                 entry.is_background, is_pressed=True)

    def handle_core_callback(self, user: User, screen: telebot.types.Message,
                             action: str, arguments: list[str]) -> None:
        if action == back_action:
            self.handle_back(user, screen)
        elif action == home_action:
            self.handle_home(user, screen)
        elif action == close_action:
            self.handle_close(user, screen)
        elif action == middleware.consent_accept_action:
            self.accept_consent(user)
        elif action == middleware.consent_decline_action:
            self.send_core(user, "consent.declined.text", "consent.declined.goodbye")
        elif action == command_action and arguments:
            self.handle_command(user, screen, "/" + arguments[0])
        elif action == settings_action and arguments:
            self.open_settings(user, screen, arguments[0])
        elif action == middleware.request_action and arguments:
            self.request_access(user, arguments[0])
        elif action in (middleware.grant_action, middleware.refuse_action) and len(arguments) == 2:
            self.answer_request(user, screen, arguments, action == middleware.grant_action)
        elif action == middleware.consent_language_action and arguments:
            self.switch_consent_language(user, screen, arguments[0])
        else:
            self.send_core(user, "not_working_buttons")

    def leave_screen(self, user: User, screen: telebot.types.Message) -> sqlite3.Row | None:
        current = self._services.storage.navigation.current(user.id)
        if current is None or current['message_id'] != screen.message_id:
            self.send_core(user, "not_working_buttons")
            return None
        return current

    def open_named(self, user: User, module: Module, name: str,
                   screen: telebot.types.Message) -> None:
        found = self._services.registry.view(module.name, name)
        if found is None:
            self.close_screen(user)
            self.send_core(user, "not_working_buttons")
            return
        role = module.settings_screen.role if module.settings_screen and module.is_settings(name) else Role.GUEST
        blocked = middleware.check(self._services, user, max(role, module.role), module.name)
        if blocked is not None:
            self.close_screen(user)
            self.send(user, core_namespace, blocked)
            return
        argument = self._services.storage.navigation.remembered(user.id, module.name, name)
        ctx = create_context(self._services, module, user, screen,
                             (argument,) if argument else ())
        self.present(user, module.name, found[1].handler(ctx))

    def step_out(self, user: User, screen: telebot.types.Message, to_root: bool) -> None:
        current = self.leave_screen(user, screen)
        if current is None:
            return
        module = self._services.registry.get(current['module'])
        if module is None:
            self.close_screen(user)
            self.send_core(user, "not_working_buttons")
            return
        hub = hub_for(self._services, module, current['view'])
        branch = module.branch(current['view'])
        origin = forms.opened_from(self._services.storage, user.id, module.name, current['view']) \
            if current['view'] in module.forms else None
        name = branch[0].name if to_root and branch else origin or module.parent_of(current['view'])
        if hub is not None and (to_root or not name):
            opener = self._services.storage.module_state.get(user.id, module.name, settings_origin)
            if opener and module.view_named(opener):
                self.open_named(user, module, module.branch(opener)[0].name if to_root else opener, screen)
                return
            listing = settings_list_view if not to_root and hub.view_named(settings_list_view) else settings_hub_view
            self.open_named(user, hub, listing, screen)
            return
        if not name or name == current['view']:
            self.close_screen(user)
            self.send_core(user, "menu_closed")
            return
        self.open_named(user, module, name, screen)

    def request_access(self, user: User, module_name: str) -> None:
        module = self._services.registry.get(module_name)
        if module is None or not module.is_guarded:
            self.send_core(user, "not_working_buttons")
            return
        access = self._services.storage.access
        if can_use(self._services, user, module_name):
            self.send(user, core_namespace, View(self.module_text(user, "access.granted", module_name)))
            return
        if not access.ask(user.id, module_name):
            self.send_core(user, "access.already")
            return
        settings = self._services.storage.settings
        for admin in self._services.storage.users.get_by_role(Role.ADMIN):
            language = settings.get_language(admin['id'])
            text = self._services.catalog.text(core_namespace, "access.asked", language, name=user.first_name,
                                               id=user.id, module=middleware.module_title(self._services,
                                                                                          module_name, language))
            buttons = [middleware.core_button(self._services, "access.grant_button", language,
                                              middleware.grant_action, user.id, module_name),
                       middleware.core_button(self._services, "access.refuse_button", language,
                                              middleware.refuse_action, user.id, module_name)]
            send_to(self._services, core_namespace, admin['id'], View(text, buttons=buttons, columns=2),
                    source=core_namespace)
        print_log("Access to '" + module_name + "' asked for: " + user.label + ".")
        self.send_core(user, "access.requested")

    def module_text(self, user: User, key: str, module_name: str) -> str:
        title = middleware.module_title(self._services, module_name, user.language)
        return self._services.catalog.text(core_namespace, key, user.language, module=title)

    def answer_request(self, user: User, screen: telebot.types.Message, arguments: list[str],
                       is_granted: bool) -> None:
        asking, module_name = arguments
        if user.role < Role.ADMIN or not asking.isdigit():
            self.send_core(user, "not_working_buttons")
            return
        asker = int(asking)
        if not self._services.storage.access.answer(asker, module_name):
            self.send_core(user, "access.answered")
            return
        if is_granted:
            self._services.storage.access.allow(asker, module_name, True)
        language = self._services.storage.settings.get_language(asker)
        title = middleware.module_title(self._services, module_name, language)
        result = self._services.catalog.text(core_namespace, "access.granted" if is_granted else "access.refused",
                                             language, module=title)
        send_to(self._services, core_namespace, asker, View(result), source=core_namespace)
        decision = self.core_text("access.decided_grant" if is_granted else "access.decided_refuse", user.language)
        try:
            self._bot.edit_message_text(escape(screen.text or "") + "\n\n" + decision, user.id, screen.message_id,
                                        parse_mode="HTML", reply_markup=None)
        except ApiTelegramException as error:
            print_error("Could not mark the request as answered - " + type(error).__name__ + ".", str(error))
        print_log("Access to '" + module_name + "' " + ("granted to " if is_granted else "refused to ")
                  + str(asker) + ": " + user.label + ".")

    def open_settings(self, user: User, screen: telebot.types.Message, module_name: str) -> None:
        module = self._services.registry.get(module_name)
        if module is None or module.settings_screen is None:
            self.send_core(user, "not_working_buttons")
            return
        blocked = middleware.check(self._services, user, module.settings_screen.role, module.name)
        if blocked is not None:
            self.send(user, core_namespace, blocked)
            return
        current = self._services.storage.navigation.current(user.id)
        state = self._services.storage.module_state
        if current is not None and current['module'] == module.name and not module.is_settings(current['view']):
            state.set(user.id, module.name, settings_origin, current['view'])
        else:
            state.delete(user.id, module.name, settings_origin)
        self.open_named(user, module, module.settings_screen.view, screen)

    def handle_back(self, user: User, screen: telebot.types.Message) -> None:
        self.step_out(user, screen, False)

    def handle_home(self, user: User, screen: telebot.types.Message) -> None:
        self.step_out(user, screen, True)

    def handle_close(self, user: User, screen: telebot.types.Message) -> None:
        if self.leave_screen(user, screen) is None:
            return
        self.close_screen(user)
        self.send_core(user, "menu_closed")

    def accept_consent(self, user: User) -> None:
        self._services.storage.users.set_consent(user.id, True)
        self._services.storage.settings.set_language(user.id, user.language)
        self.send_core(user, "consent.accepted.text", "consent.accepted.ready")
        if not user.has_consent:
            self.alert_admins(user)

    def switch_consent_language(self, user: User, screen: telebot.types.Message,
                                language: str) -> None:
        self._services.storage.settings.set_language(user.id, language)
        switched = middleware.consent_view(self._services, language)
        text, markup = render(switched, core_namespace)
        self._bot.edit_message_text(text, user.id, screen.message_id,
                                    parse_mode=switched.parse_mode, reply_markup=markup)

    @staticmethod
    def guarded(handler: Callable) -> Callable:
        def take(update) -> None:
            try:
                handler(update)
            except Exception as error:
                print_error("Handling an update failed - " + type(error).__name__ + ".", str(error))

        return take

    def register(self, bot: telebot.TeleBot) -> None:
        bot.callback_query_handler(func=lambda callback: True)(self.guarded(self.handle_callback))
        bot.message_handler(func=lambda message: True,
                            content_types=telebot.util.content_type_media)(self.guarded(self.handle_message))
