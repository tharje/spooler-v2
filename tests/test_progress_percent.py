"""The percentage on a printer card: the printer's own figure first, then layers, then time.

The server works it out (printers/base.py, _progress_percent); the card only shows it.
Layers understate it, as the first layers take longest (issue #56), so a figure the
printer itself reports always wins over them."""
from printers.base import _progress_percent as progress


def test_a_printers_own_percentage_wins_over_layers():
    # CC2 sends both: layer 40 of 133 is 30 %, while the printer says 55 %
    assert progress({"CurrentTicks": 55, "TotalTicks": 100, "CurrentLayer": 40, "TotalLayer": 133}) == 55


def test_the_percentage_is_kept_within_0_and_100():
    assert progress({"CurrentTicks": 104, "TotalTicks": 100}) == 100
    assert progress({"CurrentTicks": -3, "TotalTicks": 100}) == 0


def test_cc1_ticks_are_seconds_so_layers_still_decide():
    assert progress({"CurrentTicks": 1200, "TotalTicks": 3600, "CurrentLayer": 50, "TotalLayer": 100}) == 50


def test_a_cc1s_own_progress_wins_over_layers():
    # seen on 2026-12-03: layer 20 of 206 (10 %), 720 of 4428 s, the CC1 itself says 13 %
    assert progress({"Progress": 13, "CurrentTicks": 720, "TotalTicks": 4428,
                     "CurrentLayer": 20, "TotalLayer": 206}) == 13


def test_a_finished_cc1_reading_0_again_falls_back_to_layers():
    assert progress({"Progress": 0, "CurrentTicks": 3352, "TotalTicks": 3352,
                     "CurrentLayer": 200, "TotalLayer": 200}) == 100


def test_cc1_without_layers_uses_the_time():
    assert progress({"CurrentTicks": 900, "TotalTicks": 3600, "TotalLayer": 0}) == 25


def test_nothing_to_go_on():
    assert progress({"TotalTicks": 0, "TotalLayer": 0}) is None
