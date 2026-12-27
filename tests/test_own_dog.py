"""Telling your own dog from another: the pure logic on made-up scores, then on real sound."""

import json
import os
import random
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest

from barklog import cli
from barklog.capture import Window, audio_file, write_wav
from barklog.classify import SAMPLE_RATE, WINDOW, ModelError, Result, download_model
from barklog.config import Config, Detection, data_dir
from barklog.daemon import listen
from barklog.events import BARKING, OTHER_DOG, Bout, BoutTracker, Whose
from barklog.own_dog import SCORES, LearningError, OwnDog, _fit, check, learn, own_dog_path
from barklog.sounds import Trackers
from barklog.store import Store

DOG = Path(__file__).parent / "fixtures" / "dog.wav"
QUIET, MINE, OTHER = (0.0, 0.0), (0.8, 1.0), (0.8, -1.0)  # how much it is a dog, and mine


def windows_of(timeline, first=1000.0):
    return [(first + i * 0.5, first + i * 0.5 + 0.975, *heard) for i, heard in enumerate(timeline)]


def logged(windows, **settings):
    trackers = Trackers(Config(detection=Detection(only_own_dog=True, **settings)))
    changes = []
    for start, end, score, own in windows:
        changes += trackers.update(start, end, {BARKING: score}, own)
    return [c.bout for c in changes + trackers.finish() if c.kind == "ended"]


def plain(windows, **settings):
    tracker = BoutTracker(Detection(**settings))
    changes = [c for start, end, score, _ in windows for c in tracker.update(start, end, score)]
    return [c.bout for c in changes + tracker.finish() if c.kind == "ended"]


def test_each_dog_gets_its_own_bout():
    found = logged(windows_of([QUIET, MINE, MINE, *[QUIET] * 30, OTHER, OTHER, QUIET]))
    assert found == [
        Bout(1000.5, 1001.975, 0.8),
        Bout(1016.5, 1017.975, 0.8, kind=OTHER_DOG),
    ]


def test_your_dog_answering_the_neighbours_is_noticed():
    found = logged(windows_of([OTHER] * 60 + [QUIET] * 4 + [MINE] * 12))
    assert {b.kind for b in found} == {BARKING, OTHER_DOG}


def test_a_second_that_sounds_like_the_other_dog_changes_nothing():
    found = logged(windows_of([MINE] * 8 + [OTHER] * 3 + [MINE] * 5))
    assert [b.kind for b in found] == [BARKING]


def test_one_doubtful_window_does_not_change_the_dog():
    found = logged(windows_of([(0.8, own) for own in (1, 1, -3, 3, 1, 1)]))
    assert [(b.kind, b.bursts) for b in found] == [(BARKING, 1)]


def test_the_last_dog_is_forgotten_when_the_clock_is_set_back():
    found = logged(windows_of([OTHER] * 10) + windows_of([MINE] * 2, first=900.0))
    assert [b.kind for b in found] == [OTHER_DOG, BARKING]


def test_what_the_last_dog_sounded_like_is_forgotten_after_a_bout():
    # Without that, ten windows of the other dog would outweigh these two.
    found = logged(windows_of([OTHER] * 10 + [QUIET] * 21 + [MINE] * 2))
    assert [b.kind for b in found] == [OTHER_DOG, BARKING]


def made_up_day(seed):
    """Barks of all lengths, any window of which may sound like either dog. Sometimes sound is
    lost or the clock is set back."""
    rng = random.Random(seed)
    t, day = 1000.0, []
    for _ in range(400):
        t += rng.choice([0.5] * 60 + [5, 30, -3, -40])
        score = rng.choice([0, 0.08, 0.2, 0.9, 0.9])
        day.append((t, t + 0.975, score, rng.uniform(-1, 1)))
    return day


@pytest.mark.parametrize("min_windows", [1, 2, 3])
@pytest.mark.parametrize(("threshold", "release"), [(0.1, 0.1), (0.1, 0.05), (0.5, 0.1)])
def test_no_bark_gets_lost_between_the_dogs(monkeypatch, threshold, release, min_windows):
    settings = {"threshold": threshold, "release": release, "min_windows": min_windows}
    for seed in range(20):
        day = made_up_day(seed)
        all_mine = [(start, end, score, 1.0) for start, end, score, _ in day]
        assert logged(all_mine, **settings) == plain(day, **settings)

        # Whoever it was: what the two dogs get together is what a single tracker finds.
        whose = Whose(Detection(**settings))
        shared = [w for window in day for w in whose.update(*window)] + whose.finish()
        assert [w[:2] for w in shared] == [w[:2] for w in day]
        assert all(min(scores.values()) == 0 for _, _, scores in shared)
        together = BoutTracker(whose.taken)
        changes = [c for a, b, s in shared for c in together.update(a, b, max(s.values()))]
        found = [c.bout for c in changes + together.finish() if c.kind == "ended"]
        assert found == plain(day, **settings)


def test_a_quieter_dog_taking_over_is_logged_with_a_raised_threshold():
    timeline = [(0.9, -1.0)] * 4 + [(0.3, 1.0)] * 40
    other, own = logged(windows_of(timeline), threshold=0.4, release=0.1)
    assert (other.kind, own.kind) == (OTHER_DOG, BARKING)
    assert own.start - other.end < 0 and own.duration > 16


def test_the_whole_start_of_a_bark_decides():
    found = logged(windows_of([(0.9, -1.0), (0.9, 0.5), QUIET]))
    assert found == [Bout(1000.0, 1001.475, 0.9, kind=OTHER_DOG)]


def test_faint_sounds_have_no_say_in_whose_bark_it_is():
    timeline = [(0.15, -1.0)] * 10 + [(0.9, 1.0)] * 4
    found = logged(windows_of(timeline), threshold=0.4, release=0.1)
    assert [b.kind for b in found] == [BARKING]


def voices(seed, tilt, recordings=8, windows=10):
    """Made-up scores of a dog. `tilt` moves 20 of the 521, by as much as they vary anyway."""
    rng = np.random.default_rng(seed)
    logits = rng.normal(-6, 1, (recordings, windows, SCORES))
    logits[:, :, :20] += tilt
    return list((1 / (1 + np.exp(-logits))).astype(np.float32))


@pytest.mark.parametrize("windows", [5, 60])  # fewer windows than scores, and more
def test_learns_what_differs(windows):
    model = learn(voices(1, 1, windows=windows), voices(2, -1, windows=windows))
    assert np.mean([model(r).mean() > 0 for r in voices(3, 1)]) == 1
    assert np.mean([model(r).mean() < 0 for r in voices(4, -1)]) == 1


def test_the_side_with_more_recordings_has_no_advantage():
    # 5 against 60. Without drawing the line on recordings kept aside, 9 in 10 go to the others.
    model = learn(voices(1, 0.3, recordings=5), voices(2, -0.3, recordings=60))
    assert np.mean([model(r).mean() > 0 for r in voices(3, 0.3, recordings=100)]) > 0.8
    assert np.mean([model(r).mean() < 0 for r in voices(4, -0.3, recordings=100)]) > 0.8


def test_both_dogs_count_the_same_however_much_there_is_of_each():
    own, others = voices(1, 0.3, recordings=5), voices(2, -0.3, recordings=60)
    model, more = _fit(own, others), _fit(own * 12, others)
    # The line goes through the middle of the two, and not near the one with more recordings.
    mine, theirs = (np.mean([model(r).mean() for r in side]) for side in (own, others))
    assert mine == pytest.approx(-theirs) and mine > 0.5
    # Hearing the same recordings twelve times teaches almost nothing. It would change the weights
    # by 18% if each window counted the same.
    change = np.linalg.norm(more.weights - model.weights) / np.linalg.norm(model.weights)
    assert change < 0.08


def test_the_check_does_not_use_what_it_learned_from():
    # Two groups without any difference. Learning them by heart would look perfect.
    own, others = voices(1, 0, recordings=30), voices(2, 0, recordings=30)
    model = learn(own, others)
    assert all(model(r).mean() > 0 for r in own)
    assert sum(check(own, others)) < 45  # of 60
    assert sum(check(voices(1, 1), voices(2, -1))) == 16


def test_the_check_keeps_a_whole_day_aside():
    # Ten days with two recordings each that are the same. Splitting a pair would give it away.
    own, others = ([r for r in voices(s, 0, recordings=10) for _ in (0, 1)] for s in (1, 2))
    assert sum(check(own, others)) < 35  # of 40


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An empty home with the model in it."""
    try:
        model = download_model()
    except ModelError as e:
        pytest.skip(str(e))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    data_dir().mkdir(parents=True)
    shutil.copy(model, data_dir())
    settings = tmp_path / "config" / "barklog" / "config.toml"
    settings.parent.mkdir(parents=True)
    settings.write_text("[detection]\nonly_own_dog = true\n")
    return tmp_path


def record(folder, pitch, count=6):
    """The same dog, but higher, so that it sounds like another. Each time a bit different."""
    folder.mkdir()
    bark = np.concatenate([w.samples[: WINDOW // 2] for w in audio_file(DOG)])
    bark = bark[SAMPLE_RATE * 3 // 2 : SAMPLE_RATE * 3]
    rng = np.random.default_rng(int(pitch * 100))
    for i in range(count):
        at = np.arange(0, len(bark) - 1, pitch * rng.uniform(0.97, 1.03))
        sound = np.interp(at, np.arange(len(bark)), bark) * rng.uniform(0.3, 1)
        sound = np.tile(np.pad(sound, (0, SAMPLE_RATE // 2)), 6)
        sound += rng.normal(0, 1e-3, len(sound))
        write_wav(folder / f"bark-{i}.wav", sound.astype(np.float32))


def test_learn_dog_on_real_sound(home, capsys):
    record(home / "mine", 1.0)
    record(home / "others", 1.3)
    record(home / "new", 1.3, count=1)
    (home / "mine" / "desktop.ini").write_text("not a recording")
    learning = ["learn-dog", "--mine", str(home / "mine"), "--others", str(home / "others")]

    assert cli.main(["analyze", str(DOG)]) == 1  # nothing learned yet, and that is said
    assert "run `barklog learn-dog` first" in capsys.readouterr().err
    assert cli.main(learning) == 0
    out = capsys.readouterr().out
    assert "Leaving out desktop.ini: " in out and "your dog: 6 of 6 right" in out
    assert sorted(p.name for p in data_dir().iterdir()) == ["own-dog.json", "yamnet.tflite"]

    assert cli.main(["analyze", str(DOG)]) == 0
    assert capsys.readouterr().out.startswith("Barked once")
    assert cli.main(["analyze", str(home / "new" / "bark-0.wav")]) == 0
    out = capsys.readouterr().out
    assert out.startswith("No barking. Also heard: another dog") and "0 bouts" in out


def test_what_cannot_be_learned_is_not_saved(home, capsys):
    record(home / "mine", 1.0)
    record(home / "few", 1.3, count=4)
    shutil.copytree(home / "mine", home / "same")
    own_dog_path().write_text("from before")

    def learn_dog(others):
        code = cli.main(["learn-dog", "--mine", str(home / "mine"), "--others", str(home / others)])
        assert code == 1 and own_dog_path().read_text() == "from before"
        return "".join(capsys.readouterr())

    assert "too close to guessing" in learn_dog("same")
    assert "not enough of the other dogs: 4 recordings" in learn_dog("few")
    assert "same folder" in learn_dog("mine")
    assert "cannot read the folder" in learn_dog("missing")


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="nothing is closed to root, or Windows"
)
def test_a_folder_that_can_be_listed_but_not_entered(tmp_path):
    (tmp_path / "bark.wav").write_bytes(b"")
    tmp_path.chmod(0o400)
    try:
        with pytest.raises(LearningError, match="cannot read the folder .*: Permission denied"):
            cli.barks_in(tmp_path, None, 0.1)
    finally:
        tmp_path.chmod(0o700)


def test_what_is_left_out_is_named(tmp_path, capsys):
    try:
        (tmp_path / "gone.wav").symlink_to(tmp_path / "missing.wav")
    except OSError:
        pytest.skip("Windows lets only some users make links")
    assert cli.barks_in(tmp_path, None, 0.1) == []
    out = capsys.readouterr().out
    assert "Leaving out gone.wav: " in out and "the folders inside" not in out
    (tmp_path / "older").mkdir()
    cli.barks_in(tmp_path, None, 0.1)
    out = capsys.readouterr().out
    assert "Leaving out gone.wav: " in out and "Leaving out the folders inside" in out


def test_saved_and_loaded(tmp_path):
    path = tmp_path / "new" / "own-dog.json"
    model = learn(voices(1, 1), voices(2, -1))
    model.save(path)
    model.save(path)
    sound = voices(3, 1)[0]
    assert np.array_equal(OwnDog.load(path)(sound), model(sound))
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "change",
    [{"yamnet": "another"}, {"weights": [1.0]}, {"offset": float("nan")}, {"offset": None}, None],
)
def test_a_file_that_does_not_fit_is_refused(tmp_path, change):
    path = tmp_path / "own-dog.json"
    learn(voices(1, 1), voices(2, -1)).save(path)
    path.write_text(json.dumps(json.loads(path.read_text()) | change) if change else "{")
    with pytest.raises(ModelError, match="learn-dog` again"):
        OwnDog.load(path)


class Told:
    """In place of the notifier."""

    def __init__(self):
        self.kinds = []

    def started(self, bout):
        self.kinds.append(bout.kind)

    ended = started


def test_another_dog_is_only_logged(tmp_path):
    config = Config(detection=Detection(only_own_dog=True))
    config.storage.database = str(tmp_path / "log.db")
    config.storage.clips_dir = str(tmp_path / "clips")
    config.storage.save_clips = True
    timeline = [OTHER] * 4 + [QUIET] * 25 + [MINE] * 4 + [QUIET]
    sound = np.full(WINDOW, 0.01, np.float32)
    windows = [Window(start, sound) for start, *_ in windows_of(timeline)]
    results = iter([Result(score, "", own=own) for score, own in timeline])
    store, told = Store(config.database), Told()
    listen(windows, lambda *_: next(results), config, store, told)
    assert [b.start for b in store.bouts(0, 1e10)] == [1014.5]
    assert [(b.start, b.kind) for b in store.other_sounds(0, 1e10)] == [(1000.0, OTHER_DOG)]
    assert told.kinds == [BARKING, BARKING]
    assert len(list(config.clips_dir.iterdir())) == 1
