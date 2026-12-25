from functools import lru_cache

import pytest

from core import i18n, paths, version
from core.app import App
from core.testing import FakeBot


@pytest.fixture(scope="session")
def git_asked_once():
    return lru_cache(maxsize=None)(version.run_git)


@pytest.fixture(scope="session")
def locales_read_once():
    return lru_cache(maxsize=None)(i18n.load_locale_file)


@pytest.fixture
def app(tmp_path, monkeypatch, git_asked_once, locales_read_once):
    """A Bot with every module loaded, an empty database and a fake Telegram."""
    monkeypatch.setattr(paths, "config_dir", str(tmp_path))
    monkeypatch.setattr(paths, "db_dir", str(tmp_path / "db"))
    monkeypatch.setattr(paths, "log_dir", str(tmp_path / "log"))
    monkeypatch.setattr(paths, "backup_dir", str(tmp_path / "backup"))
    monkeypatch.setattr(version, "run_git", git_asked_once)
    monkeypatch.setattr(i18n, "load_locale_file", locales_read_once)
    (tmp_path / "config.yaml").write_text(
        "bot_name: DemoBot\ngithub_username: someone\ngithub_repo: repo\ntelegram_username: someone\n",
        encoding='utf8')
    (tmp_path / "tokens.yaml").write_text("telegram: 0:aaa\n", encoding='utf8')
    application = App()
    application.services.bot = FakeBot()
    application.services.is_strict = True
    application.load_modules()
    application.storage.users.save(1, "First", "Last", "username")
    application.storage.users.set_consent(1, True)
    for module in application.registry.modules():
        if module.is_guarded:
            application.storage.access.allow(1, module.name, True)
    application.storage.settings.set_language(1, "en")
    yield application
    application.storage.close()


@pytest.fixture
def bot(app):
    """What the Bot sent, edited and deleted during the test."""
    return app.services.bot
