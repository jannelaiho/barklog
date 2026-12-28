import sqlite3
import stat
import sys
import threading
import time
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

import pytest

from barklog import cli
from barklog import config as configuration
from barklog.classify import SCORING
from barklog.config import ConfigError, Detection
from barklog.daemon import listen
from barklog.events import Bout
from barklog.notify import Notifier
from barklog.sounds import SOUNDS
from barklog.store import Store, StoreError


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path


def write_config(home, text):
    path = home / "config.toml"
    path.write_text(text)
    return path


def test_store_round_trip_and_private_file(home):
    path = home / "x" / "log.db"
    store = Store(path)
    bout = Bout(100.0, 102.0, 0.5)
    row = store.add_bout(bout)
    bout.end, bout.bursts = 110.0, 3
    store.update_bout(row, bout)
    assert store.bouts(0, 200) == [bout]
    assert store.bouts(101, 105) == [Bout(101, 105, 0.5, 3)]
    assert store.bouts(0, 100) == store.bouts(110, 200) == store.bouts(105, 105) == []
    assert store.bouts(0, 200) == [bout]
    if sys.platform != "win32":  # there, access follows the folder, and the mode says nothing
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


OLD_LOG = """
CREATE TABLE bouts (
    id INTEGER PRIMARY KEY,
    start REAL NOT NULL,
    end REAL NOT NULL,
    peak REAL NOT NULL,
    bursts INTEGER NOT NULL
);
CREATE INDEX bouts_start ON bouts (start);
CREATE TABLE sessions (id INTEGER PRIMARY KEY, start REAL NOT NULL, end REAL NOT NULL);
INSERT INTO bouts VALUES (1, 100, 102, 0.5, 3), (2, 200, 260, 0.9, 1);
INSERT INTO sessions VALUES (1, 0, 300);
"""


def old_log(path):
    """As barklog made it before it knew other sounds."""
    db = sqlite3.connect(path)
    db.executescript(OLD_LOG)
    return db


def test_an_old_log_keeps_its_barks_and_takes_other_sounds(home):
    old_log(home / "log.db").close()
    barks = [Bout(100, 102, 0.5, 3), Bout(200, 260, 0.9, 1)]
    for _ in range(2):  # also when it is opened again
        store = Store(home / "log.db")
        assert store.bouts(0, 1000) == barks and store.other_sounds(0, 1000) == []
        assert store.listened(0, 1000) == 300
        store.close()
    store = Store(home / "log.db")
    howl = Bout(150, 155, 0.4, kind="howling")
    store.add_bout(howl)
    assert store.bouts(0, 1000) == barks and store.other_sounds(0, 1000) == [howl]


def test_an_old_barklog_can_still_write_to_a_new_log(home):
    # The service keeps running the old version until it restarts.
    db = old_log(home / "log.db")
    store = Store(home / "log.db")
    db.execute("INSERT INTO bouts (start, end, peak, bursts) VALUES (400, 401, 0.6, 1)")
    db.commit()
    assert store.bouts(300, 1000) == [Bout(400, 401, 0.6)]


def test_two_programs_may_open_an_old_log_at_the_same_time(home, monkeypatch):
    old_log(home / "log.db").close()

    class Slower(sqlite3.Connection):
        """Always comes second: another barklog changes the log just before it does."""

        def execute(self, sql, *args):
            if sql == "BEGIN IMMEDIATE":
                monkeypatch.undo()
                Store(home / "log.db").close()
            return super().execute(sql, *args)

    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, factory=Slower))
    store = Store(home / "log.db")
    assert type(store.db) is Slower
    assert len(store.bouts(0, 1000)) == 2


def test_other_sounds_are_off_and_each_has_a_setting(home):
    assert configuration.load().sounds.chosen == []
    text = "[sounds]\n" + "".join(f"{kind} = true\n" for kind in SOUNDS)
    assert configuration.load(write_config(home, text)).sounds.chosen == list(SOUNDS)
    with pytest.raises(ConfigError):
        configuration.load(write_config(home, "[sounds]\nspeech = true\n"))


def test_today_and_week_name_other_sounds(home, capsys):
    store = Store(configuration.Config().database)
    midnight, _ = cli.day_bounds(datetime.now())
    store.touch_session(store.start_session(midnight), midnight + 7200)
    store.add_bout(Bout(midnight + 660, midnight + 662, 0.4, kind="breaking_glass"))
    cli.main(["today"])
    first, glass = capsys.readouterr().out.splitlines()
    assert first == "No barking, listened for 2 h 0 min. Also heard: breaking glass once."
    assert glass.startswith("  00:11 ") and glass.endswith("  breaking glass")
    store.add_bout(Bout(midnight + 600, midnight + 850, 0.9, 12))
    cli.main(["today"])
    first, bark, glass = capsys.readouterr().out.splitlines()
    assert first.startswith("Barked 1×, ") and first.endswith("Also heard: breaking glass once.")
    assert bark.endswith("  barking") and glass.endswith("  breaking glass")
    cli.main(["week"])
    assert "Also heard: breaking glass once." in capsys.readouterr().out.splitlines()[-1]


def test_listened_is_clipped_to_the_range(home):
    store = Store(home / "log.db")
    store.touch_session(store.start_session(0), 50)
    store.touch_session(store.start_session(80), 200)
    assert store.listened(10, 100) == 60


def test_today_tells_quiet_from_not_running(home, capsys):
    cli.main(["today"])
    assert "Not listening" in capsys.readouterr().out
    store = Store(configuration.Config().database)
    midnight, _ = cli.day_bounds(datetime.now())
    store.touch_session(store.start_session(midnight), midnight + 7200)
    cli.main(["today"])
    assert capsys.readouterr().out == "Quiet, listened for 2 h 0 min.\n"


def test_today_and_week_with_barks(home, capsys):
    store = Store(configuration.Config().database)
    midnight, _ = cli.day_bounds(datetime.now())
    store.touch_session(store.start_session(midnight), midnight + 7200)
    store.add_bout(Bout(midnight + 600, midnight + 850, 0.9, 12))
    store.add_bout(Bout(midnight + 3600, midnight + 3602, 0.4))
    cli.main(["today"])
    out = capsys.readouterr().out
    assert "Barked 2×, 4 min 12 s in total, longest 4 min 10 s at 00:10" in out
    assert "12 bursts" in out and "1 burst " in out
    cli.main(["week"])
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 7 and "Barked 2×" in lines[-1] and "Not listening" in lines[0]


def test_today_and_week_split_barking_at_midnight(home, monkeypatch, capsys):
    class Morning(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 27, 8)

    monkeypatch.setattr(cli, "datetime", Morning)
    midnight, _ = cli.day_bounds(Morning.now())
    store = Store(configuration.Config().database)
    store.add_bout(Bout(midnight - 600, midnight + 1800, 0.9))
    store.close()
    cli.main(["today"])
    summary, detail = capsys.readouterr().out.splitlines()
    assert "30 min in total, longest 30 min at 00:00" in summary
    assert detail.startswith("  00:00") and "30 min" in detail
    cli.main(["week"])
    yesterday, today = capsys.readouterr().out.splitlines()[-2:]
    assert "10 min in total, longest 10 min at 23:50" in yesterday
    assert today.endswith(summary)


def test_day_bounds_cover_the_whole_day():
    since, until = cli.day_bounds(datetime.now())
    assert since <= datetime.now().timestamp() < until
    assert timedelta(hours=23).total_seconds() <= until - since <= 25 * 3600


def test_config_defaults_and_override(home):
    assert configuration.load().detection == Detection()
    path = write_config(home, "[detection]\nthreshold = 1\nmerge_gap = 5\n[audio]\ndevice = 2\n")
    config = configuration.load(path)
    assert (config.detection.threshold, config.detection.merge_gap) == (1.0, 5.0)
    assert config.audio.device == 2


@pytest.mark.parametrize(
    "text",
    [
        "[detection]\ntreshold = 0.5\n",
        "[detekt]\nx = 1\n",
        "threshold = 0.5\n",
        "[detection]\nthreshold = 0.05\n",  # below release
        "[detection]\nthreshold = '0.5'\n",
        "[storage]\nsave_clips = 1\n",
        "[notify]\nntfy_url = 'my-topic'\n",
        "not toml",
    ],
)
def test_bad_config_is_refused(home, text, capsys):
    path = write_config(home, text)
    with pytest.raises(ConfigError):
        configuration.load(path)
    assert cli.main(["--config", str(path), "today"]) == 1
    assert "barklog:" in capsys.readouterr().err


def test_the_example_config_holds_the_defaults():
    # install.sh copies it, so a difference would give two kinds of installation.
    example = Path(__file__).parent.parent / "config.example.toml"
    assert configuration.load(example) == configuration.Config()


def test_missing_named_config_is_an_error(home):
    with pytest.raises(ConfigError):
        configuration.load(home / "nope.toml")


def test_calibration_replay_matches_thresholds():
    hop = 7800 / 16000
    # Two loud barks 5 s apart, then a faint one much later.
    rows = [(0.0, 0.975, 0.8, "Bark"), (5.0, 5.975, 0.7, "Bark"), (100.0, 100.975, 0.2, "Cat")]
    rows.insert(1, (hop, hop + 0.975, 0.1, "Dog"))
    settings = Detection(min_windows=1)
    assert [b.bursts for b in cli.replay(rows, settings, 0.4)] == [2]
    assert len(cli.replay(rows, settings, 0.1)) == 2
    assert len(cli.replay(rows, settings, 0.75)) == 1


def test_calibration_report(home, capsys):
    store = Store(configuration.Config().database)
    assert store.start_calibration(SCORING)
    # Below the default threshold on purpose: the report is how you find out it is too high.
    store.add_calibration(1000, 1001, 0.07, "Bark")
    store.add_calibration(1000.5, 1001.5, 0.06, "Dog")
    cli.main(["calibration"])
    out = capsys.readouterr().out
    assert "another version" not in out
    assert "  0.05  1\n  0.10  0  <- current" in out
    assert "sounded most like: Bark" in out
    cli.main(["calibration", "--clear"])
    assert store.calibration() == []


@pytest.mark.parametrize(
    "line",
    [
        "[notify]\nntfy_url = 'http://host/hunter2 topic'",
        "[notify]\nwebhook_url = 'http://bob:hunter2@host/'",
        "[notify]\nwebhook_url = 'http://host:hunter2/'",
        "[mqtt]\npassword = 48151623",
    ],
)
def test_config_errors_never_repeat_secrets(home, line):
    with pytest.raises(ConfigError) as error:
        configuration.load(write_config(home, line))
    assert "hunter2" not in str(error.value) and "48151623" not in str(error.value)


def test_overlapping_sessions_count_once(home):
    store = Store(home / "log.db")
    store.touch_session(store.start_session(0), 100)
    store.touch_session(store.start_session(50), 80)
    store.touch_session(store.start_session(90), 150)
    assert store.listened(0, 1000) == 150


def test_deleted_database_is_noticed(home):
    store = Store(home / "log.db")
    store.check_file()
    if sys.platform == "win32":  # refuses to delete an open file, so there is nothing to notice
        with pytest.raises(PermissionError):
            (home / "log.db").unlink()
        return
    (home / "log.db").unlink()
    with pytest.raises(StoreError):
        store.check_file()
    Store(home / "log.db")
    with pytest.raises(StoreError):
        store.check_file()


def test_only_one_logger_at_a_time(home):
    first, second = Store(home / "log.db"), Store(home / "log.db")
    first.lock()
    with pytest.raises(StoreError):
        second.lock()


OLD_CALIBRATION = """
CREATE TABLE calibration (
    start REAL NOT NULL,
    end REAL NOT NULL,
    score REAL NOT NULL,
    top_label TEXT NOT NULL
);
INSERT INTO calibration VALUES (1000, 1001, 0.5, 'Bark'), (1000.5, 1001.5, 0.5, 'Bark');
"""


def test_calibration_data_from_an_older_version_says_so(home, capsys, caplog):
    path = configuration.Config().database
    path.parent.mkdir(parents=True)
    db = old_log(path)
    db.executescript(OLD_CALIBRATION)
    db.close()
    assert cli.main(["calibration"]) == 0
    out = capsys.readouterr().out
    assert "another version" in out and "  0.40  1\n" in out

    # Calibrating on top of it doesn't make the old rows right, and the log says so at the start.
    store = Store(path)
    config = configuration.Config()
    with caplog.at_level("WARNING"):
        listen([], lambda *_: None, config, store, Notifier(config), calibrate=True)
    assert "calibration --clear" in caplog.text
    store.add_calibration(2000, 2001, 0.5, "Bark")
    cli.main(["calibration"])
    assert "another version" in capsys.readouterr().out

    # Clearing while that logger still runs is enough: what it stores from then on is right.
    cli.main(["calibration", "--clear"])
    assert store.calibration_scoring() is None
    store.add_calibration(2000, 2001, 0.5, "Bark")
    cli.main(["calibration"])
    assert "another version" not in capsys.readouterr().out

    # And the next change to the scores shows in the same way.
    assert not store.start_calibration(SCORING + 1)
    assert store.calibration_scoring() == SCORING

    # Nothing is left to vouch for rows that an older barklog adds after this.
    cli.main(["calibration", "--clear"])
    Store(path).add_calibration(3000, 3001, 0.5, "Bark")  # as one that never noted the scoring
    assert store.calibration_scoring() is None


def test_clear_calibration_admits_when_traces_remain(home, capsys, monkeypatch):
    path = configuration.Config().database
    store = Store(path)
    store.add_calibration(1000, 1001, 0.8, "SecretLabel")
    reader = sqlite3.connect(path, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM calibration").fetchall()

    monkeypatch.setattr(Store, "PATIENCE", 0.1)
    with pytest.raises(StoreError, match="is deleted, but traces"):
        store.clear_calibration()
    assert store.calibration() == []
    reader.close()

    assert cli.main(["calibration", "--clear"]) == 0
    assert "deleted" in capsys.readouterr().out
    files = path.parent.glob("barklog.db*")
    assert all(b"SecretLabel" not in f.read_bytes() for f in files)


def test_clear_calibration_waits_for_a_program_that_is_soon_done(home):
    store = Store(home / "log.db")
    store.add_calibration(1000, 1001, 0.8, "SecretLabel")
    reader = sqlite3.connect(home / "log.db", isolation_level=None, check_same_thread=False)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM calibration").fetchall()
    done = threading.Timer(0.2, reader.rollback)
    done.start()
    store.clear_calibration()
    done.join()
    reader.close()
    assert store.db.execute("PRAGMA busy_timeout").fetchone() == (5000,)  # as it was
    assert all(b"SecretLabel" not in f.read_bytes() for f in home.glob("log.db*"))


def test_a_logger_can_write_while_clearing_waits(home, monkeypatch):
    monkeypatch.setattr(Store, "PATIENCE", 2)
    store = Store(home / "log.db")
    store.add_calibration(1000, 1001, 0.8, "Bark")
    reader = sqlite3.connect(home / "log.db", isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM calibration").fetchall()
    wrote = []

    def write():
        logger = Store(home / "log.db")
        logger.add_calibration(1001, 1002, 0.8, "Bark")
        logger.close()
        wrote.append(time.monotonic())

    logger = threading.Timer(0.2, write)
    logger.start()
    with pytest.raises(StoreError, match="traces"):
        store.clear_calibration()
    gave_up = time.monotonic()
    logger.join()
    reader.close()
    assert wrote[0] < gave_up
