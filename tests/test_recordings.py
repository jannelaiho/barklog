"""Recordings of any length. No sound model and no real ffmpeg needed."""

import io
import struct
import sys
import threading
import tracemalloc
import wave

import numpy as np
import pytest

from barklog import cli
from barklog.capture import BLOCK, CaptureError, audio_file, write_wav
from barklog.classify import HOP, SAMPLE_RATE, WINDOW, Result

HOUR = 3600 * SAMPLE_RATE


@pytest.fixture
def loud_is_a_bark(monkeypatch, tmp_path):
    """Swap the sound model for one that takes any loud window for a dog."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(cli, "download_model", lambda: None)
    monkeypatch.setattr(
        cli, "Classifier", lambda: lambda samples: Result(float(samples.max() > 0.5), "Dog")
    )


@pytest.fixture
def ffmpeg(monkeypatch, tmp_path):
    """Put a stand-in for ffmpeg on the PATH that runs the given Python code."""

    def install(code):
        folder = tmp_path / "bin"
        folder.mkdir()
        script = folder / "ffmpeg"
        script.write_text(f"#!{sys.executable}\nimport sys\n{code}\n")
        script.chmod(0o755)
        monkeypatch.setenv("PATH", str(folder))
        recording = tmp_path / "phone.m4a"
        recording.write_bytes(b"not a WAV")
        return recording

    return install


def recording_with_barks(path, length, *barks):
    """Silence, with half a second of noise at each of the given sample positions."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        done = 0
        for at in barks:
            w.writeframes(bytes(2 * (at - done)))
            w.writeframes(np.full(SAMPLE_RATE // 2, 30_000, "<i2").tobytes())
            done = at + SAMPLE_RATE // 2
        w.writeframes(bytes(2 * (length - done)))
    return path


def noise(length):
    return np.random.default_rng(0).uniform(-1, 1, length).astype("<f4")


def expected_windows(samples):
    count = 1 + max(0, -(-(len(samples) - WINDOW) // HOP))
    padded = np.pad(samples, (0, max(0, WINDOW + (count - 1) * HOP - len(samples))))
    return [padded[i * HOP : i * HOP + WINDOW] for i in range(count)]


@pytest.mark.parametrize(
    "length",
    [1, HOP, WINDOW - 1, WINDOW, WINDOW + 1, WINDOW + HOP, BLOCK, BLOCK + 1, 2 * BLOCK + 12_345],
)
def test_no_sample_is_lost_or_moved_between_blocks(tmp_path, ffmpeg, length):
    samples = noise(length)
    (tmp_path / "raw").write_bytes(samples.tobytes())
    recording = ffmpeg(f"sys.stdout.buffer.write(open({str(tmp_path / 'raw')!r}, 'rb').read())")
    write_wav(tmp_path / "a.wav", samples)

    for path, tolerance in ((recording, 0), (tmp_path / "a.wav", 1e-4)):
        windows = list(audio_file(path, start=1000))
        expected = expected_windows(samples)
        assert len(windows) == len(expected)
        for i, (window, right) in enumerate(zip(windows, expected, strict=True)):
            assert window.start == 1000 + i * HOP / SAMPLE_RATE
            np.testing.assert_allclose(window.samples, right, rtol=0, atol=tolerance)


def test_analyze_a_long_recording(tmp_path, capsys, loud_is_a_bark):
    across_two_blocks = 6 * BLOCK - SAMPLE_RATE // 4
    near_the_end = HOUR + 125 * SAMPLE_RATE
    length = HOUR + 130 * SAMPLE_RATE
    path = recording_with_barks(tmp_path / "day.wav", length, across_two_blocks, near_the_end)
    before = sorted(tmp_path.rglob("*"))

    tracemalloc.start()
    try:
        assert cli.main(["analyze", str(path)]) == 0
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    sentence, first, *bouts = capsys.readouterr().out.splitlines()
    assert sentence.startswith("Barked 2×, longest ")
    assert sentence.endswith(" into the recording, quiet otherwise.")
    assert first.startswith("2 bouts in 1 h 2 min")
    assert [b.split()[:2] for b in bouts] == [["at", "0:58"], ["at", "1:02:04"]]
    assert bouts[0].index("peak") == bouts[1].index("peak")
    assert peak < 10e6  # the whole file would be over 200 MB
    assert sorted(tmp_path.rglob("*")) == before


def test_started_shows_clock_times_also_past_midnight(tmp_path, capsys, loud_is_a_bark):
    barks = (90 * SAMPLE_RATE, HOUR)
    path = recording_with_barks(tmp_path / "night.wav", HOUR + BLOCK, *barks)
    assert cli.main(["analyze", str(path), "--started", "23:05"]) == 0
    bouts = capsys.readouterr().out.splitlines()[2:]
    assert [b.split()[:2] for b in bouts] == [["at", "23:06"], ["at", "00:04"]]


@pytest.mark.parametrize(
    ("started", "at"),
    [(["--started", "08:30"], "09:30"), ([], "1:00:29 into the recording")],
)
def test_one_sentence_sums_up_the_recording(tmp_path, capsys, loud_is_a_bark, started, at):
    # The second bout, of two barks 3 seconds apart, is the longest.
    barks = (90 * SAMPLE_RATE, HOUR + 30 * SAMPLE_RATE, HOUR + 33 * SAMPLE_RATE)
    path = recording_with_barks(tmp_path / "day.wav", HOUR + 5 * BLOCK, *barks)
    assert cli.main(["analyze", str(path), *started]) == 0
    sentence, _, _, longest = capsys.readouterr().out.splitlines()
    length = " ".join(longest.split()[2:4])
    assert sentence == f"Barked 2×, longest {length} at {at}, quiet otherwise."


@pytest.mark.parametrize(
    ("barks", "expected"),
    [
        ((), "Quiet in what could be read, but part of the recording is lost."),
        ((90 * SAMPLE_RATE,), " at 08:31, but part of the recording is lost."),
    ],
)
def test_a_recording_cut_short_is_not_called_quiet(
    tmp_path, capsys, loud_is_a_bark, barks, expected
):
    path = recording_with_barks(tmp_path / "cut.wav", 12 * BLOCK, *barks)
    path.write_bytes(path.read_bytes()[: 44 + 2 * 10 * BLOCK])
    assert cli.main(["analyze", str(path), "--started", "08:30"]) == 0
    sentence = capsys.readouterr().out.splitlines()[0]
    assert sentence.endswith(expected) and "quiet otherwise" not in sentence


@pytest.mark.parametrize(
    ("tag", "channels", "width"),
    [(1, 2, 2), (1, 1, 3), (3, 1, 4), (0xFFFE, 2, 2)],  # 0xFFFE: Python 3.11 can't open it
)
def test_a_cut_wav_that_ffmpeg_reads_in_silence_is_noticed(
    tmp_path, ffmpeg, capsys, caplog, loud_is_a_bark, tag, channels, width
):
    ffmpeg("sys.stdout.buffer.write(bytes(4 * 160_000))")
    frame = channels * width
    size = 125 * 48_000 * frame
    fmt = struct.pack("<HHIIHH", tag, channels, 48_000, 48_000 * frame, frame, 8 * width)
    if tag == 0xFFFE:
        fmt += struct.pack("<HHI", 22, 16, 3) + bytes.fromhex("0100000000001000800000aa00389b71")
    chunks = b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"note\x03\0\0\0abc\0"
    header = b"RIFF" + struct.pack("<I", size) + b"WAVE" + chunks
    path = tmp_path / "cut.wav"
    with path.open("wb") as f:
        f.write(header + b"data" + struct.pack("<I", size))
        f.truncate(f.tell() + 10 * 48_000 * frame)
    assert cli.main(["analyze", str(path)]) == 0
    sentence = capsys.readouterr().out.splitlines()[0]
    assert sentence == "Quiet in what could be read, but part of the recording is lost."
    assert "cut short: 115 s" in caplog.text


def test_a_damaged_phone_recording_is_not_called_quiet(ffmpeg, capsys, loud_is_a_bark):
    recording = ffmpeg(
        "print('bad frame', file=sys.stderr); sys.stdout.buffer.write(bytes(4 * 160_000))"
    )
    assert cli.main(["analyze", str(recording)]) == 0
    sentence = capsys.readouterr().out.splitlines()[0]
    assert sentence == "Quiet in what could be read, but part of the recording is lost."


def test_output_in_an_encoding_without_the_times_sign(tmp_path, monkeypatch, loud_is_a_bark):
    path = recording_with_barks(tmp_path / "day.wav", 9 * BLOCK, 0, 6 * BLOCK)
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1251")
    monkeypatch.setattr("sys.stdout", out)
    assert cli.main(["analyze", str(path)]) == 0
    out.flush()
    assert out.buffer.getvalue().startswith(b"Barked 2?, longest ")


def test_a_single_bark_in_a_recording(tmp_path, capsys, loud_is_a_bark):
    path = recording_with_barks(tmp_path / "day.wav", 12 * BLOCK, 90 * SAMPLE_RATE)
    assert cli.main(["analyze", str(path), "--started", "08:30"]) == 0
    sentence = capsys.readouterr().out.splitlines()[0]
    assert sentence.startswith("Barked once, for ")
    assert sentence.endswith(" at 08:31, quiet otherwise.")


@pytest.mark.parametrize("started", [[], ["--started", "08:30"]])
def test_a_quiet_recording_says_nothing_about_the_day(tmp_path, capsys, loud_is_a_bark, started):
    path = recording_with_barks(tmp_path / "quiet.wav", 2 * BLOCK)
    assert cli.main(["analyze", str(path), *started]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "Quiet for the whole recording." and len(out) == 2


@pytest.mark.parametrize("text", ["25:00", "8.30", "noon", ""])
def test_started_refuses_what_is_not_a_time(text, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["analyze", "day.wav", "--started", text])
    assert e.value.code == 2
    assert "is not a time like 08:30" in capsys.readouterr().err


def test_ffmpeg_output_is_not_held_in_memory(ffmpeg):
    recording = ffmpeg("for _ in range(60): sys.stdout.buffer.write(bytes(4 * 160_000))")
    tracemalloc.start()
    try:
        assert sum(1 for _ in audio_file(recording)) == 60 * BLOCK // HOP
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 10e6  # all of it would be 38 MB


def test_ffmpeg_failing_halfway_is_an_error(ffmpeg, capsys, loud_is_a_bark):
    recording = ffmpeg("sys.stdout.buffer.write(bytes(4 * 400_000)); sys.exit('disk on fire')")
    assert cli.main(["analyze", str(recording)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "cannot read" in err and "disk on fire" in err


def test_many_ffmpeg_complaints_neither_hang_nor_stay_silent(ffmpeg, caplog):
    code = "for _ in range(50_000): print('bad frame', file=sys.stderr)\n"
    recording = ffmpeg(code + "sys.stdout.buffer.write(bytes(4 * 160_000))")
    assert len(list(audio_file(recording))) > 1
    assert "too early" in caplog.text and caplog.text.count("bad frame") == 5


def test_stopping_early_ends_ffmpeg(ffmpeg):
    recording = ffmpeg("while True: sys.stdout.buffer.write(bytes(65_536))")
    threads = threading.active_count()
    windows = audio_file(recording)
    next(windows)
    windows.close()
    assert threading.active_count() == threads


def test_missing_ffmpeg_is_explained(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    (tmp_path / "phone.m4a").write_bytes(b"not a WAV")
    with pytest.raises(CaptureError, match="needs ffmpeg"):
        next(audio_file(tmp_path / "phone.m4a"))


def test_wav_cut_short_in_the_middle_of_a_sample(tmp_path, caplog):
    path = tmp_path / "cut.wav"
    write_wav(path, noise(WINDOW + 5 * SAMPLE_RATE))
    assert len(list(audio_file(path))) > 1 and not caplog.text
    path.write_bytes(path.read_bytes()[: 44 + 2 * WINDOW + 1])
    assert len(list(audio_file(path))) == 1
    assert "cut short: 5 s" in caplog.text


def wav_that_says_it_is_empty(path, rest):
    write_wav(path, noise(0))
    path.write_bytes(path.read_bytes() + rest)
    return path


# Silence looks like a row of empty chunks without a name.
@pytest.mark.parametrize("volume", [1, 0])
def test_wav_with_length_0_in_the_header_is_read_in_full(tmp_path, ffmpeg, caplog, volume):
    # The stand-in reads like the real ffmpeg here: all that follows the 44 bytes of header.
    ffmpeg(
        "import array\n"
        "pcm = array.array('h', open(sys.argv[sys.argv.index('-i') + 1], 'rb').read()[44:])\n"
        "array.array('f', (s / 32768 for s in pcm)).tofile(sys.stdout.buffer)"
    )
    write_wav(tmp_path / "right.wav", volume * noise(WINDOW + 3 * HOP))
    pcm = (tmp_path / "right.wav").read_bytes()[44:]
    path = wav_that_says_it_is_empty(tmp_path / "lost_power.wav", pcm)

    samples = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
    windows = [w.samples for w in audio_file(path)]
    np.testing.assert_array_equal(windows, expected_windows(samples))
    assert "says it is empty but is not" in caplog.text


@pytest.mark.parametrize(
    "rest", [b"", b"LIST\x04\0\0\0INFO", b"note\x03\0\0\0abc\0id3 \x01\0\0\0x"]
)
def test_wav_without_audio_says_so(tmp_path, monkeypatch, capsys, loud_is_a_bark, rest):
    monkeypatch.setenv("PATH", str(tmp_path))  # no ffmpeg needed
    path = wav_that_says_it_is_empty(tmp_path / "empty.wav", rest)
    assert cli.main(["analyze", str(path)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "holds no audio" in err


def test_no_audio_from_ffmpeg_says_so(ffmpeg):
    with pytest.raises(CaptureError, match="holds no audio"):
        next(audio_file(ffmpeg("")))


@pytest.mark.parametrize("size", [0xFFFFFFFF, 0x80000000, 0x7FFFFFFF, 0x7FFFF000])
def test_wav_of_unknown_length_is_not_called_cut_short(tmp_path, caplog, size):
    path = tmp_path / "streamed.wav"
    write_wav(path, noise(WINDOW))
    data = path.read_bytes()
    path.write_bytes(data[:40] + size.to_bytes(4, "little") + data[44:])
    assert len(list(audio_file(path))) == 1
    assert not caplog.text


def test_wav_that_stops_being_readable_is_an_error(tmp_path, monkeypatch, capsys, loud_is_a_bark):
    path = recording_with_barks(tmp_path / "card.wav", 3 * BLOCK)
    read = wave.Wave_read.readframes

    def card_pulled_out(self, n):
        if self.tell():
            raise OSError(5, "Input/output error")
        return read(self, n)

    monkeypatch.setattr(wave.Wave_read, "readframes", card_pulled_out)
    assert cli.main(["analyze", str(path)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "Input/output error" in err
