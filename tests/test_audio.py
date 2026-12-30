"""The real pipeline on real sound. Skipped if the model cannot be fetched."""

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from barklog import cli
from barklog.capture import CaptureError, Decimator, Window, audio_file, microphone, write_wav
from barklog.classify import (
    HOP,
    SAMPLE_RATE,
    SCORING,
    WINDOW,
    Classifier,
    ModelError,
    Result,
    download_model,
)
from barklog.config import Config
from barklog.daemon import ClipRecorder, floors, listen
from barklog.denoise import denoise
from barklog.events import Bout
from barklog.notify import Notifier
from barklog.sounds import SOUNDS, Trackers
from barklog.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def classify():
    try:
        return Classifier(download_model())
    except ModelError as e:
        pytest.skip(str(e))


@pytest.fixture
def config(tmp_path):
    config = Config()
    config.storage.database = str(tmp_path / "log.db")
    config.storage.clips_dir = str(tmp_path / "clips")
    return config


def day_with_a_dog(tmp_path):
    """30 s baby, dog, 30 s quiet, dog."""
    parts = []
    for name, tail in (("baby", 25), ("dog", 25), ("dog", 5)):
        parts += [np.concatenate([w.samples[:HOP] for w in audio_file(FIXTURES / f"{name}.wav")])]
        parts += [np.zeros(tail * SAMPLE_RATE, np.float32)]
    day = np.concatenate(parts)
    day += np.random.default_rng(0).normal(0, 2e-4, len(day)).astype(np.float32)  # mic hiss
    path = tmp_path / "day.wav"
    write_wav(path, day)
    return path


def run(config, windows, classify, **kwargs):
    store = Store(config.database)
    listen(windows, classify, config, store, Notifier(config), **kwargs)
    return store


def test_logs_the_dog_and_not_the_baby(tmp_path, config, classify):
    store = run(config, audio_file(day_with_a_dog(tmp_path), start=1000), classify)
    bouts = store.bouts(0, 1e10)
    assert len(bouts) == 2
    assert 1025 < bouts[0].start < 1036 and bouts[1].start > bouts[0].end + 10
    assert store.listened(0, 1e10) == pytest.approx(70, abs=6)


def test_hears_the_dog_through_steady_noise(config, classify):
    clip = np.concatenate([w.samples[:HOP] for w in audio_file(FIXTURES / "dog.wav")])
    loudest = max(np.sqrt(np.mean(w.samples**2)) for w in audio_file(FIXTURES / "dog.wav"))
    noise = np.random.default_rng(2).normal(0, loudest * 10 ** (-5 / 20), len(clip))
    mixed = (clip + noise).astype(np.float32)
    windows = [
        Window(1000 + at / SAMPLE_RATE, mixed[at : at + WINDOW])
        for at in range(0, len(mixed) - WINDOW + 1, HOP)
    ]
    assert len(run(config, windows, classify).bouts(0, 1e10)) == 1


def labelled(classify, named):
    scores = np.zeros(len(classify.labels), np.float32)
    for label, score in named.items():
        scores[classify.labels.index(label)] = score
    return scores


# When a change makes one of these come out differently, raise SCORING in classify.py: calibration
# data from before it no longer fits.
@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ({"Dog": 0.4, "Speech": 0.9}, {"Dog": 0.1}, 0.2),  # both hearings count
        ({"Dog": 0.4, "Animal": 0.8, "Canidae, dogs, wolves": 0.8}, {"Dog": 0.4}, 0.4),
        ({"Dog": 0.4, "Growling": 0.5}, {"Dog": 0.4}, 0.4),
        ({"Dog": 0.4, "Pig": 0.5}, {"Dog": 0.9}, 0),  # more like another animal
        ({"Dog": 0.4, "Pig": 0.3}, {"Dog": 0.4, "Pig": 0.9}, 0.4),
        ({"Dog": 0.4, "Crow": 0.5}, {"Dog": 0.4}, 0),
        # Rain sounds like these to the model, and nobody takes a frog for a dog.
        ({"Dog": 0.4, "Frog": 0.5, "Insect": 0.6, "Hiss": 0.7}, {"Dog": 0.4}, 0.4),
        ({"Dog": 0.4, "Croak": 0.5, "Cricket": 0.5, "Mosquito": 0.5}, {"Dog": 0.4}, 0.4),
        ({"Dog": 0.4, "Fly, housefly": 0.5, "Buzz": 0.5}, {"Dog": 0.4}, 0.4),
        ({"Dog": 0.4, "Bee, wasp, etc.": 0.5}, {"Dog": 0.4}, 0.4),
        ({"Dog": 0.4, "Rodents, rats, mice": 0.5, "Mouse": 0.5, "Patter": 0.5}, {"Dog": 0.4}, 0.4),
        ({"Dog": 0.4, "Snake": 0.5, "Rattle": 0.5, "Whale vocalization": 0.5}, {"Dog": 0.4}, 0.4),
        (
            {"Dog": 0.4, "Clip-clop": 0.5, "Cowbell": 0.5, "Bird flight, flapping wings": 0.5},
            {"Dog": 0.4},
            0.4,
        ),
    ],
)
def test_score_of_a_window(classify, monkeypatch, first, second, expected):
    hearings = [labelled(classify, first), labelled(classify, second)]
    monkeypatch.setattr(classify, "scores", lambda _: hearings.pop(0))
    assert classify(np.zeros(WINDOW, np.float32)).score == pytest.approx(expected)


def test_the_tools_can_measure_without_the_rule_for_other_animals(classify, monkeypatch):
    lenient = Classifier(other_animals=False)
    hearings = [labelled(classify, {"Dog": 0.4, "Pig": 0.5}), labelled(classify, {"Dog": 0.4})]
    monkeypatch.setattr(lenient, "scores", lambda _: hearings.pop(0))
    assert lenient(np.zeros(WINDOW, np.float32)).score == pytest.approx(0.4)


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ({"Howl": 0.4, "Pig": 0.9}, {"Howl": 0.1}, {"howling": 0.2}),
        ({"Ding-dong": 0.4}, {"Doorbell": 0.4}, {"doorbell": 0.4}),
        ({"Shatter": 0.4, "Chink, clink": 0.3}, {"Shatter": 0.4}, {"breaking_glass": 0.4}),
        ({"Shatter": 0.4, "Chink, clink": 0.5}, {"Shatter": 0.4}, {}),  # just the dishes
        ({"Speech": 0.9, "Whimper": 0.9}, {"Speech": 0.9, "Whimper": 0.9}, {}),
    ],
)
def test_scores_of_other_sounds(classify, monkeypatch, first, second, expected):
    everything = Classifier(sounds=SOUNDS)
    hearings = [labelled(classify, first), labelled(classify, second)]
    monkeypatch.setattr(everything, "scores", lambda _: hearings.pop(0))
    scores = everything(np.zeros(WINDOW, np.float32)).scores
    assert scores == pytest.approx({"barking": 0} | dict.fromkeys(SOUNDS, 0) | expected)


def test_other_sounds_change_nothing_about_barks(classify):
    everything = Classifier(sounds=SOUNDS)
    for name in ("dog", "baby"):
        for window in audio_file(FIXTURES / f"{name}.wav"):
            assert everything(window.samples).score == classify(window.samples).score
            assert classify(window.samples).others == {}


@pytest.mark.parametrize(
    ("first", "runs", "expected"),
    [
        ({"Dog": 0.009}, 1, 0),  # the root of 0.009 is below 0.1, whatever comes second
        ({"Dog": 0.011}, 2, 0.105),
        ({"Dog": 0.4}, 2, 0.632),
        ({"Dog": 0.4, "Pig": 0.5}, 1, 0),
        ({"Howl": 0.3, "Dog": 0.009}, 2, 0),  # the howl needs it, and the dog stays at 0
    ],
)
def test_the_model_runs_again_only_if_that_can_change_the_log(
    classify, monkeypatch, config, first, runs, expected
):
    config.sounds.howling = True
    frugal = Classifier(sounds=config.sounds.chosen)
    everything = dict.fromkeys(classify.labels, 1.0)
    hearings = [labelled(classify, first), labelled(classify, everything)]
    monkeypatch.setattr(frugal, "scores", lambda _: hearings.pop(0))
    heard = frugal(np.zeros(WINDOW, np.float32), floors(config))
    assert heard.score == pytest.approx(expected, abs=0.001)
    assert 2 - len(hearings) == runs


def test_floors_are_the_lowest_scores_that_the_log_uses(config):
    config.sounds.doorbell = True
    config.detection.threshold, config.detection.release = 0.3, 0.2
    assert floors(config) == {"barking": 0.2, "doorbell": 0.1}
    assert floors(config, calibrate=True) == {"barking": 0.05, "doorbell": 0.1}
    config.detection.release = 0.02
    assert floors(config, calibrate=True)["barking"] == 0.02


@pytest.mark.parametrize("only_own_dog", [False, True])
def test_no_bout_depends_on_a_score_below_its_floor(config, only_own_dog):
    config.sounds.howling = True
    config.detection.only_own_dog = only_own_dog
    config.detection.threshold, config.detection.release = 0.3, 0.15
    config.detection.merge_gap = 2
    lowest = floors(config)
    random = np.random.default_rng(0)
    exact, floored = Trackers(config), Trackers(config)
    started = 0
    for i in range(5000):
        scores = {kind: float(random.uniform(0, 0.5)) for kind in lowest}
        kept = {kind: score if score >= lowest[kind] else 0.0 for kind, score in scores.items()}
        at, own = i * 0.5, float(random.normal())
        changes = exact.update(at, at + 0.975, scores, own)
        assert floored.update(at, at + 0.975, kept, own) == changes
        started += sum(c.kind == "started" for c in changes)
    assert started > 100


@pytest.mark.parametrize("calibrate", [False, True])
def test_run_stores_the_same_as_with_exact_scores(
    tmp_path, config, classify, monkeypatch, calibrate
):
    source = day_with_a_dog(tmp_path)
    dog = np.concatenate([w.samples[:HOP] for w in audio_file(FIXTURES / "dog.wav")])
    day = np.concatenate([w.samples[:HOP] for w in audio_file(source)])
    write_wav(source, np.concatenate([day, dog * 0.02]))  # too faint for a bout
    exact = run(
        config,
        audio_file(source, start=1000),
        lambda window, floors: classify(window),  # without them
        calibrate=calibrate,
    )

    calls = []

    class Counting(Classifier):
        def scores(self, window):
            calls.append(1)
            return super().scores(window)

    path = tmp_path / "config.toml"
    path.write_text(f"[storage]\ndatabase = '{tmp_path / 'frugal.db'}'\n")
    monkeypatch.setattr(cli, "Classifier", Counting)
    monkeypatch.setattr(cli, "microphone", lambda _: audio_file(source, start=1000))
    monkeypatch.setattr(cli.signal, "signal", lambda *_: None)
    assert cli.main(["--config", str(path), "run", *["--calibrate"] * calibrate]) == 0

    stored = Store(tmp_path / "frugal.db")
    assert stored.bouts(0, 1e10) == exact.bouts(0, 1e10) != []
    assert stored.calibration() == exact.calibration()
    assert any(row[2] < 0.1 for row in stored.calibration()) == calibrate
    windows = sum(1 for _ in audio_file(source))
    assert windows < len(calls) < 1.5 * windows


def scripted(*scores):
    """Windows and a classifier that hears `scores` in them, one for each window."""
    windows = [
        Window(1000 + i * 0.5, np.full(WINDOW, 0.01, np.float32)) for i in range(len(scores))
    ]
    results = iter([Result(s.get("barking", 0), "", {"howling": s["howling"]}) for s in scores])
    return windows, lambda *_: next(results)


def test_two_sounds_at_once_are_two_bouts(config):
    config.sounds.howling = True
    config.storage.save_clips = True
    quiet, howl, both, bark = (
        {"howling": h, "barking": b} for h, b in ((0, 0), (0.5, 0), (0.6, 0.9), (0, 0.8))
    )
    timeline = [quiet, howl, howl, both, both, both, bark, bark, quiet]
    windows, hears = scripted(*timeline)
    store = run(config, windows, hears)
    assert store.other_sounds(0, 1e10) == [Bout(1000.5, 1003.475, 0.6, kind="howling")]
    assert store.bouts(0, 1e10) == [Bout(1001.5, 1004.475, 0.9)]
    assert len(list(config.clips_dir.iterdir())) == 1  # of the barking


def test_other_sounds_never_save_audio(config):
    config.sounds.howling = True
    config.storage.save_clips = True
    windows, hears = scripted(*[{"howling": 0.9}] * 5)
    assert len(run(config, windows, hears).other_sounds(0, 1e10)) == 1
    assert not config.clips_dir.exists()


def test_the_threshold_for_barks_is_not_used_for_other_sounds(config):
    config.sounds.howling = True
    config.detection.threshold = config.detection.release = 0.9
    windows, hears = scripted(*[{"howling": 0.2, "barking": 0.2}] * 5)
    store = run(config, windows, hears)
    assert len(store.other_sounds(0, 1e10)) == 1 and store.bouts(0, 1e10) == []


def test_analyze_names_the_sounds_that_are_on(tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.toml"
    path.write_text("[sounds]\nhowling = true\n")
    windows, hears = scripted(*[{"howling": 0.9}] * 5)
    asked = []
    monkeypatch.setattr(cli, "download_model", lambda: None)
    monkeypatch.setattr(cli, "Classifier", lambda sounds, **_: asked.extend(sounds) or hears)
    monkeypatch.setattr(cli, "audio_file", lambda *_, **__: windows)
    assert cli.main(["--config", str(path), "analyze", "x.wav"]) == 0
    sentence, facts, howl = capsys.readouterr().out.splitlines()
    assert asked == ["howling"]
    assert sentence == "No barking. Also heard: howling once." and facts.startswith("0 bouts")
    assert howl.endswith("  howling")


def rms(samples):
    return np.sqrt(np.mean(samples**2))


def test_denoise_takes_steady_noise_and_leaves_the_bark():
    noise = np.random.default_rng(0).normal(0, 0.05, WINDOW).astype(np.float32)
    middle = slice(6000, 9000)
    bark = np.zeros(WINDOW, np.float32)
    t = np.arange(3000) / SAMPLE_RATE
    bark[middle] = 0.3 * np.sin(2 * np.pi * 700 * t)
    assert len(denoise(noise)) == WINDOW
    assert rms(denoise(noise)) < 0.3 * rms(noise)
    cleaned = denoise(bark + noise)
    assert rms(cleaned[:5000]) < 0.3 * rms(noise)
    assert rms(cleaned[middle] - bark[middle]) < 0.2 * rms(bark[middle])


def test_denoise_leaves_silence_silent_and_a_clean_bark_as_it_was():
    assert not denoise(np.zeros(WINDOW, np.float32)).any()
    bark = np.zeros(WINDOW, np.float32)
    bark[6000:9000] = np.random.default_rng(0).normal(0, 0.3, 3000)
    assert denoise(bark) == pytest.approx(bark, abs=1e-5)


def test_no_audio_is_written_by_default(tmp_path, config, classify):
    source = day_with_a_dog(tmp_path)
    run(config, audio_file(source), classify)
    files = {p.name for p in tmp_path.rglob("*") if p.is_file()} - {source.name}
    assert {f for f in files if not f.startswith("log.db")} == set()


def test_save_clips_writes_one_playable_clip_per_bout(tmp_path, config, classify):
    config.storage.save_clips = True
    run(config, audio_file(day_with_a_dog(tmp_path), start=1000), classify)
    clips = sorted((tmp_path / "clips").glob("*.wav"))
    assert len(clips) == 2
    assert max(classify(w.samples).score for w in audio_file(clips[0])) >= 0.4


def test_calibration_keeps_scores_that_are_too_low_for_a_bark(tmp_path, config, classify):
    # The classifier may leave out what doesn't matter. While calibrating, less is left out.
    config.detection.threshold = config.detection.release = 0.9
    source = day_with_a_dog(tmp_path)
    stored = run(config, audio_file(source), classify, calibrate=True).calibration()
    exact = [classify(window.samples).score for window in audio_file(source)]
    assert [row[2] for row in stored] == [score for score in exact if score >= 0.05]
    assert min(row[2] for row in stored) < config.detection.release


def test_calibration_rows_only_when_asked(tmp_path, config, classify):
    source = day_with_a_dog(tmp_path)
    assert run(config, audio_file(source), classify).calibration() == []
    store = run(config, audio_file(source), classify, calibrate=True)
    rows = store.calibration()
    assert rows and all(r[2] >= 0.05 for r in rows)
    assert store.calibration_scoring() == SCORING


def test_bout_survives_a_crash(config, classify):
    def dies():
        # The bark is in the last two of these five windows.
        yield from list(audio_file(FIXTURES / "dog.wav", start=1000))[:5]
        raise CaptureError("unplugged")

    with pytest.raises(CaptureError):
        run(config, dies(), classify)
    assert len(Store(config.database).bouts(0, 1e10)) == 1


def test_gap_in_listening_starts_a_new_session(config):
    hiss = np.full(WINDOW, 0.01, np.float32)
    times = [0, 0.5, 1, 500, 500.5]
    store = run(config, [Window(t, hiss) for t in times], lambda *_: Result(0, "Silence"))
    assert store.db.execute("SELECT COUNT(*) FROM sessions").fetchone() == (2,)
    assert store.listened(0, 1000) == pytest.approx(1.975 + 1.475)


def test_analyze(tmp_path, capsys, classify):
    assert cli.main(["analyze", str(FIXTURES / "dog.wav")]) == 0
    sentence, facts, _ = capsys.readouterr().out.splitlines()
    assert sentence.startswith("Barked once, for ") and facts.startswith("1 bout in 5 s")
    assert cli.main(["analyze", str(FIXTURES / "baby.wav")]) == 0
    sentence, facts = capsys.readouterr().out.splitlines()
    assert sentence == "Quiet for the whole recording." and facts.startswith("0 bouts")
    assert cli.main(["analyze", str(tmp_path / "missing.wav")]) == 1


@pytest.mark.parametrize("factor", [2, 3])
def test_decimator_keeps_speech_band_and_removes_aliases(factor):
    rate = SAMPLE_RATE * factor
    t = np.arange(rate) / rate

    def level(freq):
        tone = np.sin(2 * np.pi * freq * t).astype(np.float32)
        decimate = Decimator(factor)
        out = np.concatenate([decimate(b) for b in tone.reshape(10, -1)])
        assert len(out) == SAMPLE_RATE
        return np.sqrt(np.mean(out[1000:] ** 2)) * np.sqrt(2)

    assert level(1000) == pytest.approx(1, abs=0.02)
    assert level(6000) == pytest.approx(1, abs=0.05)
    assert level(10_000) < 0.01  # would fold back into the audible band


def test_no_microphone_is_said_plainly(monkeypatch):
    class PortAudioError(Exception):
        pass

    def nothing(device=None, **kwargs):
        raise PortAudioError("Error querying device -1")

    sd = SimpleNamespace(
        PortAudioError=PortAudioError, query_devices=nothing, check_input_settings=nothing
    )
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    with pytest.raises(CaptureError, match="no microphone found"):
        next(microphone())


def test_short_file_is_padded(tmp_path):
    write_wav(tmp_path / "short.wav", np.ones(100, np.float32) * 0.1)
    (window,) = audio_file(tmp_path / "short.wav")
    assert len(window.samples) == WINDOW


def test_clip_stays_short_after_the_clock_is_set_back(tmp_path):
    recorder = ClipRecorder(tmp_path)
    noise = np.full(WINDOW, 0.1, np.float32)
    hop = HOP / SAMPLE_RATE
    for start in (10_000, 9_400):
        for i in range(300):
            recorder.feed(Window(start + i * hop, noise))
    recorder.started()
    recorder.ended(Bout(9_500, 9_501, 0.9))
    (clip,) = tmp_path.glob("*.wav")
    assert clip.stat().st_size < 4 * SAMPLE_RATE * 2
    if sys.platform != "win32":  # there, access follows the folder, and the mode says nothing
        assert clip.stat().st_mode & 0o077 == 0


def test_muted_microphone_is_not_listening(config):
    def windows():
        for i in range(400):
            level = 0.0 if 100 <= i < 300 else 0.01
            yield Window(i * 0.5, np.full(WINDOW, level, np.float32))

    store = run(config, windows(), lambda *_: Result(0, "Silence"))
    assert store.listened(0, 1000) == pytest.approx(100, abs=2)


def test_clock_set_back_while_muted(config):
    def windows():
        for i in range(120):
            yield Window(5000 + i * 0.5, np.full(WINDOW, 0.01, np.float32))
        for i in range(20):
            yield Window(5060 + i * 0.5, np.zeros(WINDOW, np.float32))
        for i in range(200):
            yield Window(1470 + i * 0.5, np.zeros(WINDOW, np.float32))

    store = run(config, windows(), lambda *_: Result(0, "Silence"))
    assert store.listened(0, 10_000) == pytest.approx(70, abs=2)


def test_damaged_model_is_replaced(tmp_path, classify):
    path = tmp_path / "yamnet.tflite"
    path.write_bytes(b"")
    Classifier(download_model(path))


def test_unwritable_clips_folder_does_not_stop_the_logger(config, classify, tmp_path, caplog):
    (tmp_path / "clips").write_text("a file where the folder should be")
    config.storage.save_clips = True
    store = run(config, audio_file(day_with_a_dog(tmp_path), start=1000), classify)
    assert len(store.bouts(0, 1e10)) == 2
    assert "could not save a clip" in caplog.text and "bark-" not in caplog.text


def test_failed_clip_write_leaves_no_partial_file_and_no_bark_time_in_log(tmp_path, monkeypatch, caplog):
    def full_disk(path, samples):
        Path(path).write_bytes(b"RIFF")  # cut off
        raise OSError(28, "No space left on device", str(path))

    monkeypatch.setattr("barklog.daemon.write_wav", full_disk)
    recorder = ClipRecorder(tmp_path)
    recorder.feed(Window(1000, np.full(WINDOW, 0.1, np.float32)))
    recorder.started()
    recorder.ended(Bout(1000, 1001, 0.9))
    assert list(tmp_path.glob("bark-*.wav")) == []
    assert "No space left" in caplog.text and "bark-" not in caplog.text
