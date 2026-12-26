"""The real pipeline on real sound. Skipped if the model cannot be fetched."""

from pathlib import Path

import numpy as np
import pytest

from barklog import cli
from barklog.capture import CaptureError, Decimator, Window, audio_file, write_wav
from barklog.classify import (
    HOP,
    SAMPLE_RATE,
    WINDOW,
    Classifier,
    ModelError,
    Result,
    download_model,
)
from barklog.config import Config
from barklog.daemon import ClipRecorder, listen
from barklog.events import Bout
from barklog.notify import Notifier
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


def test_calibration_rows_only_when_asked(tmp_path, config, classify):
    source = day_with_a_dog(tmp_path)
    assert run(config, audio_file(source), classify).calibration() == []
    rows = run(config, audio_file(source), classify, calibrate=True).calibration()
    assert rows and all(r[2] >= 0.05 for r in rows)


def test_bout_survives_a_crash(config, classify):
    def dies():
        yield from list(audio_file(FIXTURES / "dog.wav", start=1000))[:4]
        raise CaptureError("unplugged")

    with pytest.raises(CaptureError):
        run(config, dies(), classify)
    assert len(Store(config.database).bouts(0, 1e10)) == 1


def test_gap_in_listening_starts_a_new_session(config):
    hiss = np.full(WINDOW, 0.01, np.float32)
    times = [0, 0.5, 1, 500, 500.5]
    store = run(config, [Window(t, hiss) for t in times], lambda _: Result(0, "Silence"))
    assert store.db.execute("SELECT COUNT(*) FROM sessions").fetchone() == (2,)
    assert store.listened(0, 1000) == pytest.approx(1.975 + 1.475)


def test_analyze(tmp_path, capsys, classify):
    assert cli.main(["analyze", str(FIXTURES / "dog.wav")]) == 0
    assert capsys.readouterr().out.startswith("1 bout in 5 s")
    assert cli.main(["analyze", str(FIXTURES / "baby.wav")]) == 0
    assert capsys.readouterr().out.startswith("0 bouts")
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
    assert clip.stat().st_mode & 0o077 == 0


def test_muted_microphone_is_not_listening(config):
    def windows():
        for i in range(400):
            level = 0.0 if 100 <= i < 300 else 0.01
            yield Window(i * 0.5, np.full(WINDOW, level, np.float32))

    store = run(config, windows(), lambda _: Result(0, "Silence"))
    assert store.listened(0, 1000) == pytest.approx(100, abs=2)


def test_clock_set_back_while_muted(config):
    def windows():
        for i in range(120):
            yield Window(5000 + i * 0.5, np.full(WINDOW, 0.01, np.float32))
        for i in range(20):
            yield Window(5060 + i * 0.5, np.zeros(WINDOW, np.float32))
        for i in range(200):
            yield Window(1470 + i * 0.5, np.zeros(WINDOW, np.float32))

    store = run(config, windows(), lambda _: Result(0, "Silence"))
    assert store.listened(0, 10_000) == pytest.approx(70, abs=2)


def test_damaged_model_is_replaced(tmp_path, classify):
    path = tmp_path / "yamnet.tflite"
    path.write_bytes(b"")
    Classifier(download_model(path))
