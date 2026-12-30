"""Audio sources. Both yield overlapping windows; nothing here touches the disk."""

from __future__ import annotations

import logging
import queue
import re
import struct
import subprocess
import threading
import time
import wave
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, BinaryIO

import numpy as np

from .classify import HOP, SAMPLE_RATE, WINDOW

log = logging.getLogger(__name__)

STALL_SECONDS = 10
SILENCE_WARNING_SECONDS = 30
BLOCK = 10 * SAMPLE_RATE  # how much of a file is read at a time
TOLERANCE = 1.0  # seconds a recording may differ from its stated length without being damaged
LOOKAHEAD = 30 * SAMPLE_RATE  # how much sound has to confirm a jump in the timestamps


class CaptureError(Exception):
    pass


@dataclass
class Window:
    start: float  # Unix seconds
    samples: np.ndarray  # float32, WINDOW long, -1..1

    @property
    def end(self) -> float:
        return self.start + WINDOW / SAMPLE_RATE


class Decimator:
    """Streaming low-pass and downsample by a whole factor (48 kHz -> 16 kHz)."""

    def __init__(self, factor: int):
        self.factor = factor
        taps = 32 * factor + 1
        n = np.arange(taps) - (taps - 1) / 2
        kernel = np.sinc(n * 0.9 / factor) * np.hamming(taps)
        self._kernel = (kernel / kernel.sum()).astype(np.float32)
        self._tail = np.zeros(taps - 1, np.float32)

    def __call__(self, block: np.ndarray) -> np.ndarray:
        """Block length must be a multiple of the factor."""
        if self.factor == 1:
            return block
        joined = np.concatenate([self._tail, block])
        self._tail = joined[len(block) :]
        return np.convolve(joined, self._kernel, "valid")[:: self.factor]


def microphone(device: str | int = "") -> Iterator[Window]:
    """Yield windows from a live microphone until the caller stops iterating."""
    try:
        import sounddevice as sd
    except OSError as e:
        raise CaptureError(
            "PortAudio is missing. On Raspberry Pi OS / Debian: sudo apt install libportaudio2"
        ) from e

    source = None if device == "" else device  # None is the system default
    factor = _pick_rate(sd, source)
    blocks: queue.Queue = queue.Queue(maxsize=60)

    def on_audio(data, frames, when, status):
        if status:
            log.warning("audio input: %s", status)
        try:
            blocks.put_nowait((time.time(), data[:, 0].copy()))
        except queue.Full:
            pass  # the resulting gap is visible in the timestamps

    decimate = Decimator(factor)
    buffer = np.zeros(0, np.float32)
    last_end = None
    quiet_since: float | None = None
    warned = False

    try:
        with sd.InputStream(
            samplerate=SAMPLE_RATE * factor,
            blocksize=HOP * factor,
            device=source,
            channels=1,
            dtype="float32",
            callback=on_audio,
        ):
            while True:
                try:
                    end, block = blocks.get(timeout=STALL_SECONDS)
                except queue.Empty:
                    raise CaptureError(
                        f"no audio for {STALL_SECONDS} s, was the microphone unplugged?"
                    ) from None

                # A muted mic, or one macOS denies access to, delivers exact zeros.
                if block.any():
                    quiet_since, warned = None, False
                else:
                    quiet_since = quiet_since or end
                    if not warned and end - quiet_since >= SILENCE_WARNING_SECONDS:
                        log.warning(
                            "the microphone delivers pure digital silence: "
                            "check that it is not muted and that access is allowed"
                        )
                        warned = True

                if last_end is not None and abs(end - last_end) > 2:
                    buffer = buffer[:0]  # lost audio: do not splice across the gap
                last_end = end
                buffer = np.concatenate([buffer, decimate(block)])[-WINDOW:]
                if len(buffer) == WINDOW:
                    yield Window(end - WINDOW / SAMPLE_RATE, buffer)
    except sd.PortAudioError as e:
        raise CaptureError(f"microphone error: {e}") from e


def _pick_rate(sd, device) -> int:
    """16 kHz if the device takes it, else 48 or 32 kHz to be downsampled here."""
    if device is None:
        try:
            sd.query_devices(kind="input")
        except (sd.PortAudioError, ValueError) as e:
            raise CaptureError(
                f"no microphone found, is it plugged in? Try `barklog devices`. ({e})"
            ) from e
    error = None
    for factor in (1, 3, 2):
        try:
            sd.check_input_settings(
                device=device, channels=1, dtype="float32", samplerate=SAMPLE_RATE * factor
            )
            return factor
        except (sd.PortAudioError, ValueError) as e:
            error = error or e
    raise CaptureError(f"cannot open the microphone: {error}. Try `barklog devices`.")


def list_devices() -> str:
    try:
        import sounddevice as sd
    except OSError as e:
        raise CaptureError("PortAudio is missing: sudo apt install libportaudio2") from e
    rows = [
        f"{i:3}  {d['name']}" + ("  (default)" if i == sd.default.device[0] else "")
        for i, d in enumerate(sd.query_devices())
        if d["max_input_channels"] > 0
    ]
    return "\n".join(rows) or "No microphones found."


def audio_file(
    path: Path, start: float = 0.0, on_loss: Callable[[], object] = lambda: None
) -> Iterator[Window]:
    """Yield windows from a recording of any length, holding only a moment of it in memory.

    Anything but 16 kHz mono WAV needs ffmpeg. A file without audio raises CaptureError. So does
    one that turns out to be unreadable halfway, after the windows before that point. Where the
    file's own timestamps show a gap, the windows skip it. If audio is known to be missing,
    `on_loss` is called before the windows end.
    """
    buffer = np.zeros(0, np.float32)
    offset = 0
    new = True  # nothing in the buffer has been in a window yet
    empty = True

    def rest() -> Iterator[Window]:
        # What is left overlaps the last window. Pad it if it also holds something new.
        if len(buffer) > (0 if new else WINDOW - HOP):
            padded = np.pad(buffer, (0, WINDOW - len(buffer)))
            yield Window(start + offset / SAMPLE_RATE, padded)

    for at, block in _read(path, on_loss):
        empty = False
        if at != offset + len(buffer):
            yield from rest()
            buffer, offset, new = buffer[:0], at, True
        buffer = np.concatenate([buffer, block])
        while len(buffer) >= WINDOW:
            yield Window(start + offset / SAMPLE_RATE, buffer[:WINDOW])
            buffer = buffer[HOP:]
            offset += HOP
            new = False
    if empty:
        raise CaptureError(f"{path} holds no audio")
    yield from rest()


# Where a block begins, in samples from the start of the recording, and its samples.
Block = tuple[int, np.ndarray]


def _read(path: Path, on_loss: Callable[[], object]) -> Iterator[Block]:
    """Yield the samples in blocks of about BLOCK at most."""
    if not path.is_file():
        raise CaptureError(f"no such file: {path}")
    try:
        with path.open("rb") as f:
            wav = _wav_header(f)
            if wav is None:
                f.seek(0)
                head = f.read(12)
                if head[:4] in (b"RIFF", b"RF64", b"BW64") and head[8:] == b"WAVE":
                    log.warning(
                        "%s is a WAV file, but its header is damaged or cut short, so it cannot "
                        "be read directly. Trying ffmpeg instead.",
                        path,
                    )
            endless = wav is None and _ogg_without_end(f)
            if wav:
                if wav.size == 0:
                    return
                if wav.unfinished:
                    log.warning(
                        "%s holds more than it says. The recorder may have stopped without "
                        "finishing it. Checking all that is there.",
                        path,
                    )
                if wav.plain:
                    yield from _pcm(f, wav)
    except OSError as e:
        raise CaptureError(f"cannot read {path}: {e.strerror}") from e
    if wav is None:
        yield from _ffmpeg(path, on_loss, endless)
        return
    if not wav.plain:
        # ffmpeg says nothing about a WAV that ends too early, and believes a wrong length.
        yield from _ffmpeg(path, on_loss, None, ["-ignore_length", str(int(wav.unfinished))])
    if wav.missing >= TOLERANCE:
        on_loss()
        log.warning("%s is cut short: %.0f s of what it should hold is missing", path, wav.missing)


@dataclass
class _Wav:
    plain: bool  # 16 kHz mono with 16 bits, so it needs no ffmpeg
    at: int  # where the audio begins, in bytes
    size: int  # how many bytes of audio there are
    missing: float  # seconds that the header promises but the file lacks
    unfinished: bool  # there is more audio than the header says


def _wav_header(f: BinaryIO) -> _Wav | None:
    """Find the audio in a WAV of any format. The length of the whole file in it is ignored."""
    riff = f.read(12)
    if riff[:4] not in (b"RIFF", b"RF64", b"BW64") or riff[8:] != b"WAVE":
        return None
    fmt = b""
    long_size = None
    while len(header := f.read(8)) == 8:
        name, size = header[:4], int.from_bytes(header[4:], "little")
        at = f.tell()
        if name == b"ds64":  # the lengths in a WAV that can be over 4 GB
            long_size = int.from_bytes(f.read(16)[8:], "little")
        elif name == b"fmt ":
            fmt = f.read(min(size, 26))
        elif name == b"data":
            break
        f.seek(at + size + size % 2)
    else:
        return None
    if len(fmt) < 16:
        return None
    tag, channels, rate, byte_rate, _, bits = struct.unpack("<HHIIHH", fmt[:16])
    if tag == 0xFFFE:
        tag = int.from_bytes(fmt[24:26], "little")
    byte_rate = byte_rate or rate * channels * bits // 8
    there = f.seek(0, 2) - at

    # Programs that can't go back to fill in the length write one near these limits.
    unknown = any(abs(size - limit) <= 65536 for limit in (2**31, 2**32))
    if size == 0xFFFFFFFF and long_size is not None:
        size, unknown = long_size, False
    # A recorder that lost power leaves a length of 0, or the one from when it last saved.
    # Some programs leave out the padding after audio of odd length.
    ends = {at + size, at + size + size % 2}
    unfinished = size < there and not any(_only_chunks(f, end) for end in ends)
    if size and there - size < TOLERANCE * byte_rate:
        unfinished = False  # a scrap of something else
    return _Wav(
        plain=(tag, channels, rate, bits) == (1, 1, SAMPLE_RATE, 16),
        at=at,
        size=there if unfinished else min(size, there),
        missing=max(0, size - there) / byte_rate if byte_rate and not unknown else 0,
        unfinished=unfinished,
    )


def _only_chunks(f: BinaryIO, at: int) -> bool:
    """Whether the rest of a WAV is nothing but well-formed chunks, such as a title, or nothing."""
    end = f.seek(0, 2)
    while at < end:
        f.seek(at)
        name, size = f.read(4), f.read(4)
        # Without the check of the name, digital silence would pass for a row of empty chunks.
        if len(size) < 4 or not (name.isascii() and name.decode("ascii").isprintable()):
            return False
        length = int.from_bytes(size, "little")
        at += 8 + length + length % 2
    # Some programs leave out the padding after a last chunk of odd length.
    return at - end in (0, 1)


def _pcm(f: BinaryIO, wav: _Wav) -> Iterator[Block]:
    f.seek(wav.at)
    left = wav.size // 2  # a file that was cut short can end in half a sample
    at = 0
    while pcm := f.read(2 * min(BLOCK, left - at)):
        yield at, np.frombuffer(pcm, "<i2", len(pcm) // 2).astype(np.float32) / 32768
        at += len(pcm) // 2


def _ogg_without_end(f: BinaryIO) -> bool:
    """Whether this is Ogg, such as Opus, whose last page lacks the mark that it is the last."""
    f.seek(0)
    if f.read(4) != b"OggS":
        return False
    f.seek(max(0, f.seek(0, 2) - 65_536))  # a page is smaller than this
    tail = f.read()
    last = tail.rfind(b"OggS")
    return last < 0 or not tail[last + 5 : last + 6] or not tail[last + 5] & 4


def _ffmpeg(
    path: Path, on_loss: Callable[[], object], endless: bool | None, options: Sequence[str] = ()
) -> Iterator[Block]:
    """`endless`: the format can't tell if the end is missing. None: the caller checks that."""
    command = ["ffmpeg", "-v", "level+info", "-hide_banner", "-nostats", "-nostdin", *options]
    command += ["-i", str(path.absolute()), "-vn", "-sn", "-dn", "-ac", "1"]
    # Raw samples have no timestamps, Matroska does. ffmpeg's filter that fills gaps with silence
    # instead takes gigabytes of memory for a long one.
    command += ["-ar", str(SAMPLE_RATE), "-c:a", "pcm_f32le", "-f", "matroska", "-"]
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise CaptureError("reading this file format needs ffmpeg, please install it") from None
    assert process.stdout and process.stderr
    # A damaged file can give an error per frame. Unread, they would fill the pipe and block
    # ffmpeg, so a thread reads them all.
    messages = _Messages()
    reader = threading.Thread(target=messages.read, args=(process.stderr,), daemon=True)
    reader.start()
    timeline = _Timeline(messages)
    try:
        yield from timeline.blocks(_matroska(process.stdout))
        code = process.wait()
    finally:
        # Also reached when the caller stops early, with ffmpeg still running.
        process.kill()
        process.wait()
        reader.join()
        process.stdout.close()
        process.stderr.close()
    errors = "\n".join(messages.errors)
    if code:
        reason = errors or "\n".join(messages.untagged) or f"ffmpeg failed with code {code}"
        raise CaptureError(f"cannot read {path}: {reason}")
    if not timeline.end:
        return
    # The stated length and the start are those of the longest track, so in a video they say
    # nothing certain about the sound.
    short = 0.0
    if endless is not None and messages.length:
        short = messages.length - timeline.end / SAMPLE_RATE
    complete = endless is not None and messages.length is not None and abs(short) < TOLERANCE
    lost = timeline.lost
    if not messages.picture:
        lost += timeline.lead + max(0.0, short)
    if errors or lost >= TOLERANCE:
        on_loss()
        amount = f", about {lost:.0f} s of it" if lost >= TOLERANCE else ""
        # With all of the length accounted for, the timestamps have put everything in its place.
        trusted = complete and not timeline.contradicts
        late = "" if trusted else ", and barks after it may show a wrong time, often too early"
        says = f" ffmpeg says: {errors}" if errors else ""
        log.warning("part of %s is lost%s. Barks there are missed%s.%s", path, amount, late, says)
    elif timeline.contradicts:
        log.warning("the timestamps in %s are damaged, so barks may show a wrong time", path)
    elif endless is not None and (endless or not complete):
        log.warning(
            "it is not clear how long the sound in %s should be. If part is missing, nothing "
            "shows that, so check that the length is right.",
            path,
        )


class _Messages:
    """What ffmpeg writes about a file, with the level in front of each line."""

    LEVEL = re.compile(r"(?:\[[^]]* @ [^]]*\] )*\[(\w+)\] ?(.*)")
    PICTURE = re.compile(r"  Stream #0:.*: Video: (?!.*\(attached pic\))")  # that is a cover
    DURATION = re.compile(r"  Duration: (\d+):(\d\d):(\d\d\.\d+)(?:, start: (-?[\d.]+))?")

    def __init__(self) -> None:
        self.length: float | None = None  # seconds the file claims to last, if it does
        self.errors: deque[str] = deque(maxlen=5)
        # Such as a title with several lines, or the system on why ffmpeg can't start.
        self.untagged: deque[str] = deque(maxlen=5)
        self.opened = threading.Event()  # the length is known, if it ever will be
        self.picture = False
        self._guessed = False

    def read(self, lines: Iterable[bytes]) -> None:
        try:
            for raw in lines:
                self._line(raw.decode(errors="replace").strip("\r\n"))
        finally:
            self.opened.set()

    def _line(self, line: str) -> None:
        tagged = self.LEVEL.fullmatch(line)
        if not tagged:
            self.untagged.append(line)
            return
        level, text = tagged.groups()
        if level in ("error", "fatal", "panic"):
            self.errors.append(text)
        elif text.startswith("Estimating duration from bitrate"):
            self._guessed = True
        elif self.PICTURE.match(text):
            self.picture = True
        elif not self.opened.is_set() and text.startswith("  Duration: "):
            found = self.DURATION.match(text)
            # Some formats count the time before a late start and others don't.
            if found and not self._guessed and float(found[4] or 0) < TOLERANCE:
                self.length = int(found[1]) * 3600 + int(found[2]) * 60 + float(found[3])
            self.opened.set()


class _Timeline:
    """Joins packets to blocks and puts them where their timestamps say.

    Lost sound shows as timestamps that run ahead of the sound counted so far, and stay ahead. After
    a late packet or a damaged timestamp the count catches up instead: ffmpeg never goes back, it
    repeats the highest time. So each packet waits until LOOKAHEAD more samples show which it is.
    """

    def __init__(self, messages: _Messages) -> None:
        self._messages = messages
        self.end = 0  # in samples
        self.lead = 0.0  # seconds before the first sound
        self._gaps = 0.0  # seconds in gaps after that
        self._tiny = 0.0  # seconds in steps so short that each could also be a drifting clock
        self.contradicts = False  # some timestamps can't be right
        self._ahead = 0  # how far the timestamps are known to be ahead of the count, in samples
        self._waiting: deque[tuple[int, bytes]] = deque()  # how far each one is, and its sound
        self._queued = 0  # samples in there

    @property
    def lost(self) -> float:
        # No clock is off by half a percent, so more than that is sound that is missing.
        drift = self._tiny < 0.005 * self.end / SAMPLE_RATE
        return self._gaps + (0 if drift else self._tiny)

    def blocks(self, packets: Iterable[tuple[float, bytes]]) -> Iterator[Block]:
        parts: list[bytes] = []
        at = size = shift = 0
        for data in self._settled(packets):
            # Small gaps and slow drift are corrected only once they add up.
            jump = self._ahead - shift if self._ahead - shift > SAMPLE_RATE // 2 else 0
            if parts and (jump or size >= BLOCK):
                yield at, np.frombuffer(b"".join(parts), "<f4")
                parts, at, size = [], self.end, 0
            if jump:
                shift += jump
                at = self.end = self.end + jump
            parts.append(data)
            size += len(data) // 4
            self.end += len(data) // 4
        if parts:
            yield at, np.frombuffer(b"".join(parts), "<f4")

    def _settled(self, packets: Iterable[tuple[float, bytes]]) -> Iterator[bytes]:
        """Yield the sound of each packet, with `_ahead` right for it."""
        count = 0
        for seconds, data in packets:
            self._waiting.append((round(seconds * SAMPLE_RATE) - count, data))
            count += len(data) // 4
            self._queued += len(data) // 4
            while self._queued > LOOKAHEAD:
                yield self._next()
        while self._waiting:
            yield self._next()

    def _next(self) -> bytes:
        if self._waiting[0][0] - self._ahead > SAMPLE_RATE // 20:  # else it is only rounding
            self._judge([ahead for ahead, _ in self._waiting])
        _, data = self._waiting.popleft()
        self._queued -= len(data) // 4
        return data

    def _judge(self, ahead: list[int]) -> None:
        half = (len(ahead) + 1) // 2
        early, late = min(ahead[:half]), min(ahead[half:], default=0)
        gap = min(early, late) - self._ahead
        if gap <= SAMPLE_RATE // 20:
            return  # a packet that was only late
        # While timestamps stand still, the count catches up by half of what is queued. A single
        # packet at the end can't show which it is, and is not believed either.
        catching_up = early - late > self._queued // 4
        if catching_up or self._past_the_end(gap):
            self.contradicts |= gap > SAMPLE_RATE // 2
            return
        self._ahead += gap
        if not self.end:
            self.lead = gap / SAMPLE_RATE
        elif gap > SAMPLE_RATE // 10:
            self._gaps += gap / SAMPLE_RATE
        else:
            self._tiny += gap / SAMPLE_RATE

    def _past_the_end(self, gap: int) -> bool:
        # ffmpeg says the length before it sends any audio, but the other thread may lag.
        self._messages.opened.wait(timeout=10)
        length = self._messages.length
        # Of files that were joined, only the first may count in the length.
        return length is not None and (
            self.end / SAMPLE_RATE < length < (self.end + gap) / SAMPLE_RATE - TOLERANCE
        )


def _matroska(f: IO[bytes]) -> Iterator[tuple[float, bytes]]:
    """Yield the time in seconds and the data of each packet in a stream with one track.

    Matroska is a tree of elements: an id, a length and the content.
    """
    SEGMENT, CLUSTER, GROUP = 0x18538067, 0x1F43B675, 0xA0
    CLUSTER_TIME, SIMPLE_BLOCK, BLOCK_IN_GROUP = 0xE7, 0xA3, 0xA1

    def number(keep_marker: bool) -> int | None:
        """The count of leading zero bits says how many more bytes follow."""
        first = f.read(1)
        if not first or not first[0]:
            return None
        extra = 8 - first[0].bit_length()
        value = first[0] if keep_marker else first[0] & (0x7F >> extra)
        return value << 8 * extra | int.from_bytes(f.read(extra), "big")

    cluster = 0  # times are in milliseconds, which is what ffmpeg always writes
    while (name := number(True)) is not None and (size := number(False)) is not None:
        if name in (SEGMENT, CLUSTER, GROUP):
            continue  # go inside
        content = f.read(size)
        if len(content) < size:
            return  # ffmpeg stopped, and its exit code says why
        if name == CLUSTER_TIME:
            cluster = int.from_bytes(content, "big")
        elif name in (SIMPLE_BLOCK, BLOCK_IN_GROUP):
            # One byte for the track, two for the time within the cluster, one for flags.
            yield (cluster + int.from_bytes(content[1:3], "big", signed=True)) / 1000, content[4:]


def write_wav(path: Path, samples: np.ndarray) -> None:
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
