"""Measure the sounds other than barking: how many are found, and how many false alarms they give.

    git clone --depth 1 https://github.com/karolpiczak/ESC-50
    python tools/evaluate_sounds.py ESC-50 fsd50k musan

Needs ffmpeg. evaluate_musan.py says how to get MUSAN. The clips of FSD50K are fetched one by one
into the folder `fsd50k`, about 4,000 of them. Each has a licence of its own, some CC BY-NC, so
none is part of this repository.

FSD50K has no label for howling or whining. So those clips were picked by title and description:
real dogs, no people or wolves, and nothing processed. barklog does not offer whining. It
is measured here to show why.
"""

import csv
import json
import os
import random
import re
import sys
import time
import urllib.request
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from itertools import repeat
from pathlib import Path

import numpy as np

from barklog.capture import audio_file
from barklog.classify import HOP, SAMPLE_RATE, WINDOW, Classifier, download_model
from barklog.cli import replay
from barklog.config import Detection
from barklog.events import BARKING
from barklog.sounds import MIN_WINDOWS, SOUNDS, THRESHOLD, Sound

SOUNDS["whining"] = Sound(("Whimper (dog)",))
SOURCE = "https://huggingface.co/datasets/Fhrozen/FSD50k/resolve/main"
THRESHOLDS = (0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5)
STEP = HOP / SAMPLE_RATE

HOWLING = """155317 325466 325469 325470 325473 325474 369648 208652 235879 235881 248315 115357
115423 252678 158974 158975 158976 128469 155310 155313 155315 155322 325465 325471 325472 325475
325476 55154 55155 55156 55157 382736""".split()
WHINING = """155311 72579 127111 118966 118967 118968 118969 118970 350592 235926 277195 121890
121891 208031 169142 142644 276085 77491 57596 17810 165913 401307 164311 125577 369577""".split()
MAYBE_NOT_BARKING = re.compile("howl|whin|whimper|cry|moan")
ANY = 2600  # clips of any other sound
# And more of what is common in a home and easily mistaken.
ALIKE = {
    "Telephone": 60,
    "Bell": 80,
    "Alarm": 60,
    "Chime": 40,
    "Chink_and_clink": 80,
    "Dishes_and_pots_and_pans": 80,
    "Crying_and_sobbing": 80,
    "Bark": 150,
    "Growling": 40,
    "Meow": 60,
    "Siren": 40,
    "Squeak": 60,
    "Crumpling_and_crinkling": 30,
    "Cutlery_and_silverware": 60,
    "Screaming": 50,
    "Singing": 50,
}


@dataclass
class Clip:
    path: Path
    label: str
    sounds: tuple[str, ...] = ()  # what is in it
    unclear: tuple[str, ...] = ()  # what may be in it, so it counts neither way


@dataclass
class Heard:
    starts: np.ndarray
    scores: dict[str, np.ndarray]


def fetch(path: Path, name: str) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(8):
        try:
            with urllib.request.urlopen(f"{SOURCE}/{name}", timeout=60) as response:
                data = response.read()
            break
        except OSError:
            if attempt == 7:
                raise
            time.sleep(5 * 2 ** min(attempt, 5))  # the server limits how much one may ask for
    part = path.with_suffix(".part")
    part.write_bytes(data)
    os.replace(part, path)


def fsd50k(root: Path) -> list[Clip]:
    listed: dict[str, dict] = {}
    for split in ("dev", "eval"):
        info, labels = root / f"{split}.json", root / f"{split}.csv"
        fetch(info, f"metadata/{split}_clips_info_FSD50K.json")
        fetch(labels, f"labels/{split}.csv")
        about = json.loads(info.read_text())
        with open(labels) as f:
            for row in csv.DictReader(f):
                facts = {"split": split, "labels": row["labels"].split(",")}
                listed[row["fname"]] = about[row["fname"]] | facts
    draw = random.Random(16)

    def some(label: str, most: int) -> list[str]:
        """Up to five from one person, so that nobody's collection decides the result."""
        names = [name for name, facts in listed.items() if label in facts["labels"]]
        draw.shuffle(names)
        chosen: dict[str, None] = {}
        by: Counter[str] = Counter()
        for limit in range(1, 6):
            for name in names:
                person = listed[name]["uploader"]
                if name not in chosen and by[person] < limit and len(chosen) < most:
                    chosen[name] = None
                    by[person] += 1
        return list(chosen)

    picked = {
        "howling": HOWLING,
        "whining": WHINING,
        "doorbell": [name for name, facts in listed.items() if "Doorbell" in facts["labels"]],
        "breaking_glass": some("Shatter", 240),
    }

    def is_other(name: str) -> bool:
        facts = listed[name]
        text = " ".join([facts["title"], facts["description"], *facts["tags"]]).lower()
        dog = "Dog" in facts["labels"] and MAYBE_NOT_BARKING.search(text)
        target = {"Doorbell", "Shatter"}.intersection(facts["labels"])
        return not (dog or target or any(name in names for names in picked.values()))

    others = [name for name in listed if is_other(name)]
    draw.shuffle(others)
    chosen = dict.fromkeys(others[:ANY])
    for label, most in ALIKE.items():
        chosen |= dict.fromkeys(name for name in some(label, most) if is_other(name))

    def clip(name: str, sound: str = "") -> Clip:
        facts = listed[name]
        unclear = ("howling", "whining") if sound in ("howling", "whining") else ()
        path = root / facts["split"] / f"{name}.wav"
        return Clip(path, facts["labels"][0], (sound,) if sound else (), unclear)

    clips = [clip(name, sound) for sound, names in picked.items() for name in names]
    clips += [clip(name) for name in chosen]
    with ThreadPoolExecutor(12) as pool:
        names = [f"clips/{c.path.parent.name}/{c.path.name}" for c in clips]
        list(pool.map(fetch, [c.path for c in clips], names))
    return clips


def esc50(root: Path) -> list[Clip]:
    with open(root / "meta" / "esc50.csv") as f:
        return [
            Clip(
                root / "audio" / row["filename"],
                row["category"],
                ("breaking_glass",) if row["category"] == "glass_breaking" else (),
            )
            for row in csv.DictReader(f)
        ]


classifier = cache(lambda: Classifier(sounds=SOUNDS))  # one per process


def listen(path: Path, pad: bool) -> Heard:
    """A clip gets a second of silence around it, as evaluate_esc50.py explains."""
    if pad:
        clip = np.pad(np.concatenate([w.samples[:HOP] for w in audio_file(path)]), WINDOW)
        windows: Iterable = (clip[s : s + WINDOW] for s in range(0, len(clip) - WINDOW + 1, HOP))
    else:
        windows = (w.samples for w in audio_file(path))
    results = [classifier()(window).scores for window in windows]
    scores = {kind: np.array([r[kind] for r in results]) for kind in (BARKING, *SOUNDS)}
    return Heard(np.arange(len(results)) * STEP, scores)


def count(heard: Heard, kind: str, threshold: float) -> int:
    """Bouts, through the same tracker as the app."""
    scores = heard.scores[kind]
    if scores.max(initial=0) < threshold:
        return 0  # the same answer, sooner
    rows = [(t, t + 2 * STEP, s, "") for t, s in zip(heard.starts, scores, strict=True)]
    return len(replay(rows, Detection(threshold, threshold, MIN_WINDOWS), threshold))


def report_clips(name: str, clips: list[Clip], heard: list[Heard]) -> None:
    print(f"\n{name}: {len(clips)} clips. Clips with a bout, by threshold")
    print(" " * 34 + "".join(f"{t:>6}" for t in THRESHOLDS))
    for kind in SOUNDS:
        pairs = list(zip(clips, heard, strict=True))
        right = [h for c, h in pairs if kind in c.sounds]
        wrong = [(c, h) for c, h in pairs if kind not in c.sounds + c.unclear]
        if right:
            show(f"{kind}, found of {len(right)}", [hits(right, kind, t) for t in THRESHOLDS])
        if kind in ("howling", "whining") and right:
            barks = [hits(right, BARKING, t) for t in THRESHOLDS]
            show("    logged as barking", barks)
        others = [h for _, h in wrong]
        show(f"{kind}, false of {len(wrong)}", [hits(others, kind, t) for t in THRESHOLDS])
        labels = Counter(c.label for c, h in wrong if count(h, kind, THRESHOLD))
        print(f"    false at {THRESHOLD}: {dict(labels.most_common(8))}")


def hits(heard: list[Heard], kind: str, threshold: float) -> int:
    return sum(count(h, kind, threshold) > 0 for h in heard)


def report_hours(name: str, heard: list[Heard]) -> None:
    hours = sum(len(h.starts) for h in heard) * STEP / 3600
    print(f"\n{name}: {hours:.1f} hours. False alarms, by threshold")
    print(" " * 34 + "".join(f"{t:>6}" for t in THRESHOLDS))
    for kind in SOUNDS:
        show(kind, [sum(count(h, kind, t) for h in heard) for t in THRESHOLDS])


def show(name: str, values: list[int]) -> None:
    print(f"{name:<34}" + "".join(f"{v:>6}" for v in values), flush=True)


def main(esc: Path, fsd: Path, musan: Path) -> None:
    download_model()
    with ProcessPoolExecutor() as pool:
        for name, clips in (("ESC-50", esc50(esc)), ("FSD50K", fsd50k(fsd))):
            paths = [c.path for c in clips]
            report_clips(name, clips, list(pool.map(listen, paths, repeat(True), chunksize=8)))
        for kind in ("speech", "music"):
            paths = sorted((musan / kind).rglob("*.wav"))
            if not paths:
                sys.exit(f"no recordings in {musan / kind}")
            report_hours(f"MUSAN {kind}", list(pool.map(listen, paths, repeat(False))))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:4]))
