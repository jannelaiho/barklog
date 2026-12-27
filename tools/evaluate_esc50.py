"""Measure barklog on ESC-50, a public set of labelled 5-second sounds.

    git clone --depth 1 https://github.com/karolpiczak/ESC-50
    python tools/evaluate_esc50.py ESC-50

Needs ffmpeg. The set is CC BY-NC, so it is not part of this repository.
Uses every dog clip and the first 8 clips of each of the 49 other sounds. A clip counts when the
app's own tracker finds a bout in it.
"""

import csv
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from barklog.capture import audio_file
from barklog.classify import HOP, SAMPLE_RATE, WINDOW, Classifier, download_model
from barklog.cli import replay
from barklog.config import Detection

THRESHOLDS = (0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.6)
MIN_WINDOWS = (1, 2)


def load(item: tuple[str, Path]) -> np.ndarray:
    """The clip with a second of silence on both sides.

    Many clips open right on a bark. A microphone that is always on has heard the moment before
    it too, and without that such a bark would fall in fewer windows than it does in real use.
    """
    clip = np.concatenate([w.samples[:HOP] for w in audio_file(item[1])])
    return np.pad(clip, WINDOW)


def sounds(root: Path) -> tuple[dict[str, list[np.ndarray]], list[str]]:
    """The clips of each test, and what each of the sounds in "false alarms" is."""
    dogs, others = [], []
    with open(root / "meta" / "esc50.csv") as f:
        listed = [(r["category"], root / "audio" / r["filename"]) for r in csv.DictReader(f)]
    listed = [(category, path) for category, path in listed if path.exists()]
    seen: Counter[str] = Counter()
    chosen = []
    for category, path in listed:
        seen[category] += 1
        if category == "dog" or seen[category] <= 8:
            chosen.append((category, path))
    listed = chosen
    with ThreadPoolExecutor() as pool:
        for (category, _), clip in zip(listed, pool.map(load, listed), strict=True):
            (dogs if category == "dog" else others).append((category, clip))
    print(f"{len(dogs)} dog clips, {len(others)} other clips\n")

    tests = {"false alarms": [clip for _, clip in others]}
    tests["dogs found, as recorded"] = [clip for _, clip in dogs]
    for db in (20, 40):
        tests[f"  {db} dB quieter"] = [clip * 10 ** (-db / 20) for _, clip in dogs]
    noises = {
        name: [
            clip[WINDOW:-WINDOW]
            for category, clip in others
            if category == name and loudness(clip) > 1e-3
        ][:4]
        for name in ("washing_machine", "vacuum_cleaner", "rain")
    }
    noises["white noise"] = [np.random.default_rng(0).normal(0, 1, 5 * SAMPLE_RATE)]
    for name, clips in noises.items():
        for snr in (20, 10):
            mixed = []
            for i, (_, dog) in enumerate(dogs):
                noise = np.resize(clips[i % len(clips)], len(dog))
                gain = loudness(dog) / loudness(noise) * 10 ** (-snr / 20)
                mixed.append(dog + noise * gain)
            tests[f"  {name} -{snr} dB"] = mixed
    return tests, [category for category, _ in others]


def main(root: Path) -> None:
    classify = Classifier(download_model())
    tests, others = sounds(root)

    def listen(clip):
        rows = []
        for s in range(0, len(clip) - WINDOW + 1, HOP):
            result = classify(clip[s : s + WINDOW])
            at = s / SAMPLE_RATE
            rows.append((at, at + WINDOW / SAMPLE_RATE, result.score, result.top_label))
        return rows

    heard = {name: [listen(clip) for clip in clips] for name, clips in tests.items()}

    for min_windows in MIN_WINDOWS:
        print(f"min_windows = {min_windows}")
        print("threshold                " + "".join(f"{t:>6}" for t in THRESHOLDS))
        for name, clips in heard.items():
            show(name, [sum(barks(rows, t, min_windows) for rows in clips) for t in THRESHOLDS])
        print()

    default = Detection()
    false = Counter(
        category
        for category, rows in zip(others, heard["false alarms"], strict=True)
        if barks(rows, default.threshold, default.min_windows)
    )
    print(f"false alarms at the defaults, {default.threshold}:", dict(false))


def barks(rows, threshold: float, min_windows: int) -> bool:
    return bool(replay(rows, Detection(min_windows=min_windows), threshold))


def loudness(clip: np.ndarray) -> float:
    """Of the loudest window, since most of a dog clip is silence."""
    starts = range(0, len(clip) - WINDOW + 1, HOP)
    return max(float(np.sqrt(np.mean(clip[s : s + WINDOW] ** 2))) for s in starts)


def show(name: str, values: list[int]) -> None:
    print(f"{name:<25}" + "".join(f"{v:>6}" for v in values))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
