import datetime
import os
import re
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TextIO

from core import paths
from core.utils import without_addresses, without_secrets

line_length = 146
keep_days = 30
name_pattern = re.compile(r"log_\d{4}-\d{2}-\d{2}.*\.log")
stamp_pattern = re.compile(r" \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ")
entry_end = "|" + "=" * (line_length - 2) + "|"
files_lock = threading.Lock()


def print_entry(info: str, detail: str = "") -> None:
    lines = [datetime.datetime.now().strftime(" %Y-%m-%d %H:%M:%S "),
             " " + "-" * (line_length - 2) + " ",
             " " + without_secrets(info) + " "]
    if detail and detail.isascii():
        lines.append(" - '" + without_addresses(without_secrets(" ".join(detail.split()))) + "' ")
    print("\n".join([*lines, entry_end, ""]), end="")


def print_log(info: str) -> None:
    print_entry(info)


def print_error(info: str, detail: str = "") -> None:
    print_entry("ERROR: " + info, detail)


def log_files() -> list[str]:
    if not os.path.isdir(paths.log_dir):
        return []
    names: list[str] = os.listdir(paths.log_dir)
    return [paths.log_file(name) for name in sorted(names) if name_pattern.fullmatch(name)]


def remove_old() -> None:
    oldest = datetime.date.today() - datetime.timedelta(days=keep_days)
    for path in log_files():
        if os.path.basename(path) >= "log_" + oldest.isoformat():
            continue
        try:
            os.remove(path)
        except OSError:
            continue


def entries(text: str) -> Iterator[str]:
    entry = ""
    for line in text.splitlines(keepends=True):
        if stamp_pattern.fullmatch(line.rstrip("\r\n")) and entry:
            yield entry
            entry = ""
        entry += line
        if line.startswith(entry_end):
            yield entry
            entry = ""
    if entry:
        yield entry


def drop_entries(path: str, named: re.Pattern[str]) -> None:
    with open(path, 'r+', encoding='utf8', errors='surrogateescape', newline="") as f:
        text = f.read()
        kept = "".join(entry for entry in entries(text) if not named.search(stamp_pattern.sub("", entry)))
        if kept != text:
            f.seek(0)
            f.write(kept)
            f.truncate()


def forget(user_id: int) -> None:
    named = re.compile(r"(?<!\d)" + str(user_id) + r"(?!\d)")
    failed = []
    with files_lock:
        for path in log_files():
            try:
                drop_entries(path, named)
            except OSError as error:
                failed.append(os.path.basename(path) + " - " + type(error).__name__)
    for problem in failed:
        print_error("Could not clean " + problem + ".")


def print_banner(bot_name: str, is_started: bool) -> None:
    if is_started:
        print('\r', end='')
        print("|" + "=" * (line_length - 2) + "|")
    print("|" + "+" * (line_length - 2) + "|")
    text = bot_name + (" has been started." if is_started else " has been stopped.")
    print(text.center(line_length, ' '))
    print("|" + "+" * (line_length - 2) + "|")
    print("|" + "=" * (line_length - 2) + "|")


def loading_frame(dots: int) -> str:
    text = 'Loading'.center(line_length - 2, ' ')
    left, right = text.split('Loading')
    if dots > 0:
        return '|' + left + 'Loading' + '.' * dots + right[:-dots] + '|'
    return '|' + left + 'Loading' + right + '|'


class LoadingString:
    def __init__(self) -> None:
        self._dots = 0
        self._is_running = True
        self._terminal = sys.__stdout__
        self._show(loading_frame(0))

    def _show(self, frame: str) -> None:
        if self._terminal is None:
            return
        self._terminal.write(frame + '\r')
        self._terminal.flush()

    def __str__(self) -> str:
        if self._dots >= 4:
            self._dots = 0
        frame = loading_frame(self._dots)
        self._dots += 1
        return frame

    def run(self) -> None:
        while self._is_running:
            self._show(str(self))
            time.sleep(0.5)

    def stop(self) -> None:
        self._is_running = False


class Logger:
    def __init__(self, path: str | None = None) -> None:
        self.lock = files_lock
        self.terminal = sys.stdout
        self._held: list[str] | None = None
        self._is_daily = path is None
        self._day = datetime.date.today()
        self.file = self._open(path or self._name())

    @staticmethod
    def _name() -> str:
        return paths.log_file(datetime.datetime.now().strftime("log_%Y-%m-%d_%H-%M-%S.log"))

    def _open(self, path: str) -> TextIO:
        paths.make_dir(os.path.dirname(path))
        if self._is_daily:
            remove_old()
        return open(path, 'a', buffering=1, encoding='utf8')

    def _turn_page(self) -> None:
        if not self._is_daily or self._day == datetime.date.today():
            return
        self._day = datetime.date.today()
        self.file.close()
        self.file = self._open(self._name())

    def hold(self) -> None:
        with self.lock:
            self._held = []

    def release(self) -> None:
        with self.lock:
            held, self._held = self._held, None
        for text in held or []:
            self.write(text)

    @contextmanager
    def direct(self):
        with self.lock:
            held, self._held = self._held, None
        try:
            yield
        finally:
            with self.lock:
                self._held = held

    def write(self, text: str) -> None:
        with self.lock:
            if self._held is not None:
                self._held.append(text)
                return
            self.terminal.write(text)
            if not self.file.closed:
                self._turn_page()
                self.file.write(text)

    def flush(self) -> None:
        self.terminal.flush()
        if not self.file.closed:
            self.file.flush()

    def close(self) -> None:
        self.release()
        with self.lock:
            if sys.stdout is self:
                sys.stdout = self.terminal
            if not self.file.closed:
                self.file.close()
