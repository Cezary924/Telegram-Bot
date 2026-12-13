import threading
from collections.abc import Iterator

import pytest

from core.db.connection import Database


@pytest.fixture
def database() -> Iterator[Database]:
    found = Database(":memory:")
    found.execute("CREATE TABLE notes (text TEXT NOT NULL);")
    yield found
    found.close()


def notes(database: Database) -> list[str]:
    return [row['text'] for row in database.query_all("SELECT text FROM notes;")]


def write(database: Database, text: str) -> None:
    database.execute("INSERT INTO notes (text) VALUES (?);", (text,))


def test_what_is_written_together_is_saved_whole(database):
    with database.together():
        write(database, "a")
        with database.together():
            write(database, "b")
        assert notes(database) == ["a", "b"]
    assert notes(database) == ["a", "b"]


def test_a_failure_takes_back_everything_written_together(database):
    write(database, "a")
    with pytest.raises(RuntimeError):
        with database.together():
            write(database, "b")
            with database.together():
                write(database, "c")
            raise RuntimeError("stopped")
    write(database, "d")
    assert notes(database) == ["a", "d"]


def test_other_threads_wait_until_the_writing_together_ends(database):
    other = threading.Thread(target=write, args=(database, "other"))
    with pytest.raises(RuntimeError):
        with database.together():
            write(database, "a")
            other.start()
            other.join(0.1)
            assert other.is_alive()
            raise RuntimeError("stopped")
    other.join()
    assert notes(database) == ["other"]
