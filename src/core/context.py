import os
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

import requests
import telebot
from telebot.apihelper import ApiException, ApiTelegramException

from core import form as forms, log as logs, paths
from core.backup import Backups
from core.config import Config
from core.db.access import Access
from core.db.module_db import ModuleDatabase
from core.db.notifications import Notifications
from core.db.user_settings import UserSettings
from core.db.users import Users
from core.i18n import core_namespace, supported_languages
from core.log import print_error, print_log
from core.module import Module, settings_hub, settings_hub_view, settings_list_view
from core.profile import Profile, age_limits, age_on, height_units, sexes, weight_units
from core.registry import Registry
from core.roles import Role
from core.services import Services
from core.ui.html import Html
from core.ui.keyboard import Button, delete_message
from core.ui.view import View
from core.utils import not_none
from core.version import Version, tagged

if TYPE_CHECKING:
    from core.assistant import Assistant


@dataclass(frozen=True)
class User:
    id: int
    first_name: str
    last_name: str
    username: str
    role: Role
    language: str
    has_consent: bool = False

    @property
    def label(self) -> str:
        return "user " + str(self.id)


def user_from_row(row: sqlite3.Row, language: str) -> User:
    return User(row['id'], row['first_name'], row['last_name'], row['username'],
                Role.from_value(row['role']), language, bool(row['has_consent']))


class UserState:
    def __init__(self, services: Services, module_name: str, user_id: int) -> None:
        self._state = services.storage.module_state
        self._module_name = module_name
        self._user_id = user_id

    def get(self, key: str, default: str | None = None) -> str | None:
        return self._state.get(self._user_id, self._module_name, key, default)

    def set(self, key: str, value: str | None) -> None:
        self._state.set(self._user_id, self._module_name, key, value)

    def delete(self, key: str) -> None:
        self._state.delete(self._user_id, self._module_name, key)

    def all(self) -> dict[str, str | None]:
        return self._state.get_all(self._user_id, self._module_name)

    def clear(self) -> None:
        self._state.clear(self._user_id, self._module_name)

    def __getitem__(self, key: str) -> str | None:
        return self.get(key)

    def __setitem__(self, key: str, value: str | None) -> None:
        self.set(key, value)

    def __contains__(self, key: str) -> bool:
        return self.get(key) is not None


class UserNavigation:
    def __init__(self, services: Services, module_name: str, user_id: int) -> None:
        self._navigation = services.storage.navigation
        self._module_name = module_name
        self._user_id = user_id

    def current(self) -> sqlite3.Row | None:
        return self._navigation.current(self._user_id)

    def remembered(self, view: str) -> str | None:
        return self._navigation.remembered(self._user_id, self._module_name, view)

    def clear(self) -> None:
        self._navigation.clear(self._user_id)


def can_use(services: Services, user: User, module_name: str) -> bool:
    if services.registry.get(module_name) is None:
        return False
    return services.storage.access.is_allowed(user.id, module_name, user.role)


def is_available(services: Services, user: User, module_name: str) -> bool:
    module = services.registry.get(module_name)
    if module is None:
        return False
    return not module.is_guarded or services.storage.access.is_allowed(user.id, module_name, user.role)


def hub_for(services: Services, module: Module, name: str) -> Module | None:
    if not module.is_settings(name):
        return None
    hub = services.registry.get(settings_hub)
    return hub if hub is not None and hub.view_named(settings_hub_view) is not None else None


def heading_for(services: Services, module_name: str, view, language: str) -> list[str]:
    module = services.registry.get(module_name)
    if module is None:
        return []
    segments: list[str] = [services.catalog.text(module_name, module.title, language)]
    hub = hub_for(services, module, view.name)
    if hub is not None:
        segments[:0] = [services.catalog.text(hub.name, hub.title, language)] + \
            [services.catalog.text(hub.name, step.title, language) for step in hub.branch(settings_list_view)
             if step.title]
    for step in module.branch(view.name):
        if step.title:
            segments.append(services.catalog.text(module_name, step.title, language))
    return segments


def controls_for(services: Services, module_name: str, view, language: str) -> list[Button]:
    module = services.registry.get(module_name)
    if module is None or not view.is_screen:
        return []
    close = Button.close(services.catalog.text(core_namespace, "close_button", language))
    depth = len(module.branch(view.name)) + (1 if hub_for(services, module, view.name) else 0)
    if depth <= 1:
        return [close]
    return [Button.back(services.catalog.text(core_namespace, "return_button", language)),
            Button.home(services.catalog.text(core_namespace, "home_button", language)), close]


def send_to(services: Services, module_name: str, user_id: int, view,
            heading: list[str] | None = None, source: str | None = None) -> bool:
    from core.ui.view import View, render
    if isinstance(view, str):
        view = View(view)
    language = services.storage.settings.get_language(user_id)

    text, markup = render(view, module_name, controls_for(services, module_name, view, language),
                          heading)
    notifications = services.storage.notifications
    if source is not None and notifications.is_blocked(user_id):
        return True
    is_silent = source is not None and not notifications.is_loud(user_id, source)
    bot = not_none(services.bot, "the bot is not built yet")
    try:
        bot.send_message(user_id, text, parse_mode=view.parse_mode,
                         reply_markup=markup, disable_notification=is_silent)
    except Exception as error:
        print_error("Could not deliver a message to " + str(user_id) + " - " + type(error).__name__ + ".",
                    str(error))
        return False
    return True


file_senders = {'audio': "send_audio", 'document': "send_document", 'photo': "send_photo",
                'video': "send_video", 'voice': "send_voice"}
file_limit = 50 * 1024 * 1024
download_limit = 20 * 1024 * 1024
album_limit = 10


def send_file_to(services: Services, user_id: int, path: str, kind: str, caption: str) -> int:
    if kind not in file_senders:
        raise ValueError("Unknown kind of file: " + kind)
    bot = not_none(services.bot, "the bot is not built yet")
    with open(path, 'rb') as handle:
        return getattr(bot, file_senders[kind])(user_id, handle, caption=caption or None).message_id


def send_album_to(services: Services, user_id: int, pictures: list[str]) -> list[int]:
    bot = not_none(services.bot, "the bot is not built yet")
    sent = []
    for start in range(0, len(pictures), album_limit):
        group = pictures[start:start + album_limit]
        if len(group) == 1:
            sent.append(send_file_to(services, user_id, group[0], "photo", ""))
            continue
        handles = []
        try:
            for picture in group:
                handles.append(open(picture, 'rb'))
            album: list = [telebot.types.InputMediaPhoto(telebot.types.InputFile(handle)) for handle in handles]
            sent += [message.message_id for message in bot.send_media_group(user_id, album)]
        finally:
            for handle in handles:
                handle.close()
    return sent


class Ctx:
    def __init__(self, services: Services, module: Module, user: User,
                 message: telebot.types.Message | None = None,
                 arguments: tuple[str, ...] = (), is_pressed: bool = False) -> None:
        self._services = services
        self.module = module
        self.user = user
        self.message = message
        self.arguments = arguments
        self.is_pressed = is_pressed
        self.state = UserState(services, module.name, user.id)
        self.nav = UserNavigation(services, module.name, user.id)
        self.db = ModuleDatabase(services.storage.database, module.name)

    @property
    def forwarded_from(self) -> int | None:
        origin = self.message.forward_origin if self.message is not None else None
        if isinstance(origin, telebot.types.MessageOriginUser):
            return origin.sender_user.id
        return None

    @property
    def assistant(self) -> "Assistant":
        if not self.module.is_assistant:
            raise PermissionError("Module '" + self.module.name + "' is not an assistant")
        from core.assistant import Assistant
        return Assistant(self._services, self.user)

    @property
    def text(self) -> str:
        return (self.message.text or self.message.caption or "") if self.message is not None else ""

    @property
    def kind(self) -> str:
        return self.message.content_type if self.message is not None else "text"

    def t(self, key: str, /, **values) -> Html:
        return self._services.catalog.text(self.module.name, key, self.user.language, **values)

    def token(self, name: str) -> str:
        if name not in self.module.tokens:
            raise PermissionError("Module '" + self.module.name + "' did not declare token '" + name + "'")
        return self._services.config.token(name)

    def has_token(self, name: str) -> bool:
        if name not in self.module.tokens:
            raise PermissionError("Module '" + self.module.name + "' did not declare token '" + name + "'")
        return self._services.config.has_token(name)

    def setting(self, name: str) -> str | None:
        if name not in self.module.config_keys:
            raise PermissionError("Module '" + self.module.name + "' did not declare setting '" + name + "'")
        try:
            return self._services.config.setting(name)
        except KeyError:
            return None

    def has_module(self, name: str) -> bool:
        if name not in self.module.partners:
            raise PermissionError("Module '" + self.module.name + "' did not declare module '" + name + "'")
        return is_available(self._services, self.user, name)

    def ask(self, name: str, what: str, /, *arguments):
        if not self.has_module(name):
            return None
        partner = not_none(self._services.registry.get(name))
        if what not in partner.exposed:
            raise LookupError("Module '" + name + "' does not expose '" + what + "'")
        exposed = partner.exposed[what]
        if exposed.is_writing and not self.is_pressed:
            raise PermissionError("Module '" + self.module.name + "' may ask '" + name + "' to " + what +
                                  " only when a button is pressed")
        try:
            return exposed.handler(create_context(self._services, partner, self.user, is_pressed=self.is_pressed),
                                   *arguments)
        except Exception as error:
            if self._services.is_strict:
                raise
            print_error("Asking '" + name + "' for '" + what + "' failed in '" + self.module.name + "' - "
                        + type(error).__name__ + ": " + self.user.label + ".", str(error))
            return None

    @property
    def profile(self) -> Profile:
        return self._services.storage.profiles.get(self.user.id)

    def set_profile(self, **values) -> None:
        allowed = {'sex': (None, *sexes), 'weight_unit': tuple(weight_units), 'height_unit': tuple(height_units)}
        for name, value in values.items():
            if name == "born":
                if value is not None and not age_limits[0] <= age_on(value, date.today()) <= age_limits[1]:
                    raise ValueError("Birth date out of range: " + str(value))
            elif name not in allowed or value not in allowed[name]:
                raise ValueError("Wrong profile value: " + name + " = " + str(value))
        for name, value in values.items():
            self._services.storage.profiles.set(self.user.id, name, value)

    def form(self, name: str, known: dict | None = None, offered: dict | list | None = None):
        if name not in self.module.forms:
            raise LookupError("Module '" + self.module.name + "' has no form '" + name + "'")
        return forms.start(self, self.module.forms[name], known, offered)

    def reply_live(self, text: str, is_silent: bool = False) -> int | None:
        bot = not_none(self._services.bot, "the bot is not built yet")
        try:
            return bot.send_message(self.user.id, text, parse_mode="HTML",
                                    disable_notification=is_silent).message_id
        except Exception as error:
            print_error("Could not deliver a message to " + str(self.user.id) + " - " + type(error).__name__ + ".",
                        str(error))
            return None

    def edit(self, message_id: int, text: str) -> bool:
        bot = not_none(self._services.bot, "the bot is not built yet")
        try:
            bot.edit_message_text(text, self.user.id, message_id, parse_mode="HTML")
        except ApiTelegramException as error:
            return "not modified" in str(error)
        return True

    def remove_buttons(self, message_id: int) -> bool:
        bot = not_none(self._services.bot, "the bot is not built yet")
        try:
            bot.edit_message_reply_markup(self.user.id, message_id, reply_markup=None)
        except ApiTelegramException as error:
            return "not modified" in str(error)
        return True

    def download(self, file_id: str) -> bytes | None:
        bot = not_none(self._services.bot, "the bot is not built yet")
        try:
            path = bot.get_file(file_id).file_path
            return bot.download_file(path) if path else None
        except (ApiException, requests.RequestException) as error:
            print_error("Could not download a file from " + str(self.user.id) + " - " + type(error).__name__ + ".",
                        str(error))
            return None

    def remove(self, message_id: int) -> bool:
        bot = not_none(self._services.bot, "the bot is not built yet")
        try:
            bot.delete_message(self.user.id, message_id)
        except ApiTelegramException:
            return False
        return True

    def reply(self, view) -> bool:
        heading = heading_for(self._services, self.module.name, view, self.user.language) \
            if isinstance(view, View) else None
        return send_to(self._services, self.module.name, self.user.id, view, heading)

    def send_file(self, path: str, kind: str = "document", caption: str = "") -> int:
        return send_file_to(self._services, self.user.id, path, kind, caption)

    def send_album(self, pictures: list[str]) -> list[int]:
        return send_album_to(self._services, self.user.id, pictures)

    @property
    def file_limit(self) -> int:
        return file_limit

    @property
    def download_limit(self) -> int:
        return download_limit

    def retry(self, problem: str) -> View:
        current = self.nav.current()
        if current is None or current['module'] != self.module.name:
            return View(problem)
        found = self._services.registry.view(self.module.name, current['view'])
        if found is None:
            return View(problem)
        view = found[1].handler(self)
        return replace(view, text=problem + "\n\n" + view.text)

    def close_screen(self) -> None:
        current = self.nav.current()
        if current is not None and self._services.bot is not None:
            delete_message(self._services.bot, self.user.id, current['message_id'])
        self.nav.clear()
        forms.forget(self._services.storage, self.user.id)

    def log(self, info: str) -> None:
        print_log(info + ": " + self.user.label + ".")

    def error(self, info: str, detail: str = "") -> None:
        print_error(info + " in '" + self.module.name + "': " + self.user.label + ".", detail)

    @contextmanager
    def workspace(self):
        path = paths.make_dir(os.path.join(paths.temp_dir, self.module.name, uuid.uuid4().hex))
        try:
            yield path
        finally:
            paths.remove_dir(path)


class JobCtx:
    def __init__(self, services: Services, module: Module) -> None:
        self._services = services
        self.module = module
        self.db = ModuleDatabase(services.storage.database, module.name)

    @property
    def uptime(self) -> timedelta:
        return datetime.now() - self._services.started_at

    @property
    def languages(self) -> list[tuple[str, str]]:
        catalog = self._services.catalog
        return [(language, catalog.label(language)) for language in supported_languages()]

    def language_of(self, user_id: int) -> str:
        return self._services.storage.settings.get_language(user_id)

    def can_use(self, user_id: int) -> bool:
        row = self._services.storage.users.get(user_id)
        if row is None:
            return False
        user = user_from_row(row, self.language_of(user_id))
        return user.role >= Role.GUEST and is_available(self._services, user, self.module.name)

    def state_of(self, user_id: int) -> UserState:
        return UserState(self._services, self.module.name, user_id)

    def t(self, key: str, language: str, /, **values) -> Html:
        return self._services.catalog.text(self.module.name, key, language, **values)

    def send(self, user_id: int, view) -> bool:
        return send_to(self._services, self.module.name, user_id, view, source=self.module.name)

    def log(self, info: str) -> None:
        print_log(info + " in '" + self.module.name + "'.")

    def error(self, info: str, detail: str = "") -> None:
        print_error(info + " in '" + self.module.name + "'.", detail)


class AdvancedCtx(Ctx):
    @property
    def users(self) -> Users:
        return self._services.storage.users

    @property
    def settings(self) -> UserSettings:
        return self._services.storage.settings

    @property
    def notifications(self) -> Notifications:
        return self._services.storage.notifications

    @property
    def access(self) -> Access:
        return self._services.storage.access

    @property
    def backups(self) -> Backups:
        return self._services.backups

    def can_use(self, module_name: str) -> bool:
        return can_use(self._services, self.user, module_name)

    @property
    def registry(self) -> Registry:
        return self._services.registry

    @property
    def config(self) -> Config:
        return self._services.config

    @property
    def version(self) -> Version:
        return tagged(self._services.version)

    @property
    def uptime(self) -> timedelta:
        return datetime.now() - self._services.started_at

    @property
    def languages(self) -> list[tuple[str, str]]:
        catalog = self._services.catalog
        return [(language, catalog.label(language)) for language in supported_languages()]

    def language_of(self, user_id: int) -> str:
        return self._services.storage.settings.get_language(user_id)

    def text_for(self, user_id: int, key: str, /, **values) -> Html:
        return self._services.catalog.text(self.module.name, key, self.language_of(user_id), **values)

    def forget(self, user_id: int) -> None:
        self._services.storage.users.delete(user_id)
        logs.forget(user_id)
        print_log("The data of a user has been deleted.")

    def notify(self, user_id: int, view) -> bool:
        return send_to(self._services, self.module.name, user_id, view, source=self.module.name)

    def use_language(self, language: str) -> None:
        self._services.storage.settings.set_language(self.user.id, language)
        self.user = replace(self.user, language=language)


def create_context(services: Services, module: Module, user: User,
                   message: telebot.types.Message | None = None,
                   arguments: tuple[str, ...] = (), is_pressed: bool = False) -> Ctx:
    if module.is_internal:
        return AdvancedCtx(services, module, user, message, arguments, is_pressed)
    return Ctx(services, module, user, message, arguments, is_pressed)
