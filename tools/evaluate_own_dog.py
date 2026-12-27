"""Measure how well barklog tells one dog from another, on two public sets with named dogs.

    python tools/evaluate_own_dog.py FOLDER

Needs ffmpeg, and downloads 0.9 GB into the folder the first time. Neither set is part of this
repository: one states no licence, the other is CC BY-NC-SA.

- Yin and McCowan: 10 dogs, each recorded on several occasions. barklog learns from the first half
  of them and is tried on the others. https://archive.org/details/dog_barks
- DogSpeak: 40 dogs from online videos. barklog learns from each dog's first clips and is tried on
  its last ones. https://huggingface.co/datasets/ArlingtonCL2/DogSpeak_Dataset

Every dog plays your own, with every other dog as the neighbour's, or 200 random pairs of them.
"""

import contextlib
import csv
import hashlib
import io
import multiprocessing
import os
import re
import sys
import time
import urllib.request
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import permutations
from pathlib import Path

import numpy as np

from barklog.capture import audio_file
from barklog.classify import HOP, SAMPLE_RATE, WINDOW, Classifier, Result, download_model
from barklog.config import Config, Detection
from barklog.events import BARKING, Bout
from barklog.own_dog import FEWEST_RECORDINGS, FEWEST_WINDOWS, GOOD_ENOUGH, OwnDog, check, learn
from barklog.sounds import Trackers

YIN = "https://archive.org/download/dog_barks/dog_barks.zip"
YIN_MD5 = "e8ef0441a89f8087ce8fcade3dfe6c93"
DOGSPEAK = "https://huggingface.co/datasets/ArlingtonCL2/DogSpeak_Dataset/resolve/main"
DOGS, CLIPS = 40, 30  # from DogSpeak: dogs, and clips of each to learn from and to try

PAIRS = 200
FEWEST_PAIRS = 20  # for a number that means something
THRESHOLD = Detection().threshold
THRESHOLDS = np.arange(THRESHOLD, 1, 0.02)
SECONDS = (20, 60)  # of barking to learn from, besides all there is
NOISE_DB = 20  # below the bark


@dataclass
class Clip:
    dog: str
    late: bool
    path: Path


@dataclass
class Heard:
    """A clip as the classifier hears it."""

    scores: np.ndarray  # for each window, how much it is a dog
    all: np.ndarray  # and YAMNet's scores for all sounds

    @property
    def barks(self) -> np.ndarray:
        return self.all[self.scores >= THRESHOLD]


def fetch(url: str, path: Path) -> Path:
    for attempt in range(6):
        if path.exists():
            break
        time.sleep(10 * attempt)
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                data = response.read()
        except OSError as e:
            print(f"trying again: {e}")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if not path.exists():
        sys.exit(f"could not download {url}")
    return path


def yin(root: Path) -> list[Clip]:
    packed = fetch(YIN, root / "dog_barks.zip")
    if hashlib.md5(packed.read_bytes()).hexdigest() != YIN_MD5:
        sys.exit(f"{packed} is not the expected file, delete it and try again")
    folder = root / "yin"
    if not folder.exists():
        with zipfile.ZipFile(packed) as z:
            z.extractall(folder)
    occasions = defaultdict(list)
    with open(folder / "annotations.csv") as f:
        for row in csv.DictReader(f):
            # Zoe-4-C-3f.aif and Luke-A-2c.aif: the first number is the occasion.
            number = int(re.findall(r"\d+", row["filename"])[0])
            occasions[row["name"]].append((number, folder / "audio" / row["filename"]))
    clips = []
    for dog, listed in occasions.items():
        numbers = sorted({n for n, _ in listed})
        early = numbers[: (len(numbers) + 1) // 2]
        clips += [Clip(dog, n not in early, path) for n, path in listed]
    return clips


def dogspeak(root: Path) -> list[Clip]:
    folder = root / "dogspeak"
    names = defaultdict(list)
    with open(fetch(f"{DOGSPEAK}/metadata.csv", folder / "metadata.csv")) as f:
        for row in csv.DictReader(f):
            names[row["dog_id"]].append(row["filename"])
    # dog_7 is split over two folders there. Not worth a special case.
    dogs = [d for d, listed in names.items() if len(listed) >= 200 and d != "dog_7"][:DOGS]
    clips = []
    for dog in dogs:
        # Clips are numbered in the order of the videos, so the middle is left out: the same
        # video could otherwise be on both sides.
        listed = sorted(names[dog], key=lambda name: int(name.split("_")[0]))
        n = len(listed)
        for late, part in ((False, listed[: n * 4 // 10]), (True, listed[n * 6 // 10 :])):
            for i in range(CLIPS):
                clips.append(Clip(dog, late, folder / dog / part[i * len(part) // CLIPS]))
    with ThreadPoolExecutor(8) as pool:
        urls = [f"{DOGSPEAK}/dogspeak_released/{c.dog}/{c.path.name}" for c in clips]
        list(pool.map(fetch, urls, [c.path for c in clips]))
    return clips


def hear(path: Path) -> tuple[Heard, Heard]:
    """As recorded, and at the same loudness in the same noise as every other clip. The second
    way takes away what a room or a microphone would tell about whose recording it is."""
    global classify
    classify = globals().get("classify") or Classifier()
    clip = np.pad(np.concatenate([w.samples[:HOP] for w in audio_file(path)]), WINDOW)
    starts = range(0, len(clip) - WINDOW + 1, HOP)
    loudest = max(float(np.sqrt(np.mean(clip[s : s + WINDOW] ** 2))) for s in starts)
    level = 0.05
    noise = np.random.default_rng(len(clip)).normal(0, level * 10 ** (-NOISE_DB / 20), len(clip))
    levelled = (clip * level / max(loudest, 1e-6) + noise).astype(np.float32)
    return listen(clip), listen(levelled)


def listen(clip: np.ndarray) -> Heard:
    windows = [clip[s : s + WINDOW] for s in range(0, len(clip) - WINDOW + 1, HOP)]
    return Heard(
        np.array([classify(w).score for w in windows]),
        np.array([classify.scores(w) for w in windows]),
    )


def bouts(clips: list[Heard], model: OwnDog) -> list[Bout]:
    """What barklog logs of these clips, played one after the other."""
    trackers = Trackers(Config(detection=Detection(only_own_dog=True)))
    changes, i = [], 0
    for clip in clips:
        for score, everything in zip(clip.scores, clip.all, strict=True):
            start = i * HOP / SAMPLE_RATE
            result = Result(float(score), "", own=float(model(everything)))
            end = start + WINDOW / SAMPLE_RATE
            changes += trackers.update(start, end, result.scores, result.own)
            i += 1
    return [c.bout for c in changes + trackers.finish() if c.kind == "ended"]


def own_share(clip: Heard, model: OwnDog) -> float:
    """How much of the barking barklog gives to your own dog, 0 to 1."""
    found = bouts([clip], model)
    own = sum(b.duration for b in found if b.kind == BARKING)
    return own / sum(b.duration for b in found)


def reaches(clip: Heard, threshold: float) -> bool:
    high = clip.scores >= threshold
    return bool((high[:-1] & high[1:]).any())


def main(root: Path) -> None:
    download_model()
    tests = []
    # Every process would otherwise use all cores, and they would slow each other down.
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    for name, clips in (("Yin and McCowan", yin(root)), ("DogSpeak", dogspeak(root))):
        with multiprocessing.get_context("spawn").Pool() as pool:
            heard = pool.map(hear, [c.path for c in clips], chunksize=16)
        for i, how in enumerate(("as recorded", "same loudness, same noise")):
            tests.append((f"{name}, {how}", clips, [h[i] for h in heard]))
    with multiprocessing.get_context("spawn").Pool() as pool:
        for text in pool.starmap(measure, tests):
            print(text)


def measure(title: str, clips: list[Clip], heard: list[Heard]) -> str:
    text = io.StringIO()
    with contextlib.redirect_stdout(text):
        print(title)
        compare(clips, heard)
    return text.getvalue()


def compare(clips: list[Clip], heard: list[Heard]) -> None:
    early, late = defaultdict(list), defaultdict(list)
    for clip, h in zip(clips, heard, strict=True):
        if reaches(h, THRESHOLD):  # else barklog hears no dog in it at all
            (late if clip.late else early)[clip.dog].append(h)
    dogs = [d for d in early if min(len(early[d]), len(late[d])) >= FEWEST_RECORDINGS]
    rng = np.random.default_rng(0)
    pairs = list(permutations(dogs, 2))
    pairs = [pairs[i] for i in sorted(rng.permutation(len(pairs))[:PAIRS])]
    print(f"{len(dogs)} dogs, {len(pairs)} pairs, {sum(len(late[d]) for d in dogs)} clips to try")

    def barks(dog: str, seconds: float | None = None) -> list[np.ndarray]:
        rows = [h.barks for h in early[dog]]
        if seconds is None:
            return rows
        chosen, left = [], windows(seconds)
        most = left // FEWEST_RECORDINGS
        for i in rng.permutation(len(rows)):
            # From at least as many recordings as learn-dog asks for.
            chosen.append(rows[i][: min(left, most)])
            left -= len(chosen[-1])
            if left <= 0:
                break
        return chosen

    def judge(own: str, others: list[str], model: OwnDog) -> list[float]:
        """The share of clips that is right, of each side: most of it given to the right dog."""
        theirs = [h for dog in others for h in late[dog]]
        return [
            float(np.mean([own_share(h, model) > 0.5 for h in late[own]])),
            float(np.mean([own_share(h, model) <= 0.5 for h in theirs])),
        ]

    alone, learned, accepted, stray, both = [], [], [], [], []
    for own, other in pairs:

        def balance(threshold: float, clips=early, own=own, other=other) -> list[float]:
            return [
                float(np.mean([reaches(h, threshold) for h in clips[own]])),
                float(np.mean([not reaches(h, threshold) for h in clips[other]])),
            ]

        alone.append(balance(max(THRESHOLDS, key=lambda t: sum(balance(t))), late))  # noqa: B023
        model = learn(barks(own), barks(other))
        learned.append(judge(own, [other], model))
        stray.append(np.mean([own_share(h, model) > 0 for h in late[other]]))
        turns = zip(late[own], late[other], strict=False)
        both.append(np.mean([len({b.kind for b in bouts(list(t), model)}) == 2 for t in turns]))
        right = check(barks(own), barks(other))
        enough = zip(right, (early[own], early[other]), strict=True)
        accepted.append(
            all(
                n >= GOOD_ENOUGH * len(side) and sum(len(h.barks) for h in side) >= FEWEST_WINDOWS
                for n, side in enough
            )
        )
    print(f"{'':<42}{'own dog':>9}{'other dog':>11}{'both':>6}")
    show("only a threshold, the best for both", alone)
    show("learned from all recordings", learned)
    ok = [row for row, yes in zip(learned, accepted, strict=True) if yes]
    show(f"  the {len(ok)} pairs that learn-dog accepts", ok)
    weak = np.quantile(np.mean(learned, axis=1), 0.1)
    print(f"  one pair in ten is below {weak:.0%}")
    print(f"  clips of the other dog with any of it logged as your own: {np.mean(stray):.0%}")
    print(f"  one clip of each in turn, both dogs logged: {np.mean(both):.0%}")
    for seconds in SECONDS:
        long = {d for d in dogs if sum(map(len, barks(d, seconds))) >= windows(seconds)}
        rows = [
            judge(own, [other], learn(barks(own, seconds), barks(other, seconds)))
            for own, other in pairs
            if {own, other} <= long
        ]
        title = f"learned from {seconds} s of each, {len(rows)} pairs"
        if len(rows) < FEWEST_PAIRS:
            print(f"{title}: too few with that much barking")
        else:
            show(title, rows)

    for count in (1, 3, 6):
        rows = []
        for _ in range(PAIRS // 4):
            own, *rest = rng.permutation(dogs)
            model = learn(barks(own), [row for dog in rest[:count] for row in barks(dog)])
            rows.append(judge(own, rest[count:][:3], model))
        show(f"another dog than the {count} it learned", rows)


def windows(seconds: float) -> int:
    return int(seconds * SAMPLE_RATE / HOP)


def show(name: str, rows: list[list[float]]) -> None:
    own, other = np.mean(rows, axis=0)
    print(f"{name:<42}{own:>9.0%}{other:>11.0%}{(own + other) / 2:>6.0%}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
