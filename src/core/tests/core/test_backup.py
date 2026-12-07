import os
import sqlite3
from datetime import datetime, timedelta
from zipfile import ZipFile

import pytest

from core import backup, paths
from core.backup import Backups, outdated, wanted_at
from core.db.storage import Storage


@pytest.fixture
def places(tmp_path, monkeypatch):
    for name in ("config", "db", "backup", "temp"):
        monkeypatch.setattr(paths, name + "_dir", str(tmp_path / name))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text("bot_name: Bot\n", encoding='utf8')
    (tmp_path / "config" / "tokens.yaml").write_text("telegram: 0:aaa\n", encoding='utf8')
    return tmp_path


@pytest.fixture
def stored(places):
    storage = Storage(paths.db_file("bot.db"))
    storage.users.save(12, "Ann", "Last", "ann")
    storage.users.save(34, "Bob", "Last", "bob")
    storage.module_state.set(12, "module1", "key1", "private words")
    yield storage
    storage.close()


@pytest.fixture
def backups(stored) -> Backups:
    return Backups(stored.database, paths.db_file("bot.db"))


def unpacked(name: str, folder) -> Storage:
    with ZipFile(paths.backup_file(name)) as archive:
        archive.extractall(folder)
    return Storage(str(folder / "bot.db"))


def named(moment: datetime) -> str:
    return "backup_" + moment.strftime(backup.stamp_format) + ".zip"


def test_a_backup_holds_the_database_and_the_configs_without_the_tokens(backups, places):
    name = backups.make()
    with ZipFile(paths.backup_file(name)) as archive:
        assert archive.namelist() == ["bot.db", "config.yaml"]
    copy = unpacked(name, places / "out")
    assert copy.module_state.get(12, "module1", "key1") == "private words"
    copy.close()
    assert backups.names() == [name] and os.listdir(places / "temp" / "backup") == []


def test_a_failed_backup_leaves_nothing_behind(backups, places, monkeypatch):
    def refuse(_archive, _path, _name):
        raise OSError("No space left on device")

    monkeypatch.setattr(backup.ZipFile, "write", refuse)
    with pytest.raises(OSError):
        backups.make()
    assert os.listdir(places / "backup") == [] and os.listdir(places / "temp" / "backup") == []


def test_a_damaged_copy_is_not_kept(backups, places, monkeypatch):
    def spoil(path: str) -> None:
        with open(path, "wb") as handle:
            handle.write(b"not a database" * 100)

    monkeypatch.setattr(backups._database, "copy_to", spoil)
    with pytest.raises(sqlite3.DatabaseError):
        backups.make()
    assert backups.names() == []


def test_the_backups_of_the_beta_are_kept_apart(backups, stored):
    beta = Backups(stored.database, paths.db_file("bot-beta.db"))
    beta.make()
    backups.make()
    assert [name.split("_")[0] for name in backups.names() + beta.names()] == ["backup", "backup-beta"]


@pytest.mark.parametrize("now, wanted", [
    (datetime(2026, 12, 13, 4, 0), datetime(2026, 12, 13, 4, 0)),
    (datetime(2026, 12, 13, 3, 59), datetime(2026, 12, 6, 4, 0)),
    (datetime(2026, 12, 19, 23, 0), datetime(2026, 12, 13, 4, 0)),
    (datetime(2026, 12, 14, 0, 0), datetime(2026, 12, 13, 4, 0))])
def test_a_backup_is_wanted_on_sunday_at_four(now, wanted):
    assert wanted_at(now) == wanted


def test_a_missed_backup_is_due_until_it_is_made(backups, places):
    assert backups.is_due()
    (places / "backup").mkdir()
    (places / "backup" / named(wanted_at(datetime.now()) - timedelta(seconds=1))).write_text("")
    assert backups.is_due()
    backups.make()
    assert not backups.is_due()


def test_the_last_month_stays_whole_and_the_eleven_before_keep_one_each():
    now = datetime(2026, 12, 27, 4, 0, 5)
    kept: list[str] = []
    for week in range(80, -1, -1):
        day = now - timedelta(weeks=week)
        kept.append(named(day))
        kept = [name for name in kept if name not in outdated(kept, day)]
    assert [name[7:17] for name in kept] == [
        "2026-01-25", "2026-02-22", "2026-03-29", "2026-04-26", "2026-05-31", "2026-06-28", "2026-07-26", "2026-08-30",
        "2026-09-27", "2026-10-25", "2026-11-29", "2026-12-06", "2026-12-13", "2026-12-20", "2026-12-27"]


def test_making_a_backup_removes_the_outdated_ones(backups, places):
    (places / "backup").mkdir()
    for name in ["backup_2020-01-05_04-00-00.zip", "backup-beta_2020-01-05_04-00-00.zip", "notes.zip"]:
        (places / "backup" / name).write_text("")
    name = backups.make()
    assert sorted(os.listdir(places / "backup")) == sorted([name, "backup-beta_2020-01-05_04-00-00.zip", "notes.zip"])
