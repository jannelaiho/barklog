"""Audio sources. Both yield overlapping windows; nothing here touches the disk."""

from __future__ import annotations

import logging
import queue
import subprocess
import threading
import time
import wave
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import numpy as np

from .classify import HOP, SAMPLE_RATE, WINDOW

log = logging.getLogger(__name__)

STALL_SECONDS = 10
SILENCE_WARNING_SECONDS = 30
BLOCK = 10 * SAMPLE_RATE  # how much of a file is read at a time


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

    Anything but 16 kHz mono WAV needs ffmpeg, and so does a WAV with an unfinished header.
    A file without audio raises CaptureError. So does one that turns out to be unreadable
    halfway, after the windows before that point. If audio is known to be missing, `on_loss` is
    called before the windows end.
    """
    buffer = np.zeros(0, np.float32)
    offset = 0
    for block in _read(path, on_loss):
        buffer = np.concatenate([buffer, block])
        while len(buffer) >= WINDOW:
            yield Window(start + offset / SAMPLE_RATE, buffer[:WINDOW])
            buffer = buffer[HOP:]
            offset += HOP
    if offset == 0 and len(buffer) == 0:
        raise CaptureError(f"{path} holds no audio")
    # What is left overlaps the last window. Pad it if it also holds something new.
    if offset == 0 or len(buffer) > WINDOW - HOP:
        padded = np.pad(buffer, (0, WINDOW - len(buffer)))
        yield Window(start + offset / SAMPLE_RATE, padded)


def _read(path: Path, on_loss: Callable[[], object]) -> Iterator[np.ndarray]:
    """Yield the samples in blocks of at most BLOCK."""
    if not path.is_file():
        raise CaptureError(f"no such file: {path}")
    try:
        with path.open("rb") as f:
            # ffmpeg says nothing about a WAV that ends too early.
            missing = _missing_seconds(f)
            f.seek(0)
            try:
                w = wave.open(f)
            except (wave.Error, EOFError):
                pass  # not a WAV that Python can read, ffmpeg may know it
            else:
                if w.getnframes() == 0:
                    # wave.open stops where the audio should begin.
                    if _only_chunks(f):
                        return
                    log.warning(
                        "%s says it is empty but is not. The recorder may have stopped "
                        "without finishing it. Checking all that is there.",
                        path,
                    )
                elif (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (SAMPLE_RATE, 1, 2):
                    yield from _wav(w, path)
                    _report_cut(path, missing, on_loss)
                    return
    except OSError as e:
        raise CaptureError(f"cannot read {path}: {e.strerror}") from e
    yield from _ffmpeg(path, on_loss)
    _report_cut(path, missing, on_loss)


def _missing_seconds(f: BinaryIO) -> float:
    """How much audio a WAV of any format should hold according to its header, but does not."""
    riff = f.read(12)
    if riff[:4] != b"RIFF" or riff[8:] != b"WAVE":
        return 0
    byte_rate = 0
    while len(header := f.read(8)) == 8:
        name, size = header[:4], int.from_bytes(header[4:], "little")
        at = f.tell()
        if name == b"fmt ":
            byte_rate = int.from_bytes(f.read(12)[8:12], "little")
        elif name == b"data":
            missing = size - (f.seek(0, 2) - at)
            # Programs that can't go back to fill in the length write one near these limits.
            unknown = any(abs(size - limit) <= 65536 for limit in (2**31, 2**32))
            return missing / byte_rate if missing > 0 and byte_rate and not unknown else 0
        f.seek(at + size + size % 2)
    return 0


def _report_cut(path: Path, missing: float, on_loss: Callable[[], object]) -> None:
    if missing:
        on_loss()
        log.warning("%s is cut short: %.0f s of what it should hold is missing", path, missing)


def _only_chunks(f: BinaryIO) -> bool:
    """Whether the rest of a WAV is nothing but well-formed chunks, such as a title, or nothing."""
    at = f.tell()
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


def _wav(w: wave.Wave_read, path: Path) -> Iterator[np.ndarray]:
    while True:
        try:
            pcm = w.readframes(BLOCK)
        except OSError as e:
            raise CaptureError(f"cannot read {path}: {e.strerror}") from e
        if not pcm:
            break
        # A file that was cut short can end in half a sample.
        yield np.frombuffer(pcm, "<i2", len(pcm) // 2).astype(np.float32) / 32768


def _ffmpeg(path: Path, on_loss: Callable[[], object]) -> Iterator[np.ndarray]:
    command = ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path.absolute())]
    command += ["-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise CaptureError("reading this file format needs ffmpeg, please install it") from None
    assert process.stdout and process.stderr
    # A damaged file can give an error per frame. Unread, they would fill the pipe and block
    # ffmpeg, so a thread reads them all and keeps the last few.
    errors: deque[bytes] = deque(maxlen=5)
    reader = threading.Thread(target=errors.extend, args=(process.stderr,), daemon=True)
    reader.start()
    try:
        while data := process.stdout.read(BLOCK * 4):
            yield np.frombuffer(data, "<f4", len(data) // 4)
        code = process.wait()
    finally:
        # Also reached when the caller stops early, with ffmpeg still running.
        process.kill()
        process.wait()
        reader.join()
        process.stdout.close()
        process.stderr.close()
    message = b"".join(errors).decode(errors="replace").strip()
    if code:
        raise CaptureError(f"cannot read {path}: {message or f'ffmpeg failed with code {code}'}")
    if message:
        on_loss()
        # ffmpeg drops what it can't decode, and its raw output has no timestamps. Its filter that
        # fills such gaps with silence takes gigabytes of memory for a long one.
        log.warning(
            "parts of %s are damaged. Barks there are missed, and barks after them may show a "
            "time that is too early. ffmpeg says: %s",
            path,
            message,
        )


def write_wav(path: Path, samples: np.ndarray) -> None:
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
