"""The sounds barklog can log besides barking, and one bout tracker for each that is on."""

from __future__ import annotations

from dataclasses import dataclass, replace

from .config import Config
from .events import BARKING, BoutTracker, Change

THRESHOLD = 0.1
MIN_WINDOWS = 2


@dataclass(frozen=True)
class Sound:
    labels: tuple[str, ...]  # YAMNet's names for it. The highest one counts.
    unless: tuple[str, ...] = ()  # easily taken for it. If one is higher, it is that
    moment: bool = False  # over at once, so a push says when it was and not that it started


# Named like their settings. docs/tuning.md has the numbers, also for whining, which is left out
# because it can't be told from barking. Nothing here may be about people, least of all speech.
SOUNDS = {
    "howling": Sound(("Howl",)),
    "doorbell": Sound(("Doorbell", "Ding-dong"), moment=True),
    "breaking_glass": Sound(
        ("Shatter",),
        unless=(
            "Chink, clink",
            "Dishes, pots, and pans",
            "Cutlery, silverware",
            "Coin (dropping)",
            "Keys jangling",
        ),
        moment=True,
    ),
}


def spoken(kind: str) -> str:
    return kind.replace("_", " ")


class Trackers:
    """Every sound that is on has its own, so that two at once are two bouts."""

    def __init__(self, config: Config):
        self._trackers = {BARKING: BoutTracker(config.detection)}
        # The user's own threshold was chosen for their dog, so it says nothing about these.
        settings = replace(
            config.detection, threshold=THRESHOLD, release=THRESHOLD, min_windows=MIN_WINDOWS
        )
        for kind in config.sounds.chosen:
            self._trackers[kind] = BoutTracker(settings, kind)

    def update(self, start: float, end: float, scores: dict[str, float]) -> list[Change]:
        """Feed one analysis window, with a score for every sound that is on."""
        return [
            change
            for kind, tracker in self._trackers.items()
            for change in tracker.update(start, end, scores[kind])
        ]

    def finish(self) -> list[Change]:
        return [change for tracker in self._trackers.values() for change in tracker.finish()]
