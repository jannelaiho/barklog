"""SQLite event log. Times are Unix seconds (UTC); the CLI shows local time."""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path

from .events import BARKING, Bout

SCHEMA = """
CREATE TABLE IF NOT EXISTS bouts (
    id INTEGER PRIMARY KEY,
    start REAL NOT NULL,
    end REAL NOT NULL,
    peak REAL NOT NULL,
    bursts INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'barking'
);
CREATE INDEX IF NOT EXISTS bouts_start ON bouts (start);

-- When the logger was actually listening, so "no barks" can be told from "not running".
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    start REAL NOT NULL,
    end REAL NOT NULL
);

-- Filled only by `barklog run --calibrate`.
CREATE TABLE IF NOT EXISTS calibration (
    start REAL NOT NULL,
    end REAL NOT NULL,
    score REAL NOT NULL,
    top_label TEXT NOT NULL
);

-- Which way of scoring those rows have: classify.SCORING when the first of them was stored.
CREATE TABLE IF NOT EXISTS calibration_scoring (
    version INTEGER NOT NULL
);

-- Daily digests sent, or being sent, so that a restart does not send one twice.
CREATE TABLE IF NOT EXISTS digests (
    day TEXT NOT NULL,
    target TEXT NOT NULL,
    PRIMARY KEY (day, target)
);
"""


class StoreError(RuntimeError):
    pass


class Store:
    """The methods about calibration that write must not be called inside an open transaction: each
    needs its own, and SQLite has only one at a time."""

    PATIENCE = 5.0  # seconds to wait for other programs when clearing

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600)
        self.path = path
        self._inode = path.stat().st_ino
        self._scoring: int | None = None  # of the calibration rows that this program adds
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA secure_delete = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = NORMAL")
        self.db.executescript(SCHEMA)
        self._add_kind()

    def _add_kind(self) -> None:
        """Older logs lack this column, and everything in them is barking."""

        def missing() -> bool:
            columns = self.db.execute("PRAGMA table_info(bouts)")
            return "kind" not in [name for _, name, *_ in columns]

        if not missing():
            return
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if missing():  # still, now that no other barklog can be adding it
                self.db.execute(
                    f"ALTER TABLE bouts ADD COLUMN kind TEXT NOT NULL DEFAULT '{BARKING}'"
                )

    def close(self) -> None:
        self.db.close()

    def lock(self) -> None:
        """Make sure only one logger writes here. Released when the process ends."""
        self._lock = os.open(f"{self.path}.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(self._lock, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise StoreError("another barklog is already listening, stop it first") from None

    def check_file(self) -> None:
        """SQLite keeps writing happily to a deleted file, so notice that ourselves."""
        try:
            same = self.path.stat().st_ino == self._inode
        except FileNotFoundError:
            same = False
        if not same:
            raise StoreError("the database file was deleted or replaced, please restart")

    def add_bout(self, bout: Bout) -> int:
        cursor = self.db.execute(
            "INSERT INTO bouts (start, end, peak, bursts, kind) VALUES (?, ?, ?, ?, ?)",
            (bout.start, bout.end, bout.peak, bout.bursts, bout.kind),
        )
        return cursor.lastrowid or 0

    def update_bout(self, bout_id: int, bout: Bout) -> None:
        self.db.execute(
            "UPDATE bouts SET end = ?, peak = ?, bursts = ? WHERE id = ?",
            (bout.end, bout.peak, bout.bursts, bout_id),
        )

    def bouts(self, since: float, until: float) -> list[Bout]:
        """Barking only, so that no other sound is ever counted as a bark."""
        return self._bouts("kind = ?", since, until)

    def other_sounds(self, since: float, until: float) -> list[Bout]:
        return self._bouts("kind != ?", since, until)

    def _bouts(self, which: str, since: float, until: float) -> list[Bout]:
        """Return the part of each bout inside the range, even if it started days earlier."""
        if since >= until:
            return []
        rows = self.db.execute(
            "SELECT max(start, ?), min(end, ?), peak, bursts, kind FROM bouts"
            f" WHERE {which} AND end > ? AND start < ? ORDER BY start",
            (since, until, BARKING, since, until),
        )
        return [Bout(*row) for row in rows]

    def is_empty(self) -> bool:
        """Whether nothing was ever logged, not even listening."""
        query = "SELECT EXISTS (SELECT 1 FROM bouts) OR EXISTS (SELECT 1 FROM sessions)"
        return not self.db.execute(query).fetchone()[0]

    def start_session(self, now: float) -> int:
        return (
            self.db.execute("INSERT INTO sessions (start, end) VALUES (?, ?)", (now, now)).lastrowid
            or 0
        )

    def touch_session(self, session_id: int, now: float) -> None:
        self.db.execute("UPDATE sessions SET end = ? WHERE id = ?", (now, session_id))

    def listening(self, since: float, until: float) -> list[tuple[float, float]]:
        """When it was listening within the range, in order and without overlaps."""
        rows = self.db.execute(
            "SELECT start, end FROM sessions WHERE end > ? AND start < ? ORDER BY start",
            (since, until),
        )
        spans, covered = [], since
        for start, end in rows:  # may overlap if the clock was set back
            start, end = max(start, covered), min(end, until)
            if end > start:
                spans.append((start, end))
                covered = end
        return spans

    def listened(self, since: float, until: float) -> float:
        """Seconds of listening within the range."""
        return sum(end - start for start, end in self.listening(since, until))

    def claim_digest(self, day: str, target: str) -> bool:
        """Mark a digest as sent. False if it already was."""
        # On disk before the message goes out, so that a power cut can't lose the mark.
        self.db.execute("PRAGMA synchronous = FULL")
        cursor = self.db.execute("INSERT OR IGNORE INTO digests VALUES (?, ?)", (day, target))
        return cursor.rowcount == 1

    def release_digest(self, day: str, target: str) -> None:
        self.db.execute("DELETE FROM digests WHERE day = ? AND target = ?", (day, target))

    def start_calibration(self, scoring: int) -> bool:
        """Note how the rows to come are scored. False if rows scored another way are still there:
        counting both kinds together gives wrong numbers."""
        self._scoring = scoring
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._note_scoring()
        return self.calibration_scoring() == scoring

    def _note_scoring(self) -> None:
        """Only while there are no rows, so that the note is true of every row."""
        if self.db.execute("SELECT 1 FROM calibration LIMIT 1").fetchone() is None:
            self.db.execute("DELETE FROM calibration_scoring")
            self.db.execute("INSERT INTO calibration_scoring VALUES (?)", (self._scoring,))

    def calibration_scoring(self) -> int | None:
        """None for rows from before barklog noted this, which were all scored in older ways."""
        row = self.db.execute("SELECT version FROM calibration_scoring").fetchone()
        return row[0] if row else None

    def add_calibration(self, start: float, end: float, score: float, label: str) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self._scoring is not None:
                # Again, because `barklog calibration --clear` may have run since the start.
                self._note_scoring()
            self.db.execute(
                "INSERT INTO calibration VALUES (?, ?, ?, ?)", (start, end, score, label)
            )

    def calibration(self) -> list[tuple[float, float, float, str]]:
        return self.db.execute("SELECT * FROM calibration ORDER BY start").fetchall()

    def clear_calibration(self) -> None:
        with self.db:  # together, or a logger could add a row in between and keep the old note
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("DELETE FROM calibration")
            self.db.execute("DELETE FROM calibration_scoring")
        # The write-ahead file may still hold the rows, and cannot be emptied while another program
        # is in the middle of something. A logger is only ever for a moment, so try for a while.
        # Not with SQLite's own wait: that keeps a logger from writing for as long as it lasts.
        (usual,) = self.db.execute("PRAGMA busy_timeout").fetchone()
        self.db.execute("PRAGMA busy_timeout = 0")
        try:
            give_up = time.monotonic() + self.PATIENCE
            while self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                if time.monotonic() >= give_up:
                    raise StoreError(
                        "the calibration data is deleted, but traces of it may remain on disk, "
                        "because another program is using the database. Close it and run this "
                        "again."
                    )
                time.sleep(0.02)
        finally:
            self.db.execute(f"PRAGMA busy_timeout = {usual}")
