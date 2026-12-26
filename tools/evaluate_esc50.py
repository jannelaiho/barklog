"""Measure barklog on ESC-50, a public set of labelled 5-second sounds.

    git clone --depth 1 https://github.com/karolpiczak/ESC-50
    python tools/evaluate_esc50.py ESC-50

Needs ffmpeg. The set is CC BY-NC, so it is not part of this repository.
Uses every dog clip and the first 8 clips of each of the 49 other sounds.
"""

import csv
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from barklog.capture import audio_file
from barklog.classify import HOP, WINDOW, Classifier, download_model

THRESHOLDS = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6)


def load(item: tuple[str, Path]) -> np.ndarray:
    return np.concatenate([w.samples[:HOP] for w in audio_file(item[1])])


def main(root: Path) -> None:
    classify = Classifier(download_model())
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

    def best(clip):
        starts = range(0, len(clip) - WINDOW + 1, HOP)
        return max(classify(clip[s : s + WINDOW]).score for s in starts)

    def found(clips):
        scores = [best(clip) for clip in clips]
        return [sum(s >= t for s in scores) for t in THRESHOLDS]

    print("threshold              " + "".join(f"{t:>6}" for t in THRESHOLDS))
    false = [(category, best(clip)) for category, clip in others]
    show("false alarms", [sum(s >= t for _, s in false) for t in THRESHOLDS])

    show("dogs found, as recorded", found([clip for _, clip in dogs]))
    for db in (20, 40):
        show(f"  {db} dB quieter", found([clip * 10 ** (-db / 20) for _, clip in dogs]))
    noises = {
        name: [clip for category, clip in others if category == name and loudness(clip) > 1e-3][:4]
        for name in ("washing_machine", "vacuum_cleaner", "rain")
    }
    noises["white noise"] = [np.random.default_rng(0).normal(0, 1, 5 * 16000)]
    for name, clips in noises.items():
        for snr in (20, 10):
            mixed = []
            for i, (_, dog) in enumerate(dogs):
                noise = np.resize(clips[i % len(clips)], len(dog))
                gain = loudness(dog) / loudness(noise) * 10 ** (-snr / 20)
                mixed.append(dog + noise * gain)
            show(f"  {name} -{snr} dB", found(mixed))

    print("\nfalse alarms at 0.4:", dict(Counter(c for c, s in false if s >= 0.4)))


def loudness(clip: np.ndarray) -> float:
    """Of the loudest window, since most of a dog clip is silence."""
    starts = range(0, len(clip) - WINDOW + 1, HOP)
    return max(float(np.sqrt(np.mean(clip[s : s + WINDOW] ** 2))) for s in starts)


def show(name: str, values: list[int]) -> None:
    print(f"{name:<25}" + "".join(f"{v:>4}  " for v in values))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
