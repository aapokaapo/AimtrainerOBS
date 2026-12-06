"""Run timing, pace maths and the game state machine.

Everything here is pure logic driven by timestamps passed in by the caller,
so it can be tested without a screen.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

IDLE = "idle"
RUNNING = "running"
FINISHED = "finished"
ABORTED = "aborted"


@dataclass
class Reference:
    """A run to compare against (personal best or the current #1)."""

    gamertag: str
    seconds: float
    kills: int = 100

    @property
    def kills_per_minute(self) -> float:
        return self.kills / (self.seconds / 60.0)

    def kills_at(self, elapsed: float, target: int) -> float:
        """Kills this run had after *elapsed* seconds, assuming an even pace."""
        return min(float(target), self.kills_per_minute * elapsed / 60.0)

    def to_dict(self, elapsed: float, target: int) -> dict[str, Any]:
        return {
            "gamertag": self.gamertag,
            "seconds": round(self.seconds, 3),
            "kills_per_minute": round(self.kills_per_minute, 2),
            "kills_now": round(self.kills_at(elapsed, target), 2),
            "progress": round(self.kills_at(elapsed, target) / target, 4),
        }


@dataclass
class Run:
    target_kills: int = 100
    recent_window: float = 30.0
    state: str = IDLE
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    kill_times: list[float] = field(default_factory=list)
    kill_offset: int = 0  # manual / score-based corrections
    # Once the HUD score has been read the kills come from it alone: it is
    # exact, the killfeed reading is not.
    score_locked: bool = False
    # True: the run ends on the target kill. False: the clock keeps running
    # until the post-game screen is seen, like the game's own match timer.
    auto_finish: bool = True

    # -- control -----------------------------------------------------------

    def start(self, now: float) -> None:
        self.state = RUNNING
        self.started_at = now
        self.ended_at = None
        self.kill_times = []
        self.kill_offset = 0
        self.score_locked = False

    def finish(self, at: float, missing_tolerance: int = 0) -> None:
        """End the run at time *at*.

        If the count is at most ``missing_tolerance`` short of the target,
        the missing kills were just not read from the killfeed.
        """
        if self.state != RUNNING:
            return
        self.state = FINISHED
        if 0 < self.target_kills - self.kills <= missing_tolerance:
            self.kill_offset += self.target_kills - self.kills
        self.ended_at = at

    @property
    def target_reached_at(self) -> Optional[float]:
        """Time of the target kill, if it has been reached."""
        if self.kills < self.target_kills or not self.kill_times:
            return None
        return self.kill_times[-1]

    def abort(self, now: float) -> None:
        if self.state == RUNNING:
            self.state = ABORTED
            self.ended_at = now

    def reset(self) -> None:
        self.state = IDLE
        self.started_at = None
        self.ended_at = None
        self.kill_times = []
        self.kill_offset = 0
        self.score_locked = False

    def add_kill(self, now: float) -> None:
        if self.state == RUNNING and self.kills < self.target_kills:
            self.kill_times.append(now)
            if self.auto_finish and self.kills >= self.target_kills:
                self.finish(now)

    def set_kills(self, kills: int, now: float) -> None:
        """Correct the kill count (e.g. from the HUD score)."""
        if self.state != RUNNING:
            return
        kills = min(kills, self.target_kills)
        diff = kills - self.kills
        if diff > 0:
            self.kill_times.extend([now] * diff)
        elif diff < 0:
            self.kill_offset += diff
        if self.auto_finish and self.kills >= self.target_kills:
            self.finish(now)

    # -- numbers -------------------------------------------------------------

    @property
    def kills(self) -> int:
        return max(0, len(self.kill_times) + self.kill_offset)

    def elapsed(self, now: float) -> float:
        if self.started_at is None:
            return 0.0
        end = self.ended_at if self.ended_at is not None else now
        return max(0.0, end - self.started_at)

    def kills_per_minute(self, now: float) -> Optional[float]:
        t = self.elapsed(now)
        if t <= 0 or self.kills == 0:
            return None
        return self.kills / (t / 60.0)

    def recent_kills_per_minute(self, now: float) -> Optional[float]:
        if self.started_at is None:
            return None
        end = self.ended_at if self.ended_at is not None else now
        window_start = max(self.started_at, end - self.recent_window)
        span = end - window_start
        if span <= 1.0:
            return None
        n = sum(1 for t in self.kill_times if window_start <= t <= end)
        return n / (span / 60.0)

    def projected_seconds(self, now: float) -> Optional[float]:
        """Expected time to the target at the current average kills/min."""
        if self.state == FINISHED and self.kills >= self.target_kills:
            return self.elapsed(now)
        if self.target_reached_at is not None and self.started_at is not None:
            # Target reached, waiting for the post-game screen.
            return self.elapsed(now)
        kpm = self.kills_per_minute(now)
        if not kpm:
            return None
        return self.target_kills / kpm * 60.0

    def snapshot(
        self,
        now: float,
        pb: Optional[Reference] = None,
        record: Optional[Reference] = None,
    ) -> dict[str, Any]:
        t = self.elapsed(now)
        target = self.target_kills
        projected = self.projected_seconds(now)
        kpm = self.kills_per_minute(now)
        recent = self.recent_kills_per_minute(now)

        def _round(v: Optional[float], nd: int = 2) -> Optional[float]:
            return None if v is None else round(v, nd)

        data: dict[str, Any] = {
            "state": self.state,
            "target_kills": target,
            "elapsed": round(t, 3),
            "kills": self.kills,
            "progress": round(min(1.0, self.kills / target), 4),
            "kills_per_minute": _round(kpm),
            "recent_kills_per_minute": _round(recent),
            "projected_seconds": _round(projected, 3),
            "pb": pb.to_dict(t, target) if pb else None,
            "record": record.to_dict(t, target) if record else None,
        }
        for key, ref in (("pb", pb), ("record", record)):
            if ref and data[key] is not None:
                data[key]["delta_seconds"] = (
                    round(projected - ref.seconds, 3) if projected is not None else None
                )
                data[key]["kills_ahead"] = round(self.kills - ref.kills_at(t, target), 2)
        return data


@dataclass
class Signals:
    """What the screen showed in one frame."""

    in_game: Optional[bool] = None  # None = no in-game probe configured
    loading: Optional[bool] = None  # None = no loading-screen probe configured
    start: bool = False
    end: bool = False
    new_kills: int = 0
    score: Optional[int] = None


@dataclass
class GameStateMachine:
    """Decides when a run starts and ends from per-frame :class:`Signals`."""

    run: Run
    confirm_seconds: float = 0.5
    lost_timeout: float = 20.0
    idle_timeout: float = 90.0
    # With the space screen probe the run ends on that screen; the idle
    # abort is only a last resort then (e.g. the game was closed).
    idle_timeout_with_space: float = 600.0
    # The HUD score counts the kills while it is being read; when no reading
    # has been accepted for this long, killfeed kills count again.
    score_stale_seconds: float = 15.0
    _score_at: Optional[float] = None
    result_hold: float = 30.0
    end_missing_tolerance: int = 3
    start_delay: float = 0.0
    # The space screen after a match appears this long after the game's own
    # match timer stops, so the run ends this much before it.
    end_offset: float = 5.4
    end_confirm_seconds: float = 2.0
    # Same for the post-game "OPERATION / CHALLENGES" screen (a fallback for
    # when the space screen was missed).
    end_screen_offset: float = 11.5
    # Finish this long after the target kill if no end screen is seen.
    end_fallback_seconds: float = 30.0
    # A match that starts right after the post-game space screen (restart)
    # is recognised by a kill within this many seconds.
    restart_window: float = 90.0
    _loading_since: Optional[float] = None
    _loading_last: Optional[float] = None
    _loading_gone_at: Optional[float] = None
    _loading_seen: bool = False
    _post_game_loading: bool = False
    _pending_start: Optional[float] = None
    _fallback_finish: bool = False
    _in_game_since: Optional[float] = None
    _in_game_last: Optional[float] = None
    _end_since: Optional[float] = None
    _armed: bool = True  # False until the previous match's HUD is gone
    _ended_at: Optional[float] = None
    events: list[str] = field(default_factory=list)

    def _log(self, msg: str) -> None:
        self.events.append(msg)
        del self.events[:-50]

    def _track_loading(self, loading: Optional[bool], now: float) -> Optional[float]:
        """Follow the space loading screen; return when it went away, if it just did.

        A frame or two of a missed reading does not end the screen: it has
        to be gone for ``confirm_seconds``.
        """
        if loading:
            if self._loading_since is None:
                self._loading_since = now
            self._loading_last = now
            self._loading_gone_at = None
            if not self._loading_seen and now - self._loading_since >= self.confirm_seconds:
                self._loading_seen = True
                self._log("space screen")
                return None
        elif loading is False and self._loading_last is not None:
            if self._loading_gone_at is None:
                self._loading_gone_at = now
            if now - self._loading_gone_at >= self.confirm_seconds:
                gone_at = self._loading_gone_at
                self._loading_gone_at = None
                was_seen = self._loading_seen
                self._loading_since = self._loading_last = None
                self._loading_seen = False
                if was_seen:
                    return gone_at
        return None

    def _finish(self, at: float, why: str, now: float) -> None:
        run = self.run
        self._fallback_finish = False
        at = max(at, run.started_at or at)
        if run.kills < run.target_kills - self.end_missing_tolerance:
            run.abort(at)  # left / ended the match early: not a result
            self._log(f"abort ({why}, {run.kills}/{run.target_kills} kills)")
        else:
            run.finish(at, missing_tolerance=self.end_missing_tolerance)
            self._log(f"end ({why})")
        self._ended_at = now

    def update(self, s: Signals, now: float) -> None:  # noqa: C901
        run = self.run

        # Track how long the in-game probe has been visible.
        if s.in_game:
            if self._in_game_since is None:
                self._in_game_since = now
            self._in_game_last = now
        elif s.in_game is False:
            self._in_game_since = None
            if run.state != RUNNING:
                self._armed = True
        in_game_confirmed = (
            self._in_game_since is not None and now - self._in_game_since >= self.confirm_seconds
        )

        if s.end:
            if self._end_since is None:
                self._end_since = now
        else:
            self._end_since = None
        end_confirmed = self._end_since is not None and now - self._end_since >= self.confirm_seconds

        # The space loading screen is shown before and after every match.
        was_seen = self._loading_seen
        loading_ended_at = self._track_loading(s.loading, now)
        loading_appeared = self._loading_seen and not was_seen

        # During a run the screen has to stay longer before it ends the run
        # (the clock still stops where the screen first appeared).
        end_by_loading = (run.state == RUNNING and self._loading_seen
                          and self._loading_last is not None
                          and self._loading_last - self._loading_since >= self.end_confirm_seconds)
        if end_by_loading:
            self._finish(self._loading_since - self.end_offset, "space screen", now)
            self._post_game_loading = True
            self._pending_start = None
        elif loading_appeared and run.state == RUNNING:
            self._log("space screen? (waiting to confirm)")
        elif loading_appeared:
            if (run.state in (FINISHED, ABORTED) and self._ended_at is not None
                  and now - self._ended_at <= self.restart_window
                  and not self._post_game_loading):
                # This match's own space screen, after the run already ended
                # (target-kill fallback or post-game text): it marks the end.
                if self._fallback_finish:
                    run.ended_at = max(run.started_at or 0.0, self._loading_since - self.end_offset)
                    self._log("end time corrected (space screen)")
                self._fallback_finish = False
                self._post_game_loading = True
            elif run.state in (FINISHED, ABORTED) and not self._post_game_loading:
                run.reset()  # a new match is loading
                self._armed = True
            self._pending_start = None

        if loading_ended_at is not None:
            if run.state == RUNNING:
                self._log("ignored short space-like screen during run")
            elif self._post_game_loading:
                # The post-game screens follow; keep showing the result. A
                # restarted match is recognised by its first kill.
                self._post_game_loading = False
                self._pending_start = loading_ended_at + self.start_delay
            elif run.state in (IDLE, FINISHED, ABORTED):
                run.reset()
                run.start(loading_ended_at + self.start_delay)
                self._log("start (space screen gone)")
        if self._pending_start is not None and now - self._pending_start > self.restart_window:
            self._pending_start = None

        if run.state in (FINISHED, ABORTED):
            hold_over = self._ended_at is not None and now - self._ended_at >= self.result_hold
            if self._pending_start is not None and (s.new_kills > 0 or s.start):
                run.reset()
                run.start(self._pending_start)
                self._pending_start = None
                self._log("start (restarted match: kill after the space screen)")
            # A new match may start once the old one is clearly over.
            elif s.start or (self._armed and in_game_confirmed and not end_confirmed):
                run.reset()
            elif hold_over and s.in_game is None and s.loading is None:
                run.reset()
                self._armed = True

        if run.state == IDLE:
            if s.start:
                run.start(now)
                self._log("start (start banner)")
            elif s.in_game is not None:
                if self._armed and in_game_confirmed and not end_confirmed:
                    run.start(self._in_game_since if self._in_game_since is not None else now)
                    self._log("start (in-game HUD)")
            elif s.new_kills > 0 and self._armed and s.loading is None:
                # No probes configured: the first kill starts the run.
                run.start(now)
                self._log("start (first kill)")

        if run.state == RUNNING:
            if s.score is not None:
                if not run.score_locked:
                    self._log("counting kills from the HUD score")
                run.score_locked = True
                self._score_at = now
                run.set_kills(s.score, now)
            else:
                if (run.score_locked and self._score_at is not None
                        and now - self._score_at >= self.score_stale_seconds):
                    run.score_locked = False
                    self._log("HUD score not read: counting kills from the killfeed")
                if not run.score_locked:
                    for _ in range(s.new_kills):
                        run.add_kill(now)

            if run.state == RUNNING:
                reached = run.target_reached_at
                if end_confirmed:
                    self._finish(self._end_since - self.end_screen_offset, "post-game screen", now)
                    self._post_game_loading = False
                elif reached is not None and now - reached >= self.end_fallback_seconds:
                    self._finish(reached, "target reached, no end screen seen", now)
                    self._fallback_finish = True
                elif s.in_game is not None and self._in_game_last is not None and (
                    now - self._in_game_last >= self.lost_timeout
                ):
                    run.abort(self._in_game_last)
                    self._log("abort (HUD lost)")
                elif s.in_game is None:
                    last = run.kill_times[-1] if run.kill_times else run.started_at
                    timeout = (self.idle_timeout if s.loading is None
                               else self.idle_timeout_with_space)
                    if last is not None and now - last >= timeout:
                        run.abort(last)
                        self._log("abort (no kills)")
            else:
                self._log("end (target reached)")

            if run.state in (FINISHED, ABORTED):
                self._ended_at = now
                self._armed = s.in_game is None  # wait for the HUD to go away

    def manual_start(self, now: float) -> None:
        self.run.start(now)
        self._log("start (manual)")

    def manual_stop(self, now: float) -> None:
        self.run.finish(now)
        self._ended_at = now
        self._armed = False
        self._log("end (manual)")

    def manual_reset(self) -> None:
        self.run.reset()
        self._armed = True
        self._log("reset (manual)")
