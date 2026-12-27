"""Measure false alarms per hour on MUSAN, a public set of speech and music.

    curl -LO https://openslr.elda.org/resources/17/musan.tar.gz    # 10 GB
    tar xzf musan.tar.gz
    python tools/evaluate_musan.py musan

The set is CC BY 4.0 and too big for this repository. Its "noise" part is left out, because it
has real dogs in it. Counts bouts through the same tracker as the app, since a bout is what a
user sees. Every file is played on its own, so a bout never runs on into the next one.
"""

import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from barklog.capture import audio_file
from barklog.classify import HOP, SAMPLE_RATE, Classifier, download_model
from barklog.cli import replay
from barklog.config import Detection
from barklog.events import Bout

THRESHOLDS = (0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.6)
KINDS = ("speech", "music")
WORST = 15
MIN_WINDOWS = Detection().min_windows

# Start, end, bark score and the sound it was most like, as `barklog calibration` has them.
Row = tuple[float, float, float, str]


@dataclass
class Recording:
    path: Path
    rows: list[Row]

    @property
    def seconds(self) -> float:
        return len(self.rows) * HOP / SAMPLE_RATE


classifier = cache(Classifier)  # one per process


def listen(path: Path) -> Recording:
    rows = []
    for window in audio_file(path):
        result = classifier()(window.samples)
        rows.append((window.start, window.end, result.score, result.top_label))
    return Recording(path, rows)


def bouts(recording: Recording, threshold: float, min_windows: int = MIN_WINDOWS) -> list[Bout]:
    return replay(recording.rows, Detection(min_windows=min_windows), threshold)


def per_hour(recordings: list[Recording], threshold: float) -> float:
    count = sum(len(bouts(r, threshold)) for r in recordings)
    return count / (sum(r.seconds for r in recordings) / 3600)


def main(root: Path) -> None:
    download_model()
    for kind in KINDS:
        paths = sorted((root / kind).rglob("*.wav"))
        if not paths:
            sys.exit(f"no recordings in {root / kind}")
        with ProcessPoolExecutor() as pool:
            recordings = list(pool.map(listen, paths, chunksize=4))
        report(kind, recordings)


def report(kind: str, recordings: list[Recording]) -> None:
    hours = sum(r.seconds for r in recordings) / 3600
    print(f"\n{kind}: {len(recordings)} recordings, {hours:.1f} hours\n")
    print(f"min_windows = {MIN_WINDOWS}")
    print("threshold             " + "".join(f"{t:>8}" for t in THRESHOLDS))
    found = {t: [(b, r) for r in recordings for b in bouts(r, t)] for t in THRESHOLDS}
    print("false alarms          " + "".join(f"{len(found[t]):>8}" for t in THRESHOLDS))
    rates = [per_hour(recordings, t) for t in THRESHOLDS]
    print("false alarms per hour " + "".join(f"{rate:>8.2f}" for rate in rates))
    affected = [len({r.path for _, r in found[t]}) for t in THRESHOLDS]
    print("recordings with any   " + "".join(f"{n:>8}" for n in affected))

    once = [sum(len(bouts(r, t, min_windows=1)) for r in recordings) for t in THRESHOLDS]
    print("if min_windows = 1    " + "".join(f"{n:>8}" for n in once))

    default = Detection().threshold
    print(f"\nBy source, at {default}:")
    for source in sorted({r.path.parent.name for r in recordings}):
        part = [r for r in recordings if r.path.parent.name == source]
        count = sum(r.path.parent.name == source for _, r in found[default])
        print(f"  {source}: {count} in {sum(r.seconds for r in part) / 3600:.1f} hours")

    print("\nHighest scores, to check for real dogs:")
    for bout, recording in sorted(found[min(THRESHOLDS)], key=lambda hit: -hit[0].peak)[:WORST]:
        start, _, score, label = peak_window(recording, bout)
        print(f"  {score:.2f}  {recording.path.name}  at {start:.0f} s, sounded most like: {label}")


def peak_window(recording: Recording, bout: Bout) -> Row:
    """The window that scored highest, since a long bout can be mostly something else."""
    inside = [row for row in recording.rows if bout.start <= row[0] and row[1] <= bout.end]
    return max(inside, key=lambda row: row[2])


if __name__ == "__main__":
    main(Path(sys.argv[1]))
