import os
from typing import Callable

from core.context import User, create_context, heading_for, is_available, send_to
from core.i18n import core_namespace
from core.log import print_error
from core.module import Action, Module, Outcome, parameter_types
from core.services import Services
from core.ui.html import plain
from core.ui.view import View
from core.utils import not_none

context_lines = 5
context_size = 400


def coerced(value, kind):
    if isinstance(kind, list):
        if not isinstance(value, list):
            raise ValueError("not a list")
        return [coerced(each, kind[0]) for each in value]
    if isinstance(kind, dict):
        if not isinstance(value, dict):
            raise ValueError("not an object")
        return {name: coerced(value.get(name), each) for name, each in kind.items()}
    if value is None or isinstance(value, (list, dict)):
        raise ValueError("no value")
    if kind is bool:
        if isinstance(value, bool):
            return value
        raise ValueError("not a boolean")
    if isinstance(value, bool):
        raise ValueError("a boolean")
    if kind is int:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError("not a whole number")
        return int(value) if isinstance(value, (int, float)) else int(str(value).strip())
    if kind is float:
        return float(value)
    return str(value)


def shape(kind) -> str:
    if isinstance(kind, list):
        return "[" + shape(kind[0]) + ", ...]"
    if isinstance(kind, dict):
        return "{" + ", ".join(name + ": " + shape(each) for name, each in kind.items()) + "}"
    return parameter_types[kind]


class Assistant:
    def __init__(self, services: Services, user: User) -> None:
        self._services = services
        self._user = user

    def may_use(self, module: Module) -> bool:
        return is_available(self._services, self._user, module.name)

    def modules(self) -> list[Module]:
        return [module for module in self._services.registry.modules() if self.may_use(module)]

    def actions(self) -> list[tuple[Module, Action]]:
        return [(module, action) for module in self.modules() for action in module.actions
                if self._user.role >= action.role]

    def core_text(self, key: str, /, **values) -> str:
        return self._services.catalog.text(core_namespace, key, self._user.language, **values)

    def act(self, module_name: str, action_name: str, arguments: dict, is_confirmed: bool = False,
            basis: str = "") -> Outcome:
        found = next(((module, action) for module, action in self.actions()
                      if module.name == module_name and action.name == action_name), None)
        if found is None:
            return Outcome.refused(self.core_text("assistant.unknown"))
        module, action = found
        try:
            values = {name: None if name in action.optional and arguments.get(name) is None
                      else coerced(arguments.get(name), kind) for name, kind in action.parameters.items()}
        except (TypeError, ValueError):
            optional = ", " + self.core_text("assistant.optional")
            expected = ", ".join(name + " (" + shape(kind) + (optional if name in action.optional else "")
                                 + ")" for name, kind in action.parameters.items())
            return Outcome.refused(self.core_text("assistant.wrong_arguments", expected=expected))
        try:
            outcome = action.handler(create_context(self._services, module, self._user, is_pressed=is_confirmed),
                                     **values)
            if is_confirmed and outcome.then is not None and outcome.basis != basis:
                return Outcome.refused(self.core_text("assistant.outdated"))
            if outcome.then is not None and (is_confirmed or not action.is_confirmed):
                return Outcome.done(outcome.then(), view=outcome.view)
        except Exception as error:
            print_error("Action failed in '" + module.name + "' - " + type(error).__name__ + ": "
                        + self._user.label + ".", str(error))
            return Outcome.refused(self.core_text("error"))
        return outcome

    def is_due(self, module: Module, action: Action) -> bool:
        if action.when is None or not self.may_use(module):
            return False
        try:
            return bool(action.when(create_context(self._services, module, self._user)))
        except Exception as error:
            print_error("Action failed in '" + module.name + "' - " + type(error).__name__ + ": "
                        + self._user.label + ".", str(error))
            return False

    def reader(self, file_name: str) -> Module | None:
        found = self._services.registry.reader(os.path.splitext(file_name)[1].lower())
        return found[0] if found is not None and self.may_use(found[0]) else None

    def read(self, file_name: str, file_id: str) -> Outcome:
        found = self._services.registry.reader(os.path.splitext(file_name)[1].lower())
        if found is None or not self.may_use(found[0]):
            return Outcome.refused(self.core_text("assistant.unknown"))
        module, reader = found
        try:
            return reader.handler(create_context(self._services, module, self._user), file_name, file_id)
        except Exception as error:
            print_error("Reading a file failed in '" + module.name + "' - " + type(error).__name__ + ": "
                        + self._user.label + ".", str(error))
            return Outcome.refused(self.core_text("error"))

    def show(self, module_name: str, view: View | Callable) -> bool:
        if callable(view):
            module = not_none(self._services.registry.get(module_name))
            try:
                view = view(create_context(self._services, module, self._user))
            except Exception as error:
                print_error("Showing a view failed in '" + module_name + "' - " + type(error).__name__ + ": "
                            + self._user.label + ".", str(error))
                return False
            if view is None:
                return False
        return send_to(self._services, module_name, self._user.id, view,
                       heading_for(self._services, module_name, view, self._user.language))

    def context(self, module_name: str) -> str:
        module = self._services.registry.get(module_name)
        if module is None or not self.may_use(module):
            return ""
        summary = module.summary
        if summary is None:
            return ""
        try:
            text = summary(create_context(self._services, module, self._user)) or ""
        except Exception as error:
            print_error("Context failed in '" + module.name + "' - " + type(error).__name__ + ": "
                        + self._user.label + ".", str(error))
            return ""
        lines = [line.strip() for line in plain(text).split("\n") if line.strip()]
        return "\n".join(lines[:context_lines])[:context_size]
