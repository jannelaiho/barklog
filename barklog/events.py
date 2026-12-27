"""Turns a stream of per-window scores for one kind of sound into bouts. Pure logic, no I/O."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace

from .config import Detection

BARKING = "barking"
OTHER_DOG = "another_dog"

# Windows. More is surer whose bark it is, but slower to notice that the other dog answers.
MEMORY = 8


@dataclass
class Bout:
    """A run of barking or of another sound. Times are Unix seconds, accurate to about a window."""

    start: float
    end: float
    peak: float
    bursts: int = 1  # separate barks, or unbroken runs of them
    kind: str = BARKING

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class Change:
    kind: str  # "started", "updated" or "ended"
    bout: Bout


class BoutTracker:
    def __init__(self, settings: Detection, kind: str = BARKING):
        self.settings = settings
        self.kind = kind
        self.bout: Bout | None = None
        self._barking = False
        self._pending: list[tuple[float, float, float]] = []
        self._last_start: float | None = None

    def update(self, start: float, end: float, score: float) -> list[Change]:
        """Feed one analysis window. Returns what changed, in order."""
        s = self.settings
        changes: list[Change] = []

        # Missing audio or a clock jump in either direction: never bridge it.
        if self._last_start is not None and not 0 <= start - self._last_start < s.merge_gap:
            changes += self.finish()
        self._last_start = start

        if self._barking and self.bout:
            if score >= s.release:
                self._extend(self.bout, end, score)
                changes.append(Change("updated", self.bout))
            else:
                self._barking = False
        elif score >= s.threshold:
            self._pending.append((start, end, score))
            if len(self._pending) >= s.min_windows:
                changes += self._start_burst()
        else:
            self._pending.clear()

        waiting = self._barking or self._pending
        if self.bout and not waiting and start - self.bout.end >= s.merge_gap:
            changes += self.finish()
        return changes

    def finish(self) -> list[Change]:
        """Close the open bout, if any (end of stream, shutdown)."""
        bout, self.bout = self.bout, None
        self._barking = False
        self._pending.clear()
        return [Change("ended", bout)] if bout else []

    def _start_burst(self) -> list[Change]:
        first, end = self._pending[0][0], self._pending[-1][1]
        peak = max(p[2] for p in self._pending)
        self._pending.clear()
        self._barking = True
        changes: list[Change] = []
        if self.bout and first - self.bout.end >= self.settings.merge_gap:
            changes += [Change("ended", self.bout)]
            self.bout = None
        if self.bout:
            self._extend(self.bout, end, peak)
            self.bout.bursts += 1
            return changes + [Change("updated", self.bout)]
        self.bout = Bout(first, end, peak, kind=self.kind)
        return changes + [Change("started", self.bout)]

    @staticmethod
    def _extend(bout: Bout, end: float, score: float) -> None:
        bout.end = max(bout.end, end)
        bout.peak = max(bout.peak, score)


class Whose:
    """Gives each bark to your own dog or to another, by the last few windows with barking.

    It finds the bursts with the same rules as BoutTracker, and holds the first windows back until
    it is sure there is one. Each window of a burst then goes to exactly one of the two dogs. So
    their trackers must take whatever they get here: `taken` has the settings for that."""

    def __init__(self, settings: Detection):
        self._settings = settings
        self.taken = replace(settings, threshold=settings.release, min_windows=1)
        self._votes: deque[float] = deque(maxlen=MEMORY)
        self._previous = self._last_bark = 0.0
        self._barking = False
        self._mine = True
        self._doubts = 0  # windows in a row in which the votes were for the other of the two
        self._held: list[tuple[float, float, float, float]] = []

    def update(
        self, start: float, end: float, score: float, own: float
    ) -> list[tuple[float, float, dict[str, float]]]:
        """Feed one analysis window. Returns windows with a score for each of the two."""
        s = self._settings
        ready = []
        if not 0 <= start - self._previous < s.merge_gap:  # sound was lost or the clock changed
            ready = self.finish()
        elif start - self._last_bark >= s.merge_gap:
            self._votes.clear()  # the next bark is another bout, so perhaps another dog
        self._previous = start

        self._held.append((start, end, score, own))
        if self._barking:
            self._barking = score >= s.release
            if self._barking:
                self._vote(start, own)
                self._doubts = 0 if (sum(self._votes) >= 0) == self._mine else self._doubts + 1
                if self._doubts >= s.min_windows:
                    self._decide()
        elif score >= s.threshold:
            if len(self._held) < s.min_windows:
                return ready
            self._barking = True
            for at, _, _, vote in self._held:
                self._vote(at, vote)
            self._decide()
        return ready + self._release()

    def finish(self) -> list[tuple[float, float, dict[str, float]]]:
        """Forget which dog it was: the next bark may be another's."""
        ready = self._release()
        self._barking = False
        self._votes.clear()
        return ready

    def _vote(self, start: float, own: float) -> None:
        self._votes.append(own)
        self._last_bark = start

    def _decide(self) -> None:
        self._mine = sum(self._votes) >= 0
        self._doubts = 0

    def _release(self) -> list[tuple[float, float, dict[str, float]]]:
        held, self._held = self._held, []
        mine, other = self._barking and self._mine, self._barking and not self._mine
        return [
            (start, end, {BARKING: score * mine, OTHER_DOG: score * other})
            for start, end, score, _ in held
        ]
