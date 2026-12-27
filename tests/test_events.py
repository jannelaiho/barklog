import pytest

from barklog.config import Detection
from barklog.events import BoutTracker

HOP, WINDOW = 0.5, 1.0

# Fixed here and not the app's defaults, so the scores below stay easy to read.
SETTINGS = {"threshold": 0.4, "release": 0.2, "min_windows": 1}


def run(scores, start=1000.0, **settings):
    tracker = BoutTracker(Detection(**{**SETTINGS, **settings}))
    changes = []
    for i, score in enumerate(scores):
        t = start + i * HOP
        changes += tracker.update(t, t + WINDOW, score)
    return changes + tracker.finish()


def ended(changes):
    return [c.bout for c in changes if c.kind == "ended"]


def test_quiet_gives_nothing():
    assert run([0.0, 0.1, 0.39] * 20) == []


def test_single_bark():
    changes = run([0, 0.8, 0.5, 0] + [0] * 30)
    assert [c.kind for c in changes] == ["started", "updated", "ended"]
    (bout,) = ended(changes)
    assert (bout.start, bout.end, bout.peak, bout.bursts) == (1000.5, 1002.0, 0.8, 1)


def test_hysteresis_keeps_a_wavering_bark_together():
    (bout,) = ended(run([0.5, 0.25, 0.45, 0.25, 0.5, 0]))
    assert bout.bursts == 1


def test_score_between_release_and_threshold_never_starts():
    assert run([0.35] * 50) == []


def test_barks_within_gap_are_one_bout():
    (bout,) = ended(run([0.8] + [0] * 15 + [0.9] + [0] * 30))
    assert bout.bursts == 2
    assert bout.peak == 0.9


def test_barks_beyond_gap_are_two_bouts():
    first, second = ended(run([0.8] + [0] * 30 + [0.9] + [0] * 30))
    assert first.bursts == second.bursts == 1
    assert second.start - first.end >= 10


def test_bout_ends_as_soon_as_the_gap_has_passed():
    tracker = BoutTracker(Detection(**SETTINGS))
    tracker.update(0, 1, 0.9)
    kinds = {}
    for i in range(1, 40):
        for change in tracker.update(i * HOP, i * HOP + WINDOW, 0):
            kinds[change.kind] = i * HOP
    assert kinds == {"ended": 11.0}


def test_min_windows_drops_blips():
    assert run([0.9, 0, 0.9, 0], min_windows=2) == []
    (bout,) = ended(run([0, 0.5, 0.9, 0], min_windows=2))
    assert (bout.start, bout.peak) == (1000.5, 0.9)


def test_by_default_a_faint_sound_has_to_last_two_windows():
    defaults = vars(Detection())
    assert run([0.9, 0, 0.9, 0], **defaults) == []
    assert run([0.09] * 50, **defaults) == []
    (bout,) = ended(run([0, 0.11, 0.11, 0], **defaults))
    assert (bout.start, bout.end) == (1000.5, 1002.0)


def test_open_bout_is_closed_at_the_end():
    assert len(ended(run([0.9] * 5))) == 1


@pytest.mark.parametrize("jump", [3600, -3600])
def test_clock_jump_or_lost_audio_splits_the_bout(jump):
    tracker = BoutTracker(Detection(**SETTINGS))
    changes = tracker.update(10_000, 10_001, 0.9)
    changes += tracker.update(10_000 + jump, 10_001 + jump, 0.9)
    changes += tracker.finish()
    assert [c.kind for c in changes] == ["started", "ended", "started", "ended"]
    assert all(b.duration == 1 for b in ended(changes))
