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
    rejected). A value that breaks those rules but is read the same way for
    ``trust_after`` frames in a row is accepted anyway: then the earlier
    reading was the misread, and the filter must not get stuck on it.
    """

    def __init__(self, needed: int = 3, max_jump: int = 10, trust_after: int = 8) -> None:
        self.needed = needed
        self.max_jump = max_jump
        self.trust_after = trust_after
        self.reset()

    def reset(self) -> None:
        self.stable = StableValue(self.needed)
        self.last: Optional[int] = None
        self._run_value: Optional[int] = None
        self._run_count = 0

    def feed(self, value: Optional[int], target: int) -> Optional[int]:
        if value is not None and value == self._run_value:
            self._run_count += 1
        elif value is not None:
            self._run_value, self._run_count = value, 1
        raw = value
        value = self.stable.feed(value)
        # The usual case, one more kill, needs one reading less: the final
        # kill may be on screen only for a moment before the match ends.
        if (value is None and raw is not None and self.last is not None
                and raw == self.last + 1 and self.needed > 2 and self._run_count >= 2):
            value = raw
        if value is None or not 0 <= value <= target:
            return None
        plausible = (value <= self.max_jump if self.last is None
                     else self.last <= value <= self.last + self.max_jump)
        if not plausible and self._run_count < self.trust_after:
            return None
        self.last = value
        return value


class Overlay:
    """Shared state between the screen watcher and the web server."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.lock = threading.Lock()
        self.run = Run()
        self._configure()
        self.pb: Optional[Reference] = None
        self.record: Optional[Reference] = None
        self.api_error: Optional[str] = None
        self.watcher_error: Optional[str] = None
        self.last_lines: list[str] = []
        self.last_score_raw: Optional[int] = None
        self.fps: Optional[float] = None  # frames actually processed per second
        self.ocr_name: Optional[str] = None
        self.last_frame = None  # latest captured frame (BGR), for the control panel

    def _configure(self) -> None:
        """Apply the config to the run and the state machine (keeps the run)."""
        cfg, det = self.cfg, self.cfg["detection"]
        self.run.target_kills = int(cfg["target_kills"])
        self.run.recent_window = float(cfg["recent_kpm_window_seconds"])
        # With an end screen probe the clock runs until that screen, as the
        # game's own match time does.
        self.run.auto_finish = not (det.get("end") or det.get("loading"))
        old = getattr(self, "machine", None)
        self.machine = GameStateMachine(
            run=self.run,
            confirm_seconds=float(det["confirm_seconds"]),
            lost_timeout=float(det["lost_timeout_seconds"]),
            idle_timeout=float(det["idle_timeout_seconds"]),
            result_hold=float(det["result_hold_seconds"]),
            end_missing_tolerance=int(det.get("end_missing_kills_tolerance", 3)),
            start_delay=float(det.get("start_delay_seconds", 0.0)),
            end_offset=float(det.get("end_offset_seconds", 5.4)),
            end_confirm_seconds=float(det.get("end_confirm_seconds", 2.0)),
            end_screen_offset=float(det.get("end_screen_offset_seconds", 11.5)),
            end_fallback_seconds=float(det.get("end_fallback_seconds", 30)),
        )
        if old is not None:
            self.machine.events = old.events

    def apply_config(self, cfg: dict[str, Any]) -> None:
        with self.lock:
            self.cfg = cfg
            self._configure()
            self.machine._log("settings changed")

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            data = self.run.snapshot(time.monotonic(), self.pb, self.record)
            data["gamertag"] = self.cfg.get("gamertag") or None
            rival = (self.cfg.get("compare_gamertag") or "").strip()
            data["compare_gamertag"] = rival or None
            data["record_label"] = rival or "WR"
            data["events"] = list(self.machine.events[-15:])
            data["score_raw"] = self.last_score_raw
            data["score_locked"] = self.run.score_locked
            data["fps"] = None if self.fps is None else round(self.fps, 1)
            data["ocr"] = self.ocr_name
            data["killfeed"] = list(self.last_lines)
        data["api_error"] = self.api_error
        data["watcher_error"] = self.watcher_error
        return data


# ---------------------------------------------------------------------------
# Screen watcher (runs in its own thread: capture and OCR are blocking)
# ---------------------------------------------------------------------------

class FrameProcessor:
    """Reads one frame and feeds what it shows to the overlay's state machine.

    Used by the live :class:`ScreenWatcher` and by ``replay`` (a recorded video).
    """

    def __init__(self, overlay: Overlay, base_dir: Path) -> None:
        from . import vision

        self.vision = vision
        self.overlay = overlay
        cfg = overlay.cfg
        self.kf = kf = cfg["killfeed"]
        self.tracker = KillfeedTracker(
            KillClassifier(cfg.get("gamertag", ""), float(kf["name_similarity"])),
            newest_at=kf["newest_at"],
            grace_seconds=float(kf["grace_seconds"]),
        )
        det = cfg["detection"]
        self.in_game = vision.Probe.from_config(det.get("in_game"), base_dir)
        self.start = vision.Probe.from_config(det.get("start"), base_dir)
        self.loading = vision.Probe.from_config(det.get("loading"), base_dir)
        self.end = vision.Probe.from_config(det.get("end"), base_dir)
        self.score_cfg = cfg.get("score")
        self.score_filter = ScoreFilter()
        self._run_started_at: Optional[float] = None
        self.frame_no = 0

    def process(self, frame, now: float) -> tuple[list, list[str]]:
        """Returns the killfeed lines read and the new kill entries."""
        vision, overlay = self.vision, self.overlay
        lines = vision.killfeed_lines(frame, self.kf)
        with overlay.lock:
            running = overlay.run.state == "running"
            if overlay.run.started_at != self._run_started_at:
                self._run_started_at = overlay.run.started_at
                self.score_filter.reset()
        # The tracker only reports entries it has not seen before, so kills
        # still on screen from an earlier match are not recounted.
        new_kills = self.tracker.update(lines, now)

        signals = Signals(new_kills=len(new_kills))
        if self.in_game is not None:
            signals.in_game = self.in_game.check(frame)
        if self.start is not None:
            signals.start = self.start.check(frame)
        if self.loading is not None:
            # Colour check first: cheap enough for every frame.
            signals.loading = self.loading.check(frame)
        if self.end is not None and running and self.frame_no % 3 == 0:
            signals.end = self.end.check(frame)
        if self.score_cfg and running:
            value = vision.ocr_number(
                vision.crop(frame, self.score_cfg["region"]),
                int(self.score_cfg.get("text_threshold", 170)),
            )
            signals.score = self.score_filter.feed(value, overlay.run.target_kills)
            overlay.last_score_raw = value

        with overlay.lock:
            overlay.machine.update(signals, now)
            overlay.last_lines = [l.text for l in lines]
        self.frame_no += 1
        return lines, new_kills


def setup_ocr(cfg: dict[str, Any]) -> Optional[str]:
    """Choose the OCR engine from the config; returns a problem, if any."""
    from . import ocr, vision

    if cfg["capture"].get("tesseract_cmd"):
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = cfg["capture"]["tesseract_cmd"]
    base_dir = Path(cfg.get("_path", "config.json")).resolve().parent
    try:
        engine = ocr.engine_from_config(cfg, base_dir)
    except Exception as exc:
        return f"OCR engine could not start: {exc}"
    ocr.set_engine(engine)
    if isinstance(engine, ocr.TesseractEngine):
        return vision.tesseract_problem()
    return None


def describe_engine(engine) -> str:
    runtime = getattr(engine, "runtime", None)
    return engine.name + (f" ({runtime})" if runtime else "")


def _interrupted(exc: Exception) -> bool:
    """True when tesseract was killed by Ctrl+C (SIGINT) rather than failing."""
    try:
        import pytesseract
    except ImportError:
        return False
    return isinstance(exc, pytesseract.TesseractError) and exc.status in (-2, 130)


class ScreenWatcher(threading.Thread):
    def __init__(self, overlay: Overlay, debug: bool = False) -> None:
        super().__init__(name="screen-watcher", daemon=True)
        self.overlay = overlay
        self.debug = debug
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        cfg = self.overlay.cfg
        base_dir = Path(cfg.get("_path", "config.json")).resolve().parent
        cap = cfg["capture"]
        problem = setup_ocr(cfg)
        if problem:
            logger.error("Screen reading not started: %s", problem.splitlines()[0])
            self.overlay.watcher_error = problem.splitlines()[0] + " See the terminal for install help."
            return
        from .ocr import get_engine

        self.overlay.ocr_name = describe_engine(get_engine())
        try:
            processor = FrameProcessor(self.overlay, base_dir)
            grabber = make_grabber(cap)
        except Exception as exc:  # show the problem on the control page
            logger.exception("Screen watcher could not start")
            self.overlay.watcher_error = str(exc)
            return

        frame_time = 1.0 / max(1.0, float(cap["fps"]))
        last_error: Optional[str] = None
        black_frames = 0
        slow_warned = False
        frames = 0

        while not self._stop_event.is_set():
            t0 = time.monotonic()
            try:
                frame = grabber.grab()
                now = time.monotonic()
                self.overlay.last_frame = frame
                # A capture that only returns black frames usually means the
                # desktop does not allow it (e.g. a Wayland session).
                black_frames = black_frames + 1 if int(frame.max()) < 8 else 0
                if black_frames == 30:
                    msg = ("Capture returns only black frames. On Wayland use "
                           "capture.backend = \"obs\" (frames from OBS); with OBS check that "
                           "capture.obs.source is the source that shows the game.")
                    logger.error(msg)
                    self.overlay.watcher_error = msg
                lines, new_kills = processor.process(frame, now)
                took = time.monotonic() - t0
                fps = 1.0 / max(took, frame_time)
                self.overlay.fps = fps if self.overlay.fps is None else 0.8 * self.overlay.fps + 0.2 * fps
                frames += 1
                if frames > 20 and self.overlay.fps < 2.0 and not slow_warned:
                    slow_warned = True
                    logger.warning("Screen reading is slow: %.1f frames/s (OCR takes %.0f ms per "
                                   "frame). Kills may be counted late.", self.overlay.fps, took * 1000)
                if black_frames < 30:
                    self.overlay.watcher_error = None
                last_error = None
                if self.debug and (lines or new_kills):
                    logger.debug("killfeed=%s new_kills=%s", [l.text for l in lines], new_kills)
            except Exception as exc:
                if self._stop_event.is_set() or _interrupted(exc):
                    break  # Ctrl+C also stops the running tesseract process
                # Log each distinct error once, not every frame.
                if str(exc) != last_error:
                    if isinstance(exc, ObsError):
                        logger.error("%s (retrying every second)", exc)
                    else:
                        logger.exception("Frame processing failed (repeats are not logged)")
                    last_error = str(exc)
                self.overlay.watcher_error = str(exc)
                time.sleep(1.0)
            self._stop_event.wait(max(0.0, frame_time - (time.monotonic() - t0)))
        try:
            grabber.close()
        except Exception:
            pass


def replay(cfg: dict[str, Any], video: str, fps: float = 6.0, start: float = 0.0,
           verbose: bool = False) -> dict[str, Any]:
    """Run the detection on a recorded video, as if it were live.

    Prints the state machine's events with the video time and returns the
    final snapshot (``elapsed``, ``kills``, ``state``...).
    """
    import cv2

    problem = setup_ocr(cfg)
    if problem:
        raise SystemExit(problem)
    from .ocr import get_engine

    print(f"OCR: {describe_engine(get_engine())}")
    overlay = Overlay(cfg)
    base_dir = Path(cfg.get("_path", "config.json")).resolve().parent
    processor = FrameProcessor(overlay, base_dir)
    cap = cv2.VideoCapture(video)
    if not cap.isOpened():
        raise SystemExit(f"Could not open {video}")
    video_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(video_fps / fps)))
    if start:
        cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
    index = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
    seen_events = 0
    last_state = None
    last_kills = 0
    t = start
    while True:
        ok = cap.grab()
        if not ok:
            break
        if index % step == 0:
            ok, frame = cap.retrieve()
            if not ok:
                break
            t = index / video_fps
            lines, new_kills = processor.process(frame, t)
            run = overlay.run
            events = overlay.machine.events
            for ev in events[seen_events:]:
                print(f"{t:7.2f}s  {ev}")
            seen_events = len(events)
            if run.kills != last_kills or run.state != last_state:
                if run.state != "idle":
                    print(f"{t:7.2f}s    {run.state:8} kills={run.kills:3d} "
                          f"time={run.elapsed(t):6.2f}s")
                last_kills, last_state = run.kills, run.state
            if verbose and (lines or new_kills):
                print(f"{t:7.2f}s    feed={[l.text for l in lines]} new={new_kills}")
        index += 1
    cap.release()
    snap = overlay.run.snapshot(t)
    print(f"\nResult: {snap['state']}, {snap['kills']} kills, time {snap['elapsed']:.2f} s")
    return snap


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
        rival = (cfg.get("compare_gamertag") or "").strip()
        record_url = (f"{base}/api/players/{quote(rival)}/best" if rival
                      else f"{base}/api/records/best")
        targets = [("record", record_url)]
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

def build_app(overlay: Overlay, panel=None) -> web.Application:
    from . import panel as panel_mod

    app = web.Application(middlewares=[panel_mod.auth_middleware(
        lambda: (overlay.cfg.get("server") or {}).get("control_password") or "")])
    if panel is not None:
        panel_mod.add_routes(app, panel)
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
    async def close_sockets(_: web.Application) -> None:
        # Close open overlay connections first so Ctrl+C shuts down cleanly.
        for ws in list(sockets):
            await ws.close(code=aiohttp.WSCloseCode.GOING_AWAY, message=b"server shutdown")

    app.cleanup_ctx.append(broadcaster)
    app.on_shutdown.append(close_sockets)
    return app


def serve(cfg: dict[str, Any], debug: bool = False, watch: bool = True) -> None:
    from .panel import Panel

    if not debug:
        # One line per overlay / control panel request is just noise.
        logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    overlay = Overlay(cfg)
    panel = Panel(overlay, Path(cfg.get("_path", "config.json")), watch=watch, debug=debug)
    panel.start_watcher()
    host, port = cfg["server"]["host"], int(cfg["server"]["port"])
    shown = "localhost" if host in ("0.0.0.0", "::") else host
    print(f"Overlay:        http://{shown}:{port}/")
    print(f"Control panel:  http://{shown}:{port}/control")
    try:
        web.run_app(build_app(overlay, panel), host=host, port=port, print=None,
                    shutdown_timeout=2)
    except KeyboardInterrupt:
        pass
    finally:
        panel.stop_watcher()
