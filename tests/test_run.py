import pytest

from aimtrainer_overlay.run import (
    ABORTED, FINISHED, IDLE, RUNNING, GameStateMachine, Reference, Run, Signals,
)


def test_reference_pace():
    pb = Reference("me", seconds=200)  # 100 kills in 200 s = 30 kills/min
    assert pb.kills_per_minute == 30
    assert pb.kills_at(60, 100) == 30
    assert pb.kills_at(1000, 100) == 100  # capped at the target


def test_run_projection_and_deltas():
    run = Run(target_kills=100)
    run.start(0.0)
    for i in range(1, 41):  # 40 kills in 60 s = 40 kills/min
        run.add_kill(i * 1.5)
    snap = run.snapshot(60.0, pb=Reference("me", 200), record=Reference("wr", 120))
    assert snap["kills"] == 40
    assert snap["elapsed"] == 60
    assert snap["kills_per_minute"] == 40
    assert snap["projected_seconds"] == 150
    assert snap["progress"] == 0.4
    assert snap["pb"]["kills_now"] == 30 and snap["pb"]["progress"] == 0.3
    assert snap["pb"]["delta_seconds"] == -50       # ahead of PB
    assert snap["pb"]["kills_ahead"] == 10
    assert snap["record"]["kills_now"] == 50
    assert snap["record"]["delta_seconds"] == 30    # behind #1


def test_run_finishes_on_last_kill():
    run = Run(target_kills=3)
    run.start(10.0)
    for t in (11.0, 12.0, 13.0):
        run.add_kill(t)
    assert run.state == FINISHED
    assert run.elapsed(99.0) == 3.0
    assert run.projected_seconds(99.0) == 3.0


def test_recent_kpm():
    run = Run(target_kills=100, recent_window=30)
    run.start(0.0)
    for t in range(0, 60, 2):  # 1 kill / 2 s for the first minute
        run.add_kill(float(t))
    assert run.recent_kills_per_minute(60.0) == pytest.approx(30, abs=2)
    assert run.recent_kills_per_minute(90.0) == 0


def test_set_kills_corrects_both_ways():
    run = Run()
    run.start(0.0)
    run.add_kill(1.0)
    run.set_kills(3, 2.0)
    assert run.kills == 3
    run.set_kills(2, 3.0)
    assert run.kills == 2


def _machine(**kw):
    return GameStateMachine(run=Run(target_kills=5), confirm_seconds=0.5, **kw)


def test_no_probes_first_kill_starts_and_target_finishes():
    m = _machine()
    m.update(Signals(), 0.0)
    assert m.run.state == IDLE
    m.update(Signals(new_kills=1), 1.0)
    assert m.run.state == RUNNING and m.run.kills == 1
    for t in (2.0, 3.0, 4.0, 5.0):
        m.update(Signals(new_kills=1), t)
    assert m.run.state == FINISHED
    assert m.run.elapsed(100.0) == 4.0


def test_no_probes_idle_timeout_aborts():
    m = _machine(idle_timeout=10)
    m.update(Signals(new_kills=1), 0.0)
    m.update(Signals(), 9.0)
    assert m.run.state == RUNNING
    m.update(Signals(), 10.5)
    assert m.run.state == ABORTED


def test_hud_probe_start_end_and_rearm():
    m = _machine(lost_timeout=5, end_missing_tolerance=0)
    m.update(Signals(in_game=False), 0.0)
    m.update(Signals(in_game=True), 1.0)
    assert m.run.state == IDLE          # not confirmed yet
    m.update(Signals(in_game=True), 1.6)
    assert m.run.state == RUNNING
    assert m.run.started_at == 1.0      # start time is when the HUD appeared
    m.update(Signals(in_game=True, new_kills=2), 3.0)
    m.update(Signals(in_game=True, end=True), 4.0)
    m.update(Signals(in_game=True, end=True), 4.6)
    assert m.run.state == FINISHED and m.run.kills == 2
    # HUD still visible after the match: must not restart.
    m.update(Signals(in_game=True), 6.0)
    assert m.run.state == FINISHED
    # HUD gone, then back: a new match.
    m.update(Signals(in_game=False), 7.0)
    m.update(Signals(in_game=True), 8.0)
    m.update(Signals(in_game=True), 8.6)
    assert m.run.state == RUNNING and m.run.kills == 0


def test_hud_lost_aborts():
    m = _machine(lost_timeout=5)
    m.update(Signals(in_game=True), 0.0)
    m.update(Signals(in_game=True), 1.0)
    assert m.run.state == RUNNING
    m.update(Signals(in_game=False), 3.0)
    assert m.run.state == RUNNING       # short menu: keep going
    m.update(Signals(in_game=False), 6.5)
    assert m.run.state == ABORTED


def test_score_corrects_kills():
    m = _machine()
    m.update(Signals(start=True), 0.0)
    m.update(Signals(new_kills=1, score=3), 1.0)
    assert m.run.kills == 3


def test_end_screen_time_is_when_it_appears():
    """The game's match time ends when the post-game screen appears."""
    m = GameStateMachine(run=Run(target_kills=10, auto_finish=False),
                         confirm_seconds=0.5, end_missing_tolerance=3)
    m.update(Signals(start=True), 0.0)
    for t in range(1, 9):  # 8 kills read, 2 missed by the killfeed reader
        m.update(Signals(new_kills=1), float(t))
    m.update(Signals(end=True), 14.0)   # post-game screen appears
    m.update(Signals(end=True), 14.6)
    assert m.run.state == FINISHED
    assert m.run.kills == 10
    assert m.run.elapsed(99.0) == 14.0


def test_target_kill_keeps_clock_running_until_end_screen():
    m = GameStateMachine(run=Run(target_kills=3, auto_finish=False), confirm_seconds=0.5)
    m.update(Signals(start=True), 0.0)
    for t in (1.0, 2.0, 3.0):
        m.update(Signals(new_kills=1), t)
    assert m.run.state == RUNNING and m.run.kills == 3
    m.update(Signals(new_kills=1), 3.5)   # extra feed lines are ignored
    assert m.run.kills == 3
    assert m.run.elapsed(5.0) == 5.0
    m.update(Signals(end=True), 6.0)
    m.update(Signals(end=True), 6.5)
    assert m.run.state == FINISHED and m.run.elapsed(99.0) == 6.0


def test_end_screen_missed_falls_back_to_target_kill():
    m = GameStateMachine(run=Run(target_kills=3, auto_finish=False), confirm_seconds=0.5,
                         end_fallback_seconds=15)
    m.update(Signals(start=True), 0.0)
    for t in (1.0, 2.0, 3.0):
        m.update(Signals(new_kills=1), t)
    m.update(Signals(), 18.5)
    assert m.run.state == FINISHED and m.run.elapsed(99.0) == 3.0


def test_end_screen_after_quitting_keeps_real_count():
    m = GameStateMachine(run=Run(target_kills=10), confirm_seconds=0.5, end_missing_tolerance=3)
    m.update(Signals(start=True), 0.0)
    for t in range(1, 4):
        m.update(Signals(new_kills=1), float(t))
    m.update(Signals(end=True), 10.0)
    m.update(Signals(end=True), 10.6)
    assert m.run.state == FINISHED and m.run.kills == 3


def test_loading_screen_starts_run_when_it_disappears():
    m = _machine(start_delay=0.0)
    m.update(Signals(loading=False), 0.0)
    m.update(Signals(loading=True), 1.0)
    m.update(Signals(loading=True), 5.0)
    assert m.run.state == IDLE
    m.update(Signals(loading=False), 6.0)   # gone, not yet confirmed
    m.update(Signals(loading=True), 6.2)    # OCR flicker: still loading
    m.update(Signals(loading=False), 7.0)
    m.update(Signals(loading=False), 7.6)
    assert m.run.state == RUNNING
    assert m.run.started_at == 7.0
    # Kills during the run are counted.
    m.update(Signals(loading=False, new_kills=1), 8.0)
    assert m.run.kills == 1


def test_loading_screen_aborts_unfinished_run_and_starts_next():
    m = _machine()
    m.update(Signals(loading=True), 0.0)
    m.update(Signals(loading=True), 1.0)
    m.update(Signals(loading=False), 2.0)
    m.update(Signals(loading=False), 3.0)
    assert m.run.state == RUNNING
    m.update(Signals(loading=False, new_kills=1), 4.0)
    # Player quits and queues again: the next (long) loading screen appears.
    m.update(Signals(loading=True), 20.0)
    m.update(Signals(loading=True), 31.0)
    assert m.run.state == IDLE
    m.update(Signals(loading=False), 40.0)
    m.update(Signals(loading=False), 41.0)
    assert m.run.state == RUNNING and m.run.kills == 0 and m.run.started_at == 40.0


def test_short_text_screen_during_run_is_ignored():
    """Death / respawn screen read as a 'loading screen' must not restart the run."""
    m = _machine()
    m.update(Signals(loading=True), 0.0)
    m.update(Signals(loading=True), 1.0)
    m.update(Signals(loading=False), 2.0)
    m.update(Signals(loading=False), 3.0)
    assert m.run.state == RUNNING and m.run.started_at == 2.0
    m.update(Signals(loading=False, new_kills=1), 4.0)
    for t in (10.0, 11.0, 12.0, 14.0):          # 4 s death screen
        m.update(Signals(loading=True), t)
    m.update(Signals(loading=False), 15.0)
    m.update(Signals(loading=False), 16.0)
    assert m.run.state == RUNNING
    assert m.run.started_at == 2.0 and m.run.kills == 1


def test_long_loading_screen_during_run_aborts():
    m = _machine(loading_abort_seconds=10)
    m.update(Signals(start=True), 0.0)
    m.update(Signals(loading=True), 5.0)
    m.update(Signals(loading=True), 14.0)
    assert m.run.state == RUNNING
    m.update(Signals(loading=True), 15.5)
    assert m.run.state == IDLE                 # aborted, waiting for the next match
    m.update(Signals(loading=False), 20.0)
    m.update(Signals(loading=False), 21.0)
    assert m.run.state == RUNNING and m.run.started_at == 20.0


def test_hud_score_takes_over_from_killfeed():
    m = _machine()
    m.update(Signals(start=True), 0.0)
    m.update(Signals(new_kills=1), 1.0)
    m.update(Signals(new_kills=1, score=1), 2.0)   # killfeed double count corrected
    assert m.run.kills == 1 and m.run.score_locked
    m.update(Signals(new_kills=3), 3.0)            # killfeed ignored from now on
    assert m.run.kills == 1
    m.update(Signals(score=2), 4.0)
    assert m.run.kills == 2
