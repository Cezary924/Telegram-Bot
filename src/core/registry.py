from core.module import Callback, Command, Job, Matcher, Module, Reader, State, ViewHandler


class Registry:
    def __init__(self) -> None:
        self._modules: dict[str, Module] = {}
        self._commands: dict[str, Module] = {}
        self._tools: dict[str, Module] = {}
        self._endings: dict[str, Module] = {}

    def add(self, module: Module) -> None:
        if module.name in self._modules:
            raise ValueError("Module '" + module.name + "' is already registered")
        for command in module.commands:
            owner = self._commands.get(command.name)
            if owner is not None:
                raise ValueError("Command '" + command.name + "' is declared by '" + owner.name +
                                 "' and '" + module.name + "'")
        for action in module.actions:
            owner = self._tools.get(action.tool)
            if owner is not None:
                raise ValueError("Action '" + action.tool + "' is declared by '" + owner.name +
                                 "' and '" + module.name + "'")
        endings = [ending for reader in module.readers for ending in reader.endings]
        for ending in endings:
            owner = self._endings.get(ending)
            if owner is not None:
                raise ValueError("Files '" + ending + "' are read by '" + owner.name + "' and '" + module.name + "'")
        self._modules[module.name] = module
        for command in module.commands:
            self._commands[command.name] = module
        for action in module.actions:
            self._tools[action.tool] = module
        for ending in endings:
            self._endings[ending] = module

    def get(self, name: str) -> Module | None:
        return self._modules.get(name)

    def modules(self) -> list[Module]:
        return sorted(self._modules.values(), key=lambda module: (not module.is_internal, module.place, module.name))

    def names(self) -> list[str]:
        return [module.name for module in self.modules()]

    def reader(self, ending: str) -> tuple[Module, Reader] | None:
        module = self._endings.get(ending)
        if module is None:
            return None
        return module, next(reader for reader in module.readers if ending in reader.endings)

    def command(self, name: str) -> tuple[Module, Command] | None:
        module = self._commands.get(name)
        if module is None:
            return None
        return module, next(command for command in module.commands if command.name == name)

    def commands(self) -> list[tuple[Module, Command]]:
        return [(module, command) for module in self.modules() for command in module.commands]

    def callback(self, module_name: str, action: str) -> tuple[Module, Callback] | None:
        module = self._modules.get(module_name)
        if module is None:
            return None
        for callback in module.callbacks:
            if callback.action == action:
                return module, callback
        return None

    def state(self, module_name: str, name: str) -> tuple[Module, State] | None:
        module = self._modules.get(module_name)
        if module is None:
            return None
        for state in module.states:
            if state.name == name:
                return module, state
        return None

    def view(self, module_name: str, name: str) -> tuple[Module, ViewHandler] | None:
        module = self._modules.get(module_name)
        if module is None:
            return None
        for view in module.views:
            if view.name == name:
                return module, view
        return None

    def matchers(self) -> list[tuple[Module, Matcher]]:
        pairs = [(module, matcher) for module in self._modules.values() for matcher in module.matchers]
        return sorted(pairs, key=lambda pair: (-pair[1].priority, pair[0].name, pair[1].order))

    def jobs(self) -> list[tuple[Module, Job]]:
        return [(module, job) for module in self.modules() for job in module.jobs]
