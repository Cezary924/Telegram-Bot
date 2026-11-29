import pytest
import requests

from core.context import AdvancedCtx, User
from core.roles import Role
from core.testing import make_message, not_none, printed
from core.version import Version
from modules.internal.about import module as about


@pytest.fixture
def known_version(app):
    app.services.version = Version("v1.2", 100)
    app.storage.settings.set_language(1, "en")
    return app


@pytest.fixture
def offline(monkeypatch):
    def refuse(_url):
        raise requests.ConnectionError("no network")

    monkeypatch.setattr(about, "fetch", refuse)


def use_published(monkeypatch, commits: int, tag: str = "v1.3"):
    monkeypatch.setattr(about, "published_commits", lambda ctx, release: commits)
    monkeypatch.setattr(about, "published_tag", lambda ctx: tag)


def test_the_module_is_loaded(app):
    assert "about" in app.registry.names()


def test_about_runs_in_the_background(app):
    _, command = app.registry.command("about")
    assert command.is_background


def test_about_shows_the_bot_details(known_version, monkeypatch):
    use_published(monkeypatch, 100)
    known_version.router.handle_message(make_message("/about"))
    known_version.router.wait_for_tasks()
    text = known_version.services.bot.last.text
    assert text.startswith("<b>ℹ️ About The Bot:</b>\n\n<b>DemoBot</b>\n")
    assert "Description: <i>Multifunctional Telegram Bot</i>" in text
    assert "Version: <i>v1.2 (100)</i>" in text
    assert "GitHub Repo: https://github.com/" in text
    assert "© <i>2023 - " in text


def test_about_reports_being_up_to_date(known_version, monkeypatch):
    use_published(monkeypatch, 100)
    known_version.router.handle_message(make_message("/about"))
    known_version.router.wait_for_tasks()
    assert "Version status: <i>Up-to-date 😊</i>" in known_version.services.bot.last.text


def test_commits_after_the_release_do_not_make_it_outdated(known_version, monkeypatch):
    monkeypatch.setattr(about, "fetch", github_with_commits_after_the_release)
    known_version.router.handle_message(make_message("/about"))
    known_version.router.wait_for_tasks()
    assert "Version status: <i>Up-to-date 😊</i>" in known_version.services.bot.last.text


def test_a_build_past_the_release_shows_how_far(known_version, monkeypatch):
    known_version.services.version = Version("v1.2", 102, ahead=2)
    use_published(monkeypatch, 100, "v1.2")
    known_version.router.handle_message(make_message("/about"))
    known_version.router.wait_for_tasks()
    text = known_version.services.bot.last.text
    assert "Version: <i>v1.2+2 (102)</i>" in text
    assert "Version status: <i>Beta (Stable v1.2 (100))</i>" in text


def test_about_reports_being_behind(known_version, monkeypatch):
    use_published(monkeypatch, 120, "v1.3")
    known_version.router.handle_message(make_message("/about"))
    known_version.router.wait_for_tasks()
    assert "Version status: <i>Outdated (Up-to-date v1.3 (120))</i>" in known_version.services.bot.last.text


def test_about_reports_being_ahead(known_version, monkeypatch):
    use_published(monkeypatch, 80, "v1.1")
    known_version.router.handle_message(make_message("/about"))
    known_version.router.wait_for_tasks()
    assert "Version status: <i>Beta (Stable v1.1 (80))</i>" in known_version.services.bot.last.text


def test_about_survives_a_missing_network(known_version, offline, capsys):
    known_version.router.handle_message(make_message("/about"))
    known_version.router.wait_for_tasks()
    text = known_version.services.bot.last.text
    assert "Version status: <i>Error. Please, try again later.</i>" in text
    assert "Version: <i>v1.2 (100)</i>" in text
    assert "Could not read the published version - ConnectionError in 'about': user 1." in printed(capsys)


def test_about_speaks_polish(known_version, monkeypatch):
    use_published(monkeypatch, 100)
    known_version.storage.settings.set_language(1, "pl")
    known_version.router.handle_message(make_message("/about"))
    known_version.router.wait_for_tasks()
    text = known_version.services.bot.last.text
    assert text.startswith("<b>ℹ️ Informacje o Bocie:</b>")
    assert "Wersja: <i>v1.2 (100)</i>" in text
    assert "Status wersji: <i>Aktualna 😊</i>" in text


def test_about_is_not_a_screen(known_version, monkeypatch):
    use_published(monkeypatch, 100)
    known_version.router.handle_message(make_message("/about"))
    known_version.router.wait_for_tasks()
    assert known_version.storage.navigation.current(1) is None


class Answer:
    def __init__(self, links=None, payload=None):
        self.links = links or {}
        self._payload = payload or {}

    def json(self):
        return self._payload


def github_with_commits_after_the_release(url: str):
    if url.endswith("/releases/latest"):
        return Answer(payload={'tag_name': "v1.2"})
    page = 100 if url.endswith("&sha=v1.2") else 102
    return Answer(links={'last': {'url': "https://api.github.com/repositories/1/commits?page=" + str(page)}})


def context_for(app) -> AdvancedCtx:
    person = User(1, "First", "Last", "username", Role.GUEST, "en", True)
    return AdvancedCtx(app.services, not_none(app.registry.get("about")), person)


def test_published_commits_reads_the_last_page_number(app, monkeypatch):
    link = "https://api.github.com/repositories/1/commits?per_page=1&page=851"
    monkeypatch.setattr(about, "fetch", lambda url: Answer(links={'last': {'url': link}}))
    assert about.published_commits(context_for(app), "v15.2") == 851


def test_published_commits_are_counted_up_to_the_release(app, monkeypatch):
    asked = []
    link = "https://api.github.com/repositories/1/commits?per_page=1&page=851"
    monkeypatch.setattr(about, "fetch", lambda url: asked.append(url) or Answer(links={'last': {'url': link}}))
    about.published_commits(context_for(app), "v15.2")
    assert asked == ["https://api.github.com/repos/someone/repo/commits?per_page=1&sha=v15.2"]


def test_published_tag_reads_the_release_name(app, monkeypatch):
    monkeypatch.setattr(about, "fetch", lambda url: Answer(payload={'tag_name': "v15.2"}))
    assert about.published_tag(context_for(app)) == "v15.2"


def test_the_api_url_is_built_from_the_config(app):
    assert about.api_url(context_for(app), "/commits") == "https://api.github.com/repos/someone/repo/commits"


def test_the_repository_url_is_built_from_the_config(app):
    assert about.repository_url(context_for(app)) == "https://github.com/someone/repo/"
