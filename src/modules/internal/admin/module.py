import os
import signal

from core.api import AdvancedCtx, Button, Module, Role, View, bold, escape, labelled, italic
from core import paths
from core.loader import discover
from core.log import log_files

module = Module(name="admin", place=60, notifications="notifications_label",
                icons={'name': "🛠️", 'title': "🛠️", 'notifications_label': "📢", 'previous': "⬅️", 'next': "➡️",
                       'users': "🙋", 'users_list': "📋", 'users_search': "🔍", 'users_forward': "↪️", 'user_role': "🎖️",
                       'user_wipe': "🗑️", 'statistics': "📊", 'announcement': "📢", 'alerts': "🔔", 'modules': "🧩",
                       'bot': "🤖", 'bot_log': "📃", 'bot_backup': "💾",
                       'bot_restart': "🔄", 'user_access': "🔑", 'default_access': "🚪"},
                endings={'users_search_missing': "😞", 'users_forward_text': "😁", 'users_forward_missing': "😐",
                         'role_done': "✅", 'wipe_done': "✅", 'announcement_done': "✅", 'alerts_done': "✅",
                         'modules_done': "✅", 'bot_backup_done': "✅", 'bot_backup_failed': "💔"})

page_size = 8
log_lines = 30
date_format = "%Y-%m-%d %H:%M"
alerts_key = "alerts"
manageable_roles = [Role.BANNED, Role.GUEST, Role.ADMIN]
allowed_mark = "✅"
refused_mark = "❌"


@module.command("admin", role=Role.ADMIN)
def command_admin(ctx: AdvancedCtx) -> View:
    return menu(ctx)


@module.view("menu")
def menu(ctx: AdvancedCtx) -> View:
    return View(text=ctx.t("menu") + ":",
                buttons=[Button(ctx.t("users"), "users"),
                         Button(ctx.t("statistics"), "statistics"),
                         Button(ctx.t("announcement"), "announcement"),
                         Button(ctx.t("alerts"), "alerts"),
                         Button(ctx.t("modules"), "modules"),
                         Button(ctx.t("default_access"), "defaults"),
                         Button(ctx.t("bot"), "bot")])


# ----- users -----

@module.callback("users", role=Role.ADMIN)
def open_users(ctx: AdvancedCtx) -> View:
    return users(ctx)


@module.view("users", parent="menu", title="users")
def users(ctx: AdvancedCtx) -> View:
    return View(text=ctx.t("users_menu") + ":",
                buttons=[Button(ctx.t("users_list"), "list", 0),
                         Button(ctx.t("users_search"), "search"),
                         Button(ctx.t("users_forward"), "forward")])


@module.callback("list", role=Role.ADMIN)
def open_list(ctx: AdvancedCtx) -> View:
    return listing(ctx)


@module.view("list", parent="users", title="users_list")
def listing(ctx: AdvancedCtx) -> View:
    page = int(ctx.arguments[0]) if ctx.arguments and ctx.arguments[0].isdigit() else 0
    people = ctx.users.get_all()
    pages = max(1, -(-len(people) // page_size))
    page = min(page, pages - 1)
    shown = people[page * page_size:(page + 1) * page_size]
    buttons = [Button(escape(label(row)), "user", row['id']) for row in shown]
    if pages > 1:
        buttons.append(Button(ctx.t("previous"), "list", max(0, page - 1)))
        buttons.append(Button(ctx.t("next"), "list", min(pages - 1, page + 1)))
    return View(text=ctx.t("users_list_text", page=str(page + 1), pages=str(pages), total=str(len(people))) + ":",
                buttons=buttons, argument=str(page), columns=1 if pages == 1 else 2)


def label(row) -> str:
    return (row['first_name'] or "?") + " (" + str(row['id']) + ")"


@module.callback("search", role=Role.ADMIN)
def open_search(ctx: AdvancedCtx) -> View:
    return search(ctx)


@module.view("search", parent="users", title="users_search")
def search(ctx: AdvancedCtx) -> View:
    return View(text=ctx.t("users_search_text"))


@module.state("search", role=Role.ADMIN)
def found_by_id(ctx: AdvancedCtx) -> View:
    if not ctx.text.strip().isdigit() or not ctx.users.exists(int(ctx.text.strip())):
        return ctx.retry(ctx.t("users_search_missing"))
    return details(ctx, int(ctx.text.strip()))


@module.callback("forward", role=Role.ADMIN)
def open_forward(ctx: AdvancedCtx) -> View:
    return forward(ctx)


@module.view("forward", parent="users", title="users_forward")
def forward(ctx: AdvancedCtx) -> View:
    return View(text=ctx.t("users_forward_text"))


@module.state("forward", role=Role.ADMIN)
def found_by_forward(ctx: AdvancedCtx) -> View:
    sender = ctx.forwarded_from
    if sender is None:
        return ctx.retry(ctx.t("users_forward_missing"))
    return details(ctx, sender)


@module.callback("user", role=Role.ADMIN)
def open_details(ctx: AdvancedCtx) -> View:
    return details(ctx)


@module.view("user", parent="users")
def details(ctx: AdvancedCtx, user_id: int = 0) -> View:
    user_id = user_id or wanted_id(ctx)
    row = ctx.users.get(user_id)
    if row is None:
        return View(text=ctx.t("users_search_missing"))
    role = Role.from_value(row['role'])
    return View(
        text=bold(label(row)) + "\n" + "\n".join([
            labelled(ctx.t("labels.username"), "@" + (row['username'] or "?")),
            labelled(ctx.t("labels.rank"), ctx.t("core:" + role.key)),
            labelled(ctx.t("labels.agreement"), ctx.t("has_consent" if row['has_consent'] else "no_consent")),
            labelled(ctx.t("labels.language"), ctx.language_of(user_id)),
            labelled(ctx.t("labels.created"), row['created_at']),
            labelled(ctx.t("labels.seen"), row['seen_at'])]),
        buttons=[Button(ctx.t("user_role"), "role", user_id),
                 Button(ctx.t("user_access"), "access", user_id),
                 Button(ctx.t("user_wipe"), "wipe", user_id)],
        argument=str(user_id))


def guarded(ctx: AdvancedCtx) -> list[Module]:
    return [found for found in ctx.registry.modules() if found.is_guarded]


def title_of(ctx: AdvancedCtx, found: Module) -> str:
    return ctx.t(found.name + ":" + found.title)


@module.callback("access", role=Role.ADMIN)
def open_access(ctx: AdvancedCtx) -> View:
    return access(ctx)


@module.view("access", parent="user", title="user_access")
def access(ctx: AdvancedCtx, user_id: int = 0) -> View:
    user_id = user_id or wanted_id(ctx)
    role = ctx.users.get_role(user_id)
    if role >= Role.ADMIN:
        return View(text=ctx.t("access_admin"), argument=str(user_id))
    buttons = [Button(title_of(ctx, found) + " " + (allowed_mark if ctx.access.is_allowed(user_id, found.name, role)
                                                    else refused_mark), "access_set", user_id, found.name)
               for found in guarded(ctx)]
    return View(text=ctx.t("access_text"), buttons=buttons, argument=str(user_id))


@module.callback("access_set", role=Role.ADMIN)
def set_access(ctx: AdvancedCtx) -> View:
    if len(ctx.arguments) < 2 or not ctx.arguments[0].isdigit():
        return View(ctx.t("core:not_working_buttons"), heading=None)
    user_id, name = int(ctx.arguments[0]), ctx.arguments[1]
    found = next((one for one in guarded(ctx) if one.name == name), None)
    role = ctx.users.get_role(user_id)
    if found is None or role >= Role.ADMIN or not ctx.users.exists(user_id):
        return View(ctx.t("core:not_working_buttons"), heading=None)
    is_allowed = not ctx.access.is_allowed(user_id, name, role)
    ctx.access.allow(user_id, name, is_allowed)
    ctx.log("Access to '" + name + "' " + ("granted to " if is_allowed else "taken from ") + str(user_id))
    if is_allowed:
        ctx.notify(user_id, ctx.text_for(user_id, "core:access.granted",
                                         module=ctx.text_for(user_id, name + ":" + found.title)))
    return access(ctx, user_id)


@module.callback("defaults", role=Role.ADMIN)
def open_defaults(ctx: AdvancedCtx) -> View:
    return defaults(ctx)


@module.view("defaults", parent="menu", title="default_access")
def defaults(ctx: AdvancedCtx) -> View:
    chosen = ctx.access.defaults()
    return View(text=ctx.t("defaults_text"),
                buttons=[Button(title_of(ctx, found) + " " + (allowed_mark if found.name in chosen else refused_mark),
                                "defaults_set", found.name) for found in guarded(ctx)])


@module.callback("defaults_set", role=Role.ADMIN)
def set_default(ctx: AdvancedCtx) -> View:
    name = ctx.arguments[0] if ctx.arguments else ""
    if name not in [found.name for found in guarded(ctx)]:
        return View(ctx.t("core:not_working_buttons"), heading=None)
    is_default = name not in ctx.access.defaults()
    ctx.access.set_default(name, is_default)
    ctx.log("Module '" + name + "' " + ("added to" if is_default else "taken off") + " the default access")
    return defaults(ctx)


def wanted_id(ctx: AdvancedCtx) -> int:
    return int(ctx.arguments[0]) if ctx.arguments and ctx.arguments[0].isdigit() else 0


@module.callback("role", role=Role.ADMIN)
def open_role(ctx: AdvancedCtx) -> View:
    return role_picker(ctx)


@module.view("role", parent="user", title="user_role")
def role_picker(ctx: AdvancedCtx) -> View:
    user_id = wanted_id(ctx)
    current = ctx.users.get_role(user_id)
    return View(text=ctx.t("role_text", role=italic(ctx.t("core:" + current.key))) + ":",
                buttons=[Button(ctx.t("core:" + role.key), "role_set", user_id, int(role))
                         for role in manageable_roles if role != current],
                argument=str(user_id))


@module.callback("role_set", role=Role.ADMIN)
def choose_role(ctx: AdvancedCtx) -> View:
    user_id, role = wanted_change(ctx)
    if role is None:
        return View(ctx.t("core:not_working_buttons"), heading=None)
    if role > ctx.users.get_role(user_id):
        return apply_role(ctx, user_id, role)
    return View(text=ctx.t("role_confirm", role=italic(ctx.t("core:" + role.key))),
                buttons=[Button(ctx.t("core:yes_button"), "role_confirmed", user_id, int(role))])


@module.callback("role_confirmed", role=Role.ADMIN)
def confirm_role(ctx: AdvancedCtx) -> View:
    user_id, role = wanted_change(ctx)
    if role is None:
        return View(ctx.t("core:not_working_buttons"), heading=None)
    return apply_role(ctx, user_id, role)


def wanted_change(ctx: AdvancedCtx) -> tuple[int, Role | None]:
    if len(ctx.arguments) < 2 or not ctx.arguments[0].isdigit():
        return 0, None
    user_id = int(ctx.arguments[0])
    role = Role.from_value(ctx.arguments[1])
    return user_id, role if str(int(role)) == ctx.arguments[1] else None


def apply_role(ctx: AdvancedCtx, user_id: int, role: Role) -> View:
    ctx.close_screen()
    ctx.users.set_role(user_id, role)
    ctx.log("Role of " + str(user_id) + " changed to " + role.name)
    ctx.notify(user_id, labelled(ctx.text_for(user_id, "role_changed"), ctx.text_for(user_id, "core:" + role.key)))
    return View(text=ctx.t("role_done", role=italic(ctx.t("core:" + role.key))))


@module.callback("wipe", role=Role.ADMIN)
def open_wipe(ctx: AdvancedCtx) -> View:
    return wipe(ctx)


@module.view("wipe", parent="user", title="user_wipe")
def wipe(ctx: AdvancedCtx) -> View:
    user_id = wanted_id(ctx)
    return View(text=ctx.t("wipe_text"),
                buttons=[Button(ctx.t("core:yes_button"), "wipe_confirmed", user_id)],
                argument=str(user_id))


@module.callback("wipe_confirmed", role=Role.ADMIN)
def confirm_wipe(ctx: AdvancedCtx) -> View:
    user_id = wanted_id(ctx)
    ctx.forget(user_id)
    ctx.close_screen()
    return View(text=ctx.t("wipe_done"))


# ----- statistics -----

@module.callback("statistics", role=Role.ADMIN)
def open_statistics(ctx: AdvancedCtx) -> View:
    return statistics(ctx)


@module.view("statistics", parent="menu", title="statistics")
def statistics(ctx: AdvancedCtx) -> View:
    counts = ctx.users.count_by_role()
    people = [labelled(ctx.t("core:" + role.key), counts.get(role, 0)) for role in reversed(manageable_roles)]
    facts = [labelled(ctx.t("labels.total"), sum(counts.values())),
             labelled(ctx.t("labels.consent"), ctx.users.count_with_consent()),
             labelled(ctx.t("labels.modules"), len(ctx.registry.names())),
             labelled(ctx.t("labels.version"), ctx.version),
             labelled(ctx.t("labels.uptime"), uptime_text(ctx))]
    return View(text="\n".join(people) + "\n\n" + "\n".join(facts))


def uptime_text(ctx: AdvancedCtx) -> str:
    seconds = int(ctx.uptime.total_seconds())
    return (str(seconds // 86400) + "d " + str(seconds // 3600 % 24) + "h "
            + str(seconds // 60 % 60) + "m")


# ----- announcement -----

@module.callback("announcement", role=Role.ADMIN)
def open_announcement(ctx: AdvancedCtx) -> View:
    return announcement(ctx)


@module.view("announcement", parent="menu", title="announcement")
def announcement(ctx: AdvancedCtx) -> View:
    return View(text=ctx.t("announcement_text"))


@module.state("announcement", role=Role.ADMIN, is_background=True)
def send_announcement(ctx: AdvancedCtx) -> View:
    reached = 0
    for row in ctx.users.get_all():
        if row['id'] == ctx.user.id or ctx.notifications.is_blocked(row['id']):
            continue
        if ctx.notify(row['id'], View(ctx.text, parse_mode=None)):
            reached += 1
    ctx.log("Announcement sent to " + str(reached) + " users")
    ctx.close_screen()
    return View(text=ctx.t("announcement_done", reached=italic(reached)))


# ----- alerts -----

@module.callback("alerts", role=Role.ADMIN)
def open_alerts(ctx: AdvancedCtx) -> View:
    return alerts(ctx)


@module.view("alerts", parent="menu", title="alerts")
def alerts(ctx: AdvancedCtx) -> View:
    is_on = ctx.settings.has_admin_alerts(ctx.user.id)
    return View(text=ctx.t("alerts_text", state=ctx.t("turned_on" if is_on else "turned_off")),
                buttons=[Button(ctx.t("core:yes_button"), "alerts_set", "1"),
                         Button(ctx.t("core:no_button"), "alerts_set", "0")],
                columns=2)


@module.callback("alerts_set", role=Role.ADMIN)
def set_alerts(ctx: AdvancedCtx) -> View:
    is_on = bool(ctx.arguments) and ctx.arguments[0] == "1"
    ctx.settings.set_admin_alerts(ctx.user.id, is_on)
    ctx.log("New user alerts turned " + ("on" if is_on else "off"))
    ctx.close_screen()
    return View(text=ctx.t("alerts_done", state=ctx.t("turned_on" if is_on else "turned_off")))


# ----- modules -----

@module.callback("modules", role=Role.ADMIN)
def open_modules(ctx: AdvancedCtx) -> View:
    return modules(ctx)


@module.view("modules", parent="menu", title="modules")
def modules(ctx: AdvancedCtx) -> View:
    found = discover(paths.external_modules_dir)
    buttons = [Button(("✅ " if ctx.config.is_module_enabled(name) else "❌ ") + name,
                      "module_toggle", name) for name in found]
    return View(text=(ctx.t("modules_text") + ":") if found else ctx.t("modules_none"), buttons=buttons)


@module.callback("module_toggle", role=Role.ADMIN)
def toggle_module(ctx: AdvancedCtx) -> View:
    name = ctx.arguments[0] if ctx.arguments else ""
    if name not in discover(paths.external_modules_dir):
        return View(ctx.t("core:not_working_buttons"), heading=None)
    wanted = not ctx.config.is_module_enabled(name)
    ctx.config.set_module_enabled(name, wanted)
    ctx.log("Module '" + name + "' turned " + ("on" if wanted else "off"))
    ctx.close_screen()
    return View(text=ctx.t("modules_done", module=italic(name), state=ctx.t("turned_on" if wanted else "turned_off")),
                buttons=[Button(ctx.t("bot_restart"), "restart")])


# ----- bot -----

@module.callback("bot", role=Role.ADMIN)
def open_bot(ctx: AdvancedCtx) -> View:
    return bot_menu(ctx)


@module.view("bot", parent="menu", title="bot")
def bot_menu(ctx: AdvancedCtx) -> View:
    return View(text=labelled(ctx.t("labels.version"), ctx.version) + "\n"
                + labelled(ctx.t("labels.uptime"), uptime_text(ctx)),
                buttons=[Button(ctx.t("bot_log"), "log"),
                         Button(ctx.t("bot_backup"), "backup"),
                         Button(ctx.t("bot_restart"), "restart")])


@module.callback("log", role=Role.ADMIN)
def open_log(ctx: AdvancedCtx) -> View:
    return log(ctx)


@module.view("log", parent="bot", title="bot_log")
def log(ctx: AdvancedCtx) -> View:
    tail = read_log()
    return View(text="<pre>" + escape(tail) + "</pre>" if tail else ctx.t("bot_log_none"))


def stop_process() -> None:
    os.kill(os.getpid(), signal.SIGINT)


def read_log() -> str:
    lines: list[str] = []
    for path in reversed(log_files()):
        with open(path, encoding='utf8', errors='replace') as f:
            lines = f.readlines()[-(log_lines - len(lines)):] + lines
        if len(lines) >= log_lines:
            break
    return "".join(lines).strip()


@module.callback("backup", role=Role.ADMIN)
def open_backup(ctx: AdvancedCtx) -> View:
    return backup(ctx)


@module.view("backup", parent="bot", title="bot_backup")
def backup(ctx: AdvancedCtx) -> View:
    last = ctx.backups.last()
    text = labelled(ctx.t("labels.last_backup"), last.strftime(date_format)) if last else ctx.t("bot_backup_none")
    return View(text=text + "\n" + labelled(ctx.t("labels.backups"), len(ctx.backups.names())) + "\n\n"
                + ctx.t("bot_backup_text"),
                buttons=[Button(ctx.t("bot_backup_make"), "backup_make")])


@module.callback("backup_make", role=Role.ADMIN, is_background=True)
def make_backup(ctx: AdvancedCtx) -> View:
    ctx.close_screen()
    try:
        ctx.backups.make()
    except Exception as error:
        ctx.error("Could not make a backup - " + type(error).__name__, str(error))
        return View(text=ctx.t("bot_backup_failed"))
    ctx.log("Backup asked for")
    return View(text=ctx.t("bot_backup_done"))


@module.callback("restart", role=Role.ADMIN)
def open_restart(ctx: AdvancedCtx) -> View:
    return restart(ctx)


@module.view("restart", parent="bot", title="bot_restart")
def restart(ctx: AdvancedCtx) -> View:
    return View(text=ctx.t("bot_restart_text"),
                buttons=[Button(ctx.t("core:yes_button"), "restart_confirmed")])


@module.callback("restart_confirmed", role=Role.ADMIN)
def confirm_restart(ctx: AdvancedCtx) -> None:
    ctx.close_screen()
    ctx.reply(View(text=ctx.t("bot_restart_done")))
    ctx.log("Restart requested")
    stop_process()
