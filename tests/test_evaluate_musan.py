import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "tools" / "evaluate_musan.py"
spec = importlib.util.spec_from_file_location("evaluate_musan", SCRIPT)
musan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(musan)

HOP = 7_800 / 16_000


def recording(scores, name="a.wav"):
    rows = [(i * HOP, i * HOP + 2 * HOP, score, "Speech") for i, score in enumerate(scores)]
    return musan.Recording(Path(name), rows)


def test_counts_bouts_and_not_windows():
    # Two loud moments close together are one bout, a later one is a second.
    r = recording([0.5, 0.5, 0, 0.5] + [0] * 60 + [0.9, 0])
    assert [b.bursts for b in musan.bouts(r, 0.4, min_windows=1)] == [2, 1]
    assert len(musan.bouts(r, 0.6, min_windows=1)) == 1


def test_two_windows_leave_out_a_single_one():
    r = recording([0.5, 0] + [0] * 60 + [0.5, 0.5, 0])
    assert len(musan.bouts(r, 0.4, min_windows=1)) == 2
    assert len(musan.bouts(r, 0.4, min_windows=2)) == 1


def test_a_threshold_below_the_release_level_keeps_a_sound_together():
    (bout,) = musan.bouts(recording([0, 0.15, 0.15, 0.15, 0]), 0.1)
    assert bout.bursts == 1


def test_describes_a_bout_by_its_highest_window():
    r = recording([0, 0.15, 0.15, 0.7, 0.15, 0])
    r.rows[3] = (*r.rows[3][:3], "Animal")
    (bout,) = musan.bouts(r, 0.1)
    assert musan.peak_window(r, bout) == (3 * HOP, 5 * HOP, 0.7, "Animal")


def test_rate_is_over_all_recordings_also_the_quiet_ones():
    hour = round(3600 / HOP)
    loud = recording([0.5, 0.5] + [0] * (hour - 2))
    quiet = recording([0] * hour, "b.wav")
    assert musan.per_hour([loud, quiet], 0.4) == pytest.approx(0.5, rel=1e-3)
