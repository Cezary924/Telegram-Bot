import pytest

from core.roles import Role
from core.testing import make_callback, make_message, printed
from modules.internal.admin import module as admin


@pytest.fixture
def boss(app):
    app.storage.users.set_role(1, Role.ADMIN)
    return app


def open_menu(app):
    app.router.handle_message(make_message("/admin"))


def press(app, data: str):
    app.router.handle_callback(make_callback(data, message_id=app.services.bot.last.message_id))


def add_people(app, count: int, role: Role = Role.GUEST) -> None:
    for number in range(2, 2 + count):
        app.storage.users.save(number, "Person" + str(number), "Last", "user" + str(number))
        app.storage.users.set_role(number, role)


def test_only_an_admin_may_open_the_menu(app, bot):
    open_menu(app)
    assert bot.last.text.startswith("Sorry, you cannot use this command")


def test_the_menu_lists_every_section(boss, bot):
    open_menu(boss)
    assert bot.last.text == "<b>🛠️ Admin:</b>\n\nSelect one of the following options:"
    assert [data for _, data in bot.last.buttons] == [
        "admin:users", "admin:statistics", "admin:announcement",
        "admin:alerts", "admin:modules", "admin:defaults", "admin:bot", "core:close"]


def test_the_user_list_pages_through_people(boss, bot):
    add_people(boss, 20)
    open_menu(boss)
    press(boss, "admin:users")
    press(boss, "admin:list:0")
    assert "Page 1 of 3, 21 users in total" in bot.last.text
    assert len([data for _, data in bot.last.buttons if data.startswith("admin:user:")]) == 8
    press(boss, "admin:list:1")
    assert "Page 2 of 3" in bot.last.text


def test_a_short_list_has_no_paging_buttons(boss, bot):
    add_people(boss, 2)
    open_menu(boss)
    press(boss, "admin:users")
    press(boss, "admin:list:0")
    assert "Page 1 of 1, 3 users in total" in bot.last.text
    assert not [data for _, data in bot.last.buttons if data.startswith("admin:list:")]


def test_searching_by_id_opens_the_user(boss, bot):
    add_people(boss, 1)
    open_menu(boss)
    press(boss, "admin:users")
    press(boss, "admin:search")
    boss.router.handle_message(make_message("2"))
    assert "Person2 (2)" in bot.last.text
    assert "Rank: <i>Guest</i>" in bot.last.text


def test_a_name_and_username_with_special_characters_are_shown_as_they_are(boss, bot):
    boss.storage.users.save(2, "<Eve> & *co*", "Last", "john_doe")
    open_menu(boss)
    press(boss, "admin:users")
    press(boss, "admin:search")
    boss.router.handle_message(make_message("2"))
    assert "<b>&lt;Eve&gt; &amp; *co* (2)</b>" in bot.last.text
    assert "<i>@john_doe</i>" in bot.last.text


def test_searching_for_somebody_who_is_not_there(boss, bot):
    open_menu(boss)
    press(boss, "admin:users")
    press(boss, "admin:search")
    boss.router.handle_message(make_message("999"))
    assert "has not been found" in bot.last.text


def test_searching_for_nonsense(boss, bot):
    open_menu(boss)
    press(boss, "admin:users")
    press(boss, "admin:search")
    boss.router.handle_message(make_message("not a number"))
    assert "has not been found" in bot.last.text


def test_a_search_that_found_nobody_asks_again(boss, bot):
    open_menu(boss)
    press(boss, "admin:users")
    press(boss, "admin:search")
    boss.router.handle_message(make_message("999"))
    assert "has not been found" in bot.last.text
    assert "Enter the User ID" in bot.last.text
    assert boss.storage.navigation.current(1)['view'] == "search"


def test_a_forwarded_message_reveals_the_sender(boss, bot):
    add_people(boss, 1)
    open_menu(boss)
    press(boss, "admin:users")
    press(boss, "admin:forward")
    boss.router.handle_message(make_message("hello", forward_from=2))
    assert "Person2 (2)" in bot.last.text


def test_a_forward_from_a_hidden_account_says_so(boss, bot):
    open_menu(boss)
    press(boss, "admin:users")
    press(boss, "admin:forward")
    boss.router.handle_message(make_message("hello", is_forwarded=True))
    assert "hides their account" in bot.last.text


def test_promoting_takes_effect_at_once(boss, bot):
    add_people(boss, 1, Role.GUEST)
    open_menu(boss)
    press(boss, "admin:user:2")
    press(boss, "admin:role:2")
    press(boss, "admin:role_set:2:1")
    assert boss.storage.users.get_role(2) == Role.ADMIN
    assert "The rank has been changed to <i>Admin</i>" in bot.last.text


def test_the_user_is_told_about_the_new_rank(boss, bot):
    add_people(boss, 1, Role.GUEST)
    boss.storage.settings.set_language(2, "pl")
    open_menu(boss)
    press(boss, "admin:user:2")
    press(boss, "admin:role:2")
    screen = bot.last.message_id
    bot.clear()
    boss.router.handle_callback(make_callback("admin:role_set:2:1", message_id=screen))
    told = [message for message in bot.sent if message.chat_id == 2]
    assert told and told[0].text == "Zmieniono Twoją rangę na: <i>Admin</i>"


def test_lowering_the_rank_asks_first(boss, bot):
    add_people(boss, 1, Role.ADMIN)
    open_menu(boss)
    press(boss, "admin:user:2")
    press(boss, "admin:role:2")
    press(boss, "admin:role_set:2:0")
    assert "Are you sure you want to lower the rank" in bot.last.text
    assert boss.storage.users.get_role(2) == Role.ADMIN
    press(boss, "admin:role_confirmed:2:0")
    assert boss.storage.users.get_role(2) == Role.GUEST


def test_banning_asks_first(boss, bot):
    add_people(boss, 1)
    open_menu(boss)
    press(boss, "admin:user:2")
    press(boss, "admin:role:2")
    press(boss, "admin:role_set:2:-1")
    assert "Are you sure" in bot.last.text
    press(boss, "admin:role_confirmed:2:-1")
    assert boss.storage.users.get_role(2) == Role.BANNED


def test_the_current_rank_is_not_offered_again(boss, bot):
    add_people(boss, 1)
    open_menu(boss)
    press(boss, "admin:user:2")
    press(boss, "admin:role:2")
    assert "admin:role_set:2:0" not in [data for _, data in bot.last.buttons]
    assert len([data for _, data in bot.last.buttons if "role_set" in data]) == 2


def test_the_rank_that_is_gone_cannot_be_given(boss, bot):
    add_people(boss, 1)
    open_menu(boss)
    press(boss, "admin:role_set:2:2")
    assert bot.last.text == "Sorry, this button does not work anymore... 😥"
    assert boss.storage.users.get_role(2) == Role.GUEST


def test_deleting_a_user_asks_first(boss, bot):
    add_people(boss, 1)
    open_menu(boss)
    press(boss, "admin:user:2")
    press(boss, "admin:wipe:2")
    assert "cannot be undone" in bot.last.text
    assert boss.storage.users.exists(2)
    press(boss, "admin:wipe_confirmed:2")
    assert not boss.storage.users.exists(2)
    assert "has been deleted" in bot.last.text


def test_deleting_a_user_cleans_the_log(boss, bot, tmp_path, monkeypatch):
    monkeypatch.setattr(admin.paths, "log_dir", str(tmp_path))
    written = tmp_path / "log_2026-01-01.log"
    written.write_text(" 2026-01-01 10:00:00 \n Message (text): user 2. \n", encoding='utf8')
    add_people(boss, 1)
    open_menu(boss)
    press(boss, "admin:wipe_confirmed:2")
    assert written.read_text(encoding='utf8') == ""


def test_statistics_count_everyone(boss, bot):
    add_people(boss, 3)
    add_people(boss, 0)
    boss.storage.users.set_consent(2, True)
    open_menu(boss)
    press(boss, "admin:statistics")
    assert "Guest: <i>3</i>" in bot.last.text
    assert "User:" not in bot.last.text
    assert "Admin: <i>1</i>" in bot.last.text
    assert "Users in total: <i>4</i>" in bot.last.text
    assert "With the agreement: <i>2</i>" in bot.last.text
    assert "Running for: <i>0d 0h 0m</i>" in bot.last.text


def test_an_announcement_goes_past_somebody_who_blocked_the_bot(boss, bot):
    add_people(boss, 3)
    sending = bot.send_message

    def send_message(chat_id, *arguments, **values):
        if chat_id == 2:
            raise RuntimeError("Forbidden: bot was blocked by the user")
        return sending(chat_id, *arguments, **values)

    bot.send_message = send_message
    open_menu(boss)
    press(boss, "admin:announcement")
    bot.clear()
    boss.router.handle_message(make_message("The Bot will rest tonight"))
    boss.router.wait_for_tasks()
    assert [message.chat_id for message in bot.sent if message.chat_id != 1] == [3, 4]
    assert "reached <i>2</i> users" in bot.last.text


def test_an_announcement_reaches_the_others(boss, bot):
    add_people(boss, 3)
    boss.storage.settings.set_notifications(3, False)
    boss.storage.notifications.set_blocked(4, True)
    open_menu(boss)
    press(boss, "admin:announcement")
    bot.clear()
    boss.router.handle_message(make_message("The Bot will rest tonight"))
    boss.router.wait_for_tasks()
    reached = [(message.chat_id, message.is_silent) for message in bot.sent if message.chat_id != 1]
    assert reached == [(2, False), (3, True)]
    assert bot.sent[0].text == "The Bot will rest tonight"
    assert "reached <i>2</i> users" in bot.last.text


def test_alerts_can_be_turned_off(boss, bot):
    open_menu(boss)
    press(boss, "admin:alerts")
    assert "Alerts about new Users are turned on" in bot.last.text
    press(boss, "admin:alerts_set:0")
    assert not boss.storage.settings.has_admin_alerts(1)
    assert "are now turned off" in bot.last.text


def test_the_bot_screen_shows_the_version(boss, bot):
    open_menu(boss)
    press(boss, "admin:bot")
    assert "Version: <i>" in bot.last.text
    assert [data for _, data in bot.last.buttons] == ["admin:log", "admin:backup", "admin:restart",
                                                      "core:back", "core:home", "core:close"]


def test_a_former_admin_cannot_step_back_into_the_menu(boss, bot):
    open_menu(boss)
    press(boss, "admin:users")
    boss.storage.users.set_role(1, Role.GUEST)
    press(boss, "core:back")
    assert bot.last.text.startswith("Sorry, you cannot use this command")
    assert boss.storage.navigation.current(1) is None


def test_the_log_screen_reads_the_newest_file(boss, bot, tmp_path, monkeypatch):
    monkeypatch.setattr(admin.paths, "log_dir", str(tmp_path))
    (tmp_path / "log_2026-01-01.log").write_text("".join(str(one) + "\n" for one in range(100)), encoding='utf8')
    (tmp_path / "log_2026-01-02.log").write_text("<a href='x'>one</a>\n<oops> & two\n", encoding='utf8')
    open_menu(boss)
    press(boss, "admin:bot")
    press(boss, "admin:log")
    assert "<pre>72\n73\n" in bot.last.text
    assert bot.last.text.endswith("99\n&lt;a href='x'&gt;one&lt;/a&gt;\n&lt;oops&gt; &amp; two</pre>")


def test_the_log_screen_survives_an_empty_directory(boss, bot, tmp_path, monkeypatch):
    monkeypatch.setattr(admin.paths, "log_dir", str(tmp_path))
    open_menu(boss)
    press(boss, "admin:bot")
    press(boss, "admin:log")
    assert bot.last.text.endswith("There is nothing in the log yet.")


def test_a_backup_is_made_on_demand(boss, bot):
    open_menu(boss)
    press(boss, "admin:bot")
    press(boss, "admin:backup")
    assert "There is no backup yet\nBackups: <i>0</i>" in bot.last.text
    press(boss, "admin:backup_make")
    boss.router.wait_for_tasks()
    assert bot.last.text.endswith("The backup has been made ✅")
    open_menu(boss)
    press(boss, "admin:bot")
    press(boss, "admin:backup")
    assert "Last backup: <i>" in bot.last.text and "Backups: <i>1</i>" in bot.last.text


def test_a_backup_that_fails_says_so(boss, bot, monkeypatch, capsys):
    def refuse(_backups):
        raise OSError("No space left on device")

    monkeypatch.setattr("core.backup.Backups.make", refuse)
    open_menu(boss)
    press(boss, "admin:backup_make")
    boss.router.wait_for_tasks()
    assert bot.last.text.endswith("The backup could not be made, the log says why 💔")
    assert "Could not make a backup - OSError in 'admin': user 1." in printed(capsys)


def test_restarting_asks_first(boss, bot, monkeypatch):
    stopped = []
    monkeypatch.setattr(admin, "stop_process", lambda: stopped.append(True))
    open_menu(boss)
    press(boss, "admin:bot")
    press(boss, "admin:restart")
    assert "Are you sure you want to restart" in bot.last.text
    assert not stopped
    press(boss, "admin:restart_confirmed")
    assert stopped == [True]
    assert "restarting" in bot.last.text


def test_going_back_walks_up_the_whole_tree(boss, bot):
    open_menu(boss)
    press(boss, "admin:users")
    press(boss, "admin:list:0")
    assert boss.storage.navigation.current(1) is not None
    press(boss, "core:back")
    assert bot.last.text.startswith("<b>🛠️ Admin &gt; 🙋 Users:</b>")
    press(boss, "core:back")
    assert bot.last.text.startswith("<b>🛠️ Admin:</b>")
    press(boss, "core:back")
    assert bot.last.text == "The menu has been closed"


guarded_modules = ["downloader", "llm", "documents", "reminder", "counter", "saleseeker", "bodytracker", "bmi",
                   "calories", "foodtracker", "drinktracker", "breathalyser", "calculator", "topspotifyartist",
                   "crystalball"]


def access_toggles(bot) -> list[str]:
    return [text for text, data in bot.last.buttons if data.startswith("admin:access_set:")]


def open_access(app, user_id: int = 2):
    open_menu(app)
    press(app, "admin:users")
    app.router.handle_callback(make_callback("admin:user:" + str(user_id), message_id=app.services.bot.last.message_id))
    press(app, "admin:access:" + str(user_id))


def test_the_ranks_on_offer_are_banned_guest_and_admin(boss, bot):
    add_people(boss, 1, Role.GUEST)
    open_menu(boss)
    press(boss, "admin:users")
    boss.router.handle_callback(make_callback("admin:user:2", message_id=bot.last.message_id))
    press(boss, "admin:role:2")
    assert [data.split(":")[-1] for _, data in bot.last.buttons if data.startswith("admin:role_set")] == [
        str(int(Role.BANNED)), str(int(Role.ADMIN))]


def test_the_access_screen_lists_every_guarded_module(boss, bot):
    add_people(boss, 1, Role.GUEST)
    open_access(boss)
    assert [data.split(":")[-1] for _, data in bot.last.buttons if data.startswith("admin:access_set")] == \
        guarded_modules
    assert all(text.endswith("❌") for text in access_toggles(bot))


def test_a_module_is_given_in_place_and_the_person_is_told(boss, bot):
    add_people(boss, 1, Role.GUEST)
    open_access(boss)
    screen = bot.last.message_id
    press(boss, "admin:access_set:2:reminder")
    assert bot.last.message_id == screen
    assert "🔔 Reminders ✅" in access_toggles(bot)
    assert boss.storage.access.is_allowed(2, "reminder", Role.GUEST)
    assert any(message.chat_id == 2 and "now have access" in message.text for message in bot.sent)


def test_a_module_is_taken_away_on_the_second_tap(boss, bot):
    add_people(boss, 1, Role.GUEST)
    open_access(boss)
    press(boss, "admin:access_set:2:reminder")
    press(boss, "admin:access_set:2:reminder")
    assert not boss.storage.access.is_allowed(2, "reminder", Role.GUEST)


def test_an_admin_needs_no_access_screen(boss, bot):
    add_people(boss, 1, Role.ADMIN)
    open_access(boss)
    assert "An Administrator can use every module" in bot.last.text
    assert access_toggles(bot) == []


@pytest.mark.parametrize("data", ["admin:access_set:2:help", "admin:access_set:2:nowhere",
                                  "admin:access_set:x:reminder", "admin:access_set:99:reminder",
                                  "admin:access_set:1:reminder"])
def test_a_broken_or_pointless_access_change_is_refused(boss, bot, data):
    add_people(boss, 1, Role.GUEST)
    open_menu(boss)
    press(boss, data)
    assert bot.last.text == "Sorry, this button does not work anymore... 😥"
    assert not boss.storage.access.is_allowed(2, "reminder", Role.GUEST)


def test_a_non_admin_cannot_change_access(app, bot):
    add_people(app, 1, Role.GUEST)
    app.router.handle_callback(make_callback("admin:access_set:2:reminder"))
    assert not app.storage.access.is_allowed(2, "reminder", Role.GUEST)


def test_the_default_list_starts_empty_and_toggles_in_place(boss, bot):
    open_menu(boss)
    press(boss, "admin:defaults")
    assert all(text.endswith("❌") for text, data in bot.last.buttons if data.startswith("admin:defaults_set"))
    press(boss, "admin:defaults_set:crystalball")
    assert boss.storage.access.defaults() == {"crystalball"}
    press(boss, "admin:defaults_set:crystalball")
    assert boss.storage.access.defaults() == set()


def test_only_a_guarded_module_goes_on_the_default_list(boss, bot):
    open_menu(boss)
    press(boss, "admin:defaults_set:help")
    assert boss.storage.access.defaults() == set()
