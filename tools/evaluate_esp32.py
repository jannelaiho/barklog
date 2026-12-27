"""What it costs to listen less often, for a board too slow to keep up with barklog.

    python tools/evaluate_esp32.py ESC-50 musan

The sets are those of evaluate_esc50.py and evaluate_musan.py, which say where to get them. An
ESP32-S3 needs about half a second to run the model once. barklog starts a window every
0.49 seconds, and runs the model a second time for it if that can change what is logged. This
tries longer steps between windows, and counts how often the second run is needed. The scores are
those of barklog's own model: tools/esp32_model.py checks that the board's gives the same.
"""

import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # one process per core is faster

import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from functools import cache
from pathlib import Path

import numpy as np
from evaluate_esc50 import sounds
from evaluate_musan import KINDS

from barklog.capture import audio_file
from barklog.classify import HOP, SAMPLE_RATE, WINDOW, Classifier, download_model
from barklog.config import Config, Detection
from barklog.daemon import floors
from barklog.events import BoutTracker

# Both the scores and the bouts depend on these. A score too low to matter with them comes out as 0.
SETTINGS = Detection()
LOWEST = floors(Config(detection=SETTINGS))
GRID = HOP // 2  # every step below is a whole number of these
STEPS = (2, 3, 4)
WAYS = [(steps, need) for steps in STEPS for need in (2, 1)]  # and windows in a row
ONE_RUN = (0.508, 0.650)  # seconds for one run on an ESP32-S3, as others report: docs/esp32.md

# For each window: the score, and whether the second run was needed for it.
Heard = np.ndarray


class Counting(Classifier):
    """barklog's classifier, counting the runs of the model."""

    runs = 0

    def scores(self, window: np.ndarray) -> np.ndarray:
        self.runs += 1
        return super().scores(window)


classifier = cache(Counting)  # one per process


def listen(clip: np.ndarray) -> Heard:
    classify = classifier()
    heard = []
    for start in range(0, len(clip) - WINDOW + 1, GRID):
        classify.runs = 0
        score = classify(clip[start : start + WINDOW], LOWEST).score
        heard.append((score, classify.runs > 1))
    return np.array(heard, np.float32).reshape(-1, 2)


def listen_to_file(path: Path) -> Heard:
    return listen(np.concatenate([w.samples[:HOP] for w in audio_file(path)]))


def bouts(scores: Sequence[float], steps: int, min_windows: int) -> int:
    """How many bouts the log would show with this many grid steps from window to window."""
    tracker = BoutTracker(replace(SETTINGS, min_windows=min_windows))
    step, length = steps * GRID / SAMPLE_RATE, WINDOW / SAMPLE_RATE
    changes = []
    for i, score in enumerate(scores):
        changes += tracker.update(i * step, i * step + length, float(score))
    return sum(c.kind == "ended" for c in changes + tracker.finish())


def average(clips: list[Heard], steps: int, count: Callable[[Heard], float]) -> float:
    """Over every moment at which the first window can start, because a bark comes when it likes."""
    return sum(count(clip[first::steps]) for clip in clips for first in range(steps)) / steps


def main(esc50: Path, musan: Path) -> None:
    download_model()
    print(
        "seconds between windows   " + "".join(f"{s * GRID / SAMPLE_RATE:>8.2f}" for s, _ in WAYS)
    )
    print("windows in a row          " + "".join(f"{need:>8}" for _, need in WAYS))
    print("the last column is the share of all windows for which the model had to run again")
    with ProcessPoolExecutor() as pool:
        for name, clips in sounds(esc50)[0].items():
            heard = list(pool.map(listen, clips, chunksize=8))
            found = [
                average(heard, steps, lambda h, s=steps, n=need: bouts(h[:, 0], s, n) > 0)
                for steps, need in WAYS
            ]
            again = float(np.concatenate(heard)[:, 1].mean())
            print(f"{name:<26}" + "".join(f"{n:>8.1f}" for n in found) + f"{again:>8.0%}")
        for kind in KINDS:
            paths = sorted((musan / kind).rglob("*.wav"))
            if not paths:
                sys.exit(f"no recordings in {musan / kind}")
            heard = list(pool.map(listen_to_file, paths, chunksize=2))
            hours = sum(len(h) for h in heard) * GRID / SAMPLE_RATE / 3600
            false = [
                average(heard, steps, lambda h, s=steps, n=need: bouts(h[:, 0], s, n)) / hours
                for steps, need in WAYS
            ]
            print(f"{kind + ', false per hour':<26}" + "".join(f"{n:>8.2f}" for n in false))
            again = float(np.concatenate(heard)[:, 1].mean())
            print(f"  {len(paths)} recordings, {hours:.1f} hours")
            print(f"  the second run is needed in {again:.1%} of the windows")
            for steps in STEPS:
                step = steps * GRID / SAMPLE_RATE
                busy = " or ".join(f"{run * (1 + again) / step:.0%}" for run in ONE_RUN)
                print(f"  one window every {step:.2f} s keeps the board busy {busy} of the time")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(Path(sys.argv[1]), Path(sys.argv[2]))
