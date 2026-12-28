import json
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from barklog import cli
from barklog import config as configuration
from barklog import digest as module
from barklog.config import Config, ConfigError
from barklog.digest import DigestSender, day_bounds, digest
from barklog.events import Bout
from barklog.notify import Notifier
from barklog.store import Store

DAY = date(2026, 12, 26)
MORNING = datetime(2026, 12, 27, 8, 0)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path


@pytest.fixture
def store():
    store = Store(Config().database)
    yield store
    store.close()


@pytest.fixture
def server():
    """Answers each POST with the next of `replies`, then 200. None hangs up without a word."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            httpd.received.append((self.path, body))
            httpd.got_one.set()
            reply = httpd.replies.pop(0) if httpd.replies else 200
            if reply:
                self.send_response(reply)
                self.end_headers()

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    httpd.received, httpd.replies, httpd.got_one = [], [], threading.Event()
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def at(hour, minute=0, day=DAY):
    return datetime(day.year, day.month, day.day, hour, minute).timestamp()


def listen(store, start, end):
    store.touch_session(store.start_session(start), end)


def text(store, day=DAY, now=MORNING):
    return digest(store, day, now)["text"]


def sender(server, at="08:00", hook=False, howling=False):
    config = Config()
    config.sounds.howling = howling
    base = f"http://127.0.0.1:{server.server_port}"
    config.notify.ntfy_url = f"{base}/topic"
    config.notify.webhook_url = f"{base}/hook" if hook else ""
    config.notify.digest_at = at
    return DigestSender(config, Notifier(config))


def test_a_day_with_barks(store):
    listen(store, *day_bounds(DAY))
    store.add_bout(Bout(at(9, 12), at(9, 12) + 2, 0.7))
    store.add_bout(Bout(at(13, 20), at(13, 24), 0.9, 38))
    store.add_bout(Bout(at(16, 47), at(16, 47) + 40, 0.8, 6))
    assert text(store) == "Sat 26 Dec: Barked 3×, longest 4 min at 13:20, quiet otherwise."


def test_one_bark(store):
    listen(store, *day_bounds(DAY))
    store.add_bout(Bout(at(9, 12), at(9, 12) + 2, 0.7))
    assert text(store) == "Sat 26 Dec: Barked once, for 2 s at 09:12, quiet otherwise."


def test_a_quiet_day_and_a_day_not_listened_to(store):
    assert text(store) == "Sat 26 Dec: Not listening, so no data."
    listen(store, *day_bounds(DAY))
    assert text(store) == "Sat 26 Dec: Quiet all day."


def test_gaps_are_never_called_quiet(store):
    listen(store, at(0), at(10))
    listen(store, at(12, 10), day_bounds(DAY)[1])
    missed = "but not listening for 2 h 10 min."
    assert text(store) == f"Sat 26 Dec: Quiet while listening, {missed}"
    store.add_bout(Bout(at(13, 20), at(13, 24), 0.9))
    assert text(store) == f"Sat 26 Dec: Barked once, for 4 min at 13:20, {missed}"


def test_other_sounds_are_named_and_never_counted_as_barks(store):
    listen(store, at(0), at(10))
    howl = Bout(at(9, 12), at(9, 12) + 5, 0.7, kind="howling")
    store.add_bout(howl)
    heard = "Also heard: howling once."
    missed = "but not listening for 14 h 0 min"
    assert text(store) == f"Sat 26 Dec: No barking, {missed}. {heard}"
    assert text(store, now=datetime(2026, 12, 26, 10)) == f"Sat 26 Dec: No barking so far. {heard}"
    listen(store, at(10), day_bounds(DAY)[1])
    store.add_bout(Bout(at(13, 20), at(13, 24), 0.9))
    store.add_bout(Bout(at(14), at(14) + 2, 0.9, kind="breaking_glass"))
    store.add_bout(Bout(at(15), at(15) + 5, 0.9, kind="howling"))
    heard = "Also heard: breaking glass once, howling 2×."
    assert text(store) == f"Sat 26 Dec: Barked once, for 4 min at 13:20. {heard}"
    facts = digest(store, DAY, MORNING)
    assert (facts["bouts"], facts["other_sounds"]["howling"]) == (1, {"bouts": 2, "total_s": 10.0})


def test_a_sound_turned_off_is_no_longer_sent(store, server):
    listen(store, *day_bounds(DAY))
    for kind in ("doorbell", "howling"):
        store.add_bout(Bout(at(9, 12), at(9, 12) + 5, 0.7, kind=kind))
    sending = sender(server, hook=True, howling=True)
    assert sending.send_due(store, MORNING)
    (_, text), (_, facts) = server.received
    assert text.decode() == "Sat 26 Dec: No barking. Also heard: howling once."
    assert list(json.loads(facts)["other_sounds"]) == ["howling"]


def test_a_restart_is_not_a_gap(store):
    listen(store, at(0), at(10))
    listen(store, at(10) + 40, day_bounds(DAY)[1])
    assert text(store) == "Sat 26 Dec: Quiet all day."


def test_barking_over_midnight_counts_on_both_days(store):
    midnight = day_bounds(DAY)[1]
    listen(store, midnight - 86400, midnight + 86400)
    store.add_bout(Bout(midnight - 600, midnight + 1800, 0.9))
    assert text(store).endswith("Barked once, for 10 min at 23:50, quiet otherwise.")
    sunday = text(store, DAY + timedelta(days=1), datetime(2026, 12, 28, 8))
    assert sunday.endswith("Barked once, for 30 min at 00:00, quiet otherwise.")


def test_a_fraction_of_a_second_after_midnight_is_not_zero(store):
    listen(store, *day_bounds(DAY))
    store.add_bout(Bout(at(0) - 2, at(0) + 0.25, 0.9))
    assert "Barked once, for under 1 s at 00:00" in text(store)


def test_a_bout_can_start_more_than_a_day_before_the_digest(store):
    listen(store, *day_bounds(DAY))
    start = at(0, day=DAY - timedelta(days=2))
    store.add_bout(Bout(start, at(12), 0.9))
    store.add_bout(Bout(start, at(1), 0.7, kind="howling"))
    facts = digest(store, DAY, MORNING)
    assert (facts["bouts"], facts["total_s"]) == (1, 12 * 3600)
    assert facts["other_sounds"] == {"howling": {"bouts": 1, "total_s": 3600}}


def test_today_so_far_does_not_count_the_rest_of_the_day_as_a_gap(store):
    listen(store, at(0), at(15))
    assert text(store, now=datetime(2026, 12, 26, 15)) == "Sat 26 Dec: Quiet so far."


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="Windows cannot switch time zone here")
@pytest.mark.parametrize(("day", "hours"), [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25)])
def test_days_when_the_clocks_change(store, monkeypatch, day, hours):
    monkeypatch.setenv("TZ", "Europe/Helsinki")
    time.tzset()
    try:
        since, until = day_bounds(day)
        listen(store, since, until)
        store.add_bout(Bout(at(13, 20, day), at(13, 24, day), 0.9))
        facts = digest(store, day, datetime(2026, 12, 27))
        assert (facts["listened_s"], facts["not_listened_s"]) == (hours * 3600, 0)
        assert facts["text"].endswith("Barked once, for 4 min at 13:20, quiet otherwise.")
    finally:
        monkeypatch.undo()
        time.tzset()


def test_command_shows_yesterday_or_another_day(store, capsys):
    yesterday = date.today() - timedelta(days=1)
    listen(store, *day_bounds(yesterday))
    listen(store, *day_bounds(DAY - timedelta(days=300)))
    assert cli.main(["digest"]) == 0
    assert capsys.readouterr().out == f"{yesterday:%a %d %b}: Quiet all day.\n"
    assert cli.main(["digest", "--day", "2026-03-01"]) == 0
    assert capsys.readouterr().out == "Sun 01 Mar: Quiet all day.\n"


def test_command_gives_the_same_facts_as_json(store, capsys):
    listen(store, at(0), at(12))
    store.add_bout(Bout(at(9), at(9) + 2, 0.7))
    store.add_bout(Bout(at(11), at(11) + 60, 0.7))
    assert cli.main(["digest", "--day", "2026-12-26", "--json"]) == 0
    facts = json.loads(capsys.readouterr().out)
    assert datetime.fromisoformat(facts.pop("longest_start")).timestamp() == at(11)
    assert datetime.fromisoformat(facts.pop("until")).timestamp() == day_bounds(DAY)[1]
    assert facts == {
        "day": "2026-12-26",
        "bouts": 2,
        "total_s": 62.0,
        "longest_s": 60.0,
        "other_sounds": {},
        "listened_s": 12 * 3600,
        "not_listened_s": 12 * 3600,
        "text": "Sat 26 Dec: Barked 2×, longest 1 min at 11:00, but not listening for 12 h 0 min.",
    }


@pytest.mark.parametrize("day", ["yesterday", "26.12.2026", "0001-01-01"])
def test_command_refuses_what_is_not_a_day(day, capsys):
    with pytest.raises(SystemExit):
        cli.main(["digest", "--day", day])
    assert "is not a day like" in capsys.readouterr().err


def test_command_refuses_a_day_to_come(capsys):
    assert cli.main(["digest", "--day", "9999-12-31"]) == 1
    assert "has not happened yet" in capsys.readouterr().err


def test_sent_once_at_the_set_time_also_after_a_restart(server, store):
    listen(store, *day_bounds(DAY))
    first = sender(server, hook=True)
    first.send_due(store, datetime(2026, 12, 27, 7, 59))
    assert server.received == []
    first.send_due(store, MORNING)
    first.send_due(store, MORNING + timedelta(minutes=1))
    sender(server, hook=True).send_due(store, datetime(2026, 12, 27, 15, 0))
    (ntfy_path, message), (hook_path, body) = server.received
    assert (ntfy_path, message) == ("/topic", b"Sat 26 Dec: Quiet all day.")
    data = json.loads(body)
    assert (hook_path, data["event"], data["day"]) == ("/hook", "digest", "2026-12-26")
    first.send_due(store, MORNING + timedelta(days=1))
    assert server.received[2][1] == b"Sun 27 Dec: Not listening, so no data."


def test_sent_late_if_nothing_ran_at_the_set_time(server, store):
    sender(server).send_due(store, datetime(2026, 12, 27, 22, 30))
    assert len(server.received) == 1


def test_a_clock_set_back_does_not_send_again(server, store):
    digests = sender(server)
    for now in (MORNING, MORNING + timedelta(days=1), MORNING):
        digests.send_due(store, now)
    assert len(server.received) == 2


def test_midnight_waits_until_yesterday_is_in_the_log(server, store):
    digests = sender(server, at="00:00")
    digests.send_due(store, datetime(2026, 12, 27, 0, 0, 30))
    assert server.received == []
    digests.send_due(store, datetime(2026, 12, 27, 0, 1))
    assert len(server.received) == 1


@pytest.mark.parametrize("reply", [404, 429, 503])
def test_a_refusal_is_tried_again_only_where_it_failed(server, store, reply):
    server.replies = [200, reply]
    digests = sender(server, hook=True)
    assert digests.send_due(store, MORNING) is False
    assert digests.send_due(store, MORNING + timedelta(minutes=1)) is True
    assert [path for path, _ in server.received] == ["/topic", "/hook", "/hook"]


@pytest.mark.parametrize("reply", [None, 301, 302, 303, 500, 502, 504])
def test_not_sent_again_when_it_may_have_arrived(server, store, reply, caplog):
    server.replies = [reply]
    digests = sender(server)
    assert digests.send_due(store, MORNING) is True
    sender(server).send_due(store, MORNING + timedelta(minutes=1))
    assert len(server.received) == 1
    assert "may have arrived" in caplog.text and "topic" not in caplog.text


def test_no_connection_is_tried_again(server, store):
    digests = sender(server)
    port = server.server_port
    digests._notifier.config.ntfy_url = "http://127.0.0.1:9/topic"
    assert digests.send_due(store, MORNING) is False
    digests._notifier.config.ntfy_url = f"http://127.0.0.1:{port}/topic"
    assert digests.send_due(store, MORNING + timedelta(minutes=1)) is True
    assert len(server.received) == 1


def test_a_busy_database_does_not_lose_a_refused_digest(server, store, monkeypatch):
    server.replies = [503]
    digests = sender(server)
    with monkeypatch.context() as patch:

        def busy(*args):
            raise sqlite3.OperationalError("database is locked")

        patch.setattr(store, "release_digest", busy)
        with pytest.raises(sqlite3.OperationalError):
            digests.send_due(store, MORNING)
    assert digests.send_due(store, MORNING + timedelta(minutes=1)) is True
    assert len(server.received) == 2


def test_giving_up_at_midnight_is_logged(server, store, caplog):
    server.replies = [503]
    digests = sender(server)
    digests.send_due(store, MORNING)
    assert "gave up" not in caplog.text
    for minute in (0, 1):
        digests.send_due(store, datetime(2026, 12, 28, 0, minute))
    assert caplog.text.count("gave up on the digest for 2026-12-26") == 1


def test_the_mark_is_on_disk_before_sending(store):
    # A real power cut can't be tried here. FULL (2) makes SQLite wait for the disk.
    store.claim_digest("2026-12-26", "ntfy")
    assert store.db.execute("PRAGMA synchronous").fetchone() == (2,)


class Noon(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 27, 12, 0)


def test_the_service_sends_it_even_without_a_microphone(server, home, monkeypatch, capsys):
    def unplugged(device):
        # At once. The service then restarts it every 10 seconds, here three times.
        raise cli.CaptureError("no microphone")

    monkeypatch.setattr(cli, "download_model", lambda: None)
    monkeypatch.setattr(cli, "Classifier", lambda **_: None)
    monkeypatch.setattr(cli, "microphone", unplugged)
    monkeypatch.setattr(cli.Store, "lock", lambda self: None)  # normally freed by the exit
    monkeypatch.setattr(cli.signal, "signal", lambda *args: None)
    monkeypatch.setattr(module, "datetime", Noon)
    path = home / "config.toml"
    url = f"http://127.0.0.1:{server.server_port}/topic"
    path.write_text(f'[notify]\nntfy_url = "{url}"\n')
    assert cli.main(["--config", str(path), "run"]) == 1
    assert server.received == []  # off by default
    path.write_text(f'[notify]\nntfy_url = "{url}"\ndigest_at = "8:00"\n')
    for _ in range(3):
        assert cli.main(["--config", str(path), "run"]) == 1
    assert server.received == [("/topic", b"Sat 26 Dec: Not listening, so no data.")]


def test_the_thread_carries_on_after_a_database_error(server, store, monkeypatch, caplog):
    monkeypatch.setattr(module, "CHECK_SECONDS", 0)
    monkeypatch.setattr(module, "datetime", Noon)
    real, calls = module.digest, []

    def flaky(*args):
        calls.append(args)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(*args)

    monkeypatch.setattr(module, "digest", flaky)
    digests = sender(server)
    digests.start()
    assert server.got_one.wait(20)
    digests.close()
    assert len(server.received) == 1
    assert "could not prepare the daily digest: database is locked" in caplog.text


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ('digest_at = "8 am"', "a time like 08:00"),
        ('digest_at = "24:00"', "a time like 08:00"),
        ("digest_at = 8", "expected a str"),
        ('digest_at = "08:00"', "needs notify.ntfy_url"),
    ],
)
def test_config_that_could_never_send_is_refused(home, line, problem):
    path = home / "config.toml"
    path.write_text(f"[notify]\n{line}\n")
    with pytest.raises(ConfigError, match=re.escape(problem)):
        configuration.load(path)


def test_a_log_from_before_the_digest_opens(home):
    path = home / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        """
        CREATE TABLE bouts (id INTEGER PRIMARY KEY, start REAL NOT NULL, end REAL NOT NULL,
            peak REAL NOT NULL, bursts INTEGER NOT NULL);
        CREATE INDEX bouts_start ON bouts (start);
        CREATE TABLE sessions (id INTEGER PRIMARY KEY, start REAL NOT NULL, end REAL NOT NULL);
        CREATE TABLE calibration (start REAL NOT NULL, end REAL NOT NULL, score REAL NOT NULL,
            top_label TEXT NOT NULL);
        """
    )
    old.execute("INSERT INTO sessions VALUES (1, ?, ?)", day_bounds(DAY))
    old.execute("INSERT INTO bouts VALUES (1, ?, ?, 0.9, 3)", (at(13, 20), at(13, 24)))
    old.commit()
    old.close()
    store = Store(path)
    assert text(store) == "Sat 26 Dec: Barked once, for 4 min at 13:20, quiet otherwise."
    assert store.claim_digest("2026-12-26", "ntfy")
    assert not store.claim_digest("2026-12-26", "ntfy")
    store.close()
