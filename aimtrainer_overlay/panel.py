"""Web control panel API: settings, OBS sources, live frame and region calibration.

Everything the old command-line tools did (calibrate, obs-sources, test) can
be done from the browser, so the overlay can run headless in a container.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hmac
import logging
import time
from pathlib import Path
from typing import Any, Optional

import cv2
from aiohttp import web

from .config import DEFAULT_CONFIG, update_config

logger = logging.getLogger(__name__)

MASK = "********"

# Regions the panel can draw: name -> path in the config.
REGIONS: dict[str, tuple] = {
    "killfeed": ("killfeed", "region"),
    "score": ("score", "region"),
    "loading_text": ("detection", "loading", "probes", 1, "region"),
    "end": ("detection", "end", "region"),
}


def _get(cfg: Any, path: tuple) -> Any:
    for key in path:
        try:
            cfg = cfg[key]
        except (KeyError, IndexError, TypeError):
            return None
    return cfg


def _valid_region(value: Any) -> bool:
    return (isinstance(value, list) and len(value) == 4
            and all(isinstance(v, (int, float)) for v in value)
            and 0 <= value[0] < 1 and 0 <= value[1] < 1 and value[2] > 0 and value[3] > 0
            and value[0] + value[2] <= 1.0001 and value[1] + value[3] <= 1.0001)


def public_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """The config for the browser, with passwords masked."""
    out = {k: copy.deepcopy(v) for k, v in cfg.items() if not k.startswith("_")}
    obs = out.get("capture", {}).get("obs", {})
    if obs.get("password"):
        obs["password"] = MASK
    server = out.get("server", {})
    if server.get("control_password"):
        server["control_password"] = MASK
    return out


def clean_patch(patch: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Keep masked passwords, check types of the editable fields."""
    patch = copy.deepcopy(patch)
    obs = patch.get("capture", {}).get("obs", {})
    if obs.get("password") == MASK:
        obs.pop("password")
    server = patch.get("server", {})
    if server.get("control_password") == MASK:
        server.pop("control_password")
    for key in ("host", "port"):
        server.pop(key, None)  # changing these needs a restart; set them in the file / env
    for key in ("gamertag", "compare_gamertag"):
        if key in patch:
            if not isinstance(patch[key], str):
                raise ValueError(f"{key} must be text")
            patch[key] = patch[key].strip()
    if "target_kills" in patch:
        patch["target_kills"] = int(patch["target_kills"])
        if not 1 <= patch["target_kills"] <= 1000:
            raise ValueError("target_kills must be 1-1000")
    if "port" in obs:
        obs["port"] = int(obs["port"])
    cap = patch.get("capture", {})
    if "fps" in cap:
        cap["fps"] = max(0.5, min(30.0, float(cap["fps"])))
    det = patch.get("detection", {})
    for key, value in list(det.items()):
        if key.endswith("_seconds"):
            det[key] = float(value)
    return patch


class Panel:
    """Owns the config file and restarts the screen watcher when it changes."""

    def __init__(self, overlay, config_path: Path, watch: bool = True, debug: bool = False) -> None:
        self.overlay = overlay
        self.config_path = Path(config_path)
        self.watch = watch
        self.debug = debug
        self.watcher = None
        self.snapshot = None  # the frame shown in the calibration view

    # -- watcher -----------------------------------------------------------

    def start_watcher(self) -> None:
        from .app import ScreenWatcher

        if not self.watch:
            return
        self.watcher = ScreenWatcher(self.overlay, debug=self.debug)
        self.watcher.start()

    def stop_watcher(self) -> None:
        if self.watcher is not None:
            self.watcher.stop()
            self.watcher.join(timeout=10)
            self.watcher = None

    def restart_watcher(self) -> None:
        self.stop_watcher()
        self.start_watcher()

    # -- config --------------------------------------------------------------

    def save(self, patch: dict[str, Any]) -> dict[str, Any]:
        patch = clean_patch(patch, self.overlay.cfg)
        cfg = update_config(self.config_path, patch)
        self._check(cfg)
        self.overlay.apply_config(cfg)
        self.restart_watcher()
        return cfg

    def save_regions(self, regions: dict[str, Any]) -> dict[str, Any]:
        cfg = self.overlay.cfg
        patch: dict[str, Any] = {}
        for name, value in regions.items():
            if name not in REGIONS:
                raise ValueError(f"unknown region {name}")
            if not _valid_region(value):
                raise ValueError(f"bad region for {name}: {value}")
            value = [round(float(v), 4) for v in value]
            path = REGIONS[name]
            if name == "loading_text":
                # Lists are replaced as a whole, so store the full probe.
                loading = copy.deepcopy(cfg["detection"]["loading"])
                loading["probes"][1]["region"] = value
                patch.setdefault("detection", {})["loading"] = loading
            elif name == "score":
                score = copy.deepcopy(cfg.get("score") or DEFAULT_CONFIG["score"])
                score["region"] = value
                patch["score"] = score
            else:
                node = patch
                for key in path[:-1]:
                    node = node.setdefault(key, {})
                node[path[-1]] = value
        return self.save(patch)

    @staticmethod
    def _check(cfg: dict[str, Any]) -> None:
        from . import vision

        base = Path(cfg.get("_path", "config.json")).resolve().parent
        for name in ("loading", "end", "in_game", "start"):
            vision.Probe.from_config(cfg["detection"].get(name), base)

    def regions(self) -> dict[str, Any]:
        return {name: _get(self.overlay.cfg, path) for name, path in REGIONS.items()}

    # -- inspection ----------------------------------------------------------

    def inspect(self) -> dict[str, Any]:
        """Run every reader on the latest frame (for the calibration view)."""
        from . import vision
        from .killfeed import KillClassifier

        frame = self.snapshot if self.snapshot is not None else self.overlay.last_frame
        if frame is None:
            return {"error": "No frame captured yet."}
        cfg = self.overlay.cfg
        base = Path(cfg.get("_path", "config.json")).resolve().parent
        out: dict[str, Any] = {"size": [frame.shape[1], frame.shape[0]]}
        t0 = time.monotonic()
        kf = cfg["killfeed"]
        clf = KillClassifier(cfg.get("gamertag", ""), float(kf["name_similarity"]))
        out["killfeed"] = [{"text": l.text, "kill": clf.is_player_kill(l.text)}
                           for l in vision.killfeed_lines(frame, kf)]
        t1 = time.monotonic()
        if cfg.get("score"):
            out["score"] = vision.ocr_number(vision.crop(frame, cfg["score"]["region"]),
                                             int(cfg["score"].get("text_threshold", 170)))
        t2 = time.monotonic()
        loading = vision.Probe.from_config(cfg["detection"].get("loading"), base)
        out["space_screen"] = bool(loading.check(frame)) if loading else None
        color = vision.ColorProbe([0, 0, 1, 1]).measure(frame)
        out["colour"] = {k: round(v, 3) for k, v in color.items()}
        end = vision.Probe.from_config(cfg["detection"].get("end"), base)
        out["end_screen"] = bool(end.check(frame)) if end else None
        out["timing_ms"] = {"killfeed": round((t1 - t0) * 1000), "score": round((t2 - t1) * 1000)}
        return out

    def frame_jpeg(self, width: int = 1280) -> Optional[bytes]:
        frame = self.overlay.last_frame
        if frame is None:
            return None
        self.snapshot = frame
        h, w = frame.shape[:2]
        if w > width:
            frame = cv2.resize(frame, (width, int(h * width / w)), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        return buf.tobytes() if ok else None

    def obs_sources(self) -> list[dict[str, Any]]:
        from .capture import ObsGrabber, list_obs_sources

        obs = self.overlay.cfg["capture"].get("obs") or {}
        grabber = ObsGrabber(host=obs.get("host", "127.0.0.1"), port=int(obs.get("port", 4455)),
                             password=obs.get("password", ""), source="-")
        try:
            return list_obs_sources(grabber)
        finally:
            grabber.close()


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

OPEN_PATHS = ("/", "/ws", "/state", "/favicon.ico")


def auth_middleware(get_password):
    """HTTP basic auth for the control panel when server.control_password is set.

    The overlay page itself (/, /ws, /state) stays open for OBS.
    """

    @web.middleware
    async def middleware(request: web.Request, handler):
        password = get_password()
        if password and request.path not in OPEN_PATHS:
            header = request.headers.get("Authorization", "")
            ok = False
            if header.startswith("Basic "):
                try:
                    _, _, given = base64.b64decode(header[6:]).decode().partition(":")
                    ok = hmac.compare_digest(given, password)
                except Exception:
                    ok = False
            if not ok:
                raise web.HTTPUnauthorized(headers={"WWW-Authenticate": 'Basic realm="AimtrainerOBS"'})
        return await handler(request)

    return middleware


def add_routes(app: web.Application, panel: Panel) -> None:
    loop_run = asyncio.get_event_loop

    refreshes: set = set()

    async def blocking(fn, *args):
        return await loop_run().run_in_executor(None, fn, *args)

    async def get_config(_: web.Request) -> web.Response:
        return web.json_response({
            "config": public_config(panel.overlay.cfg),
            "regions": panel.regions(),
            "path": str(panel.config_path),
        })

    async def put_config(request: web.Request) -> web.Response:
        try:
            patch = await request.json()
            if not isinstance(patch, dict):
                raise ValueError("expected a JSON object")
            cfg = await blocking(panel.save, patch)
        except (ValueError, TypeError, KeyError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if {"gamertag", "compare_gamertag", "api_base_url"} & patch.keys():
            # Fetch the new PB / comparison run in the background.
            from .app import fetch_references
            task = asyncio.create_task(fetch_references(panel.overlay))
            refreshes.add(task)
            task.add_done_callback(refreshes.discard)
        return web.json_response({"config": public_config(cfg), "regions": panel.regions()})

    async def put_regions(request: web.Request) -> web.Response:
        try:
            regions = await request.json()
            if not isinstance(regions, dict):
                raise ValueError("expected a JSON object")
            await blocking(panel.save_regions, regions)
        except (ValueError, TypeError, KeyError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"regions": panel.regions()})

    async def frame(_: web.Request) -> web.Response:
        data = await blocking(panel.frame_jpeg)
        if data is None:
            return web.Response(status=204)
        return web.Response(body=data, content_type="image/jpeg",
                            headers={"Cache-Control": "no-store"})

    async def inspect(_: web.Request) -> web.Response:
        try:
            return web.json_response(await blocking(panel.inspect))
        except Exception as exc:
            logger.exception("inspect failed")
            return web.json_response({"error": str(exc)}, status=500)

    async def obs_sources(_: web.Request) -> web.Response:
        try:
            return web.json_response({"sources": await blocking(panel.obs_sources)})
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=502)

    async def leaderboard(_: web.Request) -> web.Response:
        """The website's leaderboard, for picking the player to compare against."""
        import aiohttp

        base = panel.overlay.cfg["api_base_url"].rstrip("/")
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
                async with http.get(f"{base}/api/leaderboard") as resp:
                    resp.raise_for_status()
                    rows = await resp.json()
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=502)
        return web.json_response({"players": [
            {"rank": r.get("rank"), "gamertag": r.get("gamertag"),
             "seconds": r.get("duration_seconds")} for r in rows if r.get("gamertag")]})

    async def defaults(_: web.Request) -> web.Response:
        return web.json_response({"regions": {n: _get(DEFAULT_CONFIG, p) for n, p in REGIONS.items()}})

    app.router.add_get("/api/config", get_config)
    app.router.add_put("/api/config", put_config)
    app.router.add_put("/api/regions", put_regions)
    app.router.add_get("/api/defaults", defaults)
    app.router.add_get("/api/leaderboard", leaderboard)
    app.router.add_get("/api/frame.jpg", frame)
    app.router.add_get("/api/inspect", inspect)
    app.router.add_get("/api/obs-sources", obs_sources)

