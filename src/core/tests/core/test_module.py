import pytest

from core.module import Exposed, Module, Outcome, Reader
from core.roles import Role
from core.testing import not_none
from core.ui.view import View


def handler(ctx):
    return ctx


@pytest.fixture
def module():
    return Module(name="module1")


def test_name_must_be_lowercase(module):
    assert module.name == "module1"
    for name in ["Module1", "module-1", "1module", "module 1", ""]:
        with pytest.raises(ValueError):
            Module(name=name)


def test_table_prefix(module):
    assert module.table_prefix == "module_module1_"


def test_defaults(module):
    assert module.title == "name" and module.description == "description"
    assert module.requires == [] and module.uses == [] and module.tokens == []
    assert not module.is_internal


def test_declaration_lists_are_not_shared():
    first = Module(name="module1")
    first.command("command1")(handler)
    assert Module(name="module2").commands == []


def test_command_is_recorded(module):
    module.command("command1")(handler)
    assert len(module.commands) == 1
    command = module.commands[0]
    assert command.name == "command1"
    assert command.handler is handler
    assert command.role == Role.GUEST
    assert command.description == "commands.command1"


def test_command_keeps_the_handler_usable(module):
    decorated = module.command("command1")(handler)
    assert decorated is handler
    assert decorated("value1") == "value1"


def test_declarations_run_in_the_foreground_by_default(module):
    module.command("command1")(handler)
    module.callback("action1")(handler)
    module.state("view1")(handler)
    module.match(lambda text: True)(handler)
    assert not module.commands[0].is_background
    assert not module.callbacks[0].is_background
    assert not module.states[0].is_background
    assert not module.matchers[0].is_background


def test_declarations_can_ask_for_a_background_thread(module):
    module.command("command1", is_background=True)(handler)
    module.callback("action1", is_background=True)(handler)
    module.state("view1", is_background=True)(handler)
    module.match(lambda text: True, is_background=True)(handler)
    assert module.commands[0].is_background
    assert module.callbacks[0].is_background
    assert module.states[0].is_background
    assert module.matchers[0].is_background


def test_command_accepts_role_and_description(module):
    module.command("command1", role=Role.ADMIN, description="key1")(handler)
    assert module.commands[0].role == Role.ADMIN
    assert module.commands[0].description == "key1"


def test_command_rejects_a_bad_name(module):
    for name in ["Command1", "command-1", ""]:
        with pytest.raises(ValueError):
            module.command(name)


def test_command_cannot_be_declared_twice(module):
    module.command("command1")(handler)
    with pytest.raises(ValueError):
        module.command("command1")


def test_callback_is_recorded(module):
    module.callback("action1", role=Role.ADMIN)(handler)
    assert module.callbacks[0].action == "action1"
    assert module.callbacks[0].role == Role.ADMIN


def test_callback_cannot_be_declared_twice(module):
    module.callback("action1")(handler)
    with pytest.raises(ValueError):
        module.callback("action1")


def test_callback_rejects_a_bad_action(module):
    with pytest.raises(ValueError):
        module.callback("Action1")


def test_callback_rejects_a_name_that_leaves_no_room(module):
    long_module = Module(name="m" * 40)
    with pytest.raises(ValueError):
        long_module.callback("a" * 30)


def test_callback_data(module):
    module.callback("action1")(handler)
    assert module.callback_data("action1") == "module1:action1"
    assert module.callback_data("action1", 42) == "module1:action1:42"


def test_matcher_records_priority_and_order(module):
    def predicate(_text):
        return True

    module.match(predicate, priority=10)(handler)
    module.match(predicate)(handler)
    assert [matcher.priority for matcher in module.matchers] == [10, 0]
    assert [matcher.order for matcher in module.matchers] == [0, 1]
    assert module.matchers[0].predicate is predicate
    assert not module.matchers[0].is_personal
    module.match(predicate, is_personal=True)(handler)
    assert module.matchers[2].is_personal


def test_matchers_may_repeat(module):
    module.match(lambda text: True)(handler)
    module.match(lambda text: True)(handler)
    assert len(module.matchers) == 2


def test_state_is_recorded(module):
    module.state("view1", role=Role.ADMIN)(handler)
    assert module.states[0].name == "view1"
    assert module.states[0].role == Role.ADMIN


def test_state_cannot_be_declared_twice(module):
    module.state("view1")(handler)
    with pytest.raises(ValueError):
        module.state("view1")


def test_job_is_recorded(module):
    module.job(interval=60)(handler)
    assert module.jobs[0].name == "handler"
    assert module.jobs[0].interval == 60


def test_job_can_be_named(module):
    module.job(interval=60, name="job1")(handler)
    assert module.jobs[0].name == "job1"


def test_job_interval_must_be_positive(module):
    for interval in [0, -1]:
        with pytest.raises(ValueError):
            module.job(interval=interval)


def test_view_is_recorded(module):
    module.view("view1")(handler)
    assert [view.name for view in module.views] == ["view1"]


def test_view_cannot_be_declared_twice(module):
    module.view("view1")(handler)
    with pytest.raises(ValueError):
        module.view("view1")


def test_a_view_has_no_parent_and_adds_nothing_to_the_heading_by_default(module):
    module.view("view1")(lambda ctx: None)
    declared = module.views[0]
    assert (declared.parent, declared.title) == ("", "")


def test_a_view_can_name_its_parent_and_its_title(module):
    module.view("menu")(lambda ctx: None)
    module.view("users", parent="menu", title="users_title")(lambda ctx: None)
    declared = module.views[1]
    assert (declared.parent, declared.title) == ("menu", "users_title")


def test_a_view_cannot_be_its_own_parent(module):
    with pytest.raises(ValueError) as error:
        module.view("view1", parent="view1")(lambda ctx: None)
    assert "its own parent" in str(error.value)


def test_the_parent_of_an_unknown_view_is_nothing(module):
    assert module.parent_of("nope") == ""


def test_a_branch_runs_from_the_root_down(module):
    module.view("menu")(lambda ctx: None)
    module.view("users", parent="menu")(lambda ctx: None)
    module.view("user", parent="users")(lambda ctx: None)
    assert [view.name for view in module.branch("user")] == ["menu", "users", "user"]


def test_a_branch_of_a_root_is_only_itself(module):
    module.view("menu")(lambda ctx: None)
    assert [view.name for view in module.branch("menu")] == ["menu"]


def test_a_branch_of_an_unknown_view_is_empty(module):
    assert module.branch("nope") == []


def test_a_branch_does_not_hang_on_a_loop(module):
    module.view("one", parent="two")(lambda ctx: None)
    module.view("two", parent="one")(lambda ctx: None)
    assert [view.name for view in module.branch("one")] == ["two", "one"]


def test_an_action_is_recorded_with_its_tool_name(module):
    decorated = module.action("action1", parameters={'parameter1': str, 'parameter2': int}, is_confirmed=True)(handler)
    action = module.actions[0]
    assert decorated is handler
    assert (action.name, action.tool, action.handler) == ("action1", "module1_action1", handler)
    assert action.parameters == {'parameter1': str, 'parameter2': int}
    assert (action.description, action.key("parameter1")) == ("actions.action1", "parameters.parameter1")
    assert action.role == Role.GUEST and action.is_confirmed
    assert action.schema(lambda key: "about " + key) == {
        'type': "object", 'required': ["parameter1", "parameter2"],
        'properties': {'parameter1': {'type': "string", 'description': "about parameters.parameter1"},
                       'parameter2': {'type': "integer", 'description': "about parameters.parameter2"}}}


def test_an_action_can_take_lists_and_lists_of_things(module):
    module.action("action1", parameters={'numbers': [int], 'items': [{'text': str, 'tags': [str]}]},
                  optional=["numbers"], is_step=True)(handler)
    action = module.actions[0]
    assert action.is_step and action.names == ["numbers", "items", "text", "tags"]
    found = action.schema(lambda key: key)
    assert found['required'] == ["items"]
    assert found['properties']['numbers'] == {'type': "array", 'items': {'type': "integer"},
                                              'description': "parameters.numbers"}
    assert found['properties']['items']['items'] == {
        'type': "object", 'required': ["text", "tags"],
        'properties': {'text': {'type': "string", 'description': "parameters.text"},
                       'tags': {'type': "array", 'items': {'type': "string"}, 'description': "parameters.tags"}}}


def test_an_action_runs_without_asking_by_default(module):
    module.action("action1")(handler)
    assert module.actions[0].parameters == {} and not module.actions[0].is_confirmed
    assert module.actions[0].optional == ()


def test_only_a_declared_parameter_can_be_optional(module):
    module.action("action1", parameters={'parameter1': str}, optional=["parameter1"])(handler)
    assert module.actions[0].optional == ("parameter1",)
    with pytest.raises(ValueError):
        module.action("action2", parameters={'parameter1': str}, optional=["parameter2"])


@pytest.mark.parametrize("parameters", [{'Wrong': str}, {'parameter1': list}, {'parameter1': dict}, {'parameter1': []},
                                        {'parameter1': [str, int]}, {'parameter1': [{}]},
                                        {'parameter1': [{'Wrong': str}]}])
def test_an_action_takes_only_simple_parameters(module, parameters):
    with pytest.raises(ValueError):
        module.action("action1", parameters=parameters)


@pytest.mark.parametrize("parameter", ["user", "user_id", "other_user"])
def test_an_action_cannot_reach_another_user(module, parameter):
    with pytest.raises(ValueError):
        module.action("action1", parameters={parameter: int})
    with pytest.raises(ValueError):
        module.action("action1", parameters={'items': [{parameter: int}]})
    module.action("action2", parameters={'username_hint': str})(handler)


def test_an_action_name_and_its_uniqueness_are_checked(module):
    module.action("action1")(handler)
    with pytest.raises(ValueError):
        module.action("action1")
    with pytest.raises(ValueError):
        module.action("Action-2")


def test_the_context_is_declared_once(module):
    module.context()(handler)
    assert module.summary is handler
    with pytest.raises(ValueError):
        module.context()


def test_outcomes_say_what_happened():
    assert Outcome.done([1]) == Outcome("done", [1])
    shown = View("b")
    assert Outcome.done("a", view=shown).view is shown and Outcome.ask("a", str, view=shown).view is shown
    assert Outcome.refused("problem1") == Outcome("refused", "problem1")
    asked = Outcome.ask("question1", lambda: "done1")
    assert (asked.status, asked.result, not_none(asked.then)()) == ("asking", "question1", "done1")


def test_an_action_that_runs_on_its_own_requires_nothing(module):
    module.action("action1", parameters={'number': int}, optional=["number"], when=bool)(handler)
    assert module.actions[0].when is bool
    with pytest.raises(ValueError):
        module.action("action2", parameters={'number': int}, when=bool)


def test_a_reader_of_files_is_recorded(module):
    assert module.file(".txt", ".md")(handler) is handler
    assert module.readers == [Reader((".txt", ".md"), handler)]


@pytest.mark.parametrize("endings", [(), ("txt",), (".TXT",), (".txt", "")])
def test_a_wrong_ending_is_refused(module, endings):
    with pytest.raises(ValueError):
        module.file(*endings)


def test_an_exposed_function_is_recorded(module):
    module.expose("profile")(handler)
    module.expose("save", is_writing=True)(handler)
    assert module.exposed == {'profile': Exposed(handler), 'save': Exposed(handler, True)}


def test_an_exposed_name_is_checked_and_unique(module):
    with pytest.raises(ValueError):
        module.expose("Profile")
    module.expose("profile")(handler)
    with pytest.raises(ValueError):
        module.expose("profile")


def test_partners_are_what_is_required_and_then_what_is_used():
    module = Module(name="module1", requires=["module2"], uses=["module3", "module2"])
    assert module.partners == ["module2", "module3"]
