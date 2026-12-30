"""The listening loop: windows in, bouts out."""

from __future__ import annotations

import logging
import math
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from pathlib import Path

import numpy as np

from .capture import SILENCE_WARNING_SECONDS, Window, write_wav
from .classify import HOP, SAMPLE_RATE, SCORING, Result
from .config import Config
from .events import BARKING, OTHER_DOG, Bout
from .notify import Notifier
from .sounds import THRESHOLD, Trackers, spoken
from .store import Store

log = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 30
SESSION_GAP_SECONDS = 60
CALIBRATION_FLOOR = 0.05


class ClipRecorder:
    """Keeps recent audio in memory and writes one WAV per bout of barking. Opt-in only.

    Not for other sounds: after a doorbell come voices."""

    BEFORE = 2.0
    LONGEST = 60.0

    def __init__(self, folder: Path, min_windows: int = 1):
        self.folder = folder
        # By count, not by clock: a clock change must never make this grow.
        # The two extra blocks are the window in which the bark was noticed.
        blocks = math.ceil(self.BEFORE * SAMPLE_RATE / HOP) + 2 + min_windows - 1
        self._recent: deque[np.ndarray] = deque(maxlen=blocks)
        self._last_end: float | None = None
        self._clip: list[np.ndarray] | None = None

    def feed(self, window: Window) -> None:
        # Consecutive windows overlap; the last hop is the new part.
        block = window.samples[-HOP:].copy()
        if self._last_end is not None and abs(window.end - self._last_end) > 2:
            self._recent.clear()  # audio was lost or the clock changed
        self._last_end = window.end
        self._recent.append(block)
        if self._clip is not None and len(self._clip) * HOP < self.LONGEST * SAMPLE_RATE:
            self._clip.append(block)

    def started(self) -> None:
        self._clip = list(self._recent)

    def ended(self, bout: Bout) -> None:
        if self._clip is None:
            return
        clip, self._clip = self._clip, None
        name = datetime.fromtimestamp(bout.start).strftime("bark-%Y%m%d-%H%M%S.wav")
        path = self.folder / name
        try:
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            path.touch(mode=0o600)
            write_wav(path, np.concatenate(clip))
        except OSError as e:
            # Keep listening. The file name holds the time of the bark, so leave it out.
            log.error("could not save a clip to %s: %s", self.folder, e.strerror)
            try:
                path.unlink(missing_ok=True)  # no empty or cut-off clip stays behind
            except OSError:
                pass


def floors(config: Config, calibrate: bool = False) -> dict[str, float]:
    """The lowest score of each sound that can change what `listen` stores."""
    barking = config.detection.release  # never above the threshold
    if calibrate:
        barking = min(barking, CALIBRATION_FLOOR)
    return {BARKING: barking} | dict.fromkeys(config.sounds.chosen, THRESHOLD)


def listen(
    windows: Iterable[Window],
    classify: Callable[[np.ndarray, Mapping[str, float]], Result],
    config: Config,
    store: Store,
    notifier: Notifier,
    calibrate: bool = False,
) -> None:
    """Run until the source ends or raises. Bouts are stored as they grow,
    so a crash keeps them. A power cut can lose the last half minute or so."""
    trackers = Trackers(config)
    lowest = floors(config, calibrate)
    if calibrate and not store.start_calibration(SCORING):
        log.warning(
            "calibration data from another version of barklog is still stored. It scored sounds "
            "differently, so the report will be wrong. Run `barklog calibration --clear`, also "
            "while this is running"
        )
    clips = (
        ClipRecorder(config.clips_dir, config.detection.min_windows)
        if config.storage.save_clips
        else None
    )
    ids: dict[str, int] = {}  # of the open bout of each sound
    session = None
    first_seen = last_saved = last_seen = 0.0
    muted_since: float | None = None

    def apply(changes) -> None:
        for change in changes:
            bout = change.bout
            recorder = clips if bout.kind == BARKING else None
            tell = bout.kind != OTHER_DOG  # that one is only logged, so that mistakes show
            if change.kind == "started":
                ids[bout.kind] = store.add_bout(bout)
                log.debug("%s started (score %.2f)", spoken(bout.kind), bout.peak)
                if tell:
                    notifier.started(bout)
                if recorder:
                    recorder.started()
            elif change.kind == "updated":
                store.update_bout(ids[bout.kind], bout)
            else:
                log.debug(
                    "%s ended after %.0f s, peak %.2f", spoken(bout.kind), bout.duration, bout.peak
                )
                if tell:
                    notifier.ended(bout)
                if recorder:
                    recorder.ended(bout)

    try:
        for window in windows:
            # Exact digital silence means a muted or blocked microphone. After a while,
            # stop counting it as listening, back to where it began.
            if window.samples.any():
                muted_since = None
            elif muted_since is None or window.start < muted_since:  # or clock set back
                muted_since = window.start
            elif window.end - muted_since >= SILENCE_WARNING_SECONDS:
                if session is not None:
                    apply(trackers.finish())
                    store.touch_session(session, max(first_seen, muted_since))
                    session = None
                last_seen = window.end
                store.check_file()
                continue

            if session is None or not 0 <= window.end - last_seen < SESSION_GAP_SECONDS:
                if session is not None:
                    store.touch_session(session, max(first_seen, last_seen))
                session = store.start_session(window.start)
                first_seen, last_saved = window.start, window.start
            last_seen = window.end
            if window.end - last_saved >= HEARTBEAT_SECONDS:
                store.check_file()
                store.touch_session(session, window.end)
                last_saved = window.end

            result = classify(window.samples, lowest)
            if clips:
                clips.feed(window)
            if calibrate and result.score >= CALIBRATION_FLOOR:
                store.add_calibration(window.start, window.end, result.score, result.top_label)
            apply(trackers.update(window.start, window.end, result.scores, result.own))
    finally:
        apply(trackers.finish())
        if session is not None:
            store.touch_session(session, last_seen)
