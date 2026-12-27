"""Tells your own dog from the others, with a small model learned from your own recordings.

YAMNet's 521 scores for a bark differ a little from dog to dog. Learning finds the mix of them that
differs most between two groups of recordings. Everything happens on this computer, and what is
kept is one number per score, not sound.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .classify import HOP, MODEL_SHA256, SAMPLE_RATE, ModelError
from .config import data_dir

SCORES = 521

# docs/tuning.md has the numbers behind this.
CAUTION = 0.0003  # higher trusts the recordings less and keeps the model simpler

FEWEST_RECORDINGS = 5  # of each side
FEWEST_WINDOWS = 40  # with barking in them, of each side: 20 seconds
PARTS = 5  # the recordings are split into this many to check what was learned
GOOD_ENOUGH = 2 / 3  # of the recordings kept aside, for each side. Guessing gets half.


class LearningError(RuntimeError):
    pass


def own_dog_path() -> Path:
    return data_dir() / "own-dog.json"


@dataclass
class OwnDog:
    weights: np.ndarray  # one for each of YAMNet's scores
    offset: float

    def __call__(self, scores: np.ndarray) -> np.ndarray:
        """Above 0 for your own dog, below for another. For one window or a row for each."""
        return spread(scores) @ self.weights + self.offset

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.unlink(missing_ok=True)
        tmp.touch(mode=0o600)
        data = {
            "yamnet": MODEL_SHA256,
            "offset": self.offset,
            "weights": [float(w) for w in self.weights],
        }
        tmp.write_text(json.dumps(data))
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: Path) -> OwnDog:
        again = "run `barklog learn-dog` again"
        try:
            data = json.loads(path.read_text())
            if data["yamnet"] != MODEL_SHA256:
                raise ModelError(f"{path} was made for another sound model, {again}")
            model = cls(np.array(data["weights"], np.float64), float(data["offset"]))
        except FileNotFoundError:
            raise ModelError(
                "detection.only_own_dog is on, but barklog has not learned your dog yet: "
                "run `barklog learn-dog` first, or turn it off"
            ) from None
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise ModelError(f"cannot use {path}, {again}: {e}") from e
        # A sum is finite only if every number in it is.
        if model.weights.shape != (SCORES,) or not np.isfinite(model.weights.sum() + model.offset):
            raise ModelError(f"{path} is damaged, {again}")
        return model


def spread(scores: np.ndarray) -> np.ndarray:
    """Undoes the squeezing into 0..1. Most scores are near 0, and the differences are there."""
    p = np.clip(scores.astype(np.float64), 1e-7, 1 - 1e-7)
    return np.log(p / (1 - p))


def learn(own: Sequence[np.ndarray], others: Sequence[np.ndarray]) -> OwnDog:
    """From the scores of the windows with barking, one array for each recording."""
    # The side with fewer recordings is learned by heart more, and new ones of it then score
    # lower than those did. So the line is drawn halfway between recordings kept aside.
    middles = [np.mean(side) for side in _kept_aside(_fit, own, others)]
    model = _fit(own, others)
    return OwnDog(model.weights, model.offset - float(sum(middles)) / 2)


def check(own: Sequence[np.ndarray], others: Sequence[np.ndarray]) -> tuple[int, int]:
    """How many recordings of each side it gets right when it has not learned from them."""
    mine, theirs = _kept_aside(learn, own, others)
    return sum(m >= 0 for m in mine), sum(m < 0 for m in theirs)


def _fit(own: Sequence[np.ndarray], others: Sequence[np.ndarray]) -> OwnDog:
    """Ridge regression: the best straight line between the two, held back by CAUTION."""
    mine, theirs = np.concatenate(own), np.concatenate(others)
    x = spread(np.concatenate([mine, theirs]))
    target = np.repeat([1.0, -1.0], [len(mine), len(theirs)])
    # Both sides count the same, however much there is of each.
    share = np.repeat([0.5 / len(mine), 0.5 / len(theirs)], [len(mine), len(theirs)])

    middle = share @ x
    scale = x.std(axis=0) + 1e-3 * x.std() + 1e-9
    z = (x - middle) / scale * np.sqrt(share)[:, None] / np.sqrt(x.shape[1])
    # Solved for the scores or for the windows, whichever are fewer. The result is the same.
    t = target * np.sqrt(share)
    if len(z) < z.shape[1]:
        w = z.T @ np.linalg.solve(z @ z.T + CAUTION * np.eye(len(z)), t)
    else:
        w = np.linalg.solve(z.T @ z + CAUTION * np.eye(z.shape[1]), z.T @ t)
    weights = w / np.sqrt(x.shape[1]) / scale
    return OwnDog(weights, float(-middle @ weights))


def _kept_aside(
    how: Callable[[Sequence[np.ndarray], Sequence[np.ndarray]], OwnDog],
    own: Sequence[np.ndarray],
    others: Sequence[np.ndarray],
) -> tuple[list[float], list[float]]:
    """How much each recording sounds like your own dog, to a model made without it.

    Neighbouring recordings are kept aside together, because those of one day sound alike and
    would make it look better than it is."""
    found: tuple[list[float], list[float]] = ([], [])
    for part in range(PARTS):
        aside, rest = zip(*(_split(side, part) for side in (own, others)), strict=True)
        model = how(*rest)
        for side, recordings in zip(found, aside, strict=True):
            side += [float(model(r).mean()) for r in recordings]
    return found


def _split(recordings: Sequence[np.ndarray], part: int) -> tuple[list, list]:
    first, end = (len(recordings) * p // PARTS for p in (part, part + 1))
    return list(recordings[first:end]), [*recordings[:first], *recordings[end:]]


def require_enough(name: str, recordings: Sequence[np.ndarray]) -> None:
    windows = sum(map(len, recordings))
    if len(recordings) < FEWEST_RECORDINGS or windows < FEWEST_WINDOWS:
        hop = HOP / SAMPLE_RATE
        raise LearningError(
            f"not enough of {name}: {len(recordings)} recordings with {windows * hop:.0f} s of "
            f"barking. It takes at least {FEWEST_RECORDINGS} with {FEWEST_WINDOWS * hop:.0f} s in "
            "all, and works better with a few minutes from different days"
        )
