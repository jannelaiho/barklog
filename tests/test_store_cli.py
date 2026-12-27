import sqlite3
import stat
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from barklog import cli
from barklog import config as configuration
from barklog.config import ConfigError, Detection
from barklog.events import Bout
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
    assert store.bouts(101, 200) == []
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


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
    # Below the default threshold on purpose: the report is how you find out it is too high.
    store.add_calibration(1000, 1001, 0.07, "Bark")
    store.add_calibration(1000.5, 1001.5, 0.06, "Dog")
    cli.main(["calibration"])
    out = capsys.readouterr().out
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
    (home / "log.db").unlink()
    with pytest.raises(StoreError):
        store.check_file()
    Store(home / "log.db")
    with pytest.raises(StoreError):
        store.check_file()


def test_only_one_logger_at_a_time(home):
    pytest.importorskip("fcntl")
    first, second = Store(home / "log.db"), Store(home / "log.db")
    first.lock()
    with pytest.raises(StoreError):
        second.lock()


def test_clear_calibration_admits_when_traces_remain(home, capsys):
    path = configuration.Config().database
    store = Store(path)
    store.add_calibration(1000, 1001, 0.8, "SecretLabel")
    reader = sqlite3.connect(path, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM calibration").fetchall()

    store.db.execute("PRAGMA busy_timeout = 50")
    with pytest.raises(StoreError, match="traces"):
        store.clear_calibration()
    reader.close()

    assert cli.main(["calibration", "--clear"]) == 0
    assert "deleted" in capsys.readouterr().out
    files = path.parent.glob("barklog.db*")
    assert all(b"SecretLabel" not in f.read_bytes() for f in files)
