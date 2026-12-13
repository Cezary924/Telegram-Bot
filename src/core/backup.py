import os
import re
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from zipfile import ZIP_DEFLATED, ZipFile

from core import paths
from core.db.connection import Database
from core.log import print_log

stamp_format = "%Y-%m-%d_%H-%M-%S"
name_pattern = re.compile(r"(.+)_(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.zip")
config_names = ("config.yaml", "modules.yaml")
weekday = 6
hour = 4
keep_days = 31
keep_months = 11
files_lock = threading.Lock()


def moment_of(name: str) -> datetime:
    found = name_pattern.fullmatch(name)
    if found is None:
        raise ValueError("Not a backup: " + name)
    return datetime.strptime(found.group(2), stamp_format)


def wanted_at(now: datetime) -> datetime:
    day = now - timedelta(days=(now.weekday() - weekday) % 7)
    moment = day.replace(hour=hour, minute=0, second=0, microsecond=0)
    return moment if moment <= now else moment - timedelta(days=7)


def outdated(names: list[str], now: datetime) -> list[str]:
    found = []
    months = set()
    for name in sorted(names, reverse=True):
        moment = moment_of(name)
        month = moment.year * 12 + moment.month
        is_last = month not in months
        months.add(month)
        is_recent = now - moment <= timedelta(days=keep_days)
        if not is_recent and not (is_last and now.year * 12 + now.month - month <= keep_months):
            found.append(name)
    return found


def check_database(path: str) -> None:
    connection = sqlite3.connect(path)
    try:
        answer = connection.execute("PRAGMA integrity_check;").fetchone()[0]
    finally:
        connection.close()
    if answer != "ok":
        raise ValueError("The database is damaged: " + answer)


@contextmanager
def workspace():
    path = paths.make_dir(os.path.join(paths.temp_dir, "backup", uuid.uuid4().hex))
    try:
        yield path
    finally:
        paths.remove_dir(path)


def pack(folder: str, path: str) -> None:
    names: list[str] = os.listdir(folder)
    try:
        with ZipFile(path + ".part", "w", ZIP_DEFLATED) as archive:
            for name in sorted(names):
                archive.write(os.path.join(folder, name), name)
        os.replace(path + ".part", path)
    finally:
        if os.path.exists(path + ".part"):
            os.remove(path + ".part")


class Backups:
    def __init__(self, database: Database, database_file: str) -> None:
        self._database = database
        self._database_name = os.path.basename(database_file)
        self._prefix = os.path.splitext(self._database_name)[0].replace("bot", "backup")

    def names(self) -> list[str]:
        if not os.path.isdir(paths.backup_dir):
            return []
        names: list[str] = os.listdir(paths.backup_dir)
        return [name for name in sorted(names)
                if name_pattern.fullmatch(name) and name.rsplit("_", 2)[0] == self._prefix]

    def last(self) -> datetime | None:
        names = self.names()
        return moment_of(names[-1]) if names else None

    def is_due(self) -> bool:
        last = self.last()
        return last is None or last < wanted_at(datetime.now())

    def make(self) -> str:
        name = self._prefix + "_" + datetime.now().strftime(stamp_format) + ".zip"
        with files_lock, workspace() as folder:
            copy = os.path.join(folder, self._database_name)
            self._database.copy_to(copy)
            check_database(copy)
            for config_name in config_names:
                if os.path.isfile(paths.config_file(config_name)):
                    shutil.copyfile(paths.config_file(config_name), os.path.join(folder, config_name))
            paths.make_dir(paths.backup_dir)
            pack(folder, paths.backup_file(name))
            for old in outdated(self.names(), datetime.now()):
                os.remove(paths.backup_file(old))
        print_log("Backup made - " + name + ".")
        return name
