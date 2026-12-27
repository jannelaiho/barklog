"""One sentence about a day, and sending it once a day if asked to."""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import date, datetime, time, timedelta

from .config import Config
from .events import Bout
from .notify import Notifier, iso
from .store import Store, StoreError

log = logging.getLogger(__name__)

# The service restarts in seconds and saves its log twice a minute. Don't report that as a gap.
SMALLEST_GAP = 60
CHECK_SECONDS = 30
LONGEST_WAIT = 1800


def digest(store: Store, day: date, now: datetime) -> dict:
    """The facts about a day, or about the part of it before `now` (local time)."""
    since, until = day_bounds(day)
    so_far = now.timestamp() < until
    until = min(until, now.timestamp())
    bouts = store.bouts(since, until)
    listened = store.listened(since, until)
    gap = until - since - listened
    longest = max(bouts, key=lambda b: b.duration, default=None)
    return {
        "day": day.isoformat(),
        "until": iso(until),
        "bouts": len(bouts),
        "total_s": round(sum(b.duration for b in bouts), 1),
        "longest_s": round(longest.duration, 1) if longest else None,
        "longest_start": iso(longest.start) if longest else None,
        "listened_s": round(listened),
        "not_listened_s": round(gap),
        "text": f"{day:%a %d %b}: {sentence(bouts, listened, gap, so_far)}",
    }


def sentence(bouts: list[Bout], listened: float, gap: float, so_far: bool) -> str:
    if not listened and not bouts:
        return "Not listening, so no data."
    missed = f"not listening for {span(gap)}" if gap >= SMALLEST_GAP else ""
    if not bouts:
        if missed:
            return f"Quiet while listening, but {missed}."
        return "Quiet so far." if so_far else "Quiet all day."
    longest = max(bouts, key=lambda b: b.duration)
    length, at = span(longest.duration), clock(longest.start)
    if len(bouts) == 1:
        barked = f"Barked once, for {length} at {at}"
    else:
        barked = f"Barked {len(bouts)}×, longest {length} at {at}"
    return f"{barked}, {f'but {missed}' if missed else 'quiet otherwise'}."


class DigestSender:
    """Sends yesterday's digest from a thread of its own, so the network never delays listening.

    Each target is marked in the database before sending, so no crash or restart can send it
    twice. The mark goes away only if the message certainly did not arrive.
    """

    def __init__(self, config: Config, notifier: Notifier):
        self._path = config.database
        self._at = time.fromisoformat(config.notify.digest_at)
        # Just after midnight, the end of yesterday may not be in the log yet.
        self._at = max(self._at, time(0, 1))
        self._notifier = notifier
        self._done: date | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=30)  # an attempt that is cut off is not repeated

    def _run(self) -> None:
        store = None
        failures = 0
        while True:  # at least one try, even if the microphone fails at once
            try:
                store = store or Store(self._path)  # its own: a connection belongs to one thread
                ok = self.send_due(store, datetime.now())
            except (sqlite3.Error, StoreError, OSError) as e:
                log.error("could not prepare the daily digest: %s", e)
                ok = False
            failures = 0 if ok else failures + 1
            if self._stop.wait(min(CHECK_SECONDS * 2 ** min(failures, 10), LONGEST_WAIT)):
                break
        if store:
            store.close()

    def send_due(self, store: Store, now: datetime) -> bool:
        """Send what is due at `now` (local time). False if something should be tried again."""
        yesterday = now.date() - timedelta(days=1)
        if now.time() < self._at or self._done == yesterday:
            return True
        data = {"event": "digest"} | digest(store, yesterday, now)
        ok = True
        for target in self._notifier.targets:
            if not store.claim_digest(yesterday.isoformat(), target):
                continue
            if not self._notifier.send_once(target, data):
                store.release_digest(yesterday.isoformat(), target)
                ok = False
        if ok:
            self._done = yesterday
        return ok


def day_bounds(day: date) -> tuple[float, float]:
    """Local midnight to midnight, right on daylight saving days too."""
    midnight = datetime(day.year, day.month, day.day)
    return midnight.timestamp(), (midnight + timedelta(days=1)).timestamp()


def clock(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%H:%M")


def span(seconds: float) -> str:
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds} s"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {rest} s" if rest and minutes < 10 else f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"
