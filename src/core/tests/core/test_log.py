import datetime
import sys

import pytest

from core import log, utils
from core.testing import printed


def test_print_log_frames_the_info(capsys):
    log.print_log("Something happened.")
    out = printed(capsys)
    assert "Something happened." in out
    assert out.rstrip().endswith("|" + "=" * (log.line_length - 2) + "|")


def test_print_error_includes_an_ascii_detail(capsys):
    log.print_error("It failed.", "No such host")
    assert "'No such host'" in printed(capsys)


def test_print_error_skips_a_non_ascii_detail(capsys):
    log.print_error("It failed.", "zażółć gęślą jaźń")
    assert "zażółć" not in printed(capsys)


def test_print_error_prefixes(capsys):
    log.print_error("Module error - TikTok.")
    assert "ERROR: Module error - TikTok." in printed(capsys)


def test_print_banner(capsys):
    log.print_banner("Bot", True)
    assert "Bot has been started." in printed(capsys)
    log.print_banner("Bot", False)
    assert "Bot has been stopped." in printed(capsys)


def test_loading_frame_has_constant_width():
    assert all(len(log.loading_frame(dots)) == log.line_length for dots in range(4))


def test_loading_string_cycles_dots():
    loading = log.LoadingString()
    frames = [str(loading) for _ in range(5)]
    assert frames[0] == frames[4]
    assert frames[1] != frames[0]


def test_loading_string_stops():
    loading = log.LoadingString()
    loading.stop()
    loading.run()


def test_logger_writes_to_file_and_terminal(tmp_path, capsys):
    path = tmp_path / "out.log"
    logger = log.Logger(str(path))
    logger.write("hello\n")
    logger.flush()
    logger.close()
    assert path.read_text() == "hello\n"
    assert printed(capsys).endswith("hello\n")


def test_logger_names_its_own_file(tmp_path, monkeypatch):
    monkeypatch.setattr(log.paths, "log_dir", str(tmp_path))
    logger = log.Logger()
    logger.write("value1")
    logger.close()
    written = list(tmp_path.glob("log_*.log"))
    assert len(written) == 1
    assert written[0].read_text() == "value1"


def test_closing_puts_the_terminal_back(tmp_path, monkeypatch):
    monkeypatch.setattr(log.paths, "log_dir", str(tmp_path))
    terminal = sys.stdout
    logger = log.Logger()
    sys.stdout = logger
    logger.close()
    assert sys.stdout is terminal


def test_writing_after_closing_reaches_the_terminal_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(log.paths, "log_dir", str(tmp_path))
    logger = log.Logger()
    logger.close()
    logger.write("text1")
    logger.flush()
    assert "text1" in printed(capsys)


def test_closing_twice_is_harmless(tmp_path, monkeypatch):
    monkeypatch.setattr(log.paths, "log_dir", str(tmp_path))
    logger = log.Logger()
    logger.close()
    logger.close()


def make_logger(tmp_path, monkeypatch):
    monkeypatch.setattr(log.paths, "log_dir", str(tmp_path))
    return log.Logger()


def test_what_is_held_waits_for_the_release(tmp_path, monkeypatch, capsys):
    logger = make_logger(tmp_path, monkeypatch)
    logger.hold()
    logger.write("first")
    logger.write("second")
    assert printed(capsys) == ""
    logger.release()
    assert printed(capsys) == "firstsecond"


def test_a_direct_write_jumps_the_queue(tmp_path, monkeypatch, capsys):
    logger = make_logger(tmp_path, monkeypatch)
    logger.hold()
    logger.write("queued")
    with logger.direct():
        logger.write("banner")
    logger.release()
    assert printed(capsys) == "bannerqueued"


def test_holding_carries_on_after_a_direct_write(tmp_path, monkeypatch, capsys):
    logger = make_logger(tmp_path, monkeypatch)
    logger.hold()
    with logger.direct():
        logger.write("banner")
    logger.write("still queued")
    assert printed(capsys) == "banner"
    logger.release()
    assert printed(capsys) == "still queued"


def test_nothing_is_lost_when_the_logger_closes_while_holding(tmp_path, monkeypatch, capsys):
    logger = make_logger(tmp_path, monkeypatch)
    logger.hold()
    logger.write("queued")
    logger.close()
    assert "queued" in printed(capsys)
    assert list(tmp_path.glob("log_*.log"))[0].read_text() == "queued"


def test_writing_without_holding_goes_straight_out(tmp_path, monkeypatch, capsys):
    logger = make_logger(tmp_path, monkeypatch)
    logger.write("now")
    assert printed(capsys) == "now"


def test_the_file_carries_the_lines_before_the_logger_closes(tmp_path, monkeypatch):
    logger = make_logger(tmp_path, monkeypatch)
    logger.write("line one\n")
    logger.write("line two\n")
    written = list(tmp_path.glob("log_*.log"))[0]
    assert written.read_text() == "line one\nline two\n"
    logger.close()


def test_released_lines_reach_the_file_at_once(tmp_path, monkeypatch):
    logger = make_logger(tmp_path, monkeypatch)
    logger.hold()
    logger.write("queued\n")
    written = list(tmp_path.glob("log_*.log"))[0]
    assert written.read_text() == ""
    logger.release()
    assert written.read_text() == "queued\n"
    logger.close()


pretend_token = "1234567890:" + "x" * 35


def test_a_token_never_reaches_the_log(capsys):
    log.print_error("Could not notify the admin - ConnectionError.",
                    "HTTPSConnectionPool(host='api.telegram.org', port=443): Max retries "
                    "exceeded with url: /bot" + pretend_token + "/sendMessage?chat_id=1")
    out = printed(capsys)
    assert pretend_token not in out
    assert "with url: /bot<hidden>/sendMessage'" in out


def test_the_path_of_an_address_never_reaches_the_log(capsys):
    log.print_error("Could not open a page - ConnectionError.",
                    "Max retries exceeded with url: /my/path?query=words (Caused by NewConnectionError('refused'))")
    out = printed(capsys)
    assert "my/path" not in out and "words" not in out and "Caused by" in out


def test_a_bare_token_never_reaches_the_log(capsys):
    log.print_error("Polling stopped - ApiException.",
                    "A request to the Telegram API was unsuccessful. Token is " + pretend_token)
    out = printed(capsys)
    assert pretend_token not in out
    assert "Token is <hidden>" in out


def test_a_configured_secret_never_reaches_the_log(capsys, monkeypatch):
    monkeypatch.setattr(utils, "secrets", set())
    utils.keep_secret(["invented-key", "short"])
    log.print_error("It failed.", "Bearer invented-key is short")
    assert "'Bearer <hidden> is short'" in printed(capsys)


@pytest.mark.parametrize("address, left", [
    ("https://example.com/watch?v=1#part", "https://example.com"),
    ("https://me:word@example.com/", "https://example.com"),
    ("rtsp://example.com:554/live", "rtsp://example.com:554"), ("https://example.com?a=b@c", "https://example.com")])
def test_only_the_host_of_an_address_is_logged(capsys, address, left):
    log.print_error("It failed.", "Unsupported URL: " + address + " (caused by)")
    assert "'Unsupported URL: " + left + " (caused by)'" in printed(capsys)


def test_a_detail_cannot_pretend_to_be_an_entry(capsys):
    log.print_error("It failed.", "first\n 2026-01-01 10:00:00 \nsecond")
    assert "'first 2026-01-01 10:00:00 second'" in printed(capsys)


class Day(datetime.date):
    now = datetime.date(2026, 5, 31)

    @classmethod
    def today(cls):
        return cls.now


@pytest.fixture
def log_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(log.paths, "log_dir", str(tmp_path))
    return tmp_path


def test_old_files_are_removed_and_others_stay(log_dir, monkeypatch):
    monkeypatch.setattr(log.datetime, "date", Day)
    for name in ["log_2026-04-30_10-00-00.log", "log_2026-05-01_10-00-00.log", "notes.log", ".gitkeep"]:
        (log_dir / name).write_text("x")
    log.remove_old()
    assert sorted(path.name for path in log_dir.iterdir()) == [".gitkeep", "log_2026-05-01_10-00-00.log", "notes.log"]


def test_every_day_gets_its_own_file(log_dir, monkeypatch):
    names = iter(["log_2026-05-31_10-00-00.log", "log_2026-06-01_00-00-01.log"])
    monkeypatch.setattr(log.datetime, "date", Day)
    monkeypatch.setattr(log.Logger, "_name", staticmethod(lambda: str(log_dir / next(names))))
    (log_dir / "log_2026-05-01_10-00-00.log").write_text("old")
    logger = log.Logger()
    logger.write("today\n")
    monkeypatch.setattr(Day, "now", datetime.date(2026, 6, 1))
    logger.write("tomorrow\n")
    logger.write("later\n")
    logger.close()
    assert {path.name: path.read_text() for path in log_dir.iterdir()} == {
        "log_2026-05-31_10-00-00.log": "today\n", "log_2026-06-01_00-00-01.log": "tomorrow\nlater\n"}


old_entry = (" 2026-05-01 10:00:00 \n " + "-" * 144 + " \n Message: Ann (12). \n - 'my secret\nin two lines' \n"
             + log.entry_end + "\n")


def test_forgetting_removes_the_entries_of_one_person(log_dir, monkeypatch):
    logger = log.Logger()
    monkeypatch.setattr(sys, "stdout", logger)
    log.print_banner("Bot", True)
    log.print_log("Message (text): user 12.")
    log.print_log("Message (text): user 123.")
    log.print_log("Role of 12 changed to GUEST: user 5.")
    (log_dir / "log_2026-05-01_10-00-00.log").write_text(old_entry + old_entry.replace("(12)", "(34)"))
    monkeypatch.setattr(log, "keep_days", 100000)
    log.forget(12)
    log.print_log("After.")
    logger.close()
    old, current = [path.read_text() for path in sorted(log_dir.iterdir())]
    assert old == old_entry.replace("(12)", "(34)")
    assert "has been started" in current and "user 123." in current and "After." in current
    assert "user 12." not in current and "Role of 12" not in current


def test_a_file_that_cannot_be_cleaned_is_reported(log_dir, capsys, monkeypatch):
    def refuse(_path, _named):
        raise PermissionError("no")

    (log_dir / "log_2026-05-01_10-00-00.log").write_text(old_entry)
    monkeypatch.setattr(log, "drop_entries", refuse)
    log.forget(12)
    assert "ERROR: Could not clean log_2026-05-01_10-00-00.log - PermissionError." in printed(capsys)
