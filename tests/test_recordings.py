"""Recordings of any length. No sound model needed. Tests with the real ffmpeg say so."""

import io
import shutil
import struct
import subprocess
import sys
import threading
import tracemalloc
import wave
from pathlib import Path

import numpy as np
import pytest

from barklog import cli
from barklog.capture import BLOCK, CaptureError, _Messages, _Timeline, audio_file, write_wav
from barklog.classify import HOP, SAMPLE_RATE, WINDOW, Result

HOUR = 3600 * SAMPLE_RATE

# The stand-in for ffmpeg writes Matroska like the real one, with this at the top of its code.
STAND_IN = """
import sys

now = 0  # in samples
last = 0  # in milliseconds

def element(name, content, size=None):
    size = (1 << 56 | len(content)).to_bytes(8, "big") if size is None else size
    sys.stdout.buffer.write(bytes.fromhex(name) + size + content)

def audio(data):
    global now, last
    for i in range(0, len(data), 40_000):
        if now == 0:
            element("1A45DFA3", b"header")
            element("18538067", b"", b"\\x01" + b"\\xff" * 7)  # a segment of unknown length
            element("1654AE6B", b"track")
        packet = data[i : i + 40_000]
        last = ms = max(last, now // 16)  # like the real one, never back in time
        element("1F43B675", b"", b"\\xff")  # a cluster of unknown length
        element("E7", max(0, ms - 7).to_bytes(5, "big"))
        element("A3", b"\\x81" + min(7, ms).to_bytes(2, "big") + b"\\x80" + packet)
        now += len(packet) // 4

def skip(seconds):
    global now
    now += int(seconds * 16_000)

def say(*lines):
    for line in lines:
        print(line, file=sys.stderr, flush=True)

def lasts(seconds, start=0):
    say(f"[info]   Duration: 00:{seconds // 60:02}:{seconds % 60:02}.00, start: {start}.000000")

"""


@pytest.fixture
def loud_is_a_bark(monkeypatch, tmp_path):
    """Swap the sound model for one that takes any loud window for a dog."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(cli, "download_model", lambda: None)
    monkeypatch.setattr(
        cli, "Classifier", lambda **_: lambda samples: Result(float(samples.max() > 0.5), "Dog")
    )


@pytest.fixture
def ffmpeg(monkeypatch, tmp_path):
    """Put a stand-in for ffmpeg on the PATH that runs the given Python code."""

    def install(code):
        folder = tmp_path / "bin"
        folder.mkdir()
        script = folder / "ffmpeg"
        script.write_text(f"#!{sys.executable}\n{STAND_IN}{code}\n")
        script.chmod(0o755)
        monkeypatch.setenv("PATH", str(folder))
        if sys.platform == "win32":  # can't run a script by its name
            start = subprocess.Popen
            monkeypatch.setattr(
                subprocess,
                "Popen",
                lambda command, **options: start([sys.executable, script, *command[1:]], **options),
            )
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
    recording = ffmpeg(f"audio(open({str(tmp_path / 'raw')!r}, 'rb').read())")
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
    ffmpeg("audio(bytes(4 * 160_000))")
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
    recording = ffmpeg("say('[aac @ 0x1] [error] bad frame'); audio(bytes(4 * 160_000))")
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
    recording = ffmpeg("for _ in range(60): audio(bytes(4 * 160_000))")
    tracemalloc.start()
    try:
        assert sum(1 for _ in audio_file(recording)) == 60 * BLOCK // HOP
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 10e6  # all of it would be 38 MB


def test_ffmpeg_failing_halfway_is_an_error(ffmpeg, capsys, loud_is_a_bark):
    recording = ffmpeg("audio(bytes(4 * 400_000)); sys.exit('disk on fire')")
    assert cli.main(["analyze", str(recording)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "cannot read" in err and "disk on fire" in err


def test_many_ffmpeg_complaints_neither_hang_nor_stay_silent(ffmpeg, caplog):
    code = "for _ in range(50_000): say('[aac @ 0x1] [error] bad frame')\n"
    recording = ffmpeg(code + "audio(bytes(4 * 160_000))")
    assert len(list(audio_file(recording))) > 1
    assert "wrong time" in caplog.text and caplog.text.count("bad frame") == 5


def test_stopping_early_ends_ffmpeg(ffmpeg):
    recording = ffmpeg("while True: audio(bytes(65_536))")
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
def test_wav_with_length_0_in_the_header_is_read_in_full(tmp_path, caplog, volume):
    write_wav(tmp_path / "right.wav", volume * noise(WINDOW + 3 * HOP))
    pcm = (tmp_path / "right.wav").read_bytes()[44:]
    path = wav_that_says_it_is_empty(tmp_path / "lost_power.wav", pcm)

    samples = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
    windows = [w.samples for w in audio_file(path)]
    np.testing.assert_array_equal(windows, expected_windows(samples))
    assert "holds more than it says" in caplog.text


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

    class CardPulledOut(io.BufferedReader):
        def read(self, size=-1):
            if self.tell() > BLOCK:
                raise OSError(5, "Input/output error")
            return super().read(size)

    monkeypatch.setattr(Path, "open", lambda self, mode: CardPulledOut(io.FileIO(self)))
    assert cli.main(["analyze", str(path)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "Input/output error" in err


def changed(path, *changes):
    """A copy of a WAV with other numbers at the given places in its header."""
    data = bytearray(path.read_bytes())
    for at, number in changes:
        data[at : at + 4] = number.to_bytes(4, "little")
    copy = path.with_name("changed.wav")
    copy.write_bytes(data)
    return copy


FILE_LENGTH, BYTE_RATE, AUDIO_LENGTH = 4, 28, 40


@pytest.mark.parametrize("audio_length", [None, 0xFFFFFFFF, 0])
@pytest.mark.parametrize("file_length", [36, 0])
def test_wav_with_a_wrong_file_length_is_read_in_full(tmp_path, caplog, file_length, audio_length):
    path = tmp_path / "right.wav"
    write_wav(path, noise(WINDOW + 3 * HOP))
    right = [w.samples for w in audio_file(path)]
    changes = [(FILE_LENGTH, file_length)]
    if audio_length is not None:
        changes.append((AUDIO_LENGTH, audio_length))
    windows = [w.samples for w in audio_file(changed(path, *changes))]
    np.testing.assert_array_equal(windows, right)
    assert ("holds more than it says" in caplog.text) == (audio_length == 0)


def test_wav_without_audio_and_without_lengths_says_so(tmp_path):
    path = wav_that_says_it_is_empty(tmp_path / "empty.wav", b"LIST\x04\0\0\0INFO")
    with pytest.raises(CaptureError, match="holds no audio"):
        next(audio_file(changed(path, (FILE_LENGTH, 0))))


def test_wav_with_more_audio_than_it_says_is_read_in_full(tmp_path, caplog):
    path = tmp_path / "right.wav"
    write_wav(path, noise(5 * SAMPLE_RATE))
    right = [w.samples for w in audio_file(path)]
    assert not caplog.text
    windows = [w.samples for w in audio_file(changed(path, (AUDIO_LENGTH, 2 * SAMPLE_RATE)))]
    np.testing.assert_array_equal(windows, right)
    assert "holds more than it says" in caplog.text


def test_what_follows_the_audio_in_a_wav_is_not_taken_for_sound(tmp_path, caplog):
    path = tmp_path / "right.wav"
    write_wav(path, noise(WINDOW))
    data = path.read_bytes()
    for rest in (b"LIST" + struct.pack("<I", 90_000) + bytes(90_000), b"TAG" + bytes(125)):
        path.write_bytes(data + rest)
        assert len(list(audio_file(path))) == 1
    assert not caplog.text


@pytest.mark.parametrize(
    ("changes", "lost"),
    [
        ([(AUDIO_LENGTH, 10 * SAMPLE_RATE + 44)], False),
        ([(AUDIO_LENGTH, 20 * SAMPLE_RATE)], True),
        ([(AUDIO_LENGTH, 20 * SAMPLE_RATE), (BYTE_RATE, 0)], True),
    ],
)
def test_only_a_wav_that_lacks_audio_is_called_cut_short(tmp_path, caplog, changes, lost):
    path = tmp_path / "right.wav"
    write_wav(path, noise(5 * SAMPLE_RATE))
    losses = []
    list(audio_file(changed(path, *changes), on_loss=lambda: losses.append(1)))
    assert bool(losses) == lost == ("cut short: 5 s" in caplog.text)


def test_cut_wav_for_more_than_4_gb_is_noticed(tmp_path, caplog):
    path = tmp_path / "right.wav"
    write_wav(path, noise(5 * SAMPLE_RATE))
    data = path.read_bytes()
    for seconds in (5, 200_000):
        size = seconds * 2 * SAMPLE_RATE
        ds64 = b"ds64" + struct.pack("<IQQQI", 28, size + 72, size, size // 2, 0)
        long = b"RF64\xff\xff\xff\xffWAVE" + ds64 + data[12:40] + b"\xff\xff\xff\xff" + data[44:]
        path.write_bytes(long)
        losses = []
        list(audio_file(path, on_loss=lambda losses=losses: losses.append(1)))
        assert bool(losses) == (seconds > 5)
    assert "cut short: 199995 s" in caplog.text


def test_wav_with_the_long_form_of_the_header_needs_no_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    path = tmp_path / "right.wav"
    write_wav(path, noise(WINDOW))
    data = path.read_bytes()
    guid = bytes.fromhex("0100000000001000800000aa00389b71")
    fmt = struct.pack("<IH", 40, 0xFFFE) + data[22:36] + struct.pack("<HHI", 22, 16, 4) + guid
    path.write_bytes(data[:16] + fmt + data[36:])
    assert len(list(audio_file(path))) == 1


def test_wav_for_ffmpeg_that_was_not_finished_is_read_to_its_end(tmp_path, ffmpeg, caplog):
    ffmpeg(
        "ignore = sys.argv[sys.argv.index('-ignore_length') + 1]\n"
        "audio(bytes(4 * 16_000 * (5 if ignore == '1' else 2)))"
    )
    path = tmp_path / "stereo.wav"
    with wave.open(str(path), "wb") as w:
        w.setparams((2, 2, 48_000, 0, "NONE", ""))
        w.writeframes(noise(5 * 48_000).tobytes())
    assert list(audio_file(path))[-1].end < 6 and "holds more" not in caplog.text
    windows = list(audio_file(changed(path, (AUDIO_LENGTH, 2 * 192_000))))
    assert windows[-1].end > 5 and "holds more than it says" in caplog.text


def bark_after(silence):
    return (
        f"import array\nbark = array.array('f', [0.9] * 8_000).tobytes()\n{silence}\naudio(bark)\n"
    )


@pytest.mark.parametrize("damage", ["", "say('[aac @ 0x1] [error] bad frame')"])
def test_a_bark_after_a_gap_has_the_right_time(ffmpeg, capsys, caplog, loud_is_a_bark, damage):
    code = bark_after("lasts(650); audio(bytes(4 * 16_000 * 60)); skip(540)")
    recording = ffmpeg(f"{code}audio(bytes(4 * 16_000 * 49)); {damage}")
    assert cli.main(["analyze", str(recording), "--started", "08:30"]) == 0
    out = capsys.readouterr().out
    assert " at 08:40, but part of the recording is lost." in out and "1 bout in 10 min," in out
    assert "about 540 s of it" in caplog.text and "wrong time" not in caplog.text


def test_no_window_spans_a_gap(ffmpeg):
    code = "import array\nloud = array.array('f', [1] * 20_000).tobytes()\n"
    recording = ffmpeg(code + "audio(bytes(4 * 20_000)); skip(100); audio(loud)")
    windows = list(audio_file(recording))
    assert not any(w.samples.any() for w in windows if w.start < 100)
    after = [w for w in windows if w.start >= 100]
    assert after[0].start == pytest.approx(101.25, abs=0.001) and after[0].samples.all()


def test_a_damaged_timestamp_past_the_end_is_not_believed(ffmpeg, caplog):
    code = "lasts(31); audio(bytes(4 * 160_000)); skip(90_000); audio(bytes(4 * 330_000))"
    assert list(audio_file(ffmpeg(code)))[-1].end < 32
    assert "timestamps" in caplog.text and "is lost" not in caplog.text


@pytest.mark.parametrize("cluster", [5, 20])
def test_one_damaged_timestamp_does_not_move_the_rest(
    ffmpeg, capsys, caplog, loud_is_a_bark, cluster
):
    code = bark_after(
        f"lasts(600); audio(bytes(4 * 960_000)); skip(300); audio(bytes(4 * {cluster} * 16_000))\n"
        f"skip(-300); audio(bytes(4 * {61 - cluster} * 16_000))"
    )
    recording = ffmpeg(code + "audio(bytes(4 * (478 * 16_000 + 8_000)))")
    assert cli.main(["analyze", str(recording), "--started", "08:30"]) == 0
    out = capsys.readouterr().out
    assert (
        out.startswith("Barked once,") and " at 08:32, quiet" in out and "1 bout in 10 min," in out
    )
    assert "timestamps" in caplog.text and "is lost" not in caplog.text


@pytest.mark.parametrize("delay", [0.1, 1.5])
def test_packets_that_were_only_late_are_no_loss(ffmpeg, capsys, caplog, loud_is_a_bark, delay):
    code = bark_after(
        f"lasts(181)\nfor _ in range(6): audio(bytes(4 * 20 * 16_000)); skip({delay}); "
        f"audio(bytes(40_000)); skip(-{delay}); audio(bytes(4 * 9 * 16_000))"
    )
    recording = ffmpeg(code + "audio(bytes(4 * 2 * 16_000)); skip(1.5); audio(bytes(400))")
    assert cli.main(["analyze", str(recording)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Barked once,") and " at 2:56 into" in out and "quiet otherwise" in out
    assert "is lost" not in caplog.text


def test_a_gap_in_the_second_of_two_joined_files_is_noticed(ffmpeg, caplog):
    audio = "audio(bytes(4 * 20 * 16_000))"
    losses = []
    recording = ffmpeg(f"lasts(20); {audio}; {audio}; skip(12); {audio}")
    windows = list(audio_file(recording, on_loss=lambda: losses.append(1)))
    assert losses and windows[-1].end > 71 and "wrong time" in caplog.text


@pytest.mark.parametrize(("sound", "gap"), [(38_400, 0.6), (12_800, 0.085), (1_280, 0.02)])
def test_many_short_gaps_add_up(ffmpeg, sound, gap):
    losses = []
    times = int(33 / (sound / 16_000 + gap))
    recording = ffmpeg(
        f"lasts(33)\nfor _ in range({times}): audio(bytes(4 * {sound})); skip({gap})"
    )
    list(audio_file(recording, on_loss=lambda: losses.append(1)))
    assert losses


def test_slow_drift_is_no_loss(ffmpeg, caplog):
    code = "lasts(601)\nfor _ in range(300): audio(bytes(4 * 32_000)); skip(0.004)"
    windows = list(audio_file(ffmpeg(code)))
    assert windows[-1].end > 600.5 and not caplog.text


def test_a_video_with_less_sound_than_picture_has_lost_nothing(ffmpeg, caplog):
    video = "say('[info]   Stream #0:0[0x1](und): Video: h264 (High), yuv420p, 1920x1080')\n"
    losses = []
    code = f"lasts(23); {video}skip(3); audio(bytes(4 * 160_000))"
    windows = list(audio_file(ffmpeg(code), on_loss=lambda: losses.append(1)))
    assert windows[0].start == 3 and not losses
    assert "not clear how long" in caplog.text


def test_a_cover_picture_does_not_hide_a_loss(ffmpeg):
    cover = "say('[info]   Stream #0:1: Video: mjpeg, 300x300, 90k tbr (attached pic)')"
    losses = []
    recording = ffmpeg(f"lasts(23); {cover}; audio(bytes(4 * 160_000))")
    list(audio_file(recording, on_loss=lambda: losses.append(1)))
    assert losses


def test_errors_in_a_wav_for_ffmpeg_leave_the_times_in_doubt(tmp_path, ffmpeg, caplog):
    ffmpeg("lasts(10); audio(bytes(4 * 160_000)); say('[mp3 @ 0x1] [error] bad frame')")
    path = tmp_path / "stereo.wav"
    with wave.open(str(path), "wb") as w:
        w.setparams((2, 2, 48_000, 0, "NONE", ""))
        w.writeframes(bytes(10 * 192_000))
    list(audio_file(path))
    assert "wrong time" in caplog.text


def test_a_damaged_timestamp_is_not_believed_when_the_length_arrives_late():
    messages = _Messages()
    line = b"[info]   Duration: 00:00:30.00, start: 0.000000\n"
    late = threading.Timer(0.3, messages.read, [[line]])
    late.start()
    second = bytes(4 * SAMPLE_RATE)
    timeline = _Timeline(messages)
    list(timeline.blocks((i + (90_000 if i > 10 else 0), second) for i in range(30)))
    late.join()
    assert timeline.end == 30 * SAMPLE_RATE and timeline.contradicts


def test_a_file_shorter_than_it_says_is_not_called_quiet(ffmpeg, capsys, loud_is_a_bark):
    recording = ffmpeg("lasts(120); audio(bytes(4 * 160_000))")
    assert cli.main(["analyze", str(recording)]) == 0
    sentence = capsys.readouterr().out.splitlines()[0]
    assert sentence == "Quiet in what could be read, but part of the recording is lost."


@pytest.mark.parametrize(
    "header",
    [
        "say('[mp3 @ 0x1] [warning] Estimating duration from bitrate, this may be inaccurate'); "
        "lasts(120)",
        "say('[info]   Duration: N/A, bitrate: N/A')",
        "lasts(120, start=110)",
    ],
)
def test_a_length_that_is_no_promise_only_gives_a_hint(
    ffmpeg, capsys, caplog, loud_is_a_bark, header
):
    assert cli.main(["analyze", str(ffmpeg(f"{header}; audio(bytes(4 * 160_000))"))]) == 0
    assert capsys.readouterr().out.startswith("Quiet for the whole recording.")
    assert "not clear how long" in caplog.text


@pytest.mark.parametrize("mark", [0, 4])
def test_ogg_without_its_end_gives_a_hint(ffmpeg, caplog, mark):
    recording = ffmpeg("lasts(10); audio(bytes(4 * 160_000))")
    page = b"OggS\0%c" + bytes(300)
    recording.write_bytes(page % 2 + 300 * (page % 0) + page % mark)
    list(audio_file(recording))
    assert ("not clear how long" in caplog.text) == (mark == 0)


def test_a_title_can_not_pass_for_damage_or_a_length(ffmpeg, caplog):
    title = (
        "say('[info]     title           : one', '                    : [error] two', "
        "'                    :   Duration: 09:00:00.00', '[info]     x :   Duration: 08:00:00.00')"
    )
    list(audio_file(ffmpeg(f"{title}; lasts(10); audio(bytes(4 * 160_000))")))
    assert not caplog.text


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs the real ffmpeg")
@pytest.mark.parametrize("name", ["m4a", "flac"])
def test_damage_with_the_real_ffmpeg(tmp_path, caplog, name):
    write_wav(tmp_path / "a.wav", 0.5 * noise(120 * SAMPLE_RATE))
    path = tmp_path / f"a.{name}"
    subprocess.run(["ffmpeg", "-v", "error", "-i", tmp_path / "a.wav", path], check=True)
    assert list(audio_file(path))[-1].end == pytest.approx(120, abs=1)
    assert not caplog.text
    data = bytearray(path.read_bytes())
    a, b = len(data) * 4 // 10, len(data) * 6 // 10
    data[a:b] = bytes(b - a)
    path.write_bytes(data)
    starts = [w.start for w in audio_file(path)]
    assert starts[-1] == pytest.approx(119, abs=1.5)
    assert max(np.diff(starts)) == pytest.approx(24, abs=3)
    assert "is lost, about 2" in caplog.text and "wrong time" not in caplog.text


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs the real ffmpeg")
@pytest.mark.parametrize("name", ["flac", "au", "mp3", "ogg", "opus", "webm", "m4a"])
def test_cut_files_with_the_real_ffmpeg(tmp_path, caplog, name):
    write_wav(tmp_path / "a.wav", 0.5 * noise(30 * SAMPLE_RATE))
    path = tmp_path / f"a.{name}"
    options = ["-movflags", "+faststart"] if name == "m4a" else []
    command = ["ffmpeg", "-v", "error", "-i", tmp_path / "a.wav", *options, path]
    subprocess.run(command, check=True)
    losses = []
    list(audio_file(path, on_loss=lambda: losses.append(1)))
    assert not losses and not caplog.text
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])
    list(audio_file(path, on_loss=lambda: losses.append(1)))
    assert losses or "not clear how long" in caplog.text


def test_damage_next_to_a_wrong_timestamp_leaves_the_times_in_doubt(ffmpeg, caplog):
    code = "lasts(20); audio(bytes(4 * 160_000)); skip(90_000); audio(bytes(4 * 160_000))"
    list(audio_file(ffmpeg(f"{code}; say('[aac @ 0x1] [error] bad frame')")))
    assert "is lost" in caplog.text and "wrong time" in caplog.text


def test_a_wav_with_a_damaged_header_says_why_ffmpeg_is_used(
    tmp_path, ffmpeg, caplog, loud_is_a_bark
):
    ffmpeg("audio(bytes(4 * 16_000))")
    path = tmp_path / "damaged.wav"
    path.write_bytes(b"RIFF" + struct.pack("<I", 100) + b"WAVEfmt " + struct.pack("<I", 16) + b"\0" * 6)
    assert cli.main(["analyze", str(path)]) == 0
    assert "header is damaged" in caplog.text
