"""Turns a stream of per-window scores for one kind of sound into bouts. Pure logic, no I/O."""

from __future__ import annotations

from dataclasses import dataclass

from .config import Detection

BARKING = "barking"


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
