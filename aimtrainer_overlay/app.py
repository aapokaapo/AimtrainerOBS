"""Ties everything together: screen watcher thread + web server for OBS."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import aiohttp
from aiohttp import web

from .capture import ObsError, make_grabber
from .killfeed import KillClassifier, KillfeedTracker
from .run import GameStateMachine, Reference, Run, Signals

logger = logging.getLogger(__name__)

OVERLAY_DIR = Path(__file__).resolve().parent.parent / "overlay"


class StableValue:
    """Accepts a reading only after it has been the same N times in a row."""

    def __init__(self, needed: int = 3) -> None:
        self.needed = needed
        self._candidate: Optional[int] = None
        self._count = 0

    def feed(self, value: Optional[int]) -> Optional[int]:
        if value is None:
            return None
        if value == self._candidate:
            self._count += 1
        else:
            self._candidate, self._count = value, 1
        return value if self._count >= self.needed else None


class ScoreFilter:
    """Accepts HUD score readings that make sense for one run.

    A reading must repeat a few frames in a row, may not go down and may
    not jump by more than ``max_jump`` (a misread "34" as "3" or "341" is
    rejected).
    """

    def __init__(self, needed: int = 3, max_jump: int = 10) -> None:
        self.stable = StableValue(needed)
        self.max_jump = max_jump
        self.last: Optional[int] = None

    def reset(self) -> None:
        self.stable = StableValue(self.stable.needed)
        self.last = None

    def feed(self, value: Optional[int], target: int) -> Optional[int]:
        value = self.stable.feed(value)
        if value is None or not 0 <= value <= target:
            return None
        if self.last is not None and not self.last <= value <= self.last + self.max_jump:
            return None
        if self.last is None and value > self.max_jump:
            return None  # a run starts from zero
        self.last = value
        return value


class Overlay:
    """Shared state between the screen watcher and the web server."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.lock = threading.Lock()
        det = cfg["detection"]
        self.run = Run(
            target_kills=int(cfg["target_kills"]),
            recent_window=float(cfg["recent_kpm_window_seconds"]),
            # With a post-game screen probe the clock runs until that screen,
            # as the game's own match time does.
            auto_finish=not det.get("end"),
        )
        self.machine = GameStateMachine(
            run=self.run,
            confirm_seconds=float(det["confirm_seconds"]),
            lost_timeout=float(det["lost_timeout_seconds"]),
            idle_timeout=float(det["idle_timeout_seconds"]),
            result_hold=float(det["result_hold_seconds"]),
            end_missing_tolerance=int(det.get("end_missing_kills_tolerance", 3)),
            start_delay=float(det.get("start_delay_seconds", 0.0)),
            loading_abort_seconds=float(det.get("loading_abort_seconds", 10)),
            end_fallback_seconds=float(det.get("end_fallback_seconds", 15)),
        )
        self.pb: Optional[Reference] = None
        self.record: Optional[Reference] = None
        self.api_error: Optional[str] = None
        self.watcher_error: Optional[str] = None
        self.last_lines: list[str] = []

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            data = self.run.snapshot(time.monotonic(), self.pb, self.record)
            data["gamertag"] = self.cfg.get("gamertag") or None
            data["events"] = list(self.machine.events[-5:])
            data["killfeed"] = list(self.last_lines)
        data["api_error"] = self.api_error
        data["watcher_error"] = self.watcher_error
        return data


# ---------------------------------------------------------------------------
# Screen watcher (runs in its own thread: capture and OCR are blocking)
# ---------------------------------------------------------------------------

class ScreenWatcher(threading.Thread):
    def __init__(self, overlay: Overlay, debug: bool = False) -> None:
        super().__init__(name="screen-watcher", daemon=True)
        self.overlay = overlay
        self.debug = debug
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:  # noqa: C901 - straightforward loop
        import pytesseract

        from . import vision

        cfg = self.overlay.cfg
        base_dir = Path(cfg.get("_path", "config.json")).resolve().parent
        cap = cfg["capture"]
        if cap.get("tesseract_cmd"):
            pytesseract.pytesseract.tesseract_cmd = cap["tesseract_cmd"]
        problem = vision.tesseract_problem()
        if problem:
            logger.error("Screen reading not started: %s", problem.splitlines()[0])
            self.overlay.watcher_error = problem.splitlines()[0] + " See the terminal for install help."
            return

        kf = cfg["killfeed"]
        tracker = KillfeedTracker(
            KillClassifier(cfg.get("gamertag", ""), float(kf["name_similarity"])),
            newest_at=kf["newest_at"],
            grace_seconds=float(kf["grace_seconds"]),
        )
        det = cfg["detection"]
        try:
            in_game = vision.Probe.from_config(det.get("in_game"), base_dir)
            start = vision.Probe.from_config(det.get("start"), base_dir)
            loading = vision.Probe.from_config(det.get("loading"), base_dir)
            end = vision.Probe.from_config(det.get("end"), base_dir)
            grabber = make_grabber(cap)
        except Exception as exc:  # show the problem on the control page
            logger.exception("Screen watcher could not start")
            self.overlay.watcher_error = str(exc)
            return

        score_cfg = cfg.get("score")
        score_filter = ScoreFilter()
        run_started_at = None
        frame_time = 1.0 / max(1.0, float(cap["fps"]))
        slow_every = 3  # probes that need not run on every frame
        frame_no = 0
        last_error: Optional[str] = None
        black_frames = 0

        while not self._stop_event.is_set():
            t0 = time.monotonic()
            try:
                frame = grabber.grab()
                now = time.monotonic()
                # A capture that only returns black frames usually means the
                # desktop does not allow it (e.g. a Wayland session).
                black_frames = black_frames + 1 if int(frame.max()) < 8 else 0
                if black_frames == 30:
                    msg = ("Capture returns only black frames. On Wayland use "
                           "capture.backend = \"obs\" (frames from OBS); with OBS check that "
                           "capture.obs.source is the source that shows the game.")
                    logger.error(msg)
                    self.overlay.watcher_error = msg
                lines = vision.killfeed_lines(frame, kf)
                with self.overlay.lock:
                    running = self.overlay.run.state == "running"
                    if self.overlay.run.started_at != run_started_at:
                        run_started_at = self.overlay.run.started_at
                        score_filter.reset()
                # The tracker only reports entries it has not seen before, so
                # kills still on screen from an earlier match are not recounted.
                new_kills = tracker.update(lines, now)

                signals = Signals(new_kills=len(new_kills))
                if in_game is not None:
                    signals.in_game = in_game.check(frame)
                if start is not None:
                    signals.start = start.check(frame)
                if loading is not None and (not running or frame_no % slow_every == 0):
                    signals.loading = loading.check(frame)
                if end is not None and (running or frame_no % slow_every == 0):
                    signals.end = end.check(frame)
                if score_cfg and running:
                    value = vision.ocr_number(
                        vision.crop(frame, score_cfg["region"]),
                        int(score_cfg.get("text_threshold", 170)),
                    )
                    signals.score = score_filter.feed(value, self.overlay.run.target_kills)

                with self.overlay.lock:
                    self.overlay.machine.update(signals, now)
                    self.overlay.last_lines = [l.text for l in lines]
                if black_frames < 30:
                    self.overlay.watcher_error = None
                last_error = None
                if self.debug and (lines or new_kills):
                    logger.debug("killfeed=%s new_kills=%s", [l.text for l in lines], new_kills)
            except Exception as exc:
                # Log each distinct error once, not every frame.
                if str(exc) != last_error:
                    if isinstance(exc, ObsError):
                        logger.error("%s (retrying every second)", exc)
                    else:
                        logger.exception("Frame processing failed (repeats are not logged)")
                    last_error = str(exc)
                self.overlay.watcher_error = str(exc)
                time.sleep(1.0)
            frame_no += 1
            self._stop_event.wait(max(0.0, frame_time - (time.monotonic() - t0)))


# ---------------------------------------------------------------------------
# Leaderboard API (personal best and current #1)
# ---------------------------------------------------------------------------

def _reference_from_api(body: dict[str, Any]) -> Optional[Reference]:
    best = body.get("best") or {}
    seconds = best.get("duration_seconds")
    if not seconds:
        return None
    return Reference(
        gamertag=body.get("gamertag", ""),
        seconds=float(seconds),
        kills=int(best.get("kills") or body.get("target_kills") or 100),
    )


async def fetch_references(overlay: Overlay) -> None:
    cfg = overlay.cfg
    base = cfg["api_base_url"].rstrip("/")
    timeout = aiohttp.ClientTimeout(total=15)
    errors = []
    async with aiohttp.ClientSession(timeout=timeout) as http:
        targets = [("record", f"{base}/api/records/best")]
        if cfg.get("gamertag"):
            targets.append(("pb", f"{base}/api/players/{quote(cfg['gamertag'])}/best"))
        for attr, url in targets:
            try:
                async with http.get(url) as resp:
                    if resp.status == 404:
                        ref = None
                    else:
                        resp.raise_for_status()
                        ref = _reference_from_api(await resp.json())
                setattr(overlay, attr, ref)
            except Exception as exc:
                errors.append(f"{attr}: {exc}")
                logger.warning("Could not fetch %s from %s: %s", attr, url, exc)
    overlay.api_error = "; ".join(errors) or None


async def reference_loop(overlay: Overlay) -> None:
    while True:
        await fetch_references(overlay)
        await asyncio.sleep(float(overlay.cfg["pb_refresh_seconds"]))


# ---------------------------------------------------------------------------
# Web server
# ---------------------------------------------------------------------------

def build_app(overlay: Overlay) -> web.Application:
    app = web.Application()
    sockets: set[web.WebSocketResponse] = set()

    async def index(_: web.Request) -> web.FileResponse:
        return web.FileResponse(OVERLAY_DIR / "index.html")

    async def control_page(_: web.Request) -> web.FileResponse:
        return web.FileResponse(OVERLAY_DIR / "control.html")

    async def state(_: web.Request) -> web.Response:
        return web.json_response(overlay.snapshot())

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        sockets.add(ws)
        try:
            await ws.send_str(json.dumps(overlay.snapshot()))
            async for _ in ws:
                pass
        finally:
            sockets.discard(ws)
        return ws

    async def control(request: web.Request) -> web.Response:
        action = request.match_info["action"]
        now = time.monotonic()
        with overlay.lock:
            m = overlay.machine
            if action == "start":
                m.manual_start(now)
            elif action == "stop":
                m.manual_stop(now)
            elif action == "reset":
                m.manual_reset()
            elif action == "kill":
                overlay.run.set_kills(overlay.run.kills + 1, now)
            elif action == "unkill":
                overlay.run.set_kills(overlay.run.kills - 1, now)
            elif action != "refresh":
                raise web.HTTPNotFound(text=f"Unknown action {action}")
        if action == "refresh":
            await fetch_references(overlay)
        return web.json_response(overlay.snapshot())

    async def broadcaster(app: web.Application):
        async def loop() -> None:
            while True:
                if sockets:
                    msg = json.dumps(overlay.snapshot())
                    for ws in list(sockets):
                        try:
                            await ws.send_str(msg)
                        except Exception:
                            sockets.discard(ws)
                await asyncio.sleep(0.1)

        tasks = [asyncio.create_task(loop()), asyncio.create_task(reference_loop(overlay))]
        yield
        for t in tasks:
            t.cancel()

    app.router.add_get("/", index)
    app.router.add_get("/control", control_page)
    app.router.add_get("/state", state)
    app.router.add_get("/ws", ws_handler)
    app.router.add_post("/control/{action}", control)
    app.cleanup_ctx.append(broadcaster)
    return app


def serve(cfg: dict[str, Any], debug: bool = False, watch: bool = True) -> None:
    overlay = Overlay(cfg)
    watcher = ScreenWatcher(overlay, debug=debug) if watch else None
    if watcher:
        watcher.start()
    host, port = cfg["server"]["host"], int(cfg["server"]["port"])
    print(f"Overlay:        http://{host}:{port}/")
    print(f"Control panel:  http://{host}:{port}/control")
    try:
        web.run_app(build_app(overlay), host=host, port=port, print=None)
    finally:
        if watcher:
            watcher.stop()
